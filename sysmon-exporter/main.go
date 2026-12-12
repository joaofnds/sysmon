// Command sysmon-exporter serves, in the Prometheus text format, what this Mac and each app
// on it use, and how much of the Claude plan's usage limits is used. Each collector
// samples on its own schedule and serves its last sample at /metrics/<collector>, so one
// failing leaves the others served.
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"math"
	"net/http"
	"os"
	"os/signal"
	"slices"
	"strings"
	"sync"
	"syscall"
	"time"

	"sysmon-exporter/claude"
	"sysmon-exporter/machine"
)

var allCollectors = []string{"apps", "machine", "claude"}

func main() {
	listen := flag.String("listen", "127.0.0.1:2113", "address to serve /metrics/<collector> on")
	collectors := flag.String("collectors", strings.Join(allCollectors, ","), "comma-separated collectors to run")
	interval := flag.Duration("interval", 10*time.Second, "time between samples of the apps and of the machine")
	appsTop := flag.Int("apps-top", 0, "keep only the apps among this many that used the most CPU since the start or hold the most memory now, 0 for every app")
	appsKeep := flag.String("apps-keep", "", "comma-separated apps that -apps-top keeps whatever they use")
	claudeInterval := flag.Duration("claude-interval", 5*time.Minute, "time between reads of the Claude plan's usage limits")
	claudeLogin := flag.String("claude-login", "secrets/claude-login", "file holding the Claude.ai login claude-sign-in saves, which the claude collector renews")
	flag.Parse()

	enabled, err := parseCollectors(*collectors)
	if err != nil {
		log.Fatal(err)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	c := newCollectors(ctx)
	if slices.Contains(enabled, "apps") {
		c.run("apps", *interval, *interval, newApps(time.Now, *appsTop, parseAppsKeep(*appsKeep)).sampledBy(sample))
	}
	if slices.Contains(enabled, "machine") {
		m, err := machine.New()
		if err != nil {
			log.Fatalf("machine: %v; leave it out of -collectors on this Mac", err)
		}
		defer m.Close()
		c.run("machine", *interval, *interval, func(_ context.Context, w io.Writer) error { return m.Write(w) })
	}
	if slices.Contains(enabled, "claude") {
		limits := claude.New(*claudeLogin)
		c.mux.Handle("GET /metrics/claude/reads", limits.Reads())
		c.run("claude", *claudeInterval, 30*time.Second, limits.Write)
	}

	server := &http.Server{Addr: *listen, Handler: c.mux, ReadHeaderTimeout: 5 * time.Second}
	serveErr := make(chan error, 1)
	go func() { serveErr <- server.ListenAndServe() }()
	select {
	case err := <-serveErr:
		stop()
		c.wait()
		log.Fatal(err)
	case <-ctx.Done():
	}
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := server.Shutdown(shutdownCtx); err != nil {
		log.Print(err)
	}
	c.wait()
}

// collectors serves the last sample of each collector at /metrics/<collector>, and
// samples each on its own schedule until ctx ends.
type collectors struct {
	ctx context.Context
	mux *http.ServeMux
	wg  sync.WaitGroup
}

func newCollectors(ctx context.Context) *collectors {
	return &collectors{ctx: ctx, mux: http.NewServeMux()}
}

func (c *collectors) run(collector string, every, timeout time.Duration, write writer) {
	// A sample is due every interval and may take up to its timeout, so one older than
	// two intervals and a timeout means sampling has stalled.
	page := newMetricsPage(collector, 2*every+timeout, time.Now)
	c.mux.Handle("GET /metrics/"+collector, page)
	c.wg.Go(func() { sampleEvery(c.ctx, every, timeout, page, write) })
}

// wait returns once every collector has stopped sampling.
func (c *collectors) wait() {
	c.wg.Wait()
}

func parseAppsKeep(list string) []string {
	var apps []string
	for app := range strings.SplitSeq(list, ",") {
		if app = strings.TrimSpace(app); app != "" {
			apps = append(apps, app)
		}
	}
	return apps
}

func parseCollectors(list string) ([]string, error) {
	var enabled []string
	for name := range strings.SplitSeq(list, ",") {
		if !slices.Contains(allCollectors, name) {
			return nil, fmt.Errorf("unknown collector %q, want some of %s", name, strings.Join(allCollectors, ","))
		}
		if slices.Contains(enabled, name) {
			return nil, fmt.Errorf("collector %q named twice", name)
		}
		enabled = append(enabled, name)
	}
	return enabled, nil
}

func sampleEvery(ctx context.Context, every, timeout time.Duration, page *metricsPage, write writer) {
	ticker := time.NewTicker(every)
	defer ticker.Stop()
	for {
		sampleCtx, cancel := context.WithTimeout(ctx, timeout)
		err := page.refresh(sampleCtx, write)
		cancel()
		if err != nil {
			if ctx.Err() != nil {
				return
			}
			log.Printf("%s: %v", page.collector, err)
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

// sample reads every running process with the counters macOS lets this user read,
// leaving NaN where it does not.
func sample(ctx context.Context) ([]process, error) {
	var (
		network    map[int]netBytes
		networkErr error
		done       = make(chan struct{})
	)
	go func() {
		defer close(done)
		network, networkErr = networkByPID(ctx)
	}()
	listed, psErr := listProcesses(ctx)
	gpu, gpuErr := gpuSecondsByPID()
	<-done
	if err := errors.Join(psErr, networkErr, gpuErr); err != nil {
		return nil, fmt.Errorf("sampling processes: %w", err)
	}

	processes := make([]process, 0, len(listed))
	for _, p := range listed {
		u := resourceUsageOf(p.PID)
		c := counters{
			cpuSeconds:       p.CPUSeconds,
			gpuSeconds:       gpu[p.PID],
			diskReadBytes:    u.DiskReadBytes,
			diskWrittenBytes: u.DiskWrittenBytes,
			energyJoules:     u.EnergyJoules,
			idleWakeups:      u.IdleWakeups,
			pageIns:          u.PageIns,
		}
		if n, ok := network[p.PID]; ok {
			c[networkReceivedBytes], c[networkSentBytes] = float64(n.Received), float64(n.Sent)
		} else {
			c[networkReceivedBytes], c[networkSentBytes] = math.NaN(), math.NaN()
		}

		r := openResourcesOf(p.PID)
		g := gauges{
			residentBytes:   float64(p.ResidentBytes),
			footprintBytes:  u.FootprintBytes,
			threads:         r.Threads,
			openFiles:       r.Files,
			openSockets:     r.Sockets,
			openDescriptors: r.Descriptors,
		}

		processes = append(processes, process{PID: p.PID, Executable: p.Path, Gauges: g, Counters: c})
	}
	return processes, nil
}

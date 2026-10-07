// Command sysmon-procs serves, in the Prometheus text format, what this Mac and each app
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

	"sysmon-procs/claude"
	"sysmon-procs/machine"
)

var allCollectors = []string{"apps", "machine", "claude"}

func main() {
	listen := flag.String("listen", "127.0.0.1:2113", "address to serve /metrics/<collector> on")
	collectors := flag.String("collectors", strings.Join(allCollectors, ","), "comma-separated collectors to run")
	interval := flag.Duration("interval", 10*time.Second, "time between samples of the apps and of the machine")
	claudeInterval := flag.Duration("claude-interval", 5*time.Minute, "time between reads of the Claude plan's usage limits")
	flag.Parse()

	enabled, err := parseCollectors(*collectors)
	if err != nil {
		log.Fatal(err)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	mux := http.NewServeMux()
	var wg sync.WaitGroup
	run := func(collector string, every, timeout time.Duration, write writer) {
		page := newMetricsPage(collector, time.Now)
		mux.Handle("GET /metrics/"+collector, page)
		wg.Go(func() { sampleEvery(ctx, every, timeout, page, write) })
	}

	if slices.Contains(enabled, "apps") {
		run("apps", *interval, *interval, newApps(time.Now).sampledBy(sample))
	}
	if slices.Contains(enabled, "machine") {
		var m reopeningMachine
		defer m.close()
		run("machine", *interval, *interval, m.write)
	}
	if slices.Contains(enabled, "claude") {
		c := claude.New()
		mux.Handle("GET /metrics/claude/reads", c.Reads())
		run("claude", *claudeInterval, 30*time.Second, c.Write)
	}

	server := &http.Server{Addr: *listen, Handler: mux, ReadHeaderTimeout: 5 * time.Second}
	serveErr := make(chan error, 1)
	go func() { serveErr <- server.ListenAndServe() }()
	select {
	case err := <-serveErr:
		stop()
		wg.Wait()
		log.Fatal(err)
	case <-ctx.Done():
	}
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := server.Shutdown(shutdownCtx); err != nil {
		log.Print(err)
	}
	wg.Wait()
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

// reopeningMachine opens the machine collector on its first sample, and again on the
// sample after one that failed, so a connection to the SMC or IOReport that broke, as
// one can across sleep, does not keep the machine's page empty until a restart.
type reopeningMachine struct {
	collector *machine.Collector
}

func (m *reopeningMachine) write(_ context.Context, w io.Writer) error {
	if m.collector == nil {
		c, err := machine.Open()
		if err != nil {
			return err
		}
		m.collector = c
	}

	if err := m.collector.Write(w); err != nil {
		m.close()
		return err
	}
	return nil
}

func (m *reopeningMachine) close() {
	if m.collector != nil {
		m.collector.Close()
		m.collector = nil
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

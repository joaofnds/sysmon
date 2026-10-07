package main

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"sync/atomic"
	"time"
)

// writer samples what a collector reads and writes it in the Prometheus text format.
type writer func(context.Context, io.Writer) error

// metricsPage serves the last sample of one collector, or 503 while there is none.
type metricsPage struct {
	collector string
	body      atomic.Pointer[[]byte]
	now       func() time.Time
}

func newMetricsPage(collector string, now func() time.Time) *metricsPage {
	return &metricsPage{collector: collector, now: now}
}

// refresh replaces the page with a new sample. A sample that fails or panics leaves the
// page empty, so a scrape gets 503 rather than an old sample.
func (p *metricsPage) refresh(ctx context.Context, write writer) (err error) {
	defer func() {
		if r := recover(); r != nil {
			err = fmt.Errorf("the %s collector panicked: %v", p.collector, r)
		}
		if err != nil {
			p.body.Store(nil)
		}
	}()

	start := p.now()
	var b bytes.Buffer
	if err := write(ctx, &b); err != nil {
		return err
	}

	writeSampleDuration(&b, p.collector, p.now().Sub(start))
	body := b.Bytes()
	p.body.Store(&body)
	return nil
}

func (p *metricsPage) ServeHTTP(w http.ResponseWriter, _ *http.Request) {
	body := p.body.Load()
	if body == nil {
		http.Error(w, "no current sample of "+p.collector, http.StatusServiceUnavailable)
		return
	}

	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	_, _ = w.Write(*body)
}

func writeSampleDuration(w io.Writer, collector string, took time.Duration) {
	fmt.Fprintf(w, "# HELP sysmon_sample_duration_seconds How long the collector's last sample took.\n"+
		"# TYPE sysmon_sample_duration_seconds gauge\n"+
		"sysmon_sample_duration_seconds{collector=%q} %s\n", collector, strconv.FormatFloat(took.Seconds(), 'g', -1, 64))
}

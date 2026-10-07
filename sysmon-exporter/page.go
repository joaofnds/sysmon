package main

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"net/http"
	"sync/atomic"
	"time"

	"sysmon-exporter/prom"
)

// writer samples what a collector reads and writes it in the Prometheus text format.
type writer func(context.Context, io.Writer) error

// metricsPage serves the last sample of one collector, or 503 while there is none or
// the last is older than maxAge, as it gets when a sample hangs.
type metricsPage struct {
	collector string
	maxAge    time.Duration
	last      atomic.Pointer[sampleBody]
	now       func() time.Time
}

type sampleBody struct {
	text []byte
	at   time.Time
}

func newMetricsPage(collector string, maxAge time.Duration, now func() time.Time) *metricsPage {
	return &metricsPage{collector: collector, maxAge: maxAge, now: now}
}

// refresh replaces the page with a new sample. A sample that fails or panics leaves the
// page empty, so a scrape gets 503 rather than an old sample.
func (p *metricsPage) refresh(ctx context.Context, write writer) (err error) {
	defer func() {
		if r := recover(); r != nil {
			err = fmt.Errorf("the %s collector panicked: %v", p.collector, r)
		}
		if err != nil {
			p.last.Store(nil)
		}
	}()

	start := p.now()
	var b bytes.Buffer
	if err := write(ctx, &b); err != nil {
		return err
	}

	end := p.now()
	writeSampleDuration(&b, p.collector, end.Sub(start))
	p.last.Store(&sampleBody{text: b.Bytes(), at: end})
	return nil
}

func (p *metricsPage) ServeHTTP(w http.ResponseWriter, _ *http.Request) {
	last := p.last.Load()
	if last == nil {
		http.Error(w, "no current sample of "+p.collector, http.StatusServiceUnavailable)
		return
	}
	if age := p.now().Sub(last.at); age > p.maxAge {
		http.Error(w, fmt.Sprintf("the last sample of %s is %s old", p.collector, age.Round(time.Second)), http.StatusServiceUnavailable)
		return
	}

	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	_, _ = w.Write(last.text)
}

func writeSampleDuration(w io.Writer, collector string, took time.Duration) {
	prom.Family(w, "sysmon_sample_duration_seconds", prom.Gauge, "How long the collector's last sample took.")
	prom.Sample(w, "sysmon_sample_duration_seconds", prom.Labels{{"collector", collector}}, took.Seconds())
}

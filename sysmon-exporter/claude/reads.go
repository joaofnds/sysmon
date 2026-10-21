package claude

import (
	"errors"
	"maps"
	"net/http"
	"slices"
	"strconv"
	"sync"
	"time"

	"sysmon-exporter/prom"
)

// readsPage serves how the collector's reads of the usage API went. It answers even while
// the reads fail, which is when the metrics page answers 503.
type readsPage struct {
	mu          sync.Mutex
	outcomes    map[string]int
	lastOutcome string
	lastSuccess time.Time
	lastTook    time.Duration
}

func (r *readsPage) record(err error, took time.Duration, at time.Time) {
	r.mu.Lock()
	defer r.mu.Unlock()

	if r.outcomes == nil {
		r.outcomes = map[string]int{}
	}
	r.lastOutcome = outcomeOf(err)
	r.outcomes[r.lastOutcome]++
	r.lastTook = took
	if err == nil {
		r.lastSuccess = at
	}
}

func outcomeOf(err error) string {
	if err == nil {
		return "ok"
	}

	if refused, ok := errors.AsType[statusError](err); ok {
		return "http_" + strconv.Itoa(refused.code)
	}

	if errors.Is(err, errNoLogin) {
		return "no_login"
	}

	if errors.Is(err, errLoginExpired) {
		return "login_expired"
	}

	return "failed"
}

func (r *readsPage) ServeHTTP(w http.ResponseWriter, _ *http.Request) {
	r.mu.Lock()
	defer r.mu.Unlock()

	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	prom.Family(w, "claude_limits_reads_total", prom.Counter, "Reads of the usage API since the collector started, by outcome.")
	for _, outcome := range slices.Sorted(maps.Keys(r.outcomes)) {
		prom.Sample(w, "claude_limits_reads_total", prom.Labels{{"outcome", outcome}}, float64(r.outcomes[outcome]))
	}

	if r.lastOutcome != "" {
		prom.Family(w, "claude_limits_last_read_outcome", prom.Gauge, "The outcome of the last read of the usage API, as its one series set to 1.")
		prom.Sample(w, "claude_limits_last_read_outcome", prom.Labels{{"outcome", r.lastOutcome}}, 1)
	}

	prom.Single(w, "claude_limits_last_read_duration_seconds", prom.Gauge, "How long the last read of the usage API took.", r.lastTook.Seconds())

	if !r.lastSuccess.IsZero() {
		prom.Single(w, "claude_limits_last_success_timestamp_seconds", prom.Gauge,
			"When a read of the usage API last succeeded, in seconds since the Unix epoch.", float64(r.lastSuccess.Unix()))
	}
}

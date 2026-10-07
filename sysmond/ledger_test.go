package main

import (
	"maps"
	"math"
	"testing"
	"time"
)

const chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

var chromeGroup = groupOf(chrome)

var sampledAt = time.Date(2026, 9, 27, 1, 0, 0, 0, time.UTC)

func running(pid int, executable string, cpu float64) process {
	var c counters
	c[cpuSeconds] = cpu
	return process{PID: pid, Executable: executable, Counters: c}
}

func holding(pid int, executable string, resident, threadCount float64) process {
	p := running(pid, executable, 0)
	p.Gauges = unreadGauges()
	p.Gauges[residentBytes], p.Gauges[threads] = resident, threadCount
	return p
}

func cpuOf(l *ledger, g group) float64 {
	return l.Totals()[g][cpuSeconds]
}

func TestLedger(t *testing.T) {
	t.Run("starts every app it first sees at zero", func(t *testing.T) {
		l := newLedger()

		l.Record([]process{running(1, chrome, 50)}, sampledAt)

		if got := l.Totals(); !maps.Equal(got, map[group]counters{chromeGroup: {}}) {
			t.Fatalf("got %v", got)
		}
	})

	t.Run("adds what a running process used since the last record", func(t *testing.T) {
		l := newLedger()
		l.Record([]process{running(1, chrome, 50)}, sampledAt)

		l.Record([]process{running(1, chrome, 53)}, sampledAt)

		if got := cpuOf(l, chromeGroup); got != 3 {
			t.Fatalf("got %v, want 3", got)
		}
	})

	t.Run("adds everything a process started since the last record used", func(t *testing.T) {
		l := newLedger()
		l.Record([]process{running(1, chrome, 50)}, sampledAt)

		l.Record([]process{running(1, chrome, 50), running(2, chrome, 4)}, sampledAt)

		if got := cpuOf(l, chromeGroup); got != 4 {
			t.Fatalf("got %v, want 4", got)
		}
	})

	t.Run("keeps what an exited process used", func(t *testing.T) {
		l := newLedger()
		l.Record([]process{running(1, chrome, 50)}, sampledAt)
		l.Record([]process{running(1, chrome, 53)}, sampledAt)

		l.Record(nil, sampledAt)

		if got := cpuOf(l, chromeGroup); got != 3 {
			t.Fatalf("got %v, want 3", got)
		}
	})

	t.Run("sums what the running processes of each app hold, and counts them", func(t *testing.T) {
		l := newLedger()

		l.Record([]process{holding(1, chrome, 100, 7), holding(2, chrome, 20, 3)}, sampledAt)

		got := l.Usage()[chromeGroup]
		if got.Gauges[residentBytes] != 120 || got.Gauges[threads] != 10 || got.Processes != 2 {
			t.Fatalf("got %v", got)
		}
	})

	t.Run("when an app has no running process", func(t *testing.T) {
		t.Run("keeps its totals for up to an hour", func(t *testing.T) {
			l := newLedger()
			l.Record([]process{running(1, chrome, 50)}, sampledAt)
			l.Record([]process{running(1, chrome, 53)}, sampledAt)

			l.Record(nil, sampledAt.Add(time.Hour-time.Second))

			if got := cpuOf(l, chromeGroup); got != 3 {
				t.Fatalf("got %v, want 3", got)
			}
		})

		t.Run("forgets it after an hour", func(t *testing.T) {
			l := newLedger()
			l.Record([]process{running(1, chrome, 50)}, sampledAt)

			l.Record(nil, sampledAt.Add(time.Hour))

			if got := l.Totals(); len(got) != 0 {
				t.Fatalf("got %v, want no app", got)
			}
		})

		t.Run("keeps adding to its totals when it comes back within the hour", func(t *testing.T) {
			l := newLedger()
			l.Record([]process{running(1, chrome, 50)}, sampledAt)
			l.Record([]process{running(1, chrome, 53)}, sampledAt)
			l.Record(nil, sampledAt.Add(30*time.Minute))

			l.Record([]process{running(2, chrome, 4)}, sampledAt.Add(59*time.Minute))

			if got := cpuOf(l, chromeGroup); got != 7 {
				t.Fatalf("got %v, want 7", got)
			}
		})

		t.Run("starts it over after an hour when it comes back", func(t *testing.T) {
			l := newLedger()
			l.Record([]process{running(1, chrome, 50)}, sampledAt)
			l.Record([]process{running(1, chrome, 53)}, sampledAt)
			l.Record(nil, sampledAt.Add(time.Hour))

			l.Record([]process{running(2, chrome, 4)}, sampledAt.Add(2*time.Hour))

			if got := cpuOf(l, chromeGroup); got != 4 {
				t.Fatalf("got %v, want 4", got)
			}
		})
	})

	t.Run("when the records are more than an hour apart", func(t *testing.T) {
		t.Run("keeps counting an app whose process still runs", func(t *testing.T) {
			l := newLedger()
			l.Record([]process{running(1, chrome, 50)}, sampledAt)
			l.Record([]process{running(1, chrome, 53)}, sampledAt.Add(time.Minute))

			l.Record([]process{running(1, chrome, 55)}, sampledAt.Add(2*time.Hour))

			if got := cpuOf(l, chromeGroup); got != 5 {
				t.Fatalf("got %v, want 5", got)
			}
		})
	})

	t.Run("when a counter shrank", func(t *testing.T) {
		t.Run("adds nothing for it", func(t *testing.T) {
			l := newLedger()
			l.Record([]process{running(1, chrome, 50)}, sampledAt)

			l.Record([]process{running(1, chrome, 40)}, sampledAt)

			if got := cpuOf(l, chromeGroup); got != 0 {
				t.Fatalf("got %v, want 0", got)
			}
		})
	})

	t.Run("when a pid is reused by another executable", func(t *testing.T) {
		t.Run("counts it as a new process", func(t *testing.T) {
			l := newLedger()
			l.Record([]process{running(1, "/usr/libexec/logd", 50)}, sampledAt)

			l.Record([]process{running(1, chrome, 2)}, sampledAt)

			if got := cpuOf(l, chromeGroup); got != 2 {
				t.Fatalf("got %v, want 2", got)
			}
		})
	})

	t.Run("when a counter was not read", func(t *testing.T) {
		t.Run("keeps its baseline until it is read again", func(t *testing.T) {
			l := newLedger()
			l.Record([]process{running(1, chrome, 50)}, sampledAt)
			l.Record([]process{running(1, chrome, math.NaN())}, sampledAt)

			l.Record([]process{running(1, chrome, 53)}, sampledAt)

			if got := cpuOf(l, chromeGroup); got != 3 {
				t.Fatalf("got %v, want 3", got)
			}
		})

		t.Run("only sets its baseline when a process seen before is first read", func(t *testing.T) {
			l := newLedger()
			l.Record([]process{running(1, chrome, math.NaN())}, sampledAt)

			l.Record([]process{running(1, chrome, 50)}, sampledAt)

			if got := cpuOf(l, chromeGroup); got != 0 {
				t.Fatalf("got %v, want 0", got)
			}
		})

		t.Run("leaves it unread for an app none of whose processes were read", func(t *testing.T) {
			l := newLedger()
			l.Record(nil, sampledAt)

			l.Record([]process{running(1, chrome, math.NaN())}, sampledAt)

			if got := cpuOf(l, chromeGroup); !math.IsNaN(got) {
				t.Fatalf("got %v, want NaN", got)
			}
		})

		t.Run("adds what the processes that were read used", func(t *testing.T) {
			l := newLedger()
			l.Record([]process{running(1, chrome, 10), running(2, chrome, 10), running(3, chrome, 10)}, sampledAt)

			l.Record([]process{running(1, chrome, 13), running(2, chrome, math.NaN()), running(3, chrome, 14)}, sampledAt)

			if got := cpuOf(l, chromeGroup); got != 7 {
				t.Fatalf("got %v, want 7", got)
			}
		})
	})

	t.Run("when a gauge was not read", func(t *testing.T) {
		t.Run("leaves it unread for an app none of whose processes were read", func(t *testing.T) {
			l := newLedger()

			l.Record([]process{holding(1, chrome, 100, math.NaN())}, sampledAt)

			if got := l.Usage()[chromeGroup].Gauges[threads]; !math.IsNaN(got) {
				t.Fatalf("got %v, want NaN", got)
			}
		})

		t.Run("sums the processes that were read", func(t *testing.T) {
			l := newLedger()

			l.Record([]process{holding(1, chrome, 1, 3), holding(2, chrome, 1, math.NaN()), holding(3, chrome, 1, 4)}, sampledAt)

			if got := l.Usage()[chromeGroup].Gauges[threads]; got != 7 {
				t.Fatalf("got %v, want 7", got)
			}
		})
	})
}

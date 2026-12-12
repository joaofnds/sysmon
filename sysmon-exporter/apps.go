package main

import (
	"cmp"
	"context"
	"io"
	"maps"
	"math"
	"slices"
	"time"
)

type sampler func(context.Context) ([]process, error)

// apps counts what each app used, across the processes that come and go in it.
type apps struct {
	ledger *ledger
	now    func() time.Time
	top    int
	keep   []string
}

func newApps(now func() time.Time, top int, keep []string) *apps {
	return &apps{ledger: newLedger(), now: now, top: top, keep: keep}
}

func (a *apps) sampledBy(sample sampler) writer {
	return func(ctx context.Context, w io.Writer) error {
		start := a.now()
		processes, err := sample(ctx)
		if err != nil {
			return err
		}

		a.ledger.Record(processes, start)
		totals, current := a.ledger.Totals(), a.ledger.Usage()
		if a.top > 0 {
			kept := topApps(totals, current, a.top)
			for _, app := range a.keep {
				kept[app] = true
			}
			maps.DeleteFunc(totals, func(g group, _ counters) bool { return !kept[g.App] })
			maps.DeleteFunc(current, func(g group, _ usage) bool { return !kept[g.App] })
		}
		writeMetrics(w, totals, current)
		return nil
	}
}

// topApps names the n apps that used the most CPU and the n that hold the most memory.
func topApps(totals map[group]counters, current map[group]usage, n int) map[string]bool {
	cpu := map[string]float64{}
	for g, c := range totals {
		if !math.IsNaN(c[cpuSeconds]) {
			cpu[g.App] += c[cpuSeconds]
		}
	}
	memory := map[string]float64{}
	for g, u := range current {
		if !math.IsNaN(u.Gauges[residentBytes]) {
			memory[g.App] += u.Gauges[residentBytes]
		}
	}

	kept := map[string]bool{}
	for _, app := range append(largest(cpu, n), largest(memory, n)...) {
		kept[app] = true
	}
	return kept
}

func largest(byApp map[string]float64, n int) []string {
	ranked := slices.SortedFunc(maps.Keys(byApp), func(a, b string) int {
		return cmp.Or(cmp.Compare(byApp[b], byApp[a]), cmp.Compare(a, b))
	})
	return ranked[:min(n, len(ranked))]
}

package main

import (
	"context"
	"io"
	"time"
)

type sampler func(context.Context) ([]process, error)

// apps counts what each app used, across the processes that come and go in it.
type apps struct {
	ledger *ledger
	now    func() time.Time
}

func newApps(now func() time.Time) *apps {
	return &apps{ledger: newLedger(), now: now}
}

func (a *apps) sampledBy(sample sampler) writer {
	return func(ctx context.Context, w io.Writer) error {
		start := a.now()
		processes, err := sample(ctx)
		if err != nil {
			return err
		}

		a.ledger.Record(processes, start)
		writeMetrics(w, a.ledger.Totals(), a.ledger.Usage())
		return nil
	}
}

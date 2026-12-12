package main

import (
	"context"
	"strings"
	"testing"
	"time"
)

func samples(batches ...[]process) sampler {
	return func(context.Context) ([]process, error) {
		batch := batches[0]
		batches = batches[1:]
		return batch, nil
	}
}

func sampledApps(t *testing.T, top int, keep []string, sample sampler, records int) string {
	t.Helper()
	write := newApps(func() time.Time { return sampledAt }, top, keep).sampledBy(sample)
	var b strings.Builder
	for range records {
		b.Reset()
		if err := write(t.Context(), &b); err != nil {
			t.Fatal(err)
		}
	}
	return b.String()
}

func TestApps(t *testing.T) {
	const (
		busy    = "/Applications/Busy.app/Contents/MacOS/Busy"
		helper  = "/Applications/Busy.app/Contents/Frameworks/Busy Helper"
		hog     = "/Applications/Hog.app/Contents/MacOS/Hog"
		idle    = "/usr/libexec/idle"
		another = "/usr/sbin/another"
	)

	t.Run("writes every app when no top is set", func(t *testing.T) {
		page := sampledApps(t, 0, nil, samples([]process{holding(1, busy, 10, 1), holding(2, idle, 10, 1)}), 1)

		for _, app := range []string{`app="Busy"`, `app="idle"`} {
			if !strings.Contains(page, app) {
				t.Errorf("missing %s in\n%s", app, page)
			}
		}
	})

	t.Run("keeps the apps that used the most cpu or hold the most memory", func(t *testing.T) {
		first := []process{
			holding(1, busy, 10, 1), holding(2, helper, 10, 1), holding(3, hog, 900, 1),
			holding(4, idle, 20, 1), holding(5, another, 30, 1),
		}
		second := []process{
			running(1, busy, 50), running(2, helper, 5), running(3, hog, 0),
			running(4, idle, 1), running(5, another, 0),
		}
		for i := range second {
			second[i].Gauges = first[i].Gauges
		}

		page := sampledApps(t, 1, nil, samples(first, second), 2)

		for _, kept := range []string{`app="Busy",process="Busy"`, `app="Busy",process="Busy Helper"`, `app="Hog"`} {
			if !strings.Contains(page, kept) {
				t.Errorf("missing %s in\n%s", kept, page)
			}
		}
		for _, dropped := range []string{`app="idle"`, `app="another"`} {
			if strings.Contains(page, dropped) {
				t.Errorf("unexpected %s in\n%s", dropped, page)
			}
		}
	})

	t.Run("keeps the named apps beside the top ones", func(t *testing.T) {
		page := sampledApps(t, 1, []string{"idle"},
			samples([]process{holding(1, hog, 900, 1), holding(2, idle, 1, 1), holding(3, another, 2, 1)}), 1)

		for _, kept := range []string{`app="Hog"`, `app="idle"`} {
			if !strings.Contains(page, kept) {
				t.Errorf("missing %s in\n%s", kept, page)
			}
		}
		if strings.Contains(page, `app="another"`) {
			t.Errorf("unexpected app=\"another\" in\n%s", page)
		}
	})
}

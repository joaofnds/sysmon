//go:build learning

package main

import (
	"context"
	"testing"
	"time"
)

func TestNettopLearning(t *testing.T) {
	t.Run("lists the processes that used the network within a second", func(t *testing.T) {
		ctx, cancel := context.WithTimeout(t.Context(), time.Second)
		defer cancel()

		got, err := networkByPID(ctx)

		if err != nil || len(got) == 0 {
			t.Fatalf("got %v, %v, want the traffic of at least one process", got, err)
		}
	})
}

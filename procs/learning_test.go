//go:build learning

package main

import (
	"context"
	"testing"
	"time"
)

func TestNettopLearning(t *testing.T) {
	t.Run("reads the traffic of every process within a second", func(t *testing.T) {
		ctx, cancel := context.WithTimeout(t.Context(), time.Second)
		defer cancel()

		_, err := networkByPID(ctx)

		if err != nil {
			t.Fatal(err)
		}
	})
}

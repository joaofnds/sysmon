package machine

import (
	"errors"
	"fmt"
	"slices"
	"testing"
)

func recordingHealth(logged *[]string) *health {
	return &health{logf: func(format string, args ...any) { *logged = append(*logged, fmt.Sprintf(format, args...)) }}
}

func TestHealth(t *testing.T) {
	t.Run("logs a reading once when it starts failing and once when it works again", func(t *testing.T) {
		var logged []string
		h := recordingHealth(&logged)

		h.note("smc", nil)
		h.note("smc", errors.New("no SMC"))
		h.note("smc", errors.New("no SMC"))
		h.note("smc", nil)
		h.note("smc", nil)

		if want := []string{"reading smc failed: no SMC", "reading smc works again"}; !slices.Equal(logged, want) {
			t.Fatalf("got %q, want %q", logged, want)
		}
	})

	t.Run("keeps each reading apart", func(t *testing.T) {
		var logged []string
		h := recordingHealth(&logged)

		h.note("smc", errors.New("no SMC"))
		h.note("disk", nil)

		if want := []string{"reading smc failed: no SMC"}; !slices.Equal(logged, want) {
			t.Fatalf("got %q, want %q", logged, want)
		}
	})
}

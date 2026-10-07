package machine

import (
	"slices"
	"testing"
)

func TestBusy(t *testing.T) {
	t.Run("adds up the time in every active state", func(t *testing.T) {
		got := busy([]float64{1, 2, 3}, []float64{1e9, 2e9, 3e9})

		if want := (busyTime{seconds: 6, cycles: 14e9}); got != want {
			t.Fatalf("got %+v, want %+v", got, want)
		}
	})

	t.Run("when states outnumber the frequencies", func(t *testing.T) {
		t.Run("counts the time in states without a frequency but no cycles", func(t *testing.T) {
			got := busy([]float64{1, 2, 3}, []float64{1e9})

			if want := (busyTime{seconds: 6, cycles: 1e9}); got != want {
				t.Fatalf("got %+v, want %+v", got, want)
			}
		})
	})
}

func TestCPUHz(t *testing.T) {
	kHz := []float64{1344000, 1644000, 4380000}

	t.Run("picks the table in kilohertz with one frequency per active state", func(t *testing.T) {
		got := cpuHz([][]float64{{1308000, 4608000}, kHz}, 3)

		if want := []float64{1.344e9, 1.644e9, 4.38e9}; !slices.Equal(got, want) {
			t.Fatalf("got %v, want %v", got, want)
		}
	})

	t.Run("skips a table in hertz of the same length", func(t *testing.T) {
		got := cpuHz([][]float64{{338e6, 486e6, 1620e6}, kHz}, 3)

		if want := []float64{1.344e9, 1.644e9, 4.38e9}; !slices.Equal(got, want) {
			t.Fatalf("got %v, want %v", got, want)
		}
	})

	t.Run("finds nothing when no table matches the states", func(t *testing.T) {
		if got := cpuHz([][]float64{kHz}, 4); got != nil {
			t.Fatalf("got %v, want nil", got)
		}
	})
}

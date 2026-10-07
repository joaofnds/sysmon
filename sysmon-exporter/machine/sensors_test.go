package machine

import (
	"slices"
	"testing"
)

func TestSensors(t *testing.T) {
	for _, row := range []struct{ key, part string }{
		{"TCMb", "cpu"},
		{"Tp01", "cpu"},
		{"Tg0C", "gpu"},
		{"TPD0", "soc"},
		{"Tm02", "memory"},
		{"TN00", "storage"},
		{"TaLP", "ambient"},
		{"TD20", "display"},
		{"TVD0", "vrm"},
		{"TB0T", "board"},
		{"TW0P", "wireless"},
		{"TUD0", "other"},
	} {
		t.Run("puts "+row.key+" under "+row.part, func(t *testing.T) {
			got := sensors([]smcKey{keyOf(row.key)})

			if want := []sensor{{key: keyOf(row.key), part: row.part}}; !slices.Equal(got, want) {
				t.Fatalf("got %v, want %v", got, want)
			}
		})
	}
}

func TestFans(t *testing.T) {
	t.Run("picks the current speed of each fan", func(t *testing.T) {
		got := fans([]smcKey{keyOf("F0Ac"), keyOf("F0Mx"), keyOf("F1Ac"), keyOf("FNum")})

		want := []fan{{key: keyOf("F0Ac"), number: 0}, {key: keyOf("F1Ac"), number: 1}}
		if !slices.Equal(got, want) {
			t.Fatalf("got %v, want %v", got, want)
		}
	})
}

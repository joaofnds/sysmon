package machine

import (
	"encoding/binary"
	"testing"
)

func TestLoadAverage(t *testing.T) {
	t.Run("divides each average by the fixed-point scale", func(t *testing.T) {
		raw := make([]byte, 24)
		for i, v := range []uint32{2048, 1024, 512} {
			binary.LittleEndian.PutUint32(raw[i*4:], v)
		}
		binary.LittleEndian.PutUint64(raw[16:], 2048)

		got, err := loadAverage(raw)

		if want := [3]float64{1, 0.5, 0.25}; err != nil || got != want {
			t.Fatalf("got %v, %v, want %v", got, err, want)
		}
	})

	t.Run("refuses a value shorter than the struct", func(t *testing.T) {
		if _, err := loadAverage(make([]byte, 12)); err == nil {
			t.Fatal("got no error")
		}
	})
}

func TestBootTime(t *testing.T) {
	t.Run("reads the seconds and microseconds", func(t *testing.T) {
		raw := make([]byte, 16)
		binary.LittleEndian.PutUint64(raw, 1_790_000_000)
		binary.LittleEndian.PutUint32(raw[8:], 500_000)

		got, err := bootTime(raw)

		if want := 1_790_000_000.5; err != nil || got != want {
			t.Fatalf("got %v, %v, want %v", got, err, want)
		}
	})

	t.Run("refuses a value shorter than the struct", func(t *testing.T) {
		if _, err := bootTime(make([]byte, 8)); err == nil {
			t.Fatal("got no error")
		}
	})
}

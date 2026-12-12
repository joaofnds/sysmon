package machine

import "testing"

func TestDiskTotal(t *testing.T) {
	internal := disk{readBytes: 1000, writtenBytes: 500, reads: 10, writes: 5}
	image := disk{readBytes: 200, writtenBytes: 100, reads: 2, writes: 1}

	t.Run("starts from the sum of every disk", func(t *testing.T) {
		var total diskTotal

		got := total.record(map[driverID]disk{1: internal, 2: image})

		want := disk{readBytes: 1200, writtenBytes: 600, reads: 12, writes: 6}
		if got != want {
			t.Fatalf("got %+v, want %+v", got, want)
		}
	})

	t.Run("adds what each disk did since the last reading", func(t *testing.T) {
		var total diskTotal
		total.record(map[driverID]disk{1: internal})

		got := total.record(map[driverID]disk{1: {readBytes: 1300, writtenBytes: 550, reads: 13, writes: 6}})

		want := disk{readBytes: 1300, writtenBytes: 550, reads: 13, writes: 6}
		if got != want {
			t.Fatalf("got %+v, want %+v", got, want)
		}
	})

	t.Run("when a disk goes away", func(t *testing.T) {
		t.Run("keeps what it did in the total", func(t *testing.T) {
			var total diskTotal
			total.record(map[driverID]disk{1: internal, 2: image})

			got := total.record(map[driverID]disk{1: internal})

			want := disk{readBytes: 1200, writtenBytes: 600, reads: 12, writes: 6}
			if got != want {
				t.Fatalf("got %+v, want %+v", got, want)
			}
		})
	})

	t.Run("when a disk appears", func(t *testing.T) {
		t.Run("adds everything it did", func(t *testing.T) {
			var total diskTotal
			total.record(map[driverID]disk{1: internal})

			got := total.record(map[driverID]disk{1: internal, 2: image})

			want := disk{readBytes: 1200, writtenBytes: 600, reads: 12, writes: 6}
			if got != want {
				t.Fatalf("got %+v, want %+v", got, want)
			}
		})
	})

	t.Run("when a disk's own counter shrinks", func(t *testing.T) {
		t.Run("adds nothing for it and counts on from the smaller value", func(t *testing.T) {
			var total diskTotal
			total.record(map[driverID]disk{1: internal})
			total.record(map[driverID]disk{1: {readBytes: 100, writtenBytes: 500, reads: 10, writes: 5}})

			got := total.record(map[driverID]disk{1: {readBytes: 150, writtenBytes: 500, reads: 10, writes: 5}})

			want := disk{readBytes: 1050, writtenBytes: 500, reads: 10, writes: 5}
			if got != want {
				t.Fatalf("got %+v, want %+v", got, want)
			}
		})
	})
}

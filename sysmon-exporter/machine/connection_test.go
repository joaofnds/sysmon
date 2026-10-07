package machine

import (
	"errors"
	"slices"
	"testing"
)

var errBroken = errors.New("broken")

type fakeResource struct {
	opened, closed int
	openErr        error
	use            int
	triedOn        []int
}

func (f *fakeResource) connection() *connection[int] {
	return &connection[int]{
		open: func() (int, error) {
			f.triedOn = append(f.triedOn, f.use)
			if f.openErr != nil {
				return 0, f.openErr
			}
			f.opened++
			return f.opened, nil
		},
		close: func(int) { f.closed++ },
	}
}

// useTimes uses c n times, counting the uses from 1 so triedOn names the uses on which
// c tried to open the resource.
func (f *fakeResource) useTimes(c *connection[int], n int, read func(int) error) {
	for range n {
		f.use++
		_ = c.use(read)
	}
}

func succeed(int) error { return nil }
func fail(int) error    { return errBroken }

// answering returns a read that answers each time with the next of results, and fails
// t when read more times than that.
func answering(t *testing.T, results ...error) func(int) error {
	return func(int) error {
		if len(results) == 0 {
			t.Fatal("read more times than there are answers")
		}
		err := results[0]
		results = results[1:]
		return err
	}
}

func TestConnection(t *testing.T) {
	t.Run("opens on its first use and keeps the resource open", func(t *testing.T) {
		var f fakeResource
		c := f.connection()

		_ = c.use(succeed)
		err := c.use(succeed)

		if err != nil || f.opened != 1 || f.closed != 0 {
			t.Fatalf("got %v, opened %d and closed %d, want opened 1 and closed 0", err, f.opened, f.closed)
		}
	})

	t.Run("passes the open resource to the read", func(t *testing.T) {
		var f fakeResource
		c := f.connection()
		var got int

		_ = c.use(func(r int) error { got = r; return nil })

		if got != 1 {
			t.Fatalf("got %d, want 1", got)
		}
	})

	t.Run("when a read fails", func(t *testing.T) {
		t.Run("closes the resource and opens a new one on the next use", func(t *testing.T) {
			var f fakeResource
			c := f.connection()

			err := c.use(fail)
			_ = c.use(succeed)

			if !errors.Is(err, errBroken) || f.opened != 2 || f.closed != 1 {
				t.Fatalf("got %v, opened %d and closed %d, want %v, opened 2 and closed 1", err, f.opened, f.closed, errBroken)
			}
		})
	})

	t.Run("when reads keep failing", func(t *testing.T) {
		t.Run("opens again after twice as many uses each time", func(t *testing.T) {
			var f fakeResource
			c := f.connection()

			f.useTimes(c, 16, fail)

			if want := []int{1, 2, 4, 8, 16}; !slices.Equal(f.triedOn, want) {
				t.Fatalf("opened on uses %v, want %v", f.triedOn, want)
			}
		})

		t.Run("waits at most 32 uses between opens", func(t *testing.T) {
			var f fakeResource
			c := f.connection()

			f.useTimes(c, 160, fail)

			if want := []int{1, 2, 4, 8, 16, 32, 64, 96, 128, 160}; !slices.Equal(f.triedOn, want) {
				t.Fatalf("opened on uses %v, want %v", f.triedOn, want)
			}
		})

		t.Run("opens on the next use after a failure that follows a read that worked", func(t *testing.T) {
			var f fakeResource
			c := f.connection()

			f.useTimes(c, 6, answering(t, errBroken, errBroken, nil, errBroken, nil))

			if want := []int{1, 2, 4, 6}; !slices.Equal(f.triedOn, want) {
				t.Fatalf("opened on uses %v, want %v", f.triedOn, want)
			}
		})

		t.Run("returns the failure while it waits, without opening or reading", func(t *testing.T) {
			var f fakeResource
			c := f.connection()
			f.useTimes(c, 2, fail)
			read := false

			err := c.use(func(int) error { read = true; return nil })

			if !errors.Is(err, errBroken) || read || f.opened != 2 {
				t.Fatalf("got %v, read %v and opened %d, want %v, no read and opened 2", err, read, f.opened, errBroken)
			}
		})
	})

	t.Run("when opening fails", func(t *testing.T) {
		t.Run("returns the error without reading and tries again on the next use", func(t *testing.T) {
			f := fakeResource{openErr: errBroken}
			c := f.connection()
			read := false

			err := c.use(func(int) error { read = true; return nil })
			f.openErr = nil
			_ = c.use(succeed)

			if !errors.Is(err, errBroken) || read || f.opened != 1 {
				t.Fatalf("got %v, read %v and opened %d, want %v, no read and opened 1", err, read, f.opened, errBroken)
			}
		})

		t.Run("tries again after twice as many uses each time it keeps failing", func(t *testing.T) {
			f := fakeResource{openErr: errBroken}
			c := f.connection()

			f.useTimes(c, 16, succeed)

			if want := []int{1, 2, 4, 8, 16}; !slices.Equal(f.triedOn, want) {
				t.Fatalf("tried to open on uses %v, want %v", f.triedOn, want)
			}
		})
	})

	t.Run("shut closes an open resource once", func(t *testing.T) {
		var f fakeResource
		c := f.connection()
		_ = c.use(succeed)

		c.shut()
		c.shut()

		if f.closed != 1 {
			t.Fatalf("closed %d, want 1", f.closed)
		}
	})
}

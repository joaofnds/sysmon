package machine

import (
	"errors"
	"testing"
)

var errBroken = errors.New("broken")

type fakeResource struct {
	opened, closed int
	openErr        error
}

func (f *fakeResource) connection() *connection[int] {
	return &connection[int]{
		open: func() (int, error) {
			if f.openErr != nil {
				return 0, f.openErr
			}
			f.opened++
			return f.opened, nil
		},
		close: func(int) { f.closed++ },
	}
}

func succeed(int) error { return nil }
func fail(int) error    { return errBroken }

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

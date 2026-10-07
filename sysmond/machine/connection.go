package machine

// connection opens a resource on its first use, and again on the use after one that
// failed, since a connection to the SMC or to IOReport can break, as one can across
// sleep, and would otherwise stay broken until a restart.
type connection[T any] struct {
	open   func() (T, error)
	close  func(T)
	value  T
	opened bool
}

// use runs read on the open resource, opening it first when it is not open. A read that
// fails closes the resource, so the next use opens a new one.
func (c *connection[T]) use(read func(T) error) error {
	if !c.opened {
		v, err := c.open()
		if err != nil {
			return err
		}
		c.value, c.opened = v, true
	}

	if err := read(c.value); err != nil {
		c.shut()
		return err
	}
	return nil
}

// shut closes the resource if it is open.
func (c *connection[T]) shut() {
	if c.opened {
		c.close(c.value)
		var zero T
		c.value, c.opened = zero, false
	}
}

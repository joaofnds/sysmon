package machine

const maxWait = 32

// connection opens a resource on its first use, and again after a use that failed, so a
// connection to the SMC or to IOReport that breaks does not stay broken until a restart.
// After a failure it tries again on the next use, and each further failure in a row
// doubles the uses it lets pass before the next try, up to maxWait, while those uses
// return the failure. A read that works ends the wait. Opening IOReport costs about a
// tenth of a second of CPU, so trying on every use while a failure persists would cost
// more than everything else the collector does.
type connection[T any] struct {
	open     func() (T, error)
	close    func(T)
	value    T
	opened   bool
	wait     int
	waitLeft int
	failure  error
}

// use runs read on the open resource, opening it first when it is not open. A read that
// fails closes the resource, so the next try opens a new one.
func (c *connection[T]) use(read func(T) error) error {
	if c.waitLeft > 0 {
		c.waitLeft--
		return c.failure
	}

	if !c.opened {
		v, err := c.open()
		if err != nil {
			return c.fail(err)
		}
		c.value, c.opened = v, true
	}

	if err := read(c.value); err != nil {
		c.shut()
		return c.fail(err)
	}

	c.wait = 0
	return nil
}

// fail starts a wait twice as long as the last one, up to maxWait uses, and returns err.
func (c *connection[T]) fail(err error) error {
	c.wait = min(max(2*c.wait, 1), maxWait)
	c.waitLeft = c.wait - 1
	c.failure = err
	return err
}

// shut closes the resource if it is open.
func (c *connection[T]) shut() {
	if c.opened {
		c.close(c.value)
		var zero T
		c.value, c.opened = zero, false
	}
}

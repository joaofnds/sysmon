package machine

// health remembers which readings failed on the last sample, so a reading that keeps
// failing is logged when it starts and when it stops rather than on every sample.
type health struct {
	failing map[string]bool
	logf    func(format string, args ...any)
}

func (h *health) note(reading string, err error) {
	if h.failing == nil {
		h.failing = map[string]bool{}
	}
	switch was := h.failing[reading]; {
	case err != nil && !was:
		h.logf("reading %s failed: %v", reading, err)
	case err == nil && was:
		h.logf("reading %s works again", reading)
	}
	h.failing[reading] = err != nil
}

package machine

import "slices"

// busyTime is how long a GPU or a CPU core ran since boot, and how many clock cycles it
// ran for. Cycles over seconds give its mean frequency while it ran.
type busyTime struct {
	seconds, cycles float64
}

// busy adds up the seconds spent in each active performance state, slowest first, and
// the cycles each state's frequency in hz gives them. A state with no frequency counts
// toward the time but not the cycles.
func busy(stateSeconds, hz []float64) busyTime {
	var b busyTime
	for i, s := range stateSeconds {
		b.seconds += s
		if i < len(hz) {
			b.cycles += s * hz[i]
		}
	}
	return b
}

// The device tree lists CPU frequencies in kilohertz and the GPU's in hertz, so a table
// whose fastest entry is under this is in kilohertz.
const maxKHz = 1e7

// cpuHz picks, out of the device tree's frequency tables, the one in kilohertz with a
// frequency for each of a core's active states, and gives it in hertz. It returns nil
// when no table matches.
func cpuHz(tables [][]float64, activeStates int) []float64 {
	for _, t := range tables {
		if len(t) != activeStates || len(t) == 0 || slices.Max(t) >= maxKHz {
			continue
		}
		hz := make([]float64, len(t))
		for i, kHz := range t {
			hz[i] = kHz * 1000
		}
		return hz
	}
	return nil
}

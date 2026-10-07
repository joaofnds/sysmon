package machine

import (
	"encoding/binary"
	"fmt"
)

// loadAverage reads vm.loadavg, a struct loadavg: three 32-bit fixed-point averages over
// 1, 5 and 15 minutes, then, aligned to 8 bytes, the 64-bit scale they are fixed to.
func loadAverage(raw []byte) ([3]float64, error) {
	var averages [3]float64
	if len(raw) < 24 {
		return averages, fmt.Errorf("vm.loadavg is %d bytes, want 24", len(raw))
	}
	scale := float64(binary.LittleEndian.Uint64(raw[16:]))
	for i := range averages {
		averages[i] = float64(binary.LittleEndian.Uint32(raw[i*4:])) / scale
	}
	return averages, nil
}

// bootTime reads kern.boottime, a struct timeval of 64-bit seconds and 32-bit
// microseconds, as seconds since the Unix epoch.
func bootTime(raw []byte) (float64, error) {
	if len(raw) < 12 {
		return 0, fmt.Errorf("kern.boottime is %d bytes, want at least 12", len(raw))
	}
	return float64(binary.LittleEndian.Uint64(raw)) + float64(binary.LittleEndian.Uint32(raw[8:]))/1e6, nil
}

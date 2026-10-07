//go:build learning

package machine

import (
	"bytes"
	"strings"
	"syscall"
	"testing"
)

func TestMachineLearning(t *testing.T) {
	c, err := Open()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(c.Close)

	t.Run("reads every logical CPU", func(t *testing.T) {
		cpus, err := syscall.SysctlUint32("hw.logicalcpu")
		if err != nil {
			t.Fatal(err)
		}

		r, err := c.read()

		if err != nil || len(r.cpus) != int(cpus) {
			t.Fatalf("got %d CPUs, %v, want %d", len(r.cpus), err, cpus)
		}
	})

	t.Run("finds the GPU's frequencies, temperature sensors and fans", func(t *testing.T) {
		if len(c.gpuHz) == 0 || len(c.temperatures) == 0 || len(c.fans) == 0 {
			t.Fatalf("got %d GPU frequencies, %d temperature sensors and %d fans, want some of each",
				len(c.gpuHz), len(c.temperatures), len(c.fans))
		}
	})

	t.Run("reads the power the Mac and its GPU draw", func(t *testing.T) {
		r, err := c.read()

		if err != nil || r.systemWatts <= 0 || r.gpu.energyJoules <= 0 || r.gpu.activeSeconds <= 0 {
			t.Fatalf("got %+v, %v, want system power, GPU energy and GPU time above zero", r, err)
		}
	})

	t.Run("reads memory that adds up to less than the Mac has", func(t *testing.T) {
		r, err := c.read()

		m := r.memory
		if err != nil || m.app <= 0 || m.app+m.wired+m.compressed+m.cached+m.free > m.total {
			t.Fatalf("got %+v, %v", m, err)
		}
	})

	t.Run("writes a page", func(t *testing.T) {
		var b bytes.Buffer

		err := c.Write(&b)

		if err != nil || !strings.Contains(b.String(), "sysmon_temperature_celsius{") {
			t.Fatalf("got %v with\n%s", err, b.String())
		}
	})
}

//go:build learning

package machine

import (
	"bytes"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestMachineLearning(t *testing.T) {
	c, err := New()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(c.Close)
	r := c.read()

	// The subtests below read the parts of the reading, which are nil when it failed.
	if !t.Run("reads every part of the machine", func(t *testing.T) {
		for _, o := range r.outcomes {
			if !o.ok {
				t.Errorf("reading %s failed", o.reading)
			}
		}
	}) {
		return
	}

	t.Run("reads every logical CPU from the ticks and from IOReport", func(t *testing.T) {
		cpus, err := syscall.SysctlUint32("hw.logicalcpu")
		if err != nil {
			t.Fatal(err)
		}

		if len(r.cpus) != int(cpus) || len(r.cores) != int(cpus) {
			t.Fatalf("got %d CPUs from the ticks and %d from IOReport, want %d", len(r.cpus), len(r.cores), cpus)
		}
	})

	t.Run("finds a frequency for every active state of the GPU and of each core", func(t *testing.T) {
		if !r.gpu.hasFrequencies {
			t.Error("found no GPU frequencies")
		}
		for _, core := range r.cores {
			if !core.hasFrequencies {
				t.Errorf("found no frequencies for CPU %d in the %s cluster", core.cpu, core.cluster)
			}
		}
	})

	// The ticks and IOReport count a CPU busy differently, so the two differ, but on an
	// M5 Pro by a factor between 1.1 and 1.35 on every CPU. Listing one cluster's cores
	// against the other cluster's CPUs puts some CPU above 2.5.
	t.Run("lists the cores in the order of the CPUs they run", func(t *testing.T) {
		for i, cpu := range r.cpus {
			ratio := r.cores[i].seconds / (cpu.user + cpu.system + cpu.nice)
			if ratio < 0.9 || ratio > 1.6 {
				t.Errorf("CPU %d ran %.2f times as long by IOReport as by its ticks, want between 0.9 and 1.6", i, ratio)
			}
		}
	})

	t.Run("gives each core a mean frequency between 1 and 5 GHz", func(t *testing.T) {
		for _, core := range r.cores {
			ghz := core.cycles / core.seconds / 1e9
			if ghz < 1 || ghz > 5 {
				t.Errorf("CPU %d in the %s cluster ran at %.2f GHz, want between 1 and 5", core.cpu, core.cluster, ghz)
			}
		}
	})

	t.Run("reads the system power", func(t *testing.T) {
		if !r.smc.hasSystemPower {
			t.Fatal("got no system power")
		}
	})

	t.Run("answers a key the SMC lacks with no value rather than a failed call", func(t *testing.T) {
		sensors := openSensors(t, c)

		_, ok, err := sensors.smc.float(keyOf("ZZZZ"))

		if ok || err != nil {
			t.Fatalf("got ok %v and error %v, want no value and no error", ok, err)
		}
	})

	t.Run("fails a read the SMC answers with an error", func(t *testing.T) {
		sensors := openSensors(t, c)

		_, _, err := sensors.smc.float(keyOf("AOPb"))

		if err == nil {
			t.Fatal("got no error reading the eight-byte AOPb as a four-byte float")
		}
	})

	t.Run("finds temperature sensors and fans", func(t *testing.T) {
		sensors := openSensors(t, c)

		if len(sensors.temperatures) == 0 || len(sensors.fans) == 0 {
			t.Fatalf("got %d temperature sensors and %d fans, want some of each", len(sensors.temperatures), len(sensors.fans))
		}
	})

	t.Run("reads the speed of every fan it found", func(t *testing.T) {
		sensors := openSensors(t, c)

		if len(r.smc.fans) != len(sensors.fans) {
			t.Fatalf("got the speed of %d fans, want all %d", len(r.smc.fans), len(sensors.fans))
		}
	})

	t.Run("reads the power the Mac and its GPU draw", func(t *testing.T) {
		if r.smc.systemWatts <= 0 || r.gpu.energyJoules <= 0 || r.gpu.seconds <= 0 {
			t.Fatalf("got %+v and %+v, want system power, GPU energy and GPU time above zero", r.smc, r.gpu)
		}
	})

	t.Run("reads memory that adds up to less than the Mac has", func(t *testing.T) {
		m := r.memory
		if m.app <= 0 || m.app+m.wired+m.compressed+m.cached+m.free > m.total {
			t.Fatalf("got %+v", m)
		}
	})

	t.Run("reads the load, the boot time and the open files", func(t *testing.T) {
		s := r.system
		if s.load[2] <= 0 || s.bootTime <= 0 || s.bootTime > float64(time.Now().Unix()) || s.openFiles <= 0 || s.openFiles > s.maxFiles {
			t.Fatalf("got %+v", s)
		}
	})

	t.Run("reads the GPU's cores and memory", func(t *testing.T) {
		if g := r.gpuMemory; g.cores <= 0 || g.inUse <= 0 || g.inUse > g.allocated {
			t.Fatalf("got %+v", g)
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

// openSensors returns the SMC c has open, with the sensors and fans it found.
func openSensors(t *testing.T, c *Collector) *smcSensors {
	t.Helper()
	var sensors *smcSensors
	if err := c.smc.use(func(s *smcSensors) error { sensors = s; return nil }); err != nil {
		t.Fatal(err)
	}
	return sensors
}

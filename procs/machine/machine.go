// Package machine reads what the whole Mac uses and how it fares: CPU time per core,
// memory and swap, network and disk traffic, power, GPU, temperatures, fans, battery and
// thermal state.
package machine

/*
#cgo CFLAGS: -Wall
#cgo LDFLAGS: -framework CoreFoundation -framework Foundation -framework IOKit -lIOReport
#include <unistd.h>
#include "machine.h"
*/
import "C"

import (
	"errors"
	"fmt"
	"io"
	"syscall"
)

var systemPowerKey = C.uint32_t(keyOf("PSTR"))

const (
	maxCPUs       = 256
	maxInterfaces = 256
	maxSMCKeys    = 1024
)

// Collector reads the machine through the connections it opened to the SMC and to
// IOReport, and through the sensors and CPU layout it found when it was opened.
type Collector struct {
	smc          *C.smc
	ioreport     *C.ioreport
	clusters     []string
	ticksPerSec  float64
	gpuHz        []float64
	temperatures []sensor
	fans         []fan
}

// Open finds this Mac's CPU clusters, sensors and fans, and opens the SMC and IOReport.
// Close releases them.
func Open() (*Collector, error) {
	clusters, err := cpuClusters()
	if err != nil {
		return nil, err
	}

	hz := make([]float64, 32)
	n := int(C.gpu_frequencies((*C.double)(&hz[0]), C.int(len(hz))))
	if n < 0 {
		return nil, errors.New("no GPU frequencies in the device tree")
	}

	s := C.smc_open()
	if s == nil {
		return nil, errors.New("opening the SMC")
	}
	c := &Collector{smc: s, clusters: clusters, ticksPerSec: float64(C.sysconf(C._SC_CLK_TCK)), gpuHz: hz[:n]}
	c.temperatures = sensors(c.floatKeys('T'))
	c.fans = fans(c.floatKeys('F'))

	c.ioreport = C.ioreport_open()
	if c.ioreport == nil {
		c.Close()
		return nil, errors.New("subscribing to IOReport's GPU channels")
	}
	return c, nil
}

func (c *Collector) Close() {
	if c.ioreport != nil {
		C.ioreport_close(c.ioreport)
	}
	C.smc_close(c.smc)
}

func (c *Collector) floatKeys(first byte) []smcKey {
	keys := make([]C.uint32_t, maxSMCKeys)
	n := int(C.smc_float_keys(c.smc, C.char(first), &keys[0], maxSMCKeys))
	found := make([]smcKey, 0, max(n, 0))
	for _, k := range keys[:max(n, 0)] {
		found = append(found, smcKey(k))
	}
	return found
}

// cpuClusters names the cluster of each logical CPU. macOS numbers the CPUs of its
// slowest cluster first, so the highest performance level comes first.
func cpuClusters() ([]string, error) {
	levels, err := syscall.SysctlUint32("hw.nperflevels")
	if err != nil {
		return nil, fmt.Errorf("reading hw.nperflevels: %w", err)
	}

	var clusters []string
	for level := int(levels) - 1; level >= 0; level-- {
		name, err := syscall.Sysctl(fmt.Sprintf("hw.perflevel%d.name", level))
		if err != nil {
			return nil, fmt.Errorf("reading the name of performance level %d: %w", level, err)
		}
		cpus, err := syscall.SysctlUint32(fmt.Sprintf("hw.perflevel%d.logicalcpu", level))
		if err != nil {
			return nil, fmt.Errorf("reading the CPUs of performance level %d: %w", level, err)
		}
		for range cpus {
			clusters = append(clusters, clusterLabel(name))
		}
	}
	return clusters, nil
}

// Write reads the machine once and writes it in the Prometheus text format.
func (c *Collector) Write(w io.Writer) error {
	r, err := c.read()
	if err != nil {
		return err
	}

	r.write(w)
	return nil
}

func (c *Collector) read() (reading, error) {
	var r reading

	ticks := make([]C.cpu_ticks, maxCPUs)
	n := int(C.read_cpu_ticks(&ticks[0], maxCPUs))
	if n != len(c.clusters) {
		return r, fmt.Errorf("read the ticks of %d CPUs, want %d", n, len(c.clusters))
	}
	for i, t := range ticks[:n] {
		r.cpus = append(r.cpus, cpuSeconds{
			cluster: c.clusters[i],
			user:    float64(t.user) / c.ticksPerSec,
			system:  float64(t.system) / c.ticksPerSec,
			idle:    float64(t.idle) / c.ticksPerSec,
			nice:    float64(t.nice) / c.ticksPerSec,
		})
	}

	var m C.memory_bytes
	if C.read_memory(&m) != 0 {
		return r, errors.New("reading memory and swap")
	}
	r.memory = memory{
		total: float64(m.total), app: float64(m.app), wired: float64(m.wired),
		compressed: float64(m.compressed), cached: float64(m.cached), free: float64(m.free),
		swapTotal: float64(m.swap_total), swapUsed: float64(m.swap_used),
		swappedIn: float64(m.swapped_in), swappedOut: float64(m.swapped_out),
	}

	interfaces := make([]C.interface_bytes, maxInterfaces)
	n = int(C.read_interfaces(&interfaces[0], maxInterfaces))
	if n < 0 {
		return r, errors.New("reading the network interfaces")
	}
	for _, i := range interfaces[:n] {
		if i.received == 0 && i.sent == 0 {
			continue
		}
		r.interfaces = append(r.interfaces, interfaceBytes{
			name: C.GoString(&i.name[0]), received: float64(i.received), sent: float64(i.sent),
		})
	}

	var d C.disk_counters
	if C.read_disks(&d) != 0 {
		return r, errors.New("reading the disks")
	}
	r.disk = disk{readBytes: float64(d.read_bytes), writtenBytes: float64(d.written_bytes), reads: float64(d.reads), writes: float64(d.writes)}

	var power C.float
	if C.smc_read_float(c.smc, systemPowerKey, &power) != 0 {
		return r, errors.New("reading the system power from the SMC")
	}
	r.systemWatts = float64(power)

	var s C.ioreport_sample
	if C.ioreport_read(c.ioreport, &s) != 0 {
		return r, errors.New("sampling IOReport")
	}
	r.gpu = c.gpuOf(s)

	for _, t := range c.temperatures {
		var v C.float
		if C.smc_read_float(c.smc, C.uint32_t(t.key), &v) != 0 || v <= 0 {
			continue
		}
		r.temperatures = append(r.temperatures, temperature{sensor: t, celsius: float64(v)})
	}

	for _, f := range c.fans {
		var v C.float
		if C.smc_read_float(c.smc, C.uint32_t(f.key), &v) != 0 {
			return r, fmt.Errorf("reading the speed of fan %d", f.number)
		}
		r.fans = append(r.fans, fanSpeed{fan: f, rpm: float64(v)})
	}

	var b C.battery_state
	if C.read_battery(&b) != 0 {
		return r, errors.New("reading the battery")
	}
	r.battery = battery{present: b.present != 0, charging: b.charging != 0, percent: float64(b.percent)}

	r.thermalState = int(C.read_thermal_state())
	return r, nil
}

func (c *Collector) gpuOf(s C.ioreport_sample) gpu {
	g := gpu{energyJoules: float64(s.gpu_energy_joules)}
	for state := 1; state < int(s.gpu_states); state++ {
		seconds := float64(s.gpu_state_seconds[state])
		g.activeSeconds += seconds
		if state <= len(c.gpuHz) {
			g.cycles += seconds * c.gpuHz[state-1]
		}
	}
	return g
}

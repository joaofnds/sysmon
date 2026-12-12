// Package machine reads what the whole Mac uses and how it fares: CPU time and frequency
// per core, memory and swap, network and disk traffic, power, GPU, temperatures, fans,
// battery, load and thermal state.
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
	"log"
	"syscall"
)

var systemPowerKey = keyOf("PSTR")

const (
	maxCPUs       = 256
	maxInterfaces = 256
	maxDisks      = 64
	maxSMCKeys    = 1024
	maxTables     = 64
)

// Collector reads the machine. Each reading succeeds or fails on its own, so a sensor
// that stops answering leaves the rest of the page served. It opens the SMC and
// IOReport when it first reads them, and again after a read of them fails, trying less
// often while the failure persists.
type Collector struct {
	clusters    []string
	ticksPerSec float64
	model, chip string
	smc         connection[*smcSensors]
	ioreport    connection[*ioreportChannels]
	disks       diskTotal
	health      health
}

// smcSensors is an open SMC with the temperature sensors and fans it had when opened.
type smcSensors struct {
	smc          appleSMC
	temperatures []sensor
	fans         []fan
}

// appleSMC is an open connection to the SMC.
type appleSMC struct {
	connection *C.smc
}

// ioreportChannels is an IOReport subscription with the frequencies of the GPU's and
// each CPU cluster's performance states, from the device tree.
type ioreportChannels struct {
	ioreport *C.ioreport
	gpuHz    []float64
	cpuKHz   [][]float64
}

// New finds this Mac's CPU clusters. It fails on a Mac without them, such as one with
// an Intel chip.
func New() (*Collector, error) {
	clusters, err := cpuClusters()
	if err != nil {
		return nil, err
	}
	model, _ := syscall.Sysctl("hw.model")
	chip, _ := syscall.Sysctl("machdep.cpu.brand_string")
	return &Collector{
		clusters:    clusters,
		ticksPerSec: float64(C.sysconf(C._SC_CLK_TCK)),
		model:       model,
		chip:        chip,
		smc:         connection[*smcSensors]{open: openSMC, close: func(s *smcSensors) { C.smc_close(s.smc.connection) }},
		ioreport:    connection[*ioreportChannels]{open: openIOReport, close: func(r *ioreportChannels) { C.ioreport_close(r.ioreport) }},
		health:      health{logf: func(format string, args ...any) { log.Printf("machine: "+format, args...) }},
	}, nil
}

// Close releases the SMC and IOReport.
func (c *Collector) Close() {
	c.smc.shut()
	c.ioreport.shut()
}

func openSMC() (*smcSensors, error) {
	s := C.smc_open()
	if s == nil {
		return nil, errors.New("opening the SMC")
	}

	temperatures, listedTemperatures := floatKeys(s, 'T')
	fanKeys, listedFans := floatKeys(s, 'F')
	if err := errors.Join(listedTemperatures, listedFans); err != nil {
		C.smc_close(s)
		return nil, err
	}

	return &smcSensors{smc: appleSMC{connection: s}, temperatures: sensors(temperatures), fans: fans(fanKeys)}, nil
}

func floatKeys(s *C.smc, first byte) ([]smcKey, error) {
	keys := make([]C.uint32_t, maxSMCKeys)
	n := int(C.smc_float_keys(s, C.char(first), &keys[0], maxSMCKeys))
	if n < 0 {
		return nil, fmt.Errorf("listing the SMC's %c keys", first)
	}

	found := make([]smcKey, 0, n)
	for _, k := range keys[:n] {
		found = append(found, smcKey(k))
	}
	return found, nil
}

func openIOReport() (*ioreportChannels, error) {
	r := C.ioreport_open()
	if r == nil {
		return nil, errors.New("subscribing to IOReport's channels")
	}

	hz := make([]float64, C.max_states)
	n := int(C.gpu_frequencies((*C.double)(&hz[0]), C.int(len(hz))))
	channels := &ioreportChannels{ioreport: r, gpuHz: hz[:max(n, 0)]}

	tables := make([]C.frequency_table, maxTables)
	n = int(C.sram_frequency_tables(&tables[0], maxTables))
	for _, t := range tables[:max(n, 0)] {
		kHz := make([]float64, t.count)
		for i := range kHz {
			kHz[i] = float64(t.frequencies[i])
		}
		channels.cpuKHz = append(channels.cpuKHz, kHz)
	}
	return channels, nil
}

// cpuClusters names the cluster of each logical CPU. macOS numbers the CPUs of its
// slowest cluster first, the last performance level, so the levels are walked from the
// last to the first.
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

// Write reads the machine once and writes in the Prometheus text format every reading
// that succeeded. It fails only when every reading failed.
func (c *Collector) Write(w io.Writer) error {
	r := c.read()
	if r.allFailed() {
		return errors.New("every reading of the machine failed")
	}

	r.write(w)
	return nil
}

func (c *Collector) read() reading {
	r := reading{model: c.model, chip: c.chip, clusters: c.clusters}
	note := func(name string, err error) {
		c.health.note(name, err)
		r.outcomes = append(r.outcomes, outcome{reading: name, ok: err == nil})
	}

	note("cpu", c.readCPUs(&r))
	note("memory", readMemory(&r))
	note("network", readInterfaces(&r))
	note("disk", c.readDisks(&r))
	note("smc", c.smc.use(func(s *smcSensors) error {
		smc, err := readSMC(s.smc, s.temperatures, s.fans)
		r.smc = smc
		return err
	}))
	note("ioreport", c.ioreport.use(func(i *ioreportChannels) error { return c.readIOReport(i, &r) }))
	note("gpu", readGPU(&r))
	note("battery", readBattery(&r))
	note("system", readSystem(&r))
	r.thermalState = int(C.read_thermal_state())
	return r
}

func (c *Collector) readCPUs(r *reading) error {
	ticks := make([]C.cpu_ticks, maxCPUs)
	n := int(C.read_cpu_ticks(&ticks[0], maxCPUs))
	if n != len(c.clusters) {
		return fmt.Errorf("read the ticks of %d CPUs, want %d", n, len(c.clusters))
	}
	r.cpus = make([]cpuSeconds, 0, n)
	for i, t := range ticks[:n] {
		r.cpus = append(r.cpus, cpuSeconds{
			cluster: c.clusters[i],
			user:    float64(t.user) / c.ticksPerSec,
			system:  float64(t.system) / c.ticksPerSec,
			idle:    float64(t.idle) / c.ticksPerSec,
			nice:    float64(t.nice) / c.ticksPerSec,
		})
	}
	return nil
}

func readMemory(r *reading) error {
	var m C.memory_bytes
	if C.read_memory(&m) != 0 {
		return errors.New("reading memory and swap")
	}
	r.memory = &memory{
		total: float64(m.total), app: float64(m.app), wired: float64(m.wired),
		compressed: float64(m.compressed), cached: float64(m.cached), free: float64(m.free),
		swapTotal: float64(m.swap_total), swapUsed: float64(m.swap_used),
		swappedIn: float64(m.swapped_in), swappedOut: float64(m.swapped_out),
		pageIns: float64(m.page_ins), pagedOut: float64(m.paged_out),
		compressions: float64(m.compressions), decompressions: float64(m.decompressions),
		pressure: pressureOf(int(m.pressure_level)),
	}
	return nil
}

func readInterfaces(r *reading) error {
	interfaces := make([]C.interface_counters, maxInterfaces)
	n := int(C.read_interfaces(&interfaces[0], maxInterfaces))
	if n < 0 {
		return errors.New("reading the network interfaces")
	}
	r.interfaces = []interfaceCounters{}
	for _, i := range interfaces[:n] {
		if i.received == 0 && i.sent == 0 {
			continue
		}
		r.interfaces = append(r.interfaces, interfaceCounters{
			name: C.GoString(&i.name[0]), received: float64(i.received), sent: float64(i.sent),
			packetsReceived: float64(i.packets_received), packetsSent: float64(i.packets_sent),
			receiveErrors: float64(i.receive_errors), sendErrors: float64(i.send_errors),
		})
	}
	return nil
}

func (c *Collector) readDisks(r *reading) error {
	disks := make([]C.disk_counters, maxDisks)
	n := int(C.read_disks(&disks[0], maxDisks))
	if n < 0 {
		return errors.New("reading the disks")
	}

	drivers := make(map[driverID]disk, n)
	for _, d := range disks[:n] {
		drivers[driverID(d.id)] = disk{
			readBytes: float64(d.read_bytes), writtenBytes: float64(d.written_bytes),
			reads: float64(d.reads), writes: float64(d.writes),
			readSeconds: float64(d.read_nanoseconds) / 1e9, writeSeconds: float64(d.write_nanoseconds) / 1e9,
			readErrors: float64(d.read_errors), writeErrors: float64(d.write_errors),
		}
	}
	total := c.disks.record(drivers)
	r.disk = &total
	return nil
}

// keyReader reads a key of type flt from the SMC. ok is false when the SMC has no value
// for the key, and err is set when the call to the SMC failed.
type keyReader interface {
	float(key smcKey) (value float64, ok bool, err error)
}

func (s appleSMC) float(key smcKey) (float64, bool, error) {
	var v C.float
	switch C.smc_read_float(s.connection, C.uint32_t(key), &v) {
	case C.smc_value:
		return float64(v), true, nil
	case C.smc_no_value:
		return 0, false, nil
	case C.smc_error:
		return 0, false, fmt.Errorf("the SMC answered a read of %s with an error", key)
	default:
		return 0, false, fmt.Errorf("calling the SMC to read %s", key)
	}
}

// readSMC fails when a call to the SMC fails, since that means the connection broke. A
// key the SMC has no value for is left out, as some sensors and fans are listed with no
// value behind them and a chip's SMC may lack the system power.
func readSMC(smc keyReader, temperatures []sensor, fans []fan) (*smcReading, error) {
	var r smcReading
	power, ok, err := smc.float(systemPowerKey)
	if err != nil {
		return nil, err
	}
	r.systemWatts, r.hasSystemPower = power, ok

	for _, t := range temperatures {
		v, ok, err := smc.float(t.key)
		if err != nil {
			return nil, err
		}
		if ok && v > 0 {
			r.temperatures = append(r.temperatures, temperature{sensor: t, celsius: v})
		}
	}

	for _, f := range fans {
		v, ok, err := smc.float(f.key)
		if err != nil {
			return nil, err
		}
		if ok {
			r.fans = append(r.fans, fanSpeed{fan: f, rpm: v})
		}
	}

	return &r, nil
}

func (c *Collector) readIOReport(i *ioreportChannels, r *reading) error {
	var s C.ioreport_sample
	if C.ioreport_read(i.ioreport, &s) != 0 {
		return errors.New("sampling IOReport")
	}

	r.gpu = &gpu{
		energyJoules:   float64(s.gpu_energy_joules),
		busyTime:       busy(secondsOf(s.gpu), i.gpuHz),
		hasFrequencies: len(i.gpuHz) > 0,
	}

	// IOReport lists the cores in the order macOS numbers the logical CPUs, so a core
	// takes the cluster of the CPU with its index.
	if int(s.core_count) != len(c.clusters) {
		return nil
	}
	for n, states := range s.cores[:s.core_count] {
		seconds := secondsOf(states)
		hz := cpuHz(i.cpuKHz, len(seconds))
		r.cores = append(r.cores, core{cpu: n, cluster: c.clusters[n], busyTime: busy(seconds, hz), hasFrequencies: hz != nil})
	}
	return nil
}

func secondsOf(a C.active_states) []float64 {
	seconds := make([]float64, a.count)
	for i := range seconds {
		seconds[i] = float64(a.seconds[i])
	}
	return seconds
}

func readGPU(r *reading) error {
	var g C.gpu_info
	if C.read_gpu(&g) != 0 {
		return errors.New("reading the GPU's statistics")
	}
	r.gpuMemory = &gpuMemory{inUse: float64(g.in_use_bytes), allocated: float64(g.allocated_bytes), cores: int(g.cores)}
	return nil
}

func readBattery(r *reading) error {
	var b C.battery_state
	if C.read_battery(&b) != 0 {
		return errors.New("reading the battery")
	}
	r.battery = &battery{
		present: b.present != 0, charging: b.charging != 0, percent: float64(b.percent),
		hasHealth: b.has_health != 0, cycles: float64(b.cycles),
		designMAh: float64(b.design_mah), fullMAh: float64(b.full_mah),
		volts: float64(b.volts), amps: float64(b.amps),
		adapterConnected: b.adapter_connected != 0, adapterWatts: float64(b.adapter_watts),
	}
	return nil
}

func readSystem(r *reading) error {
	raw, err := sysctlRaw("vm.loadavg")
	if err != nil {
		return err
	}
	load, err := loadAverage(raw)
	if err != nil {
		return err
	}
	if raw, err = sysctlRaw("kern.boottime"); err != nil {
		return err
	}
	boot, err := bootTime(raw)
	if err != nil {
		return err
	}
	files, err := syscall.SysctlUint32("kern.num_files")
	if err != nil {
		return fmt.Errorf("reading kern.num_files: %w", err)
	}
	maxFiles, err := syscall.SysctlUint32("kern.maxfiles")
	if err != nil {
		return fmt.Errorf("reading kern.maxfiles: %w", err)
	}
	r.system = &system{load: load, bootTime: boot, openFiles: float64(files), maxFiles: float64(maxFiles)}
	return nil
}

// sysctlRaw reads a sysctl's bytes. syscall.Sysctl returns them as a string and drops a
// trailing zero byte, so a struct whose last byte is zero comes back one byte short.
// Putting a zero byte back gives the struct in full either way, with at most one byte
// past its end.
func sysctlRaw(name string) ([]byte, error) {
	v, err := syscall.Sysctl(name)
	if err != nil {
		return nil, fmt.Errorf("reading %s: %w", name, err)
	}
	return append([]byte(v), 0), nil
}

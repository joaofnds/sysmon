package machine

import (
	"io"
	"strconv"
	"strings"

	"sysmon-exporter/prom"
)

// reading is one sample of the machine. A part whose reading failed is nil and left off
// the page.
type reading struct {
	model, chip  string
	clusters     []string
	outcomes     []outcome
	cpus         []cpuSeconds
	cores        []core
	memory       *memory
	interfaces   []interfaceCounters
	disk         *disk
	smc          *smcReading
	gpu          *gpu
	gpuMemory    *gpuMemory
	battery      *battery
	system       *system
	thermalState int
}

type outcome struct {
	reading string
	ok      bool
}

func (r reading) allFailed() bool {
	for _, o := range r.outcomes {
		if o.ok {
			return false
		}
	}
	return true
}

type cpuSeconds struct {
	cluster                  string
	user, system, idle, nice float64
}

type core struct {
	cpu     int
	cluster string
	busyTime
	hasFrequencies bool
}

type memory struct {
	total, app, wired, compressed, cached, free float64
	swapTotal, swapUsed, swappedIn, swappedOut  float64
	pageIns, pagedOut                           float64
	compressions, decompressions                float64
	pressure                                    int
}

// pressureOf turns kern.memorystatus_vm_pressure_level, which is 1, 2 or 4, into 0 for
// normal, 1 for warning and 2 for critical.
func pressureOf(level int) int {
	switch level {
	case 2:
		return 1
	case 4:
		return 2
	default:
		return 0
	}
}

type interfaceCounters struct {
	name                         string
	received, sent               float64
	packetsReceived, packetsSent float64
	receiveErrors, sendErrors    float64
}

type disk struct {
	readBytes, writtenBytes, reads, writes float64
	readSeconds, writeSeconds              float64
	readErrors, writeErrors                float64
}

type smcReading struct {
	systemWatts    float64
	hasSystemPower bool
	temperatures   []temperature
	fans           []fanSpeed
}

type gpu struct {
	energyJoules float64
	busyTime
	hasFrequencies bool
}

type gpuMemory struct {
	inUse, allocated float64
	cores            int
}

type temperature struct {
	sensor
	celsius float64
}

type fanSpeed struct {
	fan
	rpm float64
}

type battery struct {
	present, charging bool
	percent           float64
	hasHealth         bool
	cycles            float64
	designMAh         float64
	fullMAh           float64
	volts, amps       float64
	adapterConnected  bool
	adapterWatts      float64
}

type system struct {
	load                [3]float64
	bootTime            float64
	openFiles, maxFiles float64
}

func clusterLabel(perflevelName string) string {
	return strings.ToLower(perflevelName)
}

func (r reading) write(w io.Writer) {
	prom.Family(w, "sysmon_machine_info", prom.Gauge, "The Mac's model and chip.")
	prom.Sample(w, "sysmon_machine_info", prom.Labels{{"model", r.model}, {"chip", r.chip}}, 1)
	prom.Family(w, "sysmon_machine_reading_ok", prom.Gauge, "1 when the reading of this part of the machine succeeded on the last sample, else 0.")
	for _, o := range r.outcomes {
		prom.Sample(w, "sysmon_machine_reading_ok", prom.Labels{{"reading", o.reading}}, boolNumber(o.ok))
	}
	if len(r.clusters) > 0 {
		writeClusters(w, r.clusters)
	}

	if r.cpus != nil {
		writeCPUs(w, r.cpus)
	}
	if r.cores != nil {
		writeCores(w, r.cores)
	}
	if r.memory != nil {
		writeMemory(w, r.memory)
	}
	if r.interfaces != nil {
		writeInterfaces(w, r.interfaces)
	}
	if r.disk != nil {
		writeDisk(w, r.disk)
	}
	if r.smc != nil {
		writeSMC(w, r.smc)
	}
	if r.gpu != nil {
		writeGPU(w, r.gpu)
	}
	if r.gpuMemory != nil {
		prom.Single(w, "sysmon_gpu_cores", prom.Gauge, "GPU cores the chip has.", float64(r.gpuMemory.cores))
		prom.Family(w, "sysmon_gpu_memory_bytes", prom.Gauge, "Memory the GPU holds: allocated is what it set aside, in_use what it uses of that.")
		prom.Sample(w, "sysmon_gpu_memory_bytes", prom.Labels{{"kind", "in_use"}}, r.gpuMemory.inUse)
		prom.Sample(w, "sysmon_gpu_memory_bytes", prom.Labels{{"kind", "allocated"}}, r.gpuMemory.allocated)
	}
	if r.battery != nil && r.battery.present {
		writeBattery(w, r.battery)
	}
	if r.system != nil {
		writeSystem(w, r.system)
	}
	prom.Single(w, "sysmon_thermal_state", prom.Gauge, "macOS's thermal state: 0 nominal, 1 fair, 2 serious, 3 critical.", float64(r.thermalState))
}

func writeClusters(w io.Writer, clusters []string) {
	var names []string
	counts := map[string]int{}
	for _, c := range clusters {
		if counts[c] == 0 {
			names = append(names, c)
		}
		counts[c]++
	}
	prom.Family(w, "sysmon_cpu_cores", prom.Gauge, "CPU cores in each cluster.")
	for _, name := range names {
		prom.Sample(w, "sysmon_cpu_cores", prom.Labels{{"cluster", name}}, float64(counts[name]))
	}
}

func writeCPUs(w io.Writer, cpus []cpuSeconds) {
	prom.Family(w, "sysmon_cpu_seconds_total", prom.Counter, "CPU time of each core since boot, by what it ran.")
	for i, c := range cpus {
		for _, m := range []struct {
			mode    string
			seconds float64
		}{{"user", c.user}, {"system", c.system}, {"idle", c.idle}, {"nice", c.nice}} {
			prom.Sample(w, "sysmon_cpu_seconds_total", prom.Labels{{"cpu", strconv.Itoa(i)}, {"cluster", c.cluster}, {"mode", m.mode}}, m.seconds)
		}
	}
}

func writeCores(w io.Writer, cores []core) {
	prom.Family(w, "sysmon_cpu_active_seconds_total", prom.Counter, "Time each core spent running since boot, as IOReport counts it.")
	for _, c := range cores {
		prom.Sample(w, "sysmon_cpu_active_seconds_total", coreLabels(c), c.seconds)
	}
	prom.Family(w, "sysmon_cpu_cycles_total", prom.Counter, "Clock cycles of each core since boot. Over the active seconds they give its mean frequency while running.")
	for _, c := range cores {
		if c.hasFrequencies {
			prom.Sample(w, "sysmon_cpu_cycles_total", coreLabels(c), c.cycles)
		}
	}
}

func coreLabels(c core) prom.Labels {
	return prom.Labels{{"cpu", strconv.Itoa(c.cpu)}, {"cluster", c.cluster}}
}

func writeMemory(w io.Writer, m *memory) {
	prom.Single(w, "sysmon_memory_total_bytes", prom.Gauge, "Memory this Mac has.", m.total)
	prom.Family(w, "sysmon_memory_bytes", prom.Gauge, "Memory by what holds it, as Activity Monitor splits it.")
	for _, k := range []struct {
		kind  string
		bytes float64
	}{
		{"app", m.app}, {"wired", m.wired}, {"compressed", m.compressed},
		{"cached", m.cached}, {"free", m.free},
	} {
		prom.Sample(w, "sysmon_memory_bytes", prom.Labels{{"kind", k.kind}}, k.bytes)
	}
	prom.Single(w, "sysmon_swap_total_bytes", prom.Gauge, "Swap space macOS has set aside on disk.", m.swapTotal)
	prom.Single(w, "sysmon_swap_used_bytes", prom.Gauge, "Swap space in use.", m.swapUsed)
	prom.Single(w, "sysmon_swap_in_bytes_total", prom.Counter, "Memory read back from swap since boot.", m.swappedIn)
	prom.Single(w, "sysmon_swap_out_bytes_total", prom.Counter, "Memory written out to swap since boot.", m.swappedOut)
	prom.Single(w, "sysmon_memory_pageins_total", prom.Counter, "Requests to read memory in from disk since boot, each for one page or more.", m.pageIns)
	prom.Single(w, "sysmon_memory_paged_out_bytes_total", prom.Counter, "Memory written out to disk since boot.", m.pagedOut)
	prom.Single(w, "sysmon_memory_compressions_total", prom.Counter, "Pages compressed since boot.", m.compressions)
	prom.Single(w, "sysmon_memory_decompressions_total", prom.Counter, "Pages decompressed since boot.", m.decompressions)
	prom.Single(w, "sysmon_memory_pressure", prom.Gauge, "macOS's memory pressure: 0 normal, 1 warning, 2 critical.", float64(m.pressure))
}

func writeInterfaces(w io.Writer, interfaces []interfaceCounters) {
	for _, f := range []struct {
		name, help string
		value      func(interfaceCounters) float64
	}{
		{"sysmon_network_received_bytes_total", "Bytes received", func(i interfaceCounters) float64 { return i.received }},
		{"sysmon_network_sent_bytes_total", "Bytes sent", func(i interfaceCounters) float64 { return i.sent }},
		{"sysmon_network_received_packets_total", "Packets received", func(i interfaceCounters) float64 { return i.packetsReceived }},
		{"sysmon_network_sent_packets_total", "Packets sent", func(i interfaceCounters) float64 { return i.packetsSent }},
		{"sysmon_network_receive_errors_total", "Errors receiving", func(i interfaceCounters) float64 { return i.receiveErrors }},
		{"sysmon_network_send_errors_total", "Errors sending", func(i interfaceCounters) float64 { return i.sendErrors }},
	} {
		prom.Family(w, f.name, prom.Counter, f.help+" on each interface other than loopback.")
		for _, i := range interfaces {
			prom.Sample(w, f.name, prom.Labels{{"interface", i.name}}, f.value(i))
		}
	}
}

func writeDisk(w io.Writer, d *disk) {
	prom.Single(w, "sysmon_disk_read_bytes_total", prom.Counter, "Bytes read from every disk since boot.", d.readBytes)
	prom.Single(w, "sysmon_disk_written_bytes_total", prom.Counter, "Bytes written to every disk since boot.", d.writtenBytes)
	prom.Single(w, "sysmon_disk_reads_total", prom.Counter, "Read operations on every disk since boot.", d.reads)
	prom.Single(w, "sysmon_disk_writes_total", prom.Counter, "Write operations on every disk since boot.", d.writes)
	prom.Single(w, "sysmon_disk_read_seconds_total", prom.Counter, "Time every disk spent on reads since boot. Over the reads it gives the mean read latency.", d.readSeconds)
	prom.Single(w, "sysmon_disk_write_seconds_total", prom.Counter, "Time every disk spent on writes since boot. Over the writes it gives the mean write latency.", d.writeSeconds)
	prom.Single(w, "sysmon_disk_read_errors_total", prom.Counter, "Reads that failed on every disk since boot.", d.readErrors)
	prom.Single(w, "sysmon_disk_write_errors_total", prom.Counter, "Writes that failed on every disk since boot.", d.writeErrors)
}

func writeSMC(w io.Writer, s *smcReading) {
	if s.hasSystemPower {
		prom.Single(w, "sysmon_system_power_watts", prom.Gauge, "Power the whole Mac draws, as the SMC measures it.", s.systemWatts)
	}
	prom.Family(w, "sysmon_temperature_celsius", prom.Gauge, "Each temperature sensor of the SMC, with the part of the Mac it measures.")
	for _, t := range s.temperatures {
		prom.Sample(w, "sysmon_temperature_celsius", prom.Labels{{"sensor", t.key.String()}, {"part", t.part}}, t.celsius)
	}
	prom.Family(w, "sysmon_fan_rpm", prom.Gauge, "Speed of each fan.")
	for _, f := range s.fans {
		prom.Sample(w, "sysmon_fan_rpm", prom.Labels{{"fan", strconv.Itoa(f.number)}}, f.rpm)
	}
}

func writeGPU(w io.Writer, g *gpu) {
	prom.Single(w, "sysmon_gpu_energy_joules_total", prom.Counter, "Energy the GPU used since boot.", g.energyJoules)
	prom.Single(w, "sysmon_gpu_active_seconds_total", prom.Counter, "Time the GPU spent running since boot.", g.seconds)
	if g.hasFrequencies {
		prom.Single(w, "sysmon_gpu_cycles_total", prom.Counter, "GPU clock cycles since boot. Over the active seconds they give the mean frequency while running.", g.cycles)
	}
}

func writeBattery(w io.Writer, b *battery) {
	prom.Single(w, "sysmon_battery_charge_percent", prom.Gauge, "Charge of the battery.", b.percent)
	prom.Single(w, "sysmon_battery_charging", prom.Gauge, "1 while the battery charges, else 0.", boolNumber(b.charging))
	if b.hasHealth {
		prom.Single(w, "sysmon_battery_cycles", prom.Gauge, "Charge cycles the battery has been through.", b.cycles)
		prom.Family(w, "sysmon_battery_capacity_mah", prom.Gauge, "What the battery holds when full now, and what it was designed to hold.")
		prom.Sample(w, "sysmon_battery_capacity_mah", prom.Labels{{"kind", "full"}}, b.fullMAh)
		prom.Sample(w, "sysmon_battery_capacity_mah", prom.Labels{{"kind", "design"}}, b.designMAh)
		prom.Single(w, "sysmon_battery_volts", prom.Gauge, "Voltage of the battery.", b.volts)
		prom.Single(w, "sysmon_battery_amps", prom.Gauge, "Current into the battery, negative while it drains.", b.amps)
	}
	prom.Single(w, "sysmon_power_adapter_connected", prom.Gauge, "1 while a power adapter is plugged in, else 0.", boolNumber(b.adapterConnected))
	if b.adapterConnected && b.adapterWatts > 0 {
		prom.Single(w, "sysmon_power_adapter_watts", prom.Gauge, "Power the plugged-in adapter is rated for.", b.adapterWatts)
	}
}

func writeSystem(w io.Writer, s *system) {
	prom.Family(w, "sysmon_load_average", prom.Gauge, "Work running or waiting for a CPU, averaged over each period.")
	for i, period := range []string{"1m", "5m", "15m"} {
		prom.Sample(w, "sysmon_load_average", prom.Labels{{"period", period}}, s.load[i])
	}
	prom.Single(w, "sysmon_boot_time_seconds", prom.Gauge, "When macOS last booted, in seconds since the Unix epoch.", s.bootTime)
	prom.Single(w, "sysmon_open_files", prom.Gauge, "Files open across every process.", s.openFiles)
	prom.Single(w, "sysmon_open_files_limit", prom.Gauge, "Files macOS lets every process open together.", s.maxFiles)
}

func boolNumber(b bool) float64 {
	if b {
		return 1
	}
	return 0
}

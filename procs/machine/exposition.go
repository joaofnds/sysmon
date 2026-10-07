package machine

import (
	"io"
	"strconv"
	"strings"

	"sysmon-procs/prom"
)

type reading struct {
	cpus         []cpuSeconds
	memory       memory
	interfaces   []interfaceBytes
	disk         disk
	systemWatts  float64
	gpu          gpu
	temperatures []temperature
	fans         []fanSpeed
	battery      battery
	thermalState int
}

type cpuSeconds struct {
	cluster                  string
	user, system, idle, nice float64
}

type memory struct {
	total, app, wired, compressed, cached, free float64
	swapTotal, swapUsed, swappedIn, swappedOut  float64
}

type interfaceBytes struct {
	name           string
	received, sent float64
}

type disk struct {
	readBytes, writtenBytes, reads, writes float64
}

type gpu struct {
	energyJoules, activeSeconds, cycles float64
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
}

func clusterLabel(perflevelName string) string {
	return strings.ToLower(perflevelName)
}

func (r reading) write(w io.Writer) {
	prom.Family(w, "sysmon_cpu_seconds_total", prom.Counter, "CPU time of each core since boot, by what it ran.")
	for i, c := range r.cpus {
		for _, m := range []struct {
			mode    string
			seconds float64
		}{{"user", c.user}, {"system", c.system}, {"idle", c.idle}, {"nice", c.nice}} {
			prom.Sample(w, "sysmon_cpu_seconds_total", prom.Labels{{"cpu", strconv.Itoa(i)}, {"cluster", c.cluster}, {"mode", m.mode}}, m.seconds)
		}
	}

	prom.Single(w, "sysmon_memory_total_bytes", prom.Gauge, "Memory this Mac has.", r.memory.total)
	prom.Family(w, "sysmon_memory_bytes", prom.Gauge, "Memory by what holds it, as Activity Monitor splits it.")
	for _, k := range []struct {
		kind  string
		bytes float64
	}{
		{"app", r.memory.app}, {"wired", r.memory.wired}, {"compressed", r.memory.compressed},
		{"cached", r.memory.cached}, {"free", r.memory.free},
	} {
		prom.Sample(w, "sysmon_memory_bytes", prom.Labels{{"kind", k.kind}}, k.bytes)
	}
	prom.Single(w, "sysmon_swap_total_bytes", prom.Gauge, "Swap space macOS has set aside on disk.", r.memory.swapTotal)
	prom.Single(w, "sysmon_swap_used_bytes", prom.Gauge, "Swap space in use.", r.memory.swapUsed)
	prom.Single(w, "sysmon_swap_in_bytes_total", prom.Counter, "Memory read back from swap since boot.", r.memory.swappedIn)
	prom.Single(w, "sysmon_swap_out_bytes_total", prom.Counter, "Memory written out to swap since boot.", r.memory.swappedOut)

	prom.Family(w, "sysmon_network_received_bytes_total", prom.Counter, "Bytes received on each interface other than loopback.")
	for _, i := range r.interfaces {
		prom.Sample(w, "sysmon_network_received_bytes_total", prom.Labels{{"interface", i.name}}, i.received)
	}
	prom.Family(w, "sysmon_network_sent_bytes_total", prom.Counter, "Bytes sent on each interface other than loopback.")
	for _, i := range r.interfaces {
		prom.Sample(w, "sysmon_network_sent_bytes_total", prom.Labels{{"interface", i.name}}, i.sent)
	}

	prom.Single(w, "sysmon_disk_read_bytes_total", prom.Counter, "Bytes read from every disk since boot.", r.disk.readBytes)
	prom.Single(w, "sysmon_disk_written_bytes_total", prom.Counter, "Bytes written to every disk since boot.", r.disk.writtenBytes)
	prom.Single(w, "sysmon_disk_reads_total", prom.Counter, "Read operations on every disk since boot.", r.disk.reads)
	prom.Single(w, "sysmon_disk_writes_total", prom.Counter, "Write operations on every disk since boot.", r.disk.writes)

	prom.Single(w, "sysmon_system_power_watts", prom.Gauge, "Power the whole Mac draws, as the SMC measures it.", r.systemWatts)
	prom.Single(w, "sysmon_gpu_energy_joules_total", prom.Counter, "Energy the GPU used since boot.", r.gpu.energyJoules)
	prom.Single(w, "sysmon_gpu_active_seconds_total", prom.Counter, "Time the GPU spent running since boot.", r.gpu.activeSeconds)
	prom.Single(w, "sysmon_gpu_cycles_total", prom.Counter, "GPU clock cycles since boot. Over the active seconds they give the mean frequency while running.", r.gpu.cycles)

	prom.Family(w, "sysmon_temperature_celsius", prom.Gauge, "Each temperature sensor of the SMC, with the part of the Mac it measures.")
	for _, t := range r.temperatures {
		prom.Sample(w, "sysmon_temperature_celsius", prom.Labels{{"sensor", t.key.String()}, {"part", t.part}}, t.celsius)
	}
	prom.Family(w, "sysmon_fan_rpm", prom.Gauge, "Speed of each fan.")
	for _, f := range r.fans {
		prom.Sample(w, "sysmon_fan_rpm", prom.Labels{{"fan", strconv.Itoa(f.number)}}, f.rpm)
	}

	if r.battery.present {
		prom.Single(w, "sysmon_battery_charge_percent", prom.Gauge, "Charge of the battery.", r.battery.percent)
		prom.Single(w, "sysmon_battery_charging", prom.Gauge, "1 while the battery charges, else 0.", boolNumber(r.battery.charging))
	}
	prom.Single(w, "sysmon_thermal_state", prom.Gauge, "macOS's thermal state: 0 nominal, 1 fair, 2 serious, 3 critical.", float64(r.thermalState))
}

func boolNumber(b bool) float64 {
	if b {
		return 1
	}
	return 0
}

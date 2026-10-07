package machine

import (
	"fmt"
	"io"
	"strconv"
	"strings"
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
	family(w, "sysmon_cpu_seconds_total", "counter", "CPU time of each core since boot, by what it ran.")
	for i, c := range r.cpus {
		for _, m := range []struct {
			mode    string
			seconds float64
		}{{"user", c.user}, {"system", c.system}, {"idle", c.idle}, {"nice", c.nice}} {
			fmt.Fprintf(w, "sysmon_cpu_seconds_total{cpu=\"%d\",cluster=%q,mode=%q} %s\n", i, c.cluster, m.mode, number(m.seconds))
		}
	}

	gauge(w, "sysmon_memory_total_bytes", "Memory this Mac has.", r.memory.total)
	family(w, "sysmon_memory_bytes", "gauge", "Memory by what holds it, as Activity Monitor splits it.")
	for _, k := range []struct {
		kind  string
		bytes float64
	}{
		{"app", r.memory.app}, {"wired", r.memory.wired}, {"compressed", r.memory.compressed},
		{"cached", r.memory.cached}, {"free", r.memory.free},
	} {
		fmt.Fprintf(w, "sysmon_memory_bytes{kind=%q} %s\n", k.kind, number(k.bytes))
	}
	gauge(w, "sysmon_swap_total_bytes", "Swap space macOS has set aside on disk.", r.memory.swapTotal)
	gauge(w, "sysmon_swap_used_bytes", "Swap space in use.", r.memory.swapUsed)
	counter(w, "sysmon_swap_in_bytes_total", "Memory read back from swap since boot.", r.memory.swappedIn)
	counter(w, "sysmon_swap_out_bytes_total", "Memory written out to swap since boot.", r.memory.swappedOut)

	family(w, "sysmon_network_received_bytes_total", "counter", "Bytes received on each interface other than loopback.")
	for _, i := range r.interfaces {
		fmt.Fprintf(w, "sysmon_network_received_bytes_total{interface=%q} %s\n", i.name, number(i.received))
	}
	family(w, "sysmon_network_sent_bytes_total", "counter", "Bytes sent on each interface other than loopback.")
	for _, i := range r.interfaces {
		fmt.Fprintf(w, "sysmon_network_sent_bytes_total{interface=%q} %s\n", i.name, number(i.sent))
	}

	counter(w, "sysmon_disk_read_bytes_total", "Bytes read from every disk since boot.", r.disk.readBytes)
	counter(w, "sysmon_disk_written_bytes_total", "Bytes written to every disk since boot.", r.disk.writtenBytes)
	counter(w, "sysmon_disk_reads_total", "Read operations on every disk since boot.", r.disk.reads)
	counter(w, "sysmon_disk_writes_total", "Write operations on every disk since boot.", r.disk.writes)

	gauge(w, "sysmon_system_power_watts", "Power the whole Mac draws, as the SMC measures it.", r.systemWatts)
	counter(w, "sysmon_gpu_energy_joules_total", "Energy the GPU used since boot.", r.gpu.energyJoules)
	counter(w, "sysmon_gpu_active_seconds_total", "Time the GPU spent running since boot.", r.gpu.activeSeconds)
	counter(w, "sysmon_gpu_cycles_total", "GPU clock cycles since boot. Over the active seconds they give the mean frequency while running.", r.gpu.cycles)

	family(w, "sysmon_temperature_celsius", "gauge", "Each temperature sensor of the SMC, with the part of the Mac it measures.")
	for _, t := range r.temperatures {
		fmt.Fprintf(w, "sysmon_temperature_celsius{sensor=%q,part=%q} %s\n", t.key, t.part, number(t.celsius))
	}
	family(w, "sysmon_fan_rpm", "gauge", "Speed of each fan.")
	for _, f := range r.fans {
		fmt.Fprintf(w, "sysmon_fan_rpm{fan=\"%d\"} %s\n", f.number, number(f.rpm))
	}

	if r.battery.present {
		gauge(w, "sysmon_battery_charge_percent", "Charge of the battery.", r.battery.percent)
		gauge(w, "sysmon_battery_charging", "1 while the battery charges, else 0.", boolNumber(r.battery.charging))
	}
	gauge(w, "sysmon_thermal_state", "macOS's thermal state: 0 nominal, 1 fair, 2 serious, 3 critical.", float64(r.thermalState))
}

func family(w io.Writer, name, kind, help string) {
	fmt.Fprintf(w, "# HELP %s %s\n# TYPE %s %s\n", name, help, name, kind)
}

func gauge(w io.Writer, name, help string, v float64) {
	family(w, name, "gauge", help)
	fmt.Fprintf(w, "%s %s\n", name, number(v))
}

func counter(w io.Writer, name, help string, v float64) {
	family(w, name, "counter", help)
	fmt.Fprintf(w, "%s %s\n", name, number(v))
}

func number(v float64) string {
	return strconv.FormatFloat(v, 'g', -1, 64)
}

func boolNumber(b bool) float64 {
	if b {
		return 1
	}
	return 0
}

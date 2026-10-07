package machine

import (
	"bytes"
	"strconv"
	"strings"
	"testing"
)

func exposed(r reading) string {
	var b bytes.Buffer
	r.write(&b)
	return b.String()
}

func TestReadingWrite(t *testing.T) {
	t.Run("writes every reading", func(t *testing.T) {
		r := reading{
			model: "Mac17,8", chip: "Apple M5 Pro",
			clusters: []string{"performance", "super"},
			outcomes: []outcome{{reading: "cpu", ok: true}, {reading: "smc", ok: false}},
			cpus: []cpuSeconds{
				{cluster: "performance", user: 12.5, system: 3, idle: 100, nice: 0},
				{cluster: "super", user: 1, system: 2, idle: 3, nice: 4},
			},
			cores: []core{
				{cpu: 0, cluster: "performance", busyTime: busyTime{seconds: 5, cycles: 1e10}, hasFrequencies: true},
				{cpu: 1, cluster: "super", busyTime: busyTime{seconds: 2}},
			},
			memory: &memory{
				total: 48e9, app: 20e9, wired: 4e9, compressed: 1e9, cached: 10e9, free: 13e9,
				swapTotal: 1e9, swapUsed: 2e8, swappedIn: 4096, swappedOut: 8192,
				pageIns: 4, pagedOut: 32768, compressions: 7, decompressions: 3, pressure: 1,
			},
			interfaces: []interfaceCounters{{name: "en0", received: 1000, sent: 500, packetsReceived: 10, packetsSent: 5, receiveErrors: 1, sendErrors: 2}},
			disk:       &disk{readBytes: 10, writtenBytes: 20, reads: 1, writes: 2, readSeconds: 0.5, writeSeconds: 0.25, readErrors: 3, writeErrors: 4},
			smc: &smcReading{
				systemWatts:    36.5,
				hasSystemPower: true,
				temperatures:   []temperature{{sensor: sensor{key: keyOf("TB0T"), part: "board"}, celsius: 30.25}},
				fans:           []fanSpeed{{fan: fan{key: keyOf("F1Ac"), number: 1}, rpm: 1200}},
			},
			gpu:       &gpu{energyJoules: 120.25, busyTime: busyTime{seconds: 7, cycles: 7e9}, hasFrequencies: true},
			gpuMemory: &gpuMemory{inUse: 8e8, allocated: 6e9, cores: 20},
			battery: &battery{
				present: true, charging: true, percent: 80,
				hasHealth: true, cycles: 10, designMAh: 8579, fullMAh: 8668, volts: 11.5, amps: -0.25,
				adapterConnected: true, adapterWatts: 94,
			},
			system:       &system{load: [3]float64{1.5, 1, 0.5}, bootTime: 1790000000, openFiles: 9000, maxFiles: 245760},
			thermalState: 2,
		}

		got := exposed(r)

		if got != wholePage {
			t.Fatalf("got\n%s\nwant\n%s", got, wholePage)
		}
	})

	t.Run("leaves out the readings that failed", func(t *testing.T) {
		got := exposed(bareReading())

		if got != emptyPage {
			t.Fatalf("got\n%s\nwant\n%s", got, emptyPage)
		}
	})

	t.Run("when the Mac has no battery", func(t *testing.T) {
		t.Run("leaves the battery and the adapter out", func(t *testing.T) {
			r := bareReading()
			r.battery = &battery{present: false}

			got := exposed(r)

			if got != emptyPage {
				t.Fatalf("got\n%s\nwant\n%s", got, emptyPage)
			}
		})
	})

	t.Run("when the adapter is unplugged", func(t *testing.T) {
		t.Run("leaves its rating out", func(t *testing.T) {
			got := exposed(reading{battery: &battery{present: true, percent: 50, adapterWatts: 94}})

			if want := unpluggedBattery; !bytes.Contains([]byte(got), []byte(want)) || bytes.Contains([]byte(got), []byte("sysmon_power_adapter_watts")) {
				t.Fatalf("got\n%s\nwant it to hold\n%s\nand no adapter rating", got, want)
			}
		})
	})

	t.Run("when the SMC has no value for the system power", func(t *testing.T) {
		t.Run("leaves it out and writes the temperatures and fans", func(t *testing.T) {
			got := exposed(reading{smc: &smcReading{
				temperatures: []temperature{{sensor: sensor{key: keyOf("TB0T"), part: "board"}, celsius: 30.25}},
				fans:         []fanSpeed{{fan: fan{key: keyOf("F1Ac"), number: 1}, rpm: 1200}},
			}})

			if want := smcWithoutPower; !strings.Contains(got, want) || strings.Contains(got, "sysmon_system_power_watts") {
				t.Fatalf("got\n%s\nwant it to hold\n%s\nand no system power", got, want)
			}
		})
	})
}

// bareReading is a sample whose memory reading failed and that read nothing else.
func bareReading() reading {
	return reading{model: "Mac17,8", chip: "Apple M5 Pro", outcomes: []outcome{{reading: "memory", ok: false}}}
}

func TestPressureOf(t *testing.T) {
	for _, row := range []struct {
		name        string
		level, want int
	}{{"normal", 1, 0}, {"warning", 2, 1}, {"critical", 4, 2}} {
		t.Run("turns level "+strconv.Itoa(row.level)+" into "+row.name, func(t *testing.T) {
			got := pressureOf(row.level)

			if got != row.want {
				t.Fatalf("got %d, want %d", got, row.want)
			}
		})
	}
}

const emptyPage = `# HELP sysmon_machine_info The Mac's model and chip.
# TYPE sysmon_machine_info gauge
sysmon_machine_info{model="Mac17,8",chip="Apple M5 Pro"} 1
# HELP sysmon_machine_reading_ok 1 when the reading of this part of the machine succeeded on the last sample, else 0.
# TYPE sysmon_machine_reading_ok gauge
sysmon_machine_reading_ok{reading="memory"} 0
# HELP sysmon_thermal_state macOS's thermal state: 0 nominal, 1 fair, 2 serious, 3 critical.
# TYPE sysmon_thermal_state gauge
sysmon_thermal_state 0
`

const smcWithoutPower = `# HELP sysmon_temperature_celsius Each temperature sensor of the SMC, with the part of the Mac it measures.
# TYPE sysmon_temperature_celsius gauge
sysmon_temperature_celsius{sensor="TB0T",part="board"} 30.25
# HELP sysmon_fan_rpm Speed of each fan.
# TYPE sysmon_fan_rpm gauge
sysmon_fan_rpm{fan="1"} 1200
`

const unpluggedBattery = `sysmon_battery_charge_percent 50
# HELP sysmon_battery_charging 1 while the battery charges, else 0.
# TYPE sysmon_battery_charging gauge
sysmon_battery_charging 0
# HELP sysmon_power_adapter_connected 1 while a power adapter is plugged in, else 0.
# TYPE sysmon_power_adapter_connected gauge
sysmon_power_adapter_connected 0
`

const wholePage = `# HELP sysmon_machine_info The Mac's model and chip.
# TYPE sysmon_machine_info gauge
sysmon_machine_info{model="Mac17,8",chip="Apple M5 Pro"} 1
# HELP sysmon_machine_reading_ok 1 when the reading of this part of the machine succeeded on the last sample, else 0.
# TYPE sysmon_machine_reading_ok gauge
sysmon_machine_reading_ok{reading="cpu"} 1
sysmon_machine_reading_ok{reading="smc"} 0
# HELP sysmon_cpu_cores CPU cores in each cluster.
# TYPE sysmon_cpu_cores gauge
sysmon_cpu_cores{cluster="performance"} 1
sysmon_cpu_cores{cluster="super"} 1
# HELP sysmon_cpu_seconds_total CPU time of each core since boot, by what it ran.
# TYPE sysmon_cpu_seconds_total counter
sysmon_cpu_seconds_total{cpu="0",cluster="performance",mode="user"} 12.5
sysmon_cpu_seconds_total{cpu="0",cluster="performance",mode="system"} 3
sysmon_cpu_seconds_total{cpu="0",cluster="performance",mode="idle"} 100
sysmon_cpu_seconds_total{cpu="0",cluster="performance",mode="nice"} 0
sysmon_cpu_seconds_total{cpu="1",cluster="super",mode="user"} 1
sysmon_cpu_seconds_total{cpu="1",cluster="super",mode="system"} 2
sysmon_cpu_seconds_total{cpu="1",cluster="super",mode="idle"} 3
sysmon_cpu_seconds_total{cpu="1",cluster="super",mode="nice"} 4
# HELP sysmon_cpu_active_seconds_total Time each core spent running since boot, as IOReport counts it.
# TYPE sysmon_cpu_active_seconds_total counter
sysmon_cpu_active_seconds_total{cpu="0",cluster="performance"} 5
sysmon_cpu_active_seconds_total{cpu="1",cluster="super"} 2
# HELP sysmon_cpu_cycles_total Clock cycles of each core since boot. Over the active seconds they give its mean frequency while running.
# TYPE sysmon_cpu_cycles_total counter
sysmon_cpu_cycles_total{cpu="0",cluster="performance"} 10000000000
# HELP sysmon_memory_total_bytes Memory this Mac has.
# TYPE sysmon_memory_total_bytes gauge
sysmon_memory_total_bytes 48000000000
# HELP sysmon_memory_bytes Memory by what holds it, as Activity Monitor splits it.
# TYPE sysmon_memory_bytes gauge
sysmon_memory_bytes{kind="app"} 20000000000
sysmon_memory_bytes{kind="wired"} 4000000000
sysmon_memory_bytes{kind="compressed"} 1000000000
sysmon_memory_bytes{kind="cached"} 10000000000
sysmon_memory_bytes{kind="free"} 13000000000
# HELP sysmon_swap_total_bytes Swap space macOS has set aside on disk.
# TYPE sysmon_swap_total_bytes gauge
sysmon_swap_total_bytes 1000000000
# HELP sysmon_swap_used_bytes Swap space in use.
# TYPE sysmon_swap_used_bytes gauge
sysmon_swap_used_bytes 200000000
# HELP sysmon_swap_in_bytes_total Memory read back from swap since boot.
# TYPE sysmon_swap_in_bytes_total counter
sysmon_swap_in_bytes_total 4096
# HELP sysmon_swap_out_bytes_total Memory written out to swap since boot.
# TYPE sysmon_swap_out_bytes_total counter
sysmon_swap_out_bytes_total 8192
# HELP sysmon_memory_pageins_total Requests to read memory in from disk since boot, each for one page or more.
# TYPE sysmon_memory_pageins_total counter
sysmon_memory_pageins_total 4
# HELP sysmon_memory_paged_out_bytes_total Memory written out to disk since boot.
# TYPE sysmon_memory_paged_out_bytes_total counter
sysmon_memory_paged_out_bytes_total 32768
# HELP sysmon_memory_compressions_total Pages compressed since boot.
# TYPE sysmon_memory_compressions_total counter
sysmon_memory_compressions_total 7
# HELP sysmon_memory_decompressions_total Pages decompressed since boot.
# TYPE sysmon_memory_decompressions_total counter
sysmon_memory_decompressions_total 3
# HELP sysmon_memory_pressure macOS's memory pressure: 0 normal, 1 warning, 2 critical.
# TYPE sysmon_memory_pressure gauge
sysmon_memory_pressure 1
# HELP sysmon_network_received_bytes_total Bytes received on each interface other than loopback.
# TYPE sysmon_network_received_bytes_total counter
sysmon_network_received_bytes_total{interface="en0"} 1000
# HELP sysmon_network_sent_bytes_total Bytes sent on each interface other than loopback.
# TYPE sysmon_network_sent_bytes_total counter
sysmon_network_sent_bytes_total{interface="en0"} 500
# HELP sysmon_network_received_packets_total Packets received on each interface other than loopback.
# TYPE sysmon_network_received_packets_total counter
sysmon_network_received_packets_total{interface="en0"} 10
# HELP sysmon_network_sent_packets_total Packets sent on each interface other than loopback.
# TYPE sysmon_network_sent_packets_total counter
sysmon_network_sent_packets_total{interface="en0"} 5
# HELP sysmon_network_receive_errors_total Errors receiving on each interface other than loopback.
# TYPE sysmon_network_receive_errors_total counter
sysmon_network_receive_errors_total{interface="en0"} 1
# HELP sysmon_network_send_errors_total Errors sending on each interface other than loopback.
# TYPE sysmon_network_send_errors_total counter
sysmon_network_send_errors_total{interface="en0"} 2
# HELP sysmon_disk_read_bytes_total Bytes read from every disk since boot.
# TYPE sysmon_disk_read_bytes_total counter
sysmon_disk_read_bytes_total 10
# HELP sysmon_disk_written_bytes_total Bytes written to every disk since boot.
# TYPE sysmon_disk_written_bytes_total counter
sysmon_disk_written_bytes_total 20
# HELP sysmon_disk_reads_total Read operations on every disk since boot.
# TYPE sysmon_disk_reads_total counter
sysmon_disk_reads_total 1
# HELP sysmon_disk_writes_total Write operations on every disk since boot.
# TYPE sysmon_disk_writes_total counter
sysmon_disk_writes_total 2
# HELP sysmon_disk_read_seconds_total Time every disk spent on reads since boot. Over the reads it gives the mean read latency.
# TYPE sysmon_disk_read_seconds_total counter
sysmon_disk_read_seconds_total 0.5
# HELP sysmon_disk_write_seconds_total Time every disk spent on writes since boot. Over the writes it gives the mean write latency.
# TYPE sysmon_disk_write_seconds_total counter
sysmon_disk_write_seconds_total 0.25
# HELP sysmon_disk_read_errors_total Reads that failed on every disk since boot.
# TYPE sysmon_disk_read_errors_total counter
sysmon_disk_read_errors_total 3
# HELP sysmon_disk_write_errors_total Writes that failed on every disk since boot.
# TYPE sysmon_disk_write_errors_total counter
sysmon_disk_write_errors_total 4
# HELP sysmon_system_power_watts Power the whole Mac draws, as the SMC measures it.
# TYPE sysmon_system_power_watts gauge
sysmon_system_power_watts 36.5
# HELP sysmon_temperature_celsius Each temperature sensor of the SMC, with the part of the Mac it measures.
# TYPE sysmon_temperature_celsius gauge
sysmon_temperature_celsius{sensor="TB0T",part="board"} 30.25
# HELP sysmon_fan_rpm Speed of each fan.
# TYPE sysmon_fan_rpm gauge
sysmon_fan_rpm{fan="1"} 1200
# HELP sysmon_gpu_energy_joules_total Energy the GPU used since boot.
# TYPE sysmon_gpu_energy_joules_total counter
sysmon_gpu_energy_joules_total 120.25
# HELP sysmon_gpu_active_seconds_total Time the GPU spent running since boot.
# TYPE sysmon_gpu_active_seconds_total counter
sysmon_gpu_active_seconds_total 7
# HELP sysmon_gpu_cycles_total GPU clock cycles since boot. Over the active seconds they give the mean frequency while running.
# TYPE sysmon_gpu_cycles_total counter
sysmon_gpu_cycles_total 7000000000
# HELP sysmon_gpu_cores GPU cores the chip has.
# TYPE sysmon_gpu_cores gauge
sysmon_gpu_cores 20
# HELP sysmon_gpu_memory_bytes Memory the GPU holds: allocated is what it set aside, in_use what it uses of that.
# TYPE sysmon_gpu_memory_bytes gauge
sysmon_gpu_memory_bytes{kind="in_use"} 800000000
sysmon_gpu_memory_bytes{kind="allocated"} 6000000000
# HELP sysmon_battery_charge_percent Charge of the battery.
# TYPE sysmon_battery_charge_percent gauge
sysmon_battery_charge_percent 80
# HELP sysmon_battery_charging 1 while the battery charges, else 0.
# TYPE sysmon_battery_charging gauge
sysmon_battery_charging 1
# HELP sysmon_battery_cycles Charge cycles the battery has been through.
# TYPE sysmon_battery_cycles gauge
sysmon_battery_cycles 10
# HELP sysmon_battery_capacity_mah What the battery holds when full now, and what it was designed to hold.
# TYPE sysmon_battery_capacity_mah gauge
sysmon_battery_capacity_mah{kind="full"} 8668
sysmon_battery_capacity_mah{kind="design"} 8579
# HELP sysmon_battery_volts Voltage of the battery.
# TYPE sysmon_battery_volts gauge
sysmon_battery_volts 11.5
# HELP sysmon_battery_amps Current into the battery, negative while it drains.
# TYPE sysmon_battery_amps gauge
sysmon_battery_amps -0.25
# HELP sysmon_power_adapter_connected 1 while a power adapter is plugged in, else 0.
# TYPE sysmon_power_adapter_connected gauge
sysmon_power_adapter_connected 1
# HELP sysmon_power_adapter_watts Power the plugged-in adapter is rated for.
# TYPE sysmon_power_adapter_watts gauge
sysmon_power_adapter_watts 94
# HELP sysmon_load_average Work running or waiting for a CPU, averaged over each period.
# TYPE sysmon_load_average gauge
sysmon_load_average{period="1m"} 1.5
sysmon_load_average{period="5m"} 1
sysmon_load_average{period="15m"} 0.5
# HELP sysmon_boot_time_seconds When macOS last booted, in seconds since the Unix epoch.
# TYPE sysmon_boot_time_seconds gauge
sysmon_boot_time_seconds 1790000000
# HELP sysmon_open_files Files open across every process.
# TYPE sysmon_open_files gauge
sysmon_open_files 9000
# HELP sysmon_open_files_limit Files macOS lets every process open together.
# TYPE sysmon_open_files_limit gauge
sysmon_open_files_limit 245760
# HELP sysmon_thermal_state macOS's thermal state: 0 nominal, 1 fair, 2 serious, 3 critical.
# TYPE sysmon_thermal_state gauge
sysmon_thermal_state 2
`

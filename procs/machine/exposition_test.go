package machine

import (
	"bytes"
	"strings"
	"testing"
)

func exposed(r reading) string {
	var b bytes.Buffer
	r.write(&b)
	return b.String()
}

func TestReadingWrite(t *testing.T) {
	r := reading{
		cpus: []cpuSeconds{
			{cluster: "performance", user: 12.5, system: 3, idle: 100, nice: 0},
			{cluster: "super", user: 1, system: 2, idle: 3, nice: 4},
		},
		memory: memory{
			total: 48e9, app: 20e9, wired: 4e9, compressed: 1e9, cached: 10e9, free: 13e9,
			swapTotal: 1e9, swapUsed: 2e8, swappedIn: 4096, swappedOut: 8192,
		},
		interfaces:   []interfaceBytes{{name: "en0", received: 1000, sent: 500}},
		disk:         disk{readBytes: 10, writtenBytes: 20, reads: 1, writes: 2},
		systemWatts:  36.5,
		gpu:          gpu{energyJoules: 120.25, activeSeconds: 7, cycles: 7e9},
		temperatures: []temperature{{sensor: sensor{key: keyOf("TB0T"), part: "other"}, celsius: 30.25}},
		fans:         []fanSpeed{{fan: fan{key: keyOf("F1Ac"), number: 1}, rpm: 1200}},
		battery:      battery{present: true, charging: true, percent: 80},
		thermalState: 2,
	}

	for _, line := range []string{
		"# TYPE sysmon_cpu_seconds_total counter",
		`sysmon_cpu_seconds_total{cpu="0",cluster="performance",mode="user"} 12.5`,
		`sysmon_cpu_seconds_total{cpu="1",cluster="super",mode="nice"} 4`,
		"sysmon_memory_total_bytes 48000000000",
		`sysmon_memory_bytes{kind="app"} 20000000000`,
		`sysmon_memory_bytes{kind="compressed"} 1000000000`,
		"sysmon_swap_used_bytes 200000000",
		"sysmon_swap_in_bytes_total 4096",
		`sysmon_network_received_bytes_total{interface="en0"} 1000`,
		`sysmon_network_sent_bytes_total{interface="en0"} 500`,
		"sysmon_disk_written_bytes_total 20",
		"sysmon_disk_reads_total 1",
		"sysmon_system_power_watts 36.5",
		"sysmon_gpu_energy_joules_total 120.25",
		"sysmon_gpu_active_seconds_total 7",
		"sysmon_gpu_cycles_total 7000000000",
		`sysmon_temperature_celsius{sensor="TB0T",part="other"} 30.25`,
		`sysmon_fan_rpm{fan="1"} 1200`,
		"sysmon_battery_charge_percent 80",
		"sysmon_battery_charging 1",
		"sysmon_thermal_state 2",
	} {
		t.Run(line, func(t *testing.T) {
			if got := exposed(r); !strings.Contains(got, line+"\n") {
				t.Fatalf("missing %s in\n%s", line, got)
			}
		})
	}

	t.Run("when the Mac has no battery", func(t *testing.T) {
		t.Run("leaves the battery out", func(t *testing.T) {
			got := exposed(reading{battery: battery{present: false}})

			if strings.Contains(got, "sysmon_battery") {
				t.Fatalf("got battery series in\n%s", got)
			}
		})
	})
}

#include <stdint.h>

typedef struct {
	uint64_t user, system, idle, nice;
} cpu_ticks;

// Fills ticks with the CPU ticks of each logical CPU since boot, and returns how many it
// wrote, or -1.
int read_cpu_ticks(cpu_ticks *ticks, int max);

typedef struct {
	uint64_t total, app, wired, compressed, cached, free;
	uint64_t swap_total, swap_used, swapped_in, swapped_out;
	// page_ins counts requests to a pager, each for one page or more, so it has no size.
	uint64_t page_ins, paged_out, compressions, decompressions;
	// kern.memorystatus_vm_pressure_level: 1 normal, 2 warning, 4 critical.
	int pressure_level;
} memory_bytes;

int read_memory(memory_bytes *m);

typedef struct {
	char name[16];
	uint64_t received, sent, packets_received, packets_sent, receive_errors, send_errors;
} interface_counters;

// Fills interfaces with the counters of every interface other than loopback, and returns
// how many it wrote, or -1.
int read_interfaces(interface_counters *interfaces, int max);

typedef struct {
	uint64_t id;
	uint64_t read_bytes, written_bytes, reads, writes;
	uint64_t read_nanoseconds, write_nanoseconds, read_errors, write_errors;
} disk_counters;

// Fills disks with the counters of each block storage driver since it attached, keyed by
// its I/O Registry entry ID, and returns how many it wrote, or -1.
int read_disks(disk_counters *disks, int max);

typedef struct {
	int present, charging;
	double percent;
	int has_health;
	double cycles, design_mah, full_mah, volts, amps;
	int adapter_connected;
	double adapter_watts;
} battery_state;

int read_battery(battery_state *b);

typedef struct {
	double in_use_bytes, allocated_bytes;
	int cores;
} gpu_info;

int read_gpu(gpu_info *g);

// macOS's thermal state, from 0 for nominal to 3 for critical.
int read_thermal_state(void);

typedef struct smc smc;

smc *smc_open(void);
void smc_close(smc *s);
// The outcomes of a read of an SMC key: the SMC answered with a value, it answered
// that it has no such key, it answered with another error, or the call to it failed.
enum { smc_value, smc_no_value, smc_error, smc_call_failed };
// Reads a key of type flt, returning its outcome.
int smc_read_float(smc *s, uint32_t key, float *value);
// Fills keys with every key of type flt whose name starts with first, and returns how
// many it wrote, or -1 when a call to the SMC failed.
int smc_float_keys(smc *s, char first, uint32_t *keys, int max);

typedef struct ioreport ioreport;

ioreport *ioreport_open(void);
void ioreport_close(ioreport *r);

enum { max_states = 32, max_cores = 64 };

// Seconds spent in each active performance state since boot, in the order IOReport
// lists them, slowest first. Time off, idle or powered down is left out.
typedef struct {
	double seconds[max_states];
	int count;
} active_states;

typedef struct {
	double gpu_energy_joules;
	active_states gpu;
	// One per CPU core, in the order IOReport lists the cores.
	active_states cores[max_cores];
	int core_count;
} ioreport_sample;

int ioreport_read(ioreport *r, ioreport_sample *s);

// Fills hz with the frequency of each active GPU performance state from the device tree,
// slowest first, and returns how many it wrote, or -1.
int gpu_frequencies(double *hz, int max);

// The frequencies of one device tree voltage-states table, slowest first, in kilohertz
// for a CPU cluster and in hertz for the GPU.
typedef struct {
	double frequencies[max_states];
	int count;
} frequency_table;

// Fills tables with the device tree's voltage-states*-sram tables, among them the CPU
// clusters', and returns how many it wrote, or -1.
int sram_frequency_tables(frequency_table *tables, int max);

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
} memory_bytes;

int read_memory(memory_bytes *m);

typedef struct {
	char name[16];
	uint64_t received, sent;
} interface_bytes;

// Fills interfaces with the byte counters of every interface other than loopback, and
// returns how many it wrote, or -1.
int read_interfaces(interface_bytes *interfaces, int max);

typedef struct {
	uint64_t read_bytes, written_bytes, reads, writes;
} disk_counters;

int read_disks(disk_counters *d);

typedef struct {
	int present, charging;
	double percent;
} battery_state;

int read_battery(battery_state *b);

// macOS's thermal state, from 0 for nominal to 3 for critical.
int read_thermal_state(void);

typedef struct smc smc;

smc *smc_open(void);
void smc_close(smc *s);
// Reads a key of type flt, returning 0 on success.
int smc_read_float(smc *s, uint32_t key, float *value);
// Fills keys with every key of type flt whose name starts with first, and returns how
// many it wrote, or -1.
int smc_float_keys(smc *s, char first, uint32_t *keys, int max);

typedef struct ioreport ioreport;

ioreport *ioreport_open(void);
void ioreport_close(ioreport *r);

typedef struct {
	double gpu_energy_joules;
	// Seconds the GPU spent in each performance state since boot, indexed by the state's
	// number, so state P3 is at index 3. Index 0 is time spent off or idle.
	double gpu_state_seconds[32];
	int gpu_states;
} ioreport_sample;

int ioreport_read(ioreport *r, ioreport_sample *s);

// Fills hz with the frequency of each GPU performance state from the device tree, the
// first being state P1, and returns how many it wrote, or -1.
int gpu_frequencies(double *hz, int max);

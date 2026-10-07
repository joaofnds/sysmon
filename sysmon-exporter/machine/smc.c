#include "machine.h"

#include <IOKit/IOKitLib.h>
#include <stdlib.h>
#include <string.h>

enum {
	smc_call_struct = 2,
	smc_read_bytes = 5,
	smc_read_index = 8,
	smc_read_key_info = 9,
};

typedef struct {
	uint8_t major, minor, build, reserved;
	uint16_t release;
} smc_version;

typedef struct {
	uint16_t version, length;
	uint32_t cpu, gpu, mem;
} smc_power_limits;

typedef struct {
	uint32_t size, type;
	uint8_t attributes;
} smc_key_info;

typedef struct {
	uint32_t key;
	smc_version version;
	smc_power_limits limits;
	smc_key_info info;
	uint8_t result, status, command;
	uint32_t index;
	uint8_t bytes[32];
} smc_message;

_Static_assert(sizeof(smc_message) == 80, "the SMC driver takes an 80-byte message");

struct smc {
	io_connect_t connection;
};

static const uint8_t result_key_not_found = 0x84;

static const uint32_t type_float = 'f' << 24 | 'l' << 16 | 't' << 8 | ' ';

smc *smc_open(void) {
	io_service_t service = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("AppleSMCKeysEndpoint"));
	if (service == 0) return NULL;
	smc *s = calloc(1, sizeof *s);
	if (s == NULL) {
		IOObjectRelease(service);
		return NULL;
	}

	kern_return_t opened = IOServiceOpen(service, mach_task_self(), 0, &s->connection);
	IOObjectRelease(service);
	if (opened != KERN_SUCCESS) {
		free(s);
		return NULL;
	}
	return s;
}

void smc_close(smc *s) {
	if (s == NULL) return;
	IOServiceClose(s->connection);
	free(s);
}

// call returns -1 when the call to the SMC fails, and otherwise the SMC's result, which
// is 0 when it answered with a value.
static int call(smc *s, smc_message *in, smc_message *out) {
	size_t size = sizeof *out;
	memset(out, 0, sizeof *out);
	if (IOConnectCallStructMethod(s->connection, smc_call_struct, in, sizeof *in, out, &size) != KERN_SUCCESS) return -1;
	return out->result;
}

// key_info returns what call returns, and fills info when the SMC answered with it.
static int key_info(smc *s, uint32_t key, smc_key_info *info) {
	smc_message in = {.key = key, .command = smc_read_key_info}, out;
	int result = call(s, &in, &out);
	if (result == 0) *info = out.info;
	return result;
}

int smc_read_float(smc *s, uint32_t key, float *value) {
	smc_message in = {.key = key, .command = smc_read_bytes, .info = {.size = sizeof *value, .type = type_float}}, out;
	int result = call(s, &in, &out);
	if (result < 0) return smc_call_failed;
	if (result == result_key_not_found) return smc_no_value;
	if (result != 0) return smc_error;
	memcpy(value, out.bytes, sizeof *value);
	return smc_value;
}

int smc_float_keys(smc *s, char first, uint32_t *keys, int max) {
	smc_message in = {.key = '#' << 24 | 'K' << 16 | 'E' << 8 | 'Y', .command = smc_read_bytes, .info = {.size = 4}}, out;
	if (call(s, &in, &out) != 0) return -1;
	uint32_t count = (uint32_t)out.bytes[0] << 24 | (uint32_t)out.bytes[1] << 16 | (uint32_t)out.bytes[2] << 8 | out.bytes[3];

	int n = 0;
	for (uint32_t i = 0; i < count && n < max; i++) {
		smc_message by_index = {.command = smc_read_index, .index = i};
		int listed = call(s, &by_index, &out);
		if (listed < 0) return -1;
		if (listed != 0) continue;
		uint32_t key = out.key;
		if ((char)(key >> 24) != first) continue;

		smc_key_info info;
		int described = key_info(s, key, &info);
		if (described < 0) return -1;
		if (described != 0 || info.type != type_float || info.size != 4) continue;
		keys[n++] = key;
	}
	return n;
}

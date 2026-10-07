#include "machine.h"

#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <stdlib.h>
#include <string.h>

// IOReport is a private framework without headers. These are the declarations of the
// calls this file makes, from libIOReport.dylib.
typedef struct IOReportSubscription *IOReportSubscriptionRef;
CFMutableDictionaryRef IOReportCopyChannelsInGroup(CFStringRef group, CFStringRef subgroup, uint64_t, uint64_t, uint64_t);
void IOReportMergeChannels(CFMutableDictionaryRef into, CFDictionaryRef from, CFTypeRef);
IOReportSubscriptionRef IOReportCreateSubscription(void *, CFMutableDictionaryRef desired, CFMutableDictionaryRef *subscribed, uint64_t, CFTypeRef);
CFDictionaryRef IOReportCreateSamples(IOReportSubscriptionRef, CFMutableDictionaryRef subscribed, CFTypeRef);
CFStringRef IOReportChannelGetGroup(CFDictionaryRef);
CFStringRef IOReportChannelGetSubGroup(CFDictionaryRef);
CFStringRef IOReportChannelGetChannelName(CFDictionaryRef);
CFStringRef IOReportChannelGetUnitLabel(CFDictionaryRef);
int64_t IOReportSimpleGetIntegerValue(CFDictionaryRef, int32_t);
int32_t IOReportStateGetCount(CFDictionaryRef);
CFStringRef IOReportStateGetNameForIndex(CFDictionaryRef, int32_t);
int64_t IOReportStateGetResidency(CFDictionaryRef, int32_t);

struct ioreport {
	IOReportSubscriptionRef subscription;
	CFMutableDictionaryRef subscribed;
};

static const double ticks_per_second = 24e6;

static int is(CFStringRef s, CFStringRef want) {
	return s != NULL && CFStringCompare(s, want, 0) == kCFCompareEqualTo;
}

static int is_gpu_energy(CFDictionaryRef channel) {
	return is(IOReportChannelGetGroup(channel), CFSTR("Energy Model")) && is(IOReportChannelGetChannelName(channel), CFSTR("GPU Energy"));
}

static int is_gpu_states(CFDictionaryRef channel) {
	return is(IOReportChannelGetGroup(channel), CFSTR("GPU Stats")) &&
		is(IOReportChannelGetSubGroup(channel), CFSTR("GPU Performance States")) &&
		is(IOReportChannelGetChannelName(channel), CFSTR("GPUPH"));
}

static int is_core_states(CFDictionaryRef channel) {
	return is(IOReportChannelGetGroup(channel), CFSTR("CPU Stats")) &&
		is(IOReportChannelGetSubGroup(channel), CFSTR("CPU Core Performance States"));
}

// Drops every channel but the ones read, since each sample copies every channel
// subscribed to and the Energy Model group alone holds hundreds.
static void keep_read_channels(CFMutableDictionaryRef channels) {
	CFArrayRef all = CFDictionaryGetValue(channels, CFSTR("IOReportChannels"));
	if (all == NULL || CFGetTypeID(all) != CFArrayGetTypeID()) return;
	CFMutableArrayRef kept = CFArrayCreateMutable(kCFAllocatorDefault, 0, &kCFTypeArrayCallBacks);
	for (CFIndex i = 0; i < CFArrayGetCount(all); i++) {
		CFDictionaryRef channel = CFArrayGetValueAtIndex(all, i);
		if (is_gpu_energy(channel) || is_gpu_states(channel) || is_core_states(channel)) CFArrayAppendValue(kept, channel);
	}
	CFDictionarySetValue(channels, CFSTR("IOReportChannels"), kept);
	CFRelease(kept);
}

// Adds the channels of a group and subgroup to channels, if the Mac has them.
static void merge_group(CFMutableDictionaryRef channels, CFStringRef group, CFStringRef subgroup) {
	CFMutableDictionaryRef more = IOReportCopyChannelsInGroup(group, subgroup, 0, 0, 0);
	if (more == NULL) return;
	IOReportMergeChannels(channels, more, NULL);
	CFRelease(more);
}

ioreport *ioreport_open(void) {
	CFMutableDictionaryRef channels = IOReportCopyChannelsInGroup(CFSTR("Energy Model"), NULL, 0, 0, 0);
	if (channels == NULL) return NULL;
	merge_group(channels, CFSTR("GPU Stats"), CFSTR("GPU Performance States"));
	merge_group(channels, CFSTR("CPU Stats"), CFSTR("CPU Core Performance States"));
	keep_read_channels(channels);

	ioreport *r = calloc(1, sizeof *r);
	if (r != NULL) r->subscription = IOReportCreateSubscription(NULL, channels, &r->subscribed, 0, NULL);
	CFRelease(channels);
	if (r != NULL && r->subscription == NULL) {
		free(r);
		return NULL;
	}
	return r;
}

void ioreport_close(ioreport *r) {
	if (r == NULL) return;
	if (r->subscription != NULL) CFRelease(r->subscription);
	if (r->subscribed != NULL) CFRelease(r->subscribed);
	free(r);
}

static double joules_per_unit(CFStringRef unit) {
	if (is(unit, CFSTR("nJ"))) return 1e-9;
	if (is(unit, CFSTR("uJ"))) return 1e-6;
	if (is(unit, CFSTR("mJ"))) return 1e-3;
	return 0;
}

// A state that is not running: the GPU's OFF, and a CPU core's IDLE and DOWN.
static int is_inactive(CFStringRef name) {
	return is(name, CFSTR("OFF")) || is(name, CFSTR("IDLE")) || is(name, CFSTR("DOWN"));
}

static void read_active_states(CFDictionaryRef channel, active_states *a) {
	int32_t count = IOReportStateGetCount(channel);
	for (int32_t i = 0; i < count && a->count < max_states; i++) {
		if (is_inactive(IOReportStateGetNameForIndex(channel, i))) continue;
		a->seconds[a->count++] = (double)IOReportStateGetResidency(channel, i) / ticks_per_second;
	}
}

int ioreport_read(ioreport *r, ioreport_sample *s) {
	memset(s, 0, sizeof *s);
	CFDictionaryRef samples = IOReportCreateSamples(r->subscription, r->subscribed, NULL);
	if (samples == NULL) return -1;
	CFArrayRef channels = CFDictionaryGetValue(samples, CFSTR("IOReportChannels"));
	if (channels == NULL || CFGetTypeID(channels) != CFArrayGetTypeID()) {
		CFRelease(samples);
		return -1;
	}

	for (CFIndex i = 0; i < CFArrayGetCount(channels); i++) {
		CFDictionaryRef channel = CFArrayGetValueAtIndex(channels, i);
		if (is_gpu_energy(channel)) {
			s->gpu_energy_joules = (double)IOReportSimpleGetIntegerValue(channel, 0) * joules_per_unit(IOReportChannelGetUnitLabel(channel));
		} else if (is_gpu_states(channel)) {
			read_active_states(channel, &s->gpu);
		} else if (is_core_states(channel) && s->core_count < max_cores) {
			read_active_states(channel, &s->cores[s->core_count++]);
		}
	}
	CFRelease(samples);
	return 0;
}

// Reads a voltage-states table, pairs of a frequency and a voltage, each a 32-bit
// little-endian number, lowest first, into frequencies, skipping a frequency of 0, which
// stands for the part off. Returns how many it wrote.
static int frequencies_of(CFDataRef states, double *frequencies, int max) {
	const uint8_t *bytes = CFDataGetBytePtr(states);
	CFIndex pairs = CFDataGetLength(states) / 8;
	int n = 0;
	for (CFIndex i = 0; i < pairs && n < max; i++) {
		uint32_t f = (uint32_t)bytes[i * 8] | (uint32_t)bytes[i * 8 + 1] << 8 | (uint32_t)bytes[i * 8 + 2] << 16 | (uint32_t)bytes[i * 8 + 3] << 24;
		if (f > 0) frequencies[n++] = f;
	}
	return n;
}

static CFMutableDictionaryRef pmgr_properties(void) {
	io_registry_entry_t pmgr = IORegistryEntryFromPath(kIOMainPortDefault, "IODeviceTree:/arm-io/pmgr");
	if (pmgr == 0) return NULL;
	CFMutableDictionaryRef properties = NULL;
	IORegistryEntryCreateCFProperties(pmgr, &properties, kCFAllocatorDefault, 0);
	IOObjectRelease(pmgr);
	return properties;
}

int gpu_frequencies(double *hz, int max) {
	CFMutableDictionaryRef pmgr = pmgr_properties();
	if (pmgr == NULL) return -1;
	CFDataRef states = CFDictionaryGetValue(pmgr, CFSTR("voltage-states9"));
	int n = -1;
	if (states != NULL && CFGetTypeID(states) == CFDataGetTypeID()) n = frequencies_of(states, hz, max);
	CFRelease(pmgr);
	return n;
}

typedef struct {
	frequency_table *tables;
	int max, count;
} sram_tables;

static void add_if_sram(const void *key, const void *value, void *context) {
	sram_tables *found = context;
	char name[64];
	if (found->count >= found->max || CFGetTypeID(key) != CFStringGetTypeID() || CFGetTypeID(value) != CFDataGetTypeID()) return;
	if (!CFStringGetCString(key, name, sizeof name, kCFStringEncodingUTF8)) return;
	size_t len = strlen(name);
	if (strncmp(name, "voltage-states", 14) != 0 || len < 5 || strcmp(name + len - 5, "-sram") != 0) return;
	frequency_table *t = &found->tables[found->count++];
	t->count = frequencies_of(value, t->frequencies, max_states);
}

int sram_frequency_tables(frequency_table *tables, int max) {
	CFMutableDictionaryRef pmgr = pmgr_properties();
	if (pmgr == NULL) return -1;
	sram_tables found = {tables, max, 0};
	CFDictionaryApplyFunction(pmgr, add_if_sram, &found);
	CFRelease(pmgr);
	return found.count;
}

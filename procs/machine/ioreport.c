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

// Drops every channel but the ones read, since each sample copies every channel
// subscribed to and the Energy Model group alone holds hundreds.
static void keep_read_channels(CFMutableDictionaryRef channels) {
	CFArrayRef all = CFDictionaryGetValue(channels, CFSTR("IOReportChannels"));
	if (all == NULL || CFGetTypeID(all) != CFArrayGetTypeID()) return;
	CFMutableArrayRef kept = CFArrayCreateMutable(kCFAllocatorDefault, 0, &kCFTypeArrayCallBacks);
	for (CFIndex i = 0; i < CFArrayGetCount(all); i++) {
		CFDictionaryRef channel = CFArrayGetValueAtIndex(all, i);
		if (is_gpu_energy(channel) || is_gpu_states(channel)) CFArrayAppendValue(kept, channel);
	}
	CFDictionarySetValue(channels, CFSTR("IOReportChannels"), kept);
	CFRelease(kept);
}

ioreport *ioreport_open(void) {
	CFMutableDictionaryRef channels = IOReportCopyChannelsInGroup(CFSTR("Energy Model"), NULL, 0, 0, 0);
	CFMutableDictionaryRef gpu = IOReportCopyChannelsInGroup(CFSTR("GPU Stats"), CFSTR("GPU Performance States"), 0, 0, 0);
	if (channels == NULL || gpu == NULL) {
		if (channels != NULL) CFRelease(channels);
		if (gpu != NULL) CFRelease(gpu);
		return NULL;
	}
	IOReportMergeChannels(channels, gpu, NULL);
	CFRelease(gpu);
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
	CFRelease(r->subscription);
	CFRelease(r->subscribed);
	free(r);
}

static double joules_per_unit(CFStringRef unit) {
	if (is(unit, CFSTR("nJ"))) return 1e-9;
	if (is(unit, CFSTR("uJ"))) return 1e-6;
	if (is(unit, CFSTR("mJ"))) return 1e-3;
	return 0;
}

// The number of a performance state named like P3, or 0 for any other name.
static int state_number(CFStringRef name) {
	char buf[8];
	if (name == NULL || !CFStringGetCString(name, buf, sizeof buf, kCFStringEncodingUTF8)) return 0;
	if (buf[0] != 'P') return 0;
	return atoi(buf + 1);
}

static void read_gpu_states(CFDictionaryRef channel, ioreport_sample *s) {
	int32_t count = IOReportStateGetCount(channel);
	for (int32_t i = 0; i < count; i++) {
		int n = state_number(IOReportStateGetNameForIndex(channel, i));
		if (n >= (int)(sizeof s->gpu_state_seconds / sizeof s->gpu_state_seconds[0])) continue;
		s->gpu_state_seconds[n] += (double)IOReportStateGetResidency(channel, i) / ticks_per_second;
		if (n + 1 > s->gpu_states) s->gpu_states = n + 1;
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
			read_gpu_states(channel, s);
		}
	}
	CFRelease(samples);
	return 0;
}

int gpu_frequencies(double *hz, int max) {
	io_registry_entry_t pmgr = IORegistryEntryFromPath(kIOMainPortDefault, "IODeviceTree:/arm-io/pmgr");
	if (pmgr == 0) return -1;
	CFDataRef states = IORegistryEntryCreateCFProperty(pmgr, CFSTR("voltage-states9"), kCFAllocatorDefault, 0);
	IOObjectRelease(pmgr);
	if (states == NULL) return -1;
	if (CFGetTypeID(states) != CFDataGetTypeID()) {
		CFRelease(states);
		return -1;
	}

	// Pairs of a frequency in hertz and a voltage, each a 32-bit little-endian number,
	// lowest first. A pair at 0 Hz stands for the GPU off and has no state of its own.
	const uint8_t *bytes = CFDataGetBytePtr(states);
	CFIndex pairs = CFDataGetLength(states) / 8;
	int n = 0;
	for (CFIndex i = 0; i < pairs && n < max; i++) {
		uint32_t f = (uint32_t)bytes[i * 8] | (uint32_t)bytes[i * 8 + 1] << 8 | (uint32_t)bytes[i * 8 + 2] << 16 | (uint32_t)bytes[i * 8 + 3] << 24;
		if (f > 0) hz[n++] = f;
	}
	CFRelease(states);
	return n;
}

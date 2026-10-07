#include "machine.h"

#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <IOKit/ps/IOPSKeys.h>
#include <IOKit/ps/IOPowerSources.h>
#include <IOKit/storage/IOBlockStorageDriver.h>
#include <mach/mach.h>
#include <net/if.h>
#include <net/route.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/sysctl.h>

int read_cpu_ticks(cpu_ticks *ticks, int max) {
	natural_t count;
	processor_info_array_t info;
	mach_msg_type_number_t size;
	if (host_processor_info(mach_host_self(), PROCESSOR_CPU_LOAD_INFO, &count, &info, &size) != KERN_SUCCESS) return -1;

	int n = (int)count < max ? (int)count : max;
	processor_cpu_load_info_t load = (processor_cpu_load_info_t)info;
	for (int i = 0; i < n; i++) {
		ticks[i].user = load[i].cpu_ticks[CPU_STATE_USER];
		ticks[i].system = load[i].cpu_ticks[CPU_STATE_SYSTEM];
		ticks[i].idle = load[i].cpu_ticks[CPU_STATE_IDLE];
		ticks[i].nice = load[i].cpu_ticks[CPU_STATE_NICE];
	}
	vm_deallocate(mach_task_self(), (vm_address_t)info, size * sizeof(integer_t));
	return n;
}

int read_memory(memory_bytes *m) {
	size_t len = sizeof m->total;
	if (sysctlbyname("hw.memsize", &m->total, &len, NULL, 0) != 0) return -1;

	vm_statistics64_data_t vm;
	mach_msg_type_number_t count = HOST_VM_INFO64_COUNT;
	if (host_statistics64(mach_host_self(), HOST_VM_INFO64, (host_info64_t)&vm, &count) != KERN_SUCCESS) return -1;

	uint64_t page = vm_kernel_page_size;
	m->app = (vm.internal_page_count - vm.purgeable_count) * page;
	m->wired = vm.wire_count * page;
	m->compressed = vm.compressor_page_count * page;
	m->cached = (vm.external_page_count + vm.purgeable_count) * page;
	m->free = (vm.free_count - vm.speculative_count) * page;
	m->swapped_in = vm.swapins * page;
	m->swapped_out = vm.swapouts * page;

	struct xsw_usage swap;
	len = sizeof swap;
	if (sysctlbyname("vm.swapusage", &swap, &len, NULL, 0) != 0) return -1;
	m->swap_total = swap.xsu_total;
	m->swap_used = swap.xsu_used;
	return 0;
}

int read_interfaces(interface_bytes *interfaces, int max) {
	int mib[] = {CTL_NET, PF_ROUTE, 0, 0, NET_RT_IFLIST2, 0};
	size_t len;
	if (sysctl(mib, 6, NULL, &len, NULL, 0) != 0) return -1;
	char *buf = malloc(len);
	if (buf == NULL) return -1;
	if (sysctl(mib, 6, buf, &len, NULL, 0) != 0) {
		free(buf);
		return -1;
	}

	int n = 0;
	for (char *next = buf; next < buf + len && n < max;) {
		struct if_msghdr *header = (struct if_msghdr *)next;
		next += header->ifm_msglen;
		if (header->ifm_type != RTM_IFINFO2) continue;

		struct if_msghdr2 *info = (struct if_msghdr2 *)header;
		if (info->ifm_flags & IFF_LOOPBACK) continue;
		if (if_indextoname(info->ifm_index, interfaces[n].name) == NULL) continue;
		interfaces[n].received = info->ifm_data.ifi_ibytes;
		interfaces[n].sent = info->ifm_data.ifi_obytes;
		n++;
	}
	free(buf);
	return n;
}

static uint64_t number(CFDictionaryRef dict, CFStringRef key) {
	CFNumberRef value = CFDictionaryGetValue(dict, key);
	int64_t n = 0;
	if (value == NULL || CFGetTypeID(value) != CFNumberGetTypeID()) return 0;
	CFNumberGetValue(value, kCFNumberSInt64Type, &n);
	return n > 0 ? (uint64_t)n : 0;
}

int read_disks(disk_counters *d) {
	io_iterator_t drivers;
	if (IOServiceGetMatchingServices(kIOMainPortDefault, IOServiceMatching(kIOBlockStorageDriverClass), &drivers) != KERN_SUCCESS) return -1;

	memset(d, 0, sizeof *d);
	io_registry_entry_t driver;
	while ((driver = IOIteratorNext(drivers))) {
		CFDictionaryRef stats = IORegistryEntryCreateCFProperty(driver, CFSTR(kIOBlockStorageDriverStatisticsKey), kCFAllocatorDefault, 0);
		if (stats != NULL && CFGetTypeID(stats) == CFDictionaryGetTypeID()) {
			d->read_bytes += number(stats, CFSTR(kIOBlockStorageDriverStatisticsBytesReadKey));
			d->written_bytes += number(stats, CFSTR(kIOBlockStorageDriverStatisticsBytesWrittenKey));
			d->reads += number(stats, CFSTR(kIOBlockStorageDriverStatisticsReadsKey));
			d->writes += number(stats, CFSTR(kIOBlockStorageDriverStatisticsWritesKey));
		}
		if (stats != NULL) CFRelease(stats);
		IOObjectRelease(driver);
	}
	IOObjectRelease(drivers);
	return 0;
}

int read_battery(battery_state *b) {
	memset(b, 0, sizeof *b);
	CFTypeRef info = IOPSCopyPowerSourcesInfo();
	if (info == NULL) return -1;
	CFArrayRef sources = IOPSCopyPowerSourcesList(info);
	if (sources == NULL) {
		CFRelease(info);
		return -1;
	}

	for (CFIndex i = 0; i < CFArrayGetCount(sources) && !b->present; i++) {
		CFDictionaryRef source = IOPSGetPowerSourceDescription(info, CFArrayGetValueAtIndex(sources, i));
		if (source == NULL) continue;
		CFStringRef type = CFDictionaryGetValue(source, CFSTR(kIOPSTypeKey));
		if (type == NULL || !CFEqual(type, CFSTR(kIOPSInternalBatteryType))) continue;

		uint64_t current = number(source, CFSTR(kIOPSCurrentCapacityKey));
		uint64_t max = number(source, CFSTR(kIOPSMaxCapacityKey));
		if (max == 0) continue;
		b->present = 1;
		b->percent = 100.0 * (double)current / (double)max;
		b->charging = CFDictionaryGetValue(source, CFSTR(kIOPSIsChargingKey)) == kCFBooleanTrue;
	}
	CFRelease(sources);
	CFRelease(info);
	return 0;
}

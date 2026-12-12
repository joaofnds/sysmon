"""Write the Mac system dashboard for the local Grafana, or print it for Grafana Cloud with --cloud."""

import argparse
import json
import sys
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--cloud", action="store_true", help="print the Grafana Cloud dashboard instead")
CLOUD = parser.parse_args().cloud
if CLOUD:
    DS = {"type": "prometheus", "uid": "grafanacloud-prom"}
    APP_NOW, APP_NOW_WORDS = "3m", "the last 3 minutes"
else:
    DS = {"type": "prometheus", "uid": "victoriametrics"}
    APP_NOW, APP_NOW_WORDS = "1m", "the last minute"
panels = []


def panel(kind, title, x, y, w, h, targets, unit=None, desc=None, defaults=None, overrides=None, **extra):
    field_defaults = dict(defaults or {})
    if unit:
        field_defaults["unit"] = unit
    p = {
        "id": len(panels) + 1,
        "type": kind,
        "title": title,
        "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [{"refId": chr(65 + i), "datasource": DS, "expr": e, "legendFormat": l}
                    for i, (e, l) in enumerate(targets)],
        "fieldConfig": {"defaults": field_defaults, "overrides": overrides or []},
        "options": {},
        **extra,
    }
    if desc:
        p["description"] = desc
    panels.append(p)
    return p


def instant(p, **fields):
    for target in p["targets"]:
        target.update(instant=True, range=False, **fields)


def row(title, y):
    panels.append({"id": len(panels) + 1, "type": "row", "title": title, "collapsed": False,
                   "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []})


def fixed(color):
    return {"mode": "fixed", "fixedColor": color}


def color_of(name, color):
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": "color", "value": fixed(color)}]}


def series(fill=18, stack=False, gradient="opacity", width=2, draw="line"):
    c = {"drawStyle": draw, "lineWidth": width, "fillOpacity": fill, "gradientMode": gradient,
         "showPoints": "never", "spanNulls": 30000, "axisSoftMin": 0,
         "lineInterpolation": "smooth"}
    if stack:
        c["stacking"] = {"mode": "normal"}
    return c


TS_OPTS = {"legend": {"showLegend": True, "displayMode": "list", "placement": "bottom", "calcs": []},
           "tooltip": {"mode": "multi", "sort": "desc"}}
LAST = {"calcs": ["lastNotNull"], "fields": "", "values": False}

PCT = {"min": 0, "max": 100}
LOAD_STEPS = {"mode": "absolute", "steps": [
    {"color": "green", "value": None}, {"color": "yellow", "value": 60},
    {"color": "orange", "value": 80}, {"color": "red", "value": 90}]}
ALL_GREEN = {"mode": "absolute", "steps": [{"color": "green", "value": None}]}
THERMAL_STATES = [{"type": "value", "options": {
    "0": {"text": "Nominal", "color": "green", "index": 0},
    "1": {"text": "Fair", "color": "yellow", "index": 1},
    "2": {"text": "Serious", "color": "orange", "index": 2},
    "3": {"text": "Critical", "color": "red", "index": 3}}}]
DASHED = [{"id": "custom.stacking", "value": {"mode": "none"}}, {"id": "custom.fillOpacity", "value": 0},
          {"id": "color", "value": fixed("text")},
          {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [6, 4]}}]
MIRROR = [{"matcher": {"id": "byRegexp", "options": "Upload|Write"},
           "properties": [{"id": "custom.transform", "value": "negative-Y"}]}]

# The mode!="" matcher selects every mode, and gives a cluster filter, spliced in at %s,
# a matcher to follow.
CPU_BUSY = 'sum(rate(sysmon_cpu_seconds_total{mode!="idle"%s}[%s])) / sum(rate(sysmon_cpu_seconds_total{mode!=""%s}[%s])) * 100'
PERFORMANCE = ',cluster="performance"'
SUPER = ',cluster="super"'
CORE_BUSY = ('sum by (cpu, cluster) (rate(sysmon_cpu_seconds_total{mode!="idle"}[%s])) / '
             'sum by (cpu, cluster) (rate(sysmon_cpu_seconds_total[%s])) * 100')
GPU_BUSY = "rate(sysmon_gpu_active_seconds_total[%s]) * 100"
GPU_MHZ = "rate(sysmon_gpu_cycles_total[%s]) / rate(sysmon_gpu_active_seconds_total[%s]) / 1e6"
USED = 'sum(sysmon_memory_bytes{kind=~"app|wired|compressed"})'
MEM_PCT = USED + " / sum(sysmon_memory_total_bytes) * 100"
SWAP_PCT = "sum(sysmon_swap_used_bytes) / clamp_min(sum(sysmon_swap_total_bytes), 1) * 100"
TOTAL_W = "sysmon_system_power_watts"
GPU_W = "rate(sysmon_gpu_energy_joules_total[%s])"
SOC_TEMP = 'avg(sysmon_temperature_celsius{part="soc"})'
FANS = "avg(sysmon_fan_rpm)"
NET = "sum(rate(sysmon_network_%s_bytes_total[%s]))"
DISK = "rate(sysmon_disk_%s_bytes_total[%s])"
IOPS = "rate(sysmon_disk_%s_total[%s])"
TEMPS = [('max(sysmon_temperature_celsius{part="%s"})' % part, name) for part, name in (
    ("cpu", "CPU"), ("gpu", "GPU"), ("soc", "SoC package"), ("memory", "Memory"), ("storage", "Storage"),
    ("vrm", "Voltage regulators"), ("display", "Display"), ("board", "Board"), ("wireless", "Wireless"),
    ("ambient", "Ambient"))]
CPU_MHZ = ("sum by (cluster) (rate(sysmon_cpu_cycles_total[%s])) / "
           "sum by (cluster) (rate(sysmon_cpu_active_seconds_total[%s])) / 1e6")
PRESSURE_STATES = [{"type": "value", "options": {
    "0": {"text": "Normal", "color": "green", "index": 0},
    "1": {"text": "Warning", "color": "yellow", "index": 1},
    "2": {"text": "Critical", "color": "red", "index": 2}}}]

APP_CPU = "sum by (app) (rate(sysmon_process_cpu_seconds_total[%s])) * 100"
APP_MEM = "sum by (app) (sysmon_process_resident_bytes)"
APP_NET = "sum by (app) (rate(sysmon_process_network_received_bytes_total[%s]) + rate(sysmon_process_network_sent_bytes_total[%s]))"
APP_DISK = "sum by (app) (rate(sysmon_process_disk_read_bytes_total[%s]) + rate(sysmon_process_disk_written_bytes_total[%s]))"
APP_GPU = "sum by (app) (rate(sysmon_process_gpu_seconds_total[%s])) * 100"
APP_POWER = "sum by (app) (rate(sysmon_process_energy_joules_total[%s]))"
NOW = "1m"
OVER = "$__rate_interval"

APP = '{app="$app"}'
RATE = "rate(%s" + APP + "[%s])"
BY_PROCESS = "sum by (process) (%s)"

OWN = " Only processes running as you: macOS does not let other users read the counters of system daemons."
CPU_DESC = "100% is one core fully busy, as in Activity Monitor."
PICK = " Pick the app in the menu at the top."


def gauge(title, x, expr, desc):
    panel("gauge", title, x, 0, 3, 6, [(expr, title)], "percent", desc,
          defaults={**PCT, "decimals": 0, "thresholds": LOAD_STEPS, "color": {"mode": "thresholds"}},
          options={"reduceOptions": LAST, "showThresholdMarkers": False, "showThresholdLabels": False,
                   "minVizWidth": 75, "minVizHeight": 75, "sizing": "auto"})


def spark(title, x, y, w, expr, unit, color, desc, decimals=None):
    d = {"color": fixed(color)}
    if decimals is not None:
        d["decimals"] = decimals
    panel("stat", title, x, y, w, 3, [(expr, title)], unit, desc, defaults=d,
          options={"reduceOptions": LAST, "graphMode": "area", "colorMode": "value", "textMode": "value",
                   "justifyMode": "center", "wideLayout": True})


def top_now(title, x, y, expr, unit, color, desc):
    instant(panel("table", title, x, y, 8, 9, [("sort_desc(topk(10, (%s) > 0))" % expr, "{{app}}")], unit, desc,
                  defaults={"min": 0, "decimals": 1, "color": fixed(color),
                            "custom": {"cellOptions": {"type": "gauge", "mode": "basic", "valueDisplayMode": "text"}}},
                  overrides=[{"matcher": {"id": "byName", "options": "app"},
                              "properties": [{"id": "custom.cellOptions", "value": {"type": "auto"}},
                                             {"id": "custom.width", "value": 190}]}],
                  options={"showHeader": False, "cellHeight": "sm", "sortBy": [{"displayName": "Value", "desc": True}]},
                  transformations=[{"id": "organize", "options": {
                      "excludeByName": {"Time": True}, "indexByName": {"app": 0, "Value": 1}}}]),
            format="table")


def in_core_order(expr):
    if CLOUD:
        return 'label_replace(%s, "cpu", "0$1", "cpu", "([0-9])")' % expr
    return 'sort_by_label_numeric(%s, "cpu")' % expr


def busiest_and_other(expr):
    if CLOUD:
        top = "topk(8, avg_over_time((%s)[$__range:] @ end()))" % expr
        return ('(%s) and on (app) %s or label_replace(sum((%s) unless on (app) %s), "app", "Other", "", "")'
                % (expr, top, expr, top))
    return 'topk_avg(8, %s, "app=Other")' % expr


def by_app(title, x, y, expr, unit, whole, whole_name, desc):
    targets = [(busiest_and_other(expr), "{{app}}")]
    if whole:
        targets.append((whole, whole_name))
    panel("timeseries", title, x, y, 12, 8, targets, unit,
          desc + " Apps outside the 8 busiest over the time range are summed as Other.",
          defaults={"custom": series(fill=45, stack=True, gradient="none", width=1), "min": 0},
          overrides=[{"matcher": {"id": "byName", "options": whole_name}, "properties": DASHED},
                     color_of("Other", "#808080")],
          options=TS_OPTS)


def rate_by_process(metric, window=OVER):
    return BY_PROCESS % (RATE % (metric, window))


def held_by_process(metric):
    return BY_PROCESS % (metric + APP)


def column_unit(name, unit):
    properties = [{"id": "unit", "value": unit}]
    if unit == "none":
        properties.append({"id": "decimals", "value": 0})
    return {"matcher": {"id": "byName", "options": name}, "properties": properties}


def by_process(title, x, y, targets, unit, desc, mirrored=False, w=8, h=8):
    if mirrored:
        defaults = {"custom": series(fill=10, gradient="none", width=1)}
        overrides = [{"matcher": {"id": "byRegexp", "options": ".* (sent|written)$"},
                      "properties": [{"id": "custom.transform", "value": "negative-Y"}]}]
    else:
        defaults = {"custom": series(fill=45, stack=True, gradient="none", width=1), "min": 0}
        overrides = []
    panel("timeseries", title, x, y, w, h, targets, unit, desc + PICK,
          defaults=defaults, overrides=overrides, options=TS_OPTS)


gauge("CPU", 0, CPU_BUSY % ("", OVER, "", OVER), "Share of all cores busy.")
gauge("GPU", 3, GPU_BUSY % OVER, "Share of time the GPU was running.")
gauge("Memory", 6, MEM_PCT, "Memory in use as a share of installed memory.")
spark("Fan 0", 9, 0, 3, 'sysmon_fan_rpm{fan="0"}', "rotrpm", "text", "Current fan speed.", 0)
spark("Fan 1", 9, 3, 3, 'sysmon_fan_rpm{fan="1"}', "rotrpm", "text", "Current fan speed.", 0)
spark("Power", 12, 0, 3, TOTAL_W, "watt", "orange",
      "Whole-system power draw.", 1)
spark("SoC temperature", 15, 0, 3, SOC_TEMP, "celsius", "red",
      "Average of the SoC package's sensors.", 0)
panel("stat", "Thermal state", 18, 0, 3, 3, [("sysmon_thermal_state", "Thermal state")], None,
      "macOS thermal pressure. Only Critical means heat is cutting the system's performance. Fair and Serious ask apps to cut back first.",
      defaults={"mappings": THERMAL_STATES, "color": {"mode": "thresholds"}, "thresholds": ALL_GREEN},
      options={"reduceOptions": LAST, "graphMode": "none", "colorMode": "background", "textMode": "value",
               "justifyMode": "center"})
spark("Swap used", 21, 0, 3, "sysmon_swap_used_bytes", "bytes", "purple",
      "Memory paged out to disk. Growth here means memory is the bottleneck.", 1)
spark("Download", 12, 3, 3, NET % ("received", OVER), "Bps", "blue", "All external interfaces, received.", 1)
spark("Upload", 15, 3, 3, NET % ("sent", OVER), "Bps", "green", "All external interfaces, sent.", 1)
spark("Disk read", 18, 3, 3, DISK % ("read", OVER), "Bps", "yellow", "All disks.", 1)
spark("Disk write", 21, 3, 3, DISK % ("written", OVER), "Bps", "orange", "All disks.", 1)

row("Where the pressure is", 6)
instant(panel("bargauge", "Utilization by resource", 0, 7, 8, 8, [
    (CPU_BUSY % (PERFORMANCE, NOW, PERFORMANCE, NOW), "Performance cores"),
    (CPU_BUSY % (SUPER, NOW, SUPER, NOW), "Super cores"),
    (GPU_BUSY % NOW, "GPU"),
    (MEM_PCT, "Memory"),
    (SWAP_PCT, "Swap"),
    ("sysmon_memory_pressure / 2 * 100", "Memory pressure"),
    ("sysmon_thermal_state / 3 * 100", "Thermal headroom used"),
], "percent",
    "The longest bar is the resource closest to its limit. Swap is its share of the swap currently allocated, which macOS grows on demand.",
    defaults={**PCT, "decimals": 0, "thresholds": LOAD_STEPS, "color": {"mode": "thresholds"}},
    options={"orientation": "horizontal", "displayMode": "gradient", "valueMode": "color",
             "showUnfilled": True, "namePlacement": "left", "sizing": "auto", "reduceOptions": LAST}))
panel("timeseries", "Load, power and heat together", 8, 7, 16, 8, [
    (CPU_BUSY % ("", OVER, "", OVER), "CPU"),
    (GPU_BUSY % OVER, "GPU"),
    (TOTAL_W, "Power"),
    (SOC_TEMP, "SoC temperature"),
    (FANS, "Fans"),
], "percent",
    "Hover to line the series up in time: a CPU or GPU burst should show as power first, then heat, then fan speed.",
    defaults={"custom": series(fill=10), "min": 0},
    overrides=[
        color_of("CPU", "blue"), color_of("GPU", "purple"),
        {"matcher": {"id": "byName", "options": "Power"},
         "properties": [{"id": "unit", "value": "watt"}, {"id": "color", "value": fixed("orange")},
                        {"id": "custom.axisPlacement", "value": "right"}]},
        {"matcher": {"id": "byName", "options": "SoC temperature"},
         "properties": [{"id": "unit", "value": "celsius"}, {"id": "color", "value": fixed("red")},
                        {"id": "custom.axisPlacement", "value": "right"}, {"id": "custom.fillOpacity", "value": 0}]},
        {"matcher": {"id": "byName", "options": "Fans"},
         "properties": [{"id": "unit", "value": "rotrpm"}, {"id": "color", "value": fixed("text")},
                        {"id": "custom.axisPlacement", "value": "hidden"}, {"id": "custom.fillOpacity", "value": 0},
                        {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [6, 4]}}]},
    ], options=TS_OPTS)

row("Top apps now", 15)
top_now("CPU", 0, 16, APP_CPU % APP_NOW, "percent", "blue", CPU_DESC)
top_now("Memory", 8, 16, APP_MEM, "bytes", "green",
        "Resident memory of each app's processes. Memory shared between processes counts once for each of them.")
top_now("Network", 16, 16, "round(%s)" % (APP_NET % (APP_NOW, APP_NOW)), "Bps", "cyan", "Received plus sent, on external interfaces.")
top_now("Disk", 0, 25, "round(%s)" % (APP_DISK % (APP_NOW, APP_NOW)), "Bps", "yellow", "Read plus written." + OWN)
top_now("GPU", 8, 25, APP_GPU % APP_NOW, "percent", "purple", "Share of GPU time.")
top_now("Energy", 16, 25, APP_POWER % APP_NOW, "watt", "orange", "macOS's own estimate of each app's power draw." + OWN)

row("Apps over time", 35)
by_app("CPU by app", 0, 36, APP_CPU % OVER, "percent",
       'sum(rate(sysmon_cpu_seconds_total{mode!="idle"}[%s])) * 100' % OVER, "All CPU",
       CPU_DESC + " The dashed line is all CPU time the machine used, and the gap above the stack is mostly the kernel.")
by_app("Memory by app", 12, 36, APP_MEM, "bytes", None, None,
       "Resident memory. Memory shared between processes counts once for each of them, so the stack is larger than the memory in use.")
by_app("Network by app", 0, 44, APP_NET % (OVER, OVER), "Bps",
       NET % ("received", OVER) + " + " + NET % ("sent", OVER), "All traffic",
       "Received plus sent on external interfaces.")
by_app("Disk by app", 12, 44, APP_DISK % (OVER, OVER), "Bps",
       DISK % ("read", OVER) + " + " + DISK % ("written", OVER), "All disk I/O",
       "Read plus written. The gap under the dashed line is system daemons." + OWN)
by_app("GPU by app", 0, 52, APP_GPU % OVER, "percent", GPU_BUSY % OVER, "GPU busy",
       "Share of GPU time, from each app's GPU clients.")
by_app("Energy by app", 12, 52, APP_POWER % OVER, "watt", None, None,
       "macOS's estimate of each app's power draw. It leaves out the display, the rest of the hardware and system daemons, which the Power chart above includes." + OWN)

row("Inside $app", 60)
PROCESS_COLUMNS = [
    ("Processes", held_by_process("sysmon_process_count"), "none"),
    ("CPU", rate_by_process("sysmon_process_cpu_seconds_total", APP_NOW) + " * 100", "percent"),
    ("Resident", held_by_process("sysmon_process_resident_bytes"), "bytes"),
    ("Footprint", held_by_process("sysmon_process_footprint_bytes"), "bytes"),
    ("Network", "round(%s)" % BY_PROCESS % (RATE % ("sysmon_process_network_received_bytes_total", APP_NOW) + " + " + RATE % ("sysmon_process_network_sent_bytes_total", APP_NOW)), "Bps"),
    ("Disk", "round(%s)" % BY_PROCESS % (RATE % ("sysmon_process_disk_read_bytes_total", APP_NOW) + " + " + RATE % ("sysmon_process_disk_written_bytes_total", APP_NOW)), "Bps"),
    ("GPU", rate_by_process("sysmon_process_gpu_seconds_total", APP_NOW) + " * 100", "percent"),
    ("Power", rate_by_process("sysmon_process_energy_joules_total", APP_NOW), "watt"),
    ("Wakeups", rate_by_process("sysmon_process_idle_wakeups_total", APP_NOW), "suffix:/s"),
    ("Threads", held_by_process("sysmon_process_threads"), "none"),
    ("Open files", held_by_process("sysmon_process_open_files"), "none"),
    ("Sockets", held_by_process("sysmon_process_open_sockets"), "none"),
]
instant(panel("table", "Processes now", 0, 61, 24, 8, [(expr, "") for _, expr, _ in PROCESS_COLUMNS], None,
              "Every process of the app, with what it used over " + APP_NOW_WORDS + " and what it holds now. A blank cell has no reading behind it. macOS does not let this user read the footprint, disk, power, wakeups, threads, files or sockets of other users' processes, and network stays blank for a process that has held no external connection since sysmon started." + PICK,
              defaults={"decimals": 1, "custom": {"minWidth": 70}},
              overrides=[column_unit(name, unit) for name, _, unit in PROCESS_COLUMNS] +
                        [{"matcher": {"id": "byName", "options": "process"}, "properties": [{"id": "custom.width", "value": 260}]}],
              options={"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": "CPU", "desc": True}]},
              transformations=[{"id": "merge", "options": {}},
                               {"id": "organize", "options": {
                                   "excludeByName": {"Time": True},
                                   "renameByName": {"Value #%s" % chr(65 + i): name for i, (name, _, _) in enumerate(PROCESS_COLUMNS)}}}]),
        format="table")
by_process("CPU by process", 0, 69, [(rate_by_process("sysmon_process_cpu_seconds_total") + " * 100", "{{process}}")], "percent", CPU_DESC)
by_process("Resident memory by process", 8, 69, [(held_by_process("sysmon_process_resident_bytes"), "{{process}}")], "bytes",
           "Memory in RAM. Memory shared between processes counts once for each of them.")
by_process("Footprint by process", 16, 69, [(held_by_process("sysmon_process_footprint_bytes"), "{{process}}")], "bytes",
           "What Activity Monitor shows as Memory: what the process alone is responsible for, compressed and swapped memory included, shared memory left out. A line that only climbs points at a leak." + OWN)
by_process("Network by process", 0, 77, [
    (rate_by_process("sysmon_process_network_received_bytes_total"), "{{process}} received"),
    (rate_by_process("sysmon_process_network_sent_bytes_total"), "{{process}} sent")], "Bps",
    "Received above the line, sent below it, on external interfaces.", mirrored=True, w=12, h=9)
by_process("Disk by process", 12, 77, [
    (rate_by_process("sysmon_process_disk_read_bytes_total"), "{{process}} read"),
    (rate_by_process("sysmon_process_disk_written_bytes_total"), "{{process}} written")], "Bps",
    "Read above the line, written below it." + OWN, mirrored=True, w=12, h=9)
by_process("GPU by process", 0, 86, [(rate_by_process("sysmon_process_gpu_seconds_total") + " * 100", "{{process}}")], "percent",
           "Share of GPU time.")
by_process("Power by process", 8, 86, [(rate_by_process("sysmon_process_energy_joules_total"), "{{process}}")], "watt",
           "macOS's estimate of each process's power draw." + OWN)
by_process("Idle wakeups by process", 16, 86, [(rate_by_process("sysmon_process_idle_wakeups_total"), "{{process}}")], "suffix:/s",
           "Times per second the process woke the CPU from idle. Frequent wakeups keep the chip out of its low-power states and cost battery even when CPU use looks low." + OWN)
by_process("Page-ins by process", 0, 94, [(rate_by_process("sysmon_process_pageins_total"), "{{process}}")], "suffix:pages/s",
           "Memory pages per second read in from disk because the process touched memory that was not in RAM, swapped out or in a mapped file. Steady page-ins while swap is in use mean the Mac is short of memory." + OWN, w=6)
by_process("Threads by process", 6, 94, [(held_by_process("sysmon_process_threads"), "{{process}}")], "none",
           "A count that only climbs points at a thread leak." + OWN, w=6)
by_process("Open files by process", 12, 94, [(held_by_process("sysmon_process_open_files"), "{{process}}")], "none",
           "Files and directories held open. A count that only climbs points at a leaked file handle." + OWN, w=6)
by_process("Sockets by process", 18, 94, [(held_by_process("sysmon_process_open_sockets"), "{{process}}")], "none",
           "Network and local sockets held open. Many sockets with little traffic are idle connections kept open." + OWN, w=6)

row("CPU", 102)
panel("timeseries", "CPU usage", 0, 103, 9, 8, [
    (CPU_BUSY % ("", OVER, "", OVER), "All cores"),
    (CPU_BUSY % (PERFORMANCE, OVER, PERFORMANCE, OVER), "Performance cores"),
    (CPU_BUSY % (SUPER, OVER, SUPER, OVER), "Super cores"),
], "percent", "Super cores are the M5's highest-clocked cores. Performance cores take the rest of the work.",
    defaults={"custom": series(fill=12), **PCT},
    overrides=[color_of("All cores", "blue"), color_of("Performance cores", "green"), color_of("Super cores", "purple")],
    options=TS_OPTS)
cores_now = panel("bargauge", "Cores now", 9, 103, 5, 8, [
    (in_core_order(CORE_BUSY % (NOW, NOW)), "{{cpu}}")], "percent",
    "Each core's usage over the last minute. Cores 0 to 11 are performance cores, 12 to 17 super cores.",
    defaults={**PCT, "decimals": 0, "thresholds": LOAD_STEPS, "color": {"mode": "thresholds"}},
    options={"orientation": "vertical", "displayMode": "lcd", "valueMode": "hidden",
             "showUnfilled": True, "namePlacement": "auto", "sizing": "auto", "reduceOptions": LAST})
if CLOUD:
    cores_now["timeFrom"] = "5m"
else:
    instant(cores_now)
panel("state-timeline", "Cores over time", 14, 103, 10, 8, [
    (in_core_order(CORE_BUSY % (OVER, OVER)), "{{cluster}} {{cpu}}")], "percent",
    "One lane per core. Green is idle, red is saturated. A lane that stays red means one thread is the bottleneck.",
    defaults={**PCT, "color": {"mode": "continuous-GrYlRd"}, "custom": {"fillOpacity": 90, "lineWidth": 0}},
    options={"showValue": "never", "rowHeight": 0.9, "mergeValues": False, "alignValue": "left",
             "legend": {"showLegend": False}, "tooltip": {"mode": "multi", "sort": "desc"}})
panel("timeseries", "CPU frequency", 0, 111, 10, 8, [
    (CPU_MHZ % (OVER, OVER), "{{cluster}} cores")], "rotmhz",
    "Mean clock of each cluster while its cores ran, so it leaves out idle time. A cluster held below its top clock under load is being throttled.",
    defaults={"custom": series(fill=10), "min": 0},
    overrides=[color_of("performance cores", "green"), color_of("super cores", "purple")], options=TS_OPTS)
panel("timeseries", "Load average", 10, 111, 10, 8, [
    ('sysmon_load_average{period="1m"}', "1 minute"), ('sysmon_load_average{period="5m"}', "5 minutes"),
    ('sysmon_load_average{period="15m"}', "15 minutes"), ("sum(sysmon_cpu_cores)", "Cores")], "none",
    "Work running or waiting for a CPU. Above the dashed core count, work queues for a core.",
    defaults={"custom": series(fill=0), "min": 0, "decimals": 1},
    overrides=[color_of("1 minute", "blue"), color_of("5 minutes", "green"), color_of("15 minutes", "purple"),
               {"matcher": {"id": "byName", "options": "Cores"}, "properties": DASHED}], options=TS_OPTS)
panel("stat", "$chip, $model", 20, 111, 4, 8, [
    ("sysmon_cpu_cores", "{{cluster}} cores"), ("sysmon_gpu_cores", "GPU cores"),
    ("(time() - sysmon_boot_time_seconds) / 86400", "Days up")], "none",
    "The chip's cores and how long macOS has run since it booted.",
    defaults={"decimals": 0, "color": fixed("text")},
    options={"reduceOptions": LAST, "graphMode": "none", "colorMode": "value", "textMode": "value_and_name",
             "justifyMode": "center", "orientation": "horizontal"})

row("GPU and power", 119)
panel("timeseries", "GPU", 0, 120, 8, 8, [
    (GPU_BUSY % OVER, "Usage"),
    (GPU_MHZ % (OVER, OVER), "Frequency"),
], "percent", "Frequency is the mean clock while the GPU ran, so it stays blank while the GPU is off.",
    defaults={"custom": series(fill=20), **PCT},
    overrides=[color_of("Usage", "purple"),
               {"matcher": {"id": "byName", "options": "Frequency"},
                "properties": [{"id": "unit", "value": "rotmhz"}, {"id": "max", "value": None},
                               {"id": "color", "value": fixed("text")}, {"id": "custom.axisPlacement", "value": "right"},
                               {"id": "custom.fillOpacity", "value": 0},
                               {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [6, 4]}}]}],
    options=TS_OPTS)
panel("timeseries", "GPU memory", 8, 120, 8, 8, [
    ('sysmon_gpu_memory_bytes{kind="in_use"}', "In use"), ('sysmon_gpu_memory_bytes{kind="allocated"}', "Allocated")],
    "bytes", "Memory the GPU set aside and the part of it in use. It comes out of the same memory the CPU uses.",
    defaults={"custom": series(fill=25), "min": 0},
    overrides=[color_of("In use", "purple"),
               {"matcher": {"id": "byName", "options": "Allocated"},
                "properties": [{"id": "color", "value": fixed("text")}, {"id": "custom.fillOpacity", "value": 0},
                               {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [6, 4]}}]}],
    options=TS_OPTS)
panel("timeseries", "Power", 16, 120, 8, 8, [
    ("sum(%s) - sum(%s)" % (TOTAL_W, GPU_W % OVER), "SoC and rest of system"),
    (GPU_W % OVER, "GPU"),
], "watt",
    "The whole machine's power, as the SMC measures it, with the GPU's share split out. On this M5 Pro macOS reports the CPU, DRAM and Neural Engine energy as zero, so the rest cannot be split further.",
    defaults={"custom": series(fill=35, stack=True, gradient="none")},
    overrides=[color_of("SoC and rest of system", "orange"), color_of("GPU", "purple")],
    options=TS_OPTS)

row("Memory", 128)
panel("timeseries", "Memory", 0, 129, 12, 8, [
    (USED, "Used"),
    ("sysmon_memory_total_bytes", "Installed"),
], "bytes", "Used is app memory, wired memory and compressed memory, as Activity Monitor adds it up.",
    defaults={"custom": series(fill=25), "min": 0},
    overrides=[color_of("Used", "green"),
               {"matcher": {"id": "byName", "options": "Installed"},
                "properties": [{"id": "color", "value": fixed("text")}, {"id": "custom.fillOpacity", "value": 0},
                               {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [6, 4]}}]}],
    options=TS_OPTS)
panel("timeseries", "Swap", 12, 129, 12, 8, [
    ("sysmon_swap_used_bytes", "Used"),
    ("sysmon_swap_total_bytes", "Allocated"),
], "bytes", "macOS allocates swap files as it needs them, so Allocated rising means memory ran short at that moment.",
    defaults={"custom": series(fill=25), "min": 0},
    overrides=[color_of("Used", "purple"),
               {"matcher": {"id": "byName", "options": "Allocated"},
                "properties": [{"id": "color", "value": fixed("text")}, {"id": "custom.fillOpacity", "value": 0},
                               {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [6, 4]}}]}],
    options=TS_OPTS)
panel("state-timeline", "Memory pressure", 0, 137, 6, 8, [("sysmon_memory_pressure", "Memory pressure")], None,
      "macOS's own verdict on memory. At warning and at critical it tells apps to use less memory. Compressed memory and swap stay in use at normal too.",
      defaults={"mappings": PRESSURE_STATES, "color": {"mode": "thresholds"}, "thresholds": ALL_GREEN,
                "custom": {"fillOpacity": 85, "lineWidth": 0}},
      options={"showValue": "never", "rowHeight": 0.8, "mergeValues": True,
               "legend": {"showLegend": False}, "tooltip": {"mode": "single"}})
panel("timeseries", "Paging", 6, 137, 9, 8, [
    ("rate(sysmon_swap_in_bytes_total[%s])" % OVER, "Read from swap"),
    ("rate(sysmon_memory_paged_out_bytes_total[%s])" % OVER, "Paged out"),
    ("rate(sysmon_swap_out_bytes_total[%s])" % OVER, "Write to swap"),
], "Bps", "Memory moved between RAM and disk: reads above the line, writes below. Steady swap traffic means the Mac is short of memory. Page-ins are on the next chart, since macOS counts them as requests of no fixed size.",
    defaults={"custom": series(fill=20)},
    overrides=[color_of("Read from swap", "purple"), color_of("Paged out", "green"), color_of("Write to swap", "red"),
               {"matcher": {"id": "byRegexp", "options": "Paged out|Write to swap"},
                "properties": [{"id": "custom.transform", "value": "negative-Y"}]}], options=TS_OPTS)
panel("timeseries", "Page-ins and compression", 15, 137, 9, 8, [
    ("rate(sysmon_memory_pageins_total[%s])" % OVER, "Page-ins"),
    ("rate(sysmon_memory_compressions_total[%s])" % OVER, "Compressed"),
    ("rate(sysmon_memory_decompressions_total[%s])" % OVER, "Decompressed"),
], "suffix:/s", "Page-ins are requests to read memory in from disk, such as an app's code. Compressed and decompressed count pages macOS compresses to make room and decompresses when they are touched again. Both climbing together means memory is churning.",
    defaults={"custom": series(fill=15), "min": 0},
    overrides=[color_of("Page-ins", "blue"), color_of("Compressed", "orange"), color_of("Decompressed", "purple")], options=TS_OPTS)

row("Network and disk", 145)
panel("timeseries", "Network", 0, 146, 12, 8, [
    (NET % ("received", OVER), "Download"), (NET % ("sent", OVER), "Upload")], "Bps",
    "Download above the line, upload below, on every interface but loopback.",
    defaults={"custom": series(fill=30)},
    overrides=[color_of("Download", "blue"), color_of("Upload", "green")] + MIRROR, options=TS_OPTS)
panel("timeseries", "Disk throughput", 12, 146, 6, 8, [
    (DISK % ("read", OVER), "Read"), (DISK % ("written", OVER), "Write")], "Bps", "Read above the line, write below.",
    defaults={"custom": series(fill=30)},
    overrides=[color_of("Read", "yellow"), color_of("Write", "orange")] + MIRROR, options=TS_OPTS)
panel("timeseries", "Disk operations", 18, 146, 6, 8, [
    (IOPS % ("reads", OVER), "Read"), (IOPS % ("writes", OVER), "Write")], "iops",
    "Many operations with little throughput means small random I/O.",
    defaults={"custom": series(fill=30)},
    overrides=[color_of("Read", "yellow"), color_of("Write", "orange")] + MIRROR, options=TS_OPTS)
panel("timeseries", "Packets", 0, 154, 6, 8, [
    ("sum(rate(sysmon_network_received_packets_total[%s]))" % OVER, "Download"),
    ("sum(rate(sysmon_network_sent_packets_total[%s]))" % OVER, "Upload")], "pps",
    "Packets in above the line, out below. Many packets with little traffic means small messages, such as a chatty connection.",
    defaults={"custom": series(fill=30)},
    overrides=[color_of("Download", "blue"), color_of("Upload", "green")] + MIRROR, options=TS_OPTS)
panel("timeseries", "Errors", 6, 154, 6, 8, [
    ("sum(rate(sysmon_network_receive_errors_total[%s]))" % OVER, "Network receive"),
    ("sum(rate(sysmon_network_send_errors_total[%s]))" % OVER, "Network send"),
    ("rate(sysmon_disk_read_errors_total[%s])" % OVER, "Disk read"),
    ("rate(sysmon_disk_write_errors_total[%s])" % OVER, "Disk write")], "suffix:/s",
    "Should stay at zero. Network errors point at a bad link or driver, disk errors at a failing drive.",
    defaults={"custom": series(fill=0), "min": 0}, options=TS_OPTS)
panel("timeseries", "Disk latency", 12, 154, 6, 8, [
    ("rate(sysmon_disk_read_seconds_total[%s]) / rate(sysmon_disk_reads_total[%s])" % (OVER, OVER), "Read"),
    ("rate(sysmon_disk_write_seconds_total[%s]) / rate(sysmon_disk_writes_total[%s])" % (OVER, OVER), "Write")], "s",
    "Mean time one disk operation took. A rise with no rise in operations means the disk itself slowed.",
    defaults={"custom": series(fill=10), "min": 0},
    overrides=[color_of("Read", "yellow"), color_of("Write", "orange")], options=TS_OPTS)
panel("timeseries", "Open files", 18, 154, 6, 8, [
    ("sysmon_open_files", "Open"), ("sysmon_open_files / sysmon_open_files_limit * 100", "Share of limit")], "none",
    "Files open across every process. A count that only climbs points at a leak somewhere.",
    defaults={"custom": series(fill=15), "min": 0, "decimals": 0},
    overrides=[color_of("Open", "cyan"),
               {"matcher": {"id": "byName", "options": "Share of limit"},
                "properties": [{"id": "unit", "value": "percent"}, {"id": "decimals", "value": 1},
                               {"id": "color", "value": fixed("text")}, {"id": "custom.axisPlacement", "value": "right"},
                               {"id": "custom.fillOpacity", "value": 0},
                               {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [6, 4]}}]}],
    options=TS_OPTS)

row("Thermals", 162)
panel("timeseries", "Hottest sensor by area", 0, 163, 12, 8, TEMPS, "celsius",
      "The hottest of each area's sensors.",
      defaults={"custom": series(fill=0)},
      overrides=[color_of(name, color) for name, color in (
          ("CPU", "blue"), ("GPU", "purple"), ("SoC package", "red"), ("Memory", "green"), ("Storage", "yellow"),
          ("Voltage regulators", "orange"), ("Display", "light-blue"), ("Board", "dark-green"),
          ("Wireless", "light-purple"), ("Ambient", "text"))],
      options=TS_OPTS)
panel("timeseries", "Fans", 12, 163, 6, 8, [("sysmon_fan_rpm", "Fan {{fan}}")], "rotrpm", None,
      defaults={"custom": series(fill=15), "min": 0}, options=TS_OPTS)
panel("state-timeline", "Thermal state", 18, 163, 6, 8, [("sysmon_thermal_state", "Thermal state")], None,
      "Any band other than green is time the Mac spent throttled.",
      defaults={"mappings": THERMAL_STATES, "color": {"mode": "thresholds"}, "thresholds": ALL_GREEN,
                "custom": {"fillOpacity": 85, "lineWidth": 0}},
      options={"showValue": "never", "rowHeight": 0.8, "mergeValues": True,
               "legend": {"showLegend": False}, "tooltip": {"mode": "single"}})

row("Battery", 171)
panel("timeseries", "Battery", 0, 172, 10, 7, [
    ("sysmon_battery_charge_percent", "Charge"), ("sysmon_battery_charging * 100", "Charging")], "percent", None,
    defaults={"custom": series(fill=20), **PCT},
    overrides=[color_of("Charge", "green"),
               {"matcher": {"id": "byName", "options": "Charging"},
                "properties": [{"id": "color", "value": fixed("yellow")},
                               {"id": "custom.drawStyle", "value": "bars"},
                               {"id": "custom.fillOpacity", "value": 15}, {"id": "custom.lineWidth", "value": 0}]}],
    options=TS_OPTS)
panel("timeseries", "Battery power", 10, 172, 9, 7, [
    ("sysmon_battery_volts * sysmon_battery_amps", "Into the battery"),
    ("sysmon_power_adapter_watts", "Adapter rating")], "watt",
    "Power flowing into the battery, negative while it drains, and the rating of the adapter plugged in. Draining with the adapter in means the Mac draws more than the adapter gives, or macOS is holding the charge.",
    defaults={"custom": series(fill=20)},
    overrides=[color_of("Into the battery", "green"),
               {"matcher": {"id": "byName", "options": "Adapter rating"}, "properties": DASHED}], options=TS_OPTS)
panel("stat", "Battery health", 19, 172, 5, 7, [
    ('sysmon_battery_capacity_mah{kind="full"} / ignoring(kind) sysmon_battery_capacity_mah{kind="design"} * 100', "Capacity"),
    ("sysmon_battery_cycles", "Cycles")], "percent",
    "What the battery holds when full as a share of what it was designed to hold, and the charge cycles it has been through. A new battery can hold more than its design, so the share can pass 100%.",
    defaults={"decimals": 0, "color": fixed("green")},
    overrides=[{"matcher": {"id": "byName", "options": "Cycles"},
                "properties": [{"id": "unit", "value": "none"}, {"id": "color", "value": fixed("text")}]}],
    options={"reduceOptions": LAST, "graphMode": "none", "colorMode": "value", "textMode": "value_and_name",
             "justifyMode": "center", "orientation": "horizontal"})

dashboard = {
    "uid": "mac-system",
    "title": "Mac system",
    "tags": ["sysmon"],
    "templating": {"list": [{
        "name": "app", "label": "App", "type": "query", "datasource": DS,
        "query": "query_result(sort_desc(sum by (app) (sysmon_process_resident_bytes)))",
        "definition": "query_result(sort_desc(sum by (app) (sysmon_process_resident_bytes)))",
        "regex": "/app=\"([^\"]+)\"/", "refresh": 2, "sort": 0, "includeAll": False, "multi": False,
    }] + [{
        "name": label, "type": "query", "datasource": DS, "hide": 2, "refresh": 1,
        "query": "label_values(sysmon_machine_info, %s)" % label,
        "definition": "label_values(sysmon_machine_info, %s)" % label,
    } for label in ("chip", "model")]},
    "graphTooltip": 1,
    "time": {"from": "now-1h", "to": "now"},
    "refresh": "10s",
    "schemaVersion": 41,
    "panels": panels,
}
if CLOUD:
    json.dump(dashboard, sys.stdout, indent=2)
else:
    with open(Path(__file__).parent / "dashboards" / "mac-system.json", "w") as f:
        json.dump(dashboard, f, indent=2)
        f.write("\n")

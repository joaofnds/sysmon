"""Write the sysmon services dashboard for the local Grafana, or print it for Grafana Cloud with --cloud."""

import argparse
import json
import re
import sys
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--cloud", action="store_true", help="print the Grafana Cloud dashboard instead")
CLOUD = parser.parse_args().cloud
METRICS = {"type": "prometheus", "uid": "grafanacloud-prom" if CLOUD else "victoriametrics"}
USAGE = {"type": "prometheus", "uid": "grafanacloud-usage"}
LOGS = {"type": "loki", "uid": "grafanacloud-logs"}
MIXED = {"type": "datasource", "uid": "-- Mixed --"}
CH = {"type": "grafana-clickhouse-datasource", "uid": "clickhouse"}
panels = []


# Remote write to Grafana Cloud names the Collector's counters with the _total that its own page leaves off.
COLLECTOR_COUNTERS = re.compile(r"\b(otelcol_(?:exporter_(?:sent|send_failed|enqueue_failed)_(?:log_records|metric_points)"
                                r"|receiver_(?:accepted|failed|refused)_log_records|process_cpu_seconds))\b")


def prom(expr, legend="", datasource=METRICS):
    if CLOUD:
        expr = COLLECTOR_COUNTERS.sub(r"\1_total", expr)
    return {"datasource": datasource, "expr": expr, "legendFormat": legend}


def usage(expr, legend=""):
    return prom(expr, legend, USAGE)


def logql(expr, legend=""):
    return {**prom(expr, legend, LOGS), "queryType": "range"}


def sql(query, table=False):
    return {"datasource": CH, "editorType": "sql", "format": 1 if table else 0, "rawSql": query}


def ref_id(i):
    return chr(65 + i) if i < 26 else ref_id(i // 26 - 1) + chr(65 + i % 26)


def panel(kind, title, x, y, w, h, targets, unit=None, desc=None, defaults=None, overrides=None, **extra):
    field_defaults = dict(defaults or {})
    if unit:
        field_defaults["unit"] = unit
    p = {
        "id": len(panels) + 1,
        "type": kind,
        "title": title,
        "datasource": targets[0]["datasource"] if targets else METRICS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [{"refId": ref_id(i), **t} for i, t in enumerate(targets)],
        "fieldConfig": {"defaults": field_defaults, "overrides": overrides or []},
        "options": {},
        **extra,
    }
    if desc:
        p["description"] = desc
    panels.append(p)
    return p


def instant(p):
    for target in p["targets"]:
        target.update(instant=True, range=False)
    return p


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


def limit_line(name):
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": "custom.fillOpacity", "value": 0}, {"id": "color", "value": fixed("text")},
                           {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [6, 4]}}]}


def chart(title, x, y, w, targets, unit, desc, h=7, defaults=None, overrides=None, fill=18, stack=False, **extra):
    return panel("timeseries", title, x, y, w, h, targets, unit, desc,
                 defaults={"custom": series(fill=fill, stack=stack), "min": 0, **(defaults or {})},
                 overrides=overrides, options=TS_OPTS, **extra)


TS_OPTS = {"legend": {"showLegend": True, "displayMode": "list", "placement": "bottom", "calcs": []},
           "tooltip": {"mode": "multi", "sort": "desc"}}
LAST = {"calcs": ["lastNotNull"], "fields": "", "values": False}
ALL_GREEN = {"mode": "absolute", "steps": [{"color": "green", "value": None}]}
MUTED = "#8E8E8E"
IDLE = -1

OK, SLOW = 0, 10
THROTTLED, BACKLOG, LOW_DISK, TOO_MANY_PARTS, ERRORS, MISSING_READINGS = 22, 23, 24, 25, 26, 27
LOGIN_EXPIRED, NO_LOGIN, READ_FAILED, STALLED, REJECTING, DROPPING, DOWN = 33, 34, 35, 36, 37, 38, 39
STATES = {
    OK: ("OK", "green"),
    SLOW: ("Slow", "yellow"),
    THROTTLED: ("Throttled", "orange"),
    BACKLOG: ("Backlog", "orange"),
    LOW_DISK: ("Low disk", "orange"),
    TOO_MANY_PARTS: ("Too many parts", "orange"),
    ERRORS: ("Errors", "orange"),
    MISSING_READINGS: ("Missing readings", "orange"),
    LOGIN_EXPIRED: ("Login expired", "red"),
    NO_LOGIN: ("No login", "red"),
    READ_FAILED: ("Read failed", "red"),
    STALLED: ("Stalled", "red"),
    REJECTING: ("Rejecting inserts", "red"),
    DROPPING: ("Dropping events", "red"),
    DOWN: ("Down", "red"),
}
STATUS_MAPPINGS = [{"type": "value", "options": {
    str(code): {"text": text, "color": color, "index": i} for i, (code, (text, color)) in enumerate(STATES.items())}}]
VERDICT_MAPPINGS = [
    {"type": "value", "options": {"0": {"text": "Healthy", "color": "green", "index": 0},
                                  "10": {"text": "Slow", "color": "yellow", "index": 1}}},
    {"type": "range", "options": {"from": 20, "to": 29, "result": {"text": "Degraded", "color": "orange", "index": 2}}},
    {"type": "range", "options": {"from": 30, "to": 39, "result": {"text": "Action needed", "color": "red", "index": 3}}},
]


def down(job):
    return '(max(up{job="%s"}) or vector(0)) == bool 0' % job


def happened(counter):
    return "(sum(increase(%s[5m])) or vector(0)) > bool 0" % counter


def present(selector):
    return "(max(%s) or vector(0)) > bool 0" % selector


def above(expr, limit):
    return "(max(%s) or vector(0)) > bool %s" % (expr, limit)


def below(expr, limit):
    return "(min(%s) or vector(1)) < bool %s" % (expr, limit)


def greatest(*exprs):
    """The largest of several one-value expressions. PromQL's max takes one vector, so each joins it under a label
    of its own, where VictoriaMetrics takes them as arguments."""
    if not CLOUD:
        return "max(%s)" % ", ".join(exprs)
    return "max(%s)" % " or ".join('label_replace(%s, "term", "%d", "", "")' % (expr, i) for i, expr in enumerate(exprs))


def status(*rules):
    return greatest(*["(%s) * %d" % (cond, code) for code, cond in rules], "vector(0)")


def known(expr):
    return "(%s) >= 0" % expr


def idle_when_empty(expr):
    return "(%s) or vector(%d)" % (known(expr), IDLE)


def p95(histogram, by=""):
    return "histogram_quantile(0.95, sum by (le%s) (rate(%s[5m])))" % (by, histogram)


LAST_READ = "claude_limits_last_read_outcome{outcome%s}"
RECEIVE_P95 = p95('rpc_server_call_duration_bucket{job="otelcol"}')
INSERT_AVG = ("sum(rate(ClickHouseProfileEvents_InsertQueryTimeMicroseconds[5m])) / "
              "sum(rate(ClickHouseProfileEvents_InsertQuery[5m])) / 1e6")
DS_QUERY_P95 = p95('grafana_http_request_duration_seconds_bucket{handler="/api/ds/query"}')
VM_CPU = 'rate(process_cpu_seconds_total{job="victoria-metrics"}[5m]) / vm_available_cpu_cores'
FAILED_READINGS = "count(sysmon_machine_reading_ok == 0) or vector(0)"

CODEX_STALL_SECONDS = 90
CODEX_AGE = "time() - max(codex_reader_last_success_timestamp_seconds > 0)"
CODEX_WAIT = "time() - " + greatest("codex_reader_last_success_timestamp_seconds", "codex_reader_start_timestamp_seconds")
CODEX_RATE = "sum(rate(codex_reader_events_total[5m])) * 60"
CODEX_BYTES = "sum(rate(codex_reader_bytes_total[5m]))"
CLAUDE_RATE = "sum(rate(otelcol_exporter_sent_log_records[5m])) * 60"

COMPONENTS = [
    ("machine", status(
        (DOWN, down("machine")),
        (MISSING_READINGS, "(%s) > bool 0" % FAILED_READINGS),
        (SLOW, above('sysmon_sample_duration_seconds{collector="machine"}', 1)),
        (SLOW, above('scrape_duration_seconds{job="machine"}', 1)))),
    ("apps", status(
        (DOWN, down("apps")),
        (SLOW, above('sysmon_sample_duration_seconds{collector="apps"}', 5)),
        (SLOW, above('scrape_duration_seconds{job="apps"}', 1)))),
    ("plan limits", status(
        (DOWN, down("claude-reads")),
        (READ_FAILED, present(LAST_READ % '!~"ok|no_login|login_expired|http_401|http_429|http_5.."')),
        (NO_LOGIN, present(LAST_READ % '="no_login"')),
        (LOGIN_EXPIRED, present(LAST_READ % '=~"login_expired|http_401"')),
        (STALLED, "(max(time() - claude_limits_last_success_timestamp_seconds) * max(%s) or vector(0)) > bool 900"
         % (LAST_READ % '="ok"')),
        (ERRORS, present(LAST_READ % '=~"http_5.."')),
        (THROTTLED, present(LAST_READ % '="http_429"')),
        (SLOW, above("claude_limits_last_read_duration_seconds", 5)))),
    ("VictoriaMetrics", status(
        (DOWN, down("victoria-metrics")),
        (REJECTING, present("vm_storage_is_read_only")),
        (ERRORS, happened('vm_log_messages_total{level=~"error|fatal|panic"}')),
        (LOW_DISK, below("vm_free_disk_space_bytes / vm_total_disk_space_bytes", 0.05)),
        (THROTTLED, happened("vm_concurrent_select_limit_timeout_total")),
        (THROTTLED, happened("vm_concurrent_insert_limit_timeout_total")),
        (SLOW, happened("vm_slow_queries_total")),
        (SLOW, above(VM_CPU, 0.8)))),
    ("Collector", status(
        (DOWN, down("otelcol")),
        (DROPPING, happened("otelcol_exporter_send_failed_log_records")),
        (DROPPING, happened("otelcol_exporter_enqueue_failed_log_records")),
        (DROPPING, happened("otelcol_receiver_refused_log_records")),
        (DROPPING, happened("otelcol_receiver_failed_log_records")),
        (BACKLOG, above("otelcol_exporter_queue_size / otelcol_exporter_queue_capacity", 0.05)),
        (SLOW, above(RECEIVE_P95, 0.5)),
        (SLOW, above("min_over_time(otelcol_exporter_in_flight_requests[%s])" % ("3m" if CLOUD else "1m"), 0)),
        *[(DROPPING, happened("otelcol_exporter_%s_metric_points" % failure))
          for failure in (("send_failed", "enqueue_failed") if CLOUD else ())])),
    ("Codex reader", status(
        (DOWN, down("codex")),
        (DOWN, "absent(codex_reader_start_timestamp_seconds) or vector(0)"),
        (STALLED, above(CODEX_WAIT, CODEX_STALL_SECONDS)),
        (ERRORS, present("codex_reader_consecutive_failures")),
        (ERRORS, happened("codex_reader_parse_errors_total")),
        (ERRORS, happened("codex_reader_read_errors_total")),
        (ERRORS, happened("codex_reader_insert_errors_total")),
        (SLOW, above("codex_reader_scan_duration_seconds", 30)))),
    ("ClickHouse", status(
        (DOWN, down("clickhouse")),
        (REJECTING, happened("ClickHouseProfileEvents_RejectedInserts")),
        (ERRORS, happened("ClickHouseProfileEvents_FailedQuery")),
        (TOO_MANY_PARTS, above("ClickHouseAsyncMetrics_MaxPartCountForPartition", 300)),
        (LOW_DISK, below("ClickHouseAsyncMetrics_FilesystemMainPathAvailableBytes / "
                         "ClickHouseAsyncMetrics_FilesystemMainPathTotalBytes", 0.05)),
        (THROTTLED, happened("ClickHouseProfileEvents_DelayedInserts")),
        (SLOW, above(INSERT_AVG, 1)))),
    ("Grafana", status(
        (DOWN, down("grafana")),
        (ERRORS, happened('grafana_http_request_duration_seconds_count{status_code=~"5.."}')),
        (ERRORS, happened('grafana_plugin_request_total{status="error"}')),
        (SLOW, above(DS_QUERY_P95, 2)))),
]
if CLOUD:
    COMPONENTS = [(name, expr) for name, expr in COMPONENTS if name not in ("VictoriaMetrics", "ClickHouse", "Grafana")]
VERDICT = greatest(*[expr for _, expr in COMPONENTS])

SCALE = {"horizontal": "scale", "vertical": "scale"}
TINTS = {"source": ("rgba(189,193,198,0.14)", "#BDC1C6"), "metric": ("rgba(127,196,184,0.16)", "#7FC4B8"),
         "telem": ("rgba(169,144,220,0.16)", "#A990DC"), "view": ("rgba(138,180,224,0.16)", "#8AB4E0")}
LINE = 2.6
PAD = 0.8
elements = []


def place(x, y, w, h):
    return {"left": x, "top": y, "right": round(100 - x - w, 2), "bottom": round(100 - y - h, 2)}


def element(kind, box, config, name=None, **extra):
    elements.append({"type": kind, "name": name or "%s %d" % (kind, len(elements) + 1), "config": config,
                     "constraint": SCALE, "placement": place(*box), **extra})
    return elements[-1]


def color(field=None, otherwise=MUTED):
    return {"fixed": otherwise, "field": field} if field else {"fixed": otherwise}


def words(box, text, size=12, tint=MUTED, align="left"):
    element("text", box, {"text": {"mode": "fixed", "fixed": text}, "color": color(otherwise=tint),
                          "size": size, "align": align, "valign": "middle"})


def reading(box, field, size=12, tint=None, align="right"):
    element("metric-value", box, {"text": {"mode": "field", "field": field, "fixed": ""},
                                  "color": color(field, "text") if tint is None else color(otherwise=tint),
                                  "size": size, "align": align, "valign": "middle"})


def group(box, caption):
    x, y, w, _ = box
    element("rectangle", box, {"text": {"mode": "fixed", "fixed": ""}},
            background={"color": {"fixed": "rgba(128,128,128,0.04)"}},
            border={"color": {"fixed": "rgba(128,128,128,0.35)"}, "width": 1, "radius": 8})
    words((x + PAD, y + 0.5, w - 2 * PAD, LINE), caption, size=11)


def node(name, box, kind, title, subtitle, figures, watched=True):
    x, y, w, h = box
    tint, stroke = TINTS[kind]
    edge = color(name + " status", stroke) if watched else color(otherwise=stroke)
    element("rectangle", box, {"text": {"mode": "fixed", "fixed": ""}}, name=name,
            background={"color": {"fixed": tint}},
            border={"color": edge, "width": 3 if watched else 1, "radius": 6}, connections=[])
    top = y + 1
    words((x + PAD, top, w - 2 * PAD, LINE), title, size=14, tint="text")
    top += LINE
    words((x + PAD, top, w - 2 * PAD, LINE), subtitle, size=11)
    top += LINE
    if watched:
        reading((x + PAD, top, w - 2 * PAD, LINE), name + " status", size=13, align="left")
        top += LINE
    for caption, field in figures:
        words((x + PAD, top, w * 0.55, LINE), caption)
        reading((x + w * 0.45, top, w * 0.55 - PAD, LINE), field, tint="text")
        top += LINE


def anchor(box, px, py):
    x, y, w, h = box
    return {"x": round((px - x - w / 2) / (w / 2), 3), "y": round(-(py - y - h / 2) / (h / 2), 3)}


def flow(source, target, into_y=None, out_y=None, dashed=True, colored_by=None):
    sx, sy, sw, sh = BOXES[source]
    tx, ty, tw, th = BOXES[target]
    start = (sx + sw, out_y if out_y is not None else sy + sh / 2)
    end = (tx, into_y if into_y is not None else ty + th / 2)
    for e in elements:
        if e["name"] == source:
            e["connections"].append({
                "source": anchor(BOXES[source], *start), "target": anchor(BOXES[target], *end),
                "targetName": target, "path": "straight",
                "color": color(colored_by + " status"), "size": {"fixed": 2, "min": 1, "max": 10},
                "lineStyle": {"style": "dashed" if dashed else "solid", "animate": False}})
    return start, end


def flow_label(point, field=None, text=None, width=12, dy=-3.6):
    box = (point[0] - width / 2, point[1] + dy, width, LINE)
    if field:
        reading(box, field, size=11, tint=MUTED, align="center")
    else:
        words(box, text, size=11, align="center")


def midpoint(start, end):
    return ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)


LOCAL_BOXES = {
    "macOS": (1, 15, 15, 11),
    "Anthropic API": (1, 41, 15, 11),
    "Claude Code": (1, 64, 15, 11),
    "Codex files": (1, 84, 15, 11),
    "machine": (23, 5, 16, 15),
    "apps": (23, 22, 16, 15),
    "plan limits": (23, 39, 16, 15),
    "VictoriaMetrics": (52, 19, 18, 21),
    "Collector": (23, 62, 16, 15),
    "Codex reader": (23, 82, 16, 15),
    "ClickHouse": (52, 72, 18, 15),
    "Grafana": (84, 47, 15, 15),
}


def figure_field(name, unit):
    properties = [{"id": "unit", "value": unit},
                  {"id": "mappings", "value": [{"type": "value", "options": {str(IDLE): {"text": "idle", "index": 0}}}]}]
    if unit == "none":
        properties.append({"id": "decimals", "value": 0})
    if unit == "percent":
        properties.append({"id": "decimals", "value": 1})
    return {"matcher": {"id": "byName", "options": name}, "properties": properties}


LOCAL_FIGURES = [
    ("processes", "sum(sysmon_process_count)", "none"),
    ("last good read", "time() - max(claude_limits_last_success_timestamp_seconds)", "s"),
    ("last event", "time() - max(tlast_change_over_time(otelcol_receiver_accepted_log_records[1d]))", "s"),
    ("machine sample", 'max(sysmon_sample_duration_seconds{collector="machine"})', "s"),
    ("machine series", 'max(scrape_samples_post_metric_relabeling{job="machine"})', "short"),
    ("apps sample", 'max(sysmon_sample_duration_seconds{collector="apps"})', "s"),
    ("apps series", 'max(scrape_samples_post_metric_relabeling{job="apps"})', "short"),
    ("limits read", "max(claude_limits_last_read_duration_seconds)", "s"),
    ("limits ok share", 'sum(increase(claude_limits_reads_total{outcome="ok"}[6h])) / '
                        "sum(increase(claude_limits_reads_total[6h])) * 100", "percent"),
    ("vm query p99", idle_when_empty('max(vm_request_duration_seconds{quantile="0.99"})'), "s"),
    ("vm cpu", "max(%s) * 100" % VM_CPU, "percent"),
    ("vm series", 'max(vm_cache_entries{type="storage/hour_metric_ids"})', "short"),
    ("vm stored", "sum(vm_data_size_bytes)", "bytes"),
    ("collector queue", "max(otelcol_exporter_queue_size)", "none"),
    ("collector p95", idle_when_empty(RECEIVE_P95), "s"),
    ("clickhouse insert", idle_when_empty(INSERT_AVG), "s"),
    ("clickhouse parts", "max(ClickHouseAsyncMetrics_MaxPartCountForPartition)", "none"),
    ("grafana p95", idle_when_empty(DS_QUERY_P95), "s"),
    ("grafana errors", '(sum(increase(grafana_plugin_request_total{status="error"}[1h])) or vector(0)) + '
                       '(sum(increase(grafana_http_request_duration_seconds_count{status_code=~"5.."}[1h])) or vector(0))',
     "none"),
    ("machine flow", 'sum_over_time(scrape_samples_post_metric_relabeling{job="machine"}[5m]) / 300',
     "count:samples/s"),
    ("apps flow", 'sum_over_time(scrape_samples_post_metric_relabeling{job="apps"}[5m]) / 300',
     "count:samples/s"),
    ("limits flow", 'sum(sum_over_time(scrape_samples_post_metric_relabeling{job=~"claude.*"}[5m])) / 300',
     "count:samples/s"),
    ("events in", "sum(rate(otelcol_receiver_accepted_log_records[5m])) * 60", "count:events/min"),
    ("events out", CLAUDE_RATE, "count:events/min"),
    ("reader scan", "max(codex_reader_scan_duration_seconds)", "s"),
    ("reader age", CODEX_AGE, "s"),
    ("reader backlog", "max(codex_reader_backlog_bytes)", "bytes"),
    ("reader flow", CODEX_BYTES, "Bps"),
    ("reader inserts", CODEX_RATE, "count:events/min"),
    ("vm queries", 'sum(rate(grafana_plugin_request_total{plugin_id="prometheus"}[5m])) * 60', "count:queries/min"),
    ("clickhouse queries", 'sum(rate(grafana_plugin_request_total{plugin_id="grafana-clickhouse-datasource"}[5m])) * 60',
     "count:queries/min"),
]
CLOUD_BOXES = {
    **{name: LOCAL_BOXES[name] for name in
       ("macOS", "Anthropic API", "Claude Code", "Codex files", "machine", "apps", "plan limits", "Codex reader")},
    "Collector": (52, 18, 18, 46),
    "Grafana Cloud": (84, 30, 15, 18),
}
METRICS_STORE = "Grafana Cloud" if CLOUD else "VictoriaMetrics"
EVENTS_STORE = "Grafana Cloud" if CLOUD else "ClickHouse"
READER_LOG = "logs/cloud-codex.log" if CLOUD else "logs/codex-reader.log"
SAMPLE_BUDGET = 15 if CLOUD else 10
CLOUD_SERIES = greatest("max(grafanacloud_instance_active_series)", "max(grafanacloud_instance_samples_per_second) * 60 / "
                        "max(grafanacloud_org_metrics_included_dpm_per_series)")
LOGS_QUEUE = '{exporter="otlp_http/logs"}'
CLOUD_FIGURES = [
    ("processes", "sum(sysmon_process_count)", "none"),
    ("last good read", "time() - max(claude_limits_last_success_timestamp_seconds)", "s"),
    ("claude events", 'sum(increase(otelcol_receiver_accepted_log_records{transport="grpc"}[1h]))', "none"),
    ("codex events", "sum(increase(codex_reader_events_total[1h]))", "none"),
    *[figure for figure in LOCAL_FIGURES if figure[0] in (
        "machine sample", "machine series", "apps sample", "apps series", "limits read", "limits ok share",
        "collector p95", "machine flow", "apps flow", "limits flow", "events out",
        "reader scan", "reader age", "reader backlog", "reader flow", "reader inserts")],
    ("events in", 'sum(rate(otelcol_receiver_accepted_log_records{transport="grpc"}[5m])) * 60', "count:events/min"),
    ("collector queue", "max(otelcol_exporter_queue_size%s)" % LOGS_QUEUE, "none"),
    ("points out", "sum(rate(otelcol_exporter_sent_metric_points[5m])) * 60", "count:points/min"),
    ("billable series", usage(CLOUD_SERIES), "short"),
    ("logs this month", usage("max(grafanacloud_org_logs_usage)"), "decgbytes"),
]
BOXES = CLOUD_BOXES if CLOUD else LOCAL_BOXES
FIGURES = CLOUD_FIGURES if CLOUD else LOCAL_FIGURES


def figure_target(name, expr):
    return {**expr, "legendFormat": name} if isinstance(expr, dict) else prom(expr, name)


def draw_sources(claude_figure, codex_figure):
    node("macOS", BOXES["macOS"], "source", "macOS", "the machine and each process", [("processes", "processes")], False)
    node("Anthropic API", BOXES["Anthropic API"], "source", "Anthropic API", "its own sign-in",
         [("last good read", "last good read")], False)
    node("Claude Code", BOXES["Claude Code"], "source", "Claude Code", "OTLP events", [claude_figure], False)
    node("Codex files", BOXES["Codex files"], "source", "Codex files", "sessions and archives", [codex_figure], False)
    node("machine", BOXES["machine"], "metric", "machine", "whole machine",
         [("sample", "machine sample"), ("series", "machine series")])
    node("apps", BOXES["apps"], "metric", "apps", "each app",
         [("sample", "apps sample"), ("series", "apps series")])
    node("plan limits", BOXES["plan limits"], "metric", "plan limits", "Claude plan",
         [("last read", "limits read"), ("reads ok, 6h", "limits ok share")])
    flow("macOS", "machine", out_y=17, colored_by="machine")
    flow("macOS", "apps", out_y=24, colored_by="apps")
    start, end = flow("Anthropic API", "plan limits", colored_by="plan limits")
    flow_label(midpoint(start, end), text="every 5 min", width=7)


def draw_cloud():
    group((20, 1, 52, 98), "bin/sysmon cloud · starts at login")
    draw_sources(("events, 1h", "claude events"), ("events, 1h", "codex events"))
    words((20, 54, 22, LINE), "collectors of sysmon-exporter :2118", size=10)
    node("Collector", BOXES["Collector"], "telem", "Collector", "OpenTelemetry :4327",
         [("queue", "collector queue"), ("receive p95", "collector p95")])
    node("Codex reader", BOXES["Codex reader"], "telem", "Codex reader", "every 30 seconds · :2117",
         [("scan", "reader scan"), ("since OK", "reader age")])
    node("Grafana Cloud", BOXES["Grafana Cloud"], "view", "Grafana Cloud", "metrics and logs",
         [("billable series", "billable series"), ("logs, month", "logs this month")], False)
    words((84, 48.5, 15, 2 * LINE), "free: 10,000 series and 50 GB of logs a month", size=10)
    start, end = flow("machine", "Collector", into_y=22, colored_by="machine")
    flow_label(midpoint(start, end), "machine flow", dy=-5)
    start, end = flow("apps", "Collector", into_y=30, colored_by="apps")
    flow_label(midpoint(start, end), "apps flow")
    start, end = flow("plan limits", "Collector", into_y=44, colored_by="plan limits")
    flow_label(midpoint(start, end), "limits flow", dy=1.5)
    start, end = flow("Claude Code", "Collector", into_y=58, dashed=False, colored_by="Collector")
    flow_label(midpoint(start, end), "events in", width=8)
    start, end = flow("Codex files", "Codex reader", colored_by="Codex reader")
    flow_label(midpoint(start, end), "reader flow", width=7)
    start, end = flow("Codex reader", "Collector", into_y=62, dashed=False, colored_by="Codex reader")
    flow_label((54, midpoint(start, end)[1]), "reader inserts")
    start, end = flow("Collector", "Grafana Cloud", out_y=34, into_y=34, dashed=False, colored_by="Collector")
    flow_label(midpoint(start, end), "points out", dy=-4.5)
    start, end = flow("Collector", "Grafana Cloud", out_y=44, into_y=44, dashed=False, colored_by="Collector")
    flow_label(midpoint(start, end), "events out", dy=1.5)


def draw_local():
    group((20, 1, 52, 55), "bin/sysmon metrics · runs until stopped")
    group((20, 58, 52, 41), "bin/sysmon telemetry · starts at login")
    draw_sources(("last event", "last event"), ("backlog", "reader backlog"))
    words((20, 54, 22, LINE), "collectors of sysmon-exporter :2113", size=10)
    node("VictoriaMetrics", BOXES["VictoriaMetrics"], "metric", "VictoriaMetrics", ":8428 data/",
         [("query p99", "vm query p99"), ("CPU of 2 cores", "vm cpu"), ("series", "vm series"), ("stored", "vm stored")])
    words((52, 41, 19, 2 * LINE), "also scrapes the Collector, Codex reader, ClickHouse, Grafana and itself", size=10)
    node("Collector", BOXES["Collector"], "telem", "Collector", "OpenTelemetry :4327",
         [("queue", "collector queue"), ("receive p95", "collector p95")])
    node("Codex reader", BOXES["Codex reader"], "telem", "Codex reader", "every 30 seconds · :2117",
         [("scan", "reader scan"), ("since OK", "reader age")])
    node("ClickHouse", BOXES["ClickHouse"], "telem", "ClickHouse", ":9327 clickhouse-data/",
         [("insert avg", "clickhouse insert"), ("max parts", "clickhouse parts")])
    node("Grafana", BOXES["Grafana"], "view", "Grafana", ":3030",
         [("query p95", "grafana p95"), ("errors, 1h", "grafana errors")])
    words((84, 62.5, 15, LINE), "bin/sysmon grafana · until logout", size=10)

    start, end = flow("machine", "VictoriaMetrics", into_y=23, colored_by="machine")
    flow_label(midpoint(start, end), "machine flow", dy=-5)
    start, end = flow("apps", "VictoriaMetrics", colored_by="apps")
    flow_label(midpoint(start, end), "apps flow")
    start, end = flow("plan limits", "VictoriaMetrics", into_y=36, colored_by="plan limits")
    flow_label(midpoint(start, end), "limits flow", dy=1.5)
    start, end = flow("Claude Code", "Collector", dashed=False, colored_by="Collector")
    flow_label(midpoint(start, end), "events in", width=8)
    start, end = flow("Collector", "ClickHouse", into_y=76, dashed=False, colored_by="ClickHouse")
    flow_label(midpoint(start, end), "events out")
    start, end = flow("Codex files", "Codex reader", colored_by="Codex reader")
    flow_label(midpoint(start, end), "reader flow", width=7)
    start, end = flow("Codex reader", "ClickHouse", into_y=83, dashed=False, colored_by="Codex reader")
    flow_label(midpoint(start, end), "reader inserts", dy=1.5)
    start, end = flow("VictoriaMetrics", "Grafana", into_y=51, colored_by="VictoriaMetrics")
    flow_label(midpoint(start, end), "vm queries", dy=-4.5)
    start, end = flow("ClickHouse", "Grafana", into_y=58, colored_by="ClickHouse")
    flow_label(midpoint(start, end), "clickhouse queries", dy=1.5)


if CLOUD:
    draw_cloud()
else:
    draw_local()

panel("stat", "Verdict", 0, 0, 4, 4, [prom(VERDICT, "Verdict")], None,
      "The worst status of any component. Healthy: all of them are OK. Slow: something works but slower than usual. "
      "Degraded: something is throttled, backed up, short of disk or failing some requests, and will usually recover "
      "on its own. Action needed: something is down or losing data until you act. With no answer from "
      f"{METRICS_STORE}, this panel cannot judge anything: run bin/sysmon status.",
      defaults={"mappings": VERDICT_MAPPINGS, "color": {"mode": "thresholds"}, "thresholds": ALL_GREEN,
                "noValue": "No answer"},
      options={"reduceOptions": LAST, "graphMode": "none", "colorMode": "background", "textMode": "value",
               "justifyMode": "center", "text": {"valueSize": 26}})
panel("stat", "Components, in the order data flows through them", 4, 0, 20, 4,
      [prom(expr, name) for name, expr in COMPONENTS], None,
      "Each component's status now. The table under the diagram says what each status means and what to do.",
      defaults={"mappings": STATUS_MAPPINGS, "color": {"mode": "thresholds"}, "thresholds": ALL_GREEN},
      options={"reduceOptions": LAST, "graphMode": "none", "colorMode": "background", "textMode": "value_and_name",
               "justifyMode": "center", "orientation": "vertical", "wideLayout": True,
               "text": {"titleSize": 13, "valueSize": 18}})
instant(panel("canvas", "How data flows through sysmon now", 0, 4, 24, 23,
              [prom(expr, name + " status") for name, expr in COMPONENTS] +
              [figure_target(name, expr) for name, expr, _ in FIGURES], None,
              "The README's diagram, live. Dashed arrows are pulls, solid arrows are pushes, and each arrow and "
              "border takes the color of the component it depends on. Figures on an arrow are what flowed through "
              "it over the last 5 minutes.",
              defaults={"noValue": "none", "color": {"mode": "thresholds"}, "thresholds": ALL_GREEN},
              overrides=[{"matcher": {"id": "byRegexp", "options": ".* status$"},
                          "properties": [{"id": "mappings", "value": STATUS_MAPPINGS}]}] +
                        [figure_field(name, unit) for name, _, unit in FIGURES],
              options={"inlineEditing": False, "showAdvancedTypes": True, "panZoom": False, "zoomToContent": False,
                       "infinitePan": False, "tooltip": {"mode": "none"},
                       "root": {"name": "root", "type": "frame", "elements": elements,
                                "background": {"color": {"fixed": "transparent"}},
                                "border": {"color": {"fixed": "transparent"}},
                                "constraint": SCALE, "placement": {"left": 0, "top": 0, "right": 0, "bottom": 0}}},
              **({"datasource": MIXED} if CLOUD else {})))
panel("state-timeline", "Status over time", 0, 27, 24, 9, [prom(expr, name) for name, expr in COMPONENTS], None,
      "One lane per component. Hover a band to see its status. Check orange bands against the error charts. "
      "The Codex reader retries failed inserts and skips malformed records.",
      defaults={"mappings": STATUS_MAPPINGS, "color": fixed("text"), "custom": {"fillOpacity": 85, "lineWidth": 0}},
      options={"showValue": "auto", "rowHeight": 0.85, "mergeValues": True, "alignValue": "left",
               "legend": {"showLegend": False}, "tooltip": {"mode": "single"}})
CLOUD_STATUSES = f"""Start with `bin/sysmon status`, then the component's log in `logs/`.

| Status | Means | Do |
|---|---|---|
| Down | The Collector cannot scrape it: it stopped, or a collector of sysmon-exporter failed its last sample or has not finished one in two intervals. When the Collector itself is down, nothing reaches Grafana Cloud and every component reads Down. | Restart cloud mode: `bin/sysmon cloud stop`, then `bin/sysmon cloud start`. |
| Login expired | The plan limits collector's Claude.ai login can no longer be renewed, which happens about a month after the sign-in, or the usage API refused it. | Sign in again: `bin/sysmon claude sign-in`. |
| No login | The plan limits collector has no Claude.ai login saved. | Sign in: `bin/sysmon claude sign-in`. |
| Read failed | The plan limits collector could not reach or understand the usage API. | Read `logs/cloud-exporter.log`. |
| Stalled | The Codex reader has gone over {CODEX_STALL_SECONDS} seconds without a successful scan, or the plan limits collector has not read for 15 minutes. | Check `{READER_LOG}` for Codex. For plan limits restart cloud mode. |
| Dropping events | The Collector refused or lost Claude Code or Codex events, or metric samples. | Read `logs/cloud-otelcol.log`, which names what Grafana Cloud refused. |
| Throttled | The usage API or its token endpoint answered 429. | Wait. The plan limits collector reads again in 5 minutes. |
| Backlog | Events or samples wait in the Collector's queue for Grafana Cloud. The queue is on disk, so it survives a restart. | Check the network, then `logs/cloud-otelcol.log`. |
| Errors | Codex scans failed, a read, parse or send failed in the last 5 minutes, or the usage API answered 5xx. | Check `{READER_LOG}` for retries or invalid records. |
| Missing readings | The machine collector failed to read part of the Mac, such as the SMC's sensors, and leaves that part off its page. | `logs/cloud-exporter.log` names the reading. It retries every sample. |
| Slow | A Codex scan took over 30 seconds, or another service was slower than usual. | Watch the latency charts below. |
"""
panel("text", "What a status means and what to do", 0, 36, 24, 16 if CLOUD else 20, [], None, None,
      options={"mode": "markdown", "content": CLOUD_STATUSES if CLOUD else f"""Start with `bin/sysmon status`, then the component's log in `logs/`.

| Status | Means | Do |
|---|---|---|
| Down | VictoriaMetrics cannot scrape it: it stopped, or a collector of sysmon-exporter failed its last sample or has not finished one in two intervals. | Restart its group: `bin/sysmon metrics stop`, then `bin/sysmon metrics`. For the Collector, Codex reader or ClickHouse, the same with `telemetry`. If the Codex scrape row is missing from `bin/sysmon status`, reload `scrape.yml` as described in the README. |
| Login expired | The plan limits collector's Claude.ai login can no longer be renewed, which happens about a month after the sign-in, or the usage API refused it. | Sign in again: `bin/sysmon claude sign-in`. |
| No login | The plan limits collector has no Claude.ai login saved. | Sign in: `bin/sysmon claude sign-in`. |
| Read failed | The plan limits collector could not reach or understand the usage API. | Read `logs/sysmon-exporter.log`. |
| Stalled | The Codex reader has gone over {CODEX_STALL_SECONDS} seconds without a successful scan, or the plan limits collector has not read for 15 minutes. | Check `logs/codex-reader.log` and ClickHouse for Codex. For plan limits restart the metrics group. |
| Rejecting inserts | A store refuses new data: VictoriaMetrics went read-only, or ClickHouse rejected an insert. | Free disk space, then read the store's log. |
| Dropping events | The Collector refused or lost Claude Code events. | Check ClickHouse, then `logs/otelcol.log`. |
| Throttled | The usage API or its token endpoint answered 429, VictoriaMetrics refused work that waited too long for a slot, or ClickHouse delayed an insert. | Wait. The plan limits collector reads again in 5 minutes. |
| Backlog | Events wait in the Collector's queue for ClickHouse. | Check ClickHouse. |
| Low disk | Under 5% of the disk is free. | Free disk space before the store stops writing. |
| Too many parts | A ClickHouse partition holds over 300 parts. It slows inserts at 1000. | Check the merges below. |
| Errors | Codex scans failed, a read, parse or insert failed in the last 5 minutes, or other requests failed. | Check `logs/codex-reader.log` for retries or invalid records. Check ClickHouse for insert failures. For other services read their log. |
| Missing readings | The machine collector failed to read part of the Mac, such as the SMC's sensors, and leaves that part off its page. | `logs/sysmon-exporter.log` names the reading. It retries every sample. |
| Slow | A Codex scan took over 30 seconds, or another service was slower than usual. | Watch the latency charts below. |
"""})

row("Collection: what the Collector scrapes every 15 to 60 seconds" if CLOUD else
    "Collection: what VictoriaMetrics scrapes every 10 seconds", 56)
panel("state-timeline", "Targets answering", 0, 57, 12, 7, [prom("max by (job) (up)", "{{job}}")], None,
      "Red is a scrape that failed. Each sysmon-exporter collector answers 503 while its last sample failed or is two intervals old, so claude goes "
      "red with a throttled or expired read. claude-reads always answers while sysmon-exporter runs.",
      defaults={"mappings": [{"type": "value", "options": {"0": {"text": "Down", "color": "red", "index": 0},
                                                            "1": {"text": "Up", "color": "green", "index": 1}}}],
                "color": fixed("text"), "custom": {"fillOpacity": 85, "lineWidth": 0}},
      options={"showValue": "never", "rowHeight": 0.85, "mergeValues": True,
               "legend": {"showLegend": False}, "tooltip": {"mode": "single"}})
chart("Scrape time by target", 12, 57, 12, [prom("max by (job) (scrape_duration_seconds)", "{{job}}")], "s",
      "How long each target took to answer. A target near its 10-second timeout is about to fail its scrapes.",
      fill=0)
chart("Samples per scrape", 0, 64, 8, [prom("max by (job) (scrape_samples_post_metric_relabeling)", "{{job}}")],
      "short", "Series each target exposes. apps stays near its 20 busiest apps." if CLOUD else
               "Series each target exposes, after the keep lists for ClickHouse and Grafana. apps grows with "
               "the number of apps running.",
      defaults={"custom": {**series(fill=0), "scaleDistribution": {"type": "log", "log": 10}}})
if not CLOUD:
    chart("Failed and timed-out scrapes", 8, 64, 8, [
        prom("sum(increase(vm_promscrape_scrapes_failed_total[5m]))", "Failed"),
        prom("sum(increase(vm_promscrape_scrapes_timed_out_total[5m]))", "Timed out")], "none",
        "Scrapes that failed over the last 5 minutes, across all targets. Targets answering shows which one.",
        overrides=[color_of("Failed", "red"), color_of("Timed out", "orange")])
    chart("Response size by target", 16, 64, 8, [prom("max by (job) (scrape_response_size_bytes)", "{{job}}")], "bytes",
          "Bytes each scrape read.", fill=0)

else:
    chart("Samples sent to Grafana Cloud", 8, 64, 8, [
        prom("sum(rate(otelcol_exporter_sent_metric_points[5m])) * 60", "Sent"),
        prom("sum(increase(otelcol_exporter_send_failed_metric_points[5m])) or vector(0)", "Lost after retries")],
        "count:/min", "Samples per minute. Every sample counts toward the free data points, and one that Grafana "
                      "Cloud refuses never arrives.",
        overrides=[color_of("Sent", "green"), color_of("Lost after retries", "dark-red")], fill=0)
    chart("Samples waiting to be sent", 16, 64, 8, [
        prom('max(otelcol_exporter_queue_size{exporter="prometheus_remote_write"})', "Queued"),
        prom("max(otelcol_exporter_prometheusremotewrite_wal_lag)", "Behind in the log")], "none",
        "Batches in the Collector's queue and its write-ahead log on disk. Both stay near zero while Grafana Cloud "
        "takes every batch.", overrides=[color_of("Queued", "purple"), color_of("Behind in the log", "orange")])

row("The collectors of sysmon-exporter", 71)
chart("Apps sample time", 0, 72, 8, [
    prom('max(sysmon_sample_duration_seconds{collector="apps"})', "Sample"),
    prom(f"vector({SAMPLE_BUDGET})", "Budget")], "s",
    f"How long reading every process took. A sample that runs past the {SAMPLE_BUDGET}-second budget fails, and the scrape "
    "answers 503 until the next one succeeds.",
    overrides=[color_of("Sample", "green"), limit_line("Budget")])
chart("Apps and processes sampled", 8, 72, 8, [
    prom("sum(sysmon_process_count)", "Processes"),
    prom("count(count by (app) (sysmon_process_count))", "Apps")], "short",
    "What the apps collector sees. Its series and sample time grow with these.",
    overrides=[color_of("Processes", "blue"), color_of("Apps", "purple")])
chart("Machine sample time", 16, 72, 8, [
    prom('max(sysmon_sample_duration_seconds{collector="machine"})', "Sample"),
    prom(FAILED_READINGS, "Failed readings")], "s",
    "How long reading the whole machine took, most of it the SMC's temperature sensors, and how many of its "
    "readings failed. A failed reading leaves only its own part of the machine off the page, and the "
    "collector's log names it.",
    overrides=[color_of("Sample", "green"),
               {"matcher": {"id": "byName", "options": "Failed readings"},
                "properties": [{"id": "unit", "value": "none"}, {"id": "decimals", "value": 0},
                               {"id": "custom.axisSoftMax", "value": 1},
                               {"id": "color", "value": fixed("red")}, {"id": "custom.axisPlacement", "value": "right"},
                               {"id": "custom.fillOpacity", "value": 0}]}])
chart("Plan limits reads by outcome", 0, 79, 10, [
    prom("sum by (outcome) (increase(claude_limits_reads_total[5m]))", "{{outcome}}")], "none",
    "One read every 5 minutes. ok is a good read, http_429 is throttling, login_expired and http_401 are a login "
    "to sign in again, no_login is a missing login and failed is anything else.",
    defaults={"custom": {**series(fill=80, stack=True, gradient="none", width=0, draw="bars")}, "decimals": 0},
    overrides=[color_of("ok", "green"), color_of("http_429", "orange"), color_of("http_401", "red"),
               color_of("login_expired", "red"), color_of("no_login", "dark-red"), color_of("failed", "purple")], interval="5m")
chart("Time since a good read", 10, 79, 7, [
    prom("time() - max(claude_limits_last_success_timestamp_seconds)", "Since a good read"),
    prom("vector(300)", "Read interval")], "s",
    "The plan limits on the Claude usage dashboard are this old. A sawtooth under the dashed line is healthy.",
    overrides=[color_of("Since a good read", "blue"), limit_line("Read interval")])
chart("Read time", 17, 79, 7, [prom("max(claude_limits_last_read_duration_seconds)", "Last read")], "s",
      "How long the last read of the usage API took.", overrides=[color_of("Last read", "green")])

if not CLOUD:
    row("VictoriaMetrics", 86)
    chart("Samples stored", 0, 87, 8, [prom("sum by (type) (rate(vm_rows_inserted_total[5m])) > 0", "{{type}}")],
          "count:/s", "Samples written per second. A drop means a target stopped answering.")
    chart("Active and new series", 8, 87, 8, [
        prom('max(vm_cache_entries{type="storage/hour_metric_ids"})', "Active this hour"),
        prom("sum(rate(vm_new_timeseries_created_total[5m])) * 60", "New per minute")], "short",
        "New series come from processes starting, since each process is its own series. Steady churn is normal here.",
        overrides=[color_of("Active this hour", "blue"),
                   {"matcher": {"id": "byName", "options": "New per minute"},
                    "properties": [{"id": "custom.axisPlacement", "value": "right"}, {"id": "color", "value": fixed("orange")}]}])
    chart("Stored data and free disk", 16, 87, 8, [
        prom("sum(vm_data_size_bytes)", "Stored"),
        prom("min(vm_free_disk_space_bytes)", "Free disk")], "bytes",
        "VictoriaMetrics goes read-only when free disk falls under its limit.",
        overrides=[color_of("Stored", "blue"),
                   {"matcher": {"id": "byName", "options": "Free disk"},
                    "properties": [{"id": "custom.axisPlacement", "value": "right"}, {"id": "color", "value": fixed("green")}]}])
    chart("Queries by path", 0, 94, 8, [
        prom('sum by (path) (rate(vm_http_requests_total{path=~"/api/v1/.*|/federate"}[5m])) * 60 > 0', "{{path}}")],
        "count:/min", "Requests per minute, mostly from Grafana.", fill=0)
    chart("Query time, 99th percentile", 8, 94, 8, [
        prom('max by (path) (vm_request_duration_seconds{quantile="0.99"}) >= 0', "{{path}}")], "s",
        "Over the last 5 minutes of each path. VictoriaMetrics logs any query over 5 seconds as slow.", fill=0)
    chart("Concurrent requests against the limit", 16, 94, 8, [
        prom("max(vm_concurrent_select_current)", "Queries"),
        prom("max(vm_concurrent_select_capacity)", "Query limit"),
        prom("max(vm_concurrent_insert_current)", "Inserts")], "none",
        "Work beyond the limit waits, which shows as Throttled.",
        overrides=[color_of("Queries", "blue"), color_of("Inserts", "green"), limit_line("Query limit")])
    chart("CPU against its 2-core limit", 0, 101, 8, [
        prom('rate(process_cpu_seconds_total{job="victoria-metrics"}[5m])', "Used"),
        prom("max(vm_available_cpu_cores)", "Limit")], "none",
        "Cores busy. GOMAXPROCS caps VictoriaMetrics at 2 cores, so heavy queries queue behind each other near the line.",
        overrides=[color_of("Used", "blue"), limit_line("Limit")])
    chart("Memory", 8, 101, 8, [
        prom('sum(sysmon_process_resident_bytes{app="victoria-metrics"})', "Resident"),
        prom('go_memstats_heap_inuse_bytes{job="victoria-metrics"}', "Heap in use")], "bytes", None,
        overrides=[color_of("Resident", "green"), color_of("Heap in use", "blue")])
    chart("Problems", 16, 101, 8, [
        prom("sum(increase(vm_slow_queries_total[5m]))", "Slow queries"),
        prom('sum(increase(vm_log_messages_total{level=~"error|fatal|panic"}[5m])) or vector(0)', "Errors logged"),
        prom('sum(increase(vm_log_messages_total{level="warn"}[5m])) or vector(0)', "Warnings logged"),
        prom("sum(increase(vm_http_request_errors_total[5m]))", "Requests refused"),
        prom('sum(increase({__name__=~"vm_concurrent_(select|insert)_limit_timeout_total"}[5m]))', "Timed out waiting")], "none",
        "Over the last 5 minutes. A failed scrape logs a warning. A query with a typo counts as a refused request. "
        "Work waits when all 4 slots are busy, which opening a dashboard does, and a query times out after 10 seconds "
        "of waiting.",
        overrides=[color_of("Slow queries", "yellow"), color_of("Errors logged", "red"),
                   color_of("Warnings logged", "orange"), color_of("Requests refused", "purple"),
                   color_of("Timed out waiting", "dark-red")])

row("Collector", 108)
ACCEPTED = "Accepted from Claude Code and Codex" if CLOUD else "Accepted from Claude Code"
WRITTEN = "Sent to Grafana Cloud" if CLOUD else "Written to ClickHouse"
EVENT_QUEUE = LOGS_QUEUE if CLOUD else ""
SOURCES = "Claude Code or Codex" if CLOUD else "Claude Code"
chart("Events in and out", 0, 109, 8, [
    prom("sum(rate(otelcol_receiver_accepted_log_records[5m])) * 60", ACCEPTED),
    prom("sum(rate(otelcol_exporter_sent_log_records[5m])) * 60", WRITTEN)], "count:/min",
    "Events per minute. The lines should match within a batch of 10 seconds.",
    overrides=[color_of(ACCEPTED, "purple"), color_of(WRITTEN, "green")], fill=0)
chart("Dropped and refused events", 8, 109, 8, [
    prom("sum(increase(otelcol_receiver_refused_log_records[5m])) or vector(0)", "Refused"),
    prom("sum(increase(otelcol_receiver_failed_log_records[5m])) or vector(0)", "Failed on receipt"),
    prom("sum(increase(otelcol_exporter_enqueue_failed_log_records[5m])) or vector(0)", "Queue full"),
    prom("sum(increase(otelcol_exporter_send_failed_log_records[5m])) or vector(0)", "Lost after retries")], "none",
    f"Events lost over the last 5 minutes. Anything above zero is {SOURCES} telemetry that never reached {EVENTS_STORE}.",
    overrides=[color_of("Refused", "orange"), color_of("Failed on receipt", "red"),
               color_of("Queue full", "purple"), color_of("Lost after retries", "dark-red")])
chart("Queue against capacity", 16, 109, 8, [
    prom("max(otelcol_exporter_queue_size%s)" % EVENT_QUEUE, "Queued"),
    prom("max(otelcol_exporter_queue_capacity%s)" % EVENT_QUEUE, "Capacity")], "none",
    f"Events wait here up to 10 seconds to form a batch. A queue that keeps growing means {EVENTS_STORE} is not keeping up.",
    defaults={"custom": {**series(), "scaleDistribution": {"type": "log", "log": 10}}},
    overrides=[color_of("Queued", "purple"), limit_line("Capacity")])
chart("Receive time", 0, 116, 8, [
    prom(p95('rpc_server_call_duration_bucket{job="otelcol"}').replace("0.95", q) + " >= 0", name)
    for q, name in (("0.5", "Median"), ("0.95", "95th percentile"), ("0.99", "99th percentile"))], "s",
    "How long Claude Code waits for the Collector to take a batch of events.", fill=0)
chart("Batch size", 8, 116, 8, [
    prom("sum(rate(otelcol_exporter_queue_batch_send_size_sum%s[5m])) / sum(rate(otelcol_exporter_queue_batch_send_size_count%s[5m]))"
         % (EVENT_QUEUE, EVENT_QUEUE), "Events per batch"),
    prom("sum(rate(otelcol_exporter_queue_batch_send_size_bytes_sum%s[5m])) / "
         "sum(rate(otelcol_exporter_queue_batch_send_size_bytes_count%s[5m]))" % (EVENT_QUEUE, EVENT_QUEUE),
         "Bytes per batch")], "none",
    "Average batch of events sent to Grafana Cloud. Bigger batches mean fewer requests." if CLOUD else
    "Average batch written to ClickHouse. Bigger batches mean fewer inserts and fewer parts to merge.",
    overrides=[color_of("Events per batch", "purple"),
               {"matcher": {"id": "byName", "options": "Bytes per batch"},
                "properties": [{"id": "unit", "value": "bytes"}, {"id": "custom.axisPlacement", "value": "right"},
                               {"id": "color", "value": fixed("text")}]}], fill=0)
chart("CPU and memory", 16, 116, 8, [
    prom("rate(otelcol_process_cpu_seconds[5m]) * 100", "CPU"),
    prom("otelcol_process_memory_rss", "Resident"),
    prom("otelcol_process_runtime_heap_alloc_bytes", "Heap")], "percent", "100% is one core fully busy.",
    overrides=[color_of("CPU", "blue")] + [
        {"matcher": {"id": "byName", "options": name},
         "properties": [{"id": "unit", "value": "bytes"}, {"id": "custom.axisPlacement", "value": "right"},
                        {"id": "color", "value": fixed(tint)}]} for name, tint in (("Resident", "green"), ("Heap", "purple"))],
    fill=0)

row("Codex reader", 123)
chart("Time since last successful scan", 0, 124, 8, [
    prom(CODEX_AGE, "Since success"), prom(f"vector({CODEX_STALL_SECONDS})", "Stalled")], "s",
    f"A scan can succeed with no new events. The first scan has {CODEX_STALL_SECONDS} seconds from startup to succeed. "
    "Until then only the threshold appears.", overrides=[color_of("Since success", "green"), limit_line("Stalled")])
chart("Scan duration", 8, 124, 8, [
    prom("max(codex_reader_scan_duration_seconds)", "Last scan")], "s",
    "Time spent reading sessions and writing batches. A scan over 30 seconds counts as slow.",
    overrides=[color_of("Last scan", "blue")])
chart("Uncommitted session data", 16, 124, 8, [
    prom("max(codex_reader_backlog_bytes)", "Backlog")], "bytes",
    "Bytes waiting for a checkpoint. A partial line waits for its newline. A growing backlog can indicate "
    "a slow backfill or a failed insert.", overrides=[color_of("Backlog", "orange")])
chart("Session data read", 0, 131, 8, [prom(CODEX_BYTES, "Read")], "Bps",
      "Source bytes processed per second over the last 5 minutes. An idle reader can show zero.")
chart("Scan failures and retries", 8, 131, 8, [
    prom("max(codex_reader_consecutive_failures)", "Consecutive failures"),
    prom("sum(increase(codex_reader_retries_total[5m]))", "Retries in 5 min")], "none",
    f"Check the reader log and {'the Collector' if CLOUD else 'ClickHouse'} when scans repeatedly fail.",
    overrides=[color_of("Consecutive failures", "red"), color_of("Retries in 5 min", "orange")], fill=0)
chart("Errors by stage", 16, 131, 8, [
    prom("sum(increase(codex_reader_%s_errors_total[5m]))" % stage, stage.capitalize())
    for stage in ("read", "parse", "insert")], "none",
    f"Errors in the last 5 minutes. Inspect {READER_LOG} for unreadable files, invalid records "
    "and failed inserts.", fill=0)

if not CLOUD:
    row("ClickHouse", 138)
    chart("Inserts and rows", 0, 139, 8, [
        prom("sum(rate(ClickHouseProfileEvents_InsertQuery[5m])) * 60", "Inserts"),
        prom("sum(rate(ClickHouseProfileEvents_InsertedRows[5m])) * 60", "Rows")], "count:/min",
        "Per minute across all clients, including the Collector and Codex reader.",
        overrides=[color_of("Inserts", "purple"),
                   {"matcher": {"id": "byName", "options": "Rows"},
                    "properties": [{"id": "custom.axisPlacement", "value": "right"}, {"id": "color", "value": fixed("green")}]}],
        fill=0)
    chart("Query time, average", 8, 139, 8, [
        prom(known(INSERT_AVG), "Insert"),
        prom(known("sum(rate(ClickHouseProfileEvents_SelectQueryTimeMicroseconds[5m])) / "
                   "sum(rate(ClickHouseProfileEvents_SelectQuery[5m])) / 1e6"), "Select")], "s",
        "Includes inserts from both telemetry sources and queries from every dashboard.",
        overrides=[color_of("Insert", "purple"), color_of("Select", "blue")], fill=0)
    chart("Failed, delayed and rejected", 16, 139, 8, [
        prom("sum(increase(ClickHouseProfileEvents_FailedInsertQuery[5m])) or vector(0)", "Failed inserts"),
        prom("sum(increase(ClickHouseProfileEvents_FailedSelectQuery[5m])) or vector(0)", "Failed selects"),
        prom("sum(increase(ClickHouseProfileEvents_DelayedInserts[5m])) or vector(0)", "Delayed inserts"),
        prom("sum(increase(ClickHouseProfileEvents_RejectedInserts[5m])) or vector(0)", "Rejected inserts")], "none",
        "Over the last 5 minutes. ClickHouse delays inserts when a partition has too many parts and rejects them past 3000.",
        overrides=[color_of("Failed inserts", "red"), color_of("Failed selects", "orange"),
                   color_of("Delayed inserts", "yellow"), color_of("Rejected inserts", "dark-red")])
    chart("Parts and merges", 0, 146, 8, [
        prom("max(ClickHouseAsyncMetrics_MaxPartCountForPartition)", "Most parts in a partition"),
        prom("max(ClickHouseMetrics_PartsActive)", "Active parts"),
        prom("max(ClickHouseMetrics_Merge)", "Merges running")], "none",
        "Every insert writes a part, and merges fold them together. Parts that climb faster than merges fold them "
        "lead to delayed inserts at 1000 in a partition.",
        overrides=[color_of("Most parts in a partition", "purple"), color_of("Active parts", "blue"),
                   color_of("Merges running", "green")], fill=0)
    chart("Memory", 8, 146, 8, [prom("max(ClickHouseMetrics_MemoryTracking)", "Tracked")], "bytes",
          "Memory ClickHouse accounts for across queries, merges and caches.", overrides=[color_of("Tracked", "purple")])
    chart("Stored data and free disk", 16, 146, 8, [
        prom("max(ClickHouseAsyncMetrics_TotalBytesOfMergeTreeTables)", "Stored"),
        prom("min(ClickHouseAsyncMetrics_FilesystemMainPathAvailableBytes)", "Free disk")], "bytes", None,
        overrides=[color_of("Stored", "purple"),
                   {"matcher": {"id": "byName", "options": "Free disk"},
                    "properties": [{"id": "custom.axisPlacement", "value": "right"}, {"id": "color", "value": fixed("green")}]}])
    panel("timeseries", "Events stored by source", 0, 153, 10, 7, [sql(
        "SELECT $__timeInterval(Timestamp) AS time, source_name, count() AS events FROM ("
        "SELECT Timestamp, 'Claude' AS source_name FROM otel.otel_logs WHERE $__timeFilter_ms(Timestamp) "
        "UNION ALL SELECT Timestamp, 'Codex' AS source_name FROM otel.codex_events WHERE $__timeFilter_ms(Timestamp)"
        ") GROUP BY time, source_name ORDER BY time, source_name")], "short",
        "Events by the time they happened. Codex retries count once. The sources record different kinds of events.",
        defaults={"custom": series(fill=70, stack=True, gradient="none", width=0, draw="bars"), "min": 0,
                  "color": {"mode": "palette-classic"}, "displayName": "${__field.labels.source_name}"},
        options=TS_OPTS, interval="1m")
    panel("stat", "Age of newest event", 10, 153, 6, 7, [sql(
        "SELECT (SELECT dateDiff('second', maxOrNull(Timestamp), now()) FROM otel.otel_logs) AS Claude, "
        "(SELECT dateDiff('second', maxOrNull(Timestamp), now()) FROM otel.codex_events) AS Codex", table=True)], "s",
        "Age increases when the client is idle. Use scan health and the Collector queue to diagnose delays.",
        defaults={"color": fixed("purple"), "decimals": 0},
        options={"reduceOptions": LAST, "graphMode": "none", "colorMode": "value", "textMode": "value_and_name",
                 "justifyMode": "center", "text": {"valueSize": 30}})
    instant(panel("table", "Errors in the time range, by code", 16, 153, 8, 7, [
        {**prom('sort_desc(label_replace(increase({__name__=~"ClickHouseErrorMetric_.+", __name__!="ClickHouseErrorMetric_ALL"}[$__range]) keep_metric_names > 0, '
                '"error", "$1", "__name__", "ClickHouseErrorMetric_(.+)"))'), "format": "table"}], "none",
        "Every error ClickHouse raised, by its name, including failed queries typed by hand and errors ClickHouse "
        "recovered from on its own. A query that bounds the time with toDateTime on both sides raises TYPE_MISMATCH "
        "and still succeeds, so read Failed, delayed and rejected for queries that failed.",
        defaults={"decimals": 0, "noValue": "No errors"},
        options={"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": "Value", "desc": True}]},
        transformations=[{"id": "organize", "options": {
            "excludeByName": {"Time": True, "__name__": True, "job": True, "instance": True},
            "renameByName": {"error": "Error", "Value": "Count"}}}]))

    SOURCE_COLORS = [color_of("Claude", "purple"), color_of("Codex", "green")]
    chart("Events written to ClickHouse", 0, 160, 12, [
        prom(CLAUDE_RATE, "Claude"), prom(CODEX_RATE, "Codex")], "count:events/min",
        "Rows acknowledged per minute over the last 5 minutes, including retries and backfills. "
        "Compare with stored events by event time above.", overrides=SOURCE_COLORS, fill=0)
    chart("Table storage by source", 12, 160, 12, [
        prom("max by (source) (sysmon_telemetry_storage_bytes)", "{{source}}")], "bytes",
        "Allocated disk space per table sampled by the Codex reader every 5 minutes. "
        "During merges old and new parts can temporarily coexist.", overrides=SOURCE_COLORS)

    row("Grafana", 167)
    chart("Requests by status", 0, 168, 8, [
        prom("sum by (status_code) (rate(grafana_http_request_duration_seconds_count[5m])) * 60", "{{status_code}}")],
        "count:/min", "Requests per minute from the browser.", fill=0,
        overrides=[{"matcher": {"id": "byRegexp", "options": "5.."}, "properties": [{"id": "color", "value": fixed("red")}]},
                   {"matcher": {"id": "byRegexp", "options": "4.."}, "properties": [{"id": "color", "value": fixed("orange")}]}])
    chart("Request time by handler, 95th percentile", 8, 168, 8, [
        prom(p95("grafana_http_request_duration_seconds_bucket", ", handler") + " > 0", "{{handler}}")], "s",
        "Panels load through /api/ds/query, so that line is what a dashboard feels like.", fill=0)
    chart("Data source queries by outcome", 16, 168, 8, [
        prom('sum by (plugin_id, status) (rate(grafana_plugin_request_total{endpoint="queryData"}[5m])) * 60',
             "{{plugin_id}} {{status}}")], "count:/min",
        "prometheus is VictoriaMetrics. An error that ClickHouse or VictoriaMetrics caused is marked downstream in "
        "Grafana's own metrics.", fill=0,
        overrides=[{"matcher": {"id": "byRegexp", "options": ".* error"}, "properties": [{"id": "color", "value": fixed("red")}]}])
    chart("Data source query time, 95th percentile", 0, 175, 8, [
        prom(p95('grafana_plugin_request_duration_seconds_bucket{endpoint="queryData"}', ", plugin_id") + " >= 0",
             "{{plugin_id}}")], "s", "Time from Grafana asking a data source to its answer.", fill=0)
    chart("Goroutines and heap", 8, 175, 8, [
        prom('go_goroutines{job="grafana"}', "Goroutines"),
        prom('go_memstats_heap_inuse_bytes{job="grafana"}', "Heap in use")], "none",
        "Goroutines that only climb point at a leak.",
        overrides=[color_of("Goroutines", "blue"),
                   {"matcher": {"id": "byName", "options": "Heap in use"},
                    "properties": [{"id": "unit", "value": "bytes"}, {"id": "custom.axisPlacement", "value": "right"},
                                   {"id": "color", "value": fixed("green")}]}], fill=0)
    chart("CPU and open files", 16, 175, 8, [
        prom('rate(process_cpu_seconds_total{job="grafana"}[5m]) * 100', "CPU"),
        prom('process_open_fds{job="grafana"}', "Open files")], "percent", "100% is one core fully busy.",
        overrides=[color_of("CPU", "blue"),
                   {"matcher": {"id": "byName", "options": "Open files"},
                    "properties": [{"id": "unit", "value": "none"}, {"id": "custom.axisPlacement", "value": "right"},
                                   {"id": "color", "value": fixed("text")}]}], fill=0)

if CLOUD:
    row("Grafana Cloud and its free tier", 138)
    chart("Events stored by source", 0, 139, 12, [
        logql('sum by (service_name) (count_over_time({service_name=~"claude-code|codex"}[$__auto]))',
              "{{service_name}}")], "short",
        "Events by the time they happened. Codex events resent after a failed send count twice.",
        defaults={"custom": series(fill=70, stack=True, gradient="none", width=0, draw="bars"),
                  "color": {"mode": "palette-classic"}}, interval="1m")
    chart("Billable series against the free 10,000", 12, 139, 12, [
        usage("max(grafanacloud_instance_active_series)", "Active series"),
        usage("max(grafanacloud_instance_samples_per_second) * 60 / "
              "max(grafanacloud_org_metrics_included_dpm_per_series)", "Data points per minute"),
        usage("max(grafanacloud_org_metrics_included_series)", "Free limit")], "short",
        "Grafana Cloud bills the higher of the two lines, taking the 95th percentile over the month. A series "
        "scraped every 15 seconds adds four data points a minute, and every new process starts series of its own.",
        overrides=[color_of("Active series", "blue"), color_of("Data points per minute", "orange"),
                   limit_line("Free limit")], fill=0)
    chart("Logs this month against the free 50 GB", 0, 146, 8, [
        usage("max(grafanacloud_org_logs_usage)", "Used"),
        usage("max(grafanacloud_org_logs_included_usage)", "Free limit")], "decgbytes",
        "Log bytes sent since the month began.",
        overrides=[color_of("Used", "purple"), limit_line("Free limit")])
    chart("Logs received", 8, 146, 8, [
        usage("sum(grafanacloud_logs_instance_bytes_received_per_second)", "Received")], "Bps",
        "Bytes per second reaching Grafana Cloud's logs.", overrides=[color_of("Received", "purple")])
    chart("Logs Grafana Cloud refused", 16, 146, 8, [
        usage("sum by (reason) (grafanacloud_logs_instance_discarded_bytes_per_second)", "{{reason}}")], "Bps",
        "Bytes refused per second, by reason. rate_limited means over the ingestion rate limit, "
        "greater_than_max_sample_age means a resend older than 7 days, and structured_metadata_too_large means "
        "an event with too many or too long fields.", fill=0)

row("What sysmon costs the Mac", 182)
STACK = ('{app=~"sysmon-exporter|otelcol-contrib"}' if CLOUD else
         '{app=~"sysmon-exporter|victoria-metrics|otelcol-contrib|clickhouse|grafana|gpx_.*"}')


def by_service(metric, rate=True):
    measured = "rate(%s%s[$__rate_interval])" % (metric, STACK) if rate else metric + STACK
    return 'sum by (app) (label_replace(%s, "app", "grafana", "app", "gpx_.*"))' % measured


COST = "" if CLOUD else " Grafana includes its data source plugins, which run as processes of their own."
SERVICE_COLORS = [color_of(app, tint) for app, tint in (
    ("sysmon-exporter", "blue"), ("victoria-metrics", "green"),
    ("otelcol-contrib", "purple"), ("clickhouse", "orange"), ("grafana", "text"), ("Codex reader", "yellow"))
    if not CLOUD or app in ("sysmon-exporter", "otelcol-contrib", "Codex reader")]
chart("CPU by service", 0, 183, 8, [prom(by_service("sysmon_process_cpu_seconds_total") + " * 100", "{{app}}"),
    prom("rate(codex_reader_cpu_seconds_total[$__rate_interval]) * 100", "Codex reader")],
      "percent", "100% is one core fully busy." + COST, h=8, fill=45, stack=True, overrides=SERVICE_COLORS)
chart("Memory by service", 8, 183, 8, [prom(by_service("sysmon_process_resident_bytes", rate=False), "{{app}}"),
    prom("codex_reader_resident_bytes", "Codex reader")],
      "bytes", "Resident memory." + COST, h=8, fill=45, stack=True, overrides=SERVICE_COLORS)
chart("Power by service", 16, 183, 8, [prom(by_service("sysmon_process_energy_joules_total"), "{{app}}"),
    prom("rate(codex_reader_energy_joules_total[$__rate_interval])", "Codex reader")],
      "watt", "macOS's estimate of each service's power draw." + COST, h=8, fill=45, stack=True, overrides=SERVICE_COLORS)

dashboard = {
    "uid": "sysmon-services",
    "title": "sysmon services",
    "tags": ["sysmon"],
    "graphTooltip": 1,
    "time": {"from": "now-1h", "to": "now"},
    "refresh": "1m" if CLOUD else "10s",
    "schemaVersion": 41,
    "panels": panels,
}
if CLOUD:
    json.dump(dashboard, sys.stdout, indent=2)
else:
    with open(Path(__file__).parent / "dashboards" / "sysmon-services.json", "w") as f:
        json.dump(dashboard, f, indent=2)
        f.write("\n")

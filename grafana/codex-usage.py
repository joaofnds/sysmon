"""Write the Codex usage dashboard for the local Grafana, or print it for Grafana Cloud with --cloud."""

import argparse
import json
import sys
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--cloud", action="store_true", help="print the Grafana Cloud dashboard instead")
CLOUD = parser.parse_args().cloud

CH = {"type": "grafana-clickhouse-datasource", "uid": "clickhouse"}
LOKI = {"type": "loki", "uid": "grafanacloud-logs"}
SQL = {"type": "__expr__", "uid": "__expr__"}
DS = LOKI if CLOUD else CH
panels = []
dimensions = ("model", "effort", "role", "source")
variables = []
scope = "FROM otel.codex_events\nWHERE $__timeFilter(Timestamp)"
for name in dimensions:
    if CLOUD:
        query = {"refId": "LokiVariableQueryEditor-VariableQuery", "type": 2, "label": name,
                 "stream": '{service_name="codex"} | event="turn_start"'}
        definition = f"{name} of Codex turn starts"
    else:
        query = f"SELECT DISTINCT {name} {scope} AND {name} != '' ORDER BY {name}"
        definition = query
        query = {"editorType": "sql", "rawSql": query}
    variables.append({
        "name": name, "label": name.capitalize(), "type": "query", "datasource": DS,
        "query": query, "definition": definition,
        "multi": True, "includeAll": True, "refresh": 2, "options": [],
        "current": {"text": "All", "value": "$__all"},
    })
    if CLOUD:
        variables[-1]["allValue"] = ".*"

filtered = scope + "".join(
    f"\n  AND $__conditionalAll({name} IN (${{{name}:sqlstring}}), ${name})"
    for name in dimensions
)

# Every Codex field but service_name is structured metadata, so the filters are label
# filters after the stream selector. A filter on "All" matches lines that lack the field.
CODEX = '{service_name="codex"}'
CODEX_FILTERED = CODEX + "".join(f' | {name}=~"${name}"' for name in dimensions)
OVER_RANGE = "$__range"
PER_BUCKET = "$__auto"
TIMESTAMP_MS = " | label_format observed=`{{ __timestamp__ | unixEpochMillis }}`"
PRESSURE = (" | context_window > 0"
            " | label_format pressure=`{{ divf (mulf .context_tokens 100) .context_window }}`")
FAILED = ' | label_format failed=`{{ if eq .event "tool_failure" }}1{{ else }}0{{ end }}`'
LIMIT_WINDOW = (" | label_format limit_window=`{{ if eq .window_minutes \"10080\" }}weekly"
                "{{ else if eq (mod (int .window_minutes) 60) 0 }}{{ div (int .window_minutes) 60 }}h"
                "{{ else }}{{ .window_minutes }}m{{ end }}`")
LIMITS = CODEX + ' | event="limit" | window_minutes > 0' + LIMIT_WINDOW


def events(names, selection=CODEX_FILTERED):
    return f'{selection} | event=~"{names}"'


def grouped(by):
    return f" by ({by}) " if by else ""


def count(selection, window, by=""):
    return f"sum{grouped(by)}(count_over_time({selection} [{window}]))"


def total(selection, field, window, by=""):
    return f"sum{grouped(by)}(sum_over_time({selection} | unwrap {field} [{window}]))"


def quantile(q, selection, field, window, by=""):
    return f'quantile_over_time({q}, {selection} | {field}!="" | unwrap {field} [{window}]) by ({by})'


def peak(selection, field, window, by=""):
    return f"max_over_time({selection} | unwrap {field} [{window}]) by ({by})"


def latest(selection, field, window, by=""):
    return f"last_over_time({selection} | unwrap {field} [{window}]) by ({by})"


def share(part, whole):
    return f"100 * {part} / ({whole} > 0)"


def distinct_sessions(selection, window, by=""):
    inner = f"sum by ({by + ', ' if by else ''}session) (count_over_time({selection} [{window}]))"
    return f"count{grouped(by)}({inner})"


def padded(expr, by, missing):
    """Give a table input a row for every group in the range, so a SQL join finds its columns.

    A query that matches nothing reaches the SQL expression as a table without columns,
    and a join on it fails. The rows added carry `missing`: 0 where nothing counts as
    zero, and -1 where a missing reading must show as blank.
    """
    every_group = f"sum by ({by}) (count_over_time({CODEX} [{OVER_RANGE}]))"
    return f"{expr} or ({missing} * {every_group})"


def clickhouse(kind, query):
    return [{"refId": "A", "datasource": CH, "editorType": "sql",
             "format": 0 if kind == "timeseries" else 1, "rawSql": query}]


def loki(series, kind):
    return [{"refId": chr(65 + i), "datasource": LOKI, "expr": expr, "legendFormat": legend,
             "queryType": kind} for i, (legend, expr) in enumerate(series)]


def joined(inputs, query):
    targets = [{"refId": name, "datasource": LOKI, "expr": expr, "queryType": "instant", "hide": True}
               for name, expr in inputs.items()]
    return targets + [{"refId": "result", "datasource": SQL, "type": "sql", "expression": query}]


def row(title, y):
    panels.append({"id": len(panels) + 1, "type": "row", "title": title,
                   "gridPos": {"x": 0, "y": y, "w": 24, "h": 1},
                   "collapsed": False, "panels": []})


def panel(kind, title, x, y, w, h, targets, description, defaults, options, overrides=None):
    panels.append({
        "id": len(panels) + 1, "type": kind, "title": title, "description": description,
        "gridPos": {"x": x, "y": y, "w": w, "h": h}, "datasource": DS,
        "targets": targets,
        "fieldConfig": {"defaults": defaults, "overrides": overrides or []},
        "options": options, "maxDataPoints": 100,
    })


def stat(title, x, expression, cloud, description, unit="short", color="blue"):
    if CLOUD:
        targets = loki([(title, cloud)], "instant")
    else:
        targets = clickhouse("stat", f"SELECT {expression} AS value\n{filtered}")
    panel("stat", title, x, 0, 4, 4, targets, description,
          {"unit": unit, "color": {"mode": "fixed", "fixedColor": color}},
          {"reduceOptions": {"calcs": ["lastNotNull"]}, "graphMode": "none", "textMode": "value"})


def chart(title, x, y, columns, condition, cloud, description, unit="short", *, bars=False,
          split=None, account=False):
    dimension = f"{split} AS series, " if split else ""
    query = (f"SELECT $__timeInterval(Timestamp) AS time, {dimension}{columns}\n"
             f"{scope if account else filtered}\n  AND {condition}\n"
             f"GROUP BY time{', series' if split else ''} ORDER BY time")
    style = {"drawStyle": "line", "lineWidth": 2, "showPoints": "always", "pointSize": 4,
             "fillOpacity": 8, "spanNulls": False}
    if bars:
        style = {"drawStyle": "bars", "fillOpacity": 85, "lineWidth": 0,
                 "stacking": {"mode": "normal"}}
    defaults = {"unit": unit, "custom": style, "min": 0, "color": {"mode": "palette-classic"}}
    if unit == "percent":
        defaults["max"] = 100
    if CLOUD:
        targets = loki(cloud, "range")
    else:
        targets = clickhouse("timeseries", query)
        if split:
            defaults["displayName"] = "${__field.labels.series}"
    panel("timeseries", title, x, y, 12, 8, targets, description, defaults,
          {"legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
           "tooltip": {"mode": "multi", "sort": "desc"}})


def table(title, x, y, w, query, cloud, description):
    overrides = [
        {"matcher": {"id": "byRegexp", "options": pattern},
         "properties": [{"id": "unit", "value": unit}]}
        for pattern, unit in [(r".* %$", "percent"), (r"^Time to .*|.* time$", "ms"),
                              ("^(Observed|Reset|Last active)$", "dateTimeAsLocal")]
    ]
    overrides[0]["properties"].append({"id": "decimals", "value": 1})
    targets = joined(*cloud) if CLOUD else clickhouse("table", query)
    panel("table", title, x, y, w, 8, targets, description, {"unit": "short"}, {"showHeader": True}, overrides)


usage = "event = 'usage'"
completed = "event = 'turn_complete'"
cache = "100 * sum(cached_tokens) / nullIf(sum(input_tokens), 0)"
reasoning = "100 * sum(reasoning_tokens) / nullIf(sum(output_tokens), 0)"
tokens = "sum(input_tokens + output_tokens)"
fresh = "sum(input_tokens - cached_tokens)"
pressure = "100 * context_tokens / nullIf(context_window, 0)"

USAGE = events("usage")
COMPLETED = events("turn_complete")
TOOL = events("tool")
OUTCOMES = events("tool_success|tool_failure") + FAILED


def fresh_input(window, by=""):
    return f"{total(USAGE, 'input_tokens', window, by)} - {total(USAGE, 'cached_tokens', window, by)}"


def tokens_in_and_out(window, by=""):
    return f"{total(USAGE, 'input_tokens', window, by)} + {total(USAGE, 'output_tokens', window, by)}"


def cache_share(window):
    return share(total(USAGE, "cached_tokens", window), total(USAGE, "input_tokens", window))


def reasoning_share(window):
    return share(total(USAGE, "reasoning_tokens", window), total(USAGE, "output_tokens", window))


stat("Sessions", 0, "uniqExact(session)", distinct_sessions(CODEX_FILTERED, OVER_RANGE),
     "Distinct sessions with events, including subagents unless filtered.")
stat("Completed turns", 4, "countIf(event = 'turn_complete')", count(COMPLETED, OVER_RANGE),
     "Turns that finished within the selected range.")
stat("Input + output tokens", 8, tokens, tokens_in_and_out(OVER_RANGE),
     "Includes cache reads and reasoning once each. Token volume does not measure spend.")
stat("Input from cache", 12, cache, cache_share(OVER_RANGE),
     "Cached input divided by all input, weighted by tokens.", "percent", "green")
stat("Reasoning share", 16, reasoning, reasoning_share(OVER_RANGE),
     "Reasoning tokens as a share of all output.", "percent", "purple")
stat("Median turn", 20, "medianExactIf(duration_ms, event = 'turn_complete')",
     quantile(0.5, COMPLETED, "duration_ms", OVER_RANGE),
     "Elapsed time of completed turns with timing data.", "ms", "orange")

row("Plan limits across all sessions", 4)
window = ("concat(limit_id, ' · ', multiIf(window_minutes = 10080, 'weekly', "
          "window_minutes % 60 = 0, concat(toString(intDiv(window_minutes, 60)), 'h'), "
          "concat(toString(window_minutes), 'm')))")
limits = "event = 'limit' AND window_minutes > 0"
LIMIT_GROUP = "limit_id, limit_window"
limit_inputs = {
    "used": padded(latest(LIMITS, "used_percent", OVER_RANGE, LIMIT_GROUP), LIMIT_GROUP, -1),
    "observed": padded(peak(LIMITS + TIMESTAMP_MS, "observed", OVER_RANGE, LIMIT_GROUP), LIMIT_GROUP, -1),
    "resets": padded(latest(LIMITS, "resets_at", OVER_RANGE, LIMIT_GROUP), LIMIT_GROUP, -1),
}
table("Last reported usage and reset", 0, 5, 12, f"""SELECT {window} AS Window,
  argMax(used_percent, Timestamp) AS `Used %`,
  toUnixTimestamp64Milli(max(Timestamp)) AS Observed,
  nullIf(argMax(resets_at, Timestamp), 0) * 1000 AS Reset
{scope} AND {limits}
GROUP BY Window ORDER BY Window""", (limit_inputs, """SELECT CONCAT(used.limit_id, ' · ', used.limit_window) AS `Window`,
  used.__value__ AS `Used %`, observed.__value__ AS Observed,
  CASE WHEN resets.__value__ > 0 THEN resets.__value__ * 1000 END AS Reset
FROM used
JOIN observed ON observed.limit_id <=> used.limit_id AND observed.limit_window <=> used.limit_window
JOIN resets ON resets.limit_id <=> used.limit_id AND resets.limit_window <=> used.limit_window
WHERE used.__value__ >= 0
ORDER BY `Window`"""),
      "Latest sample per limit in the time range. Check Observed before relying on an old reading. Session filters do not apply.")
chart("Limit usage over time", 12, 5, "argMax(used_percent, Timestamp) AS used", limits,
      [("{{limit_id}} · {{limit_window}}", latest(LIMITS, "used_percent", PER_BUCKET, LIMIT_GROUP))],
      "Last reported percentage per bucket. A drop can indicate a reset. Session filters do not apply.",
      "percent", split=window, account=True)

row("Turn activity and response time", 13)
chart("Turn outcomes", 0, 14,
      "countIf(event = 'turn_complete') AS Completed, countIf(event = 'turn_aborted') AS Aborted",
      "event IN ('turn_complete', 'turn_aborted')",
      [("Completed", count(COMPLETED, PER_BUCKET)), ("Aborted", count(events("turn_aborted"), PER_BUCKET))],
      "An abort can be a user interruption. A turn still running has no outcome yet.", bars=True)
chart("Turns started by role", 12, 14, "count() AS starts", "event = 'turn_start'",
      [("{{role}}", count(events("turn_start"), PER_BUCKET, "role"))],
      "Compare main conversation activity with subagent work. Each session counts its own starts.", bars=True, split="role")
for x, title, field, description in [
    (0, "Time to first token", "ttft_ms", "How long a completed turn waited for its first token."),
    (12, "End-to-end turn duration", "duration_ms", "Elapsed time including tool work and waits."),
]:
    chart(title, x, 22, f"medianExact({field}) AS Median, quantileExact(0.95)({field}) AS P95",
          f"{completed} AND {field} IS NOT NULL",
          [("Median", quantile(0.5, COMPLETED, field, PER_BUCKET)),
           ("P95", quantile(0.95, COMPLETED, field, PER_BUCKET))],
          description + " Only turns with recorded timings appear.", "ms")

row("Token use and context pressure", 30)
chart("Input tokens", 0, 31, f"{fresh} AS Uncached, sum(cached_tokens) AS Cached", usage,
      [("Uncached", fresh_input(PER_BUCKET)), ("Cached", total(USAGE, "cached_tokens", PER_BUCKET))],
      "Totals per interval reflect both response volume and the amount of uncached input per response.", bars=True)
chart("Output tokens", 12, 31, "sum(output_tokens - reasoning_tokens) AS Other, sum(reasoning_tokens) AS Reasoning",
      usage,
      [("Other", f"{total(USAGE, 'output_tokens', PER_BUCKET)} - {total(USAGE, 'reasoning_tokens', PER_BUCKET)}"),
       ("Reasoning", total(USAGE, "reasoning_tokens", PER_BUCKET))],
      "Other output includes tool calls and responses to the user.", bars=True)
chart("Input reuse and reasoning share", 0, 39, f"{cache} AS `Cached input`, {reasoning} AS `Reasoning output`",
      usage, [("Cached input", cache_share(PER_BUCKET)), ("Reasoning output", reasoning_share(PER_BUCKET))],
      "Each share uses its own token total. A missing point means its denominator was zero.", "percent")
chart("Context window used", 12, 39, f"medianExact({pressure}) AS Median, max({pressure}) AS Peak",
      usage + " AND context_window > 0",
      [("Median", quantile(0.5, USAGE + PRESSURE, "pressure", PER_BUCKET)),
       ("Peak", peak(USAGE + PRESSURE, "pressure", PER_BUCKET))],
      "Input plus output tokens divided by the model window at each usage event. This estimates context pressure.", "percent")
chart("Compactions by role", 0, 47, "count() AS compactions", "event = 'compaction'",
      [("{{role}}", count(events("compaction"), PER_BUCKET, "role"))],
      "Compare context compression with the peaks above. Empty intervals have no recorded compactions.", bars=True, split="role")
chart("Uncached input by model", 12, 47, f"{fresh} AS tokens", usage,
      [("{{model}}", fresh_input(PER_BUCKET, "model"))],
      "Find which models account for newly processed input.", bars=True, split="model")

row("Models, reasoning effort and delegation", 55)
MIX = "model, effort, role"
mix_inputs = {
    "sessions": padded(distinct_sessions(events("usage|turn_complete"), OVER_RANGE, MIX), MIX, 0),
    "completed": padded(count(COMPLETED, OVER_RANGE, MIX), MIX, 0),
    "input": padded(total(USAGE, "input_tokens", OVER_RANGE, MIX), MIX, 0),
    "cached": padded(total(USAGE, "cached_tokens", OVER_RANGE, MIX), MIX, 0),
    "output": padded(total(USAGE, "output_tokens", OVER_RANGE, MIX), MIX, 0),
    "reasoning": padded(total(USAGE, "reasoning_tokens", OVER_RANGE, MIX), MIX, 0),
    "first_token": padded(quantile(0.5, COMPLETED, "ttft_ms", OVER_RANGE, MIX), MIX, -1),
    "turn_p95": padded(quantile(0.95, COMPLETED, "duration_ms", OVER_RANGE, MIX), MIX, -1),
}
same_mix = " AND ".join(f"{{0}}.{name} <=> sessions.{name}" for name in ("model", "effort", "role"))
table("Model and effort breakdown", 0, 56, 24, f"""SELECT model AS Model, effort AS Effort, role AS Role,
  uniqExact(session) AS Sessions, countIf({completed}) AS Completed,
  {fresh} AS Uncached, sum(output_tokens) AS Output,
  {cache} AS `Cache %`, {reasoning} AS `Reasoning %`,
  medianExactIf(ttft_ms, {completed}) AS `Time to first token`,
  quantileExactIf(0.95)(duration_ms, {completed}) AS `P95 turn time`
{filtered} AND event IN ('usage', 'turn_complete')
GROUP BY model, effort, role ORDER BY Uncached DESC""", (mix_inputs, f"""SELECT sessions.model AS Model, sessions.effort AS Effort, sessions.role AS Role,
  sessions.__value__ AS Sessions, completed.__value__ AS Completed,
  input.__value__ - cached.__value__ AS Uncached, output.__value__ AS Output,
  100 * cached.__value__ / NULLIF(input.__value__, 0) AS `Cache %`,
  100 * reasoning.__value__ / NULLIF(output.__value__, 0) AS `Reasoning %`,
  CASE WHEN first_token.__value__ >= 0 THEN first_token.__value__ END AS `Time to first token`,
  CASE WHEN turn_p95.__value__ >= 0 THEN turn_p95.__value__ END AS `P95 turn time`
FROM sessions
""" + "".join(f"JOIN {name} ON {same_mix.format(name)}\n" for name in list(mix_inputs)[1:]) + """WHERE sessions.__value__ > 0
ORDER BY Uncached DESC"""),
      "Compare latency and token mix at each effort level. Time to first token shows the median. A session can use several models.")
chart("Token volume by role", 0, 64, f"{tokens} AS tokens", usage,
      [("{{role}}", tokens_in_and_out(PER_BUCKET, "role"))],
      "Main and subagent input plus output, including cache reads.", bars=True, split="role")
chart("Completed turns by client", 12, 64, "count() AS turns", completed,
      [("{{source}}", count(COMPLETED, PER_BUCKET, "source"))],
      "Client source recorded when the session was created.", bars=True, split="source")

row("Tool activity and session details", 72)
chart("Tool calls by role", 0, 73, "count() AS calls", "event = 'tool'",
      [("{{role}}", count(TOOL, PER_BUCKET, "role"))],
      "Calls with a recorded output, grouped by role. An unfinished call has no output yet.", bars=True, split="role")
chart("Tool duration", 12, 73, "medianExact(duration_ms) AS Median, quantileExact(0.95)(duration_ms) AS P95",
      "event = 'tool' AND duration_ms IS NOT NULL",
      [("Median", quantile(0.5, TOOL, "duration_ms", PER_BUCKET)),
       ("P95", quantile(0.95, TOOL, "duration_ms", PER_BUCKET))],
      "Elapsed time for calls with recorded timings.", "ms")
tool_inputs = {
    "calls": padded(count(TOOL, OVER_RANGE, "tool"), "tool", 0),
    "sessions": padded(distinct_sessions(TOOL, OVER_RANGE, "tool"), "tool", 0),
    "timed": padded(count(TOOL + ' | duration_ms!=""', OVER_RANGE, "tool"), "tool", 0),
    "median": padded(quantile(0.5, TOOL, "duration_ms", OVER_RANGE, "tool"), "tool", -1),
    "p95": padded(quantile(0.95, TOOL, "duration_ms", OVER_RANGE, "tool"), "tool", -1),
    "spent": padded(total(TOOL + ' | duration_ms!=""', "duration_ms", OVER_RANGE, "tool"), "tool", 0),
}
table("Most frequently called tools", 0, 81, 24, f"""SELECT tool AS Tool, count() AS Calls,
  uniqExact(session) AS Sessions, count(duration_ms) AS Timed,
  medianExact(duration_ms) AS `Median time`, quantileExact(0.95)(duration_ms) AS `P95 time`,
  sum(duration_ms) AS `Total time`
{filtered} AND event = 'tool'
GROUP BY tool ORDER BY Calls DESC LIMIT 30""", (tool_inputs, """SELECT calls.tool AS Tool, calls.__value__ AS Calls,
  sessions.__value__ AS Sessions, timed.__value__ AS Timed,
  CASE WHEN median.__value__ >= 0 THEN median.__value__ END AS `Median time`,
  CASE WHEN p95.__value__ >= 0 THEN p95.__value__ END AS `P95 time`,
  spent.__value__ AS `Total time`
FROM calls
""" + "".join(f"JOIN {name} ON {name}.tool <=> calls.tool\n" for name in list(tool_inputs)[1:]) + """WHERE calls.__value__ > 0
ORDER BY Calls DESC LIMIT 30"""),
      "Timed counts calls with a duration. Parallel calls overlap, so their total can exceed wall time.")
outcomes = "event IN ('tool_success', 'tool_failure')"
chart("Reported operation failures", 0, 89,
      "100 * countIf(event = 'tool_failure') / count() AS Failed", outcomes,
      [("Failed", f"100 * avg_over_time({OUTCOMES} | unwrap failed [{PER_BUCKET}]) by ()")],
      "Share of structured operations marked failed. Includes commands, MCP calls, file changes and agent tools. "
      "Operations without an explicit completed or failed status are excluded.", "percent")
failure_inputs = {
    "reported": padded(count(OUTCOMES, OVER_RANGE, "tool"), "tool", 0),
    "failed": padded(total(OUTCOMES, "failed", OVER_RANGE, "tool"), "tool", 0),
}
table("Failures by operation", 12, 89, 12, f"""SELECT tool AS Operation, count() AS Reported,
  countIf(event = 'tool_failure') AS Failed, 100 * Failed / count() AS `Failed %`
{filtered} AND {outcomes}
GROUP BY tool ORDER BY Failed DESC, Reported DESC LIMIT 20""", (failure_inputs, """SELECT reported.tool AS Operation,
  reported.__value__ AS Reported, failed.__value__ AS Failed,
  100 * failed.__value__ / reported.__value__ AS `Failed %`
FROM reported
JOIN failed ON failed.tool <=> reported.tool
WHERE reported.__value__ > 0
ORDER BY Failed DESC, Reported DESC LIMIT 20"""),
      "MCP operations show server and tool. Commands are grouped to keep their contents private. "
      "One tool call can produce multiple operations.")
SESSION = "session, role"
session_inputs = {
    "events": padded(count(CODEX_FILTERED, OVER_RANGE, SESSION), SESSION, 0),
    "active": padded(peak(CODEX_FILTERED + TIMESTAMP_MS, "observed", OVER_RANGE, SESSION), SESSION, -1),
    "models": padded(peak(CODEX_FILTERED + ' | model!=""' + TIMESTAMP_MS, "observed", OVER_RANGE,
                          SESSION + ", model"), SESSION + ", model", -1),
    "completed": padded(count(COMPLETED, OVER_RANGE, SESSION), SESSION, 0),
    "aborted": padded(count(events("turn_aborted"), OVER_RANGE, SESSION), SESSION, 0),
    "tools": padded(count(TOOL, OVER_RANGE, SESSION), SESSION, 0),
    "compactions": padded(count(events("compaction"), OVER_RANGE, SESSION), SESSION, 0),
    "input": padded(total(USAGE, "input_tokens", OVER_RANGE, SESSION), SESSION, 0),
    "cached": padded(total(USAGE, "cached_tokens", OVER_RANGE, SESSION), SESSION, 0),
    "output": padded(total(USAGE, "output_tokens", OVER_RANGE, SESSION), SESSION, 0),
    "pressure": padded(peak(USAGE + PRESSURE, "pressure", OVER_RANGE, SESSION), SESSION, -1),
}
per_session = ["active", "completed", "aborted", "tools", "compactions", "input", "cached", "output", "pressure"]
table("Sessions with the most uncached input", 0, 97, 24, f"""SELECT right(session, 12) AS Session,
  toUnixTimestamp64Milli(max(Timestamp)) AS `Last active`, role AS Role,
  argMaxIf(model, Timestamp, model != '') AS `Last model`,
  countIf({completed}) AS Completed, countIf(event = 'turn_aborted') AS Aborted,
  countIf(event = 'tool') AS Tools, countIf(event = 'compaction') AS Compactions,
  {fresh} AS Uncached, sum(output_tokens) AS Output, {cache} AS `Cache %`,
  max({pressure}) AS `Peak context %`
{filtered}
GROUP BY session, role ORDER BY Uncached DESC LIMIT 30""", (session_inputs, """WITH last_model AS (
  SELECT session, role, model,
    ROW_NUMBER() OVER (PARTITION BY session, role ORDER BY __value__ DESC) AS position
  FROM models WHERE model != '' AND __value__ >= 0
)
SELECT RIGHT(events.session, 12) AS Session, active.__value__ AS `Last active`, events.role AS Role,
  last_model.model AS `Last model`, completed.__value__ AS Completed, aborted.__value__ AS Aborted,
  tools.__value__ AS Tools, compactions.__value__ AS Compactions,
  input.__value__ - cached.__value__ AS Uncached, output.__value__ AS Output,
  100 * cached.__value__ / NULLIF(input.__value__, 0) AS `Cache %`,
  CASE WHEN pressure.__value__ >= 0 THEN pressure.__value__ END AS `Peak context %`
FROM events
""" + "".join(f"JOIN {name} ON {name}.session <=> events.session AND {name}.role <=> events.role\n"
              for name in per_session) + """LEFT JOIN last_model ON last_model.session <=> events.session
  AND last_model.role <=> events.role AND last_model.position = 1
WHERE events.__value__ > 0
ORDER BY Uncached DESC LIMIT 30"""),
      "Session identifiers show the last 12 characters. All counts cover only events in the selected range and filters.")

dashboard = {
    "uid": "codex-usage", "title": "Codex usage", "tags": ["sysmon", "codex"],
    "graphTooltip": 1, "time": {"from": "now-7d", "to": "now"}, "refresh": "1m",
    "schemaVersion": 41, "templating": {"list": variables}, "panels": panels,
}
if CLOUD:
    json.dump(dashboard, sys.stdout, indent=2)
else:
    with open(Path(__file__).parent / "dashboards" / "codex-usage.json", "w") as f:
        json.dump(dashboard, f, indent=2)
        f.write("\n")

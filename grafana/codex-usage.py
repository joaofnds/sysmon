"""Generate the Grafana dashboard for local Codex sessions."""

import json
from pathlib import Path

CH = {"type": "grafana-clickhouse-datasource", "uid": "clickhouse"}
panels = []
dimensions = ("model", "effort", "role", "source")
variables = []
scope = "FROM otel.codex_events\nWHERE $__timeFilter(Timestamp)"
for name in dimensions:
    query = f"SELECT DISTINCT {name} {scope} AND {name} != '' ORDER BY {name}"
    variables.append({
        "name": name, "label": name.capitalize(), "type": "query", "datasource": CH,
        "query": {"editorType": "sql", "rawSql": query}, "definition": query,
        "multi": True, "includeAll": True, "refresh": 2, "options": [],
        "current": {"text": "All", "value": "$__all"},
    })

filtered = scope + "".join(
    f"\n  AND $__conditionalAll({name} IN (${{{name}:sqlstring}}), ${name})"
    for name in dimensions
)


def row(title, y):
    panels.append({"id": len(panels) + 1, "type": "row", "title": title,
                   "gridPos": {"x": 0, "y": y, "w": 24, "h": 1},
                   "collapsed": False, "panels": []})


def panel(kind, title, x, y, w, h, query, description, defaults, options, overrides=None):
    panels.append({
        "id": len(panels) + 1, "type": kind, "title": title, "description": description,
        "gridPos": {"x": x, "y": y, "w": w, "h": h}, "datasource": CH,
        "targets": [{"refId": "A", "datasource": CH, "editorType": "sql",
                     "format": 0 if kind == "timeseries" else 1, "rawSql": query}],
        "fieldConfig": {"defaults": defaults, "overrides": overrides or []},
        "options": options, "maxDataPoints": 100,
    })


def stat(title, x, expression, description, unit="short", color="blue"):
    panel("stat", title, x, 0, 4, 4, f"SELECT {expression} AS value\n{filtered}", description,
          {"unit": unit, "color": {"mode": "fixed", "fixedColor": color}},
          {"reduceOptions": {"calcs": ["lastNotNull"]}, "graphMode": "none", "textMode": "value"})


def chart(title, x, y, columns, condition, description, unit="short", *, bars=False,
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
    if split:
        defaults["displayName"] = "${__field.labels.series}"
    panel("timeseries", title, x, y, 12, 8, query, description, defaults,
          {"legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
           "tooltip": {"mode": "multi", "sort": "desc"}})


def table(title, x, y, w, query, description):
    overrides = [
        {"matcher": {"id": "byRegexp", "options": pattern},
         "properties": [{"id": "unit", "value": unit}]}
        for pattern, unit in [(r".* %$", "percent"), (r".* ms$", "ms"), ("^(Observed|Reset|Last active)$", "dateTimeAsLocal")]
    ]
    panel("table", title, x, y, w, 8, query, description, {"decimals": 1}, {"showHeader": True}, overrides)


usage = "event = 'usage'"
completed = "event = 'turn_complete'"
cache = "100 * sum(cached_tokens) / nullIf(sum(input_tokens), 0)"
reasoning = "100 * sum(reasoning_tokens) / nullIf(sum(output_tokens), 0)"
tokens = "sum(input_tokens + output_tokens)"
fresh = "sum(input_tokens - cached_tokens)"
pressure = "100 * context_tokens / nullIf(context_window, 0)"

stat("Sessions", 0, "uniqExact(session)", "Distinct sessions with events, including subagents unless filtered.")
stat("Completed turns", 4, "countIf(event = 'turn_complete')", "Turns that finished within the selected range.")
stat("Input + output tokens", 8, tokens, "Includes cache reads and reasoning once each. Token volume does not measure spend.")
stat("Input from cache", 12, cache, "Cached input divided by all input, weighted by tokens.", "percent", "green")
stat("Reasoning share", 16, reasoning, "Reasoning tokens as a share of all output.", "percent", "purple")
stat("Median turn", 20, "medianExactIf(duration_ms, event = 'turn_complete')",
     "Elapsed time of completed turns with timing data.", "ms", "orange")

row("Plan limits across all sessions", 4)
window = ("concat(limit_id, ' · ', multiIf(window_minutes = 10080, 'weekly', "
          "window_minutes % 60 = 0, concat(toString(intDiv(window_minutes, 60)), 'h'), "
          "concat(toString(window_minutes), 'm')))")
limits = "event = 'limit' AND window_minutes > 0"
table("Last reported usage and reset", 0, 5, 12, f"""SELECT {window} AS Window,
  argMax(used_percent, Timestamp) AS `Used %`,
  toUnixTimestamp64Milli(max(Timestamp)) AS Observed,
  nullIf(argMax(resets_at, Timestamp), 0) * 1000 AS Reset
{scope} AND {limits}
GROUP BY Window ORDER BY Window""",
      "Latest sample per limit in the time range. Check Observed before relying on an old reading. Session filters do not apply.")
chart("Limit usage over time", 12, 5, "argMax(used_percent, Timestamp) AS used", limits,
      "Last reported percentage per bucket. A drop can indicate a reset. Session filters do not apply.",
      "percent", split=window, account=True)

row("Turn activity and response time", 13)
chart("Turn outcomes", 0, 14,
      "countIf(event = 'turn_complete') AS Completed, countIf(event = 'turn_aborted') AS Aborted",
      "event IN ('turn_complete', 'turn_aborted')",
      "An abort can be a user interruption. A turn still running has no outcome yet.", bars=True)
chart("Turns started by role", 12, 14, "count() AS starts", "event = 'turn_start'",
      "Compare main conversation activity with subagent work. Each session counts its own starts.", bars=True, split="role")
for x, title, field, description in [
    (0, "Time to first token", "ttft_ms", "How long a completed turn waited for its first token."),
    (12, "End-to-end turn duration", "duration_ms", "Elapsed time including tool work and waits."),
]:
    chart(title, x, 22, f"medianExact({field}) AS Median, quantileExact(0.95)({field}) AS P95",
          f"{completed} AND {field} IS NOT NULL", description + " Only turns with recorded timings appear.", "ms")

row("Token use and context pressure", 30)
chart("Input tokens", 0, 31, f"{fresh} AS Uncached, sum(cached_tokens) AS Cached", usage,
      "Totals per interval reflect both response volume and the amount of uncached input per response.", bars=True)
chart("Output tokens", 12, 31, "sum(output_tokens - reasoning_tokens) AS Other, sum(reasoning_tokens) AS Reasoning",
      usage, "Other output includes tool calls and responses to the user.", bars=True)
chart("Input reuse and reasoning share", 0, 39, f"{cache} AS `Cached input`, {reasoning} AS `Reasoning output`",
      usage, "Each share uses its own token total. A missing point means its denominator was zero.", "percent")
chart("Context window used", 12, 39, f"medianExact({pressure}) AS Median, max({pressure}) AS Peak",
      usage + " AND context_window > 0", "Input plus output tokens divided by the model window at each usage event. This estimates context pressure.", "percent")
chart("Compactions by role", 0, 47, "count() AS compactions", "event = 'compaction'",
      "Compare context compression with the peaks above. Empty intervals have no recorded compactions.", bars=True, split="role")
chart("Uncached input by model", 12, 47, f"{fresh} AS tokens", usage,
      "Find which models account for newly processed input.", bars=True, split="model")

row("Models, reasoning effort and delegation", 55)
table("Model and effort breakdown", 0, 56, 24, f"""SELECT model AS Model, effort AS Effort, role AS Role,
  uniqExact(session) AS Sessions, countIf({completed}) AS Completed,
  {fresh} AS Uncached, sum(output_tokens) AS Output,
  {cache} AS `Cache %`, {reasoning} AS `Reasoning %`,
  medianExactIf(ttft_ms, {completed}) AS `First token ms`,
  quantileExactIf(0.95)(duration_ms, {completed}) AS `P95 turn ms`
{filtered} AND event IN ('usage', 'turn_complete')
GROUP BY model, effort, role ORDER BY Uncached DESC""",
      "Compare latency and token mix at each effort level. First token shows the median. A session can use several models.")
chart("Token volume by role", 0, 64, f"{tokens} AS tokens", usage,
      "Main and subagent input plus output, including cache reads.", bars=True, split="role")
chart("Completed turns by client", 12, 64, "count() AS turns", completed,
      "Client source recorded when the session was created.", bars=True, split="source")

row("Tool activity and session details", 72)
chart("Tool calls by role", 0, 73, "count() AS calls", "event = 'tool'",
      "Calls with a recorded output, grouped by role. An unfinished call has no output yet.", bars=True, split="role")
chart("Tool duration", 12, 73, "medianExact(duration_ms) AS Median, quantileExact(0.95)(duration_ms) AS P95",
      "event = 'tool' AND duration_ms IS NOT NULL", "Elapsed time for calls with recorded timings.", "ms")
table("Most frequently called tools", 0, 81, 24, f"""SELECT tool AS Tool, count() AS Calls,
  uniqExact(session) AS Sessions, count(duration_ms) AS Timed,
  medianExact(duration_ms) AS `Median ms`, quantileExact(0.95)(duration_ms) AS `P95 ms`,
  sum(duration_ms) AS `Total ms`
{filtered} AND event = 'tool'
GROUP BY tool ORDER BY Calls DESC LIMIT 30""",
      "Timed counts calls with a duration. Parallel calls overlap, so their total can exceed wall time.")
outcomes = "event IN ('tool_success', 'tool_failure')"
chart("Reported operation failures", 0, 89,
      "100 * countIf(event = 'tool_failure') / count() AS Failed", outcomes,
      "Share of structured operations marked failed. Includes commands, MCP calls, file changes and agent tools. "
      "Operations without an explicit completed or failed status are excluded.", "percent")
table("Failures by operation", 12, 89, 12, f"""SELECT tool AS Operation, count() AS Reported,
  countIf(event = 'tool_failure') AS Failed, 100 * Failed / count() AS `Failed %`
{filtered} AND {outcomes}
GROUP BY tool ORDER BY Failed DESC, Reported DESC LIMIT 20""",
      "MCP operations show server and tool. Commands are grouped to keep their contents private. "
      "One tool call can produce multiple operations.")
table("Sessions with the most uncached input", 0, 97, 24, f"""SELECT right(session, 12) AS Session,
  toUnixTimestamp64Milli(max(Timestamp)) AS `Last active`, role AS Role,
  argMaxIf(model, Timestamp, model != '') AS `Last model`,
  countIf({completed}) AS Completed, countIf(event = 'turn_aborted') AS Aborted,
  countIf(event = 'tool') AS Tools, countIf(event = 'compaction') AS Compactions,
  {fresh} AS Uncached, sum(output_tokens) AS Output, {cache} AS `Cache %`,
  max({pressure}) AS `Peak context %`
{filtered}
GROUP BY session, role ORDER BY Uncached DESC LIMIT 30""",
      "Session identifiers show the last 12 characters. All counts cover only events in the selected range and filters.")

dashboard = {
    "uid": "codex-usage", "title": "Codex usage", "tags": ["sysmon", "codex"],
    "graphTooltip": 1, "time": {"from": "now-7d", "to": "now"}, "refresh": "1m",
    "schemaVersion": 41, "templating": {"list": variables}, "panels": panels,
}
with open(Path(__file__).parent / "dashboards" / "codex-usage.json", "w") as f:
    json.dump(dashboard, f, indent=2)
    f.write("\n")

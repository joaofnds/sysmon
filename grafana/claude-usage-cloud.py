"""Print the Claude usage dashboard for Grafana Cloud.

It keeps the local dashboard's layout, charts and descriptions, and swaps each panel's
ClickHouse queries for Loki, Prometheus or a SQL expression joining the two.
"""

import json
import sys
from pathlib import Path

LOKI = {"type": "loki", "uid": "grafanacloud-logs"}
PROM = {"type": "prometheus", "uid": "grafanacloud-prom"}
SQL = {"type": "__expr__", "uid": "__expr__"}
MIXED = {"type": "datasource", "uid": "-- Mixed --"}

# Events sent before the collector derived activity, model_name and the cost split lack
# repo, and each of them was sent again with those fields, so counting them would count
# that week twice.
EVENTS = '{service_name="claude-code"} | repo!=""'
API = EVENTS + ' | event_name="api_request"'
MAIN = API + ' | activity="Main conversation"'
PROMPTS = EVENTS + ' | event_name="user_prompt"'
TOOLS = EVENTS + ' | event_name="tool_result"'
# Prompts sent before the collector told the ones Claude Code hid from typed ones count as typed.
HIDDEN_PROMPT = ' | label_format origin=`{{ if eq .prompt "<REDACTED>" }}Hidden by Claude Code{{ else }}{{ .origin }}{{ end }}`'
# Events sent before the collector named these activities carry the raw query_source, which
# the activity charts give the collector's name so each activity shows once.
ACTIVITY_NAMES = {"web_search_tool": "Web search", "web_fetch_apply": "Web fetch",
                  "plugin_model_complete": "Plugin model calls", "compact": "Compaction"}
NAMED_ACTIVITY = (" | label_format activity=`"
                  + "".join(f'{{{{ if eq .activity "{source}" }}}}{name}{{{{ else }}}}'
                            for source, name in ACTIVITY_NAMES.items())
                  + "{{ .activity }}" + "{{ end }}" * len(ACTIVITY_NAMES) + "`")
LOG_LINES = 5000

SINCE_METRICS = (" Grafana Cloud has spend per prompt and per session since 12 December 2026,"
                 " so a range reaching further back counts only what came after.")


def loki(ref, expr, legend=None):
    target = {"refId": ref, "datasource": LOKI, "expr": expr, "queryType": "instant"}
    if legend:
        target["legendFormat"] = legend
    return target


def loki_range(ref, expr, legend=None):
    return {**loki(ref, expr, legend), "queryType": "range"}


def loki_lines(ref, expr):
    return {"refId": ref, "datasource": LOKI, "expr": expr, "queryType": "range", "maxLines": LOG_LINES}


def prom(ref, expr, legend=None):
    target = {"refId": ref, "datasource": PROM, "expr": expr, "instant": True, "range": False, "format": "table"}
    if legend:
        target["legendFormat"] = legend
    return target


def prom_range(ref, expr, legend=None):
    target = {"refId": ref, "datasource": PROM, "expr": expr, "instant": False, "range": True}
    if legend:
        target["legendFormat"] = legend
    return target


def sql(ref, expression):
    return {"refId": ref, "datasource": SQL, "type": "sql", "expression": expression}


def label(name, column="labels"):
    return f"JSON_UNQUOTE(JSON_EXTRACT({column}, '$.{name}'))"


def total(expr, by="", window="$__range"):
    grouping = f" by ({by})" if by else ""
    return f"sum{grouping} (sum_over_time({expr} [{window}]))"


def spend(selector, by="", window="$__range"):
    return total(selector + " | unwrap cost_usd", by, window)


def ranked(expr):
    return f"sort_desc({expr})"


def metric_total(metric, by="prompt_id"):
    return f"sum by ({by}) (sum_over_time({metric}[$__range]))"


def one_line(text, width):
    return f"LEFT(REGEXP_REPLACE({text}, '\\\\s+', ' '), {width})"


COST_TYPES = [("input_cost", "Input"), ("cache_read_cost", "Cache reads"), ("cache_write_cost", "Cache writes"),
              ("output_cost", "Output"), ("other_cost", "Other")]

CONTEXT_BAND = 5000

TOP_SESSIONS_BY_CONTEXT = "costliest_conversations"
TOP_SESSIONS = "costliest_sessions"
TOP_PROMPTS = "costliest_prompts"


def costliest(name, key, expr):
    return {
        "name": name, "type": "query", "datasource": PROM, "hide": 2, "refresh": 2,
        "query": {"qryType": 3, "query": f"query_result({expr})", "refId": "PrometheusVariableQueryEditor-VariableQuery"},
        "definition": f"query_result({expr})", "regex": f'/{key}="([^"]+)"/',
        "multi": True, "includeAll": True, "allValue": None, "sort": 0, "options": [],
        "current": {"text": "All", "value": "$__all"},
    }


VARIABLES = [
    costliest(TOP_SESSIONS_BY_CONTEXT, "session_id",
              f"topk(6, {metric_total('claude_session_spend', 'session_id')} and on (session_id) "
              f"({metric_total('claude_session_requests{activity=\"Main conversation\"}', 'session_id')} >= 5))"),
    costliest(TOP_SESSIONS, "session_id", f"topk(10, {metric_total('claude_session_spend', 'session_id')})"),
    costliest(TOP_PROMPTS, "prompt_id", f"topk(50, {metric_total('claude_prompt_spend')})"),
]


def prompt_texts(ref):
    return loki_lines(ref, f'{PROMPTS} | prompt_id=~"${{{TOP_PROMPTS}:regex}}" | keep prompt_id, prompt, repo')


CACHE_WRITE_CAUSES = f"""WITH r AS (
  SELECT Time AS ts, {label('session_id')} AS session_id,
    CAST({label('cache_write_cost')} AS DOUBLE) AS cache_write_cost,
    CAST({label('cache_read_tokens')} AS SIGNED) AS cache_read_tokens,
    CAST({label('context_tokens')} AS SIGNED) AS context_tokens,
    {label('model')} AS model
  FROM A
), w AS (
  SELECT cache_write_cost, cache_read_tokens, context_tokens, model,
    LAG(model, 1, '') OVER s AS prev_model,
    LAG(context_tokens, 1, 0) OVER s AS prev_context,
    TIMESTAMPDIFF(SECOND, LAG(ts, 1, ts) OVER s, ts) AS gap_seconds,
    ROW_NUMBER() OVER s AS n
  FROM r
  WINDOW s AS (PARTITION BY session_id ORDER BY ts)
)
SELECT
  CASE
    WHEN n = 1 AND context_tokens > 50000 THEN 'Opened on a long conversation'
    WHEN n = 1 THEN 'Session start'
    WHEN cache_read_tokens >= 0.5 * prev_context THEN 'New content'
    WHEN model != prev_model THEN 'Model switch'
    WHEN context_tokens < 0.7 * prev_context THEN 'After compaction'
    WHEN gap_seconds > 3600 THEN 'Resumed after an hour idle'
    WHEN gap_seconds > 300 THEN 'Resumed after 5 to 60 minutes idle'
    ELSE 'Cache miss mid-session'
  END AS cause,
  SUM(cache_write_cost) AS spend
FROM w
GROUP BY cause
ORDER BY spend DESC"""

CONTEXT_BANDS = f"""WITH compacts AS (
  SELECT COALESCE((SELECT MIN(__value__) FROM T), (SELECT MIN(__value__) FROM W)) AS at
)
SELECT
  A.time AS time,
  CASE
    WHEN compacts.at IS NULL THEN 'No auto-compaction recorded'
    WHEN (CAST(A.k AS SIGNED) + 1) * {CONTEXT_BAND} <= compacts.at THEN 'Within auto-compaction'
    ELSE 'Past auto-compaction'
  END AS band,
  SUM(A.__value__) AS spend
FROM A CROSS JOIN compacts
GROUP BY A.time, band
ORDER BY A.time"""

STARTED_BY = f"""SELECT COALESCE(o.origin, 'Prompt sent before the range') AS started_by, SUM(P.__value__) AS spend
FROM P
LEFT JOIN (SELECT {label('prompt_id')} AS prompt_id, MIN({label('origin')}) AS origin FROM U GROUP BY prompt_id) AS o
  ON o.prompt_id = P.prompt_id
GROUP BY started_by
ORDER BY spend DESC"""

BY_CONTEXT_SIZE = f"""SELECT
  CONCAT(CAST(CAST(Z.k AS SIGNED) * 50 AS CHAR), '-', CAST((CAST(Z.k AS SIGNED) + 1) * 50 AS CHAR), 'K') AS context_size,
  {', '.join(f'COALESCE({ref}.__value__, 0) AS "{name}"' for ref, (_, name) in zip('ABCDE', COST_TYPES))}
FROM Z
{' '.join(f'LEFT JOIN {ref} ON {ref}.k = Z.k' for ref in 'ABCDE')}
ORDER BY CAST(Z.k AS SIGNED)"""

SESSION_LENGTHS = """SELECT
  CASE WHEN R.__value__ = 1 THEN '1 request' WHEN R.__value__ <= 10 THEN '2-10'
       WHEN R.__value__ <= 50 THEN '11-50' ELSE '51+' END AS session_length,
  SUM(P.__value__) AS "Spend",
  COUNT(*) AS "Sessions"
FROM R JOIN P ON P.session_id = R.session_id
GROUP BY session_length
ORDER BY MIN(R.__value__)"""

COSTLIEST_SESSIONS = f"""WITH firsts AS (
  SELECT {label('session_id')} AS session_id, {label('prompt')} AS prompt,
    ROW_NUMBER() OVER (PARTITION BY {label('session_id')} ORDER BY Time) AS n
  FROM U
)
SELECT
  CONCAT(COALESCE(R.repo, '(no repo)'), ': ',
         {one_line("COALESCE(NULLIF(f.prompt, ''), '(no prompt in the range)')", 60)},
         ' (', LEFT(P.session_id, 8), ')') AS session,
  P.__value__ AS spend
FROM P
LEFT JOIN firsts AS f ON f.session_id = P.session_id AND f.n = 1
LEFT JOIN R ON R.session_id = P.session_id
ORDER BY spend DESC"""

COSTLIEST_PROMPTS = f"""SELECT
  {one_line(f"COALESCE(NULLIF(MIN({label('prompt', 'U.labels')}), ''), '(prompt sent before the range)')", 80)} AS prompt,
  P.__value__ AS spend
FROM P
LEFT JOIN U ON {label('prompt_id', 'U.labels')} = P.prompt_id
GROUP BY P.prompt_id, P.__value__
ORDER BY spend DESC"""

PROMPT_DETAILS = f"""SELECT
  U.Time AS time,
  {label('repo', 'U.labels')} AS repo,
  {label('prompt', 'U.labels')} AS prompt,
  P.__value__ AS spend,
  R.__value__ AS requests
FROM P
JOIN U ON {label('prompt_id', 'U.labels')} = P.prompt_id
LEFT JOIN R ON R.prompt_id = P.prompt_id
ORDER BY spend DESC"""

TOOL = 'label_format tool="{{ if .mcp_server }}MCP: {{ .mcp_server }}{{ else }}{{ .tool_name }}{{ end }}"'

QUERIES = {
    "Spend": [loki_range("A", spend(API, window="$__interval"))],
    "Prompts": [loki_range("A", f"sum (count_over_time({PROMPTS} [$__interval]))")],
    "Spend per prompt": [prom("A", f"sum({metric_total('claude_prompt_spend')}) / count({metric_total('claude_prompt_spend')})")],
    "Average context": [loki("A", f"{total(API + ' | unwrap context_tokens')} / sum (count_over_time({API} [$__range]))")],
    "Cache hit rate": [loki("A", f"{total(API + ' | unwrap cache_read_tokens')} / {total(API + ' | unwrap context_tokens')}")],
    "Spent on compaction": [loki("A", f"({spend(API + ' | activity=\"Compaction\"')} or vector(0)) / {spend(API)}")],
    "Main conversation spend by context size": [
        loki_range("A", spend(MAIN + f' | label_format k="{{{{ div .context_tokens {CONTEXT_BAND} }}}}"', "k", "$__interval")),
        loki("T", f'min (min_over_time({EVENTS} | event_name="compaction" | trigger="auto" | unwrap pre_tokens [$__range]))'),
        loki("W", f'min (min_over_time({EVENTS} | event_name="compaction" | trigger="auto" | unwrap pre_tokens [7d]))'),
        sql("S", CONTEXT_BANDS),
    ],
    "Main conversation round trips": [
        prom_range("A", 'sum(sum_over_time(claude_prompt_requests{activity="Main conversation"}[$__interval])) / '
                        'count(count by (prompt_id) (count_over_time(claude_prompt_requests{activity="Main conversation"}[$__interval])))',
                   "Requests per prompt"),
        loki_range("B", f"{spend(MAIN, window='$__interval')} / sum (count_over_time({MAIN} [$__interval]))",
                   "Cost per request"),
    ],
    "Cache writes by cause": [
        loki_lines("A", MAIN + " | keep session_id, cache_write_cost, cache_read_tokens, context_tokens, model"),
        sql("S", CACHE_WRITE_CAUSES),
    ],
    "Spend by what started the turn": [
        prom("P", metric_total("claude_prompt_main_conversation_spend")),
        loki_lines("U", PROMPTS + HIDDEN_PROMPT + " | keep prompt_id, origin"),
        sql("S", STARTED_BY),
    ],
    "Main conversation spend by model": [loki("A", ranked(spend(MAIN, "model_name")), "{{model_name}}")],
    "Subagent cost per run": [loki("A", ranked(
        'label_replace(' + spend(API + ' | agent!=""', "agent, model") + ' / on (agent, model) '
        f'sum by (agent, model) (count_over_time({EVENTS} | event_name="subagent_completed" [$__range])), '
        '"model", "$1", "model", "claude-(.*?)(?:-[0-9]{8})?")'), "{{agent}} on {{model}}")],
    "Rule files and skills read into context": [loki("A", ranked(total(
        TOOLS + ' | rule_file!="" | unwrap tool_result_size_bytes', "rule_file")), "{{rule_file}}")],
    "Spend by activity": [loki("A", ranked(spend(API + NAMED_ACTIVITY, "activity")), "{{activity}}")],
    "Spend over time, by activity": [loki_range("A", spend(API + NAMED_ACTIVITY, "activity", "$__interval"),
                                                "{{activity}}")],
    "Spend by token type": [loki(ref, total(f"{API} | unwrap {field}"), name)
                            for ref, (field, name) in zip("ABCDE", COST_TYPES)],
    "Spend by context size at the time of the request": [
        loki(ref, total(f'{API} | label_format k="{{{{ div .context_tokens 50000 }}}}" | unwrap {field}', "k"))
        for ref, field in zip("ZABCDE", ["cost_usd"] + [field for field, _ in COST_TYPES])
    ] + [sql("S", BY_CONTEXT_SIZE)],
    "Models": [loki("A", ranked(spend(API, "model_name")), "{{model_name}}")],
    "Repositories": [loki("A", ranked(spend(API, "repo")), "{{repo}}")],
    "Subagents": [loki("A", ranked(spend(API + ' | agent!=""', "agent")), "{{agent}}")],
    "Skills": [loki("A", ranked(spend(API + ' | skill_name!=""', "skill_name")), "{{skill_name}}")],
    "Spend by session length": [
        prom("R", metric_total("claude_session_requests", "session_id")),
        prom("P", metric_total("claude_session_spend", "session_id")),
        sql("S", SESSION_LENGTHS),
    ],
    "Context size through the costliest conversations": [loki_range("A", (
        f'label_replace(max by (session_id, repo) (max_over_time({MAIN} | session_id=~"${{{TOP_SESSIONS_BY_CONTEXT}:regex}}"'
        ' | unwrap context_tokens [$__interval])), "session", "$1", "session_id", "(.{8}).*")'), "{{repo}} {{session}}")],
    "Costliest sessions": [
        prom("P", f"topk(10, {metric_total('claude_session_spend', 'session_id')})"),
        loki_lines("U", f'{PROMPTS} | session_id=~"${{{TOP_SESSIONS}:regex}}" | keep session_id, prompt'),
        {**loki("R", f'sum by (session_id, repo) (count_over_time({API} | session_id=~"${{{TOP_SESSIONS}:regex}}" [$__range]))'),
         "format": "table"},
        sql("S", COSTLIEST_SESSIONS),
    ],
    "Costliest prompts": [
        prom("P", f"topk(10, {metric_total('claude_prompt_spend')})"),
        prompt_texts("U"),
        sql("S", COSTLIEST_PROMPTS),
    ],
    "Tool output added to context": [loki("A", ranked(f"topk(12, {total(TOOLS + ' | ' + TOOL + ' | unwrap tool_result_size_bytes', 'tool')})"), "{{tool}}")],
    "Tool calls": [loki("A", ranked(f"topk(12, sum by (tool) (count_over_time({TOOLS} | {TOOL} [$__range])))"), "{{tool}}")],
    "Costliest prompts, full text": [
        prom("P", f"topk(50, {metric_total('claude_prompt_spend')})"),
        prom("R", metric_total("claude_prompt_requests")),
        prompt_texts("U"),
        sql("S", PROMPT_DETAILS),
    ],
}

NOTES = {
    "Spend per prompt": SINCE_METRICS,
    "Main conversation round trips": SINCE_METRICS,
    "Cache writes by cause": (f" Grafana Cloud reads at most the latest {LOG_LINES} requests of the range, and the first"
                              " request of a session that began before the range counts as its start."),
    "Spend by what started the turn": (
        SINCE_METRICS + f" Grafana Cloud reads at most the latest {LOG_LINES} prompts of the range,"
                        " so spend on older prompts counts as sent before the range."),
    "Spend by session length": SINCE_METRICS,
    "Context size through the costliest conversations": SINCE_METRICS + " Each line is named by its repository and the start of its session id.",
    "Costliest sessions": SINCE_METRICS + " The prompt shown is the session's first in the range.",
    "Costliest prompts": SINCE_METRICS,
    "Costliest prompts, full text": SINCE_METRICS + " Grafana Cloud keeps about the first 16 KB of each prompt.",
}

DROPPED_FIELD_SETTINGS = {
    "Context size through the costliest conversations": ["displayName"],
}

# Loki leaves an instant query without labels unnamed, so these name each query's result.
NAMED_BY_QUERY = {
    "Spend by token type": {ref: name for ref, (_, name) in zip("ABCDE", COST_TYPES)},
}

PROMETHEUS_PANELS = {"Used now", "Resets at", "Headed for by the reset", "Room per day until the reset", "Weekly limits"}


def datasource_of(targets):
    sources = {json.dumps(t["datasource"], sort_keys=True) for t in targets if t["datasource"] != SQL}
    if len(sources) == 1:
        return json.loads(sources.pop())
    return MIXED


def port(panel):
    title = panel["title"]
    if title in PROMETHEUS_PANELS:
        panel["datasource"] = PROM
        for target in panel["targets"]:
            target["datasource"] = PROM
        return
    if title not in QUERIES:
        sys.exit(f"claude-usage-cloud: no Grafana Cloud queries for the panel {title!r}")

    panel["targets"] = QUERIES[title]
    panel["datasource"] = datasource_of(panel["targets"])
    panel["description"] = (panel.get("description", "") + NOTES.get(title, "")).strip()
    for name in DROPPED_FIELD_SETTINGS.get(title, []):
        panel["fieldConfig"]["defaults"].pop(name, None)
    for ref, name in NAMED_BY_QUERY.get(title, {}).items():
        panel["fieldConfig"]["overrides"].insert(0, {"matcher": {"id": "byFrameRefID", "options": ref},
                                                     "properties": [{"id": "displayName", "value": name}]})
    if any(t["datasource"] == SQL for t in panel["targets"]):
        show_only_the_sql_result(panel)


def show_only_the_sql_result(panel):
    for target in panel["targets"]:
        if target["datasource"] != SQL:
            target["hide"] = True
    if panel["type"] == "timeseries":
        panel["transformations"] = [{"id": "prepareTimeSeries", "options": {"format": "multi"}}]


def main():
    dashboard = json.loads((Path(__file__).parent / "dashboards" / "claude-usage.json").read_text())
    for panel in dashboard["panels"]:
        if panel["type"] == "row":
            for inner in panel.get("panels", []):
                port(inner)
        else:
            port(panel)
    dashboard["templating"] = {"list": VARIABLES}
    json.dump(dashboard, sys.stdout, indent=2)


main()

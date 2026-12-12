CREATE DATABASE IF NOT EXISTS otel;

-- ClickHouse rewrites LogAttributes['event.name'] in a query into the key subcolumn, so a sort key on the
-- map expression would match no view and each would read every event of its range.
CREATE TABLE IF NOT EXISTS otel.otel_logs
(
    `Timestamp` DateTime64(9) CODEC(Delta(8), ZSTD(1)),
    `TraceId` String CODEC(ZSTD(1)),
    `SpanId` String CODEC(ZSTD(1)),
    `TraceFlags` UInt8,
    `SeverityText` LowCardinality(String) CODEC(ZSTD(1)),
    `SeverityNumber` UInt8,
    `ServiceName` LowCardinality(String) CODEC(ZSTD(1)),
    `Body` String CODEC(ZSTD(1)),
    `ResourceSchemaUrl` LowCardinality(String) CODEC(ZSTD(1)),
    `ResourceAttributes` Map(LowCardinality(String), String) CODEC(ZSTD(1)),
    `ScopeSchemaUrl` LowCardinality(String) CODEC(ZSTD(1)),
    `ScopeName` String CODEC(ZSTD(1)),
    `ScopeVersion` LowCardinality(String) CODEC(ZSTD(1)),
    `ScopeAttributes` Map(LowCardinality(String), String) CODEC(ZSTD(1)),
    `LogAttributes` Map(LowCardinality(String), String) CODEC(ZSTD(1)),
    `EventName` String CODEC(ZSTD(1))
)
ENGINE = MergeTree
PARTITION BY toDate(Timestamp)
ORDER BY (LogAttributes.`key_event.name`, Timestamp)
SETTINGS ttl_only_drop_parts = 1, map_serialization_version = 'with_buckets',
  map_serialization_version_for_zero_level_parts = 'with_buckets', map_buckets_min_avg_size = 0;

ALTER TABLE otel.otel_logs MODIFY TTL toDateTime(Timestamp) + INTERVAL 90 DAY;

CREATE OR REPLACE VIEW otel.model_prices AS
SELECT *
FROM VALUES(
  'model String, input_usd_per_mtok Float64, cache_read_usd_per_mtok Float64, one_hour_cache_write_usd_per_mtok Float64, output_usd_per_mtok Float64',
  ('claude-opus-5-5', 4, 0.2, 8, 20),
  ('claude-sonnet-5', 2, 0.2, 4, 10),
  ('claude-sonnet-5-5', 2, 0.1, 4, 10),
  ('claude-fable-5-2', 8, 0.2, 16, 40),
  ('claude-fable-5-1', 10, 0.25, 20, 50),
  ('claude-haiku-4-5-20251001', 1, 0.1, 2, 5),
  ('claude-haiku-5-5', 0.1, 0.01, 0.2, 0.5)
);

CREATE OR REPLACE VIEW otel.api_requests AS
SELECT
  r.*,
  replaceRegexpAll(r.model, '^claude-|-[0-9]{8}$', '') AS model_name,
  multiIf(
    query_source = 'compact', 'Compaction',
    agent != '', 'Subagent',
    query_source = 'sdk' OR startsWith(query_source, 'repl_main_thread'), 'Main conversation',
    query_source = 'auxiliary' OR startsWith(query_source, 'generate_'), 'Auxiliary',
    query_source = 'web_search_tool', 'Web search',
    query_source = 'web_fetch_apply', 'Web fetch',
    query_source = 'plugin_model_complete', 'Plugin model calls',
    query_source
  ) AS activity,
  p.model != '' AS priced,
  if(priced, input_tokens * p.input_usd_per_mtok / 1e6, 0) AS input_cost,
  if(priced, cache_read_tokens * p.cache_read_usd_per_mtok / 1e6, 0) AS cache_read_cost,
  if(priced, output_tokens * p.output_usd_per_mtok / 1e6, 0) AS output_cost,
  if(priced, greatest(0, least(cost_usd - input_cost - cache_read_cost - output_cost, cache_creation_tokens * p.one_hour_cache_write_usd_per_mtok / 1e6)), 0) AS cache_write_cost,
  cost_usd - input_cost - cache_read_cost - output_cost - cache_write_cost AS other_cost
FROM (
  SELECT
    Timestamp AS ts,
    LogAttributes['session.id'] AS session_id,
    LogAttributes['prompt.id'] AS prompt_id,
    if(LogAttributes['vcs.repository.name'] = '', '(no repo)', LogAttributes['vcs.repository.name']) AS repo,
    LogAttributes['model'] AS model,
    LogAttributes['query_source'] AS query_source,
    if(
      LogAttributes['agent.name'] = '' AND startsWith(LogAttributes['query_source'], 'agent:'),
      substring(LogAttributes['query_source'], 7),
      LogAttributes['agent.name']
    ) AS agent,
    LogAttributes['skill.name'] AS skill,
    LogAttributes['plugin.name'] AS plugin,
    LogAttributes['mcp_server.name'] AS mcp_server,
    LogAttributes['mcp_tool.name'] AS mcp_tool,
    LogAttributes['effort'] AS effort,
    LogAttributes['speed'] AS speed,
    toUInt64OrZero(LogAttributes['input_tokens']) AS input_tokens,
    toUInt64OrZero(LogAttributes['cache_read_tokens']) AS cache_read_tokens,
    toUInt64OrZero(LogAttributes['cache_creation_tokens']) AS cache_creation_tokens,
    toUInt64OrZero(LogAttributes['output_tokens']) AS output_tokens,
    input_tokens + cache_read_tokens + cache_creation_tokens AS context_tokens,
    toFloat64OrZero(LogAttributes['cost_usd']) AS cost_usd,
    toUInt64OrZero(LogAttributes['duration_ms']) AS duration_ms
  FROM otel.otel_logs
  WHERE LogAttributes['event.name'] = 'api_request'
) AS r
LEFT JOIN otel.model_prices AS p ON r.model = p.model AND r.speed = 'normal';

CREATE OR REPLACE VIEW otel.prompts AS
SELECT
  Timestamp AS ts,
  LogAttributes['session.id'] AS session_id,
  LogAttributes['prompt.id'] AS prompt_id,
  if(LogAttributes['vcs.repository.name'] = '', '(no repo)', LogAttributes['vcs.repository.name']) AS repo,
  LogAttributes['prompt'] AS prompt,
  toUInt64OrZero(LogAttributes['prompt_length']) AS prompt_length,
  LogAttributes['command_name'] AS command_name,
  multiIf(
    command_name != '', concat('/', command_name),
    startsWith(prompt, '<task-notification'), 'Background task finished',
    prompt = '<REDACTED>', 'Hidden by Claude Code',
    startsWith(prompt, '<local-command') OR startsWith(prompt, '<system-reminder'), 'Automated message',
    'Typed prompt'
  ) AS origin
FROM otel.otel_logs
WHERE LogAttributes['event.name'] = 'user_prompt';

CREATE OR REPLACE VIEW otel.tool_results AS
SELECT
  Timestamp AS ts,
  LogAttributes['session.id'] AS session_id,
  LogAttributes['prompt.id'] AS prompt_id,
  if(LogAttributes['vcs.repository.name'] = '', '(no repo)', LogAttributes['vcs.repository.name']) AS repo,
  LogAttributes['tool_name'] AS tool,
  LogAttributes['tool_input'] AS input,
  LogAttributes['tool_parameters'] AS parameters,
  JSONExtractString(parameters, 'mcp_server_name') AS mcp_server,
  LogAttributes['success'] = 'true' AS success,
  toUInt64OrZero(LogAttributes['duration_ms']) AS duration_ms,
  toUInt64OrZero(LogAttributes['tool_result_size_bytes']) AS result_bytes
FROM otel.otel_logs
WHERE LogAttributes['event.name'] = 'tool_result';

CREATE OR REPLACE VIEW otel.subagent_runs AS
SELECT
  Timestamp AS ts,
  LogAttributes['session.id'] AS session_id,
  LogAttributes['prompt.id'] AS prompt_id,
  LogAttributes['agent_type'] AS agent,
  replaceOne(LogAttributes['final_model'], '[1m]', '') AS model,
  LogAttributes['is_async'] = 'true' AS is_async,
  toUInt64OrZero(LogAttributes['duration_ms']) AS duration_ms,
  toUInt64OrZero(LogAttributes['total_tokens']) AS total_tokens,
  toUInt64OrZero(LogAttributes['total_tool_uses']) AS tool_uses
FROM otel.otel_logs
WHERE LogAttributes['event.name'] = 'subagent_completed';

CREATE OR REPLACE VIEW otel.session_first_prompts AS
SELECT
  session_id,
  if(countIf(by_person) > 0, argMinIf(prompt, ts, by_person), argMin(prompt, ts)) AS first_prompt
FROM (
  SELECT session_id, ts, prompt, origin NOT IN ('Background task finished', 'Automated message') AS by_person
  FROM otel.prompts
)
GROUP BY session_id;

-- A retry can repeat an acknowledged insert before the reader saves its offset.
CREATE TABLE IF NOT EXISTS otel.codex_rollouts
(
    Timestamp DateTime64(3, 'UTC'),
    session String,
    position UInt64,
    event LowCardinality(String),
    model LowCardinality(String),
    effort LowCardinality(String),
    source LowCardinality(String),
    role LowCardinality(String),
    tool LowCardinality(String),
    duration_ms Nullable(UInt64),
    ttft_ms Nullable(UInt64),
    input_tokens UInt64,
    cached_tokens UInt64,
    output_tokens UInt64,
    reasoning_tokens UInt64,
    context_tokens UInt64,
    context_window UInt64,
    limit_id LowCardinality(String),
    window_minutes UInt32,
    used_percent Float64,
    resets_at UInt64
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(Timestamp)
ORDER BY (Timestamp, session, position, event, window_minutes);

ALTER TABLE otel.codex_rollouts MODIFY TTL toDateTime(Timestamp) + INTERVAL 90 DAY;

CREATE OR REPLACE VIEW otel.codex_events AS
SELECT * FROM otel.codex_rollouts FINAL;

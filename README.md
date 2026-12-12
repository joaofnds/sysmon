# sysmon

A local monitor for this Mac. `sysmon-exporter`, in `sysmon-exporter/`, samples the whole machine's CPU
time and frequency, load, GPU, power, temperatures, fans, memory and its pressure, swap,
network, disk and battery, measures the same resources for each app, and reads how much of
each usage limit of the Claude plan is used.
It exposes them as Prometheus metrics. Single-node
[VictoriaMetrics](https://victoriametrics.com) scrapes and stores them, and Grafana charts
them.

Nix provides both programs, pinned by `flake.lock`. None is installed system-wide, and
launchd runs them from `bin/sysmon metrics start` until `bin/sysmon metrics stop` or
logout, restarting either one when it exits. The flake
builds for Apple silicon Macs only, and `bin/sysmon` needs Nix with flakes enabled.

Beside them, an OpenTelemetry collector records Claude Code's telemetry in ClickHouse.
A separate reader stores Codex measurements from local session logs in the same database.
All three run under launchd and start again at login. Grafana charts both kinds of data and runs
from `bin/sysmon grafana start` until `bin/sysmon grafana stop` or logout. Nix pins ClickHouse,
the OpenTelemetry collector and Grafana. See Codex and Claude telemetry below.

`bin/sysmon cloud` sends the same data to Grafana Cloud instead, so nothing but the
collectors runs here. See Grafana Cloud below.

## How the parts fit together

VictoriaMetrics scrapes the three collectors in `sysmon-exporter`. Claude Code sends
events to the OpenTelemetry collector. The Codex reader polls local session files.
Both write to ClickHouse. Grafana queries both stores when a dashboard is open.
Every service listens on 127.0.0.1 only.

VictoriaMetrics also scrapes the metrics the Codex reader, OpenTelemetry collector,
ClickHouse, Grafana and VictoriaMetrics itself report about their own work, so
Grafana can chart how each part of sysmon is doing. The diagram leaves those arrows out.

Arrows point the way data flows. Dashed arrows are pulls, where the receiver asks for the
data. Solid arrows are pushes, where the sender delivers it.

```mermaid
---
config:
  theme: base
  look: classic
  fontFamily: "-apple-system, BlinkMacSystemFont, Segoe UI, Helvetica, Arial, sans-serif"
  markdownAutoWrap: false
  flowchart:
    curve: basis
    nodeSpacing: 18
    rankSpacing: 56
    padding: 16
    wrappingWidth: 400
  themeVariables:
    fontFamily: "-apple-system, BlinkMacSystemFont, Segoe UI, Helvetica, Arial, sans-serif"
    fontSize: 14px
    primaryColor: "#F5F6F7"
    primaryBorderColor: "#BDC1C6"
    primaryTextColor: "#1A1C1E"
    lineColor: "#8A8F94"
    textColor: "#5E6368"
    clusterBkg: "#FFFFFF"
    clusterBorder: "#D5D8DC"
    edgeLabelBackground: "#FFFFFF"
---
flowchart LR
  mac("`**macOS**
  the machine and each process`")
  anthropic("`**Anthropic API**
  every 5 minutes
  its own sign-in`")
  claude("`**Claude Code**
  OTLP events`")

  subgraph metrics["bin/sysmon metrics · until stopped or logout"]
    exporter("`**sysmon-exporter**
    each app, the machine
    and plan limits
    :2113`")
    vm("`**VictoriaMetrics**
    :8428
    data/`")
  end

  codex("Codex session files")

  subgraph telemetry["bin/sysmon telemetry · starts at login"]
    reader("`**Codex reader**
    every 30 seconds
    metrics :2117`")
    otelcol("`**Collector**
    OpenTelemetry
    :4327`")
    ch("`**ClickHouse**
    :9327
    clickhouse-data/`")
  end

  grafana("`**Grafana**
  :3030
  bin/sysmon grafana
  until logout`")

  mac -.-> exporter
  anthropic -.-> exporter
  exporter -.-> vm
  codex -.-> reader
  reader --> ch
  claude --> otelcol
  otelcol --> ch
  vm & ch -.-> grafana

  classDef source fill:#F5F6F7,stroke:#BDC1C6,color:#1A1C1E
  classDef metric fill:#DAF0EC,stroke:#7FC4B8,color:#1A1C1E
  classDef telem fill:#EDE7F8,stroke:#A990DC,color:#1A1C1E
  classDef view fill:#E6F1FB,stroke:#8AB4E0,color:#1A1C1E
  class mac,anthropic,claude,codex source
  class exporter,vm metric
  class otelcol,ch,reader telem
  class grafana view
  linkStyle default stroke-width:1.5px
```

## Use

`bin/sysmon` starts, stops and reports on every service, and run alone it prints its
commands. It is not on PATH, and its help and messages call it `sysmon`.

    bin/sysmon metrics start   # starts sysmon-exporter, waits for its first samples, then
                               # starts VictoriaMetrics
    bin/sysmon metrics stop    # stops both and removes their launchd agents
    bin/sysmon status          # running or not, PIDs, CPU% and RSS of every service, the
                               # health of each scrape target, and the size of the metrics
                               # and telemetry data
    bin/sysmon grafana start   # starts Grafana in the background and opens the dashboards
    bin/sysmon grafana stop    # stops Grafana

A service named without `start` or `stop`, as in `bin/sysmon grafana`, starts.
`bin/sysmon claude sign-in` is under Claude plan limits below, `bin/sysmon telemetry` under
Claude telemetry, and `bin/sysmon uninstall` under Uninstall.

Dashboard: http://localhost:3030/d/mac-system, while Grafana runs. It reads
VictoriaMetrics, so it shows data only while the metrics services run. Hover any chart and
every other chart marks the same moment, which lines up a load spike with the power, heat
and fan speed it caused. For ad hoc queries, VictoriaMetrics has its own UI at
http://127.0.0.1:8428/vmui.

The top of the dashboard is the whole machine. Below it, Top apps now ranks apps by CPU,
memory, network, disk, GPU and energy over the last minute, Apps over time stacks the eight
biggest apps of each against the whole-machine line, and Inside $app splits the app
picked at the top into its processes. Its table lists each process with its CPU, resident
memory, footprint, network, disk, GPU, power, idle wakeups, threads, open files and
sockets, and the charts below it follow each of those per process over time, with
page-ins. Footprint is the memory figure Activity Monitor shows. A blank cell has no
reading behind it. The app picker starts on the app using the most memory.

`grafana/mac-system.py` writes this dashboard's JSON, so change the script rather than the
JSON, then run it:

    nix shell nixpkgs#python3 -c python3 grafana/mac-system.py

Grafana picks up the rewritten file on its own.

An app is the outermost `.app` bundle a process runs from, so Brave's helpers count as
Brave Browser. Processes outside any bundle group by executable name, except the test
binaries in a Cargo project's `target` directory, which group as that project's tests. Its
limits:

- WebKit's shared services (`com.apple.WebKit.WebContent`, `com.apple.WebKit.GPU`) sit
  outside Safari's and Mail's bundles, so they show under their own names.
- Footprint, disk, energy, idle wakeups, page-ins, threads, open files and sockets cover
  only this user's processes. macOS does not report them for processes of other users
  without root, so a root process such as WindowServer shows only CPU, resident memory
  and GPU.
- Network counts external interfaces only, as the whole-machine line does, so traffic between local
  processes, VictoriaMetrics scraping included, is left out. A process that has held no
  external connection since `bin/sysmon metrics start` has no network reading.
- Byte rates in the Top apps now and Processes now tables round to whole bytes per
  second, because Grafana would otherwise show a fraction of a byte as millibytes.
- Memory is resident memory, which counts shared pages once for each process that maps
  them, so the apps add up to more than the machine's used memory.
- The kernel's own CPU time belongs to no app, which is most of the gap between the apps
  and the whole-machine CPU line.

IOReport reads CPU power as zero on this M5 Pro, so the dashboard charts only
whole-machine and GPU power.

Both listen on 127.0.0.1 only: sysmon-exporter on port 2113, VictoriaMetrics on 8428.

`sysmon-exporter` runs three collectors, each sampling on its own schedule and serving its
last sample on a path of its own: `apps` at `/metrics/apps`, `machine` at
`/metrics/machine` and `claude` at `/metrics/claude`. Its `-collectors` flag picks which
run, all three by default, and `bin/sysmon metrics start` passes it the collectors whose
path `scrape.yml` scrapes, so deleting a collector's job from `scrape.yml` turns that
collector off. VictoriaMetrics scrapes each path as a target of its own, so a failing
collector marks only its own target down.

launchd runs sysmon-exporter as `sysmon.sysmon-exporter` and VictoriaMetrics as `sysmon.victoria-metrics`,
from agents in `run/` rather than `~/Library/LaunchAgents`, so neither starts at login.
They log to `logs/sysmon-exporter.log` and `logs/victoria-metrics.log`.

When a sample of the processes fails, `/metrics/apps` answers 503 until the next one
succeeds, so VictoriaMetrics marks it down, the charts leave a gap rather than repeat the
sample before, and `logs/sysmon-exporter.log` says why. Every collector's page also answers
503 once its last sample is older than two intervals and its timeout, so a sample that
hangs shows as down rather than as the last good one.

The `machine` collector reads CPU time, load, open files, memory, its pressure, paging,
swap, network packets and bytes, and disk time and bytes from the kernel; temperatures,
fans and whole-machine power from the SMC; GPU energy and each core's and the GPU's time
at each frequency from IOReport, a private macOS framework that can change with any macOS
update; the frequencies themselves from the device tree; GPU memory, the battery's health
and the power adapter from the I/O Registry. Its counters run from boot, so the charts take
their rate.

Each of those readings succeeds or fails on its own. One that fails leaves only its own
part off the page, sets its `sysmon_machine_reading_ok` series, such as
`{reading="smc"}`, to 0, and is logged once when it starts failing and once when it works
again. The services dashboard shows it as Missing readings. A temperature, a fan or the
whole-machine power whose key this Mac's SMC does not have is left off the page without
failing the reading. When a read of the SMC or a sample of IOReport fails, the collector
opens it again on the next sample, and waits twice as many samples after each further
failure in a row, up to 32, so a part that stays broken costs little. A learning test
checks that every reading comes back plausible on this Mac, and that IOReport lists the
cores in the order macOS numbers the CPUs:

    cd sysmon-exporter && nix shell nixpkgs#go -c env -u GOROOT go test -count=1 -tags learning -run TestMachineLearning ./machine

`sysmon-exporter` keeps counting what an app's processes used after they exit, so the app's
rates stay right as they come and go. Each process drops off the page an hour after the
last one of its name exits, even while the app runs on, and the app drops off with its last
process. The hour counts only time the Mac is awake. A process that comes back after that
starts its counters over, as a new one does.

nettop takes five seconds to answer when it resolves addresses to names, so
`sysmon-exporter` turns that off. A learning test checks that nettop still answers within a
second:

    cd sysmon-exporter && nix shell nixpkgs#go -c env -u GOROOT go test -count=1 -tags learning -run TestNettopLearning .

## Grafana Cloud

sysmon can send everything to a Grafana Cloud stack on the free tier instead of storing it
here, so the dashboards open on any device and only three small services run on this Mac:

    bin/sysmon cloud start        # starts sysmon-exporter, one OpenTelemetry collector and
                                  # the Codex reader under launchd, which starts them at login
    bin/sysmon cloud stop         # stops all three and removes their launchd agents
    bin/sysmon cloud dashboards   # uploads the Mac system, Claude usage, Codex usage and
                                  # sysmon services dashboards and names every panel
                                  # whose queries fail or read a metric Grafana Cloud
                                  # has not received in 14 days

The collector scrapes sysmon-exporter on port 2118, its own metrics on 2119 and the Codex
reader's on 2117, and remote-writes them to the stack's Prometheus. It takes Claude Code's events on the same port 4327 as the local
collector, so Claude Code's settings stay as they are, and the Codex reader's rows on 4328,
and sends both to the stack's Loki. The local stack and the cloud mode refuse to run at
the same time. To go back to the local stack, run `bin/sysmon cloud stop`, then
`bin/sysmon metrics`, `bin/sysmon telemetry` and `bin/sysmon grafana`.

It needs three files in `secrets/`, each holding one value:

| File | Value |
|---|---|
| `grafana-cloud-stack-url` | The stack's address, such as `https://example.grafana.net` |
| `grafana-cloud-access-token` | A Cloud access policy token with the `metrics:write` and `logs:write` scopes |
| `grafana-cloud-sa-token` | A token of a service account in the stack that can read its data sources and write dashboards |

`bin/sysmon cloud start` reads the Prometheus and Loki endpoints and user ids from the
stack's data sources, so nothing about the stack lives in the repository. It refuses an
access token that ends in a newline, because the collector would send the newline as part
of the token.

What reaches Grafana Cloud: the collector deletes the account's email and ids and the raw
tool inputs and commands from every Claude event before it leaves this Mac, keeping the
fields derived from them. Prompt text is sent, since the Claude dashboard shows the
costliest prompts, and every attribute is cut to 16,384 characters.

The dashboards come from the same scripts as the local ones: `grafana/mac-system.py
--cloud`, `grafana/codex-usage.py --cloud`, and `grafana/claude-usage-cloud.py`, which
rewrites the local Claude dashboard's queries panel by panel and stops when a panel has
none. Change the scripts, then run `bin/sysmon cloud dashboards`. It puts them in the
folder sysmon and overwrites what is there. `grafana/sysmon-services.py --cloud` prints the
sysmon services dashboard for the three cloud services, with what the free tier allows in
place of the local stores. `python3 -B -m unittest test_cloud_dashboards` tests how the
upload finds the metrics a query reads.

What the free tier changes:

- Metrics and logs are kept 14 days. Loki refuses lines older than 7 days, so the Codex
  reader sends only the last 6 days on its first scan.
- At most 10,000 series, counted as the larger of the active series and the data points
  per minute. The machine page is scraped every 15 seconds, so each of its series counts
  four data points a minute. The apps page is scraped once a minute and holds the 20
  busiest apps by CPU, the 20 largest by memory, and sysmon's own two, so the total stays
  under the limit.
- Loki refuses a metric query that groups into more than 500 series. The costliest
  sessions and prompts are therefore ranked from spend gauges in Prometheus, which exist
  from 12 December 2026 on, and the sessions table of the Codex dashboard stops answering
  once the range holds about 500 sessions.
- Panels that list log lines read at most 5,000 of them, and say so.
- Loki has no views, so the collector stamps each Claude event with the fields the
  ClickHouse views derive in `schema.sql`, including the cost split by token type. The
  model prices live in both `schema.sql` and `otelcol-claude.yaml`, and
  `python3 -B -m unittest test_otelcol_claude` fails when they disagree. Events sent
  before that carry no `repo`, and the Claude dashboard leaves them out.
- Lines sent with old timestamps, as a backfill sends them, can take hours to show up in
  queries.

## Claude plan limits

The `claude` collector of `sysmon-exporter` reads how much of the Claude plan's five-hour session limit, its weekly
limit, and the weekly limits that cover one model or one surface is used, and when each
resets. It asks every five minutes, from the same endpoint Claude Code's `/usage` reads,
`https://api.anthropic.com/api/oauth/usage`. Anthropic does not document that endpoint, so
it can change or go away without notice. Learning tests check that the endpoint still answers a
read with the saved login, and that the token endpoint still refuses an unknown refresh token as
an expired login. They never renew the saved login, since a renewal spends its refresh token:

    cd sysmon-exporter && nix shell nixpkgs#go -c env -u GOROOT go test -count=1 -tags learning -run 'TestUsageAPILearning|TestOAuthAPILearning' ./claude

The Plan limits row of the Claude usage dashboard, http://localhost:3030/d/claude-usage,
charts them. It reads VictoriaMetrics, so that row is blank while the metrics services are
stopped. Its even pace line is how much of a limit would be used by now if the whole limit
were spread evenly up to the reset, so use above that line runs out before the reset if it
keeps its average rate so far.

It reads with a Claude.ai login of its own, which this saves in `secrets/claude-login`:

    bin/sysmon claude sign-in   # opens the Claude.ai sign-in in the browser and waits for it

The sign-in asks only for the `user:profile` scope, which reads the account and its usage
but cannot send prompts or spend any of the plan. It signs in as Claude Code's OAuth
client, because the endpoint takes logins only from Claude's own clients. Claude Code's
`claude setup-token` is no substitute: its token has only the `user:inference` scope, which
the endpoint refuses with 403.

Its access token lasts eight hours. The `claude` collector renews it ten minutes before it
expires and saves the renewed login in place, since renewing spends the old refresh token.
Renewal does not extend the login itself, which lasts about a month from the sign-in, so
run `bin/sysmon claude sign-in` again when the dashboard reports the login expired. The
running `sysmon-exporter` reads the file before every request and needs no restart.

When a read fails, `/metrics/claude` answers 503 until a read succeeds again, five minutes
later at the earliest. VictoriaMetrics then marks the target down, `bin/sysmon status`
shows it, the charts leave a gap rather than repeat an old reading, and
`logs/sysmon-exporter.log` says why.

`/metrics/claude/reads` answers even then. It counts the reads since `sysmon-exporter`
started by how each ended: `ok`, `http_429` when an endpoint throttles them, another
`http_` code for any other refusal, `no_login` when no login is saved, `login_expired` when
the login can no longer be renewed, and `failed` for anything else. It also gives how the
last read ended, how long it took and when a read last succeeded. VictoriaMetrics scrapes
it as the `claude-reads` target.

## Codex telemetry

Run `bin/sysmon telemetry start` and `bin/sysmon grafana start`, then open
[Codex usage](http://localhost:3030/d/codex-usage). The dashboard opens on the last
seven days. Filter by model, reasoning effort, main or subagent role, and client.
Plan windows show the latest reported reading in the selected range across all
sessions. Check its timestamp, since idle time produces no new readings.

`codex_metrics.py` runs with `/usr/bin/python3` from the Mac developer tools.
It reads local rollouts under `~/.codex/sessions` and `~/.codex/archived_sessions`,
backfills up to 90 days and checks for new data every 30 seconds. No Codex settings
or API key are needed. The reader sends measurements, session IDs, tool names and
model and client labels to ClickHouse. It excludes prompts, paths, command arguments,
tool output and replies. Query `otel.codex_events` for deduplicated events.
ClickHouse expires them after 90 days. The reader saves offsets and in-progress
call metadata in `run/codex.json` after successful inserts and retries after outages.

Cached tokens are part of input and reasoning tokens are part of output. Context
usage estimates the share of the window occupied by one response and its input.
Tool time runs from call to result, including waits. Parallel calls overlap.
The failure charts count structured operations with explicit completed or failed status.
A single tool call can produce multiple operations. A command can report failure
for an expected result, such as a search with no matches.
A turn can involve many responses. Aborted turns can include user cancellations.
The charts depend on the fields the local client records and do not estimate billing.

Regenerate the dashboard with `python3 grafana/codex-usage.py`. Run the reader tests
with `python3 -B -m unittest test_codex_metrics`. The SQL test uses the local ClickHouse
binary when available and runs in a temporary directory.

## Claude telemetry

An OpenTelemetry collector stores Claude Code's OpenTelemetry events in ClickHouse, and
Grafana charts them, so token spend can be broken down by model, subagent, skill, MCP
server, repository, session, prompt, and tool. Claude Code exports to it when the `env`
object of `~/.claude/settings.json` holds these entries:

    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
    "OTEL_LOGS_EXPORTER": "otlp",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "grpc",
    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4327",
    "OTEL_LOG_USER_PROMPTS": "1",
    "OTEL_LOG_TOOL_DETAILS": "1",
    "OTEL_LOG_ASSISTANT_RESPONSES": "0",
    "OTEL_METRICS_INCLUDE_REPOSITORY": "true"

On this Mac chezmoi renders that file from `dot_claude/private_settings.json` in the
[dotfiles repository](https://github.com/joaofnds/dotfiles), so change them there.

    bin/sysmon telemetry start   # starts ClickHouse under launchd, applies schema.sql, then
                                 # starts the Claude and Codex collectors
    bin/sysmon telemetry stop    # stops all three and removes their launchd agents

launchd restarts the telemetry services at login and on exit until
`bin/sysmon telemetry stop`. Their agents are `sysmon.clickhouse`, `sysmon.otelcol`
and `sysmon.codex` in `~/Library/LaunchAgents`. They log to `logs/clickhouse.log`,
`logs/otelcol.log` and `logs/codex.log`. The Codex reader rotates its diagnostics in
`logs/codex-reader.log` at 1 MiB and retains one backup. At login the OpenTelemetry collector can start before ClickHouse accepts connections. It then holds the
events it cannot insert and retries them for five minutes, after which it drops them. Rerun
`bin/sysmon telemetry start` after editing `codex_metrics.py`, `reader_health.py`, `otelcol.yaml`, `clickhouse/` or `schema.sql`,
because the services read their files only when they start.

`bin/sysmon grafana start` starts Grafana in the background, opens http://localhost:3030
once it answers, and returns. launchd runs it as `sysmon.grafana` and restarts it when it
exits, until `bin/sysmon grafana stop` or logout, and it logs to `logs/grafana.log`. Its
agent lives in `run/` rather than `~/Library/LaunchAgents`, so it does not start at login.
Its own state lives in `grafana-data/`, and its datasources and dashboards come from
`grafana/`. The flake pins Grafana's official darwin-arm64 build and the ClickHouse
datasource plugin by hash, so starting it compiles nothing and installs no plugin. Grafana
runs each datasource plugin as a process of its own, so `bin/sysmon` turns off the plugins
Grafana bundles that no dashboard uses, through `GF_PLUGINS_DISABLE_PLUGINS`. Take a plugin
off that list before adding a datasource of its kind. Grafana reads its settings in
`bin/sysmon` only when it starts, and `bin/sysmon grafana start` leaves a running Grafana as
it is, so restart it with `bin/sysmon grafana stop && bin/sysmon grafana start` after
editing them or updating the flake.

The collected events live in `clickhouse-data/`. To query them:

    CLICKHOUSE_PASSWORD=$(cat secrets/clickhouse-otel) result-clickhouse/bin/clickhouse client --port 9327 -u otel -d otel

`clickhouse/config.xml` is a complete ClickHouse config rather than an override of a stock
one, so it configures none of ClickHouse's own system log tables, which in the stock config
double its idle CPU and memory.

`schema.sql` creates the events table, defines the views to query (`api_requests`,
`prompts`, `tool_results`, `subagent_runs`, `session_first_prompts`) and keeps 90 days of
events. Its `CREATE TABLE` applies only while the table does not exist, so retention lives
in the `ALTER TABLE` line after it. To change Claude retention, edit `INTERVAL 90 DAY` there and
rerun `bin/sysmon telemetry start`. `api_requests` splits each request's cost into input,
cache reads, cache writes and output using the per-model prices in `model_prices`. A
request whose model is missing from that list, or that ran at a speed other than normal,
shows all its spend as "Other" on the dashboard, and so does the fee for each web search.

ClickHouse opens no HTTP query interface, because that interface answers any web page. It
takes queries only over its native protocol, on 127.0.0.1:9327, and has no `default` user.
Its one HTTP port, 127.0.0.1:2116, serves only its own metrics at `/metrics` and answers
404 to anything else, queries included. The collector
connects as `otel`, which may reach only the `otel` database and `scratch`, a database for
ad hoc tables, and has no `url()`, `file()`, `remote()` or `s3()` access. Grafana connects
as the `grafana` user from `clickhouse/users.xml`, which may only select from the `otel`
database. A Grafana link runs its query when opened, so that user must not gain writes or
`url()`, `file()`, `remote()` or `s3()` access. Grafana has no login, since `bin/sysmon`
turns off its login form and basic auth, so every visitor is an anonymous Viewer, who can
neither open Explore nor add a datasource that logs in as `otel`. Run ad hoc queries with
the command above.

Both users log in with a password generated into `secrets/` the first time a script needs
it. ClickHouse gets only a SHA-256 hash of each, which `clickhouse/server` computes from
those files every time launchd starts ClickHouse, so no config file or launchd agent holds a
password. The scripts refuse a password file that ends in a newline, because the collector
would read the newline as part of the password. To change the passwords, delete
`secrets/clickhouse-*`, rerun `bin/sysmon telemetry start`, and restart Grafana with
`bin/sysmon grafana stop && bin/sysmon grafana start`.

Grafana, the collector and ClickHouse listen on 127.0.0.1 only. The collector listens on
4327 rather than 4317 so it does not collide with an application's own OpenTelemetry
collector, and reports its own metrics on 2115. ClickHouse reports its metrics on 2116.

## Is sysmon itself working

Dashboard: http://localhost:3030/d/sysmon-services, while Grafana and the metrics services
run. It covers the services scraped by VictoriaMetrics and both Claude and Codex
events in ClickHouse.

The top says whether to act. The verdict is the worst status of any component: Healthy,
Slow, Degraded, which usually recovers on its own, or Action needed. Beside it each
component has one status, from OK through Slow, Throttled, Backlog, Low disk, Too many
parts and Errors to Down, Login expired, No login, Read failed, Stalled, Rejecting inserts
and Dropping events. The diagram below repeats the flow with each box bordered in its
status, the rate along each arrow, and the figures that show whether each part keeps up.
Status over time shows when each status began, and the table under it says what each
status means and what to do.

A row per part follows: what VictoriaMetrics scrapes, the collectors of sysmon-exporter,
VictoriaMetrics, the OpenTelemetry collector, the Codex reader, ClickHouse, Grafana,
and what each service costs the Mac in CPU, memory and power.

The Codex reader serves its own metrics at `http://127.0.0.1:2117/metrics`, even when
ClickHouse is unavailable. A successful scan counts when Codex is idle. After 90 seconds
without one, the dashboard reports Stalled. A scan over 30 seconds is Slow. Check
`logs/codex-reader.log` for read, parsing or insert errors and `bin/sysmon status` for
a failed scrape. If VictoriaMetrics is running but the Codex scrape row is missing,
reload `scrape.yml` with `curl -fsS -X POST http://127.0.0.1:8428/-/reload`.
If port 2117 is busy, the reader keeps collecting and retries the listener on the next scan.

The reader waits 30 seconds between scans. Failed inserts leave the checkpoint in place
for retry. The reader counts and skips malformed complete records. Backlog measures
source bytes awaiting a checkpoint, including a partial line. Retried inserts can
raise the reader's throughput while the deduplicated event count stays the same.

The reader measures its own CPU, resident memory and energy, excluding its short-lived
ClickHouse client processes. Roughly every five minutes it measures disk space allocated to
the Claude and Codex table directories with `du -sk`. These sizes include old parts
waiting for cleanup, so they can rise temporarily during merges.

Opening a dashboard makes VictoriaMetrics queue its queries for one of its 4 query slots,
so a queue alone is not throttling. The dashboard calls VictoriaMetrics throttled only
when a query or insert gave up waiting for a slot.

`grafana/sysmon-services.py` writes this dashboard's JSON, so change the script rather than
the JSON, then run it:

    nix shell nixpkgs#python3 -c python3 grafana/sysmon-services.py

## Where things live

| Path | Contents |
|---|---|
| `bin/sysmon` | The command that starts, stops and reports on every service |
| `lib.sh` | Helpers `bin/sysmon` shares with `clickhouse/server` |
| `data/` | VictoriaMetrics storage |
| `clickhouse-data/` | ClickHouse storage, holding Claude and Codex events |
| `grafana-data/` | Grafana's own database |
| `logs/` | The output of sysmon-exporter, VictoriaMetrics, ClickHouse, both telemetry collectors, Grafana and the three cloud services |
| `run/` | The launchd agents of sysmon-exporter and VictoriaMetrics while the metrics run, of Grafana while it runs, and the Codex reader checkpoint |
| `secrets/` | The generated passwords of the `otel` and `grafana` ClickHouse users, the Claude.ai login of the plan limits collector, and the Grafana Cloud address and tokens |
| `result-sysmon-exporter`, `result-victoriametrics` | Links to the Nix store paths `bin/sysmon metrics` runs |
| `result-clickhouse`, `result-otelcol-contrib` | Links to the Nix store paths `bin/sysmon telemetry` runs |
| `result-grafana`, `result-grafana-plugins` | Links to the Grafana build and its ClickHouse plugin, which `bin/sysmon grafana` runs |
| `sysmon-exporter/` | Source of `sysmon-exporter`, with its collectors of each app in `sysmon-exporter/` itself, of the machine in `sysmon-exporter/machine/` and of the Claude plan limits in `sysmon-exporter/claude/` |
| `scrape.yml` | Scrape configuration |
| `flake.nix`, `flake.lock` | The pinned packages |
| `otelcol.yaml` | OpenTelemetry collector pipeline into ClickHouse |
| `clickhouse/` | ClickHouse server settings, its users (`otel` for the collector and the read-only `grafana`), and `server`, the script launchd starts ClickHouse with |
| `schema.sql` | The Claude and Codex events tables, their retention, and the query views |
| `grafana/` | Grafana datasources for ClickHouse and VictoriaMetrics, dashboard provisioning, and the Codex usage, Claude usage, Mac system and sysmon services dashboards |
| `codex_metrics.py` | The local Codex session reader |
| `reader_health.py` | Reader metrics and per-table disk measurements |
| `grafana/codex-usage.py` | The script that writes the Codex usage dashboard |
| `grafana/mac-system.py` | The script that writes the Mac system dashboard |
| `grafana/sysmon-services.py` | The script that writes the sysmon services dashboard |
| `grafana/claude-usage-cloud.py` | The script that prints the Grafana Cloud version of the Claude usage dashboard |
| `grafana/cloud-dashboards.py` | The script `bin/sysmon cloud dashboards` runs to upload and check the cloud dashboards |
| `otelcol-cloud.yaml`, `otelcol-claude.yaml` | The collector pipeline `bin/sysmon cloud` runs, and the fields it stamps onto Claude events |
| `cloud-queue/` | The collector's buffer on disk of what has not reached Grafana Cloud yet |

The `result-*` links are Nix GC roots: `nix store gc` keeps the packages while the links
exist.

Only you can read `data/`, `clickhouse-data/`, `grafana-data/`, `cloud-queue/`, `logs/`, `run/` and
`secrets/`: the scripts that create them set that mode again on every run, since a macOS
home folder lets the other accounts in its `staff` group read into it.

## Change settings

Retention: edit `RETENTION` at the top of `bin/sysmon` (for example `30d`, `1y`), then
`bin/sysmon metrics stop && bin/sysmon metrics start`. VictoriaMetrics deletes data older
than the new period.

Scrape interval: edit `scrape_interval` in `scrape.yml`, in whole seconds (for example
`30s`), then `bin/sysmon metrics stop && bin/sysmon metrics start`. `bin/sysmon metrics`
sets the sampling interval of the `apps` and `machine` collectors from the same value, so
neither samples faster than it is scraped. The `claude` collector ignores it and asks every five
minutes, the default of the `-claude-interval` flag, to keep its load on Anthropic's
endpoint low. A longer interval makes `bin/sysmon metrics start` wait longer for the first
samples.

## Uninstall

    bin/sysmon uninstall

It asks for confirmation, stops every service, removes the launchd agents of sysmon-exporter,
VictoriaMetrics, ClickHouse, both telemetry collectors, Grafana and the three cloud services, and prints the commands that finish the job, without running them.
For a clone at `/path/to/sysmon` they are:

    rm -rf /path/to/sysmon
    nix store gc

The first one deletes the metrics and all collected Claude and Codex telemetry. Grafana
Cloud keeps what the cloud mode sent until its 14 days run out, and the dashboards in its
sysmon folder until you delete them there.

`nix store gc` is optional. It frees the store paths sysmon used, and also anything else on
this machine that no GC root holds.

## License

Licensed under the [Apache License 2.0](LICENSE).

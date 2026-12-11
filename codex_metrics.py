"""Read local Codex rollouts. Only allowlisted measurements leave the parser."""

import datetime
import json
import logging
import os
import re
import stat
import subprocess
import sys
import time
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path

from reader_health import ReaderHealth, monitor_storage, serve


def label(value):
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", value):
        return value
    return "unknown"


def unsigned(value, default=None):
    return value if type(value) is int and 0 <= value < 2**63 else default


def milliseconds(timestamp):
    instant = datetime.datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    return round(instant.timestamp() * 1000)


def read_events(log, state, health=None):
    log.seek(state.get("offset", 0))
    while True:
        line = log.readline()
        if not line.endswith(b"\n"):
            return
        state["offset"] = log.tell()
        if health is not None:
            health.bytes_total += len(line)
        try:
            item = json.loads(line)
            yield from measurements(item["type"], item["payload"], milliseconds(item["timestamp"]), state)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            # Do not log exceptions that might quote part of the rollout.
            if health is not None:
                health.parse_errors_total += 1
            logging.warning("invalid record at byte %d", state["offset"])


def measurements(kind, data, at, state):
    if kind == "session_meta":
        if "session" in state:
            # A fork can contain the parent's entire history, retimestamped.
            state["replay"] = data["id"] != state["session"]
        else:
            child = data.get("parent_thread_id") or "subagent" in (data.get("source") or {})
            if label(data["id"]) == "unknown":
                raise ValueError
            source = data.get("originator")
            state.update(session=data["id"], role="Subagent" if child else "Main",
                         source="T3 Code" if source == "T3 Code" else label(source), calls={})
        return
    action = data.get("type")
    if action == "thread_settings_applied" and data.get("thread_id") == state.get("session"):
        state["replay"] = False
    if state.get("replay") or "session" not in state:
        return

    def row(event, **fields):
        return dict(Timestamp=at, session=state["session"], role=state["role"], source=state["source"],
                    model=state.get("model", "unknown"), effort=state.get("effort", "unknown"),
                    event=event, position=state["offset"], **fields)

    def pending_turn_start():
        # The model and effort arrive in turn_context after task_started.
        if "start" in state:
            yield dict(row("turn_start"), Timestamp=state.pop("start"))

    if kind == "compacted":
        yield row("compaction")
        return
    if kind == "turn_context":
        state.update(model=label(data.get("model")), effort=label(data.get("effort")))
        yield from pending_turn_start()
    elif kind == "token_usage_record":
        if data.get("thread_id") != state["session"]:
            return
        response = usage(row, data["usage"], state)
        state["model"] = response["model"] = label(data.get("model") or state.get("model"))
        state["has_records"] = True
        if state.pop("snapshot", None) != token_signature(response):
            yield response
    elif kind == "response_item":
        call = data.get("call_id")
        if label(call) == "unknown":
            return
        if action in ("function_call", "custom_tool_call"):
            name = ".".join(filter(None, (data.get("namespace"), data["name"])))
            state["calls"][call] = (label(name), at)
        elif action in ("function_call_output", "custom_tool_call_output") and call in state["calls"]:
            name, start = state["calls"].pop(call)
            yield row("tool", tool=name, duration_ms=max(0, at - start))
    elif kind == "event_msg":
        if action in ("task_started", "task_complete", "turn_aborted"):
            state.pop("snapshot", None)
        if action == "item_completed":
            item = data["item"]
            name = item["type"]
            if name not in ("CommandExecution", "FileChange", "McpToolCall", "CollabAgentToolCall"):
                return
            if name == "McpToolCall":
                name = label(item["server"]) + "." + label(item["tool"])
            if item.get("status") in ("completed", "failed"):
                yield row("tool_success" if item["status"] == "completed" else "tool_failure", tool=name)
        elif action == "task_started":
            state.update(start=at, window=unsigned(data.get("model_context_window"), 0))
        elif action in ("task_complete", "turn_aborted"):
            yield from pending_turn_start()
            state["calls"].clear()
            yield row("turn_complete" if action == "task_complete" else "turn_aborted",
                      duration_ms=unsigned(data.get("duration_ms")),
                      ttft_ms=unsigned(data.get("time_to_first_token_ms")))
        elif action == "context_compacted":
            yield row("compaction")
        elif action == "token_count":
            yield from plan_limits(row, data.get("rate_limits") or {})
            info = data.get("info") or {}
            total = unsigned((info.get("total_token_usage") or {}).get("total_tokens"))
            if not state.get("has_records") and total and total != state.get("total"):
                response = usage(row, info["last_token_usage"], state)
                response["context_window"] = unsigned(info.get("model_context_window")) or response["context_window"]
                state.update(total=total, snapshot=token_signature(response))
                yield response


def plan_limits(row, limits):
    for key in ("primary", "secondary"):
        window = limits.get(key)
        if not window:
            continue
        minutes = unsigned(window.get("window_minutes"), 0)
        percent = window.get("used_percent")
        if 0 < minutes < 2**32 and type(percent) in (float, int) and 0 <= percent <= 100:
            yield row("limit", limit_id=label(limits.get("limit_id") or "codex"),
                      window_minutes=minutes, used_percent=percent,
                      resets_at=unsigned(window.get("resets_at"), 0))


def token_signature(response):
    return [response[key] for key in ("input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens")]


def usage(row, counts, state):
    inputs, outputs = unsigned(counts["input_tokens"]), unsigned(counts["output_tokens"])
    cached = unsigned(counts.get("cached_input_tokens", 0))
    reasoning = unsigned(counts.get("reasoning_output_tokens", 0))
    if cached > inputs or reasoning > outputs:
        raise ValueError
    return row("usage", input_tokens=inputs, cached_tokens=cached,
               output_tokens=outputs, reasoning_tokens=reasoning,
               context_tokens=inputs + outputs, context_window=state.get("window", 0))


def encode(row):
    at = datetime.datetime.fromtimestamp(row["Timestamp"] / 1000, datetime.timezone.utc)
    return json.dumps(dict(row, Timestamp=at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3])) + "\n"


def insert(rows):
    password = Path("secrets/clickhouse-otel").read_text()
    subprocess.run(["result-clickhouse/bin/clickhouse", "client", "--port", "9327", "-u", "otel",
                    "-q", "INSERT INTO otel.codex_rollouts FORMAT JSONEachRow"],
                   input="".join(encode(row) for row in rows).encode(),
                   env=dict(os.environ, CLICKHOUSE_PASSWORD=password), check=True, timeout=30, stderr=subprocess.PIPE)


def otlp_value(value):
    if isinstance(value, str):
        return dict(stringValue=value)
    if isinstance(value, int):
        return dict(intValue=str(value))
    return dict(doubleValue=value)


def otlp_logs(rows):
    records = [dict(timeUnixNano=str(row["Timestamp"] * 1000000), body=dict(stringValue=row["event"]),
                    attributes=[dict(key=key, value=otlp_value(value)) for key, value in row.items()
                                if key != "Timestamp" and value is not None])
               for row in rows]
    return dict(resourceLogs=[dict(resource=dict(attributes=[dict(key="service.name", value=dict(stringValue="codex"))]),
                                   scopeLogs=[dict(logRecords=records)])])


def exporter(url):
    def export(rows):
        request = urllib.request.Request(url, data=json.dumps(otlp_logs(rows)).encode(),
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=30):
            pass
    return export


def collect(home, checkpoint, send, now=None, health=None, monotonic=time.monotonic, keep_days=90):
    health = health or ReaderHealth()
    started = monotonic()
    if health.consecutive_failures:
        health.retries_total += 1

    def submit(rows):
        try:
            send(rows)
        except (OSError, subprocess.SubprocessError):
            health.insert_errors_total += 1
            raise
        health.events_total += len(rows)

    errors = health.read_errors_total
    inserts = health.insert_errors_total
    try:
        scan(home, checkpoint, submit, now, health, keep_days)
    except (OSError, subprocess.SubprocessError):
        if health.insert_errors_total == inserts:
            health.read_errors_total += 1
        health.consecutive_failures += 1
        raise
    else:
        if health.read_errors_total == errors:
            health.last_success_timestamp_seconds = time.time() if now is None else now
            health.consecutive_failures = 0
        else:
            health.consecutive_failures += 1
    finally:
        health.scan_duration_seconds = monotonic() - started


def rollouts(home):
    def failed(error):
        raise error

    found = False
    for folder in ("sessions", "archived_sessions"):
        root = home / folder
        if not root.is_dir():
            continue
        found = True
        for directory, _, files in os.walk(root, onerror=failed):
            for name in files:
                if name.startswith("rollout-") and name.endswith(".jsonl"):
                    yield Path(directory) / name
    if not found:
        raise FileNotFoundError("no Codex session directories")


def open_rollout(path, inode):
    # The inventory may already be stale by the time an earlier batch returns.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        current = os.fstat(fd)
        if not stat.S_ISREG(current.st_mode) or current.st_ino != inode:
            raise OSError("rollout changed during scan")
        return os.fdopen(fd, "rb")
    except OSError:
        os.close(fd)
        raise


def scan(home, checkpoint, send, now, health, keep_days):
    previous = json.loads(checkpoint.read_text()) if checkpoint.exists() else {}
    states = {}
    cutoff = ((time.time() if now is None else now) - keep_days * 86400) * 1000
    changed = False
    inventory = {}
    for path in rollouts(home):
        try:
            metadata = path.lstat()
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_mtime * 1000 < cutoff:
                continue
            key = f"{path.name}:{metadata.st_ino}"
            # Accept checkpoints written before archive collisions were distinguished.
            state = previous.get(key, previous.get(path.name, {}))
            if state.get("inode") != metadata.st_ino or state.get("offset", 0) > metadata.st_size:
                state = {"inode": metadata.st_ino, "offset": 0}
                changed = True
            states[key] = state
            # A move from sessions to archived_sessions can appear in both walks.
            inventory[key] = (path, metadata.st_size)
        except FileNotFoundError:
            # A session can move into the archive during a scan.
            continue
        except OSError as error:
            health.read_errors_total += 1
            logging.warning("cannot inspect rollout: %s", error.strerror)
            continue

    def uncommitted():
        return sum(max(0, size - states[name]["offset"]) for name, (_, size) in inventory.items())

    health.backlog_bytes = uncommitted()
    batch = []
    for name, (path, size) in inventory.items():
        state = states[name]
        if size == state.get("size", state["offset"]):
            continue
        try:
            log = open_rollout(path, state["inode"])
        except FileNotFoundError:
            # Retry a move that happened after the archive walk on the next scan.
            continue
        except OSError as error:
            health.read_errors_total += 1
            logging.warning("cannot open rollout: %s", error.strerror or str(error))
            continue
        changed = True
        with log:
            for row in read_events(log, state, health):
                if row["Timestamp"] >= cutoff:
                    batch.append(row)
                if len(batch) >= 20000:
                    send(batch)
                    batch = []
            state["size"] = log.tell()
            inventory[name] = (path, state["size"])
    if batch:
        send(batch)
    if changed or states.keys() != previous.keys():
        temporary = checkpoint.with_suffix(".tmp")
        temporary.write_text(json.dumps(states))
        temporary.replace(checkpoint)
    health.backlog_bytes = uncommitted()


def run_scan(server, health, home, checkpoint, send, port=2117, now=None, keep_days=90):
    if server is None:
        server = serve(health, port)
    try:
        collect(home, checkpoint, send, now, health, keep_days=keep_days)
    except (OSError, subprocess.SubprocessError) as error:
        logging.error("collection failed, retrying: %s", error)
    return server


if __name__ == "__main__":
    logging.basicConfig(handlers=[RotatingFileHandler("logs/codex-reader.log", maxBytes=1024**2, backupCount=1)],
                        format="%(asctime)s %(message)s")
    health = ReaderHealth()
    server = None
    if sys.argv[1:2] == ["--otlp"]:
        # Grafana Cloud's Loki refuses log lines older than a week.
        send, checkpoint, keep_days = exporter(sys.argv[2]), Path("run/codex-cloud.json"), 6
    else:
        monitor_storage(health)
        send, checkpoint, keep_days = insert, Path("run/codex.json"), 90
    while True:
        server = run_scan(server, health, Path.home() / ".codex", checkpoint, send, keep_days=keep_days)
        time.sleep(30)

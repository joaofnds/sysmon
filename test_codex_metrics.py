import datetime
import io
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from codex_metrics import collect, encode, read_events


NOW = datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc)


def record(kind, now=NOW, **payload):
    return json.dumps(dict(timestamp=now.isoformat(), type=kind, payload=payload)).encode() + b"\n"


def event(kind, **payload):
    return record("event_msg", type=kind, **payload)


class RolloutTest(unittest.TestCase):
    def test_child_ignores_replayed_history_and_counts_each_response_once(self):
        log = io.BytesIO(
            record("session_meta", id="child", parent_thread_id="main", originator="T3 Code")
            + record("session_meta", id="main")
            + event("turn_aborted")
            + event("thread_settings_applied", thread_id="child")
            + event("task_started", model_context_window=500)
            + record("turn_context", model="astra", effort="high", cwd="private")
            + record("token_usage_record", thread_id="child", usage=dict(
                input_tokens=100, cached_input_tokens=80, output_tokens=20, reasoning_output_tokens=10))
            + event("token_count", info=dict(total_token_usage=dict(total_tokens=120),
                                              last_token_usage=dict(input_tokens=100, output_tokens=20,
                                                                    cached_input_tokens=80, reasoning_output_tokens=10)),
                    rate_limits=dict(limit_id="codex", primary=dict(window_minutes=300, used_percent=25, resets_at=12345)))
            + event("task_complete", duration_ms=4200, time_to_first_token_ms=320, last_agent_message="private")
        )

        rows = list(read_events(log, {}))

        self.assertEqual([r["event"] for r in rows], ["turn_start", "usage", "limit", "turn_complete"])
        self.assertEqual(rows[0]["model"], "astra")
        self.assertEqual(rows[1]["role"], "Subagent")
        self.assertEqual(rows[1]["context_tokens"], 120)
        self.assertEqual(rows[1]["context_window"], 500)
        self.assertEqual(rows[2]["used_percent"], 25)
        self.assertEqual(rows[1]["cached_tokens"], 80)
        self.assertEqual(rows[1]["reasoning_tokens"], 10)
        self.assertEqual(rows[2]["resets_at"], 12345)
        self.assertEqual(rows[2]["window_minutes"], 300)
        self.assertEqual(rows[3]["ttft_ms"], 320)
        self.assertNotIn("private", json.dumps(rows))

    def test_path_labels_and_invalid_measurements_do_not_escape_or_block_the_next_turn(self):
        log = io.BytesIO(record("session_meta", id="main", originator="/Users/private/client")
                         + record("turn_context", model="private/label")
                         + event("task_complete", duration_ms=-1)
                         + event("task_complete", duration_ms=42))

        rows = list(read_events(log, {}))

        self.assertNotIn("private", json.dumps(rows))
        self.assertEqual([r["duration_ms"] for r in rows], [None, 42])

    def test_bad_usage_record_preserves_fallback_and_reversed_pair_counts_once(self):
        counts = dict(input_tokens=20, output_tokens=10)
        log = io.BytesIO(record("session_meta", id="main")
                         + record("token_usage_record", thread_id="main")
                         + event("token_count", info=dict(total_token_usage=dict(total_tokens=30),
                                                          last_token_usage=counts)))
        state = {}
        with self.assertLogs(level="WARNING"):
            self.assertEqual([r["context_tokens"] for r in read_events(log, state)], [30])

        log.seek(0, 2)
        log.write(record("token_usage_record", thread_id="main", usage=counts))

        self.assertEqual(list(read_events(log, state)), [])

    def test_matching_response_counts_in_different_turns_are_distinct(self):
        counts = dict(input_tokens=20, output_tokens=10)
        log = io.BytesIO(record("session_meta", id="main")
                         + event("token_count", info=dict(total_token_usage=dict(total_tokens=30),
                                                          last_token_usage=counts))
                         + event("task_complete") + event("task_started")
                         + record("token_usage_record", thread_id="main", usage=counts)
                         + event("turn_aborted"))

        self.assertEqual([r["event"] for r in read_events(log, {})],
                         ["usage", "turn_complete", "usage", "turn_start", "turn_aborted"])

    def test_incomplete_usage_preserves_model_and_limits(self):
        log = io.BytesIO(record("session_meta", id="main")
                         + record("turn_context", model="real")
                         + record("token_usage_record", thread_id="main", model="bad")
                         + event("token_count", info=dict(total_token_usage=dict(total_tokens=30)),
                                 rate_limits=dict(primary=dict(window_minutes=300, used_percent=20)))
                         + event("task_complete"))

        with self.assertLogs(level="WARNING"):
            rows = list(read_events(log, {}))

        self.assertEqual([(r["event"], r["model"]) for r in rows], [("limit", "real"), ("turn_complete", "real")])

    def test_missing_or_invalid_call_ids_do_not_pair_or_persist(self):
        log = io.BytesIO(record("session_meta", id="main")
                         + record("response_item", type="function_call", name="exec")
                         + record("response_item", type="function_call_output")
                         + record("response_item", type="function_call", name="exec", call_id="private/path"))
        state = {}

        self.assertEqual(list(read_events(log, state)), [])
        self.assertNotIn("private", json.dumps(state))

    def test_structured_outcomes_exclude_commands_and_results(self):
        log = io.BytesIO(record("session_meta", id="main")
                         + event("item_completed", item=dict(type="CommandExecution", status="failed", command="private"))
                         + event("item_completed", item=dict(type="McpToolCall", status="completed",
                                                              server="files", tool="read", result="private")))

        rows = list(read_events(log, {}))

        self.assertEqual([(r["event"], r["tool"]) for r in rows],
                         [("tool_failure", "CommandExecution"), ("tool_success", "files.read")])
        self.assertNotIn("private", json.dumps(rows))

    def test_legacy_snapshot_can_supply_its_own_context_window(self):
        log = io.BytesIO(record("session_meta", id="main") + event("token_count", info=dict(
            total_token_usage=dict(total_tokens=30), model_context_window=100,
            last_token_usage=dict(input_tokens=20, output_tokens=10))))

        self.assertEqual(next(read_events(log, {}))["context_window"], 100)

    def test_partial_output_completes_on_next_read_without_repeating_the_call(self):
        output = record("response_item", now=NOW + datetime.timedelta(seconds=3), type="function_call_output", call_id="abc", output="private")
        log = io.BytesIO(record("session_meta", id="main")
                         + record("response_item", type="function_call", call_id="abc", name="exec")
                         + output[:-2])
        state = {}
        self.assertEqual(list(read_events(log, state)), [])

        log.seek(0, 2)
        log.write(output[-2:])
        rows = list(read_events(log, state))

        self.assertEqual([r["tool"] for r in rows], ["exec"])
        self.assertEqual(rows[0]["duration_ms"], 3000)
        self.assertNotIn("private", json.dumps(rows))
        self.assertEqual(list(read_events(log, state)), [])

    def test_compaction_and_repeated_legacy_usage_snapshots(self):
        snapshot = event("token_count", info=dict(total_token_usage=dict(total_tokens=30),
                                                last_token_usage=dict(input_tokens=20, output_tokens=10)))
        log = io.BytesIO(record("session_meta", id="main") + snapshot + snapshot + record("compacted"))

        self.assertEqual([r["event"] for r in read_events(log, {})], ["usage", "compaction"])


class CollectionTest(unittest.TestCase):
    def test_failed_insert_retries_and_idle_scans_leave_the_checkpoint_alone(self):
        def unavailable(rows):
            raise TimeoutError

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            checkpoint = home / "cursor.json"
            sessions = home / "sessions"
            sessions.mkdir()
            path = sessions / "rollout-one.jsonl"
            path.write_bytes(record("session_meta", id="main") + event("turn_aborted"))

            with self.assertRaises(TimeoutError):
                collect(home, checkpoint, unavailable, NOW.timestamp())
            rows = []
            collect(home, checkpoint, rows.extend, NOW.timestamp())
            stamp = checkpoint.stat().st_mtime_ns
            collect(home, checkpoint, rows.extend, NOW.timestamp())

            self.assertEqual([r["event"] for r in rows], ["turn_aborted"])
            self.assertEqual(checkpoint.stat().st_mtime_ns, stamp)

    def test_non_files_and_stalled_partial_lines_do_not_interrupt_collection(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            checkpoint = home / "cursor.json"
            sessions = home / "sessions"
            sessions.mkdir()
            (sessions / "rollout-dir.jsonl").mkdir()
            (sessions / "rollout-partial.jsonl").write_bytes(record("session_meta", id="main") + b"{")
            (sessions / "rollout-ok.jsonl").write_bytes(record("session_meta", id="other") + event("turn_aborted"))

            rows = []
            collect(home, checkpoint, rows.extend, NOW.timestamp())
            stamp = checkpoint.stat().st_mtime_ns
            collect(home, checkpoint, rows.extend, NOW.timestamp())

            self.assertEqual([r["session"] for r in rows], ["other"])
            self.assertEqual(checkpoint.stat().st_mtime_ns, stamp)

    def test_retention_uses_event_time_in_an_active_session(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            sessions = home / "archived_sessions"
            sessions.mkdir()
            old = NOW - datetime.timedelta(days=91)
            (sessions / "rollout-old.jsonl").write_bytes(
                record("session_meta", id="main", now=old)
                + event("turn_aborted", now=old)
                + event("task_complete", duration_ms=42))

            rows = []
            collect(home, home / "cursor.json", rows.extend, NOW.timestamp())

            self.assertEqual([r["event"] for r in rows], ["turn_complete"])


@unittest.skipUnless(Path("result-clickhouse/bin/clickhouse").exists(), "build .#clickhouse to run the SQL test")
class DashboardTest(unittest.TestCase):
    def test_replayed_response_counts_cached_input_and_reasoning_once(self):
        log = io.BytesIO(record("session_meta", id="main") + record(
            "token_usage_record", thread_id="main",
            usage=dict(input_tokens=100, cached_input_tokens=80, output_tokens=20, reasoning_output_tokens=10)))
        row = next(read_events(log, {}))
        row["Timestamp"] = int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000)
        schema = Path("schema.sql").read_text()
        dashboard = json.loads(Path("grafana/dashboards/codex-usage.json").read_text())
        panel = next(p for p in dashboard["panels"] if p["title"] == "Input + output tokens")
        query = panel["targets"][0]["rawSql"].replace("$__timeFilter(Timestamp)", "1")
        query = re.sub(r"\$__conditionalAll\(.*?\$[a-z]+\)", "1", query)
        sql = ("CREATE DATABASE otel;\n" + schema[schema.index("CREATE TABLE IF NOT EXISTS otel.codex_rollouts"):]
               + "\nINSERT INTO otel.codex_rollouts FORMAT JSONEachRow\n" + encode(row) * 2 + "\n" + query)

        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.check_output(["result-clickhouse/bin/clickhouse", "local", "--path", directory,
                                              "--multiquery"], input=sql, text=True, timeout=30)

        self.assertEqual(result.strip(), "120")

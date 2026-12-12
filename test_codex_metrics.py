import datetime
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from codex_metrics import collect, encode, otlp_logs, read_events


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

    def test_a_shorter_retention_leaves_out_events_older_than_it(self):
        from codex_metrics import run_scan
        from reader_health import ReaderHealth

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            sessions = home / "sessions"
            sessions.mkdir()
            week_ago = NOW - datetime.timedelta(days=7)
            five_days_ago = NOW - datetime.timedelta(days=5)
            (sessions / "rollout-week.jsonl").write_bytes(
                record("session_meta", id="main", now=week_ago)
                + event("turn_aborted", now=week_ago)
                + event("turn_aborted", now=five_days_ago)
                + event("task_complete", duration_ms=42))

            rows = []
            run_scan(object(), ReaderHealth(), home, home / "cursor.json", rows.extend,
                     now=NOW.timestamp(), keep_days=6)

            self.assertEqual([(r["event"], r["Timestamp"]) for r in rows],
                             [("turn_aborted", int(five_days_ago.timestamp() * 1000)),
                              ("turn_complete", int(NOW.timestamp() * 1000))])


class OtlpTest(unittest.TestCase):
    def test_rows_become_codex_log_records_carrying_their_measurements(self):
        row = dict(Timestamp=1735689600123, session="s1", event="usage", input_tokens=100,
                   used_percent=25.5, duration_ms=None)

        payload = otlp_logs([row])

        resource = payload["resourceLogs"][0]
        self.assertEqual(resource["resource"]["attributes"],
                         [dict(key="service.name", value=dict(stringValue="codex"))])
        self.assertEqual(resource["scopeLogs"][0]["logRecords"], [dict(
            timeUnixNano="1735689600123000000",
            body=dict(stringValue="usage"),
            attributes=[
                dict(key="session", value=dict(stringValue="s1")),
                dict(key="event", value=dict(stringValue="usage")),
                dict(key="input_tokens", value=dict(intValue="100")),
                dict(key="used_percent", value=dict(doubleValue=25.5)),
            ])])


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

        services = json.loads(Path("grafana/dashboards/sysmon-services.json").read_text())
        events = next(p for p in services["panels"] if p["title"] == "Events stored by source")
        by_source = events["targets"][0]["rawSql"].replace("$__timeFilter_ms(Timestamp)", "1")
        by_source = by_source.replace("$__timeInterval(Timestamp)", "toStartOfDay(Timestamp)")
        sql += ("; CREATE TABLE otel.otel_logs (Timestamp DateTime64(9)) ENGINE=Memory;"
                " INSERT INTO otel.otel_logs SELECT now() FROM numbers(2);"
                " SELECT source_name, events FROM (" + by_source + ") ORDER BY source_name")

        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.check_output(["result-clickhouse/bin/clickhouse", "local", "--path", directory,
                                              "--multiquery"], input=sql, text=True, timeout=30)

        self.assertEqual(result.splitlines(), ["120", "Claude\t2", "Codex\t1"])


class ReaderHealthTest(unittest.TestCase):
    def setUp(self):
        from reader_health import ReaderHealth
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.checkpoint = self.home / "cursor.json"
        self.sessions = self.home / "sessions"
        self.sessions.mkdir()
        self.path = self.sessions / "rollout-one.jsonl"
        self.health = ReaderHealth()

    def scan(self, send):
        collect(self.home, self.checkpoint, send, NOW.timestamp(), self.health)

    def metrics(self):
        return {name: float(value) for name, value in
                (line.split() for line in self.health.render().splitlines() if not line.startswith("#"))}

    def test_idle_scan_reports_success_without_events(self):
        self.scan([].extend)

        metrics = self.metrics()
        self.assertEqual(metrics["codex_reader_last_success_timestamp_seconds"], NOW.timestamp())
        self.assertEqual(metrics["codex_reader_events_total"], 0)
        self.assertEqual(metrics["codex_reader_consecutive_failures"], 0)

    def test_failed_insert_leaves_backlog_until_successful_retry(self):
        def offline(rows):
            raise TimeoutError

        content = record("session_meta", id="main") + event("turn_aborted")
        self.path.write_bytes(content)
        with self.assertRaises(TimeoutError):
            self.scan(offline)

        failed = self.metrics()
        self.assertEqual(failed["codex_reader_insert_errors_total"], 1)
        self.assertEqual(failed["codex_reader_consecutive_failures"], 1)
        self.assertEqual(failed["codex_reader_backlog_bytes"], len(content))
        self.assertEqual(failed["codex_reader_last_success_timestamp_seconds"], 0)
        self.assertEqual(failed["codex_reader_events_total"], 0)
        self.scan([].extend)
        recovered = self.metrics()
        self.assertEqual(recovered["codex_reader_retries_total"], 1)
        self.assertEqual(recovered["codex_reader_backlog_bytes"], 0)
        self.assertEqual(recovered["codex_reader_events_total"], 1)
        self.assertEqual(recovered["codex_reader_consecutive_failures"], 0)

    def test_partial_line_is_pending_and_invalid_line_counted_once(self):
        self.path.write_bytes(b"bad\n{")
        with self.assertLogs(level="WARNING"):
            self.scan([].extend)
        self.scan([].extend)

        metrics = self.metrics()
        self.assertEqual(metrics["codex_reader_parse_errors_total"], 1)
        self.assertEqual(metrics["codex_reader_backlog_bytes"], 1)
        self.assertEqual(metrics["codex_reader_bytes_total"], 4)

    def test_missing_session_directory_is_a_failed_read_not_an_idle_scan(self):
        self.sessions.rmdir()
        with self.assertRaises(FileNotFoundError):
            self.scan([].extend)

        metrics = self.metrics()
        self.assertEqual(metrics["codex_reader_read_errors_total"], 1)
        self.assertEqual(metrics["codex_reader_last_success_timestamp_seconds"], 0)

    def test_metrics_stay_available_during_a_blocked_insert(self):
        import urllib.request
        from reader_health import serve

        self.path.write_bytes(record("session_meta", id="main") + event("turn_aborted"))
        server = serve(self.health, port=0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        class InsertFailed(OSError):
            pass

        def blocked(rows):
            host, port = server.server_address
            self.assertEqual(host, "127.0.0.1")
            with urllib.request.urlopen(f"http://{host}:{port}/metrics", timeout=2) as response:
                self.assertEqual(response.status, 200)
                body = response.read().decode()
            self.assertIn(f"codex_reader_backlog_bytes {self.path.stat().st_size}\n", body)
            self.assertIn("codex_reader_events_total 0\n", body)
            self.assertNotIn("rollout-one", body)
            raise InsertFailed

        with self.assertRaises(InsertFailed):
            self.scan(blocked)

    def test_port_conflict_allows_collection_and_next_scan_restores_metrics(self):
        import socket
        import urllib.request
        from codex_metrics import run_scan

        self.path.write_bytes(record("session_meta", id="main") + event("turn_aborted"))
        rows = []
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            port = busy.getsockname()[1]
            with self.assertLogs(level="ERROR"):
                listener = run_scan(None, self.health, self.home, self.checkpoint, rows.extend, port, NOW.timestamp())
            self.assertEqual([r["event"] for r in rows], ["turn_aborted"])

        server = run_scan(listener, self.health, self.home, self.checkpoint, rows.extend, port, NOW.timestamp())
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=2) as response:
            self.assertIn(b"codex_reader_events_total 1\n", response.read())

    def test_table_sizes_keep_their_source_labels(self):
        from reader_health import table_sizes
        (self.home / "otel_logs").mkdir()
        (self.home / "codex_rollouts").mkdir()
        (self.home / "codex_rollouts" / "part").write_bytes(os.urandom(65536))

        self.health.storage = table_sizes(self.home)
        metrics = self.metrics()

        self.assertGreater(metrics['sysmon_telemetry_storage_bytes{source="Codex"}'],
                           metrics['sysmon_telemetry_storage_bytes{source="Claude"}'])

    def test_processed_bytes_include_a_full_batch_when_the_insert_fails(self):
        def offline(rows):
            raise TimeoutError

        content = record("session_meta", id="main") + event("turn_aborted") * 20000
        self.path.write_bytes(content)
        with self.assertRaises(TimeoutError):
            self.scan(offline)

        self.assertEqual(self.metrics()["codex_reader_bytes_total"], len(content))

    def test_archive_move_seen_in_both_directories_counts_once(self):
        archive = self.home / "archived_sessions"
        archive.mkdir()
        self.path.write_bytes(record("session_meta", id="main") + event("turn_aborted"))
        os.link(self.path, archive / self.path.name)

        rows = []
        self.scan(rows.extend)

        self.assertEqual([r["event"] for r in rows], ["turn_aborted"])
        self.assertEqual(self.metrics()["codex_reader_backlog_bytes"], 0)

    def test_deeply_nested_record_is_skipped_before_valid_event(self):
        self.path.write_bytes(record("session_meta", id="main") + b"[" * 2000 + b"]" * 2000 + b"\n"
                              + event("turn_aborted"))
        rows = []
        with self.assertLogs(level="WARNING"):
            self.scan(rows.extend)

        self.assertEqual([r["event"] for r in rows], ["turn_aborted"])
        self.assertEqual(self.metrics()["codex_reader_parse_errors_total"], 1)

    def test_distinct_rollouts_with_the_same_name_keep_independent_offsets(self):
        archive = self.home / "archived_sessions"
        archive.mkdir()
        self.path.write_bytes(record("session_meta", id="main") + event("turn_aborted"))
        (archive / self.path.name).write_bytes(record("session_meta", id="other") + event("turn_aborted"))

        rows = []
        self.scan(rows.extend)
        self.scan(rows.extend)

        self.assertCountEqual([r["session"] for r in rows], ["main", "other"])

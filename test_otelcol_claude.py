import json
import os
import re
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.request
import uuid
from pathlib import Path

from codex_metrics import exporter

COLLECTOR = Path("result-otelcol-contrib/bin/otelcol-contrib")
SUMS = ["sum/claude-prompt", "sum/claude-prompt-main", "sum/claude-session"]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def flat(attributes):
    values = {}
    for attribute in attributes:
        value = attribute["value"]
        if "intValue" in value:
            values[attribute["key"]] = int(value["intValue"])
        else:
            values[attribute["key"]] = next(iter(value.values()), None)
    return values


def schema_prices():
    schema = Path("schema.sql").read_text()
    rows = re.findall(r"\('(claude-[^']+)', ([\d.]+), ([\d.]+), ([\d.]+), ([\d.]+)\)", schema)
    return {model: dict(input=float(i), cache_read=float(r), cache_write=float(w), output=float(o))
            for model, i, r, w, o in rows}


def files(directory):
    return {
        "file/logs": {"path": f"{directory}/logs.jsonl", "flush_interval": "100ms"},
        "file/metrics": {"path": f"{directory}/metrics.jsonl", "flush_interval": "100ms"},
    }


def enrichment_harness(directory, port):
    """The Claude enrichment alone, between an OTLP receiver and files."""
    return {
        "receivers": {"otlp": {"protocols": {"http": {"endpoint": f"127.0.0.1:{port}"}}}},
        "exporters": files(directory),
        "service": {
            "telemetry": {"metrics": {"level": "none"}},
            "pipelines": {
                "logs": {"receivers": ["otlp"], "processors": ["transform/claude"],
                         "exporters": ["file/logs", *SUMS, "count/claude"]},
                "metrics": {"receivers": [*SUMS, "count/claude"],
                            "processors": ["transform/claude-gauges"], "exporters": ["file/metrics"]},
            },
        },
    }


def cloud_harness(directory, port):
    """The Grafana Cloud pipeline as bin/sysmon runs it, with its logs written to a file instead of sent."""
    (Path(directory) / "secrets").mkdir()
    (Path(directory) / "secrets" / "grafana-cloud-access-token").write_text("token")
    return {
        "receivers": {"otlp": {"protocols": {"grpc": {"endpoint": f"127.0.0.1:{free_port()}"},
                                             "http": {"endpoint": f"127.0.0.1:{port}"}}}},
        "exporters": files(directory),
        "service": {
            "telemetry": {"metrics": {"level": "none", "readers": []}},
            "pipelines": {"logs": {"exporters": ["file/logs", *SUMS, "count/claude"]}},
        },
    }


def unreachable_cloud(directory):
    return dict(os.environ, SYSMON_ROOT=directory, SYSMON_EXPORTER="127.0.0.1:1",
                GRAFANA_CLOUD_METRICS_URL="http://127.0.0.1:1", GRAFANA_CLOUD_METRICS_USER="1",
                GRAFANA_CLOUD_LOGS_URL="http://127.0.0.1:1", GRAFANA_CLOUD_LOGS_USER="1")


class Collector:
    """The Claude enrichment config running in a real collector, fed over OTLP and read back from files."""

    def __init__(self, directory, process, port, log):
        self.directory = directory
        self.process = process
        self.port = port
        self.log_file = log

    @staticmethod
    def setup(configs=("otelcol-claude.yaml",), harness_for=None, env=None):
        """Runs the configs, then a harness config that points their pipelines at files in a fresh directory."""
        directory = tempfile.TemporaryDirectory()
        port = free_port()
        harness = Path(directory.name) / "harness.yaml"
        harness.write_text(json.dumps((harness_for or enrichment_harness)(directory.name, port)))
        log = open(Path(directory.name) / "collector.log", "w")
        arguments = [arg for config in configs for arg in ("--config", Path(config).resolve())]
        process = subprocess.Popen([COLLECTOR.resolve(), *arguments, "--config", harness], cwd=directory.name,
                                   env=env, stdout=log, stderr=log)
        collector = Collector(directory, process, port, log)
        try:
            collector.wait_until_listening()
        except Exception:
            collector.teardown()
            raise
        return collector

    def wait_until_listening(self):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError("collector exited:\n" + self.log())
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        raise TimeoutError("collector never listened:\n" + self.log())

    def log(self):
        return (Path(self.directory.name) / "collector.log").read_text()

    def teardown(self):
        self.process.terminate()
        self.process.wait(timeout=10)
        self.log_file.close()
        self.directory.cleanup()

    def send(self, *records):
        body = {"resourceLogs": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "claude-code"}}]},
            "scopeLogs": [{"logRecords": [{
                "timeUnixNano": str(time.time_ns()),
                "body": {"stringValue": "claude_code." + attributes["event.name"]},
                "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attributes.items()],
            } for attributes in records]}],
        }]}
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/v1/logs", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        urllib.request.urlopen(request, timeout=10).close()

    def logged(self, key, value):
        """The attributes of the log record whose attribute key holds value, once the collector writes it."""
        for line in self.lines("logs.jsonl"):
            for resource in json.loads(line).get("resourceLogs", []):
                for scope in resource["scopeLogs"]:
                    for record in scope["logRecords"]:
                        attributes = flat(record["attributes"])
                        if attributes.get(key) == value:
                            return attributes
        return None

    def metric_points(self, name, key, value):
        """The data points of metric name whose attribute key holds value."""
        points = []
        for line in self.lines("metrics.jsonl"):
            for resource in json.loads(line).get("resourceMetrics", []):
                for scope in resource["scopeMetrics"]:
                    for metric in scope["metrics"]:
                        if metric["name"] != name:
                            continue
                        kind = next(k for k in ("gauge", "sum") if k in metric)
                        for point in metric[kind]["dataPoints"]:
                            attributes = flat(point["attributes"])
                            if attributes.get(key) == value:
                                number = int(point["asInt"]) if "asInt" in point else point["asDouble"]
                                points.append(dict(kind=kind, attributes=attributes, value=number))
        return points

    def lines(self, name):
        """The lines the collector finished writing, leaving out one it is still writing."""
        path = Path(self.directory.name) / name
        if not path.exists():
            return []
        text = path.read_text()
        return text[:text.rfind("\n") + 1].splitlines()

    def must_log(self, attributes):
        """Sends one record tagged with a fresh request id and returns it as the collector wrote it."""
        request_id = str(uuid.uuid4())
        self.send(dict(attributes, request_id=request_id))
        return self.eventually(lambda: self.logged("request_id", request_id))

    def eventually(self, read):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            found = read()
            if found:
                return found
            time.sleep(0.05)
        raise TimeoutError("collector wrote nothing matching:\n" + self.log())


def api_request(**attributes):
    return {"event.name": "api_request", "model": "claude-opus-5-5", "speed": "normal",
            "query_source": "sdk", "input_tokens": "0", "cache_read_tokens": "0",
            "cache_creation_tokens": "0", "output_tokens": "0", "cost_usd": "0",
            "prompt.id": str(uuid.uuid4()), "session.id": str(uuid.uuid4()), **attributes}


@unittest.skipUnless(COLLECTOR.exists(), "build .#otelcol-contrib to run the collector tests")
class ClaudeEnrichmentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.collector = Collector.setup()

    @classmethod
    def tearDownClass(cls):
        cls.collector.teardown()

    def test_api_request_names_the_activity_that_made_it(self):
        cases = [
            ("sdk", {}, "Main conversation"),
            ("repl_main_thread:outputStyle", {}, "Main conversation"),
            ("compact", {}, "Compaction"),
            ("agent:Explore", {}, "Subagent"),
            ("sdk", {"agent.name": "reviewer"}, "Subagent"),
            ("auxiliary", {}, "Auxiliary"),
            ("generate_session_title", {}, "Auxiliary"),
            ("web_search_tool", {}, "Web search"),
            ("web_fetch_apply", {}, "Web fetch"),
            ("plugin_model_complete", {}, "Plugin model calls"),
            ("hook_prompt", {}, "hook_prompt"),
        ]
        for source, extra, activity in cases:
            with self.subTest(source=source, extra=extra):
                logged = self.collector.must_log(api_request(query_source=source, **extra))

                self.assertEqual(logged["activity"], activity)

    def test_api_request_names_the_subagent_from_its_query_source(self):
        logged = self.collector.must_log(api_request(query_source="agent:Explore"))

        self.assertEqual(logged["agent"], "Explore")

    def test_api_request_carries_the_model_name_without_vendor_or_date(self):
        logged = self.collector.must_log(api_request(model="claude-haiku-4-5-20251001"))

        self.assertEqual(logged["model_name"], "haiku-4-5")

    def test_api_request_carries_its_context_size(self):
        logged = self.collector.must_log(api_request(
            input_tokens="3", cache_read_tokens="1000", cache_creation_tokens="200"))

        self.assertEqual(logged["context_tokens"], 1203)

    def test_api_request_names_its_repository(self):
        logged = self.collector.must_log(api_request(**{"vcs.repository.name": "sysmon"}))

        self.assertEqual(logged["repo"], "sysmon")

    def test_api_request_without_a_repository_names_none(self):
        logged = self.collector.must_log(api_request())

        self.assertEqual(logged["repo"], "(no repo)")

    def test_api_request_splits_its_cost_by_the_schema_prices(self):
        prices = schema_prices()
        self.assertIn("claude-opus-5-5", prices, "schema.sql's price rows no longer parse")
        for model, price in prices.items():
            with self.subTest(model=model):
                logged = self.collector.must_log(api_request(
                    model=model, input_tokens="1000000", cache_read_tokens="1000000",
                    cache_creation_tokens="1000000", output_tokens="1000000",
                    cost_usd=str(price["input"] + price["cache_read"] + price["output"]
                                 + price["cache_write"] + 1)))

                self.assertEqual(
                    [round(logged[k], 9) for k in ("input_cost", "cache_read_cost", "output_cost",
                                                    "cache_write_cost", "other_cost")],
                    [price["input"], price["cache_read"], price["output"], price["cache_write"], 1.0])

    def test_api_request_cache_write_cost_never_exceeds_what_remains_of_the_cost(self):
        logged = self.collector.must_log(api_request(
            input_tokens="1000000", cache_creation_tokens="1000000", cost_usd="6"))

        self.assertEqual([logged["cache_write_cost"], logged["other_cost"]], [2.0, 0.0])

    def test_api_request_at_an_unpriced_speed_counts_its_cost_as_other(self):
        logged = self.collector.must_log(api_request(speed="fast", input_tokens="1000000", cost_usd="12"))

        self.assertEqual(
            [logged[k] for k in ("input_cost", "cache_read_cost", "output_cost", "cache_write_cost", "other_cost")],
            [0.0, 0.0, 0.0, 0.0, 12.0])

    def test_user_prompt_names_what_started_the_turn(self):
        cases = [
            ({"prompt": "fix the build"}, "Typed prompt"),
            ({"prompt": "/build", "command_name": "build"}, "/build"),
            ({"prompt": "<task-notification>done"}, "Background task finished"),
            ({"prompt": "<local-command-stdout>ok"}, "Automated message"),
            ({"prompt": "<system-reminder>note"}, "Automated message"),
            ({"prompt": "<REDACTED>"}, "Hidden by Claude Code"),
        ]
        for attributes, origin in cases:
            with self.subTest(attributes=attributes):
                logged = self.collector.must_log({"event.name": "user_prompt", **attributes})

                self.assertEqual(logged["origin"], origin)

    def test_tool_result_names_its_mcp_server(self):
        logged = self.collector.must_log({"event.name": "tool_result", "tool_name": "mcp_tool",
                                          "tool_parameters": '{"mcp_server_name":"t3-code","mcp_tool_name":"x"}'})

        self.assertEqual(logged["mcp_server"], "t3-code")

    def test_tool_result_names_the_rule_file_or_skill_it_read(self):
        cases = [
            ('{"file_path":"/Users/me/.agents/rulebook/testing/00-index.md"}', "rulebook/testing/00-index.md"),
            ('{"file_path":"/Users/me/.agents/rulebook/engineering.md"}', "rulebook/engineering.md"),
            ('{"file_path":"/Users/me/.claude/skills/build/SKILL.md"}', "skill: build"),
        ]
        for tool_input, rule_file in cases:
            with self.subTest(tool_input=tool_input):
                logged = self.collector.must_log({"event.name": "tool_result", "tool_name": "Read",
                                                  "tool_input": tool_input})

                self.assertEqual(logged["rule_file"], rule_file)

    def test_subagent_completion_names_the_agent_and_model_its_requests_carry(self):
        logged = self.collector.must_log({"event.name": "subagent_completed", "agent_type": "reviewer",
                                          "final_model": "claude-sonnet-5[1m]"})

        self.assertEqual([logged["agent"], logged["model"]], ["reviewer", "claude-sonnet-5"])

    def test_spend_per_prompt_becomes_a_gauge_of_each_batch(self):
        prompt = str(uuid.uuid4())

        self.collector.send(api_request(**{"prompt.id": prompt, "cost_usd": "0.5"}),
                            api_request(**{"prompt.id": prompt, "cost_usd": "0.25"}))

        self.collector.eventually(lambda: self.collector.metric_points("claude.prompt.spend", "prompt.id", prompt))
        self.collector.send(api_request(**{"prompt.id": prompt, "cost_usd": "0.125"}))

        points = self.collector.eventually(
            lambda: self.collector.metric_points("claude.prompt.spend", "prompt.id", prompt)[1:] and
            self.collector.metric_points("claude.prompt.spend", "prompt.id", prompt))
        self.assertEqual([(p["kind"], p["value"]) for p in points], [("gauge", 0.75), ("gauge", 0.125)])

    def test_main_conversation_spend_per_prompt_leaves_out_other_activities(self):
        prompt = str(uuid.uuid4())

        self.collector.send(api_request(**{"prompt.id": prompt, "cost_usd": "0.5"}),
                            api_request(**{"prompt.id": prompt, "cost_usd": "0.25", "query_source": "compact"}))

        points = self.collector.eventually(
            lambda: self.collector.metric_points("claude.prompt.main_conversation_spend", "prompt.id", prompt))
        self.assertEqual([p["value"] for p in points], [0.5])

    def test_requests_per_prompt_become_a_gauge_of_each_batch(self):
        prompt = str(uuid.uuid4())

        self.collector.send(api_request(**{"prompt.id": prompt}), api_request(**{"prompt.id": prompt}))

        points = self.collector.eventually(lambda: self.collector.metric_points("claude.prompt.requests", "prompt.id", prompt))
        self.assertEqual([(p["kind"], p["value"]) for p in points], [("gauge", 2)])

    def test_spend_per_session_becomes_a_gauge_of_each_batch(self):
        session = str(uuid.uuid4())

        self.collector.send(api_request(**{"session.id": session, "cost_usd": "2"}),
                            api_request(**{"session.id": session, "cost_usd": "1"}))

        points = self.collector.eventually(lambda: self.collector.metric_points("claude.session.spend", "session.id", session))
        self.assertEqual([(p["kind"], p["value"]) for p in points], [("gauge", 3.0)])

    def test_requests_per_session_carry_their_activity(self):
        session = str(uuid.uuid4())

        self.collector.send(api_request(**{"session.id": session, "query_source": "compact"}))

        points = self.collector.eventually(lambda: self.collector.metric_points("claude.session.requests", "session.id", session))
        self.assertEqual([(p["attributes"]["activity"], p["value"]) for p in points], [("Compaction", 1)])


@unittest.skipUnless(COLLECTOR.exists(), "build .#otelcol-contrib to run the collector tests")
class CloudPipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scratch = tempfile.TemporaryDirectory()
        cls.collector = Collector.setup(("otelcol-cloud.yaml", "otelcol-claude.yaml"), cloud_harness,
                                        unreachable_cloud(cls.scratch.name))

    @classmethod
    def tearDownClass(cls):
        cls.collector.teardown()
        cls.scratch.cleanup()

    def test_the_account_identity_stays_on_this_mac(self):
        identity = {key: "x" for key in ("user.email", "user.account_uuid", "user.account_id", "user.id",
                                         "organization.id")}

        logged = self.collector.must_log(api_request(**identity))

        self.assertEqual(identity.keys() & logged.keys(), set())

    def test_tool_inputs_stay_on_this_mac_once_the_fields_they_name_are_derived(self):
        logged = self.collector.must_log({
            "event.name": "tool_result", "tool_name": "Read",
            "tool_input": '{"file_path":"/Users/me/.agents/rulebook/engineering.md"}',
            "tool_parameters": '{"bash_command":"curl -H secret"}'})

        self.assertEqual([logged["rule_file"], "tool_input" in logged, "tool_parameters" in logged],
                         ["rulebook/engineering.md", False, False])

    def test_a_codex_event_arrives_with_its_measurements(self):
        session = str(uuid.uuid4())
        send = exporter(f"http://127.0.0.1:{self.collector.port}/v1/logs")

        send([dict(Timestamp=int(time.time() * 1000), session=session, event="limit", window_minutes=300,
                   used_percent=25.5, resets_at=None)])

        logged = self.collector.eventually(lambda: self.collector.logged("session", session))
        self.assertEqual(logged, dict(session=session, event="limit", window_minutes=300, used_percent=25.5))

    def test_an_attribute_longer_than_loki_takes_is_cut(self):
        logged = self.collector.must_log({"event.name": "user_prompt", "prompt": "x" * 20000})

        self.assertEqual(len(logged["prompt"]), 16384)


if __name__ == "__main__":
    unittest.main()

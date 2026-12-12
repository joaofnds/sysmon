import importlib.util
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("cloud_dashboards", Path(__file__).parent / "grafana" / "cloud-dashboards.py")
cloud_dashboards = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cloud_dashboards)
metric_names = cloud_dashboards.metric_names


class MetricNamesTest(unittest.TestCase):
    def test_finds_the_metric_a_function_reads(self):
        self.assertEqual(metric_names("max(sysmon_process_count)"), {"sysmon_process_count"})

    def test_skips_label_matchers_and_ranges(self):
        self.assertEqual(metric_names('rate(otelcol_sent{exporter="otlp_http/logs", job=~"a|b"}[$__rate_interval])'),
                         {"otelcol_sent"})

    def test_skips_the_labels_of_a_grouping(self):
        self.assertEqual(metric_names("sum by (app, job) (rate(cpu_seconds[5m])) / on (app) group_left (name) info"),
                         {"cpu_seconds", "info"})

    def test_skips_quoted_strings(self):
        self.assertEqual(metric_names('label_replace(up, "term", "0", "", "")'), {"up"})

    def test_skips_operators_and_numbers(self):
        self.assertEqual(metric_names("(max(up) or vector(0)) == bool 0 and time() - last offset 1h > 1e6"),
                         {"up", "last"})

    def test_finds_every_metric_of_a_ratio(self):
        self.assertEqual(metric_names("sum(rate(a_sum[5m])) / sum(rate(a_count[5m]))"), {"a_sum", "a_count"})


class ActivityNamesTest(unittest.TestCase):
    # Events sent before the collector named an activity carry its raw query_source, so the
    # activity charts would list "web_search_tool" beside "Web search".
    def test_the_activity_charts_give_old_events_the_names_the_collector_gives_new_ones(self):
        root = Path(__file__).parent
        renames = re.findall(r'set\(log\.attributes\["activity"\], "([^"]+)"\) where log\.attributes\["event\.name"\] == '
                             r'"api_request" and log\.attributes\["query_source"\] == "([^"]+)"\)?$',
                             (root / "otelcol-claude.yaml").read_text(), re.MULTILINE)
        self.assertTrue(renames)
        dashboard = json.loads(subprocess.run([sys.executable, root / "grafana" / "claude-usage-cloud.py"],
                                              capture_output=True, text=True, check=True).stdout)
        panels = [p for row in dashboard["panels"] for p in [row, *row.get("panels", [])]]
        for title in ("Spend by activity", "Spend over time, by activity"):
            expr = next(p for p in panels if p["title"] == title)["targets"][0]["expr"]
            for name, source in renames:
                with self.subTest(title=title, source=source):
                    self.assertIn(f'eq .activity "{source}" }}}}{name}', expr)


if __name__ == "__main__":
    unittest.main()

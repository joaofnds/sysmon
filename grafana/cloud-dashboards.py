"""Upload the Grafana Cloud dashboards, then report each panel whose queries fail or read a metric never received."""

import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

GRAFANA = Path(__file__).parent
SECRETS = GRAFANA.parent / "secrets"
GENERATORS = [["mac-system.py", "--cloud"], ["claude-usage-cloud.py"], ["codex-usage.py", "--cloud"],
              ["sysmon-services.py", "--cloud"]]
FOLDER = {"uid": "sysmon", "title": "sysmon"}
PROMETHEUS = ("grafanacloud-prom", "grafanacloud-usage")
FAILURE_ONLY = {"otelcol_exporter_send_failed_log_records_total", "otelcol_exporter_enqueue_failed_log_records_total",
                "otelcol_exporter_send_failed_metric_points_total", "otelcol_exporter_enqueue_failed_metric_points_total"}
NOT_METRICS = {"by", "without", "on", "ignoring", "group_left", "group_right", "bool", "and", "or", "unless",
               "offset", "inf", "nan", "atan2"}


class Stack:
    def __init__(self, url, token):
        self.url = url
        self.token = token

    def call(self, method, path, body=None):
        request = urllib.request.Request(
            self.url + path, method=method, data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, error_body(error.read())
        except OSError as error:
            sys.exit(f"cloud dashboards: could not reach {self.url}: {error}")


def error_body(raw):
    try:
        return json.loads(raw or b"{}")
    except json.JSONDecodeError:
        return {"message": raw.decode(errors="replace")[:200]}


def generate(generator):
    script, *args = generator
    generated = subprocess.run([sys.executable, "-B", str(GRAFANA / script), *args],
                               stdout=subprocess.PIPE, text=True)
    if generated.returncode != 0:
        sys.exit(f"cloud dashboards: {script} failed, see its error above")
    return json.loads(generated.stdout)


def ensure_folder(stack):
    status, _ = stack.call("GET", f"/api/folders/{FOLDER['uid']}")
    if status == 404:
        status, _ = stack.call("POST", "/api/folders", FOLDER)
    if status != 200:
        sys.exit(f"cloud dashboards: could not create the {FOLDER['title']} folder: {status}")


def upload(stack, dashboard):
    status, body = stack.call("POST", "/api/dashboards/db", {
        "dashboard": {**dashboard, "id": None}, "folderUid": FOLDER["uid"], "overwrite": True,
        "message": "sysmon cloud dashboards"})
    if status != 200:
        sys.exit(f"cloud dashboards: Grafana refused {dashboard['title']}: {status} {body.get('message')}")
    return stack.url + body["url"]


def variable_values(stack, variable, time_range):
    """The values a hidden query_result variable resolves to, so its panels can be queried here."""
    expr = variable["definition"].removeprefix("query_result(").removesuffix(")")
    status, body = stack.call("POST", "/api/ds/query", {**time_range, "queries": [
        {"refId": "V", "datasource": variable["datasource"], "expr": expr, "instant": True, "range": False}]})
    if status != 200:
        sys.exit(f"cloud dashboards: could not resolve the {variable['name']} variable: {status} {body.get('message')}")

    values = []
    for frame in body["results"]["V"].get("frames", []):
        labels = frame["schema"]["fields"][-1].get("labels") or {}
        values += [value for name, value in labels.items() if name != "__name__"]
    return "(" + "|".join(values) + ")" if values else "^$"


def substitutions(stack, dashboard, time_range):
    found = {}
    for variable in dashboard.get("templating", {}).get("list", []):
        if str(variable.get("definition", "")).startswith("query_result("):
            found["${%s:regex}" % variable["name"]] = variable_values(stack, variable, time_range)
    return found


def metric_names(expr):
    expr = re.sub(r'"(?:[^"\\]|\\.)*"', '""', expr)
    expr = re.sub(r"\b(?:by|without|on|ignoring|group_left|group_right)\s*\([^)]*\)", " ", expr)
    expr = re.sub(r"\{[^}]*\}|\[[^\]]*\]", " ", expr)
    words = re.findall(r"(?<![\w$.])([a-zA-Z_:][\w:]*)(?![\w:]|\s*\()", expr)
    return set(words) - NOT_METRICS


def known_metrics(stack, datasource):
    query = urllib.parse.urlencode({"start": int(time.time()) - 14 * 86400})
    status, body = stack.call("GET", f"/api/datasources/proxy/uid/{datasource}/api/v1/label/__name__/values?{query}")
    if status != 200:
        sys.exit(f"cloud dashboards: could not list the metrics of {datasource}: {status} {body.get('message')}")
    return set(body["data"])


def unknown_metrics(dashboard, known):
    """Each panel reading a metric Grafana Cloud has not received in 14 days, which no query error reports."""
    for panel in panels(dashboard):
        unknown = set()
        for target in panel.get("targets", []):
            datasource = (target.get("datasource") or panel.get("datasource") or {}).get("uid")
            if datasource in known:
                unknown |= metric_names(target["expr"]) - known[datasource] - FAILURE_ONLY
        if unknown:
            yield panel["title"], sorted(unknown)


def panels(dashboard):
    for panel in dashboard["panels"]:
        yield panel
        yield from panel.get("panels", [])


def failures(stack, dashboard, values):
    """Each panel whose queries Grafana refuses, with its error. A panel with no data is not a failure."""
    time_range = {"from": dashboard["time"]["from"], "to": dashboard["time"]["to"]}
    text = json.dumps(dashboard)
    for name, value in values.items():
        text = text.replace(name, value)
    for panel in panels(json.loads(text)):
        targets = [{"datasource": panel.get("datasource"), "intervalMs": 60000, "maxDataPoints": 300, **target}
                   for target in panel.get("targets", [])]
        if not targets:
            continue
        status, body = stack.call("POST", "/api/ds/query", {**time_range, "queries": targets})
        errors = [f"{ref}: {result['error']}" for ref, result in body.get("results", {}).items() if result.get("error")]
        if status != 200 or errors:
            yield panel["title"], errors or [f"{status} {body.get('message')}"]


def main():
    stack = Stack((SECRETS / "grafana-cloud-stack-url").read_text().strip(),
                  (SECRETS / "grafana-cloud-sa-token").read_text().strip())
    ensure_folder(stack)
    known = {datasource: known_metrics(stack, datasource) for datasource in PROMETHEUS}

    broken = 0
    for generator in GENERATORS:
        dashboard = generate(generator)
        print(f"{dashboard['title']}: {upload(stack, dashboard)}")
        time_range = {"from": dashboard["time"]["from"], "to": dashboard["time"]["to"]}
        for title, errors in failures(stack, dashboard, substitutions(stack, dashboard, time_range)):
            broken += 1
            print(f"  {title} fails: " + "; ".join(errors), file=sys.stderr)
        for title, unknown in unknown_metrics(dashboard, known):
            broken += 1
            print(f"  {title} reads metrics Grafana Cloud never received: " + ", ".join(unknown), file=sys.stderr)

    if broken:
        sys.exit(f"cloud dashboards: {broken} panels fail their queries or read unknown metrics")


if __name__ == "__main__":
    main()

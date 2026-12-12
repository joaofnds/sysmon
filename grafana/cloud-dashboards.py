"""Upload the Grafana Cloud dashboards, then run every panel's queries and report the ones that fail."""

import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

GRAFANA = Path(__file__).parent
SECRETS = GRAFANA.parent / "secrets"
GENERATORS = [["mac-system.py", "--cloud"], ["claude-usage-cloud.py"], ["codex-usage.py", "--cloud"],
              ["sysmon-services.py", "--cloud"]]
FOLDER = {"uid": "sysmon", "title": "sysmon"}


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

    broken = 0
    for generator in GENERATORS:
        dashboard = generate(generator)
        print(f"{dashboard['title']}: {upload(stack, dashboard)}")
        time_range = {"from": dashboard["time"]["from"], "to": dashboard["time"]["to"]}
        for title, errors in failures(stack, dashboard, substitutions(stack, dashboard, time_range)):
            broken += 1
            print(f"  {title} fails: " + "; ".join(errors), file=sys.stderr)

    if broken:
        sys.exit(f"cloud dashboards: {broken} panels fail their queries")


main()

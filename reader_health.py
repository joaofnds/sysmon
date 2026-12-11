"""Operational measurements for the local Codex reader."""

import ctypes
import logging
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def process_usage():
    # Darwin sys/resource.h, rusage_info_v6. The 16-byte UUID occupies two words.
    info = (ctypes.c_uint64 * 58)()
    usage = {"cpu_seconds_total": time.process_time()}
    if ctypes.CDLL(None).proc_pid_rusage(os.getpid(), 6, ctypes.byref(info)) == 0:
        usage.update(resident_bytes=info[8], energy_joules_total=info[42] / 1e9)
    else:
        logging.warning("proc_pid_rusage failed for the Codex reader")

    return usage


def table_sizes(root="clickhouse-data/data/otel"):
    sizes = {}
    for source, table in (("Claude", "otel_logs"), ("Codex", "codex_rollouts")):
        try:
            # Follow the table symlink only. Include parts awaiting cleanup.
            output = subprocess.check_output(
                ["/usr/bin/du", "-sk", f"{root}/{table}/"],
                timeout=10, stderr=subprocess.PIPE)
            sizes[source] = int(output.partition(b"\t")[0]) * 1024
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            logging.warning("cannot measure %s table: %s", source, error)
    return sizes


def monitor_storage(health):
    def sample():
        while True:
            health.storage = table_sizes()
            time.sleep(300)

    threading.Thread(target=sample, daemon=True).start()


class ReaderHealth:
    def __init__(self):
        self.start_timestamp_seconds = time.time()
        self.last_success_timestamp_seconds = 0
        self.scan_duration_seconds = 0
        self.backlog_bytes = 0
        self.consecutive_failures = 0
        self.events_total = 0
        self.bytes_total = 0
        self.parse_errors_total = 0
        self.read_errors_total = 0
        self.insert_errors_total = 0
        self.retries_total = 0
        self.storage = {}

    def render(self):
        values = vars(self).copy()
        sizes = values.pop("storage")
        values.update(process_usage())
        lines = []
        for field, value in values.items():
            name = "codex_reader_" + field
            kind = "counter" if field.endswith("_total") else "gauge"
            lines.append(f"# TYPE {name} {kind}\n{name} {value}\n")
        lines.append("# TYPE sysmon_telemetry_storage_bytes gauge\n")
        for source, size in sizes.items():
            lines.append(f'sysmon_telemetry_storage_bytes{{source="{source}"}} {size}\n')
        return "".join(lines)


def serve(health, port=2117):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(2)
            super().setup()

        def do_GET(self):
            if self.path != "/metrics":
                self.send_error(404)
                return
            body = health.render().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as error:
        logging.error("cannot serve reader metrics on port %d: %s", port, error)
        return None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server

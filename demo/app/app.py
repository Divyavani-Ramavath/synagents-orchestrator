"""demo-app: a small, harmless container for showing the Remediation Agent
(Phase 4) and the Deployment Agent (Phase 5).

  http://localhost:8088/          a page with a "SIMULATED FAULT" button
  POST /fault/start               start REAL CPU load (a busy loop) inside THIS
                                  container only
  POST /fault/start-slow          start a SLOW fault: real CPU load that climbs
                                  in a straight line, so there is time for an
                                  early warning before the limit is reached
  POST /fault/stop                stop either of them
  GET  /metrics                   this container's own CPU use, for Prometheus
  GET  /health                    (Phase 5) {"status": "ok", "version": "v2"}:
                                  what the Deployment Agent checks
  GET  /version                   (Phase 5, v2 and later) the new endpoint that
                                  "v2" adds, so the update is visible

Phase 5: one image per version, all built from THIS file (docker-compose.yml
passes different build arguments):
  v1          the stable version
  v2          a healthy update: a new look and the /version endpoint
  v3-broken   SIMULATED FAULT, built broken ON PURPOSE (SIMULATED_FAULT=
              broken-health). The app starts and serves its page, but its
              /health really answers 503, so a deployment of it really fails
              its health checks and is rolled back. Nothing about the check is
              faked: only the bug is deliberate.

The load is real, but it cannot hurt the computer:
  * docker-compose.yml limits this container to half a CPU core (cpus: 0.5),
    64 processes and 128 MB of memory, so the busy loop is throttled by the
    kernel and the rest of the machine stays responsive;
  * the fault stops by itself after FAULT_MAX_SECONDS (default 10 minutes);
  * a restart ends it, because the busy loop is a process inside this
    container. That is exactly what the Remediation Agent's fix does.

Metrics come from the container's own cgroup, which is where the Linux kernel
counts the CPU time of everything in the container. It is the same number
cAdvisor would report, read from the inside, so no Docker socket is needed.

Phase 13: the SAME image also runs the two SIMULATED clouds ("aws-sim",
"azure-sim"): ENVIRONMENT / PROVIDER / SERVICE_NAME / SIMULATED_CLOUD say
which one it is. Their CPU readings are real measurements of their own
containers; only the cloud around them is simulated.

Phase 13: the app sends its OWN log lines to Grafana Loki (LOKI_URL), labelled
with service, environment, provider and level. Sending happens in a
background thread from a bounded queue: if Loki is slow or down, lines are
dropped (and counted), and the app carries on exactly as before. Tokens,
passwords and request headers are never logged; a request is logged as its
method, its path WITHOUT the query string, and its status.

Standard library only: no pip install, a tiny image, nothing to go wrong.
"""

import json
import math
import multiprocessing
import os
import queue
import re
import signal
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 8080
FAULT_MAX_SECONDS = int(os.getenv("FAULT_MAX_SECONDS", "600"))
# The slow fault climbs from SLOW_START_SHARE of this container's CPU limit to
# all of it over this many seconds, and then stays there.
FAULT_RAMP_SECONDS = int(os.getenv("FAULT_RAMP_SECONDS", "480"))
SLOW_START_SHARE = 0.05
# Baked into the image at build time (see the Dockerfile).
APP_VERSION = os.getenv("APP_VERSION", "dev")
BROKEN_HEALTH = os.getenv("SIMULATED_FAULT", "") == "broken-health"
STARTED = time.time()
# The colour of the version banner, so a deployment is visible at a glance.
COLOURS = {"v1": "#dbeafe", "v2": "#dcfce7", "v3-broken": "#fee2e2"}
CGROUP = Path("/sys/fs/cgroup")

_fault: dict = {"process": None, "started": None, "kind": None}
_lock = threading.Lock()

# --- Phase 13: which environment this container is, and its logs ----------------

ENVIRONMENT = os.getenv("ENVIRONMENT", "local")
PROVIDER = os.getenv("PROVIDER", "local")
SERVICE_NAME = os.getenv("SERVICE_NAME", "demo-app")
SIMULATED_CLOUD = os.getenv("SIMULATED_CLOUD", "")  # e.g. "AWS-style"; empty = real
LOKI_URL = os.getenv("LOKI_URL", "").rstrip("/")  # empty = do not send logs
SHUTDOWN_SECONDS = 3.0  # the most a docker stop/restart waits for the app's last work
LOG_MAX_CHARS = 500
LEVELS = ("debug", "info", "warning", "error")
# "Authorization: Bearer x" hides everything after it; token=x / password: x hide the value.
_AUTH = re.compile(r"(?i)\b(authorization|bearer)\b.*")
_SECRET = re.compile(r"(?i)\b(token|password|passwd|secret|api[_-]?key)\b\s*[:=]?\s*\S*")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_logs: "queue.Queue[tuple[int, str, str]]" = queue.Queue(maxsize=1000)
log_stats = {"sent": 0, "dropped": 0, "last_error": None}


def clean(text: str) -> str:
    """One safe line: no control characters, no secret-looking values, not too long."""
    text = _CONTROL.sub(" ", str(text))
    text = _AUTH.sub(lambda m: f"{m.group(1)} [REDACTED]", text)
    text = _SECRET.sub(lambda m: f"{m.group(1)}=[REDACTED]", text)
    return text if len(text) <= LOG_MAX_CHARS else text[:LOG_MAX_CHARS - 3] + "..."


def log(level: str, message: str) -> None:
    """Print a line (as before), and queue it for Loki. Never blocks, never raises."""
    level = level if level in LEVELS else "info"
    line = clean(message)
    print(f"[{level}] {line}", flush=True)
    if not LOKI_URL:
        return
    try:
        _logs.put_nowait((time.time_ns(), level, line))
    except queue.Full:
        log_stats["dropped"] += 1


def loki_body(batch: list[tuple[int, str, str]]) -> bytes:
    """The JSON body of Loki's POST /loki/api/v1/push: one stream per level."""
    streams: dict[str, list] = {}
    for ns, level, line in batch:
        streams.setdefault(level, []).append([str(ns), line])
    return json.dumps({"streams": [
        {"stream": {"service": SERVICE_NAME, "environment": ENVIRONMENT,
                    "provider": PROVIDER, "level": level},
         "values": values} for level, values in streams.items()]}).encode()


def _send(batch: list[tuple[int, str, str]], timeout: float) -> None:
    request = urllib.request.Request(f"{LOKI_URL}/loki/api/v1/push", data=loki_body(batch),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout):
        log_stats["sent"] += len(batch)


def flush_logs(timeout: float = 1.0) -> None:
    """At shutdown: one last, short try to send what is still queued (best effort)."""
    batch = []
    while True:
        try:
            batch.append(_logs.get_nowait())
        except queue.Empty:
            break
    if batch and LOKI_URL:
        try:
            _send(batch, timeout)
        except Exception:
            log_stats["dropped"] += len(batch)


def _send_logs_forever() -> None:
    while True:
        batch = [_logs.get()]
        time.sleep(1)  # gather what arrives together into one request
        while len(batch) < 200:
            try:
                batch.append(_logs.get_nowait())
            except queue.Empty:
                break
        try:
            _send(batch, timeout=2)
            log_stats["last_error"] = None
        except Exception as exc:  # Loki down or slow: drop these lines, keep going
            log_stats["dropped"] += len(batch)
            if log_stats["last_error"] is None:
                print(f"[warning] Loki unavailable, log lines are dropped: "
                      f"{type(exc).__name__}", flush=True)
            log_stats["last_error"] = type(exc).__name__
            time.sleep(5)


def _watch_own_cpu() -> None:
    """Log a warning while this container uses most of its CPU limit (a real reading)."""
    before = (time.monotonic(), cpu_usage_seconds())
    while True:
        time.sleep(15)
        now = (time.monotonic(), cpu_usage_seconds())
        if before[1] is not None and now[1] is not None and now[0] > before[0]:
            share = 100 * (now[1] - before[1]) / (now[0] - before[0]) / cpu_limit_cores()
            if share >= 80:
                log("warning", f"High CPU: {share:.0f}% of this container's limit "
                               "over the last 15 s.")
        before = now


# --- the SIMULATED fault --------------------------------------------------------


def _busy_loop(seconds: int) -> None:
    """Burn CPU until told to stop or until `seconds` have passed."""
    # A forked worker inherits the parent's SIGTERM handler (on_sigterm), which
    # would swallow the SIGTERM that stop_fault() sends with terminate(): the
    # load then kept running until FAULT_MAX_SECONDS. (Found in Phase 7.) So
    # the worker goes back to the default: SIGTERM ends it at once.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        pass


def slow_share(elapsed: float) -> float:
    """The share of the CPU limit the slow fault uses `elapsed` seconds in (0-1)."""
    climbed = min(1.0, max(0.0, elapsed / max(FAULT_RAMP_SECONDS, 1)))
    return SLOW_START_SHARE + (1.0 - SLOW_START_SHARE) * climbed


def _slow_loop(seconds: int, cores: float) -> None:
    """Burn a slowly growing share of up to one core, a tenth of a second at a time.

    In each tenth of a second the loop works for part of the time and sleeps
    for the rest. `cores` is how much of a core this process burns at the top.
    """
    signal.signal(signal.SIGTERM, signal.SIG_DFL)  # see _busy_loop
    slice_seconds = 0.1
    began = time.monotonic()
    while (now := time.monotonic()) < began + seconds:
        busy_until = now + slice_seconds * cores * slow_share(now - began)
        while time.monotonic() < busy_until:
            pass
        time.sleep(max(0.0, now + slice_seconds - time.monotonic()))


def start_fault(slow: bool = False) -> bool:
    with _lock:
        if _fault["process"] and _fault["process"].is_alive():
            return False
        if slow:
            # One process can burn one core at most, so a bigger limit needs more.
            limit = cpu_limit_cores()
            count = max(1, math.ceil(limit))
            target, args = _slow_loop, (FAULT_MAX_SECONDS, limit / count)
        else:
            # Two busy processes so the container hits its limit even if the
            # limit is raised to a full core.
            count, target, args = 2, _busy_loop, (FAULT_MAX_SECONDS,)
        procs = [multiprocessing.Process(target=target, args=args, daemon=True)
                 for _ in range(count)]
        for p in procs:
            p.start()
        _fault["process"], _fault["others"] = procs[0], procs[1:]
        _fault["started"], _fault["kind"] = time.time(), "slow" if slow else "sudden"
        log("warning", f"SIMULATED {'SLOW ' if slow else ''}FAULT started: CPU load for up to "
                       f"{FAULT_MAX_SECONDS}s"
                       + (f", climbing to the limit over {FAULT_RAMP_SECONDS}s" if slow else ""))
        return True


def stop_fault(why: str | None = None) -> bool:
    if why is None:
        why = ("because the container is stopping (docker stop or restart)"
               if _fault.get("stopping") else "by hand")
    with _lock:
        procs = [_fault.get("process"), *_fault.get("others", [])]
        alive = [p for p in procs if p and p.is_alive()]
        for p in alive:
            p.terminate()
        for p in alive:
            p.join(timeout=2)  # reap it, so no zombie process is left behind
        _fault.update(process=None, others=[], started=None, kind=None)
        if alive:
            log("info", f"SIMULATED FAULT stopped {why}")
        return bool(alive)


def fault_active() -> bool:
    p = _fault.get("process")
    return bool(p and p.is_alive())


# --- this container's own CPU, from its cgroup ----------------------------------


def cpu_usage_seconds() -> float | None:
    """Total CPU seconds used by everything in this container."""
    stat = CGROUP / "cpu.stat"  # cgroup v2 (Docker Desktop, modern Linux)
    if stat.exists():
        for line in stat.read_text().splitlines():
            key, value = line.split()
            if key == "usage_usec":
                return int(value) / 1e6
    v1 = CGROUP / "cpuacct" / "cpuacct.usage"  # cgroup v1 (older Linux)
    if v1.exists():
        return int(v1.read_text()) / 1e9
    return None


def cpu_limit_cores() -> float:
    """How many cores this container may use (cpus: in docker-compose.yml)."""
    limit = CGROUP / "cpu.max"  # e.g. "50000 100000" = 0.5 core, or "max 100000"
    if limit.exists():
        quota, period = limit.read_text().split()
        if quota != "max":
            return int(quota) / int(period)
    quota_v1, period_v1 = CGROUP / "cpu" / "cpu.cfs_quota_us", CGROUP / "cpu" / "cpu.cfs_period_us"
    if quota_v1.exists() and int(quota_v1.read_text()) > 0:
        return int(quota_v1.read_text()) / int(period_v1.read_text())
    return float(os.cpu_count() or 1)  # no limit: the whole machine


def metrics_text() -> str:
    usage = cpu_usage_seconds()
    lines = [
        "# HELP synagents_container_cpu_usage_seconds_total CPU seconds used by this container.",
        "# TYPE synagents_container_cpu_usage_seconds_total counter",
    ]
    if usage is not None:
        lines.append(f"synagents_container_cpu_usage_seconds_total {usage:.6f}")
    lines += [
        "# HELP synagents_container_cpu_limit_cores CPU cores this container may use.",
        "# TYPE synagents_container_cpu_limit_cores gauge",
        f"synagents_container_cpu_limit_cores {cpu_limit_cores():.4f}",
        "# HELP synagents_demo_app_info The version of the demo-app serving these metrics.",
        "# TYPE synagents_demo_app_info gauge",
        f'synagents_demo_app_info{{version="{APP_VERSION}"}} 1',
        "# HELP synagents_demo_fault_active 1 while the SIMULATED FAULT is running.",
        "# TYPE synagents_demo_fault_active gauge",
        f"synagents_demo_fault_active {1 if fault_active() else 0}",
        # Phase 13: when this process started, for the uptime on the Environments page.
        "# HELP synagents_demo_app_start_time_seconds Unix time this app process started.",
        "# TYPE synagents_demo_app_start_time_seconds gauge",
        f"synagents_demo_app_start_time_seconds {STARTED:.3f}",
    ]
    return "\n".join(lines) + "\n"


# --- the web page ----------------------------------------------------------------

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>demo-app (SIMULATED FAULT)</title>
<style>
 body{font-family:system-ui,sans-serif;max-width:40rem;margin:3rem auto;padding:0 1rem;color:#1f2937}
 .banner{background:#fef3c7;border:1px solid #f59e0b;padding:.75rem 1rem;border-radius:.5rem}
 button{font-size:1rem;padding:.6rem 1.2rem;margin:.5rem .5rem 0 0;border-radius:.4rem;border:0;cursor:pointer}
 .fault{background:#b91c1c;color:#fff}.stop{background:#e5e7eb}
 code{background:#f3f4f6;padding:0 .3rem}
 .version{padding:.75rem 1rem;border-radius:.5rem;margin-bottom:1rem}
</style></head><body>
<h1>demo-app</h1>
__CLOUD__<p class="version" style="background:__COLOUR__">Version <strong>__VERSION__</strong>__NOTE__</p>
<p class="banner"><strong>SIMULATED FAULT demo.</strong> The button makes REAL CPU load
inside this container only. Docker limits it to half a core, and it stops by itself
after __MAX__ seconds.</p>
<p class="banner"><strong>SIMULATED SLOW FAULT.</strong> This one climbs to the limit over
__RAMP__ seconds, like a problem that builds up. Use it to see the Predictive Agent warn
<em>before</em> the limit is reached.</p>
<p>Status: <strong id="status">...</strong></p>
<button class="fault" onclick="send('start')">SIMULATED FAULT: start CPU load</button>
<button class="fault" onclick="send('start-slow')">SIMULATED SLOW FAULT: start climbing load</button>
<button class="stop" onclick="send('stop')">Stop it by hand</button>
<p>Then watch the SynAgents dashboard: an incident opens on <code>container_cpu</code>,
the agent proposes a restart, and it waits for your approval. With the slow fault, a
<em>predicted</em> failure and its proposal appear first, before any incident.</p>
<script>
async function refresh(){const r=await fetch('/status');const s=await r.json();
 document.getElementById('status').textContent=s.fault_active
  ?'SIMULATED '+(s.fault_kind==='slow'?'SLOW ':'')+'FAULT running for '+s.fault_seconds+' s':'normal (no fault)';}
async function send(what){await fetch('/fault/'+what,{method:'POST'});refresh();}
refresh();setInterval(refresh,2000);
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: str, kind: str) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _health(self) -> None:
        """Phase 5: what the Deployment Agent's health checks read."""
        if BROKEN_HEALTH:
            # SIMULATED FAULT: v3-broken was built with this bug on purpose.
            self._send(503, json.dumps({
                "status": "failing", "version": APP_VERSION,
                "error": "SIMULATED FAULT: v3-broken was built broken on purpose "
                         "(SIMULATED_FAULT=broken-health) to show automatic rollback."}),
                "application/json")
            return
        self._send(200, json.dumps({"status": "ok", "version": APP_VERSION,
                                    "uptime_seconds": round(time.time() - STARTED),
                                    "environment": ENVIRONMENT}),
                   "application/json")

    def do_GET(self) -> None:
        if self.path == "/health":
            self._health()
        elif self.path == "/version" and APP_VERSION != "v1":
            self._send(200, json.dumps({"version": APP_VERSION}), "application/json")
        elif self.path == "/metrics":
            self._send(200, metrics_text(), "text/plain; version=0.0.4")
        elif self.path == "/status":
            started = _fault.get("started")
            self._send(200, json.dumps({
                "fault_active": fault_active(),
                "fault_kind": _fault.get("kind") if fault_active() else None,
                "fault_seconds": round(time.time() - started) if started and fault_active() else 0,
            }), "application/json")
        elif self.path == "/healthz":
            self._send(200, "ok\n", "text/plain")
        elif self.path == "/":
            note = (" &middot; SIMULATED FAULT: its /health answers 503 on purpose"
                    if BROKEN_HEALTH else (" &middot; new in v2: <code>/version</code>"
                                           if APP_VERSION != "v1" else ""))
            page = (PAGE.replace("__MAX__", str(FAULT_MAX_SECONDS))
                    .replace("__RAMP__", str(FAULT_RAMP_SECONDS))
                    .replace("__VERSION__", APP_VERSION).replace("__NOTE__", note)
                    .replace("__COLOUR__", COLOURS.get(APP_VERSION, "#f3f4f6"))
                    .replace("__CLOUD__", cloud_banner()))
            self._send(200, page, "text/html")
        else:
            self._send(404, "not found\n", "text/plain")

    def do_POST(self) -> None:
        if self.path == "/fault/start":
            self._send(200, json.dumps({"started": start_fault()}), "application/json")
        elif self.path == "/fault/start-slow":
            self._send(200, json.dumps({"started": start_fault(slow=True)}), "application/json")
        elif self.path == "/fault/stop":
            self._send(200, json.dumps({"stopped": stop_fault()}), "application/json")
        else:
            self._send(404, "not found\n", "text/plain")

    def log_request(self, code="-", size="-") -> None:
        """Phase 13: method, path WITHOUT the query string, status. Never headers."""
        path = self.path.split("?", 1)[0]
        if path.startswith(("/metrics", "/status", "/healthz", "/health")):
            return  # polled every few seconds: keep the logs readable
        status = int(code) if str(code).isdigit() else 0
        level = "error" if status >= 500 else "warning" if status >= 400 else "info"
        log(level, f"{self.command} {path} {code}")

    def log_message(self, fmt: str, *args) -> None:
        """Anything else http.server reports (bad requests): a warning, cleaned."""
        log("warning", fmt % args)


def cloud_banner() -> str:
    if not SIMULATED_CLOUD:
        return ""
    return ('<p class="banner" style="background:#ede9fe;border-color:#7c3aed">'
            f"<strong>SIMULATED {SIMULATED_CLOUD} cloud</strong> (environment "
            f"<code>{ENVIRONMENT}</code>). This is a container on THIS computer: no cloud "
            "account is used. Its CPU readings are real; only the cloud is simulated.</p>")


def on_sigterm(_signum=None, _frame=None) -> None:
    """`docker stop` (and restart) sends SIGTERM: stop the fault, then exit at once.

    Found in Phase 7: as PID 1 in its container, Python IGNORES SIGTERM unless
    it installs a handler, so every stop waited Docker's full 10-second grace
    period and ended with SIGKILL (exit code 137). That made every deployment,
    rollback and restart 10 seconds slower than it needs to be.
    """
    _fault["stopping"] = True  # so the log line says why, not "by hand"

    def finish() -> None:
        stop_fault()
        flush_logs(timeout=1.0)

    # Phase 13: the work runs in its own thread and gets at most 3 seconds.
    # The socket timeout does not cover the name lookup of "loki", and while
    # Loki is being recreated that lookup could hang; Docker would then kill
    # the app after 10 seconds (exit code 137). Lost log lines are acceptable.
    worker = threading.Thread(target=finish, daemon=True)
    worker.start()
    worker.join(timeout=SHUTDOWN_SECONDS)
    sys.exit(0)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, on_sigterm)
    if LOKI_URL:
        threading.Thread(target=_send_logs_forever, daemon=True).start()
    threading.Thread(target=_watch_own_cpu, daemon=True).start()
    log("info", f"{SERVICE_NAME} {APP_VERSION} listening on :{PORT} in {ENVIRONMENT} "
                f"(container CPU limit {cpu_limit_cores():.2f} cores)"
                + (" - SIMULATED FAULT: /health will answer 503" if BROKEN_HEALTH else ""))
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()

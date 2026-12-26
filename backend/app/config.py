"""Settings, read from environment variables so no code change is needed.

All settings live in ONE file: `.env` in the project root (copy .env.example).
Docker Compose reads the same file, so a port is changed in one place only.
Real environment variables win over the file, and every setting has a default,
so the project also runs without a .env file.
"""

import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import URL

# backend/app/config.py -> project root is two folders up from "app".
load_dotenv(Path(__file__).resolve().parents[2] / ".env")


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


# --- Ports ------------------------------------------------------------------
# BACKEND_PORT is the port on YOUR computer (used in hints and links).
BACKEND_PORT = _int("BACKEND_PORT", 8000)
# Where uvicorn listens. Outside Docker: 127.0.0.1:BACKEND_PORT, this computer
# only. Inside Docker (docker-compose.yml sets these): 0.0.0.0:8000 in the
# container, and Compose publishes it on 127.0.0.1:BACKEND_PORT.
BACKEND_HOST = os.getenv("BACKEND_HOST", "127.0.0.1")
BACKEND_LISTEN_PORT = _int("BACKEND_LISTEN_PORT", BACKEND_PORT)
PROMETHEUS_PORT = _int("PROMETHEUS_PORT", 9090)

# --- Prometheus -------------------------------------------------------------
# 127.0.0.1 is used rather than "localhost" because on Windows "localhost" may
# try IPv6 first, while the Compose port is published on IPv4.
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", f"http://127.0.0.1:{PROMETHEUS_PORT}")

# How long to wait for Prometheus before reporting a timeout.
PROMETHEUS_TIMEOUT_SECONDS = float(os.getenv("PROMETHEUS_TIMEOUT_SECONDS", "4"))

# --- PostgreSQL -------------------------------------------------------------
# The backend runs on the host, so it reaches the container through the
# published port on 127.0.0.1.
POSTGRES_USER = os.getenv("POSTGRES_USER", "synagents")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "synagents_dev_password")
POSTGRES_DB = os.getenv("POSTGRES_DB", "synagents")
POSTGRES_HOST = os.getenv("POSTGRES_HOST", "127.0.0.1")
POSTGRES_PORT = _int("POSTGRES_PORT", 5432)

# DATABASE_URL overrides the pieces above (the tests use it for SQLite).
# URL.create() escapes special characters in the password for us.
DATABASE_URL: URL | str = os.getenv("DATABASE_URL") or URL.create(
    "postgresql+psycopg",
    username=POSTGRES_USER,
    password=POSTGRES_PASSWORD,
    host=POSTGRES_HOST,
    port=POSTGRES_PORT,
    database=POSTGRES_DB,
)

# --- Orchestrator -----------------------------------------------------------
# Seconds between scheduled runs.
POLL_INTERVAL_SECONDS = _int("POLL_INTERVAL_SECONDS", 15)
# Set to false to run only when someone presses "Run orchestrator now".
SCHEDULER_ENABLED = _bool("ORCHESTRATOR_SCHEDULER_ENABLED", True)

# --- Predictive agent and its model (Phase 3) --------------------------------
# Where the trained model is saved. Relative paths are read from the backend
# folder, so the default is backend/models/predictive.joblib.
MODEL_PATH = Path(os.getenv("MODEL_PATH", "models/predictive.joblib"))
if not MODEL_PATH.is_absolute():
    MODEL_PATH = Path(__file__).resolve().parents[1] / MODEL_PATH

# The model is retrained on this schedule, and once shortly after startup.
RETRAIN_INTERVAL_HOURS = _int("RETRAIN_INTERVAL_HOURS", 6)
RETRAIN_ENABLED = _bool("RETRAIN_ENABLED", True)

# Training is refused below BOTH of these. They stop the agent from learning
# "normal" from a few minutes of data and then reporting confident nonsense.
MIN_TRAINING_MINUTES = _int("MIN_TRAINING_MINUTES", 60)
MIN_TRAINING_ROWS = _int("MIN_TRAINING_ROWS", 50)

# --- Remediation Agent (Phase 4) ---------------------------------------------
# The backend talks to Docker ONLY through the restricted socket proxy started
# by docker-compose.yml. It never opens the Docker socket itself.
DOCKER_PROXY_PORT = _int("DOCKER_PROXY_PORT", 2375)
DOCKER_PROXY_URL = os.getenv("DOCKER_PROXY_URL", f"http://127.0.0.1:{DOCKER_PROXY_PORT}")

# The rule-based playbook. A relative path is read from the backend folder.
PLAYBOOK_PATH = Path(os.getenv("PLAYBOOK_PATH", "playbooks.yml"))
if not PLAYBOOK_PATH.is_absolute():
    PLAYBOOK_PATH = Path(__file__).resolve().parents[1] / PLAYBOOK_PATH

# Phase 9: the CMDB seed. Read once per service; later edits live in the database.
SERVICES_PATH = Path(os.getenv("SERVICES_PATH", "services.yml"))
if not SERVICES_PATH.is_absolute():
    SERVICES_PATH = Path(__file__).resolve().parents[1] / SERVICES_PATH

# The ONE folder clean_temp_files may empty. A relative path is read from the
# project root. The demo-app container sees the same folder as /scratch.
DEMO_TEMP_DIR = Path(os.getenv("DEMO_TEMP_DIR", "demo/scratch"))
if not DEMO_TEMP_DIR.is_absolute():
    DEMO_TEMP_DIR = Path(__file__).resolve().parents[2] / DEMO_TEMP_DIR

# Approve/Reject need this token in the X-Approver-Token header. While it is
# empty, approvals are switched off (the API says so) and nothing disruptive runs.
APPROVER_TOKEN = os.getenv("APPROVER_TOKEN", "").strip()

# true = show what WOULD happen, change nothing. Every such row is labelled.
REMEDIATION_DRY_RUN = _bool("REMEDIATION_DRY_RUN", False)

# A proposal that nobody answers expires after this many minutes.
APPROVAL_TIMEOUT_MINUTES = _int("APPROVAL_TIMEOUT_MINUTES", 15)
# Wait this long after an action before re-reading the metric from Prometheus.
VERIFY_WAIT_SECONDS = _int("VERIFY_WAIT_SECONDS", 30)
# An action that has not finished after this many seconds is stopped and failed.
ACTION_TIMEOUT_SECONDS = _int("ACTION_TIMEOUT_SECONDS", 60)
# No new action on the same target for this long after the previous one ended.
REMEDIATION_COOLDOWN_SECONDS = _int("REMEDIATION_COOLDOWN_SECONDS", 120)
# After this many failed attempts on one incident, stop and escalate to a human.
REMEDIATION_MAX_ATTEMPTS = _int("REMEDIATION_MAX_ATTEMPTS", 2)

# --- Deployment Agent (Phase 5) ----------------------------------------------
# The demo containers are called "<COMPOSE_PROJECT_NAME>-demo-v1" and so on
# (docker-compose.yml), so two copies of the project can run side by side.
CONTAINER_PREFIX = os.getenv("COMPOSE_PROJECT_NAME", "synagents").strip() or "synagents"
# true = the backend runs in Docker (docker-compose.yml sets it) and reaches
# each version's /health by container name on the Docker network. false = it
# runs on this computer and uses the published port on 127.0.0.1.
DEMO_HEALTH_VIA_NETWORK = _bool("DEMO_HEALTH_VIA_NETWORK", False)
# Approvals reuse APPROVER_TOKEN and APPROVAL_TIMEOUT_MINUTES from Phase 4.
#
# Each demo-app version has its own container, created (stopped) by Docker
# Compose, and its own port on 127.0.0.1. v1 keeps the Phase 4 port.
DEMO_APP_PORT = _int("DEMO_APP_PORT", 8088)  # v1
DEMO_V2_PORT = _int("DEMO_V2_PORT", 8089)
DEMO_V3_PORT = _int("DEMO_V3_PORT", 8090)

# A deployment is refused while the Predictive Agent's overall risk score
# (0-100) is at or above this number.
DEPLOY_MAX_RISK = float(os.getenv("DEPLOY_MAX_RISK", "60"))
# How many /health checks IN A ROW the new version must pass, and how far apart.
DEPLOY_HEALTH_CHECKS = _int("DEPLOY_HEALTH_CHECKS", 5)
DEPLOY_HEALTH_INTERVAL_SECONDS = float(os.getenv("DEPLOY_HEALTH_INTERVAL_SECONDS", "3"))
# The whole verification (start-up, health checks, Prometheus) must finish in
# this time, or it counts as a failure and the deployment is rolled back.
DEPLOY_VERIFY_TIMEOUT_SECONDS = _int("DEPLOY_VERIFY_TIMEOUT_SECONDS", 120)

# --- Reporting Agent (Phase 6) ------------------------------------------------
# Reports show times, and cut "a day", in this time zone. The database itself
# always stores UTC. Any IANA name works: UTC, Asia/Kolkata, Europe/London ...
REPORT_TIMEZONE = os.getenv("REPORT_TIMEZONE", "UTC").strip() or "UTC"
# The daily summary of YESTERDAY is made once the local clock passes this time.
REPORT_DAILY_ENABLED = _bool("REPORT_DAILY_ENABLED", True)
REPORT_DAILY_AT = os.getenv("REPORT_DAILY_AT", "00:05").strip()
# An incident report is made automatically when an incident is resolved.
REPORT_INCIDENT_AUTO = _bool("REPORT_INCIDENT_AUTO", True)
# A predicted failure counts as "followed by a real incident" if one opens on
# the same metric within this many minutes.
REPORT_PREDICTION_WINDOW_MINUTES = _int("REPORT_PREDICTION_WINDOW_MINUTES", 60)
# Phase 14: an automatic incident report waits this long after the incident
# resolved for its fix to finish (proposed, approved or running). 20 minutes
# covers the 15-minute approval timeout plus the action and its verification.
# After that the report is made and says the fix's result is not known yet.
REPORT_FIX_WAIT_MINUTES = max(0, _int("REPORT_FIX_WAIT_MINUTES", 20))

# --- Resource advice (Phase 10) -------------------------------------------------
# ADVICE ONLY: nothing ever changes a container's limits. The collector reads
# each CMDB service's containers through the socket proxy (read-only calls).
RESOURCE_COLLECTOR_ENABLED = _bool("RESOURCE_COLLECTOR_ENABLED", True)
RESOURCE_INTERVAL_SECONDS = _int("RESOURCE_INTERVAL_SECONDS", 60)
RESOURCE_RETENTION_DAYS = _int("RESOURCE_RETENTION_DAYS", 7)
RESOURCE_MIN_HOURS = float(os.getenv("RESOURCE_MIN_HOURS", "2"))
RESOURCE_HEADROOM_PERCENT = float(os.getenv("RESOURCE_HEADROOM_PERCENT", "30"))
RESOURCE_HIGH_IMPORTANCE_HEADROOM_PERCENT = float(
    os.getenv("RESOURCE_HIGH_IMPORTANCE_HEADROOM_PERCENT", "50"))
RESOURCE_TOO_BIG_PERCENT = float(os.getenv("RESOURCE_TOO_BIG_PERCENT", "50"))
RESOURCE_MIN_CPU_CORES = float(os.getenv("RESOURCE_MIN_CPU_CORES", "0.1"))
RESOURCE_MIN_MEMORY_MB = float(os.getenv("RESOURCE_MIN_MEMORY_MB", "32"))

# --- Events and agent messages (Phase 11) --------------------------------------------
# Alertmanager calls POST /api/events/alertmanager with this secret (Authorization:
# Bearer ...). Its OWN secret: never the approver token. Empty = events are
# switched off; the 15-second schedule keeps working either way.
EVENT_WEBHOOK_SECRET = os.getenv("EVENT_WEBHOOK_SECRET", "").strip()
# Alerts arriving within this many seconds join one run; event runs are at
# least EVENT_MIN_GAP_SECONDS apart, so an alert storm cannot start many runs.
EVENT_COALESCE_SECONDS = float(os.getenv("EVENT_COALESCE_SECONDS", "1"))
EVENT_MIN_GAP_SECONDS = float(os.getenv("EVENT_MIN_GAP_SECONDS", "5"))
# agent_messages rows older than this are deleted (that table only).
AGENT_MESSAGE_RETENTION_DAYS = _int("AGENT_MESSAGE_RETENTION_DAYS", 7)

# --- A2A, read-only (Phase 11) ----------------------------------------------------------
# The Monitoring and Reporting agents answer A2A clients at /a2a/monitoring/
# and /a2a/reporting/ on the backend port (127.0.0.1 only). Every call needs
# this token (Authorization: Bearer ...). Its OWN token: never the approver
# token. Empty = A2A answers 503. The Agent Cards stay readable without it.
A2A_TOKEN = os.getenv("A2A_TOKEN", "").strip()
# The address written into the Agent Cards: how a client on this computer
# reaches the backend.
A2A_PUBLIC_URL = os.getenv("A2A_PUBLIC_URL", f"http://127.0.0.1:{BACKEND_PORT}").strip().rstrip("/")

# --- Adaptive learning (Phase 12) -------------------------------------------------------
# ADVICE AND RANKING ONLY: learning can never approve, run, skip or hide an
# action, lower a risk, change a limit or edit playbooks.yml. false = the
# playbook decides exactly as before, and no advice is shown.
LEARNING_ENABLED = _bool("LEARNING_ENABLED", True)
# Verified results an action needs in a situation before it gets a score.
LEARNING_MIN_RESULTS = max(1, _int("LEARNING_MIN_RESULTS", 5))
# "Came back": the same problem opening again this soon after a successful fix.
LEARNING_RECURRENCE_MINUTES = float(os.getenv("LEARNING_RECURRENCE_MINUTES", "10"))

# --- Phase 13: environments and central logs -------------------------------------
ENVIRONMENTS_PATH = Path(os.getenv("ENVIRONMENTS_PATH", "environments.yml"))
if not ENVIRONMENTS_PATH.is_absolute():
    ENVIRONMENTS_PATH = Path(__file__).resolve().parents[1] / ENVIRONMENTS_PATH
# Grafana Loki. Empty = no logs are read (the incident evidence says so).
LOKI_URL = os.getenv("LOKI_URL", "").strip().rstrip("/")
LOKI_TIMEOUT_SECONDS = float(os.getenv("LOKI_TIMEOUT_SECONDS", "3"))
# Log lines attached to an incident: this long before it opened, at most this many.
LOG_EVIDENCE_MINUTES = max(1, _int("LOG_EVIDENCE_MINUTES", 5))
LOG_EVIDENCE_MAX_LINES = max(1, _int("LOG_EVIDENCE_MAX_LINES", 100))
# Any log line longer than this is cut (log text is untrusted input).
LOG_LINE_MAX_CHARS = max(80, _int("LOG_LINE_MAX_CHARS", 500))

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
BACKEND_PORT = _int("BACKEND_PORT", 8000)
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

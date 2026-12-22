"""Saving and loading the trained model with joblib.

Everything needed to score a new reading is kept in one file: the fitted
scaler and IsolationForest, the exact feature column names, which metrics were
used, and the facts about the training run (version, timestamp, sample counts,
evaluation). Keeping them together means a model can never be used with the
wrong columns or shown with someone else's accuracy numbers.

The file is read back with a modified-time check, so pressing "Retrain model"
takes effect immediately without restarting the backend.
"""

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import joblib

log = logging.getLogger(__name__)

# Raised in the file so an old, incompatible file is noticed rather than used.
FORMAT_VERSION = 1


@dataclass
class TrainedModel:
    """A model loaded from disk, with the facts about how it was trained."""

    version: str
    trained_at: datetime
    scaler: Any
    forest: Any
    feature_names: list[str]
    metrics_used: tuple[str, ...]
    window: int
    poll_interval_seconds: int
    contamination: float
    training: dict[str, Any] = field(default_factory=dict)
    evaluation: dict[str, Any] | None = None
    evaluation_note: str = ""

    def info(self) -> dict[str, Any]:
        """What GET /api/model/info reports."""
        return {
            "trained": True,
            "version": self.version,
            "trained_at": self.trained_at.isoformat(),
            "feature_names": self.feature_names,
            "metrics_used": list(self.metrics_used),
            "window": self.window,
            "poll_interval_seconds": self.poll_interval_seconds,
            "contamination": self.contamination,
            "training": self.training,
            "evaluation": self.evaluation,
            "evaluation_note": self.evaluation_note,
        }


class ModelStore:
    """Reads and writes the model file. Safe to share between requests."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._cached: TrainedModel | None = None
        self._cached_mtime: float | None = None

    def exists(self) -> bool:
        return self.path.exists()

    def save(self, model: TrainedModel) -> Path:
        """Write the model, creating the folder on first use."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "format_version": FORMAT_VERSION,
            "version": model.version,
            "trained_at": model.trained_at,
            "scaler": model.scaler,
            "forest": model.forest,
            "feature_names": model.feature_names,
            "metrics_used": model.metrics_used,
            "window": model.window,
            "poll_interval_seconds": model.poll_interval_seconds,
            "contamination": model.contamination,
            "training": model.training,
            "evaluation": model.evaluation,
            "evaluation_note": model.evaluation_note,
        }
        # Write to a temporary file first, then move it into place, so a crash
        # mid-write cannot leave a half-written model that fails to load.
        temporary = self.path.with_suffix(".joblib.tmp")
        joblib.dump(payload, temporary)
        temporary.replace(self.path)
        with self._lock:
            self._cached, self._cached_mtime = None, None  # force a fresh read
        log.info("Saved model %s to %s", model.version, self.path)
        return self.path

    def load(self) -> TrainedModel | None:
        """The current model, or None if nothing has been trained yet."""
        if not self.path.exists():
            return None
        mtime = self.path.stat().st_mtime
        with self._lock:
            if self._cached is not None and self._cached_mtime == mtime:
                return self._cached
        try:
            payload = joblib.load(self.path)
            if payload.get("format_version") != FORMAT_VERSION:
                log.warning(
                    "Ignoring %s: it was written by another version of this project.", self.path
                )
                return None
            model = TrainedModel(
                version=payload["version"],
                trained_at=_as_utc(payload["trained_at"]),
                scaler=payload["scaler"],
                forest=payload["forest"],
                feature_names=payload["feature_names"],
                metrics_used=tuple(payload["metrics_used"]),
                window=payload["window"],
                poll_interval_seconds=payload["poll_interval_seconds"],
                contamination=payload["contamination"],
                training=payload.get("training", {}),
                evaluation=payload.get("evaluation"),
                evaluation_note=payload.get("evaluation_note", ""),
            )
        except Exception:
            # A corrupt file must not take the backend down: the agent simply
            # runs without anomaly detection and says so.
            log.exception("Could not read the model file %s", self.path)
            return None
        with self._lock:
            self._cached, self._cached_mtime = model, mtime
        return model

    def next_version(self) -> str:
        """v1 for the first model, then v2, v3, ... ."""
        current = self.load()
        if current is None:
            return "v1"
        try:
            return f"v{int(current.version.lstrip('v')) + 1}"
        except ValueError:
            return "v1"


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)

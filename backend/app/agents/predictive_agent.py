"""The Predictive Failure Agent (Phase 3): warns before a limit is crossed.

This replaces the Phase 2 "predict" stub. It is a real agent: it reads the
stored history from PostgreSQL, runs a trained IsolationForest over it, fits a
trend line per metric, and produces a 0-100 risk score with a reason written in
plain English.

It answers three questions on every orchestrator run:

  Is this reading unusual?      IsolationForest, trained on this machine's past
  Where is this metric headed?  a straight line through the recent readings
  How worried should we be?     one 0-100 score per metric, and overall

It works before any model has been trained. In that state it still scores
threshold proximity and trends, and every answer says plainly that anomaly
detection is unavailable - it does not quietly pretend to be a full model.

Like every agent here, `run(state)` returns changes to the shared state rather
than raising, so a failure inside the agent cannot break the orchestrator run.
"""

import logging
import statistics
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from ..limits import CONTAINER_LIMITS, LIMITS, METRIC_FIELDS
from ..ml import features, risk
from ..ml.forecast import LOOKBACK_MINUTES, fit_trend
from ..ml.model_store import ModelStore, TrainedModel
from ..ml.risk import risk_key

log = logging.getLogger(__name__)

# How much stored history to pull for each prediction: what the trend fit looks
# at, plus a minute. Anything older would be read and then ignored. (The rolling
# window needs only the last 11 readings, so it is covered too.)
HISTORY_MINUTES = LOOKBACK_MINUTES + 1

# Maps a metric name to the field the Monitoring Agent uses for the live value.
LIVE_FIELDS = dict(METRIC_FIELDS)  # cpu/memory/disk -> *_percent

LoadHistory = Callable[[int], Awaitable[list[dict[str, Any]]]]


class PredictiveAgent:
    """Scores the current reading and forecasts where each metric is heading."""

    name = "predict"
    phase = 3

    def __init__(self, store: ModelStore, load_history: LoadHistory, poll_interval_seconds: int):
        self._store = store
        self._load_history = load_history
        self._poll_interval = poll_interval_seconds

    # ------------------------------------------------------------------ node

    async def run(self, state: dict[str, Any]) -> dict[str, Any]:
        """A LangGraph node: receives the shared state, returns the changes."""
        monitoring = state.get("monitoring") or {}
        if not monitoring.get("ok"):
            # No live reading: there is nothing to score, and scoring the last
            # stored reading would present old data as a fresh prediction.
            return self._skipped(
                "Skipped: monitoring failed, so there is no current reading to score."
            )

        try:
            history = await self._load_history(HISTORY_MINUTES)
            prediction = self.predict(
                monitoring["metrics"], history, monitoring.get("containers")
            )
        except Exception as exc:
            # The run must continue even if prediction fails. Report it loudly.
            log.exception("Prediction failed")
            return self._skipped(f"Prediction failed: {type(exc).__name__}: {exc}", level="error")

        overall = prediction["overall"]
        note_level = "warning" if overall["risk"] >= risk.OPEN_AT else "info"
        return {
            "path": [self.name],
            "prediction": prediction,
            "agent_calls": [
                {
                    "agent_name": self.name,
                    "action": "scored risk",
                    "status": "completed",
                    "details": {
                        "overall_risk": overall["risk"],
                        "worst_metric": overall["worst_metric"],
                        "worst_target": overall["worst_target"],
                        "model_version": prediction["model_version"],
                        "anomaly_detection": prediction["anomaly"]["available"],
                        "reason": overall["reason"],
                    },
                }
            ],
            "notes": [
                {
                    "level": note_level,
                    "source": self.name,
                    "message": f"Risk {overall['risk']:.0f}/100. {overall['reason']}",
                    "details": {"per_metric": {risk_key(r["metric"], r["target"]): r["risk"]
                                               for r in prediction["metrics"]}},
                }
            ],
        }

    def _skipped(self, message: str, level: str = "warning") -> dict[str, Any]:
        """A run where no prediction could be made. Never invents a score."""
        return {
            "path": [self.name],
            "prediction": None,
            "agent_calls": [
                {
                    "agent_name": self.name,
                    "action": "skipped",
                    "status": "skipped",
                    "details": {"note": message},
                }
            ],
            "notes": [{"level": level, "source": self.name, "message": message}],
        }

    # ----------------------------------------------------------- the maths

    def predict(
        self, live_metrics: dict[str, Any], history: list[dict[str, Any]],
        containers: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Score the current reading against the stored history.

        `live_metrics` is the Monitoring Agent's current reading, `history` is
        the stored snapshots, oldest first, and `containers` is its list of
        measured containers, each with its own recent history. Returns
        everything the dashboard and the predictions table need.
        """
        model = self._store.load()
        anomaly = self._detect_anomaly(model, history)
        timestamps = [features.as_datetime(row["timestamp"]) for row in history]

        metric_risks = []
        for metric in features.METRICS:
            value = self._current_value(metric, live_metrics, history)
            threshold = LIMITS[metric][1] if metric in LIMITS else None
            trend = fit_trend(
                timestamps, [row.get(metric) for row in history], metric, threshold
            )
            mean, std = self._recent_mean_std(metric, history)
            metric_risks.append(risk.metric_risk(metric, value, trend, mean, std))

        metric_risks.extend(self._container_risk(c) for c in containers or [])
        overall = risk.overall_risk(metric_risks, anomaly["score"], anomaly["available"])

        return {
            "model_version": None if model is None else model.version,
            "model_trained_at": None if model is None else model.trained_at.isoformat(),
            "anomaly": anomaly,
            "metrics": metric_risks,
            "overall": overall,
            "history_points": len(history),
        }

    @staticmethod
    def _container_risk(container: dict[str, Any]) -> dict[str, Any]:
        """The risk of one container reaching its CPU limit.

        Scored from its trend and how close it is to the limit. The "unusual
        for its recent average" signal is left out on purpose: an idle container
        sits near 0%, so any ordinary bit of work would look like an alarm.
        """
        recent = container.get("recent") or []
        trend = fit_trend(
            [datetime.fromtimestamp(at, timezone.utc) for at, _ in recent],
            [value for _, value in recent],
            "container_cpu",
            CONTAINER_LIMITS["container_cpu"][1],
            lookback_minutes=risk.CONTAINER_LOOKBACK_MINUTES,
        )
        return risk.metric_risk(
            "container_cpu", container["cpu_percent"], trend, target=container["name"],
            horizon_minutes=risk.CONTAINER_HORIZON_MINUTES,
        )

    def _detect_anomaly(
        self, model: TrainedModel | None, history: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Run the IsolationForest over the newest reading, if we can."""
        if model is None:
            return {
                "available": False,
                "is_anomaly": None,
                "score": 0.0,
                "decision_value": None,
                "reason": (
                    "No model has been trained yet, so anomaly detection is not running. "
                    "Risk is scored from thresholds and trends only."
                ),
            }

        # Only the last window matters for the newest row, plus the reading before it.
        row = features.latest_feature_row(
            history[-(features.WINDOW + 1):], model.metrics_used, model.poll_interval_seconds
        )
        if row is None:
            return {
                "available": False,
                "is_anomaly": None,
                "score": 0.0,
                "decision_value": None,
                "reason": (
                    "The newest reading could not be turned into a complete set of features "
                    f"(the model needs {model.window} readings in a row without gaps or "
                    "missing values), so anomaly detection was skipped this run."
                ),
            }

        scaled = model.scaler.transform(row.reshape(1, -1))
        # Negative = outlier. This is the same test forest.predict() makes, without
        # sending the reading through all 200 trees a second time.
        decision_value = float(model.forest.decision_function(scaled)[0])
        is_anomaly = decision_value < 0
        score = risk.anomaly_score(is_anomaly, decision_value)
        return {
            "available": True,
            "is_anomaly": is_anomaly,
            "score": round(score, 1),
            "decision_value": round(decision_value, 4),
            "reason": (
                "This combination of readings is unusual for this machine."
                if is_anomaly
                else "This combination of readings looks normal for this machine."
            ),
        }

    @staticmethod
    def _current_value(
        metric: str, live_metrics: dict[str, Any], history: list[dict[str, Any]]
    ) -> float | None:
        """The live reading for a metric, falling back to the newest stored row.

        CPU, memory and disk come straight from the live reading. Network and
        load are stored in a combined form (received + sent) that the live
        reading does not contain, so for those the newest stored row is used.
        """
        if metric in LIVE_FIELDS:
            return live_metrics.get(LIVE_FIELDS[metric])
        if metric == "network":
            received = live_metrics.get("network_receive_bytes_per_second")
            sent = live_metrics.get("network_transmit_bytes_per_second")
            return None if received is None or sent is None else received + sent
        if metric == "load":
            return live_metrics.get("load_1m")
        return history[-1].get(metric) if history else None

    @staticmethod
    def _recent_mean_std(
        metric: str, history: list[dict[str, Any]]
    ) -> tuple[float | None, float | None]:
        """Average and spread of the last WINDOW stored readings of one metric.

        Returns (None, None) when there are not enough readings, so the
        deviation part of the score is left out rather than guessed.
        """
        values = [
            row.get(metric) for row in history[-features.WINDOW :] if row.get(metric) is not None
        ]
        if len(values) < features.WINDOW:
            return None, None
        return statistics.fmean(values), statistics.stdev(values)

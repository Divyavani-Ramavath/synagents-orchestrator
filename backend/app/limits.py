"""The alert limits, in one place.

Both the orchestrator's rules (Phase 2) and the Predictive Failure Agent
(Phase 3) need these numbers. They live in their own module so that neither
has to import the other, which would be a circular import.

If you change a limit, change it in these places too, which are read by other
programs and cannot import this file:
  monitoring/prometheus/alerts.yml   the Prometheus alert rules
  frontend/src/thresholds.js         the limit lines drawn on the dashboard
"""

# metric -> (warning limit, critical limit), in percent.
# The critical limits equal the Prometheus alert rules. Prometheus waits 2-5
# minutes before alerting; the orchestrator reacts on the first reading,
# because it re-checks every few seconds.
LIMITS: dict[str, tuple[float, float]] = {
    "cpu": (70.0, 85.0),
    "memory": (80.0, 90.0),
    "disk": (80.0, 90.0),
}

# Names used by the Monitoring Agent for the same metrics.
METRIC_FIELDS = {"cpu": "cpu_percent", "memory": "memory_percent", "disk": "disk_percent"}

# Phase 4: per-container limits, in percent of the CONTAINER'S OWN CPU limit
# (100% = the container uses all the CPU it is allowed, e.g. 0.5 of a core).
# Only containers that export the synagents_container_* metrics are measured;
# today that is the demo-app. The matching alert is in alerts.yml.
CONTAINER_LIMITS: dict[str, tuple[float, float]] = {
    "container_cpu": (70.0, 85.0),
}

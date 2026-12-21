"""Shapes of the data the agent returns.

None (null in JSON) always means "no reading". It is never replaced by 0.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class ServiceStatus(BaseModel):
    status: Literal["up", "down", "unknown"]
    message: str
    hint: str | None = None


class HealthReport(BaseModel):
    status: Literal["ok", "degraded"]
    checked_at: datetime
    backend: ServiceStatus
    prometheus: ServiceStatus
    node_exporter: ServiceStatus


class Host(BaseModel):
    """The machine the numbers describe, as reported by its own kernel."""

    name: str
    system: str
    kernel: str


class CurrentMetrics(BaseModel):
    collected_at: datetime
    host: Host | None
    cpu_percent: float | None
    memory_percent: float | None
    memory_used_bytes: float | None
    memory_total_bytes: float | None
    disk_percent: float | None
    disk_used_bytes: float | None
    disk_total_bytes: float | None
    network_receive_bytes_per_second: float | None
    network_transmit_bytes_per_second: float | None
    uptime_seconds: float | None
    load_1m: float | None
    missing: list[str]  # names of the metrics that had no reading


class HistoryPoint(BaseModel):
    timestamp: int  # Unix time in seconds
    cpu_percent: float | None
    memory_percent: float | None
    disk_percent: float | None
    network_receive_bytes_per_second: float | None
    network_transmit_bytes_per_second: float | None


class MetricsHistory(BaseModel):
    range: str
    step_seconds: int
    points: list[HistoryPoint]

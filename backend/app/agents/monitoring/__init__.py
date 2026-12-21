"""Monitoring Agent: reads real system metrics from Prometheus.

This package does not import FastAPI, so it can be used by the web API today
and by a LangGraph orchestrator in a later phase.
"""

from .agent import MonitoringAgent
from .errors import MonitoringError
from .prometheus_client import PrometheusClient

__all__ = ["MonitoringAgent", "MonitoringError", "PrometheusClient"]

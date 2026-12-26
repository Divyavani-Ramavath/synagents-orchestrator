"""Phase 11: two agents speak the real A2A protocol, read-only.

Protocol: A2A specification v1.0.0 (a2a-protocol.org), through the official
Python SDK a2a-sdk 1.4.1 (JSON-RPC binding, no streaming).

    GET  /a2a/monitoring/.well-known/agent-card.json   Agent Card (no token needed)
    POST /a2a/monitoring/                              JSON-RPC, e.g. SendMessage
    GET  /a2a/reporting/.well-known/agent-card.json
    POST /a2a/reporting/

Each agent offers exactly ONE skill, and it only reads:

    Monitoring Agent   current-health           Prometheus / node-exporter status
                                                and the live CPU, memory and disk
    Reporting Agent    latest-incident-report   the newest incident report

There is no remediation, deployment or approval skill, and no code path from
here to one: the executors below can only call health(), current() and the
report list. A message asking to restart, fix or approve something gets a
plain "read-only" answer and changes nothing.

Who can reach it: the backend port is published on 127.0.0.1 only, the
dashboard's nginx does not forward /a2a/, and every JSON-RPC call needs
A2A_TOKEN (its own token, never the approver token) as "Authorization:
Bearer ...". With A2A_TOKEN empty, the calls answer 503.
"""

import hmac
import json
import logging
import re
from typing import Any, Awaitable, Callable

from a2a.helpers import new_text_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import (AgentCapabilities, AgentCard, AgentInterface, AgentSkill,
                       HTTPAuthSecurityScheme, SecurityRequirement, SecurityScheme, StringList)
from starlette.applications import Starlette

log = logging.getLogger(__name__)

SPEC_VERSION = "1.0"  # A2A protocol version written into the cards
CARD_PATH = "/.well-known/agent-card.json"

# Words that ask for a change. Such a request is answered, never acted on.
_CHANGE_WORDS = re.compile(
    r"\b(restart|stop|start|kill|fix|remediat\w*|deploy\w*|rollback|roll back|approve\w*|"
    r"reject\w*|delete|remove|clean|scale|run|execute|change|set)\b", re.IGNORECASE)

Answer = Callable[[str], Awaitable[str]]


def read_only_refusal(text: str, skill: str) -> str | None:
    """The answer to a request for a change, or None for an ordinary question."""
    if _CHANGE_WORDS.search(text or ""):
        return (f"This agent is read-only over A2A. Its only skill is '{skill}'; it cannot "
                "change, fix, deploy or approve anything. Nothing was done.")
    return None


class _ReadOnlyExecutor(AgentExecutor):
    """Answers every message with one read-only text reply."""

    def __init__(self, skill: str, answer: Answer):
        self.skill, self._answer = skill, answer

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        question = context.get_user_input()
        reply = read_only_refusal(question, self.skill)
        if reply is None:
            try:
                reply = await self._answer(question)
            except Exception as exc:  # a database or Prometheus outage is an answer too
                log.warning("A2A %s failed: %s", self.skill, exc)
                reply = f"Could not answer '{self.skill}': {getattr(exc, 'message', exc)}"
        await event_queue.enqueue_event(new_text_message(reply, context_id=context.context_id))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        # Every answer is immediate, so there is never a running task to cancel.
        await event_queue.enqueue_event(new_text_message(
            "Nothing to cancel: this agent answers at once.", context_id=context.context_id))


def agent_card(name: str, description: str, url: str, skill: AgentSkill) -> AgentCard:
    return AgentCard(
        name=name, description=description, version="1.0.0",
        supported_interfaces=[AgentInterface(url=url, protocol_binding="JSONRPC",
                                             protocol_version=SPEC_VERSION)],
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=["text/plain"], default_output_modes=["text/plain"],
        skills=[skill],
        security_schemes={"bearer": SecurityScheme(http_auth_security_scheme=HTTPAuthSecurityScheme(
            scheme="Bearer", description="The A2A_TOKEN from the project's .env file."))},
        security_requirements=[SecurityRequirement(schemes={"bearer": StringList()})],
    )


class BearerGuard:
    """ASGI wrapper: every call except the Agent Card needs the A2A token."""

    def __init__(self, app, get_token: Callable[[], str], get_approver_token: Callable[[], str]):
        self.app, self._token, self._approver = app, get_token, get_approver_token

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not scope["path"].endswith(CARD_PATH):
            problem = self._check(scope)
            if problem is not None:
                status, code, message = problem
                body = json.dumps({"error": {"code": code, "message": message}}).encode()
                await send({"type": "http.response.start", "status": status,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"www-authenticate", b"Bearer")]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)

    def _check(self, scope) -> tuple[int, str, str] | None:
        expected = self._token()
        if not expected:
            return 503, "a2a_disabled", "A2A is switched off: A2A_TOKEN is not set in .env."
        if expected == self._approver():
            return 503, "a2a_disabled", ("A2A is switched off: A2A_TOKEN must not be the "
                                         "approver token. Give it its own value.")
        header = dict(scope.get("headers") or []).get(b"authorization", b"").decode("latin-1")
        if not header.lower().startswith("bearer ") or not header[7:].strip():
            return 401, "missing_a2a_token", "Send the A2A token as 'Authorization: Bearer ...'."
        if not hmac.compare_digest(header[7:].strip().encode(), expected.encode()):
            return 403, "invalid_a2a_token", "The A2A token is wrong."
        return None


def _app(card: AgentCard, executor: AgentExecutor, get_token, get_approver_token):
    handler = DefaultRequestHandler(agent_executor=executor, task_store=InMemoryTaskStore(),
                                    agent_card=card)
    inner = Starlette(routes=create_agent_card_routes(card) + create_jsonrpc_routes(handler, "/"))
    return BearerGuard(inner, get_token, get_approver_token)


# ------------------------------------------------------------------ the answers


def health_text(health: Any, current: Any | None, current_error: str | None) -> str:
    """'Health: ok. Prometheus up ... CPU 12.3% ...' from real readings only."""
    parts = [f"Health: {health.status}.",
             f"Prometheus {health.prometheus.status}, node-exporter {health.node_exporter.status}."]
    if current is None:
        parts.append(f"No live readings: {current_error}")
    else:
        values = []
        for label, value in (("CPU", current.cpu_percent), ("memory", current.memory_percent),
                             ("disk", current.disk_percent)):
            values.append(f"{label} {value:.1f}%" if value is not None else f"{label} not measured")
        parts.append(", ".join(values) + f" (measured {current.collected_at.isoformat()}).")
    return " ".join(parts)


def report_text(row: dict | None) -> str:
    if row is None:
        return "No incident report has been made yet."
    text = (f"Incident report #{row['id']} ({row['status']}, made {row['created_at']}"
            + (f", incident #{row['incident_id']}" if row.get("incident_id") else "")
            + f"): {row['title']}.")
    if row.get("summary"):
        text += f" {row['summary']}"
    if row.get("error"):
        text += f" Error: {row['error']}"
    return text


def build(public_url: str, get_monitoring, get_db, get_token, get_approver_token):
    """The two A2A apps, to mount at /a2a/monitoring and /a2a/reporting."""
    from .agents.monitoring import MonitoringError
    from .db import repository

    async def current_health(_question: str) -> str:
        agent = get_monitoring()
        health = await agent.health()
        try:
            current, error = await agent.current(), None
        except MonitoringError as exc:
            current, error = None, exc.message
        return health_text(health, current, error)

    async def latest_incident_report(_question: str) -> str:
        rows = await get_db().run(lambda s: repository.list_reports(s, "incident", 1))
        return report_text(rows[0] if rows else None)

    monitoring_card = agent_card(
        "SynAgents Monitoring Agent",
        "Reads the real CPU, memory and disk of this machine from Prometheus. Read-only.",
        f"{public_url}/a2a/monitoring/",
        AgentSkill(id="current-health", name="Current health",
                   description=("The health of Prometheus and node-exporter, and the live "
                                "CPU, memory and disk percentages. Changes nothing."),
                   tags=["read-only", "monitoring", "health"],
                   examples=["current health"], input_modes=["text/plain"],
                   output_modes=["text/plain"]))
    reporting_card = agent_card(
        "SynAgents Reporting Agent",
        "Reads the incident reports stored in PostgreSQL. Read-only.",
        f"{public_url}/a2a/reporting/",
        AgentSkill(id="latest-incident-report", name="Latest incident report",
                   description="The title and summary of the newest incident report. Changes nothing.",
                   tags=["read-only", "reporting", "incident"],
                   examples=["latest incident report"], input_modes=["text/plain"],
                   output_modes=["text/plain"]))
    return {
        "monitoring": _app(monitoring_card, _ReadOnlyExecutor("current-health", current_health),
                           get_token, get_approver_token),
        "reporting": _app(reporting_card,
                          _ReadOnlyExecutor("latest-incident-report", latest_incident_report),
                          get_token, get_approver_token),
        "cards": {"monitoring": monitoring_card, "reporting": reporting_card},
    }

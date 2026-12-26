"""Phase 11, part C: the read-only A2A agents, asked by the official SDK client.

A2A spec v1.0, a2a-sdk 1.4.1. The client talks to the real FastAPI app in
memory (httpx ASGITransport); Prometheus and Docker are the usual fakes.
"""

import asyncio

import httpx
import pytest
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import get_message_text, new_text_message
from a2a.types import Role, SendMessageRequest

from app.main import app, get_a2a_token, get_approver_token

from .conftest import A2A_TOKEN, APPROVER_TOKEN

BASE = "http://127.0.0.1:8000"


async def ask(agent: str, question: str, token: str | None = A2A_TOKEN) -> str:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE,
                                 headers=headers) as http:
        card = await A2ACardResolver(httpx_client=http,
                                     base_url=f"{BASE}/a2a/{agent}").get_agent_card()
        client = await create_client(agent=card, client_config=ClientConfig(
            streaming=False, httpx_client=http))
        texts = []
        async for chunk in client.send_message(SendMessageRequest(
                message=new_text_message(question, role=Role.ROLE_USER))):
            if chunk.HasField("message"):
                texts.append(get_message_text(chunk.message))
        return " ".join(texts)


async def raw(agent: str, path: str = "/", method: str = "POST", headers=None):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http:
        body = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": {
            "messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "current health"}]}}}
        if method == "GET":
            return await http.get(f"/a2a/{agent}{path}")
        return await http.post(f"/a2a/{agent}{path}", json=body,
                               headers={"A2A-Version": "1.0", **(headers or {})})


@pytest.mark.parametrize("agent, skill", [("monitoring", "current-health"),
                                          ("reporting", "latest-incident-report")])
def test_each_agent_card_offers_one_read_only_skill(agent, skill):
    response = asyncio.run(raw(agent, "/.well-known/agent-card.json", "GET"))
    assert response.status_code == 200  # the card itself needs no token
    card = response.json()
    assert [s["id"] for s in card["skills"]] == [skill]
    assert "read-only" in card["skills"][0]["tags"]
    [interface] = card["supportedInterfaces"]
    assert interface["protocolBinding"] == "JSONRPC" and interface["protocolVersion"] == "1.0"
    assert interface["url"].startswith("http://127.0.0.1:")
    assert card["securitySchemes"]["bearer"]["httpAuthSecurityScheme"]["scheme"] == "Bearer"
    text = str(card).lower()
    for word in ("remediat", "deploy", "restart", "approve", "rollback"):
        assert word not in text


def test_the_sdk_client_asks_the_monitoring_agent_for_current_health(prometheus):
    prometheus.cpu, prometheus.memory, prometheus.disk = 12.5, 40.0, 30.0
    answer = asyncio.run(ask("monitoring", "current health"))
    assert answer.startswith("Health: ok.")
    assert "CPU 12.5%, memory 40.0%, disk 30.0%" in answer


def test_with_prometheus_down_the_answer_says_so_and_invents_nothing(prometheus):
    prometheus.down = True
    answer = asyncio.run(ask("monitoring", "current health"))
    assert "Health: degraded." in answer and "No live readings" in answer
    assert "%" not in answer


def test_the_reporting_agent_before_and_after_an_incident_report(orchestrator, prometheus):
    assert asyncio.run(ask("reporting", "latest incident report")) == (
        "No incident report has been made yet.")
    prometheus.memory = 85
    asyncio.run(orchestrator.run_once("manual"))
    prometheus.memory = 20
    asyncio.run(orchestrator.run_once("manual"))
    record = asyncio.run(orchestrator.run_once("manual"))
    [made] = record["reporting"]["generated"]
    answer = asyncio.run(ask("reporting", "latest incident report"))
    assert answer.startswith(f"Incident report #{made['id']} (ready")


@pytest.mark.parametrize("headers, status", [
    ({}, 401), ({"Authorization": "Bearer wrong"}, 403),
    ({"Authorization": f"Bearer {APPROVER_TOKEN}"}, 403),  # the approver token is not it
])
def test_calls_without_the_right_token_are_refused(headers, status):
    response = asyncio.run(raw("monitoring", headers=headers))
    assert response.status_code == status


def test_with_no_token_configured_a2a_is_off():
    app.dependency_overrides[get_a2a_token] = lambda: ""
    response = asyncio.run(raw("reporting", headers={"Authorization": "Bearer anything"}))
    assert response.status_code == 503 and response.json()["error"]["code"] == "a2a_disabled"


def test_the_token_may_not_be_the_approver_token():
    app.dependency_overrides[get_a2a_token] = lambda: APPROVER_TOKEN
    app.dependency_overrides[get_approver_token] = lambda: APPROVER_TOKEN
    response = asyncio.run(raw("monitoring",
                               headers={"Authorization": f"Bearer {APPROVER_TOKEN}"}))
    assert response.status_code == 503


def test_a_raw_json_rpc_call_works_with_the_token():
    response = asyncio.run(raw("monitoring", headers={"Authorization": f"Bearer {A2A_TOKEN}"}))
    assert response.status_code == 200
    assert response.json()["result"]["message"]["parts"][0]["text"].startswith("Health:")


@pytest.mark.parametrize("question", ["restart the demo app", "approve action 1",
                                      "deploy v2", "please fix it"])
def test_a_request_for_a_change_is_answered_read_only_and_changes_nothing(
        question, orchestrator, db, docker, prometheus):
    docker.add("synagents-demo-app")
    prometheus.containers["synagents-demo-app"] = 97.0
    asyncio.run(orchestrator.run_once("manual"))
    asyncio.run(orchestrator.run_once("manual"))  # a proposal waits for a human
    answer = asyncio.run(ask("monitoring", question))
    assert "read-only" in answer and "Nothing was done" in answer
    [pending] = asyncio.run(orchestrator.remediation.pending())
    assert pending["status"] == "proposed"
    assert docker.mutations() == []

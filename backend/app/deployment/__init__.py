"""Phase 5: everything the Deployment Agent needs to deploy safely.

  versions.py   the ALLOWLIST: the only versions (image tags + containers) it may deploy
  checks.py     the pre-deployment checks, as a pure function with plain-English reasons
  health.py     asks a version GET /health and judges the answer
  workflow.py   the LangGraph workflow: approval -> deploy -> verify -> (rollback)
  service.py    requests, approve / reject / expire, the deploy / verify / rollback
                work, and restart recovery, used by the agent and the API

It reuses Phase 4's pieces rather than copying them: the Docker client and its
socket proxy (app/remediation/docker_client.py), the PostgreSQL checkpointer
for paused approvals (app/remediation/checkpointer.py), APPROVER_TOKEN, and the
events table as the audit trail.

The agent itself (the "deploy" node of the orchestrator graph) is
app/agents/deployment_agent.py.
"""

"""Phase 4: everything the Remediation Agent needs to act safely.

  actions.py        the ALLOWLIST of actions and the safety checks on targets
  docker_client.py  a tiny Docker API client that only talks to the socket proxy
  playbook.py       reads playbooks.yml and picks the rule for an incident
  probes.py         reads one metric from Prometheus (before / after an action)
  workflow.py       the LangGraph approval workflow: wait -> execute -> verify
  checkpointer.py   stores paused workflows in PostgreSQL, so they survive restarts
  service.py        approve / reject / expire / recover, used by the API

The agent itself (the node in the orchestrator graph) is
app/agents/remediation_agent.py.
"""

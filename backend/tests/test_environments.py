"""Phase 13: environments ("local" REAL, "aws-sim" and "azure-sim" SIMULATED).

SIMULATED DATA: a FakePrometheus and a FakeDocker stand in for the real ones,
and every CPU number here is chosen by the test. Nothing touches the real
PostgreSQL, Prometheus or Docker.
"""

import asyncio
import re
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import config, environments
from app.agents.monitoring import queries
from app.cmdb import sla
from app.cmdb.catalog import service_for_incident
from app.db import Incident, RemediationAction
from app.deployment.service import DeployOnlyDocker, NotDeployable
from app.learning import knowledge as kn
from app.main import app
from app.resources.stats import service_of

from .conftest import APPROVER_TOKEN

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
PROM = (ROOT / "monitoring/prometheus/prometheus.yml.template").read_text(encoding="utf-8")
DEMO = "synagents-demo-v1"
AWS, AZURE = "synagents-aws-sim", "synagents-azure-sim"
client = TestClient(app)
AUTH = {"X-Approver-Token": APPROVER_TOKEN}


def scrape_configs():
    return {j["job_name"]: j for j in yaml.safe_load(
        PROM.replace("@NODE_EXPORTER_PORT@", "9100").replace("@PREFIX@", "synagents"))
        ["scrape_configs"]}


# ------------------------------------------------------------------ the file


def test_three_environments_one_real_and_two_simulated():
    envs = {e.name: e for e in environments.all_environments()}
    assert list(envs) == ["local", "aws-sim", "azure-sim"]
    assert environments.LOAD_ERROR is None
    assert (envs["local"].label, envs["aws-sim"].label, envs["azure-sim"].label) == (
        "REAL", "SIMULATED", "SIMULATED")
    assert envs["local"].host and not envs["aws-sim"].host and not envs["azure-sim"].host
    assert envs["aws-sim"].containers == (AWS,) and envs["azure-sim"].containers == (AZURE,)
    assert "SIMULATED" in envs["aws-sim"].style and "SIMULATED" in envs["azure-sim"].style


def test_the_built_in_copy_equals_the_file():
    """If environments.yml cannot be read, the same three environments are used."""
    built_in = environments.parse(environments.BUILT_IN, "synagents")
    assert built_in == environments.load(config.ENVIRONMENTS_PATH, "synagents")


@pytest.mark.parametrize("change, words", [
    (lambda e: e[1].update(host=True), "SIMULATED environment cannot own the host"),
    (lambda e: e[2].update(containers=["aws-sim"]), "listed in two environments"),
    (lambda e: e[1].pop("services"), "missing services"),
    (lambda e: e[0].update(host=False), "Exactly one environment"),
    (lambda e: e[2].update(name="local"), "used twice"),
])
def test_a_wrong_file_is_refused_with_the_reason(change, words):
    entries = [dict(e) for e in environments.BUILT_IN]
    change(entries)
    with pytest.raises(environments.EnvironmentsError) as err:
        environments.parse(entries, "synagents")
    assert words in err.value.message


def test_a_broken_file_falls_back_to_the_built_in_environments(tmp_path, monkeypatch):
    broken = tmp_path / "environments.yml"
    broken.write_text("environments: [::not yaml", encoding="utf-8")
    monkeypatch.setattr(config, "ENVIRONMENTS_PATH", broken)
    envs, error = environments._load_or_built_in()
    assert [e.name for e in envs] == ["local", "aws-sim", "azure-sim"] and "not valid YAML" in error


# ------------------------------------------------------- compose and Prometheus


@pytest.mark.parametrize("name, env, provider", [("aws-sim", "aws-sim", "aws"),
                                                 ("azure-sim", "azure-sim", "azure")])
def test_each_simulated_cloud_reuses_the_demo_image_with_the_same_limits(name, env, provider):
    cloud, demo = COMPOSE["services"][name], COMPOSE["services"]["demo-v1"]
    assert cloud["image"] == demo["image"] and cloud["pull_policy"] == "never"
    assert "build" not in cloud
    for limit in ("cpus", "mem_limit", "pids_limit"):
        assert cloud[limit] == demo[limit]
    assert cloud["environment"]["ENVIRONMENT"] == env
    assert cloud["environment"]["PROVIDER"] == provider
    assert cloud["environment"]["SIMULATED_CLOUD"]
    assert cloud["labels"]["synagents.remediable"] == "true"  # restart after approval
    assert "synagents.deployable" not in cloud["labels"]  # never deployed
    assert cloud["labels"]["synagents.simulated"] == "true"
    assert all(p.startswith("127.0.0.1:") for p in cloud["ports"])
    assert "volumes" not in cloud  # no Docker socket, not even the scratch folder


def test_no_new_port_is_open_to_other_computers_and_every_new_image_is_pinned():
    for name, service in COMPOSE["services"].items():
        for port in service.get("ports", []):
            assert port.startswith("127.0.0.1:"), (name, port)
    assert re.fullmatch(r"grafana/loki:\d+\.\d+\.\d+", COMPOSE["services"]["loki"]["image"])
    sockets = [n for n, s in COMPOSE["services"].items()
               if any("docker.sock" in str(v) for v in s.get("volumes", []))]
    assert sockets == ["socket-proxy"]


def test_the_socket_proxy_has_no_new_permission():
    """Exactly the Phase 4/5 permissions: nothing added for Phase 13."""
    env = COMPOSE["services"]["socket-proxy"]["environment"]
    on = {k for k, v in env.items() if str(v) == "1"}
    assert on == {"CONTAINERS", "ALLOW_LOGS", "ALLOW_RESTARTS", "ALLOW_STOP", "ALLOW_START",
                  "IMAGES", "PING", "VERSION"}


def test_the_clouds_have_their_own_job_never_node_or_containers():
    jobs = scrape_configs()
    targets = {job: [t for c in j["static_configs"] for t in c["targets"]]
               for job, j in jobs.items()}
    assert targets["node"] == ["node-exporter:9100"]  # still the one host
    assert "aws-sim:8080" not in targets["containers"] + targets["node"]
    assert sorted(targets["cloud-sim"]) == ["aws-sim:8080", "azure-sim:8080"]
    labels = [c["labels"] for c in jobs["cloud-sim"]["static_configs"]]
    assert {(l["environment"], l["provider"], l["container"]) for l in labels} == {
        ("aws-sim", "aws", AWS), ("azure-sim", "azure", AZURE)}


def test_every_host_query_reads_only_job_node():
    """The host numbers average or take the maximum over job="node", so another
    machine there would mix with this one. No host query may read other jobs."""
    host = {**queries.history_queries(30), **queries.current_queries(),
            "up": queries.EXPORTER_UP, "info": queries.HOST_INFO}
    for name, promql in host.items():
        for selector in re.findall(r"node_\w+\{([^}]*)\}|up\{([^}]*)\}", promql):
            assert 'job="node"' in "".join(selector), (name, promql)


def test_the_host_numbers_do_not_change_when_the_clouds_are_added(prometheus):
    agent = prometheus.agent()
    before = asyncio.run(agent.current())
    prometheus.containers.update({AWS: 97.0, AZURE: 5.0})
    prometheus.cloud_up.update({AWS: 1, AZURE: 1})
    after = asyncio.run(agent.current())
    assert before.model_dump(exclude={"collected_at"}) == after.model_dump(exclude={"collected_at"})


# ---------------------------------------------------------- CMDB, SLA, learning


def test_each_cloud_is_its_own_service_never_the_demo_app():
    assert service_for_incident("container_cpu", AWS) == "aws-sim-app"
    assert service_for_incident("container_cpu", AZURE) == "azure-sim-app"
    assert service_for_incident("container_cpu", DEMO) == "demo-app"
    assert service_for_incident("cpu", None) == "docker-host"
    assert environments.environment_for("container_cpu", AWS) == "aws-sim"
    assert environments.environment_for("cpu", None) == "local"
    assert environments.environment_for("container_cpu", DEMO) == "local"


def test_the_sla_measures_each_cloud_from_its_own_container():
    m = sla.measurements()
    assert m["aws-sim-app"].job == "cloud-sim" and m["aws-sim-app"].containers == (AWS,)
    assert m["azure-sim-app"].containers == (AZURE,)
    assert AWS not in m["demo-app"].containers and m["demo-app"].job == "containers"


def test_the_sla_never_mixes_a_cloud_with_the_demo_app():
    counts = [({"job": "cloud-sim", "container": AWS}, {60: 12.0}),
              ({"job": "cloud-sim", "container": AZURE}, {60: 12.0})]
    sums = [({"job": "cloud-sim", "container": AWS}, {60: 12.0}),
            ({"job": "cloud-sim", "container": AZURE}, {60: 0.0})]  # azure was down
    assert sla.combine(counts, sums, (AWS,), 60) == {60: (60.0, 60.0)}
    assert sla.combine(counts, sums, (AZURE,), 60) == {60: (60.0, 0.0)}


def test_learning_keeps_each_cloud_apart_from_the_demo_app():
    key = kn.situation_key("incident", "container_cpu", "critical", AWS)
    assert key == ("incident", "container_cpu", "critical", "aws-sim-app")
    assert key != kn.situation_key("incident", "container_cpu", "critical", DEMO)


def test_resource_advice_reads_a_cloud_container_as_its_own_service():
    names = {"demo-app", "aws-sim-app", "azure-sim-app", "loki"}
    summary = {"Names": [f"/{AWS}"], "Labels": {"com.docker.compose.service": "aws-sim"}}
    assert service_of(summary, names) == "aws-sim-app"
    loki = {"Names": ["/synagents-loki-1"], "Labels": {"com.docker.compose.service": "loki"}}
    assert service_of(loki, names) == "loki"


# --------------------------------------------------------- the Deployment Agent


@pytest.mark.parametrize("container", [AWS, AZURE, "synagents-loki-1", "synagents-backend-1"])
def test_the_deployment_agent_refuses_anything_but_a_demo_version(deployment, docker, container):
    docker.add(container, labels={"synagents.deployable": "true", "synagents.version": "v1"})
    for verb in ("start", "stop", "restart"):
        with pytest.raises(NotDeployable):
            asyncio.run(getattr(deployment.docker, verb)(container))
    assert docker.mutations() == []  # nothing reached Docker


def test_the_deployment_agent_may_still_start_a_demo_version(deployment, docker):
    docker.add_demo_versions(live="v1")
    asyncio.run(deployment.docker.start("synagents-demo-v2"))
    assert docker.mutations() == [("POST", "/containers/synagents-demo-v2/start")]
    DeployOnlyDocker.check("synagents-demo-v3-broken")  # allowed: a listed version


def test_a_cloud_cannot_be_requested_as_a_version():
    reply = client.post("/api/deployments", headers=AUTH,
                        json={"version": "aws-sim", "requested_by": "test"})
    assert reply.status_code in (404, 409, 422), reply.json()


# ------------------------------------------------------- two environments at once


def rows(db, model):
    return asyncio.run(db.run(lambda s: list(s.scalars(select(model).order_by(model.id)))))


@pytest.fixture
def two_faults(docker, prometheus):
    """A SIMULATED FAULT on the local demo app AND on aws-sim, at the same time."""
    docker.add(DEMO, service="demo-v1")
    docker.add(AWS, service="aws-sim", labels={"synagents.environment": "aws-sim"})
    docker.add(AZURE, service="azure-sim", labels={"synagents.environment": "azure-sim"})
    prometheus.containers.update({DEMO: 97.0, AWS: 98.0, AZURE: 4.0})
    prometheus.cloud_up.update({AWS: 1, AZURE: 1})

    def cleared(name):
        prometheus.containers[name] = 4.0

    docker.on_restart = cleared


async def cycle(orchestrator, times=2):
    for _ in range(times):
        await orchestrator.run_once("manual")
        await orchestrator.remediation.wait_idle()


def test_incidents_in_two_environments_stay_separate(orchestrator, db, docker, two_faults):
    async def scenario():
        await cycle(orchestrator)
        pending = await orchestrator.remediation.pending()
        aws = next(p for p in pending if p["target"] == AWS)
        await orchestrator.remediation.approve(aws["id"], "alice", None)
        await orchestrator.remediation.drive(aws["id"])
        return pending, await orchestrator.remediation.load(aws["id"])

    pending, done = asyncio.run(scenario())
    incidents = {i.target: i for i in rows(db, Incident)}
    assert set(incidents) == {DEMO, AWS}  # azure-sim at 4%: no incident
    assert {p["target"] for p in pending} == {DEMO, AWS}  # one proposal each
    assert done["status"] == "succeeded"
    assert docker.mutations() == [("POST", f"/containers/{AWS}/restart")]  # only aws-sim
    statuses = {a.target: a.status for a in rows(db, RemediationAction)}
    assert statuses[DEMO] == "proposed"  # local still waits for its own person
    body = client.get("/api/incidents").json()["incidents"]
    by_target = {i["target"]: i for i in body}
    assert (by_target[AWS]["environment"], by_target[AWS]["service"]) == ("aws-sim", "aws-sim-app")
    assert by_target[AWS]["environment_simulated"] is True
    assert (by_target[DEMO]["environment"], by_target[DEMO]["service"]) == ("local", "demo-app")
    only_aws = client.get("/api/incidents?environment=aws-sim").json()["incidents"]
    assert [i["target"] for i in only_aws] == [AWS]
    actions = client.get("/api/remediation/actions").json()["actions"]
    assert {a["target"]: a["environment"] for a in actions} == {DEMO: "local", AWS: "aws-sim"}


def test_an_unknown_environment_filter_is_refused():
    reply = client.get("/api/incidents?environment=gcp-sim")
    assert reply.status_code == 422 and reply.json()["error"]["code"] == "invalid_filter"


def test_one_environment_down_does_not_hide_or_block_the_others(orchestrator, db, prometheus,
                                                                 docker, two_faults):
    """aws-sim stops answering: it shows "No data" (never 0); local still gets
    its incident and proposal; azure-sim is still shown with its own CPU."""
    prometheus.containers.pop(AWS)
    prometheus.cloud_up[AWS] = 0
    asyncio.run(cycle(orchestrator))
    assert {i.target for i in rows(db, Incident)} == {DEMO}
    pending = asyncio.run(orchestrator.remediation.pending())
    assert [p["target"] for p in pending] == [DEMO]
    cards = {c["name"]: c for c in client.get("/api/environments").json()["environments"]}
    assert cards["aws-sim"]["status"] == "down"
    assert cards["aws-sim"]["cpu_percent"] is None and cards["aws-sim"]["uptime_seconds"] is None
    assert cards["azure-sim"]["status"] == "up" and cards["azure-sim"]["cpu_percent"] == 4.0
    assert cards["local"]["status"] == "up" and cards["local"]["open_incidents"] == 1
    assert cards["aws-sim"]["label"] == "SIMULATED" and cards["local"]["label"] == "REAL"


def test_an_open_cloud_incident_stays_open_while_its_cloud_is_down(orchestrator, db, prometheus,
                                                                   two_faults):
    asyncio.run(cycle(orchestrator, 1))
    prometheus.containers.pop(AWS)
    prometheus.cloud_up[AWS] = 0
    asyncio.run(cycle(orchestrator, 1))
    aws = next(i for i in rows(db, Incident) if i.target == AWS)
    assert aws.status == "open"  # no reading is not "recovered"


def test_prometheus_down_shows_no_data_for_every_environment(prometheus):
    prometheus.down = True
    body = client.get("/api/environments").json()
    for card in body["environments"]:
        assert card["status"] == "no data" and card["cpu_percent"] is None
    assert body["errors"]


def test_the_environment_cards_say_what_they_measure(prometheus, two_faults):
    prometheus.app_uptime[AWS] = 120.0
    cards = {c["name"]: c for c in client.get("/api/environments").json()["environments"]}
    assert cards["aws-sim"]["cpu_percent"] == 98.0 and cards["aws-sim"]["uptime_seconds"] == 120.0
    assert cards["aws-sim"]["services"] == ["aws-sim-app"]
    assert cards["local"]["cpu_percent"] == 10.0  # the host's CPU, from job "node"
    assert "SIMULATED" in client.get("/api/environments").json()["note"]

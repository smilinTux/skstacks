"""`sk-estate down`: the standalone networks the roles create outside their stacks (B9) and the host ports
the edge holds until its container is gone (B10). Same fake host as the other down tests."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sk_estate_doctor_testkit as dk  # noqa: E402
from sk_estate import preflight  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch, capsys):
    return dk.install(tmp_path, monkeypatch, capsys)


def rows(obj):
    return {s["id"]: s for s in obj["steps"]}


# ------------------------------------------------------------------ B9: networks ----

def test_down_removes_the_sksso_network_only_after_its_stack_is_gone(env):
    env.world.networks = {"sksso-prod": 0, "sksec-prod": 0}
    code, obj, _ = env.main("down", "--execute")
    assert code == 0, obj
    assert env.world.networks == {}
    assert {n for _, n, _ in env.world.net_events} == {"sksso-prod", "sksec-prod"}
    assert all(action == "rm" and owner_still_deployed is False for action, _, owner_still_deployed in env.world.net_events)
    # each removal came after its own `docker stack rm`
    argv = env.world.names()
    rm_stack = argv.index(["docker", "stack", "rm", "sksso-prod"])
    rm_net = argv.index(["docker", "network", "rm", "sksso-prod"])
    assert rm_net > rm_stack
    assert rows(obj)["network.sksso-prod"]["status"] == "done"


def test_shared_cloud_networks_are_never_removed(env):
    nets = {"cloud-edge-prod": 0, "cloud-public-prod": 0, "cloud-socket-proxy-prod": 0, "cloud-door-prod": 1}
    env.world.networks = dict(nets)
    code, obj, _ = env.main("down", "--execute")
    assert code == 0, obj
    assert env.world.networks == nets
    assert not [a for a in env.world.names() if a[:3] == ["docker", "network", "rm"] and a[3].startswith("cloud-")]
    assert not env.world.net_events
    assert not [k for k in rows(obj) if k.startswith("network.")]   # no false warn while Traefik holds cloud-door
    assert obj["summary"]["warn"] == 0


def test_a_network_still_in_use_is_reported_not_a_crash(env):
    env.world.networks = {"sksso-prod": 2}
    code, obj, out = env.main("down", "--execute", json_out=False)
    assert code == 0
    assert env.world.networks == {"sksso-prod": 2}                    # left alone
    assert not env.world.net_events
    assert "network.sksso-prod" in out.out and "still in use" in out.out


def test_in_use_network_row_names_the_next_action(env):
    env.world.networks = {"sksso-prod": 1}
    code, obj, _ = env.main("down", "--execute")
    row = rows(obj)["network.sksso-prod"]
    assert code == 0 and row["status"] == "warn" and "docker network rm sksso-prod" in row["next_action"]
    assert obj["summary"]["warn"] == 1


def test_a_network_that_does_not_exist_is_fine(env):
    env.world.networks = {}
    code, obj, _ = env.main("down", "--execute")
    assert code == 0 and not [k for k in rows(obj) if k.startswith("network.")]
    assert [s["status"] for s in obj["steps"]] == ["done"] * 5


def test_a_failing_network_removal_is_reported_not_a_crash(env, monkeypatch):
    env.world.networks = {"sksso-prod": 0}
    real = env.world._dispatch

    def dispatch(a, e, i):
        if a[1:3] == ["network", "rm"]:
            return dk.Proc(1, "", "boom: daemon unhappy")
        return real(a, e, i)

    monkeypatch.setattr(env.world, "_dispatch", dispatch)
    code, obj, _ = env.main("down", "--execute")
    assert code == 0 and rows(obj)["network.sksso-prod"]["status"] == "warn"


def test_dry_run_touches_no_network(env):
    env.world.networks = {"sksso-prod": 0}
    code, _, _ = env.main("down")
    assert code == 0 and env.world.networks == {"sksso-prod": 0}
    assert not [a for a in env.world.names() if a[:2] == ["docker", "network"]]


# --------------------------------------------------------------- B10: host ports ----

def test_down_waits_until_the_edge_ports_are_free(env):
    env.world.ports_linger = 4
    code, obj, _ = env.main("down", "--execute")
    assert code == 0, obj
    assert env.world.port_hold == 0
    assert env.world.port_polls.count(80) >= 5                         # polled until free, not once
    assert set(env.world.port_polls) == set(preflight.PORTS)          # the same ports preflight checks


def test_down_waits_until_the_containers_are_gone(env):
    env.world.container_linger = 3
    code, obj, _ = env.main("down", "--execute")
    assert code == 0, obj
    assert all(v == 0 for v in env.world.ps_hold.values())


def test_down_times_out_with_a_clear_error_when_the_ports_stay_held(env):
    env.world.ports_linger = 10 ** 9
    code, obj, _ = env.main("down", "--execute")
    assert code == 1
    row = rows(obj)["down"]
    assert row["status"] == "failed" and "80, 443, 8082" in row["detail"] and "two minutes" in row["detail"]
    assert "ss -ltnp" in row["next_action"] and "down --execute" in row["next_action"]
    assert env.world.removed[-1] == "skfence-prod"


def test_down_times_out_when_containers_never_stop(env):
    env.world.container_linger = 10 ** 9
    code, obj, _ = env.main("down", "--execute")
    assert code == 1 and "the containers of skapp-hello-prod are still running" in rows(obj)["down"]["detail"]


def test_no_edge_no_port_wait(env):
    env.world.stacks.discard("skfence-prod")
    env.world.ports_linger = 10 ** 9
    env.world.port_hold = 10 ** 9   # something else holds the ports
    code, obj, _ = env.main("down", "--execute")
    assert code == 0 and env.world.port_polls == []


# ------------------------------------------------------------- review fixes ----

def test_a_network_left_by_an_earlier_down_is_cleaned_up_when_its_stack_is_absent(env):
    assert env.main("down", "--execute")[0] == 0
    env.world.networks = {"sksso-prod": 0, "sksec-prod": 0}           # poisoned by an older down
    code, obj, _ = env.main("down", "--execute")
    assert code == 0 and env.world.networks == {}
    assert rows(obj)["network.sksso-prod"]["status"] == "done"


def test_a_leftover_network_that_is_still_in_use_is_reported_when_its_stack_is_absent(env):
    assert env.main("down", "--execute")[0] == 0
    env.world.networks = {"sksso-prod": 1}
    code, obj, _ = env.main("down", "--execute")
    assert code == 0 and rows(obj)["network.sksso-prod"]["status"] == "warn" and env.world.networks == {"sksso-prod": 1}


def test_the_removal_is_retried_while_the_endpoint_lingers(env, monkeypatch):
    env.world.networks = {"sksso-prod": 0}
    real = env.world._dispatch
    tries = []

    def dispatch(a, e, i):
        if a[1:3] == ["network", "rm"]:
            tries.append(a)
            if a[3] == "sksso-prod" and len(tries) < 3:
                return dk.Proc(1, "", "Error response from daemon: network sksso-prod has active endpoints")
        return real(a, e, i)

    monkeypatch.setattr(env.world, "_dispatch", dispatch)
    code, obj, _ = env.main("down", "--execute")
    assert code == 0 and len([t for t in tries if t[3] == "sksso-prod"]) == 3 and "-f" not in tries[0] and "--force" not in tries[0]
    assert rows(obj)["network.sksso-prod"]["status"] == "done" and env.world.networks == {}


def test_the_port_wait_timeout_still_resets_the_step_state(env):
    import json as _json
    state = env.inst / ".sk-estate" / "state.json"
    env.world.ports_linger = 10 ** 9
    code, obj, _ = env.main("down", "--execute")
    assert code == 1
    st = _json.loads(state.read_text())
    assert "edge" not in st["steps"] and "gate" not in st["steps"] and "apps" not in st["steps"]


def test_a_failed_docker_ps_is_unknown_not_no_containers(env, monkeypatch):
    real = env.world._dispatch

    def dispatch(a, e, i):
        if a[1:2] == ["ps"]:
            return dk.Proc(1, "", "Cannot connect to the Docker daemon")
        return real(a, e, i)

    monkeypatch.setattr(env.world, "_dispatch", dispatch)
    code, obj, _ = env.main("down", "--execute")
    assert code == 1 and "could not confirm the containers of skapp-hello-prod stopped" in rows(obj)["down"]["detail"]


def test_a_failing_docker_stack_ls_is_an_error_not_an_empty_estate(env, monkeypatch):
    real = env.world._dispatch

    def dispatch(a, e, i):
        if a[1:3] == ["stack", "ls"]:
            return dk.Proc(1, "", "Error response from daemon: this node is not a swarm manager")
        return real(a, e, i)

    monkeypatch.setattr(env.world, "_dispatch", dispatch)
    code, obj, _ = env.main("down", "--execute")
    row = rows(obj)["down"]
    assert code == 1 and row["status"] == "failed" and "docker stack ls failed" in row["detail"]
    assert "sk-estate down --execute" in row["next_action"]
    assert env.world.removed == [] and "stacks" not in rows(obj)       # nothing was treated as absent


def test_the_in_use_warn_row_carries_the_docker_error(env):
    env.world.networks = {"sksso-prod": 1}
    code, obj, _ = env.main("down", "--execute")
    assert "active endpoints" in rows(obj)["network.sksso-prod"]["detail"]

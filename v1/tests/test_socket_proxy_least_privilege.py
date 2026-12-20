"""Each Docker socket proxy carries only the access its consumer needs.

Traefik (skfence, skfenceha) only reads Swarm state, so its proxy is read-only
(POST 0) and enables just the sections its swarm and docker providers call
(checked against the pinned Traefik, pkg/provider/docker/{pswarm,pdocker}.go):

  swarm provider  : GET /version, /services, /networks, /tasks, /nodes/{id}
  docker provider : GET /version, /events, /containers/json, /containers/{id}/json

/version and /events are on by default in the proxy image. The swarm provider
polls and never calls /events, so both proxies turn EVENTS off and list SERVICES,
TASKS, NETWORKS, NODES. skfenceha runs no docker provider by default; its proxy
turns CONTAINERS and EVENTS on only while skfenceha.WORKER_DOCKER_PROVIDER_ENABLED
or ACME_DOCKER_PROVIDER_ENABLED is true (test_skfenceha_proxy_and_backend_tls.py
covers every combination). Nothing else reaches the Traefik proxy.

The other consumers each get a proxy of their own so Traefik's proxy is never
widened for them:
  - skfenceha error-pages: no proxy at all by default; with ERROR_PAGES_DEBUG on,
    a read-only proxy of its own for the debug panel, NODES and NETWORKS only
    (test_error_pages_debug_off.py covers the knob);
  - skport (Portainer): a management UI, same flags as before, private proxy.
"""
import pathlib

import jinja2
import pytest
import yaml

V1 = pathlib.Path(__file__).resolve().parents[1]
CORE = V1 / "ansible/core"
SKPORT = V1 / "ansible/optional/skport/src/config/skport"
ENVS = ("dev", "staging", "prod")
OFF_ALWAYS = {"SECRETS", "CONFIGS", "VOLUMES", "IMAGES", "BUILD", "COMMIT", "EXEC", "AUTH"}
# Flags that are not API sections.
NOT_SECTIONS = {"API_VERSION", "POST", "LOG_LEVEL"}


def _render(path, app, env, **ctx):
    e = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True)
    out = e.from_string(path.read_text()).render(
        app=app, env=env, domain="example.test", cluster_name="render", error_pages_src_tag="src-0123456789ab", **ctx)
    return yaml.safe_load(out)


def _services(which, env, **knobs):
    if which == "skfence":
        path = CORE / "skfence/src/config/skfence/skfence.yml.j2"
        return _render(path, "skfence", env, skfence={})["services"]
    if which == "skfenceha":
        path = CORE / "skfenceha/src/config/skfenceha/skfenceha.yml.j2"
        return _render(path, "skfenceha", env, skfenceha={"ACME_ENABLED": False, **knobs})["services"]
    path = SKPORT / "skport.yml.j2"
    return _render(path, "skport", env, skport={})["services"]


def _full(which, env):
    if which == "skport":
        path = SKPORT / "skport.yml.j2"
        return _render(path, "skport", env, skport={})
    path = CORE / f"{which}/src/config/{which}/{which}.yml.j2"
    return _render(path, which, env, **{which: {"ACME_ENABLED": False}})


def _env(service):
    e = service.get("environment") or {}
    if isinstance(e, list):
        e = dict(x.split("=", 1) for x in e)
    return {k: str(v) for k, v in e.items()}


def _on(env):
    return {k for k, v in env.items() if k not in NOT_SECTIONS and v == "1"}


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("which,expected", [
    ("skfence", {"SERVICES", "TASKS", "NETWORKS", "NODES"}),
    ("skfenceha", {"SERVICES", "TASKS", "NETWORKS", "NODES"}),
])
def test_traefik_proxy_is_read_only_and_minimal(which, expected, env):
    e = _env(_services(which, env)["socket-proxy"])
    assert e.get("POST") == "0", e
    assert not (_on(e) & OFF_ALWAYS), e
    assert _on(e) == expected, e
    # the swarm provider polls and never calls /events (skfenceha: no docker provider by default)
    assert e.get("EVENTS") == "0", e


@pytest.mark.parametrize("env", ENVS)
def test_skfenceha_error_pages_has_its_own_read_only_proxy(env):
    svcs = _services("skfenceha", env, ERROR_PAGES_DEBUG="on")
    ep = svcs["error-pages"]
    # reaches a proxy that is not Traefik's
    url = _env(ep).get("SOCKET_PROXY_URL", "")
    host = url.split("//", 1)[-1].split(":", 1)[0].replace("tasks.", "")
    assert host in svcs and host != "socket-proxy", (host, list(svcs))
    proxy = svcs[host]
    e = _env(proxy)
    assert e.get("POST") == "0", e
    assert _on(e) == {"NODES", "NETWORKS"}, e
    # and only the error-pages service shares a network with it
    nets = set(proxy["networks"])
    assert len(nets) == 1
    sharing = [n for n, s in svcs.items() if nets & set(s.get("networks") or [])]
    assert sorted(sharing) == sorted([host, "error-pages"]), sharing
    # no raw Docker socket: everything goes through the proxy over HTTP
    assert not any("docker.sock" in str(v) for v in ep.get("volumes") or []), ep.get("volumes")
    # Traefik's proxy network is no longer joined by error-pages
    traefik_nets = set(svcs["socket-proxy"]["networks"])
    assert not (traefik_nets & set(ep["networks"]))


@pytest.mark.parametrize("which", ["skfence", "skfenceha"])
@pytest.mark.parametrize("env", ENVS)
def test_only_traefik_roles_join_the_traefik_proxy_network(which, env):
    svcs = _services(which, env)
    nets = set(svcs["socket-proxy"]["networks"])
    sharing = {n for n, s in svcs.items() if nets & set(s.get("networks") or [])}
    allowed = {"socket-proxy", "traefik"} if which == "skfence" else {"socket-proxy", "traefik-acme", "traefik-worker"}
    assert sharing == allowed, sharing


# What the shared proxy carried on main, and what Portainer was using through it.
OLD_FLAGS = {"CONTAINERS": "1", "SERVICES": "1", "TASKS": "1", "NODES": "1", "NETWORKS": "1",
             "CONFIGS": "1", "SECRETS": "1", "VOLUMES": "1", "SWARM": "1", "INFO": "1",
             "IMAGES": "1", "POST": "1"}


@pytest.mark.parametrize("env", ENVS)
def test_skport_proxy_keeps_main_flags_on_a_private_network(env):
    doc = _full("skport", env)
    svcs = doc["services"]
    proxy = svcs["socket-proxy"]
    e = _env(proxy)
    e.pop("API_VERSION", None)
    assert e == OLD_FLAGS
    (net,) = proxy["networks"]
    assert doc["networks"][net].get("internal") is True
    assert not doc["networks"][net].get("attachable")
    assert not doc["networks"][net].get("external")
    sharing = [n for n, s in svcs.items() if net in (s.get("networks") or [])]
    assert sorted(sharing) == ["portainer", "socket-proxy"]
    # Portainer no longer joins the framework proxy network
    assert not any(n.startswith("cloud-socket-proxy") for n in svcs["portainer"]["networks"])
    assert "cloud-socket-proxy-" + env not in doc["networks"]


@pytest.mark.parametrize("env", ENVS)
def test_portainer_is_pointed_at_its_own_proxy_with_dash_h(env):
    # Portainer reads its endpoint from -H, not DOCKER_HOST.
    svcs = _services("skport", env)
    assert svcs["portainer"]["command"] == ["-H", "tcp://socket-proxy:2375"]
    text = (SKPORT / "skport.env.j2").read_text()
    assert not any(l.startswith("DOCKER_HOST") for l in text.splitlines())


@pytest.mark.parametrize("env", ENVS)
def test_subnet_override_knobs(env):
    doc = _render(SKPORT / "skport.yml.j2", "skport", env, skport={"DOCKER_API_SUBNET": "172.16.99.0/28"})
    assert doc["networks"]["docker-api"]["ipam"]["config"][0]["subnet"] == "172.16.99.0/28"
    ha = _render(CORE / "skfenceha/src/config/skfenceha/skfenceha.yml.j2", "skfenceha", env,
                 skfenceha={"ACME_ENABLED": False, "ERROR_PAGES_DEBUG": "on",
                            "ERROR_PAGES_DOCKER_SUBNET": "172.16.99.16/28"})
    assert ha["networks"]["error-pages-docker"]["ipam"]["config"][0]["subnet"] == "172.16.99.16/28"

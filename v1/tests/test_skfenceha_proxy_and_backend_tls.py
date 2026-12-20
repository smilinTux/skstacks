"""skfenceha's Docker socket proxy follows its docker provider knobs; backend TLS is staged.

Socket proxy (the default changes):
  skfenceha runs the swarm provider only by default. The docker provider (standalone
  containers with Traefik labels) runs on the workers only with
  skfenceha.WORKER_DOCKER_PROVIDER_ENABLED and on the ACME master only with
  skfenceha.ACME_DOCKER_PROVIDER_ENABLED (both default false). The socket-proxy opens
  CONTAINERS and EVENTS only while one of the two is true, from the same test, so the
  proxy and the providers cannot drift; otherwise it carries skfence's set. With the
  worker knob on, the worker static file renders exactly as before the knob existed.

Backend TLS (no behaviour change by default):
  skfenceha.BACKEND_TLS_VERIFY skip (default) keeps the global insecureSkipVerify,
  byte-identical; verify drops it and keeps the forwarding timeouts. Both edges render
  named transports into dynamic/services.yml: backend-selfsigned and one
  backend-ca-<name> per BACKEND_TRANSPORTS entry, each with the default transport's
  forwarding timeouts. sksso.SERVER_BACKEND_TRANSPORT adds the serverstransport label;
  unset, the sksso stack is unchanged. The sksso play refuses an https backend with no
  transport when the skfenceha worker static file it can read verifies.
"""
import json
import os
import pathlib
import shutil
import subprocess

import jinja2
import pytest
import yaml

import test_error_pages_api_paths as ep

V1 = pathlib.Path(__file__).resolve().parents[1]
CORE = V1 / "ansible/core"
HA = CORE / "skfenceha/src/config/skfenceha"
FENCE = CORE / "skfence/src/config/skfence"
SKSSO = V1 / "ansible/optional/sksso"
ENVS = ("dev", "staging", "prod")
NOT_SECTIONS = {"API_VERSION", "POST", "LOG_LEVEL"}
SKFENCE_SET = {"SERVICES", "TASKS", "NETWORKS", "NODES"}
DEFAULT_TIMEOUTS = {"responseHeaderTimeout": "30s", "dialTimeout": "10s", "idleConnTimeout": "90s"}
LONG_TIMEOUTS = {"responseHeaderTimeout": "7200s", "dialTimeout": "30s", "idleConnTimeout": "1800s"}
CA = {"pve": {"ca_file": "traefik/pve-root-ca.crt", "server_name": "pve.example.com"},
      "garage": {"ca_file": "/etc/ssl/garage-ca.crt", "server_name": "s3.example.com"}}

# What the static files carried before BACKEND_TLS_VERIFY existed.
OLD_ACME_TRANSPORT = "serversTransport:\n  insecureSkipVerify: true\n  forwardingTimeouts:\n    responseHeaderTimeout: 15s\n"
OLD_WORKER_TRANSPORT = ("serversTransport:\n  insecureSkipVerify: true\n  forwardingTimeouts:\n"
                        "    responseHeaderTimeout: 30s\n    dialTimeout: 10s\n    idleConnTimeout: 90s\n")
OLD_WORKER_DOCKER = """  docker:
    # Standalone-container label discovery alongside swarm (some services
    # attach Traefik labels as plain containers, not swarm services).
    endpoint: "tcp://tasks.skfenceha-{env}_socket-proxy:2375"
    network: "cloud-socket-proxy-{env}"
    exposedByDefault: false
    watch: true
  file:
"""


def _text(path, env="prod", **ctx):
    e = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True)
    return e.from_string(path.read_text()).render(
        env=env, domain="example.test", cluster_name="render", error_pages_src_tag="src-0123456789ab", **ctx)


def ha(name, env="prod", **knobs):
    return _text(HA / name, env, app="skfenceha", skfenceha={"ACME_ENABLED": False, **knobs})


def fence(name, env="prod", **knobs):
    return _text(FENCE / name, env, app="skfence", skfence={"ACME_ENABLED": False, **knobs})


def _env(service):
    e = service.get("environment") or {}
    if isinstance(e, list):
        e = dict(x.split("=", 1) for x in e)
    return {k: str(v) for k, v in e.items()}


def _on(env):
    return {k for k, v in env.items() if k not in NOT_SECTIONS and v == "1"}


# ---------------------------------------------------------------- socket proxy

KNOB_COMBOS = [
    ({}, False),
    ({"WORKER_DOCKER_PROVIDER_ENABLED": False, "ACME_DOCKER_PROVIDER_ENABLED": False}, False),
    ({"WORKER_DOCKER_PROVIDER_ENABLED": "false", "ACME_DOCKER_PROVIDER_ENABLED": "no"}, False),
    ({"WORKER_DOCKER_PROVIDER_ENABLED": True}, True),
    ({"ACME_DOCKER_PROVIDER_ENABLED": True}, True),
    ({"WORKER_DOCKER_PROVIDER_ENABLED": True, "ACME_DOCKER_PROVIDER_ENABLED": True}, True),
    ({"WORKER_DOCKER_PROVIDER_ENABLED": "true"}, True),
]


@pytest.mark.parametrize("knobs,docker", KNOB_COMBOS, ids=[str(k) for k, _ in KNOB_COMBOS])
@pytest.mark.parametrize("env", ENVS)
def test_proxy_follows_the_docker_provider_knobs(env, knobs, docker):
    proxy = _env(yaml.safe_load(ha("skfenceha.yml.j2", env, **knobs))["services"]["socket-proxy"])
    assert proxy["POST"] == "0"
    # VERSION and PING are on by the image default: the swarm provider calls /version every poll
    assert "VERSION" not in proxy and "PING" not in proxy
    if docker:
        assert _on(proxy) == SKFENCE_SET | {"CONTAINERS", "EVENTS"}, proxy
    else:
        assert _on(proxy) == SKFENCE_SET, proxy
        assert proxy["EVENTS"] == "0" and "CONTAINERS" not in proxy, proxy


@pytest.mark.parametrize("knobs,docker", KNOB_COMBOS, ids=[str(k) for k, _ in KNOB_COMBOS])
@pytest.mark.parametrize("env", ENVS)
def test_providers_and_proxy_never_drift(env, knobs, docker):
    worker = yaml.safe_load(ha("traefik-worker.yml.j2", env, **knobs))["providers"]
    acme = yaml.safe_load(ha("traefik.yml.j2", env, **knobs))["providers"]
    assert ("docker" in worker or "docker" in acme) is docker
    assert "swarm" in worker and "swarm" in acme and "file" in worker
    proxy = _env(yaml.safe_load(ha("skfenceha.yml.j2", env, **knobs))["services"]["socket-proxy"])
    assert ("CONTAINERS" in _on(proxy)) is docker


@pytest.mark.parametrize("env", ENVS)
def test_default_proxy_matches_skfence(env):
    ha_proxy = _env(yaml.safe_load(ha("skfenceha.yml.j2", env))["services"]["socket-proxy"])
    fence_proxy = _env(yaml.safe_load(fence("skfence.yml.j2", env))["services"]["socket-proxy"])
    ha_proxy.pop("API_VERSION"), fence_proxy.pop("API_VERSION")
    assert ha_proxy == fence_proxy


@pytest.mark.parametrize("env", ENVS)
def test_worker_docker_provider_on_renders_as_before(env):
    text = ha("traefik-worker.yml.j2", env, WORKER_DOCKER_PROVIDER_ENABLED=True)
    assert OLD_WORKER_DOCKER.format(env=env) in text
    assert "docker:" not in ha("traefik-worker.yml.j2", env)


def test_proxy_comment_does_not_claim_env_is_out_of_reach():
    text = (HA / "skfenceha.yml.j2").read_text()
    assert "ContainerSpec.Env" in text and "/services/<id>/logs" in text


# ---------------------------------------------------------------- BACKEND_TLS_VERIFY

@pytest.mark.parametrize("value", [None, "skip", "SKIP", ""])
@pytest.mark.parametrize("env", ENVS)
def test_skip_is_byte_identical(env, value):
    knobs = {} if value is None else {"BACKEND_TLS_VERIFY": value}
    assert OLD_ACME_TRANSPORT in ha("traefik.yml.j2", env, **knobs)
    assert OLD_WORKER_TRANSPORT in ha("traefik-worker.yml.j2", env, **knobs)
    for name in ("traefik.yml.j2", "traefik-worker.yml.j2"):
        assert ha(name, env, **knobs) == ha(name, env), name


@pytest.mark.parametrize("timeouts", [None, LONG_TIMEOUTS], ids=["default-timeouts", "custom-timeouts"])
@pytest.mark.parametrize("env", ENVS)
def test_verify_drops_the_skip_and_keeps_the_timeouts(env, timeouts):
    knobs = {"BACKEND_TLS_VERIFY": "verify"}
    if timeouts:
        knobs["WORKER_FORWARDING_TIMEOUTS"] = timeouts
    for name, expected in (("traefik.yml.j2", {"responseHeaderTimeout": "15s"}),
                           ("traefik-worker.yml.j2", timeouts or DEFAULT_TIMEOUTS)):
        text = ha(name, env, **knobs)
        assert "insecureSkipVerify" not in text, name
        assert yaml.safe_load(text)["serversTransport"] == {"forwardingTimeouts": expected}, name


# ---------------------------------------------------------------- named transports

def _transports(role, env, **knobs):
    text = ha("services.yml.j2", env, **knobs) if role == "skfenceha" else fence("services.yml.j2", env, **knobs)
    return yaml.safe_load(text)["http"]["serversTransports"]


TIMEOUT_KNOB = {"skfenceha": "WORKER_FORWARDING_TIMEOUTS", "skfence": "FORWARDING_TIMEOUTS"}


@pytest.mark.parametrize("timeouts", [None, LONG_TIMEOUTS, {"responseHeaderTimeout": "7200s"}],
                         ids=["default", "custom", "partial"])
@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("role", ["skfence", "skfenceha"])
def test_every_named_transport_carries_the_default_timeouts(role, env, timeouts):
    knobs = {"BACKEND_TRANSPORTS": CA}
    if timeouts:
        knobs[TIMEOUT_KNOB[role]] = timeouts
    st = _transports(role, env, **knobs)
    assert set(st) == {"backend-selfsigned", "backend-ca-pve", "backend-ca-garage"}
    # the same map the static file's default transport carries
    if role == "skfenceha":
        static = yaml.safe_load(ha("traefik-worker.yml.j2", env, **knobs))["serversTransport"]["forwardingTimeouts"]
    else:
        static = yaml.safe_load(fence("traefik.yml.j2", env, **knobs))["serversTransport"]["forwardingTimeouts"]
    assert static == (timeouts or DEFAULT_TIMEOUTS)
    for name, t in st.items():
        assert t["forwardingTimeouts"] == static, name
    assert st["backend-selfsigned"]["insecureSkipVerify"] is True
    assert st["backend-ca-pve"] == {"serverName": "pve.example.com", "rootCAs": ["/etc/traefik/backend-ca/pve.pem"],
                                    "forwardingTimeouts": static}
    assert st["backend-ca-garage"]["rootCAs"] == ["/etc/traefik/backend-ca/garage.pem"]
    for name in ("backend-ca-pve", "backend-ca-garage"):
        assert "insecureSkipVerify" not in st[name]


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("role", ["skfence", "skfenceha"])
def test_default_renders_only_backend_selfsigned(role, env):
    assert set(_transports(role, env)) == {"backend-selfsigned"}


@pytest.mark.parametrize("env", ENVS)
def test_ca_files_are_mounted_read_only_only_when_declared(env):
    mount = "/var/data/config/{}-%s/backend-ca:/etc/traefik/backend-ca:ro" % env
    for knobs in ({}, {"BACKEND_TRANSPORTS": {}}):
        svcs = yaml.safe_load(ha("skfenceha.yml.j2", env, **knobs))["services"]
        assert not any("backend-ca" in str(v) for s in svcs.values() for v in s.get("volumes") or [])
        svcs = yaml.safe_load(fence("skfence.yml.j2", env, **knobs))["services"]
        assert not any("backend-ca" in str(v) for s in svcs.values() for v in s.get("volumes") or [])
    svcs = yaml.safe_load(ha("skfenceha.yml.j2", env, BACKEND_TRANSPORTS=CA))["services"]
    for name in ("traefik-acme", "traefik-worker"):
        assert mount.format("skfenceha") in svcs[name]["volumes"], name
    assert [n for n, s in svcs.items() if any("backend-ca" in str(v) for v in s.get("volumes") or [])] == [
        "traefik-acme", "traefik-worker"]
    svcs = yaml.safe_load(fence("skfence.yml.j2", env, BACKEND_TRANSPORTS=CA))["services"]
    assert mount.format("skfence") in svcs["traefik"]["volumes"]


# ---------------------------------------------------------------- sksso label

def _sksso_labels(env, **over):
    doc = yaml.safe_load(ep.render("sksso", env, **over))
    return doc["services"]["server"]["deploy"]["labels"]


@pytest.mark.parametrize("env", ENVS)
def test_sksso_default_has_no_transport_label_and_is_unchanged(env):
    base = ep.render("sksso", env, SERVER_BACKEND_SCHEME="https")
    assert "serverstransport" not in base
    assert ep.render("sksso", env, SERVER_BACKEND_SCHEME="https", SERVER_BACKEND_TRANSPORT="") == base


@pytest.mark.parametrize("value,expected", [("backend-selfsigned", "backend-selfsigned@file"),
                                            ("backend-selfsigned@file", "backend-selfsigned@file"),
                                            ("backend-ca-authentik", "backend-ca-authentik@file")])
@pytest.mark.parametrize("env", ENVS)
def test_sksso_transport_label(env, value, expected):
    svc = "sksso" if env == "prod" else f"sksso-{env}"
    labels = _sksso_labels(env, SERVER_BACKEND_SCHEME="https", SERVER_BACKEND_TRANSPORT=value)
    assert f"traefik.http.services.{svc}-server.loadbalancer.serverstransport={expected}" in labels
    assert sum("serverstransport" in l for l in labels) == 1


# ---------------------------------------------------------------- playbook checks (ansible-playbook)

needs_ansible = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="needs ansible-playbook")
ENV_VARS = {**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_RETRY_FILES_ENABLED": "False",
            "ANSIBLE_LOCALHOST_WARNING": "False", "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False"}


def _play(path):
    plays = yaml.safe_load(path.read_text())
    return next(p for p in plays if isinstance(p, dict) and p.get("hosts") == "selected_manager_group")


def _run(tmp, tasks, vars_):
    pb = tmp / "pb.yml"
    pb.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "connection": "local",
                                   "vars": vars_, "tasks": tasks}]))
    return subprocess.run(["ansible-playbook", "-i", "localhost,", str(pb)], env=ENV_VARS,
                          capture_output=True, text=True, timeout=180)


HA_CHECKS = ["Validate the skfenceha docker provider knobs (true or false)",
             "Validate skfenceha.BACKEND_TLS_VERIFY (skip or verify)",
             "Validate skfenceha.BACKEND_TRANSPORTS (a map)",
             "Validate each skfenceha.BACKEND_TRANSPORTS entry",
             "Read the live sksso server labels for the backend TLS check",
             "Read the rendered sksso stack for the backend TLS check",
             "Refuse verify while sksso reaches Authentik over https with no transport",
             "Warn while skfenceha.BACKEND_TLS_VERIFY is skip"]
FENCE_CHECKS = ["Validate skfence.BACKEND_TRANSPORTS (a map)", "Validate each skfence.BACKEND_TRANSPORTS entry"]


def _fake_docker(tmp, labels=None):
    """A docker stand-in: `service inspect` prints `labels` as JSON, or fails (no such service)."""
    path = tmp / "fake-docker"
    if labels is None:
        path.write_text("#!/bin/sh\necho 'Error: no such service' >&2\nexit 1\n")
    else:
        (tmp / "labels.json").write_text(json.dumps(labels))
        path.write_text(f"#!/bin/sh\ncat {tmp / 'labels.json'}\n")
    path.chmod(0o755)
    return str(path)


def _ha_vars(tmp, env, knobs, labels=None):
    return {"env": env, "skfenceha": knobs, "skfenceha_sksso_config_root": str(tmp / "cfg"),
            "skfenceha_docker_bin": _fake_docker(tmp, labels)}


def _checks(role, env):
    pre = {t.get("name"): t for t in _play(CORE / role / f"deploy_{role}-{env}.yml")["pre_tasks"]}
    names = HA_CHECKS if role == "skfenceha" else FENCE_CHECKS
    assert all(n in pre for n in names), [n for n in names if n not in pre]
    return [pre[n] for n in names]


@pytest.mark.parametrize("role", ["skfence", "skfenceha"])
@pytest.mark.parametrize("env", ENVS)
def test_every_playbook_places_the_ca_files_before_rendering_dynamic_config(role, env):
    tasks = _play(CORE / role / f"deploy_{role}-{env}.yml")["tasks"]
    names = [t.get("name") for t in tasks]
    place = names.index(f"Place the CA files of the {role}.BACKEND_TRANSPORTS transports")
    assert place < next(i for i, n in enumerate(names) if str(n).startswith("Deploy dynamic config"))
    block = tasks[place]["block"]
    copy = next(t for t in block if "copy" in t)["copy"]
    assert copy["dest"].endswith("/backend-ca/{{ item.key }}.pem") and copy["mode"] == "0644"
    assert "inventory_dir" in copy["src"]
    _checks(role, env)


GOOD = [{}, {"BACKEND_TLS_VERIFY": "verify"}, {"BACKEND_TRANSPORTS": CA},
        {"WORKER_DOCKER_PROVIDER_ENABLED": True, "ACME_DOCKER_PROVIDER_ENABLED": "false"}]
BAD = [{"BACKEND_TLS_VERIFY": "strict"}, {"WORKER_DOCKER_PROVIDER_ENABLED": "maybe"},
       {"BACKEND_TRANSPORTS": ["pve"]}, {"BACKEND_TRANSPORTS": {"PVE": CA["pve"]}},
       {"BACKEND_TRANSPORTS": {"pve": {"ca_file": "x.crt"}}},
       {"BACKEND_TRANSPORTS": {"pve": {"ca_file": "", "server_name": "pve.example.com"}}},
       {"BACKEND_TRANSPORTS": {"pve": {"ca_file": "x.crt", "server_name": "pve.example.com\" x"}}},
       # Go cannot verify a wildcard serverName
       {"BACKEND_TRANSPORTS": {"pve": {"ca_file": "x.crt", "server_name": "*.example.com"}}}]


@needs_ansible
@pytest.mark.parametrize("knobs", GOOD, ids=[str(k) for k in GOOD])
def test_skfenceha_checks_accept(tmp_path, knobs):
    proc = _run(tmp_path, _checks("skfenceha", "prod"), _ha_vars(tmp_path, "prod", knobs))
    assert proc.returncode == 0, proc.stdout
    assert ("WARNING: skfenceha.BACKEND_TLS_VERIFY is skip" in proc.stdout) is (
        knobs.get("BACKEND_TLS_VERIFY") != "verify")


@needs_ansible
@pytest.mark.parametrize("knobs", BAD, ids=[str(k) for k in BAD])
def test_skfenceha_checks_refuse(tmp_path, knobs):
    proc = _run(tmp_path, _checks("skfenceha", "prod"), _ha_vars(tmp_path, "prod", knobs))
    assert proc.returncode != 0, proc.stdout
    assert "ERROR: skfenceha." in proc.stdout


@needs_ansible
@pytest.mark.parametrize("knobs,ok", [({"BACKEND_TRANSPORTS": CA}, True), ({}, True),
                                      ({"BACKEND_TRANSPORTS": {"a_b": CA["pve"]}}, False)])
def test_skfence_checks(tmp_path, knobs, ok):
    proc = _run(tmp_path, _checks("skfence", "prod"), {"skfence": knobs})
    assert (proc.returncode == 0) is ok, proc.stdout


SKSSO_CHECKS = ["Read the skfenceha worker static config for the backend TLS check",
                "Refuse an https Authentik backend with no transport behind an edge that verifies backend TLS"]


def _guards_first(order):
    """The backend TLS guards open the tasks, before anything is written: a refused run must
    leave the previous sksso.yml, secret files, env files and blueprints untouched."""
    guards = SKSSO_CHECKS + TRANSPORT_CHECKS
    assert order[:len(guards) + 1] == ["Deploying {{ app }}"] + guards, order[:len(guards) + 1]


def _sksso_checks(env):
    play = _play(SKSSO / f"deploy_sksso-{env}.yml")
    tasks = {t.get("name"): t for t in play["tasks"]}
    order = [t.get("name") for t in play["tasks"]]
    assert all(n in tasks for n in SKSSO_CHECKS)
    _guards_first(order)
    assert tasks[SKSSO_CHECKS[0]].get("failed_when") is False
    pre = [t.get("name") for t in play["pre_tasks"]]
    assert "Fail closed on an invalid sksso.SERVER_BACKEND_TRANSPORT" in pre
    return [tasks[n] for n in SKSSO_CHECKS]


def _edge(tmp, env, **knobs):
    d = tmp / "cfg" / f"skfenceha-{env}"
    d.mkdir(parents=True)
    (d / "traefik-worker.yml").write_text(ha("traefik-worker.yml.j2", env, **knobs))


@needs_ansible
@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("edge,sksso,ok", [
    ("verify", {"SERVER_BACKEND_SCHEME": "https"}, False),
    ("verify", {"SERVER_BACKEND_SCHEME": "https", "SERVER_BACKEND_TRANSPORT": "backend-selfsigned"}, True),
    ("verify", {"SERVER_BACKEND_SCHEME": "http"}, True),
    ("verify", {}, True),
    ("skip", {"SERVER_BACKEND_SCHEME": "https"}, True),
    ("custom-timeouts-skip", {"SERVER_BACKEND_SCHEME": "https"}, True),
    (None, {"SERVER_BACKEND_SCHEME": "https"}, True),
], ids=["verify-https-none", "verify-https-transport", "verify-http", "verify-default", "skip-https",
        "skip-custom-timeouts", "no-edge-file"])
def test_sksso_refuses_https_without_transport_behind_a_verifying_edge(tmp_path, env, edge, sksso, ok):
    if edge == "custom-timeouts-skip":
        _edge(tmp_path, env, WORKER_FORWARDING_TIMEOUTS=LONG_TIMEOUTS)
    elif edge:
        _edge(tmp_path, env, BACKEND_TLS_VERIFY=edge)
    proc = _run(tmp_path, _sksso_checks(env),
                {"app": "sksso", "env": env, "sksso": sksso, "sksso_edge_config_root": str(tmp_path / "cfg")})
    assert (proc.returncode == 0) is ok, proc.stdout
    if not ok:
        assert "SERVER_BACKEND_TRANSPORT: backend-selfsigned" in proc.stdout


@needs_ansible
@pytest.mark.parametrize("value,ok", [(None, True), ("", True), ("backend-selfsigned", True), ("backend-selfsigned@file", True),
                                      ("Backend Selfsigned", False), ("a@b@c", False)])
def test_sksso_transport_value_check(tmp_path, value, ok):
    play = _play(SKSSO / "deploy_sksso-prod.yml")
    (task,) = [t for t in play["pre_tasks"] if t.get("name") == "Fail closed on an invalid sksso.SERVER_BACKEND_TRANSPORT"]
    # None: the knob unset (ansible-core 2.21 resolves fail_msg even when the assert passes)
    proc = _run(tmp_path, [task], {"sksso": {} if value is None else {"SERVER_BACKEND_TRANSPORT": value}})
    assert (proc.returncode == 0) is ok, proc.stdout


# ---------------------------------------------------------------- both rollout orders

def _sksso_stack(tmp, env, **over):
    d = tmp / "cfg" / f"sksso-{env}"
    d.mkdir(parents=True)
    (d / "sksso.yml").write_text(ep.render("sksso", env, **over))


@needs_ansible
@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("verify,sksso,ok", [
    ("verify", {"SERVER_BACKEND_SCHEME": "https"}, False),
    ("verify", {"SERVER_BACKEND_SCHEME": "https", "SERVER_BACKEND_TRANSPORT": "backend-selfsigned"}, True),
    ("verify", {"SERVER_BACKEND_SCHEME": "http"}, True),
    ("verify", {}, True),
    ("verify", None, True),
    ("skip", {"SERVER_BACKEND_SCHEME": "https"}, True),
], ids=["verify-https-none", "verify-https-transport", "verify-http", "verify-default", "verify-no-sksso-file",
        "skip-https-none"])
def test_skfenceha_refuses_verify_while_sksso_has_no_transport(tmp_path, env, verify, sksso, ok):
    if sksso is not None:
        _sksso_stack(tmp_path, env, **sksso)
    proc = _run(tmp_path, _checks("skfenceha", env), _ha_vars(tmp_path, env, {"BACKEND_TLS_VERIFY": verify}))
    assert (proc.returncode == 0) is ok, proc.stdout
    if not ok:
        assert "SERVER_BACKEND_TRANSPORT: backend-selfsigned first" in proc.stdout


TRANSPORT_CHECKS = ["Find the edge's rendered dynamic files for the backend transport check",
                    "Read the edge's rendered dynamic files for the backend transport check",
                    "Parse the edge's rendered dynamic files for the backend transport check",
                    "Refuse a backend transport the edge does not define"]
# What services.yml looked like before the named transports (an edge not yet at this release).
OLD_SERVICES = """http:
  services:
    error-pages:
      loadBalancer:
        servers:
          - url: "http://skfenceha-prod_error-pages:8080"

tcp:
  serversTransports:
    skmail-proxy-v2:
      proxyProtocol:
        version: 2
"""


def _transport_checks(env):
    play = _play(SKSSO / f"deploy_sksso-{env}.yml")
    tasks = {t.get("name"): t for t in play["tasks"]}
    order = [t.get("name") for t in play["tasks"]]
    _guards_first(order)
    assert tasks[TRANSPORT_CHECKS[0]].get("failed_when") is False
    assert tasks[TRANSPORT_CHECKS[1]].get("failed_when") is False
    assert tasks[TRANSPORT_CHECKS[2]].get("ignore_errors") is True
    return [tasks[n] for n in TRANSPORT_CHECKS]


def _edge_services(tmp, env, flavour, text):
    d = tmp / "cfg" / f"{flavour}-{env}" / "dynamic"
    d.mkdir(parents=True)
    (d / "services.yml").write_text(text)


@needs_ansible
@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("edge,transport,ok", [
    ("skfenceha", "backend-selfsigned", True),
    ("skfence", "backend-selfsigned@file", True),
    ("skfenceha", "backend-ca-pve", False),
    ("skfenceha-ca", "backend-ca-pve", True),
    ("skfence-ca", "backend-ca-pve@file", True),
    ("old", "backend-selfsigned", False),
    ("old", "skmail-proxy-v2", False),
    (None, "backend-selfsigned", True),
    ("old", "", True),
    ("old", "my-transport@internal", True),
], ids=["ha-selfsigned", "fence-selfsigned", "ha-missing-ca", "ha-ca", "fence-ca", "old-edge", "tcp-name-only",
        "no-edge-file", "unset", "not-file-provider"])
def test_sksso_refuses_a_transport_the_edge_does_not_define(tmp_path, env, edge, transport, ok):
    if edge == "old":
        _edge_services(tmp_path, env, "skfenceha", OLD_SERVICES)
    elif edge:
        flavour = edge.split("-")[0]
        knobs = {"BACKEND_TRANSPORTS": {"pve": CA["pve"]}} if edge.endswith("-ca") else {}
        text = (ha if flavour == "skfenceha" else fence)("services.yml.j2", env, MAIL_ENTRYPOINTS=True, **knobs)
        _edge_services(tmp_path, env, flavour, text)
    proc = _run(tmp_path, _transport_checks(env),
                {"app": "sksso", "env": env, "sksso": {"SERVER_BACKEND_TRANSPORT": transport},
                 "sksso_edge_config_root": str(tmp_path / "cfg")})
    assert (proc.returncode == 0) is ok, proc.stdout
    if not ok:
        assert "no file in the edge's rendered dynamic directory defines it" in proc.stdout


# ---------------------------------------------------------------- live labels and the file both count

def _live(env, https=True, transport=False, **extra):
    svc = "sksso" if env == "prod" else f"sksso-{env}"
    labels = {f"traefik.http.services.{svc}-server.loadbalancer.server.scheme": "https" if https else "http",
              f"traefik.http.services.{svc}-server.loadbalancer.server.port": "9443" if https else "9000"}
    if transport is not False:
        labels[f"traefik.http.services.{svc}-server.loadbalancer.serverstransport"] = (
            "backend-selfsigned@file" if transport is True else transport)
    labels.update(extra)
    return labels


HTTPS_FILE = {"SERVER_BACKEND_SCHEME": "https"}
FIXED_FILE = {"SERVER_BACKEND_SCHEME": "https", "SERVER_BACKEND_TRANSPORT": "backend-selfsigned"}


@needs_ansible
@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("live,file_sksso,ok,source", [
    # the stack file was rendered with the transport but never deployed: the running service refuses
    ("https-none", FIXED_FILE, False, "the running service"),
    # the transport was deployed, but the next sksso deploy would drop it: the file refuses
    ("transport", HTTPS_FILE, False, "the rendered stack file"),
    ("https-none", HTTPS_FILE, False, "the running service and the rendered stack file"),
    ("transport", FIXED_FILE, True, None),
    ("http", {"SERVER_BACKEND_SCHEME": "http"}, True, None),
    ("http", HTTPS_FILE, False, "the rendered stack file"),
    ("transport", None, True, None),
    ("https-none", None, False, "the running service"),
    # exact keys, not a substring: another label carrying the transport text does not count
    ("other-label-has-transport", FIXED_FILE, False, "the running service"),
    ("empty-transport", FIXED_FILE, False, "the running service"),
    ("other-service-https", FIXED_FILE, True, None),
], ids=["live-https-none-file-fixed", "live-transport-file-https-none", "both-https-none", "both-fixed",
        "both-http", "live-http-file-https-none", "live-transport-no-file", "live-https-none-no-file",
        "transport-text-in-another-label", "empty-serverstransport", "another-service-https"])
def test_skfenceha_checks_the_live_labels_and_the_file(tmp_path, env, live, file_sksso, ok, source):
    if file_sksso is not None:
        _sksso_stack(tmp_path, env, **file_sksso)
    svc = "sksso" if env == "prod" else f"sksso-{env}"
    labels = {
        "https-none": _live(env), "transport": _live(env, transport=True), "http": _live(env, https=False),
        "other-label-has-transport": _live(env, **{
            f"traefik.http.services.{svc}-http.loadbalancer.serverstransport": "backend-selfsigned@file",
            "note": "serverstransport=backend-selfsigned@file"}),
        "empty-transport": _live(env, transport=" "),
        "other-service-https": _live(env, https=False, **{
            f"traefik.http.services.{svc}-capauth.loadbalancer.server.scheme": "https"}),
    }[live]
    proc = _run(tmp_path, _checks("skfenceha", env), _ha_vars(tmp_path, env, {"BACKEND_TLS_VERIFY": "verify"}, labels))
    assert (proc.returncode == 0) is ok, proc.stdout
    if not ok:
        assert f"sksso ({source})" in proc.stdout


@needs_ansible
@pytest.mark.parametrize("stdout", ["null", "", "not json", "[]"])
def test_skfenceha_tolerates_odd_inspect_output(tmp_path, stdout):
    """No labels at all, or output that is not a JSON object: the live side shows nothing unsafe."""
    _sksso_stack(tmp_path, "prod", **FIXED_FILE)
    fake = tmp_path / "odd-docker"
    fake.write_text(f"#!/bin/sh\nprintf '%s' '{stdout}'\n")
    fake.chmod(0o755)
    vars_ = _ha_vars(tmp_path, "prod", {"BACKEND_TLS_VERIFY": "verify"})
    vars_["skfenceha_docker_bin"] = str(fake)
    proc = _run(tmp_path, _checks("skfenceha", "prod"), vars_)
    assert proc.returncode == 0, proc.stdout


# ---------------------------------------------------------------- instance dynamic files count

INSTANCE_FILE = """# instance-owned (EXTRA_DYNAMIC_FILES), four-space indentation
http:
    serversTransports:
        # the hypervisor's own CA
        pve-own:
            serverName: pve.example.com
            rootCAs:
                - /etc/traefik/backend-ca/pve.pem
    services:
        sso-like:
            loadBalancer:
                servers:
                    - url: https://198.51.100.10:9443
"""
TCP_ONLY_FILE = """tcp:
  serversTransports:
    tcp-only:
      proxyProtocol:
        version: 2
"""


NESTED_FILE = """http:
  routers:
    a-router:
      rule: Host(`a.example.com`)
  services:
    a-svc:
      loadBalancer:
        serversTransports:
          nested-only:
            serverName: a.example.com
"""
FLOW_FILE = 'http: {serversTransports: {flow-one: {serverName: f.example.com}}}\n'
QUOTED_FILE = 'http:\n  "serversTransports":\n    "quoted-one":   # quoted keys, trailing comments\n      serverName: q.example.com\n'
CRLF_FILE = "http:\r\n  serversTransports:\r\n    crlf-one:\r\n      serverName: c.example.com\r\n"
# Not YAML (a tab indent), so the pattern fallback decides.
BROKEN_FILE = "http:\n  serversTransports:\n    broken-one:\n\tserverName: b.example.com\n"


@needs_ansible
@pytest.mark.parametrize("transport,ok", [("nested-only", False), ("flow-one", True), ("quoted-one", True),
                                          ("crlf-one", True), ("broken-one", True), ("a-router", False)])
def test_sksso_parses_edge_dynamic_files(tmp_path, transport, ok):
    d = tmp_path / "cfg" / "skfenceha-prod" / "dynamic"
    _edge_services(tmp_path, "prod", "skfenceha", ha("services.yml.j2", "prod"))
    for name, text in [("nested.yml", NESTED_FILE), ("flow.yml", FLOW_FILE), ("quoted.yml", QUOTED_FILE),
                       ("broken.yml", BROKEN_FILE)]:
        (d / name).write_text(text)
    (d / "crlf.yml").write_bytes(CRLF_FILE.encode())
    proc = _run(tmp_path, _transport_checks("prod"),
                {"app": "sksso", "env": "prod", "sksso": {"SERVER_BACKEND_TRANSPORT": transport},
                 "sksso_edge_config_root": str(tmp_path / "cfg")})
    assert (proc.returncode == 0) is ok, proc.stdout


@needs_ansible
@pytest.mark.parametrize("transport,ok", [("pve-own", True), ("pve-own@file", True), ("sso-like", False),
                                          ("tcp-only", False), ("backend-selfsigned", True), ("nowhere", False)])
def test_sksso_accepts_a_transport_from_any_edge_dynamic_file(tmp_path, transport, ok):
    d = tmp_path / "cfg" / "skfenceha-prod" / "dynamic"
    _edge_services(tmp_path, "prod", "skfenceha", ha("services.yml.j2", "prod"))
    (d / "pve.yml").write_text(INSTANCE_FILE)
    (d / "tcp-extra.yaml").write_text(TCP_ONLY_FILE)
    (d / "middlewares.yml").write_text("http:\n  middlewares:\n    nowhere-mw:\n      headers: {}\n")
    proc = _run(tmp_path, _transport_checks("prod"),
                {"app": "sksso", "env": "prod", "sksso": {"SERVER_BACKEND_TRANSPORT": transport},
                 "sksso_edge_config_root": str(tmp_path / "cfg")})
    assert (proc.returncode == 0) is ok, proc.stdout

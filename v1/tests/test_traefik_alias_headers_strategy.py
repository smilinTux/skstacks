"""skfence / skfenceha: http.aliasHeadersStrategy on every Traefik entrypoint.

Traefik advisory GHSA-rf44-j88r-hh8c: backends that derive variable names
from header names (PHP, WSGI, CGI, nginx) read `X_Auth_User`, `X.Auth.User`
or `X!Auth!User` as `X-Auth-User`, so a client could spoof the identity
headers a forwardAuth middleware sets. Traefik v3.7.12+ has the entrypoint
option `http.aliasHeadersStrategy` (keep|delete|reject), but its default is
keep, which does not protect, and it logs a startup warning for every
entrypoint left without it. The framework sets it on every entrypoint of
every static config it renders, from the per-role knob
ALIAS_HEADERS_STRATEGY (default delete), validated after the vault loads."""
import pathlib
import re
import shutil
import subprocess

import jinja2
import pytest
import yaml

V1 = pathlib.Path(__file__).resolve().parents[1]
CORE = V1 / "ansible/core"

# (role, template) for every Traefik static config the framework renders.
STATIC = [
    ("skfence", CORE / "skfence/src/config/skfence/traefik.yml.j2"),
    ("skfenceha", CORE / "skfenceha/src/config/skfenceha/traefik.yml.j2"),
    ("skfenceha", CORE / "skfenceha/src/config/skfenceha/traefik-worker.yml.j2"),
]
PLAYBOOKS = [(role, CORE / role / f"deploy_{role}-{e}.yml") for role in ("skfence", "skfenceha") for e in ("dev", "staging", "prod")]

# Knobs that add entrypoints or touch an entrypoint's http: block, so the
# strategy is checked next to every one of them.
# TCP passthrough entrypoints (HostSNI(`*`) routers): no HTTP reaches them,
# so they stay plain {address} (test_skmail_via_traefik.py).
TCP_ONLY = {"ssh", "smtp", "submissions", "submission", "imap", "imaps"}

EVERYTHING = {
    "MAIL_ENTRYPOINTS": True,
    "TRUSTED_PROXIES": ["192.0.2.0/24"],
    "DROP_FORWARDED_HEADERS": ["X-Forwarded-Host"],
    "RESPONDING_TIMEOUTS": {"readTimeout": "7200s"},
    "WORKER_RESPONDING_TIMEOUTS": {"readTimeout": "7200s"},
}


def _render(tpl, role, **knobs):
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True)
    text = env.from_string(tpl.read_text()).render(env="prod", app=role, NODE_HOSTNAME="n1", **{role: {"ACME_ENABLED": False, **knobs}})
    return yaml.safe_load(text)["entryPoints"]


def _ids(p):
    return p[1].name if isinstance(p, tuple) else str(p)


def test_every_static_config_is_covered():
    """A new role or template carrying its own static entryPoints must be added
    to STATIC (and get the strategy)."""
    found = {p for p in (V1 / "ansible").rglob("*.j2") if re.search(r"^entryPoints:", p.read_text(), re.M)}
    assert found == {tpl for _, tpl in STATIC}


@pytest.mark.parametrize("role,tpl", STATIC, ids=_ids)
@pytest.mark.parametrize("knobs", [{}, EVERYTHING], ids=["base", "everything"])
def test_default_is_delete_on_every_entrypoint(role, tpl, knobs):
    eps = _render(tpl, role, **knobs)
    assert eps
    for name, ep in eps.items():
        if name in TCP_ONLY:
            assert "http" not in ep, name
        else:
            assert ep["http"]["aliasHeadersStrategy"] == "delete", name


@pytest.mark.parametrize("role,tpl", STATIC, ids=_ids)
@pytest.mark.parametrize("value", ["keep", "delete", "reject", "Reject"])
def test_knob_value_on_every_entrypoint(role, tpl, value):
    eps = _render(tpl, role, ALIAS_HEADERS_STRATEGY=value, **EVERYTHING)
    assert {ep["http"]["aliasHeadersStrategy"] for n, ep in eps.items() if n not in TCP_ONLY} == {value.lower()}


@pytest.mark.parametrize("role,tpl", STATIC, ids=_ids)
@pytest.mark.parametrize("value", ["", None])
def test_empty_knob_means_default(role, tpl, value):
    eps = _render(tpl, role, ALIAS_HEADERS_STRATEGY=value)
    assert {ep["http"]["aliasHeadersStrategy"] for n, ep in eps.items() if n not in TCP_ONLY} == {"delete"}


@pytest.mark.parametrize("role,tpl", STATIC, ids=_ids)
def test_never_sets_the_deprecated_underscore_option(role, tpl):
    # Traefik refuses underscoreHeadersStrategy next to a different aliasHeadersStrategy.
    assert "underscoreHeadersStrategy" not in tpl.read_text()


def test_existing_http_blocks_are_kept():
    worker = _render(STATIC[2][1], "skfenceha", **EVERYTHING)
    assert worker["web"]["http"]["redirections"]["entryPoint"]["to"] == "websecure"
    assert worker["web"]["http"]["encodedCharacters"]["allowEncodedSlash"] is True
    assert worker["websecure"]["http"]["middlewares"] == ["drop-forwarded-headers@file"]
    assert worker["websecure"]["http"]["encodedCharacters"]["allowEncodedHash"] is True
    assert worker["websecure"]["forwardedHeaders"] == {"trustedIPs": ["192.0.2.0/24"]}
    assert worker["websecure"]["transport"] == {"respondingTimeouts": {"readTimeout": "7200s"}}
    assert TCP_ONLY | {"metrics"} <= set(worker)
    assert all(worker[n] == {"address": worker[n]["address"]} for n in TCP_ONLY)
    single = _render(STATIC[0][1], "skfence", **EVERYTHING)
    assert single["web"]["http"]["redirections"]["entryPoint"]["scheme"] == "https"
    assert single["websecure"]["http"]["encodedCharacters"]["allowEncodedSlash"] is True
    assert single["websecure"]["transport"] == {"respondingTimeouts": {"readTimeout": "7200s"}}
    acme = _render(STATIC[1][1], "skfenceha")
    assert set(acme) == {"websecure", "metrics"}
    assert acme["websecure"]["http"]["encodedCharacters"]["allowEncodedSlash"] is True


@pytest.mark.parametrize("role", ["skfence", "skfenceha"])
def test_default_traefik_image_supports_the_option(role):
    """aliasHeadersStrategy exists since Traefik v3.7.12; an older default would
    refuse the static config at start."""
    compose = (CORE / role / f"src/config/{role}/{role}.yml.j2").read_text()
    versions = set(re.findall(r"default\('traefik:v(\d+)\.(\d+)\.(\d+)", compose))
    assert versions
    for v in versions:
        assert tuple(int(x) for x in v) >= (3, 7, 12)


def _validation_task(pb):
    for play in yaml.safe_load(pb.read_text()):
        tasks = (play.get("pre_tasks") or []) + (play.get("tasks") or [])
        names = [t.get("name", "") for t in tasks]
        hits = [i for i, n in enumerate(names) if "ALIAS_HEADERS_STRATEGY" in n]
        if hits:
            assert hits[0] > names.index("Load vault file"), "validate after the vault is loaded"
            return tasks[hits[0]]
    raise AssertionError(f"{pb.name}: no ALIAS_HEADERS_STRATEGY validation task")


@pytest.mark.parametrize("role,pb", PLAYBOOKS, ids=_ids)
def test_playbooks_validate_after_loading_the_vault(role, pb):
    body = yaml.safe_dump(_validation_task(pb))
    assert f"{role}.ALIAS_HEADERS_STRATEGY" in body
    assert "'keep', 'delete', 'reject'" in body


@pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")
@pytest.mark.parametrize("role", ["skfence", "skfenceha"])
@pytest.mark.parametrize("value,ok", [
    (None, True), ("", True), ("delete", True), ("reject", True), ("keep", True), ("Delete", True),
    ("drop", False), ("deleted", False), ("true", False),
])
def test_validation_runs_in_ansible(tmp_path, role, value, ok):
    task = _validation_task(CORE / role / f"deploy_{role}-prod.yml")
    knobs = {} if value is None else {"ALIAS_HEADERS_STRATEGY": value}
    play = [{"hosts": "localhost", "gather_facts": False, "connection": "local", "vars": {role: knobs}, "tasks": [task]}]
    (tmp_path / "pb.yml").write_text(yaml.safe_dump(play))
    r = subprocess.run(["ansible-playbook", "-i", "localhost,", str(tmp_path / "pb.yml")], capture_output=True, text=True)
    assert (r.returncode == 0) is ok, r.stdout[-2000:]
    if not ok:
        assert "must be keep, delete or reject" in r.stdout


@pytest.mark.parametrize("role", ["skfence", "skfenceha"])
def test_readme_documents_the_knob(role):
    readme = (CORE / role / "README.md").read_text()
    for needle in ("ALIAS_HEADERS_STRATEGY", "GHSA-rf44-j88r-hh8c", "`delete`", "`reject`", "`keep`", "underscore"):
        assert needle in readme, needle

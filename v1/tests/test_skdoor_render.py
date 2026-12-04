"""skdoor's stack, deploy script and playbook, rendered.

Fast checks render the templates with plain Jinja (the same environment as
test_compose_templates_schema.py). The playbook checks run the deploy
playbook through REAL Ansible with the render gate's rewriter
(role_render_support.py), so the vault validation, the spec the play writes
and the tasks that run in each mode are the ones a deploy would produce.

What must always hold:
* the ingress built from the spec the play writes never names a private or
  private-sso host and ends with http_status:404;
* no token (API or tunnel) is on a command line, in the service environment
  or in any rendered file other than the connector's 0600 secret source;
* the image is pinned, and the two copies of the default pin agree;
* the connector joins only cloud-door-<env>, whose subnets are the design's.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

import role_render_support as rrs
from image_pins import is_pinned, template_default
from test_compose_templates_schema import VALIDATOR, check_swarm, render

TESTS = Path(__file__).resolve().parent
ROLE = TESTS.parent / "ansible" / "optional" / "skdoor"
COMPOSE = ROLE / "src" / "config" / "skdoor" / "skdoor.yml.j2"
DEPLOY = ROLE / "src" / "skdoor" / "deploy.j2"
SUBNETS = {"prod": "172.16.196.0/24", "staging": "172.16.197.0/24", "dev": "172.16.198.0/24"}
SENTINEL = "SENTINEL_TOKEN_test-token-not-real"

_spec = importlib.util.spec_from_file_location("skdoor_cf_api_r", ROLE / "src" / "skdoor" / "cf_api.py")
cf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cf)


def compose(env="prod", **door):
    ctx = {"skdoor": door, "skdoor_secret_name": "skdoor-%s-tunnel-token-0123456789ab" % env,
           "cluster_name": "c1", "domain": "example.com"}
    return yaml.safe_load(render(COMPOSE, env, ctx))


def argv_and_env(doc):
    out = []
    for svc in doc["services"].values():
        out += [str(x) for x in (svc.get("command") or []) + (svc.get("entrypoint") or [])]
        out += [str(x) for x in (svc.get("healthcheck") or {}).get("test") or []]
        env = svc.get("environment") or {}
        out += [f"{k}={v}" for k, v in env.items()] if isinstance(env, dict) else [str(e) for e in env]
    return out


# --------------------------------------------------------------------------
# the stack file (plain Jinja)


@pytest.mark.parametrize("env", ["prod", "staging", "dev"])
def test_stack_is_valid_and_reads_the_token_from_a_secret_file(env):
    doc = compose(env, CLOUDFLARE_API_TOKEN=SENTINEL, TUNNEL_TOKEN=SENTINEL)
    errors = sorted(e.message for e in VALIDATOR.iter_errors(doc))
    check_swarm(doc, errors)
    assert not errors, errors
    svc = doc["services"]["cloudflared"]
    assert svc["command"] == ["tunnel", "--no-autoupdate", "--management-diagnostics=false", "--metrics",
                              "127.0.0.1:20241", "run", "--token-file", "/run/secrets/tunnel_token"]
    assert "environment" not in svc and "env_file" not in svc
    assert svc["secrets"] == [{"source": "tunnel_token", "target": "tunnel_token", "uid": "65532",
                               "gid": "65532", "mode": 0o400}]
    assert doc["secrets"]["tunnel_token"] == {
        "file": f"/var/data/config/skdoor-{env}/secrets/tunnel_token",
        "name": f"skdoor-{env}-tunnel-token-0123456789ab"}
    assert svc["networks"] == [f"cloud-door-{env}"] and list(doc["networks"]) == [f"cloud-door-{env}"]
    assert "max_attempts" not in svc["deploy"]["restart_policy"]
    assert svc["deploy"]["update_config"]["order"] == "start-first"


def test_no_token_ever_reaches_argv_or_env():
    doc = compose(CLOUDFLARE_API_TOKEN=SENTINEL, TUNNEL_TOKEN=SENTINEL)
    assert not [a for a in argv_and_env(doc) if SENTINEL in a]
    assert SENTINEL not in json.dumps(doc)
    assert not [a for a in argv_and_env(doc) if re.search(r"(?i)token(?!-file)", a)
                and "/run/secrets/" not in a and a != "--token-file"]


def test_default_image_is_pinned_by_digest_on_the_image_line():
    # One copy of the default, on the image line Renovate's regex manager bumps.
    text = COMPOSE.read_text()
    default = template_default(text, "CLOUDFLARED_IMAGE")
    assert is_pinned(default, "cloudflare/cloudflared")
    assert compose()["services"]["cloudflared"]["image"] == default
    assert re.search(r"^\s*image: \{\{ door\.CLOUDFLARED_IMAGE \| default\('[^']+'\) \}\}$", text, re.M)
    assert "cloudflared:" not in (ROLE / "tasks" / "validate.yml").read_text()


def test_knobs_reach_the_stack():
    doc = compose(REPLICAS=2, CLOUDFLARED_IMAGE="registry.example.test/cloudflared:2026.11.2",
                  PLACEMENT_CONSTRAINTS=["node.labels.door == true"])
    svc = doc["services"]["cloudflared"]
    assert svc["deploy"]["replicas"] == 2
    assert svc["image"] == "registry.example.test/cloudflared:2026.11.2"
    assert svc["deploy"]["placement"]["constraints"] == ["node.labels.door == true"]
    assert compose()["services"]["cloudflared"]["deploy"]["placement"]["constraints"] == ["node.role == manager"]


def test_deploy_script_parses_and_prunes_only_its_own_secrets(tmp_path):
    for env in ("prod", "dev"):
        text = render(DEPLOY, env, {"skdoor": {"REPLICAS": 2}})
        script = tmp_path / f"deploy-{env}"
        script.write_text(text)
        assert subprocess.run(["bash", "-n", str(script)], capture_output=True).returncode == 0
        assert f'STACK_NAME="skdoor-{env}"' in text and "EXPECTED=2" in text
        assert 'SECRET_PREFIX="${STACK_NAME}-tunnel-token-"' in text
        assert "docker secret rm" in text and "--force" not in text


# --------------------------------------------------------------------------
# networks


@pytest.mark.parametrize("env", ["prod", "staging", "dev"])
def test_door_network_is_the_designed_subnet(env):
    play = yaml.safe_load((ROLE / f"deploy_skdoor-{env}.yml").read_text())
    task = next(t for t in play[2]["pre_tasks"] if "app_networks" in (t.get("set_fact") or {}))
    text = task["set_fact"]["app_networks"]
    assert f"skdoor_{env}_networks" in text
    assert f"'name': 'cloud-door-{env}', 'subnet': '{SUBNETS[env]}'" in text
    assert "cloud-public" not in text  # the door is its own network, never the shared one
    registry = (TESTS.parent / "ansible" / "shared" / "networks").read_text()
    assert re.search(rf"^{re.escape(SUBNETS[env])}\s+cloud-door-{env}\s+optional/skdoor$", registry, re.M)


# --------------------------------------------------------------------------
# the playbook through real Ansible

TUNNEL_TOKEN = rrs.example("skdoor", "set")["TUNNEL_TOKEN"]


def rendered_files(out: Path) -> dict[str, str]:
    return {str(p.relative_to(out)): p.read_text(errors="replace") for p in out.rglob("*") if p.is_file()}


def spec_of(files, env="prod"):
    return json.loads(files[f"_copy/var/data/config/skdoor-{env}/cloudflare-spec.json"])


@pytest.fixture(scope="module")
def renders(tmp_path_factory):
    """Render once per vault shape (each run is a real ansible-playbook)."""
    base = rrs.example("skdoor")
    shapes = {
        "api": base,
        "token": {**base, **rrs.example("skdoor", "set")},
        "dns": {**base, "MODE": "dns", "PUBLIC_ADDRESS_V4": "192.0.2.10"},
        "absent": {**base, "STATE": "absent"},
    }
    out = {}
    for name, vault in shapes.items():
        tmp = tmp_path_factory.mktemp(name)
        out[name] = rendered_files(rrs.ok(tmp, "skdoor", vault))
    return out


def test_api_mode_runs_cf_api_then_the_connector(renders):
    files = renders["api"]
    shells = "\n".join(v for k, v in sorted(files.items()) if k.startswith("_shell/"))
    assert "cf_api.py apply" in shells
    assert "--token-out /var/data/config/skdoor-prod/secrets/tunnel_token" in shells
    assert "./deploy" in shells and "cloud-door-prod" in shells
    assert shells.index("cf_api.py apply") < shells.index("./deploy")
    assert "var/data/config/skdoor-prod/skdoor.yml" in files
    assert not any("tunnel_token" in k for k in files)  # api mode: cf_api writes it, not the play


@pytest.mark.parametrize("shape", ["api", "token", "dns"])
def test_ingress_from_the_rendered_spec_has_no_private_host(renders, shape):
    spec = cf.validate_spec(spec_of(renders[shape]))
    rules = cf.desired_ingress(spec)["ingress"]
    names = [r.get("hostname") for r in rules]
    assert "notes.example.test" not in names and "admin.example.test" not in names
    assert names[:-1] == ["app.example.test", "sso.example.test"]
    assert rules[-1] == {"service": "http_status:404"}


def test_token_mode_takes_the_tunnel_id_from_the_token(renders):
    spec = spec_of(renders["token"])
    assert spec["tunnel_source"] == "token"
    assert spec["tunnel_id"] == "00000000-0000-0000-0000-000000000000"
    assert spec["account_id"] == "fedcba9876543210fedcba9876543210"
    shells = "\n".join(v for k, v in renders["token"].items() if k.startswith("_shell/"))
    assert "--token-out" not in shells


@pytest.mark.parametrize("shape", ["api", "token", "dns", "absent"])
def test_tokens_appear_only_in_the_secret_source(renders, shape):
    secret_source = "_copy/var/data/config/skdoor-prod/secrets/tunnel_token"
    for path, text in renders[shape].items():
        if path == secret_source:
            continue
        assert "test-token-not-real" not in text, path
        assert TUNNEL_TOKEN not in text, path
    if shape == "token":
        assert renders[shape][secret_source] == TUNNEL_TOKEN


def test_dns_mode_has_no_stack_and_no_network(renders):
    files = renders["dns"]
    assert spec_of(files)["mode"] == "dns"
    assert not any(k.endswith("skdoor.yml") or k.endswith("/deploy") for k in files)
    shells = "\n".join(v for k, v in files.items() if k.startswith("_shell/"))
    assert "cf_api.py apply" in shells and "./deploy" not in shells and "cloud-door" not in shells


def test_absent_stops_the_connector_then_tears_down(renders):
    shells = "\n".join(v for k, v in sorted(renders["absent"].items()) if k.startswith("_shell/"))
    assert "cf_api.py apply" not in shells and "./deploy" not in shells
    assert shells.index("docker stack rm") < shells.index("cf_api.py teardown")
    assert 'docker secret ls --filter "name=${STACK_NAME}-tunnel-token-"' in shells


@pytest.mark.parametrize("over, why", [
    ({"CLOUDFLARE_API_TOKEN": ""}, "no API token"),
    ({"TUNNEL_SOURCE": "token"}, "token mode without TUNNEL_TOKEN"),
    ({"PRIVATE_ADDRESS_V4": ""}, "private host without an address"),
    ({"MODE": "dns"}, "dns mode without a public address"),
    ({"CLOUDFLARED_IMAGE": "cloudflare/cloudflared:latest"}, "floating image"),
    ({"CLOUDFLARED_IMAGE": "cloudflare/cloudflared"}, "untagged image"),
    ({"HOSTS": [{"name": "x.example.test", "visibility": "open"}]}, "unknown visibility"),
    ({"MODE": "door"}, "unknown mode"),
])
def test_validation_refuses_a_vault_that_cannot_work(tmp_path, over, why):
    res, _ = rrs.render(tmp_path, "skdoor", {**rrs.example("skdoor"), **over})
    assert res["status"] != "PASS", why
    assert "skdoor vault:" in res["log"], (why, res["log"][-2000:])


# --------------------------------------------------------------------------
# secrets in the play output

SECRET_REF = re.compile(r"CLOUDFLARE_API_TOKEN|TUNNEL_TOKEN|skdoor_token_file|secrets/tunnel_token")
# The bare map, tokens and all: "{{ skdoor }}", or skdoor_cfg not followed by a key.
WHOLE_MAP = re.compile(r"\{\{-?\s*\(?skdoor\s*(\||\}\})|\bskdoor_cfg\b(?![.\[])")


def _skdoor_tasks():
    files = sorted(ROLE.glob("deploy_skdoor-*.yml")) + sorted((ROLE / "tasks").glob("*.yml"))
    for path in files:
        data = yaml.safe_load(path.read_text())
        plays = data if any(isinstance(p, dict) and ("tasks" in p or "pre_tasks" in p) for p in data) else None
        lists = ([p.get(k) or [] for p in plays for k in ("pre_tasks", "tasks")] if plays else [data])
        for tasks in lists:
            for task in tasks:
                yield path, task


def _code_of(task):
    """Everything the task evaluates, minus what is only shown as text."""
    body = {k: v for k, v in task.items() if k not in ("name", "tags", "no_log")}
    for mod in ("assert", "fail"):
        if isinstance(body.get(mod), dict):
            body[mod] = {k: v for k, v in body[mod].items() if k not in ("fail_msg", "msg", "success_msg")}
    return yaml.safe_dump(body)


def test_every_task_that_reads_a_token_has_no_log():
    missing, seen = [], 0
    for path, task in _skdoor_tasks():
        code = _code_of(task)
        fact = task.get("set_fact") or {}
        touches = SECRET_REF.search(code) or WHOLE_MAP.search(code) or "skdoor_cfg" in fact
        if touches:
            seen += 1
            if task.get("no_log") is not True:
                missing.append(f"{path.name}: {task.get('name')}")
    assert seen >= 8, seen  # the scan itself still finds the token tasks
    assert not missing, missing


def test_the_rule_catches_a_task_without_no_log():
    task = {"name": "x", "set_fact": {"skdoor_cfg": "{{ skdoor | default({}) }}"}}
    assert WHOLE_MAP.search(_code_of(task)) and task.get("no_log") is not True
    task = {"name": "y", "assert": {"that": ["skdoor_cfg.CLOUDFLARE_API_TOKEN | length > 0"]}}
    assert SECRET_REF.search(_code_of(task))
    task = {"name": "z", "assert": {"that": ["x"], "fail_msg": "CLOUDFLARE_API_TOKEN is required"}}
    assert not SECRET_REF.search(_code_of(task))
    for task in ({"name": "d", "debug": {"var": "skdoor_cfg"}},
                 {"name": "e", "debug": {"msg": "{{ skdoor_cfg }}"}},
                 {"name": "f", "copy": {"content": "{{ skdoor_cfg | to_json }}", "dest": "/x"}}):
        assert WHOLE_MAP.search(_code_of(task)), task
    for task in ({"name": "g", "set_fact": {"r": "{{ skdoor_cfg.REPLICAS | default(1) }}"}},
                 {"name": "h", "set_fact": {"i": "{{ skdoor_cfg['CLOUDFLARED_IMAGE'] is defined }}"}}):
        assert not WHOLE_MAP.search(_code_of(task)), task


def test_fake_tunnel_token_stays_on_its_baselined_line():
    # .skred/baseline-fingerprints.txt accepts generic-api-key on line 6 of this file.
    lines = (TESTS / "render" / "vars" / "skdoor.set.yml").read_text().splitlines()
    assert lines[5].lstrip().startswith("TUNNEL_TOKEN:") and "gitleaks:allow" in lines[5]
    baseline = (TESTS.parents[1] / ".skred" / "baseline-fingerprints.txt").read_text()
    assert "*:v1/tests/render/vars/skdoor.set.yml:generic-api-key:6" in baseline

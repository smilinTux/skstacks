"""The sksso deploy warns when CrowdSec is on and the SSO API router has no bouncer.

The SSO machine router (sksso-server-api) gets the bouncer through the default
chains. `sksso.API_MIDDLEWARES` (a whole replacement) and a `router_middlewares`
with no default chain in it can leave it out. The bouncer is not forced (a
middleware the edge does not define disables the router), so the deploy says so.
CrowdSec state is the edge's own CROWDSEC_ENABLED (skfence or skfenceha) from the
same vault; off or unknown prints nothing. The warning never stops the deploy.

The two tasks are lifted out of deploy_sksso-<env>.yml as they are and run on
localhost under ansible-playbook against the compose file the real template
renders.
"""
import os
import pathlib
import shutil
import subprocess

import pytest
import yaml

import test_error_pages_api_paths as ep

V1 = pathlib.Path(__file__).resolve().parents[1]
SKSSO = V1 / "ansible/optional/sksso"
ENVS = ["dev", "staging", "prod"]
READ = "Read the rendered {{ app }} compose file for the CrowdSec check"
WARN = "Warn when CrowdSec is on and the SSO API routes carry no bouncer"
MARK = "WARNING: CrowdSec is enabled on the edge, but the SSO API router"

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="needs ansible-playbook")


def _tasks(env):
    plays = yaml.safe_load((SKSSO / f"deploy_sksso-{env}.yml").read_text())
    play = next(p for p in plays if isinstance(p, dict) and p.get("hosts") == "selected_manager_group")
    by_name = {t.get("name"): t for t in play["tasks"]}
    assert READ in by_name and WARN in by_name, "the CrowdSec check tasks are missing"
    names = [t.get("name") for t in play["tasks"]]
    # after the compose template is rendered, before the stack is deployed
    assert names.index("Process {{ app }} Docker Compose template") < names.index(READ) < names.index(WARN)
    assert names.index(WARN) < names.index("Deploy {{ app }} stack")
    return [by_name[READ], by_name[WARN]]


def _run(tmp, env, over, **vault):
    compose = tmp / "sksso.yml"
    compose.write_text(ep.render("sksso", env, **over))
    pb = tmp / "pb.yml"
    pb.write_text(yaml.safe_dump([{
        "hosts": "localhost", "gather_facts": False, "connection": "local",
        "vars": {"app": "sksso", "env": env, "sksso_compose_file": str(compose), **vault},
        "tasks": _tasks(env)}]))
    e = {**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_RETRY_FILES_ENABLED": "False",
         "ANSIBLE_LOCALHOST_WARNING": "False", "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False"}
    return subprocess.run(["ansible-playbook", "-i", "localhost,", str(pb)], env=e,
                          capture_output=True, text=True, timeout=180)


ON = {"skfenceha": {"CROWDSEC_ENABLED": True}}
ON_SKFENCE = {"skfence": {"CROWDSEC_ENABLED": True}}
OFF = {"skfenceha": {"CROWDSEC_ENABLED": False}}

API_OVERRIDE = {"router_middlewares": ["default@file"], "API_MIDDLEWARES": "my-mw@file,default-security-headers@file"}
NO_DEFAULT_CHAIN = {"router_middlewares": ["my-mw@file", "default-security-headers@file"]}


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("over", [API_OVERRIDE, NO_DEFAULT_CHAIN], ids=["API_MIDDLEWARES", "no-default-chain"])
@pytest.mark.parametrize("vault", [ON, ON_SKFENCE], ids=["skfenceha", "skfence"])
def test_warns_for_each_override_when_crowdsec_is_on(tmp_path, env, over, vault):
    proc = _run(tmp_path, env, over, **vault)
    assert proc.returncode == 0, proc.stdout
    assert MARK in proc.stdout
    assert "sksso.API_MIDDLEWARES" in proc.stdout


@pytest.mark.parametrize("over", [
    {"router_middlewares": ["default@file"]},
    {"router_middlewares": ["default-no-crowdsec@file"]},
    {"router_middlewares": ["upload-chain-no-crowdsec@file"]},
    {"router_middlewares": ["crowdsec-bouncer@file", "default-no-crowdsec@file"]},
    {"router_middlewares": ["default@file"], "API_MIDDLEWARES": "default-no-error-pages@file"},
    {"router_middlewares": ["my-mw@file"], "API_MIDDLEWARES": "crowdsec-bouncer@file,my-mw@file"},
    {},
], ids=["default", "no-crowdsec", "upload", "explicit-bouncer", "override-with-chain", "override-with-bouncer", "no-api-router"])
def test_no_warning_with_the_default_chains_even_when_crowdsec_is_on(tmp_path, over):
    proc = _run(tmp_path, "prod", over, **ON)
    assert proc.returncode == 0, proc.stdout
    assert MARK not in proc.stdout


@pytest.mark.parametrize("vault", [OFF, {}, {"skfence": {}}, {"skfenceha": {"CROWDSEC_ENABLED": "false"}}],
                         ids=["off", "unknown", "unset", "string-false"])
@pytest.mark.parametrize("over", [API_OVERRIDE, NO_DEFAULT_CHAIN], ids=["API_MIDDLEWARES", "no-default-chain"])
def test_no_warning_when_crowdsec_is_off_or_unknown(tmp_path, vault, over):
    proc = _run(tmp_path, "prod", over, **vault)
    assert proc.returncode == 0, proc.stdout
    assert MARK not in proc.stdout


def test_the_three_env_playbooks_carry_the_same_check():
    def norm(env):
        return yaml.safe_dump(_tasks(env))
    assert norm("dev") == norm("staging") == norm("prod")

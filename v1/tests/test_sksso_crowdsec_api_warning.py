"""The sksso deploy warns when CrowdSec is on and the SSO API routes carry no bouncer.

The SSO machine router (sksso-server-api) gets the bouncer through the default
chains. `sksso.API_MIDDLEWARES` (a whole replacement), a `router_middlewares` with
no default chain in it, or none at all (no -api router) can leave it out. The
bouncer is not forced (a middleware the edge does not define disables the router),
so the deploy says so.

Vaults are per role: the sksso play sees only the sksso vault. CrowdSec state is
therefore read from what the edge rendered,
`<config root>/skfence-<env>|skfenceha-<env>/dynamic/middlewares.yml`: on when its
`default-no-error-pages` chain holds `crowdsec-bouncer@file`. The tests give the play
the sksso vault only, plus that file written from the REAL edge templates.

The check only reads: it never fails the play (a missing compose or edge file, an
unparseable edge file, also under --check) and prints nothing unless the warning
applies. The four tasks are lifted out of deploy_sksso-<env>.yml as they are and
run on localhost under ansible-playbook against the compose file the real
template renders.
"""
import os
import pathlib
import shutil
import subprocess

import pytest
import yaml

import test_default_no_error_pages_bouncer as bt
import test_error_pages_api_paths as ep

V1 = pathlib.Path(__file__).resolve().parents[1]
SKSSO = V1 / "ansible/optional/sksso"
ENVS = ["dev", "staging", "prod"]
NAMES = ["Read the rendered {{ app }} compose file for the CrowdSec check",
         "Look for the edge's rendered middlewares for the CrowdSec check",
         "Read the edge's rendered middlewares for the CrowdSec check",
         "Warn when CrowdSec is on and the SSO API routes carry no bouncer"]
MARK = "WARNING: CrowdSec is enabled on the edge"

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="needs ansible-playbook")


def _tasks(env):
    plays = yaml.safe_load((SKSSO / f"deploy_sksso-{env}.yml").read_text())
    play = next(p for p in plays if isinstance(p, dict) and p.get("hosts") == "selected_manager_group")
    by_name = {t.get("name"): t for t in play["tasks"]}
    assert all(n in by_name for n in NAMES), "the CrowdSec check tasks are missing"
    order = [t.get("name") for t in play["tasks"]]
    assert order.index("Process {{ app }} Docker Compose template") < order.index(NAMES[0])
    assert [order.index(n) for n in NAMES] == sorted(order.index(n) for n in NAMES)
    assert order.index(NAMES[-1]) < order.index("Deploy {{ app }} stack")
    tasks = [by_name[n] for n in NAMES]
    # the check must never fail the play
    for t in tasks[:3]:
        assert t.get("failed_when") is False, t["name"]
    assert tasks[3].get("ignore_errors") is True
    return tasks


def edge_file(tmp, env, flavour="skfenceha", crowdsec=True, shared_chains=True):
    """Write what the real edge template renders into <root>/<flavour>-<env>/dynamic/."""
    if flavour == "skfence":
        mw = bt.fence(CROWDSEC_ENABLED=crowdsec, SHARED_CHAINS_ENABLED=shared_chains)
    else:
        mw = bt.fenceha(CROWDSEC_ENABLED=crowdsec)
    d = tmp / "cfg" / f"{flavour}-{env}" / "dynamic"
    d.mkdir(parents=True)
    (d / "middlewares.yml").write_text(yaml.safe_dump({"http": {"middlewares": mw}}))


def _run(tmp, env, over, check=False, compose=True):
    cf = tmp / "sksso.yml"
    if compose:
        cf.write_text(ep.render("sksso", env, **over))
    pb = tmp / "pb.yml"
    # The sksso vault only: no skfence or skfenceha vars, as in the real play.
    pb.write_text(yaml.safe_dump([{
        "hosts": "localhost", "gather_facts": False, "connection": "local",
        "vars": {"app": "sksso", "env": env, "sksso": {}, "sksso_compose_file": str(cf),
                 "sksso_edge_config_root": str(tmp / "cfg")},
        "tasks": _tasks(env)}]))
    e = {**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_RETRY_FILES_ENABLED": "False",
         "ANSIBLE_LOCALHOST_WARNING": "False", "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False"}
    cmd = ["ansible-playbook", "-i", "localhost,", str(pb)] + (["--check"] if check else [])
    return subprocess.run(cmd, env=e, capture_output=True, text=True, timeout=180)


API_OVERRIDE = {"router_middlewares": ["default@file"], "API_MIDDLEWARES": "my-mw@file,default-security-headers@file"}
NO_DEFAULT_CHAIN = {"router_middlewares": ["my-mw@file", "default-security-headers@file"]}
NO_API_ROUTER = {}


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("flavour", ["skfenceha", "skfence"])
@pytest.mark.parametrize("over", [API_OVERRIDE, NO_DEFAULT_CHAIN], ids=["API_MIDDLEWARES", "no-default-chain"])
def test_warns_for_each_override_when_the_edge_rendered_the_bouncer(tmp_path, env, flavour, over):
    edge_file(tmp_path, env, flavour)
    proc = _run(tmp_path, env, over)
    assert proc.returncode == 0, proc.stdout
    assert MARK in proc.stdout
    assert "carries no CrowdSec bouncer" in proc.stdout


def test_warns_on_a_skfence_edge_with_crowdsec_on_and_no_shared_chains(tmp_path):
    """SHARED_CHAINS_ENABLED off: default-no-error-pages does not exist, but `default` has the bouncer."""
    edge_file(tmp_path, "prod", "skfence", shared_chains=False)
    mw = yaml.safe_load((tmp_path / "cfg/skfence-prod/dynamic/middlewares.yml").read_text())["http"]["middlewares"]
    assert "default-no-error-pages" not in mw and "crowdsec-bouncer@file" in mw["default"]["chain"]["middlewares"]
    proc = _run(tmp_path, "prod", NO_API_ROUTER)
    assert proc.returncode == 0, proc.stdout
    assert MARK in proc.stdout
    assert "renders no API router" in proc.stdout


def test_no_warning_on_a_skfence_edge_without_shared_chains_and_without_crowdsec(tmp_path):
    edge_file(tmp_path, "prod", "skfence", crowdsec=False, shared_chains=False)
    proc = _run(tmp_path, "prod", NO_API_ROUTER)
    assert proc.returncode == 0, proc.stdout
    assert MARK not in proc.stdout


def test_warns_when_sksso_renders_no_api_router_at_all(tmp_path):
    edge_file(tmp_path, "prod")
    proc = _run(tmp_path, "prod", NO_API_ROUTER)
    assert proc.returncode == 0, proc.stdout
    assert MARK in proc.stdout
    assert "renders no API router" in proc.stdout


@pytest.mark.parametrize("over", [
    {"router_middlewares": ["default@file"]},
    {"router_middlewares": ["default-no-crowdsec@file"]},
    {"router_middlewares": ["upload-chain-no-crowdsec@file"]},
    {"router_middlewares": ["crowdsec-bouncer@file", "default-no-crowdsec@file"]},
    {"router_middlewares": ["default@file"], "API_MIDDLEWARES": "default-no-error-pages@file"},
    {"router_middlewares": ["my-mw@file"], "API_MIDDLEWARES": "crowdsec-bouncer@file,my-mw@file"},
    # an override that names a chain carrying the bouncer, flattened against the real edge file
    {"router_middlewares": ["my-mw@file"], "API_MIDDLEWARES": "default@file"},
], ids=["default", "no-crowdsec", "upload", "explicit-bouncer", "override-with-chain", "override-with-bouncer",
        "override-with-default"])
def test_no_warning_when_the_api_chain_carries_the_bouncer(tmp_path, over):
    edge_file(tmp_path, "prod")
    proc = _run(tmp_path, "prod", over)
    assert proc.returncode == 0, proc.stdout
    assert MARK not in proc.stdout


@pytest.mark.parametrize("over", [API_OVERRIDE, NO_DEFAULT_CHAIN, NO_API_ROUTER],
                         ids=["API_MIDDLEWARES", "no-default-chain", "no-api-router"])
def test_no_warning_when_the_edge_rendered_no_bouncer(tmp_path, over):
    edge_file(tmp_path, "prod", crowdsec=False)
    proc = _run(tmp_path, "prod", over)
    assert proc.returncode == 0, proc.stdout
    assert MARK not in proc.stdout


@pytest.mark.parametrize("over", [API_OVERRIDE, NO_DEFAULT_CHAIN, NO_API_ROUTER],
                         ids=["API_MIDDLEWARES", "no-default-chain", "no-api-router"])
def test_no_warning_when_there_is_no_edge_file(tmp_path, over):
    proc = _run(tmp_path, "prod", over)
    assert proc.returncode == 0, proc.stdout
    assert MARK not in proc.stdout


@pytest.mark.parametrize("check", [False, True], ids=["run", "check"])
def test_a_missing_compose_file_leaves_the_play_at_rc_0(tmp_path, check):
    edge_file(tmp_path, "prod")
    proc = _run(tmp_path, "prod", API_OVERRIDE, check=check, compose=False)
    assert proc.returncode == 0, proc.stdout
    assert "failed=0" in proc.stdout
    assert MARK not in proc.stdout


@pytest.mark.parametrize("check", [False, True], ids=["run", "check"])
def test_a_missing_edge_file_leaves_the_play_at_rc_0(tmp_path, check):
    proc = _run(tmp_path, "prod", API_OVERRIDE, check=check)
    assert proc.returncode == 0, proc.stdout
    assert "failed=0" in proc.stdout
    assert MARK not in proc.stdout


def test_an_unparseable_edge_file_leaves_the_play_at_rc_0_and_silent(tmp_path):
    d = tmp_path / "cfg" / "skfenceha-prod" / "dynamic"
    d.mkdir(parents=True)
    (d / "middlewares.yml").write_text("http: [unclosed\n  - : :\n")
    proc = _run(tmp_path, "prod", API_OVERRIDE)
    assert proc.returncode == 0, proc.stdout
    assert MARK not in proc.stdout


@pytest.mark.parametrize("env", ENVS)
def test_the_check_writes_nothing(tmp_path, env):
    edge_file(tmp_path, env)
    before = sorted(p.name for p in tmp_path.rglob("*"))
    proc = _run(tmp_path, env, API_OVERRIDE)
    after = sorted(p.name for p in tmp_path.rglob("*") if p.name not in ("sksso.yml", "pb.yml"))
    assert proc.returncode == 0
    assert [n for n in after if n not in before] == []


def test_the_three_env_playbooks_carry_the_same_check():
    def norm(env):
        return yaml.safe_dump(_tasks(env))
    assert norm("dev") == norm("staging") == norm("prod")

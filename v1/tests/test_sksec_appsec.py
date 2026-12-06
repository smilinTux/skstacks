"""sksec.APPSEC_ENABLED: the CrowdSec AppSec (WAF) component behind the
Traefik bouncer plugin (sksec README "AppSec (WAF)").

Knob on, three files change and nothing else:
- acquis.yaml gains a second document, `source: appsec` listening on
  0.0.0.0:7422 inside the container with the appsec_configs list;
- sksec.env appends the AppSec collections to COLLECTIONS (installed at
  container start like the others), the generic rules only with
  APPSEC_GENERIC_RULES;
- the Traefik dynamic sksec.yml turns crowdsecAppsecEnabled on against the
  crowdsec service on 7422, and sets the three crowdsecAppsec*Block options
  to false (the plugin defaults them to true, which would fail closed).
The compose file is untouched: no published port, still one stop-first
crowdsec task.

Knob off (unset or false), every rendered file is byte-identical to the
render before the knob existed (v1/tests/fixtures/sksec_bouncer_baseline,
acquis.yaml captured from the tree before this change). Rendered through
REAL Ansible (render/render_playbooks.py), like test_sksec_bouncer_knobs.py.
"""
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml

from image_pins import normalize_images

sys.path.insert(0, str(Path(__file__).resolve().parent / "render"))
import render_playbooks as rp  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")

BASELINE = Path(__file__).resolve().parent / "fixtures" / "sksec_bouncer_baseline"
VENDOR_CONFIG = (Path(__file__).resolve().parents[1]
                 / "ansible/shared/third_party/crowdsec-bouncer-traefik-plugin/src/pkg/configuration/configuration.go")
BASE = rp.load_vars(rp.VARS / "sksec.example.yml")["sksec"]
SET = rp.load_vars(rp.VARS / "sksec.set.yml")["sksec"]
ON = {"APPSEC_ENABLED": True}
VPATCH = "crowdsecurity/appsec-virtual-patching"
GENERIC = "crowdsecurity/appsec-generic-rules"


def render(tmp: Path, vault: dict, env: str = "prod") -> tuple[dict, Path]:
    """Render deploy_sksec-<env>.yml; returns (result, the whole output root)."""
    work = tmp / "work"
    if not (work / "ansible").exists():
        shutil.copytree(rp.ANSIBLE, work / "ansible")
        for task_file in (work / "ansible").glob("**/tasks/*.yml"):
            if task_file.name != "select_vault_file.yml":
                rp.rewrite_task_file(task_file)
    vars_dir = tmp / "vars"
    vars_dir.mkdir(exist_ok=True)
    (vars_dir / "sksec.example.yml").write_text(yaml.safe_dump({"sksec": vault}))
    run_dir = work / f"sksec-{env}-base"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    saved = rp.VARS
    rp.VARS = vars_dir
    try:
        pb = work / "ansible" / "core" / "sksec" / f"deploy_sksec-{env}.yml"
        res = rp.run_one(work, "core", "sksec", env, pb, "base")
    finally:
        rp.VARS = saved
    res["log"] = (run_dir / "ansible.log").read_text() if (run_dir / "ansible.log").exists() else ""
    return res, run_dir / "out"


def ok(tmp, vault, env="prod"):
    res, out = render(tmp, vault, env)
    assert res["status"] == "PASS", (res["findings"], res["log"][-3000:])
    return out


def snapshot(out: Path) -> dict:
    """Every rendered file (path -> bytes), copied out before the next render
    of the same work dir replaces it."""
    return {str(p.relative_to(out)): p.read_bytes() for p in sorted(out.rglob("*")) if p.is_file()}


def files(out, env="prod"):
    return {
        "acquis": out / f"var/data/sksec-{env}/crowdsec/config/acquis.yaml",
        "env": out / f"var/data/config/sksec-{env}/sksec.env",
        "compose": out / f"var/data/config/sksec-{env}/sksec.yml",
        # the render gate's fallback Traefik detection is skfenceha: both dirs
        "dynamic": out / f"var/data/config/skfenceha-{env}/dynamic/sksec.yml",
        "dynamic_acme": out / f"var/data/config/skfenceha-{env}/dynamic_acme/sksec.yml",
    }


def plugin_mw(path):
    mw = yaml.safe_load(path.read_text())["http"]["middlewares"]["crowdsec-bouncer"]
    return mw["plugin"]["crowdsec-bouncer-traefik-plugin"]


def collections(env_path):
    line = next(x for x in env_path.read_text().splitlines() if x.startswith("COLLECTIONS="))
    return line[len("COLLECTIONS="):].split(" ")


# ------------------------------------------------------------ knob off

@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
@pytest.mark.parametrize("pas", ["base", "set"])
def test_knob_unset_renders_byte_identical(tmp_path, env, pas):
    vault = BASE if pas == "base" else rp.deep_merge(BASE, SET)
    f = files(ok(tmp_path, vault, env), env)
    assert f["acquis"].read_text() == (BASELINE / "acquis.yaml").read_text()
    assert f["env"].read_text() == (BASELINE / f"{env}-{pas}-sksec.env").read_text()
    assert normalize_images(f["compose"].read_text()) == normalize_images(
        (BASELINE / f"{env}-{pas}-plugin-sksec.yml").read_text())
    for d in ("dynamic", "dynamic_acme"):
        assert f[d].read_text() == (BASELINE / f"{env}-{pas}-plugin-dynamic-sksec.yml").read_text(), d


def test_knob_false_renders_every_file_identical_to_unset(tmp_path):
    """APPSEC_ENABLED: false with every other AppSec knob set changes no
    rendered file at all (not just the four with baselines)."""
    unset = snapshot(ok(tmp_path, rp.deep_merge(BASE, SET)))
    off = snapshot(ok(tmp_path, rp.deep_merge(BASE, SET) | {
        "APPSEC_ENABLED": False, "APPSEC_GENERIC_RULES": True, "APPSEC_BODY_LIMIT": 0,
        "APPSEC_CONFIGS": ["crowdsecurity/virtual-patching"]}))
    assert set(off) == set(unset)
    for path in unset:
        assert off[path] == unset[path], path


# ------------------------------------------------------------- knob on

def test_knob_on_renders_appsec(tmp_path):
    f = files(ok(tmp_path, BASE | ON))

    docs = list(yaml.safe_load_all(f["acquis"].read_text()))
    assert len(docs) == 2
    # the Traefik log acquisition is unchanged, byte for byte, ahead of it
    assert f["acquis"].read_text().startswith((BASELINE / "acquis.yaml").read_text() + "---\n")
    assert docs[1] == {"source": "appsec", "listen_addr": "0.0.0.0:7422",
                       "appsec_configs": ["crowdsecurity/virtual-patching"], "labels": {"type": "appsec"}}

    # virtual patching only; the generic rules are opt-in
    assert collections(f["env"]) == ["crowdsecurity/traefik", "crowdsecurity/linux", VPATCH]
    # nothing else in sksec.env moves
    base_env = (BASELINE / "prod-base-sksec.env").read_text().splitlines()
    on_env = f["env"].read_text().splitlines()
    assert [x for x in on_env if not x.startswith("COLLECTIONS=")] == [
        x for x in base_env if not x.startswith("COLLECTIONS=")]

    for d in ("dynamic", "dynamic_acme"):
        p = plugin_mw(f[d])
        assert p["crowdsecAppsecEnabled"] is True
        assert p["crowdsecAppsecHost"] == "sksec-dev_crowdsec:7422"  # APP_ENV dev in the example vault
        assert p["crowdsecLapiHost"] == "sksec-dev_crowdsec:8080"
        assert p["crowdsecAppsecFailureBlock"] is False
        assert p["crowdsecAppsecUnreachableBlock"] is False
        assert p["crowdsecAppsecUnreadableBodyBlock"] is False
        assert "crowdsecAppsecBodyLimit" not in p  # plugin default unless set
        assert "crowdsecAppsecKey" not in p and "crowdsecAppsecKeyFile" not in p  # reuses the LAPI key file
        assert p["crowdsecMode"] == "stream" and p["updateMaxFailure"] == -1

    # the compose file is untouched: no published port, one stop-first task
    assert normalize_images(f["compose"].read_text()) == normalize_images(
        (BASELINE / "prod-base-plugin-sksec.yml").read_text())
    crowdsec = yaml.safe_load(f["compose"].read_text())["services"]["crowdsec"]
    assert "ports" not in crowdsec
    assert crowdsec["deploy"]["replicas"] == 1 and crowdsec["deploy"]["update_config"]["order"] == "stop-first"


def test_appsec_host_follows_crowdsec_agent_host(tmp_path):
    f = files(ok(tmp_path, BASE | ON | {"CROWDSEC_AGENT_HOST": "sksec-prod_crowdsec:8080"}))
    assert plugin_mw(f["dynamic"])["crowdsecAppsecHost"] == "sksec-prod_crowdsec:7422"


def test_generic_rules_body_limit_and_configs(tmp_path):
    f = files(ok(tmp_path, BASE | ON | {
        "APPSEC_GENERIC_RULES": True, "APPSEC_BODY_LIMIT": 1048576,
        # an instance that already lists a collection (bare name) gets it once
        "COLLECTIONS": "crowdsecurity/traefik appsec-virtual-patching",
        "APPSEC_CONFIGS": ["crowdsecurity/appsec-default", "example/extra-config"]}))
    assert collections(f["env"]) == ["crowdsecurity/traefik", VPATCH, GENERIC]
    assert plugin_mw(f["dynamic"])["crowdsecAppsecBodyLimit"] == 1048576
    docs = list(yaml.safe_load_all(f["acquis"].read_text()))
    assert docs[1]["appsec_configs"] == ["crowdsecurity/appsec-default", "example/extra-config"]


def test_generic_rules_default_to_appsec_default(tmp_path):
    """With the generic rules installed, the default is the hub's appsec-default."""
    f = files(ok(tmp_path, BASE | ON | {"APPSEC_GENERIC_RULES": True}))
    docs = list(yaml.safe_load_all(f["acquis"].read_text()))
    assert docs[1]["appsec_configs"] == ["crowdsecurity/appsec-default"]


def test_appsec_default_without_generic_rules_is_refused(tmp_path):
    """crowdsecurity/appsec-default names crowdsecurity/experimental-* out of
    band, and only crowdsecurity/appsec-generic-rules installs those: crowdsec
    1.8 exits at start ("no appsec-rules found for pattern
    crowdsecurity/experimental-*"). Seen on a production estate, v2.26.40."""
    res, _ = render(tmp_path, BASE | ON | {"APPSEC_CONFIGS": ["crowdsecurity/appsec-default"]})
    assert res["status"] == "FAIL"
    assert "crowdsecurity/appsec-default" in res["log"] and "APPSEC_GENERIC_RULES true" in res["log"], res["log"][-2000:]


def test_body_limit_zero_is_passed(tmp_path):
    """0 is a real value (send no body), not "unset"."""
    f = files(ok(tmp_path, BASE | ON | {"APPSEC_BODY_LIMIT": 0}))
    assert plugin_mw(f["dynamic"])["crowdsecAppsecBodyLimit"] == 0


def test_rendered_option_names_exist_in_the_vendored_plugin():
    """Every crowdsecAppsec* key the template can write is a real option of
    the vendored plugin (a typo is silently ignored by Traefik), and the
    plugin's defaults for the three Block options are the fail-closed true
    this role overrides."""
    src = VENDOR_CONFIG.read_text()
    tpl = (Path(__file__).resolve().parents[1]
           / "ansible/core/sksec/src/config/sksec/sksec-dynamic.yml.j2").read_text()
    for key in ("crowdsecAppsecEnabled", "crowdsecAppsecHost", "crowdsecAppsecFailureBlock",
                "crowdsecAppsecUnreachableBlock", "crowdsecAppsecUnreadableBodyBlock", "crowdsecAppsecBodyLimit"):
        assert f"{key}:" in tpl, key
        assert f'json:"{key},omitempty"' in src, key
    for field in ("CrowdsecAppsecFailureBlock", "CrowdsecAppsecUnreachableBlock", "CrowdsecAppsecUnreadableBodyBlock"):
        assert re.search(rf"\b{field}:\s+true,", src), field


# ----------------------------------------------------------- refusals

@pytest.mark.parametrize("over", [
    {"APPSEC_ENABLED": "maybe"},
    {"APPSEC_ENABLED": 1},
    {"APPSEC_GENERIC_RULES": "sometimes"},
    {"APPSEC_ENABLED": True, "APPSEC_BODY_LIMIT": -1},
    {"APPSEC_ENABLED": True, "APPSEC_BODY_LIMIT": "10M"},
    {"APPSEC_ENABLED": True, "APPSEC_CONFIGS": "crowdsecurity/appsec-default"},
    {"APPSEC_ENABLED": True, "APPSEC_CONFIGS": ["appsec-default"]},
    {"APPSEC_ENABLED": True, "BOUNCER_MODE": "forwardauth"},
])
def test_invalid_knobs_stop_the_play(tmp_path, over):
    res, _ = render(tmp_path, BASE | over)
    assert res["status"] == "FAIL"
    assert "sksec.APPSEC_ENABLED and sksec.APPSEC_GENERIC_RULES must be" in res["log"], res["log"][-2000:]

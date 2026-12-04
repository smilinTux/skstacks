"""sk-estate init: the sksec vault carries every key the sksec templates read without a default.

`deploy_sksec-prod.yml` renders the sksec templates with the role vault as `sksec`. A key a
template reads with no `default` fails the play ("object of type 'dict' has no attribute ...")
when the starter vault leaves it out. These tests render every template the playbook uses
against the vault each profile produces, with StrictUndefined, so a missing key fails here.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import jinja2
import pytest
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sk_estate_testkit as kit  # noqa: E402
from sk_estate import answers, instance  # noqa: E402

SRC = HERE.parent / "v1" / "ansible" / "core" / "sksec" / "src"
VAULT_REL = "v1/ansible/core/group_vars/prod/sksec-prod_vault.yml"
KEY = "test-bouncer-key-not-real"

PROFILES = {
    "tunnel": {},
    "tailnet": {"profile": "tailnet"},
    "direct": {"profile": "direct", "tailscale": {"enabled": False}, "public_address": {"ipv4": "192.0.2.10"}},
}

# The keys the templates read with no default, with the documented starter values.
REQUIRED = {
    "APP_ENV": "prod", "GID": "1000", "COLLECTIONS": "crowdsecurity/linux crowdsecurity/traefik",
    "LOG_LEVEL": "info", "LOG_FORMAT": "json",
    "CROWDSEC_CPU_LIMIT": "0.5", "CROWDSEC_MEMORY_LIMIT": "512M",
    "CROWDSEC_CPU_RESERVATION": "0.1", "CROWDSEC_MEMORY_RESERVATION": "128M",
    "BOUNCER_CPU_LIMIT": "0.25", "BOUNCER_MEMORY_LIMIT": "256M",
    "BOUNCER_CPU_RESERVATION": "0.05", "BOUNCER_MEMORY_RESERVATION": "64M",
    "HEALTH_CHECK_INTERVAL": "30s", "HEALTH_CHECK_TIMEOUT": "5s",
    "HEALTH_CHECK_RETRIES": "3", "HEALTH_CHECK_START_PERIOD": "10s",
    "LOG_MAX_SIZE": "10m", "LOG_MAX_FILES": "3",
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    kit.install_fake_vault(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_VAULT_LOG", str(tmp_path / "vault-argv.log"))
    return tmp_path


def starter_vault(tmp, profile, **over):
    inst = tmp / f"estate-{profile}"
    ans = answers.load(kit.write_answers(tmp, **PROFILES[profile], **over), env={})
    instance.init_instance(inst, ans, "skstacks-v2.26.39", hooks=kit.hooks(kit.FakeGit()))
    return inst, kit.decrypt(inst / VAULT_REL)["sksec"]


def jenv():
    j = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True)
    j.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).strip().lower() in ("true", "yes", "on", "1")
    return j


def render_all(sksec):
    """Every sksec role template the playbook renders, as {relative path: text}."""
    out = {}
    for path in sorted(SRC.rglob("*.j2")):
        out[str(path.relative_to(SRC))] = jenv().from_string(path.read_text()).render(
            env="prod", app="sksec", sksec=sksec, domain="example.com", cluster_name="estate",
            traefik_service_name="skfence", computed_bouncer_key=KEY)
    return out


@pytest.mark.parametrize("profile", sorted(PROFILES))
def test_starter_sksec_vault_renders_every_template_strictly(env, profile):
    _, sksec = starter_vault(env, profile)
    rendered = render_all(sksec)  # StrictUndefined: any key read without a default raises here
    for key, value in REQUIRED.items():
        assert sksec[key] == value, key
    assert len(rendered) >= 6, sorted(rendered)  # not vacuous: the whole template set was found and rendered
    text = rendered["config/sksec/sksec.env.j2"]
    for line in ("APP_ENV=prod", "GID=1000", "LOG_LEVEL=info", "LOG_FORMAT=json", "LOG_MAX_SIZE=10m",
                 "LOG_MAX_FILES=3", "CROWDSEC_MEMORY_LIMIT=512M", "HEALTH_CHECK_START_PERIOD=10s",
                 "COLLECTIONS=crowdsecurity/linux crowdsecurity/traefik"):
        assert line in text.splitlines(), line
    compose = yaml.safe_load(rendered["config/sksec/sksec.yml.j2"])
    crowdsec = compose["services"]["crowdsec"]
    assert crowdsec["logging"]["options"] == {"max-size": "10m", "max-file": "3"}
    assert crowdsec["deploy"]["resources"]["limits"] == {"cpus": "0.5", "memory": "512M"}
    assert "APP_ENV=prod" in rendered["config/sksec/sksec.sh.env.j2"].splitlines()


def test_forwardauth_mode_renders_strictly_too(env):
    inst, _ = starter_vault(env, "tunnel")
    est = yaml.safe_load((inst / "estate.yml").read_text())
    est["overrides"] = {"sksec": {"BOUNCER_MODE": "forwardauth"}}
    (inst / "estate.yml").write_text(yaml.safe_dump(est))
    instance.init_instance(inst, answers.load(env / "answers.yml", env={}), None, hooks=kit.hooks())
    sksec = kit.decrypt(inst / VAULT_REL)["sksec"]
    assert sksec["BOUNCER_MODE"] == "forwardauth"
    compose = yaml.safe_load(render_all(sksec)["config/sksec/sksec.yml.j2"])
    assert compose["services"]["bouncer-traefik"]["deploy"]["resources"]["limits"] == {"cpus": "0.25", "memory": "256M"}


def test_estate_overrides_win_over_the_starter_defaults(env):
    inst, _ = starter_vault(env, "tunnel")
    est = yaml.safe_load((inst / "estate.yml").read_text())
    est["overrides"] = {"sksec": {"LOG_MAX_SIZE": "50m", "CROWDSEC_MEMORY_LIMIT": "1G"}}
    (inst / "estate.yml").write_text(yaml.safe_dump(est))
    instance.init_instance(inst, answers.load(env / "answers.yml", env={}), None, hooks=kit.hooks())
    sksec = kit.decrypt(inst / VAULT_REL)["sksec"]
    assert sksec["LOG_MAX_SIZE"] == "50m" and sksec["CROWDSEC_MEMORY_LIMIT"] == "1G"
    assert sksec["LOG_MAX_FILES"] == "3"
    assert "LOG_MAX_SIZE=50m" in render_all(sksec)["config/sksec/sksec.env.j2"].splitlines()


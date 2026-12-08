"""sksso `SSO_LABEL`: the one DNS label of the login host (default `sso`).

Unset renders byte-identical to before. Set, every template that names the login host
(router rules, CSRF origins, CapAuth issuer default, deploy script messages) uses it.
"""
import json
import pathlib

import jinja2
import pytest

APP = pathlib.Path(__file__).resolve().parents[1] / "ansible/optional/sksso"
CFG = APP / "src/config/sksso"
FILES = {
    "yml": CFG / "sksso.yml.j2",
    "env": CFG / "sksso.env.j2",
    "capauth": CFG / "capauth-oidc-clients.json.j2",
    "deploy": APP / "src/sksso/deploy.j2",
}


def render(name, env="prod", **over):
    sk = {"CLUSTERNAME": "demo", "DOMAIN": "example.test", "CLOUDFLARED": True, "postgres_user": "u",
          "postgres_password": "p", "authentik_secret_key": "k", "CAPAUTH_CLIENT_SECRET": "s", **over}
    e = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True)
    e.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("yes", "true", "1", "on")
    e.filters["to_json"] = json.dumps
    return e.from_string(FILES[name].read_text()).render(app="sksso", env=env, sksso=sk)


@pytest.mark.parametrize("name", sorted(FILES))
@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_unset_or_default_renders_byte_identical(name, env):
    assert render(name, env) == render(name, env, SSO_LABEL="sso")
    assert "sso" in render(name, env)


@pytest.mark.parametrize("name", sorted(FILES))
@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_a_label_replaces_the_login_host_everywhere(name, env):
    out = render(name, env, SSO_LABEL="mylogin")
    suffix = "" if env == "prod" else f"-{env}"
    assert f"mylogin{suffix}." in out
    assert f"`sso{suffix}." not in out and f"//sso{suffix}." not in out and f'"sso{suffix}.' not in out
    assert f"sso{suffix}.example.test" not in out


def test_the_router_rules_carry_the_label():
    out = render("yml", SSO_LABEL="mylogin")
    assert "Host(`mylogin.${BASE_DOMAIN}`)" in out and "Host(`sso." not in out


def test_documented():
    assert "SSO_LABEL" in (APP / "README.md").read_text()

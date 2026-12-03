"""skfence renders exactly as before when no SSO gate knob is set (rule 8).

The SSO gate knobs (SSO_MIDDLEWARE_ENABLED, DASHBOARD_AUTH_MODE and the
dashboard knobs, DASHBOARD_CLIENT_CIDRS, PRIVATE_CLIENT_CIDRS,
DROP_FORWARDED_HEADERS, SHARED_CHAINS_ENABLED, SECURITY_HEADERS,
EXTRA_NETWORKS) changed four skfence templates. A frozen copy of those four
templates, as they were before the change, lives in
v1/tests/fixtures/skfence-legacy/. This test renders the frozen copy and the
current template from the SAME vars and asserts the output is byte-identical
for every combination of the pre-existing knobs, with the new knobs unset or
set to their defaults.

A later change that alters legacy rendering ON PURPOSE (with an instance
action in the CHANGELOG) updates the frozen copy in the same PR.
"""
import functools
import pathlib

import jinja2
import pytest

V1 = pathlib.Path(__file__).resolve().parents[1]
CFG = V1 / "ansible/core/skfence/src/config/skfence"
LEGACY = V1 / "tests/fixtures/skfence-legacy"
TEMPLATES = ["dynamic-middlewares.yml.j2", "routers.yml.j2", "traefik.yml.j2", "skfence.yml.j2"]


class _Result:
    stdout = "abc123nodeid"


def _ansible_bool(value):
    """Ansible's bool filter, which skfence's templates already use."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("yes", "on", "1", "true", "y", "t")


@functools.lru_cache(maxsize=None)
def _template(path):
    j = jinja2.Environment(trim_blocks=True, keep_trailing_newline=True,
                           undefined=jinja2.ChainableUndefined)
    j.filters["bool"] = _ansible_bool
    return j.from_string(path.read_text())


def _render(path, env, skfence):
    return _template(path).render(
        env=env, app="skfence", domain="example.test", cluster_name="demo",
        NODE_HOSTNAME="web-01", skfence=skfence,
        skfence_build_node=_Result(),
        traefik_crowdsec_plugin_bundle="crowdsec-bouncer-traefik-plugin-v0.0.0")


# Pre-existing knobs, each with an unset value and a set value.
EXISTING = {
    "ACME_ENABLED": [None, True],
    "DASHBOARD_AUTH_HASH": [None, "admin:$2y$05$fakefakefakefakefakefake"],
    "CROWDSEC_ENABLED": [None, True],
    "TRUSTED_PROXIES": [None, ["192.0.2.0/24"]],
    "DASHBOARD_HOST": [None, "traefik.example.test"],
    "CROWDSEC_PLUGIN_ENABLED": [None, False],
    "RESPONDING_TIMEOUTS": [None, {"readTimeout": "600s"}],
    "FORWARDING_TIMEOUTS": [None, {"responseHeaderTimeout": "600s"}],
}

# The new knobs at their documented defaults, and settings that must not
# change anything while the mode is legacy.
NEW_AT_DEFAULT = [
    {},
    {"SSO_MIDDLEWARE_ENABLED": False, "SHARED_CHAINS_ENABLED": False,
     "DASHBOARD_CLIENT_CIDRS": [], "PRIVATE_CLIENT_CIDRS": [],
     "DROP_FORWARDED_HEADERS": [], "EXTRA_NETWORKS": [], "SKAPP_ROUTES_ENABLED": False},
    {"DASHBOARD_AUTH_MODE": "legacy"},
    {"DASHBOARD_AUTH_MODE": ""},
    {"DASHBOARD_CLIENT_CIDRS": None, "PRIVATE_CLIENT_CIDRS": None,
     "DROP_FORWARDED_HEADERS": None, "EXTRA_NETWORKS": None},
    # Only read in the sso, basic and lan modes.
    {"DASHBOARD_SSO_MIDDLEWARE": "authentik@file", "DASHBOARD_AUTH_REALM": "Edge",
     "DASHBOARD_FALLBACK_ALLOW_CIDRS": ["192.0.2.0/24"]},
    {"SSO_MIDDLEWARE_ENABLED": "false", "SHARED_CHAINS_ENABLED": "no"},
]


def _existing_combos():
    """All unset, all set, each one set alone, and each one unset alone."""
    unset = {k: v[0] for k, v in EXISTING.items()}
    full = {k: v[1] for k, v in EXISTING.items()}
    combos = [unset, full]
    for k in EXISTING:
        combos.append({**unset, k: full[k]})
        combos.append({**full, k: unset[k]})
    for c in combos:
        yield {k: v for k, v in c.items() if v is not None}


def test_fixture_holds_exactly_the_changed_templates():
    assert sorted(p.name for p in LEGACY.iterdir()) == sorted(TEMPLATES)
    for name in TEMPLATES:
        assert (CFG / name).is_file(), name


@pytest.mark.parametrize("name", TEMPLATES)
@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_no_new_knob_renders_byte_identical_to_the_frozen_templates(name, env):
    old_t, new_t = LEGACY / name, CFG / name
    checked = 0
    for existing in _existing_combos():
        old = _render(old_t, env, dict(existing))
        for extra in NEW_AT_DEFAULT:
            new = _render(new_t, env, {**existing, **extra})
            assert new == old, f"{name} {env} {existing} {extra}"
            checked += 1
    assert checked == (2 + 2 * len(EXISTING)) * len(NEW_AT_DEFAULT)


@pytest.mark.parametrize("name", TEMPLATES)
def test_a_new_knob_does_change_the_render(name):
    """Guards the test above against comparing a template with itself."""
    knob = {
        "dynamic-middlewares.yml.j2": {"SSO_MIDDLEWARE_ENABLED": True},
        "routers.yml.j2": {"DASHBOARD_CLIENT_CIDRS": ["192.0.2.0/24"]},
        "traefik.yml.j2": {"DROP_FORWARDED_HEADERS": ["X-Forwarded-Uri"]},
        "skfence.yml.j2": {"EXTRA_NETWORKS": [{"name": "cloud-door-prod", "subnet": "172.16.196.0/24"}]},
    }[name]
    assert _render(CFG / name, "prod", knob) != _render(LEGACY / name, "prod", {})

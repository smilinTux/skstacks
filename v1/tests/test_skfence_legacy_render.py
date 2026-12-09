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

One change since then is on purpose (v2.26.40, an instance action in the
CHANGELOG): with no dashboard hash the dashboard is LAN only instead of open.
The frozen copy is NOT edited for it: it still records what existing estates
rendered. The comparison applies exactly that change to the frozen render
(skfence_legacy_support.intended_render) and asserts every other byte is
unchanged (plus the stack file's one header comment line on the hash, which
described the open dashboard); test_the_intended_change_is_exactly_the_dashboard_gate
pins the change itself. A later change that alters legacy rendering ON PURPOSE adds
its own step to intended_render in the same PR.
"""
import difflib
import functools
import pathlib

import jinja2
import pytest

from skfence_legacy_support import DEFAULT_FALLBACK, ERROR_PAGES_SRC_TAG, intended_render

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
        skfence_build_node=_Result(), error_pages_src_tag=ERROR_PAGES_SRC_TAG,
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


# The Traefik socket proxy became read-only (POST 0, only the sections the swarm provider calls).
def ERROR_PAGES_IMAGE_DIFF(env):
    return [f"-    image: skfence-{env}-error-pages:latest", f"+    image: skfence-{env}-error-pages:{ERROR_PAGES_SRC_TAG}"]


SOCKET_PROXY_DIFF = [
    "+      # Read-only: Traefik only reads Swarm state. Only the sections its providers call",
    "+      # are on (swarm provider polls, so EVENTS is off); VERSION is on by default in the proxy image.",
    "+      POST: 0",
    "+      EVENTS: 0",
    "-      CONTAINERS: 1",
    "-      CONFIGS: 1",
    "-      SECRETS: 1",
    "-      VOLUMES: 1",
    "-      SWARM: 1",
    "-      INFO: 1",
    "-      IMAGES: 1",
    "-      POST: 1",
    "+      NETWORKS: 1",
    "-      NETWORKS: 1",
]


@pytest.mark.parametrize("name", TEMPLATES)
@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_no_new_knob_renders_byte_identical_to_the_frozen_templates(name, env):
    old_t, new_t = LEGACY / name, CFG / name
    checked = 0
    for existing in _existing_combos():
        old = _render(old_t, env, dict(existing))
        for extra in NEW_AT_DEFAULT:
            knobs = {**existing, **extra}
            new = _render(new_t, env, knobs)
            assert new == intended_render(name, old, knobs), f"{name} {env} {existing} {extra}"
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
    # against the frozen render with the intended change applied, so the
    # stack file's corrected comment line alone cannot satisfy it
    assert _render(CFG / name, "prod", knob) != intended_render(name, _render(LEGACY / name, "prod", {}), {})


def _diff(old, new):
    return [l for l in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0)
            if not l.startswith(("---", "+++", "@@"))]


@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_the_intended_change_is_exactly_the_dashboard_gate(env):
    """No hash: the only lines that differ from the frozen render are the
    empty traefikAuth chain turned into the LAN allow list, and
    traefikAuth@file on the dashboard router. Pinned line by line so
    intended_render cannot drift into accepting anything else."""
    mw_old = _render(LEGACY / "dynamic-middlewares.yml.j2", env, {})
    mw_new = _render(CFG / "dynamic-middlewares.yml.j2", env, {})
    assert _diff(mw_old, mw_new) == [
        "-    # No dashboard credentials configured (skfence.DASHBOARD_AUTH_HASH is",
        "-    # empty): stub middleware so traefikAuth@file references never fail.",
        "+    # Mode lan, or mode basic or legacy (the default) with no credentials",
        "+    # configured (skfence.DASHBOARD_AUTH_HASH is empty). Fail safe: the",
        "+    # dashboard and API answer only skfence.DASHBOARD_FALLBACK_ALLOW_CIDRS,",
        "+    # never the whole internet.",
        "-      chain:",
        "-        middlewares: []",
        "+      ipAllowList:",
        "+        sourceRange:",
    ] + [f'+          - "{c}"' for c in DEFAULT_FALLBACK]
    r_old = _render(LEGACY / "routers.yml.j2", env, {})
    r_new = _render(CFG / "routers.yml.j2", env, {})
    assert _diff(r_old, r_new) == ["+        - traefikAuth@file"]
    assert _render(CFG / "traefik.yml.j2", env, {}) == _render(LEGACY / "traefik.yml.j2", env, {})
    for knobs in ({}, {"DASHBOARD_AUTH_HASH": "admin:$2y$05$fakefakefakefakefakefake"}):
        s_old = _render(LEGACY / "skfence.yml.j2", env, knobs)
        s_new = _render(CFG / "skfence.yml.j2", env, knobs)
        d = _diff(s_old, s_new)
        assert d[:2] == [
            "-#   - skfence.DASHBOARD_AUTH_HASH (htpasswd string; empty disables dashboard auth)",
            "+#   - skfence.DASHBOARD_AUTH_HASH (htpasswd string; empty: LAN-only dashboard)",
        ], knobs
        # difflib orders the moved NETWORKS line by position; compare the rest as a set
        # the socket proxy env block, plus the error-pages image tag (frozen :latest to the source tag)
        assert sorted(d[2:]) == sorted(SOCKET_PROXY_DIFF + ERROR_PAGES_IMAGE_DIFF(env)), knobs


@pytest.mark.parametrize("name", TEMPLATES)
@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_with_a_hash_every_template_is_still_byte_identical(name, env):
    """The intended change only touches the hashless case (and the stack
    file's one header comment line, pinned above, which is the same for
    every case)."""
    for existing in _existing_combos():
        if "DASHBOARD_AUTH_HASH" not in existing:
            continue
        for extra in NEW_AT_DEFAULT:
            old = _render(LEGACY / name, env, dict(existing))
            if name == "skfence.yml.j2":
                old = intended_render(name, old, {})
            assert _render(CFG / name, env, {**existing, **extra}) == old, f"{name} {env} {existing} {extra}"

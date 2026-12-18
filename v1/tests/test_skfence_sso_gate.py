"""skfence SSO gate knobs, each on and off, in dev, staging and prod.

skfence (the single-node edge) gains what skfenceha already has so sksso can
gate apps on one node: the authentik forward-auth middleware, the dashboard
auth modes, the shared chains other roles' labels name, a header drop list
on the websecure entrypoint, and replaceable security headers. Plus two
knobs for the starter estate: a client address limit on the dashboard
routers and a private-allowlist middleware for tailnet-only routers, and
extra overlay networks for Traefik (a tunnel connector's own network).

Every knob defaults to today's rendering (test_skfence_legacy_render.py).
"""
import functools
import pathlib
import re

import jinja2
import pytest
import yaml

V1 = pathlib.Path(__file__).resolve().parents[1]
CFG = V1 / "ansible/core/skfence/src/config/skfence"
HA_CFG = V1 / "ansible/core/skfenceha/src/config/skfenceha"
ENVS = ["dev", "staging", "prod"]
FALLBACK = ["127.0.0.1/32", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
TAILNET = ["198.51.100.0/24", "2001:db8:100::/48"]
DROP = ["X-Forwarded-Host", "X-Forwarded-Uri", "X-Forwarded-Method", "X-Forwarded-Prefix",
        "X-Forwarded-Port", "X-Forwarded-Server", "X-Real-Ip"]
SHARED_CHAINS = ["default-no-crowdsec", "default-no-error-pages", "default-no-crowdsec-no-error-pages", "error-pages-all",
                 "large-upload-buffering", "upload-chain", "upload-chain-no-crowdsec",
                 "skport-headers", "skai-headers", "skai-chain"]
DASHBOARD_ROUTERS = ["dashboard", "dashboard-redirect-http", "dashboard-redirect-https"]
# Defined outside skfence's middlewares.yml: sksec's dynamic/sksec.yml.
EXTERNAL_MIDDLEWARES = {"crowdsec-bouncer@file"}


def _bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("yes", "on", "1", "true", "y", "t")


@functools.lru_cache(maxsize=None)
def _template(path):
    j = jinja2.Environment(trim_blocks=True, keep_trailing_newline=True,
                           undefined=jinja2.ChainableUndefined)
    j.filters["bool"] = _bool
    return j.from_string(path.read_text())


def _text(name, env="prod", **knobs):
    return _template(CFG / name).render(
        env=env, app="skfence", domain="example.test", cluster_name="demo",
        NODE_HOSTNAME="web-01", skfence=knobs, error_pages_src_tag="src-0123456789ab",
        traefik_crowdsec_plugin_bundle="crowdsec-bouncer-traefik-plugin-v0.0.0")


def mws(env="prod", **knobs):
    return yaml.safe_load(_text("dynamic-middlewares.yml.j2", env, **knobs))["http"]["middlewares"]


def routers(env="prod", **knobs):
    return yaml.safe_load(_text("routers.yml.j2", env, **knobs))["http"]["routers"]


def static(env="prod", **knobs):
    return yaml.safe_load(_text("traefik.yml.j2", env, **knobs))


def stack(env="prod", **knobs):
    return yaml.safe_load(_text("skfence.yml.j2", env, **knobs))


def ha_mws(env="prod", **knobs):
    return yaml.safe_load(_template(HA_CFG / "dynamic-middlewares.yml.j2").render(
        env=env, app="skfenceha", skfenceha=knobs))["http"]["middlewares"]


# --- SSO_MIDDLEWARE_ENABLED -------------------------------------------------

@pytest.mark.parametrize("env", ENVS)
def test_sso_middleware_on_is_skfenceha_authentik_verbatim(env):
    m = mws(env, SSO_MIDDLEWARE_ENABLED=True)["authentik"]
    assert m == ha_mws(env)["authentik"]
    assert m["forwardAuth"]["address"] == f"http://sksso-{env}_server:9000/outpost.goauthentik.io/auth/traefik"
    assert m["forwardAuth"]["trustForwardHeader"] is True


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("value", [None, False, "false", "no"])
def test_sso_middleware_off_renders_no_authentik(env, value):
    knobs = {} if value is None else {"SSO_MIDDLEWARE_ENABLED": value}
    assert "authentik" not in mws(env, **knobs)


@pytest.mark.parametrize("value", [True, "true", "yes", "1", "on", "True"])
def test_sso_middleware_true_values(value):
    assert "authentik" in mws(SSO_MIDDLEWARE_ENABLED=value)


@pytest.mark.parametrize("value", ["y", "t", "enabled"])
def test_sso_middleware_values_outside_the_rule_render_nothing(value):
    """The play refuses sso mode with these (test_skfence_sso_gate_play.py)."""
    assert "authentik" not in mws(SSO_MIDDLEWARE_ENABLED=value)


# --- DASHBOARD_AUTH_MODE ----------------------------------------------------

AUTH = "admin:$2y$05$fakefakefakefakefakefake"


# Since v2.26.40 the legacy default without a hash is LAN only, as skfenceha
# since 2026-11-09 (it was an open dashboard and API before).
LEGACY_SPELLINGS = [{}, {"DASHBOARD_AUTH_MODE": "legacy"}, {"DASHBOARD_AUTH_MODE": ""},
                    {"DASHBOARD_AUTH_MODE": None}]
# A null hash is not "no hash": the template has always compared with '' only
# (default('') does not replace None), so a null DASHBOARD_AUTH_HASH renders
# basic auth with a single user that has no colon ('None' in plain Jinja, ''
# under Ansible). Traefik rejects that middleware and disables the dashboard
# router: disabled, not open. This
# change keeps it as it was; test_null_hash_renders_a_user_traefik_rejects pins
# it, so a future default('', true) is a deliberate change.
NO_HASH = [{}, {"DASHBOARD_AUTH_HASH": ""}]


@pytest.mark.parametrize("env", ENVS)
def test_null_hash_renders_a_user_traefik_rejects(env):
    auth = mws(env, DASHBOARD_AUTH_HASH=None)["traefikAuth"]
    assert auth == {"basicAuth": {"users": ["None"], "realm": "TraefikDashboard"}}
    # htpasswd users are user:hash; one with no colon is refused by Traefik
    assert all(":" not in u for u in auth["basicAuth"]["users"])
    assert routers(env, DASHBOARD_AUTH_HASH=None)["dashboard"]["middlewares"] == [
        "dashboard-chain@file", "traefikAuth@file"]


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("mode", LEGACY_SPELLINGS)
@pytest.mark.parametrize("hash_", NO_HASH)
def test_mode_unset_without_a_hash_is_lan_only(env, mode, hash_):
    k = {**mode, **hash_}
    assert routers(env, **k)["dashboard"]["middlewares"] == ["dashboard-chain@file", "traefikAuth@file"]
    assert mws(env, **k)["traefikAuth"] == {"ipAllowList": {"sourceRange": FALLBACK}}


@pytest.mark.parametrize("env", ENVS)
def test_mode_unset_without_a_hash_is_never_open(env):
    m = mws(env)
    assert "chain" not in m["traefikAuth"]
    src = m["traefikAuth"]["ipAllowList"]["sourceRange"]
    assert not any(c.startswith("0.0.0.0") or c.endswith("/0") for c in src)
    # the redirect routers carry no gate (they only redirect to /dashboard/),
    # every router that serves api@internal does
    for name, r in routers(env).items():
        if r.get("service") == "api@internal":
            assert "traefikAuth@file" in r["middlewares"], name


@pytest.mark.parametrize("env", ENVS)
def test_mode_unset_without_a_hash_matches_skfenceha(env):
    """Mirrors skfenceha's hashless dashboard: the same allow list, the same
    fallback CIDRs and the same override knob."""
    assert mws(env)["traefikAuth"] == ha_mws(env, DASHBOARD_AUTH_MODE="lan")["traefikAuth"]
    own = ["192.0.2.0/24", "2001:db8::/32"]
    assert (mws(env, DASHBOARD_FALLBACK_ALLOW_CIDRS=own)["traefikAuth"]
            == ha_mws(env, DASHBOARD_AUTH_MODE="lan", DASHBOARD_FALLBACK_ALLOW_CIDRS=own)["traefikAuth"]
            == {"ipAllowList": {"sourceRange": own}})


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("value", [None, []])
def test_mode_unset_empty_fallback_list_uses_the_default(env, value):
    """An empty or null DASHBOARD_FALLBACK_ALLOW_CIDRS is the default list,
    never an empty sourceRange (which Traefik would read as "deny all"
    differently across versions) and never open."""
    assert mws(env, DASHBOARD_FALLBACK_ALLOW_CIDRS=value)["traefikAuth"] == {
        "ipAllowList": {"sourceRange": FALLBACK}}


@pytest.mark.parametrize("env", ENVS)
def test_mode_unset_without_a_hash_and_client_cidrs_keeps_both_gates(env):
    r = routers(env, DASHBOARD_CLIENT_CIDRS=TAILNET)["dashboard"]
    assert r["middlewares"] == ["dashboard-chain@file", "traefikAuth@file"]
    assert "ClientIP(`198.51.100.0/24`)" in r["rule"]
    assert mws(env, DASHBOARD_CLIENT_CIDRS=TAILNET)["traefikAuth"] == {"ipAllowList": {"sourceRange": FALLBACK}}


@pytest.mark.parametrize("env", ENVS)
def test_mode_unset_with_a_hash_is_unchanged(env):
    assert routers(env, DASHBOARD_AUTH_HASH=AUTH)["dashboard"]["middlewares"] == [
        "dashboard-chain@file", "traefikAuth@file"]
    m = mws(env, DASHBOARD_AUTH_HASH=AUTH, DASHBOARD_FALLBACK_ALLOW_CIDRS=["192.0.2.0/24"])
    assert m["traefikAuth"] == {"basicAuth": {"users": [AUTH], "realm": "TraefikDashboard"}}


@pytest.mark.parametrize("env", ENVS)
def test_mode_legacy_with_hash_keeps_basic_auth(env):
    assert routers(env, DASHBOARD_AUTH_MODE="legacy", DASHBOARD_AUTH_HASH=AUTH)["dashboard"]["middlewares"] == [
        "dashboard-chain@file", "traefikAuth@file"]
    assert mws(env, DASHBOARD_AUTH_HASH=AUTH)["traefikAuth"]["basicAuth"] == {
        "users": [AUTH], "realm": "TraefikDashboard"}


@pytest.mark.parametrize("env", ENVS)
def test_mode_sso_gates_the_dashboard_with_authentik_only(env):
    k = dict(DASHBOARD_AUTH_MODE="sso", SSO_MIDDLEWARE_ENABLED=True, DASHBOARD_AUTH_HASH=AUTH)
    assert routers(env, **k)["dashboard"]["middlewares"] == ["dashboard-chain@file", "authentik@file"]
    m = mws(env, **k)
    assert "traefikAuth" not in m and "authentik" in m
    assert AUTH not in _text("dynamic-middlewares.yml.j2", env, **k)


def test_mode_sso_custom_middleware_name():
    r = routers(DASHBOARD_AUTH_MODE="sso", DASHBOARD_SSO_MIDDLEWARE="authentik-admin@file")
    assert r["dashboard"]["middlewares"] == ["dashboard-chain@file", "authentik-admin@file"]


@pytest.mark.parametrize("env", ENVS)
def test_mode_basic_with_hash_uses_realm(env):
    assert routers(env, DASHBOARD_AUTH_MODE="basic", DASHBOARD_AUTH_HASH=AUTH)["dashboard"]["middlewares"] == [
        "dashboard-chain@file", "traefikAuth@file"]
    assert mws(env, DASHBOARD_AUTH_MODE="basic", DASHBOARD_AUTH_HASH=AUTH)["traefikAuth"]["basicAuth"] == {
        "users": [AUTH], "realm": "TraefikDashboard"}
    assert mws(env, DASHBOARD_AUTH_MODE="basic", DASHBOARD_AUTH_HASH=AUTH,
               DASHBOARD_AUTH_REALM="Edge")["traefikAuth"]["basicAuth"]["realm"] == "Edge"
    assert "realm" not in mws(env, DASHBOARD_AUTH_MODE="basic", DASHBOARD_AUTH_HASH=AUTH,
                              DASHBOARD_AUTH_REALM="")["traefikAuth"]["basicAuth"]


@pytest.mark.parametrize("env", ENVS)
def test_mode_basic_without_hash_fails_safe_to_the_lan_allowlist(env):
    assert mws(env, DASHBOARD_AUTH_MODE="basic")["traefikAuth"] == {"ipAllowList": {"sourceRange": FALLBACK}}
    assert routers(env, DASHBOARD_AUTH_MODE="basic")["dashboard"]["middlewares"] == [
        "dashboard-chain@file", "traefikAuth@file"]


@pytest.mark.parametrize("env", ENVS)
def test_mode_lan_uses_fallback_cidrs_and_ignores_the_hash(env):
    assert mws(env, DASHBOARD_AUTH_MODE="lan", DASHBOARD_AUTH_HASH=AUTH)["traefikAuth"] == {
        "ipAllowList": {"sourceRange": FALLBACK}}
    assert mws(env, DASHBOARD_AUTH_MODE="lan", DASHBOARD_FALLBACK_ALLOW_CIDRS=["192.0.2.0/24"])["traefikAuth"] == {
        "ipAllowList": {"sourceRange": ["192.0.2.0/24"]}}


@pytest.mark.parametrize("mode", ["sso", "basic", "lan"])
def test_modes_match_skfenceha(mode):
    k = dict(DASHBOARD_AUTH_MODE=mode, DASHBOARD_AUTH_HASH=AUTH)
    assert mws(SSO_MIDDLEWARE_ENABLED=True, **k).get("traefikAuth") == ha_mws(**k).get("traefikAuth")


# --- DASHBOARD_CLIENT_CIDRS -------------------------------------------------

@pytest.mark.parametrize("env", ENVS)
def test_dashboard_client_cidrs_add_a_clientip_clause_to_the_dashboard_routers_only(env):
    plain = routers(env)
    limited = routers(env, DASHBOARD_CLIENT_CIDRS=TAILNET)
    clause = " && (ClientIP(`198.51.100.0/24`) || ClientIP(`2001:db8:100::/48`))"
    for name in DASHBOARD_ROUTERS:
        assert limited[name]["rule"] == plain[name]["rule"] + clause
        assert limited[name]["rule"].startswith("Host(`")
    for name in set(plain) - set(DASHBOARD_ROUTERS):
        assert limited[name] == plain[name]


def test_dashboard_client_cidrs_single_entry_shape():
    rule = routers(DASHBOARD_CLIENT_CIDRS=["192.0.2.0/24"])["dashboard"]["rule"]
    assert re.fullmatch(r"Host\(`[^`]+`\) && \(PathPrefix\(`/api`\) \|\| PathPrefix\(`/dashboard/`\)\)"
                        r" && \(ClientIP\(`192\.0\.2\.0/24`\)\)", rule)


@pytest.mark.parametrize("value", [None, []])
def test_dashboard_client_cidrs_empty_leaves_rules_alone(value):
    k = {} if value is None else {"DASHBOARD_CLIENT_CIDRS": value}
    assert "ClientIP" not in _text("routers.yml.j2", **k)


# --- PRIVATE_CLIENT_CIDRS ---------------------------------------------------

@pytest.mark.parametrize("env", ENVS)
def test_private_allowlist_reads_the_peer_address_only(env):
    m = mws(env, PRIVATE_CLIENT_CIDRS=TAILNET)["private-allowlist"]
    assert m == {"ipAllowList": {"sourceRange": TAILNET}}
    assert "ipStrategy" not in _text("dynamic-middlewares.yml.j2", env, PRIVATE_CLIENT_CIDRS=TAILNET)


@pytest.mark.parametrize("value", [None, []])
def test_private_allowlist_absent_by_default(value):
    k = {} if value is None else {"PRIVATE_CLIENT_CIDRS": value}
    assert "private-allowlist" not in mws(**k)


# --- DROP_FORWARDED_HEADERS -------------------------------------------------

@pytest.mark.parametrize("env", ENVS)
def test_drop_list_reaches_the_websecure_entrypoint(env):
    eps = static(env, DROP_FORWARDED_HEADERS=DROP)["entryPoints"]
    assert eps["websecure"]["http"]["middlewares"] == ["drop-forwarded-headers@file"]
    assert "middlewares" not in eps["web"].get("http", {})
    assert mws(env, DROP_FORWARDED_HEADERS=DROP)["drop-forwarded-headers"] == {
        "headers": {"customRequestHeaders": {h: "" for h in DROP}}}


def test_drop_list_is_not_a_router_middleware():
    """Entrypoint middlewares run before every router middleware (forwardAuth
    included); a router that also named it would be redundant and hide that."""
    for r in routers(DROP_FORWARDED_HEADERS=DROP).values():
        assert "drop-forwarded-headers@file" not in r.get("middlewares", [])


def test_drop_list_matches_skfenceha():
    assert mws(DROP_FORWARDED_HEADERS=DROP)["drop-forwarded-headers"] == \
        ha_mws(DROP_FORWARDED_HEADERS=DROP)["drop-forwarded-headers"]


@pytest.mark.parametrize("value", [None, []])
def test_drop_list_empty_renders_nothing(value):
    k = {} if value is None else {"DROP_FORWARDED_HEADERS": value}
    assert "middlewares" not in static(**k)["entryPoints"]["websecure"]["http"]
    assert "drop-forwarded-headers" not in mws(**k)


def test_drop_list_with_trusted_proxies_and_timeouts_still_parses():
    eps = static(DROP_FORWARDED_HEADERS=DROP, TRUSTED_PROXIES=["192.0.2.0/24"],
                 RESPONDING_TIMEOUTS={"readTimeout": "600s"})["entryPoints"]["websecure"]
    assert eps["forwardedHeaders"]["trustedIPs"] == ["192.0.2.0/24"]
    assert eps["transport"]["respondingTimeouts"] == {"readTimeout": "600s"}
    assert eps["http"]["middlewares"] == ["drop-forwarded-headers@file"]


# --- SHARED_CHAINS_ENABLED --------------------------------------------------

@pytest.mark.parametrize("env", ENVS)
def test_shared_chains_on_match_skfenceha(env):
    m, ha = mws(env, SHARED_CHAINS_ENABLED=True), ha_mws(env)
    for name in SHARED_CHAINS:
        assert m[name] == ha[name], name
    assert m["default-no-crowdsec"]["chain"]["middlewares"][0] == "rate-limit@file"


@pytest.mark.parametrize("value", [None, False])
def test_shared_chains_off_absent(value):
    k = {} if value is None else {"SHARED_CHAINS_ENABLED": value}
    assert not set(SHARED_CHAINS) & set(mws(**k))


# --- SECURITY_HEADERS -------------------------------------------------------

def test_security_headers_replace_the_defaults_entirely():
    custom = {"contentTypeNosniff": True, "contentSecurityPolicy": "default-src 'self' https://cdn.example.com"}
    assert mws(SECURITY_HEADERS=custom)["default-security-headers"] == {"headers": custom}


def test_security_headers_unset_keeps_the_csp():
    h = mws()["default-security-headers"]["headers"]
    assert h["contentSecurityPolicy"].startswith("default-src 'self'")
    assert h["customFrameOptionsValue"] == "DENY"


@pytest.mark.parametrize("value", [None, {}])
def test_security_headers_null_or_empty_keeps_the_defaults(value):
    assert mws(SECURITY_HEADERS=value)["default-security-headers"] == mws()["default-security-headers"]


def test_security_headers_not_a_mapping_keeps_the_defaults():
    assert "contentSecurityPolicy" in mws(SECURITY_HEADERS="bogus")["default-security-headers"]["headers"]


# --- EXTRA_NETWORKS ---------------------------------------------------------

@pytest.mark.parametrize("env", ENVS)
def test_extra_networks_join_traefik_only_as_external(env):
    door = f"cloud-door-{env}"
    s = stack(env, EXTRA_NETWORKS=[{"name": door, "subnet": "172.16.196.0/24"}])
    assert s["services"]["traefik"]["networks"][-1] == door
    assert s["networks"][door] == {"external": True}
    for svc in ("socket-proxy", "error-pages", "traefik-certs-dumper"):
        assert door not in s["services"][svc]["networks"]


@pytest.mark.parametrize("value", [None, []])
def test_extra_networks_empty_keeps_three_networks(value):
    k = {} if value is None else {"EXTRA_NETWORKS": value}
    s = stack(**k)
    assert len(s["services"]["traefik"]["networks"]) == 3 and len(s["networks"]) == 3


# --- every middleware a router names exists ---------------------------------

COMBOS = [
    {},
    {"DASHBOARD_AUTH_HASH": AUTH},
    {"DASHBOARD_AUTH_MODE": "sso", "SSO_MIDDLEWARE_ENABLED": True},
    {"DASHBOARD_AUTH_MODE": "basic"},
    {"DASHBOARD_AUTH_MODE": "basic", "DASHBOARD_AUTH_HASH": AUTH},
    {"DASHBOARD_AUTH_MODE": "lan"},
    {"DASHBOARD_AUTH_MODE": "sso", "SSO_MIDDLEWARE_ENABLED": True, "SHARED_CHAINS_ENABLED": True,
     "DASHBOARD_CLIENT_CIDRS": TAILNET, "PRIVATE_CLIENT_CIDRS": TAILNET, "DROP_FORWARDED_HEADERS": DROP,
     "CROWDSEC_ENABLED": True},
]


def _named(m):
    out = set()
    for d in m.values():
        out |= set(d.get("chain", {}).get("middlewares", []))
    return out


@pytest.mark.parametrize("knobs", COMBOS)
@pytest.mark.parametrize("env", ENVS)
def test_every_middleware_a_router_chain_or_entrypoint_names_is_defined(env, knobs):
    m = mws(env, **knobs)
    defined = {f"{name}@file" for name in m}
    named = {mw for r in routers(env, **knobs).values() for mw in r.get("middlewares", [])}
    named |= _named(m)
    named |= set(static(env, **knobs)["entryPoints"]["websecure"]["http"].get("middlewares", []))
    assert named - defined - EXTERNAL_MIDDLEWARES == set()


def test_sso_mode_without_the_middleware_names_a_missing_one():
    """Why the play refuses this combination (test_skfence_sso_gate_play.py)."""
    m = mws(DASHBOARD_AUTH_MODE="sso")
    assert "authentik@file" in routers(DASHBOARD_AUTH_MODE="sso")["dashboard"]["middlewares"]
    assert "authentik" not in m


# --- DASHBOARD_REDIRECT_FULL_URL (SE-27 F5) ---------------------------------

def _go_replace(regex, replacement, url):
    """Traefik's redirectRegex: Go regexp ReplaceAllString with ${N} references."""
    return re.sub(regex, re.sub(r"\$\{(\d+)\}", r"\\\1", replacement), url)


@pytest.mark.parametrize("value", [None, False, "", "false", "no"])
def test_dashboard_redirect_default_is_unchanged(value):
    knobs = {} if value is None else {"DASHBOARD_REDIRECT_FULL_URL": value}
    rr = mws(**knobs)["dashboard-redirect"]["redirectRegex"]
    assert rr == {"regex": "^/dashboard$", "replacement": "/dashboard/", "permanent": True}


@pytest.mark.parametrize("env", ENVS)
def test_dashboard_redirect_full_url_matches_what_traefik_matches(env):
    rr = mws(env, DASHBOARD_REDIRECT_FULL_URL=True)["dashboard-redirect"]["redirectRegex"]
    assert rr["permanent"] is True
    # Traefik builds the URL it matches as scheme://host/path: the legacy pattern never matches it
    for url in ("https://traefik.example.com/dashboard", "http://traefik.example.com/dashboard"):
        assert not re.search("^/dashboard$", url)
        assert re.search(rr["regex"], url)
        assert _go_replace(rr["regex"], rr["replacement"], url) == "https://traefik.example.com/dashboard/"
    # Traefik's URL carries the query string: it is matched and kept
    assert _go_replace(rr["regex"], rr["replacement"], "https://traefik.example.com/dashboard?x=1") == \
        "https://traefik.example.com/dashboard/?x=1"
    for url in ("https://traefik.example.com/dashboard/", "https://traefik.example.com/dashboardx",
                "https://traefik.example.com/x/dashboard", "https://traefik.example.com/dashboard/?x=1"):
        assert not re.search(rr["regex"], url), url


def test_dashboard_redirect_routers_are_unchanged_by_the_knob():
    for env in ENVS:
        assert routers(env, DASHBOARD_REDIRECT_FULL_URL=True) == routers(env)


def test_skfenceha_never_reads_the_redirect_knob():
    """HA skfenceha is not part of this change: its files are untouched and it ignores the knob."""
    for env in ENVS:
        assert ha_mws(env, DASHBOARD_REDIRECT_FULL_URL=True) == ha_mws(env)
    assert "DASHBOARD_REDIRECT_FULL_URL" not in "".join(f.read_text() for f in HA_CFG.glob("*.j2"))

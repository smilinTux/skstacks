"""default-no-error-pages@file keeps the CrowdSec bouncer (SE-16, finding B6).

The chain exists only to preserve raw HTTP status codes (no error-pages
middleware). It used to drop the bouncer as well, so every route on it (the
SSO machine router, the `-api` routers, S3, webhooks, ...) answered banned
clients. `default-no-crowdsec` is the explicit bypass; this chain is not.

The bouncer is conditional exactly as in `default`: skfence renders it with
CROWDSEC_ENABLED, skfenceha too. With it off the chain must not name
crowdsec-bouncer@file, or Traefik would disable every router on it.
"""
import functools
import pathlib

import jinja2
import pytest
import yaml

V1 = pathlib.Path(__file__).resolve().parents[1]
FENCE = V1 / "ansible/core/skfence/src/config/skfence/dynamic-middlewares.yml.j2"
FENCEHA = V1 / "ansible/core/skfenceha/src/config/skfenceha/dynamic-middlewares.yml.j2"
BOUNCER = "crowdsec-bouncer@file"
ERROR_PAGES = {"error-pages@file", "error-pages-all@file"}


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


def fence(**knobs):
    knobs.setdefault("SHARED_CHAINS_ENABLED", True)
    out = _template(FENCE).render(env="prod", app="skfence", skfence=knobs)
    return yaml.safe_load(out)["http"]["middlewares"]


def fenceha(**knobs):
    out = _template(FENCEHA).render(env="prod", app="skfenceha", skfenceha=knobs)
    return yaml.safe_load(out)["http"]["middlewares"]


RENDERERS = [pytest.param(fence, id="skfence"), pytest.param(fenceha, id="skfenceha")]


def chain(mw, name):
    return mw[name]["chain"]["middlewares"]


@pytest.mark.parametrize("render", RENDERERS)
def test_bouncer_is_on_the_chain_when_crowdsec_is_enabled(render):
    mw = render(CROWDSEC_ENABLED=True)
    assert BOUNCER in chain(mw, "default-no-error-pages")


@pytest.mark.parametrize("render", RENDERERS)
def test_no_error_pages_middleware_on_the_chain(render):
    for enabled in (True, False):
        names = set(chain(render(CROWDSEC_ENABLED=enabled), "default-no-error-pages"))
        assert not names & ERROR_PAGES
        assert "gzip@file" in names and "default-security-headers@file" in names


@pytest.mark.parametrize("render", RENDERERS)
def test_bouncer_absent_when_crowdsec_is_disabled(render):
    for knobs in ({}, {"CROWDSEC_ENABLED": False}):
        mw = render(**knobs)
        assert BOUNCER not in chain(mw, "default-no-error-pages")
        assert BOUNCER not in chain(mw, "default")


@pytest.mark.parametrize("render", RENDERERS)
def test_same_bouncer_name_and_placement_as_default(render):
    mw = render(CROWDSEC_ENABLED=True)
    d, n = chain(mw, "default"), chain(mw, "default-no-error-pages")
    assert d.count(BOUNCER) == n.count(BOUNCER) == 1
    # Ahead of the rate limit in both, as in `default` (absolute indexes can differ,
    # see the WHITELIST_IPS case below).
    assert n.index(BOUNCER) < n.index("rate-limit@file")
    assert d.index(BOUNCER) < d.index("rate-limit@file")


def test_skfenceha_with_an_ip_allowlist_keeps_the_bouncer_ahead_of_the_rate_limit():
    mw = fenceha(CROWDSEC_ENABLED=True, WHITELIST_IPS=["192.0.2.0/24"])
    d, n = chain(mw, "default"), chain(mw, "default-no-error-pages")
    assert d[0] == "ipwhitelist@file"          # only `default` carries the allow list
    assert "ipwhitelist@file" not in n
    assert d.index(BOUNCER) < d.index("rate-limit@file")
    assert n.index(BOUNCER) < n.index("rate-limit@file")
    assert n.count(BOUNCER) == 1


@pytest.mark.parametrize("render", RENDERERS)
def test_rate_limit_still_on_the_chain(render):
    assert "rate-limit@file" in chain(render(CROWDSEC_ENABLED=True), "default-no-error-pages")


def test_skfenceha_bouncer_survives_rate_limit_off():
    mw = fenceha(CROWDSEC_ENABLED=True, RATE_LIMIT_ENABLED=False)
    assert BOUNCER in chain(mw, "default-no-error-pages")
    assert "rate-limit@file" not in chain(mw, "default-no-error-pages")


@pytest.mark.parametrize("render", RENDERERS)
def test_default_no_crowdsec_is_still_the_explicit_bypass(render):
    for enabled in (True, False):
        assert BOUNCER not in chain(render(CROWDSEC_ENABLED=enabled), "default-no-crowdsec")


@pytest.mark.parametrize("render", RENDERERS)
def test_no_dangling_reference_in_either_case(render):
    """Every @file name the chain uses is defined in the same file, except
    the bouncer, which sksec defines and only when CrowdSec is enabled."""
    for enabled in (True, False):
        mw = render(CROWDSEC_ENABLED=enabled)
        for ref in chain(mw, "default-no-error-pages"):
            if ref == BOUNCER:
                assert enabled
            else:
                assert ref.removesuffix("@file") in mw, ref


# ---------------------------------------------------------------------------
# default-no-crowdsec-no-error-pages: the raw-status chain WITHOUT the bouncer
# ---------------------------------------------------------------------------

NEW = "default-no-crowdsec-no-error-pages"


@pytest.mark.parametrize("render", RENDERERS)
def test_new_chain_has_no_bouncer_and_no_error_pages_with_crowdsec_on_and_off(render):
    for enabled in (True, False):
        mw = render(CROWDSEC_ENABLED=enabled)
        members = chain(mw, NEW)
        assert BOUNCER not in members
        assert not set(members) & ERROR_PAGES
        assert members == ["rate-limit@file", "default-security-headers@file", "gzip@file"]
        for ref in members:
            assert ref.removesuffix("@file") in mw, ref


def test_skfenceha_new_chain_follows_the_rate_limit_switch():
    assert "rate-limit@file" not in chain(fenceha(RATE_LIMIT_ENABLED=False), NEW)


def test_skfence_new_chain_is_a_shared_chain_and_absent_without_the_switch():
    assert NEW in fence(SHARED_CHAINS_ENABLED=True)
    assert NEW not in fence(SHARED_CHAINS_ENABLED=False)
    assert chain(fence(), NEW) == chain(fenceha(), NEW)


# --- the app routers: which chain each -api router gets --------------------

import test_error_pages_api_paths as ep  # noqa: E402  (reuses the real app render harness)


def _flat(mw, names):
    out = []
    for n in names.split(","):
        n = n.strip()
        short = n.removesuffix("@file")
        if "chain" in mw.get(short, {}):
            out += _flat(mw, ",".join(mw[short]["chain"]["middlewares"]))
        elif n:
            out.append(n)
    return out


def api_has_bouncer(app, **over):
    """Resolve the app's -api router chain against the REAL skfenceha file with CrowdSec on."""
    mw = fenceha(CROWDSEC_ENABLED=True)
    names = [n for n in ep.routers(ep.render(app, **over)) if n.endswith("-api")]
    assert len(names) == 1, (app, names)
    chain_ = ep.routers(ep.render(app, **over))[names[0]]["middlewares"]
    return BOUNCER in _flat(mw, chain_), chain_


OPT_OUT_APPS = ["skgit", "skport", "skorch", "skboard", "skpdf", "skseek", "skpeek", "skgallery"]


@pytest.mark.parametrize("app", OPT_OUT_APPS)
def test_a_default_opt_out_app_keeps_no_bouncer_on_its_api_router(app):
    has, chain_ = api_has_bouncer(app)
    assert not has, chain_
    assert not ep.has_error_pages(chain_)


@pytest.mark.parametrize("app", ["skgit", "skport", "skorch"])
def test_the_opt_out_is_the_new_chain(app):
    assert api_has_bouncer(app)[1].split(",")[0] == NEW + "@file"


@pytest.mark.parametrize("app", ["skport", "skorch", "skboard"])
def test_an_explicit_bouncer_in_the_main_chain_is_still_kept(app):
    has, _ = api_has_bouncer(app, TRAEFIK_MIDDLEWARES="crowdsec-bouncer@file,default-no-crowdsec@file")
    assert has


@pytest.mark.parametrize("app,over", [
    ("skaegis", {}), ("skpayment", {}),
    ("skport", {"TRAEFIK_MIDDLEWARES": "default@file"}),
    ("skgit", {"TRAEFIK_MIDDLEWARES": "default@file"}),
    ("skorch", {"TRAEFIK_MIDDLEWARES": "default@file"}),
])
def test_b_an_app_without_an_opt_out_gets_the_bouncer_on_its_api_router(app, over):
    has, chain_ = api_has_bouncer(app, **over)
    assert has, chain_
    assert "default-no-error-pages@file" in chain_.split(",")
    assert not ep.has_error_pages(chain_)


@pytest.mark.parametrize("chain_in", [
    ["default@file"], ["default-no-crowdsec@file"], ["upload-chain-no-crowdsec@file"], ["upload-chain@file"],
    ["crowdsec-bouncer@file", "default-no-crowdsec@file"], ["default@file", "default-no-crowdsec@file"],
])
def test_c_the_sso_api_router_always_has_the_bouncer(chain_in):
    has, chain_ = api_has_bouncer("sksso", router_middlewares=chain_in)
    assert has, chain_
    assert not ep.has_error_pages(chain_)
    assert NEW + "@file" not in chain_


def test_no_app_swap_table_sends_the_opt_out_anywhere_but_the_new_chain():
    """Every -api swap table maps the opt-out to the new chain (sksso to default-no-error-pages).

    A table with no default-no-crowdsec key fails here, it is not skipped."""
    import re
    bad, seen = [], 0
    for app in ep.apps():
        text = (ep.OPTIONAL / app / f"src/config/{app}/{app}.yml.j2").read_text()
        if "_api_swap" not in text:
            continue
        tables = re.findall(r"_api_swap = \{(.*?)\}", text)
        if not tables:
            bad.append((app, "no _api_swap table found"))
        for table in tables:
            seen += 1
            target = re.search(r"'default-no-crowdsec@file': '([^']*)'", table)
            want = "default-no-error-pages@file" if app == "sksso" else NEW + "@file"
            if not target:
                bad.append((app, "no default-no-crowdsec key"))
            elif target[1] != want:
                bad.append((app, target[1]))
    assert seen >= 18, seen
    assert not bad, bad


# --- routers that deliberately bypass CrowdSec keep doing so ----------------

import re  # noqa: E402

import test_router_middlewares_knob as kn  # noqa: E402


@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_skpayment_webhook_default_chain_has_no_bouncer_with_crowdsec_on(env):
    """Stripe's callers must never be banned: the webhook router default carries no bouncer."""
    play = (V1 / f"ansible/optional/skpayment/deploy_skpayment-{env}.yml").read_text()
    expr = re.search(r'skp_webhook_middlewares: "(.*)"', play)[1]
    default = jinja2.Environment().from_string(expr).render(skpayment={})
    assert default == NEW + "@file"
    assert BOUNCER not in _flat(fenceha(CROWDSEC_ENABLED=True), default)
    assert not ep.has_error_pages(default)


@pytest.mark.parametrize("main", [kn.OVERRIDE, "crowdsec-bouncer@file,default-no-crowdsec@file"])
def test_skgit_runner_rpc_default_chain_has_no_bouncer_with_crowdsec_on(main):
    """Runners must not be starved by a slow LAPI: the runner RPC router carries no bouncer."""
    labels = kn._skgit_runner_labels(kn.render("skgit", "prod", TRAEFIK_MIDDLEWARES=main))
    mws = next(l for l in labels if ".middlewares=" in l).split("=", 1)[1]
    assert mws == NEW + "@file"
    assert BOUNCER not in _flat(fenceha(CROWDSEC_ENABLED=True), mws)

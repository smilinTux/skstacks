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
    # Ahead of the rate limit in both, as in `default`.
    assert n.index(BOUNCER) < n.index("rate-limit@file")
    assert d.index(BOUNCER) < d.index("rate-limit@file")
    assert d.index(BOUNCER) == n.index(BOUNCER)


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

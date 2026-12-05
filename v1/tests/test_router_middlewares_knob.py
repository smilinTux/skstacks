"""Per-router Traefik middleware override knobs.

Ten optional services hardcoded their router chain to
``default-no-crowdsec@file`` (skpdf and skvector with their own upload or
buffering middleware in front or behind it). Putting one of them behind sksec's
``crowdsec-bouncer@file`` meant hand-editing live service labels, which the
next deploy silently reverted. Each router now reads one vault key, the same
convention as ``skgallery.TRAEFIK_MIDDLEWARES``:

  <svc>.TRAEFIK_MIDDLEWARES        the main router's whole middleware string
  skvector.TRAEFIK_MIDDLEWARES_GRPC  skvector's gRPC router

Unset (or empty) renders byte-identical to skstacks-v2.26.4: the baselines in
fixtures/router_middlewares_baseline/ were rendered from the v2.26.4 templates
with the render gate's example vars, before this change.
"""
import pathlib
import re

import jinja2
import pytest
import yaml

from image_pins import normalize_images

V1 = pathlib.Path(__file__).resolve().parents[1]
REPO = V1.parent
OPTIONAL = V1 / "ansible/optional"
BASELINE = pathlib.Path(__file__).resolve().parent / "fixtures/router_middlewares_baseline"
RENDER_VARS = pathlib.Path(__file__).resolve().parent / "render/vars"
CATALOG = REPO / "docs/v1-service-catalog.md"
ENVS = ("dev", "staging", "prod")


def _sfx(env):
    return "" if env == "prod" else f"-{env}"


# service -> {router name suffix after "<svc><-env>": (knob, default chain(env))}
SERVICES = {
    "skgit": {"": ("TRAEFIK_MIDDLEWARES", lambda e: "default-no-crowdsec@file")},
    "skorch": {"": ("TRAEFIK_MIDDLEWARES", lambda e: "default-no-crowdsec@file")},
    "skpdf": {"": ("TRAEFIK_MIDDLEWARES", lambda e: f"default-no-crowdsec@file,skpdf{_sfx(e)}-upload")},
    "skpeek": {"": ("TRAEFIK_MIDDLEWARES", lambda e: "default-no-crowdsec@file")},
    "skport": {"": ("TRAEFIK_MIDDLEWARES", lambda e: "default-no-crowdsec@file")},
    "skseek": {"": ("TRAEFIK_MIDDLEWARES", lambda e: "default-no-crowdsec@file")},
    # skstor (S3), skvector (Qdrant REST and gRPC) are API-only: their default chain
    # carries no error-pages (test_error_pages_api_paths.py).
    "skstor": {"": ("TRAEFIK_MIDDLEWARES", lambda e: "default-no-error-pages@file")},
    "skvector": {
        "": ("TRAEFIK_MIDDLEWARES", lambda e: f"skvector{_sfx(e)}-buffering,default-no-error-pages@file"),
        "-grpc": ("TRAEFIK_MIDDLEWARES_GRPC", lambda e: "default-no-error-pages@file"),
    },
    "skboard": {"": ("TRAEFIK_MIDDLEWARES", lambda e: "default-no-crowdsec@file")},
}
# skpulse moved to test_skpulse_render.py (AUTH_MODE sso/local changed its
# default rendering: it no longer renders byte-identical to v2.26.4), the
# same way skgym/skrac never joined this generic dict.
CASES = [(svc, sfx) for svc, routers in SERVICES.items() for sfx in routers]
OVERRIDE = "crowdsec-bouncer@file,default@file"
# skpdf, skpeek and skseek have no login of their own: since the SSO-by-default
# change their router appends SSO_MIDDLEWARE (default authentik@file) to whatever
# TRAEFIK_MIDDLEWARES resolves to (test_sso_default_skpeek_skseek_skpdf.py).
# The knob semantics tested here are unchanged, so these tests expect that one
# suffix on those routers and strip it before comparing with the v2.26.4 bytes.
SSO_DEFAULT = {"skpdf", "skpeek", "skseek"}
SSO_SUFFIX = ",authentik@file"


def _sso(svc, chain):
    return chain + SSO_SUFFIX if svc in SSO_DEFAULT else chain


def _drop_sso(text, svc):
    """Strip the appended SSO middleware from the router labels of SSO_DEFAULT services."""
    if svc not in SSO_DEFAULT:
        return text
    return "".join(
        l.replace(SSO_SUFFIX + '"', '"') if ".middlewares=" in l else l
        for l in text.splitlines(keepends=True)
    )


def compose_path(svc):
    return OPTIONAL / svc / f"src/config/{svc}/{svc}.yml.j2"


def example_vars(svc):
    return yaml.safe_load((RENDER_VARS / f"{svc}.example.yml").read_text())[svc]


def _env():
    e = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True, keep_trailing_newline=True)
    e.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("yes", "true", "1", "on")
    return e


# skorch's templates read the combined fact `skorch_cfg` (vault `skorch.*` over
# the play's defaults; see test_skorch_extra_vars_precedence.py), never `skorch`.
CONTEXT_NAME = {"skorch": "skorch_cfg"}


def render(svc, env="prod", **over):
    return _env().from_string(compose_path(svc).read_text()).render(
        app=svc, env=env, domain="example.test", cluster_name="render",
        **{CONTEXT_NAME.get(svc, svc): dict(example_vars(svc), **over)})


def router_middlewares(text, svc, env, sfx):
    """Every value of the router's `.middlewares=` label, across services."""
    key = f"traefik.http.routers.{svc}{_sfx(env)}{sfx}.middlewares"
    found = []
    for s in (yaml.safe_load(text).get("services") or {}).values():
        labels = (s.get("deploy") or {}).get("labels") or s.get("labels") or []
        if isinstance(labels, dict):
            labels = [f"{k}={v}" for k, v in labels.items()]
        found += [l.split("=", 1)[1] for l in labels if l.split("=", 1)[0] == key]
    return found


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("svc", SERVICES)
def test_unset_knobs_render_byte_identical_to_v2_26_4(svc, env):
    # The API routers are new since v2.26.4 (test_skgit_api_router_*,
    # test_error_pages_api_paths.py), and skstor/skvector now default to a chain
    # without error-pages: the rest of the stack must still match the baseline
    # byte for byte. Every router also dropped tls.options (skstacks #463).
    text = render(svc, env)
    if svc == "skgit":
        text = _drop_skgit_init(text)
    text = _drop_api_routers(text)
    text = _drop_sso(text, svc)
    if svc in API_ONLY_DEFAULT_CHANGED:
        text = text.replace("default-no-error-pages@file", "default-no-crowdsec@file")
    base = _drop_tls_options((BASELINE / f"{svc}-{env}.yml").read_text())
    assert normalize_images(text) == normalize_images(base)


_SKGIT_INIT_COMMENT = (
    "    # The entrypoint override makes forgejo PID 1",
    "    # grandchildren reparented to it",
    "    # toward the container pids limit",
    "    # stall). Docker's init",
)


API_ONLY_DEFAULT_CHANGED = ("skstor", "skvector")


def _drop_tls_options(text):
    """Drop the v2.26.4 routers' tls.options labels: every router now uses Traefik's
    default TLS options (skstacks #463, see test_skgit_routers_set_no_tls_options)."""
    return "".join(l for l in text.splitlines(keepends=True) if ".tls.options=" not in l)


def _drop_api_routers(text):
    """Drop the `-api` router labels every mixed UI and API service gained after v2.26.4."""
    return "".join(l for l in text.splitlines(keepends=True) if "-api." not in l)


def _drop_skgit_init(text):
    """Drop what skgit gained after v2.26.4: the forgejo init."""
    return "".join(
        l for l in text.splitlines(keepends=True)
        if l.rstrip() != "    init: true" and not l.startswith(_SKGIT_INIT_COMMENT)
    )


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("svc,sfx", CASES)
def test_default_chain_is_the_old_hardcoded_one(svc, sfx, env):
    _, default = SERVICES[svc][sfx]
    assert router_middlewares(render(svc, env), svc, env, sfx) == [_sso(svc, default(env))]


@pytest.mark.parametrize("svc", SERVICES)
def test_empty_knobs_render_byte_identical_to_unset(svc):
    empty = {knob: "" for knob, _ in SERVICES[svc].values()}
    for env in ENVS:
        assert render(svc, env, **empty) == render(svc, env)


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("svc,sfx", CASES)
def test_override_replaces_only_that_routers_chain(svc, sfx, env):
    knob, _ = SERVICES[svc][sfx]
    text = render(svc, env, **{knob: OVERRIDE})
    assert router_middlewares(text, svc, env, sfx) == [_sso(svc, OVERRIDE)]
    for other, (_, default) in SERVICES[svc].items():
        if other != sfx:
            assert router_middlewares(text, svc, env, other) == [_sso(svc, default(env))]
    # nothing else in the stack moves: only that one label line differs.
    # Exception: putting crowdsec-bouncer on skgit's main router also renders the
    # skgit runner RPC router (test_skgit_runner_rpc_router_follows_the_crowdsec_knob).
    old = render(svc, env).splitlines()
    # The API routers derive their chain from the main one, so they move too.
    old = [l for l in old if "-api." not in l]
    new = [l for l in text.splitlines() if not (svc == "skgit" and "-runner-rpc." in l) and "-api." not in l]
    assert len(old) == len(new)
    diff = [(a, b) for a, b in zip(old, new) if a != b]
    assert len(diff) == 1 and diff[0][1].rstrip().endswith(f'.middlewares={_sso(svc, OVERRIDE)}"'), diff


@pytest.mark.parametrize("svc", SERVICES)
def test_no_router_hardcodes_default_no_crowdsec(svc):
    text = compose_path(svc).read_text()
    assert not re.search(r"\.middlewares=default-no-crowdsec@file", text), svc


def test_catalog_documents_every_knob():
    text = CATALOG.read_text()
    for svc, routers in SERVICES.items():
        for knob, _ in routers.values():
            assert f"{svc}.{knob}" in text, f"{svc}.{knob} missing from {CATALOG.name}"


@pytest.mark.parametrize("svc", SERVICES)
def test_readme_vault_section_documents_the_knob_where_one_exists(svc):
    readme = OPTIONAL / svc / "README.md"
    if not readme.exists():
        pytest.skip("no README: the catalog documents it")
    text = readme.read_text()
    for knob, _ in SERVICES[svc].values():
        assert knob in text, f"{svc}/README.md does not mention {knob}"


RUNNER_RPC_LIVE = [
    "traefik.http.routers.skgit-runner-rpc.rule=Host(`skgit.render.example.test`) && PathPrefix(`/api/actions/runner.v1.RunnerService/`)",
    "traefik.http.routers.skgit-runner-rpc.entrypoints=websecure",
    "traefik.http.routers.skgit-runner-rpc.tls=true",
    "traefik.http.routers.skgit-runner-rpc.tls.certresolver=main",
    "traefik.http.routers.skgit-runner-rpc.priority=200",
    "traefik.http.routers.skgit-runner-rpc.middlewares=default-no-crowdsec-no-error-pages@file",
    "traefik.http.routers.skgit-runner-rpc.service=skgit",
]


def _skgit_runner_labels(text):
    labels = []
    for s in (yaml.safe_load(text).get("services") or {}).values():
        labels += [l for l in ((s.get("deploy") or {}).get("labels") or []) if "-runner-rpc." in l]
    return labels


def test_skgit_runner_rpc_router_follows_the_crowdsec_knob():
    """Runner RPC bypasses the CrowdSec forward-auth only when the main router uses it.

    A slow CrowdSec LAPI makes the bouncer fail closed with 403, which starves
    Forgejo runners; runner RPC is still authenticated by the runner token.
    """
    assert _skgit_runner_labels(render("skgit", "prod")) == []
    with_bouncer = render("skgit", "prod", TRAEFIK_MIDDLEWARES=OVERRIDE)
    host = re.search(r"skgit\.rule=Host\(`([^`]+)`\)", with_bouncer).group(1)
    expected = [l.replace("skgit.render.example.test", host) for l in RUNNER_RPC_LIVE]
    assert _skgit_runner_labels(with_bouncer) == expected
    kept = render("skgit", "prod", TRAEFIK_MIDDLEWARES=OVERRIDE, RUNNER_RPC_MIDDLEWARES=OVERRIDE)
    assert f"traefik.http.routers.skgit-runner-rpc.middlewares={OVERRIDE}" in _skgit_runner_labels(kept)


def _skgit_api_labels(text, env="prod"):
    pre = f"traefik.http.routers.skgit{_sfx(env)}-api."
    labels = []
    for s in (yaml.safe_load(text).get("services") or {}).values():
        labels += [l for l in ((s.get("deploy") or {}).get("labels") or []) if l.startswith(pre)]
    return labels


@pytest.mark.parametrize("env", ENVS)
def test_skgit_api_router_skips_error_pages_by_default(env):
    """API and git traffic must see Forgejo's own status codes and JSON.

    error-pages@file replaced a failed PR merge's 405/409 JSON with an HTML page
    from a Python BaseHTTP server, so API clients read it as a proxy block.
    """
    labels = _skgit_api_labels(render("skgit", env), env)
    mw = [l.split("=", 1)[1] for l in labels if ".middlewares=" in l]
    assert mw == ["default-no-crowdsec-no-error-pages@file"]
    rule = next(l for l in labels if ".rule=" in l)
    for part in ("PathPrefix(`/api/`)", "info/refs", "git-upload-pack", "git-receive-pack", "info/lfs/"):
        assert part in rule
    assert "$" not in rule  # docker stack deploy would interpolate it
    assert f"traefik.http.routers.skgit{_sfx(env)}-api.priority=150" in labels
    assert f"traefik.http.routers.skgit{_sfx(env)}-api.service=skgit{_sfx(env)}" in labels


def test_skgit_api_router_keeps_crowdsec_and_drops_only_error_pages():
    text = render("skgit", "prod", TRAEFIK_MIDDLEWARES="crowdsec-bouncer@file,default-no-crowdsec@file")
    assert "traefik.http.routers.skgit-api.middlewares=crowdsec-bouncer@file,default-no-crowdsec-no-error-pages@file" in _skgit_api_labels(text)
    text = render("skgit", "prod", TRAEFIK_MIDDLEWARES=OVERRIDE)
    assert "traefik.http.routers.skgit-api.middlewares=crowdsec-bouncer@file,default-no-error-pages@file" in _skgit_api_labels(text)
    # any custom middleware in the main chain is carried over unchanged
    text = render("skgit", "prod", TRAEFIK_MIDDLEWARES="my-mw@file, default-no-crowdsec@file")
    assert "traefik.http.routers.skgit-api.middlewares=my-mw@file,default-no-crowdsec-no-error-pages@file" in _skgit_api_labels(text)


def test_skgit_api_middlewares_knob_overrides_the_derived_chain():
    text = render("skgit", "prod", API_MIDDLEWARES="ipwhitelist@file,default-no-error-pages@file")
    assert "traefik.http.routers.skgit-api.middlewares=ipwhitelist@file,default-no-error-pages@file" in _skgit_api_labels(text)
    assert render("skgit", "prod", API_MIDDLEWARES="") == render("skgit", "prod")


def test_skgit_api_router_never_names_an_error_pages_chain():
    for over in ({}, {"TRAEFIK_MIDDLEWARES": OVERRIDE}, {"TRAEFIK_MIDDLEWARES": "crowdsec-bouncer@file,default-no-crowdsec@file"}):
        mw = next(l for l in _skgit_api_labels(render("skgit", "prod", **over)) if ".middlewares=" in l)
        assert "error-pages@file" not in mw.replace("default-no-crowdsec-no-error-pages@file", "").replace("default-no-error-pages@file", "")
        assert "default@file" not in mw and "default-no-crowdsec@file" not in mw


def test_skgit_forgejo_runs_under_an_init():
    """forgejo as PID 1 never reaps git zombies; tini does."""
    svc = yaml.safe_load(render("skgit", "prod"))["services"]["forgejo"]
    assert svc["init"] is True



@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("bouncer", (False, True))
def test_skgit_routers_set_no_tls_options(env, bouncer):
    # A tls.options name on skgit's routers made Traefik answer 421 Misdirected
    # Request on runner HTTP/2 connections opened while skgit was down, until the
    # runner restarted (2026-11-18). Every skgit router stays on Traefik's default.
    over = {"TRAEFIK_MIDDLEWARES": "crowdsec-bouncer@file,default-no-crowdsec@file"} if bouncer else {}
    text = render("skgit", env, **over)
    assert "routers.skgit" in text
    if bouncer:
        assert "-runner-rpc.rule=" in text
    assert ".tls.options=" not in text


def test_no_template_defaults_a_router_to_a_named_tls_option():
    # Fleet-wide form of the skgit rule (skstacks #463): routers use Traefik's
    # default TLS options, which skfence/skfenceha define identical to
    # intermediate. A hardcoded or defaulted option name brings back the 421 trap.
    bad = []
    for p in (V1 / "ansible").rglob("*"):
        if p.suffix not in (".j2", ".yml") or not p.is_file():
            continue
        t = p.read_text(errors="ignore")
        if re.search(r'tls\.options=(intermediate|modern|old)@file"', t) or "default('intermediate@file'" in t:
            bad.append(str(p.relative_to(V1)))
    assert bad == []

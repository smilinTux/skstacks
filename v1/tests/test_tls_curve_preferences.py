"""Traefik TLS options pin a post-quantum hybrid key exchange first (skfence and skfenceha).

Go 1.24 and newer already offer X25519MLKEM768 by default, so a Traefik with no
curvePreferences negotiates it with modern clients. The framework writes the list
out anyway, so the post-quantum leg is a reviewed setting instead of a toolchain
default that a later change could drop without anyone noticing. Instances tune it
with TLS_CURVE_PREFERENCES; an empty list leaves Traefik's own default in place.
"""
import pathlib

import jinja2
import pytest
import yaml

V1 = pathlib.Path(__file__).resolve().parents[1]
ROLES = ("skfence", "skfenceha")

DEFAULT_CURVES = ["X25519MLKEM768", "X25519", "CurveP256", "CurveP384", "CurveP521"]

# Names Traefik's pkg/tls CurveIDs map accepts, by the first release that knows them.
# Any other name makes Traefik reject the whole TLS option ("invalid CurveID").
TRAEFIK_CURVE_NAMES_V3_5 = {
    "secp256r1", "CurveP256", "secp384r1", "CurveP384", "secp521r1", "CurveP521",
    "x25519", "X25519", "x25519mlkem768", "X25519MLKEM768",
}
TRAEFIK_CURVE_NAMES_V3_7_10 = TRAEFIK_CURVE_NAMES_V3_5 | {
    "secp256r1mlkem768", "SecP256r1MLKEM768", "secp384r1mlkem1024", "SecP384r1MLKEM1024",
}


def _render(svc, vars_):
    src = V1 / "ansible" / "core" / svc / "src" / "config" / svc / "dynamic-tls.yml.j2"
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["bool"] = lambda v: str(v).strip().lower() in ("1", "true", "yes", "on") if not isinstance(v, bool) else v
    return yaml.safe_load(env.from_string(src.read_text()).render(**vars_))["tls"]["options"]


@pytest.mark.parametrize("svc", ROLES)
def test_every_option_puts_the_hybrid_group_first_by_default(svc):
    opts = _render(svc, {svc: {}})
    assert opts, "no TLS options rendered"
    for name, opt in opts.items():
        assert opt["curvePreferences"] == DEFAULT_CURVES, name
        assert opt["curvePreferences"][0] == "X25519MLKEM768", name


@pytest.mark.parametrize("svc", ROLES)
def test_default_keeps_classical_fallbacks(svc):
    # Clients without ML-KEM (older browsers, curl on OpenSSL < 3.5) must still connect.
    curves = _render(svc, {svc: {}})["default"]["curvePreferences"]
    assert {"X25519", "CurveP256"} <= set(curves)


def test_default_names_work_on_traefik_3_5_and_newer():
    assert set(DEFAULT_CURVES) <= TRAEFIK_CURVE_NAMES_V3_5


@pytest.mark.parametrize("svc", ROLES)
def test_instance_list_replaces_the_default(svc):
    custom = ["X25519MLKEM768", "SecP256r1MLKEM768", "X25519"]
    opts = _render(svc, {svc: {"TLS_CURVE_PREFERENCES": custom}})
    assert all(opt["curvePreferences"] == custom for opt in opts.values())
    assert set(custom) <= TRAEFIK_CURVE_NAMES_V3_7_10


@pytest.mark.parametrize("svc", ROLES)
def test_empty_list_leaves_traefik_default(svc):
    opts = _render(svc, {svc: {"TLS_CURVE_PREFERENCES": []}})
    assert all("curvePreferences" not in opt for opt in opts.values())


@pytest.mark.parametrize("svc", ROLES)
def test_curve_knob_does_not_touch_sni_strict(svc):
    opts = _render(svc, {svc: {"TLS_CURVE_PREFERENCES": [], "DEFAULT_SNI_STRICT": True}})
    assert opts["default"]["sniStrict"] is True
    assert opts["modern"]["sniStrict"] is True


@pytest.mark.parametrize("svc", ROLES)
@pytest.mark.parametrize("trim_blocks", [True, False])
def test_header_comment_does_not_swallow_the_tls_key(svc, trim_blocks):
    # Ansible renders with trim_blocks; a whitespace-stripping {#- once glued the
    # last header comment line onto "tls:", turning the whole file into a comment.
    src = V1 / "ansible" / "core" / svc / "src" / "config" / svc / "dynamic-tls.yml.j2"
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=trim_blocks)
    env.filters["bool"] = lambda v: v
    doc = yaml.safe_load(env.from_string(src.read_text()).render(**{svc: {}}))
    assert set(doc) == {"tls"}


@pytest.mark.parametrize("svc", ROLES)
def test_pinned_traefik_knows_every_default_name(svc):
    # The image the role ships must be new enough for the names it writes.
    tpl = (V1 / "ansible" / "core" / svc / "src" / "config" / svc / f"{svc}.yml.j2").read_text()
    assert "traefik:v3.7.19@" in tpl
    assert set(DEFAULT_CURVES) <= TRAEFIK_CURVE_NAMES_V3_7_10

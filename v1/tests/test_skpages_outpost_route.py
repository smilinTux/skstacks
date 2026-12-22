"""skpages: with Authentik on the private router, /outpost.goauthentik.io/ on the host goes to sksso.

Without that router a signed-in request for /outpost.goauthentik.io/sign_out passed forward auth and
reached Caddy (404), so nobody could sign out from the site. With AUTH false (no authentik in the chain)
there is no outpost router.
"""
import pathlib

import jinja2
import pytest
import yaml

V1 = pathlib.Path(__file__).resolve().parents[1]
TEMPLATE = V1 / "ansible/optional/skpages/src/config/skpages/skpages.yml.j2"


def labels(env="prod", **over):
    rsfx = "" if env == "prod" else "-" + env
    ctx = {
        "env": env, "skpages": {}, "skpages_uid": 33, "skpages_gid": 33, "skpages_docroot": "/srv/example",
        "skpages_fqdn": "pages%s.example.com" % rsfx, "skpages_certresolver": "main",
        "skpages_middlewares": "default@file,authentik@file", "skpages_middlewares_public": "default@file",
    }
    ctx.update(over)
    e = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True, keep_trailing_newline=True)
    out = yaml.safe_load(e.from_string(TEMPLATE.read_text()).render(**ctx))
    return dict(x.split("=", 1) for x in out["services"]["caddy"]["deploy"]["labels"])


@pytest.mark.parametrize("env,router,service", [
    ("prod", "skpages-outpost", "sksso-server@swarm"),
    ("staging", "skpages-staging-outpost", "sksso-staging-server@swarm"),
])
def test_outpost_router_goes_to_sksso_without_auth(env, router, service):
    lb = labels(env)
    p = "traefik.http.routers.%s." % router
    assert lb[p + "rule"].endswith("&& PathPrefix(`/outpost.goauthentik.io/`)")
    assert lb[p + "service"] == service
    assert lb[p + "middlewares"] == "default-no-error-pages@file"
    assert "authentik" not in lb[p + "middlewares"]
    assert int(lb[p + "priority"]) > 0 and lb[p + "tls"] == "true"


def test_outpost_router_knobs():
    lb = labels(skpages_outpost_service="custom@file", skpages_middlewares_outpost="default@file")
    assert lb["traefik.http.routers.skpages-outpost.service"] == "custom@file"
    assert lb["traefik.http.routers.skpages-outpost.middlewares"] == "default@file"


def test_no_outpost_router_without_authentik():
    lb = labels(skpages_middlewares="default@file")
    assert not any(k.startswith("traefik.http.routers.skpages-outpost.") for k in lb)
    assert lb["traefik.http.routers.skpages.middlewares"] == "default@file"

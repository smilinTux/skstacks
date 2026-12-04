"""optional/skjump's Authentik provisioner against a fake Authentik API.

Guacamole's OpenID extension implements the implicit flow only, so the
provider must be a public client (no secret ever leaves Authentik) that
allows the implicit grant on Authentik 2026.2+, signs with a key (a JWKS
needs one) and puts the claims into the id_token. Covered: the fields of a
fresh provider and application, an unchanged second run, drift repaired,
the older API (no grant_types, newline redirect URIs) and the missing
config / API error exits, with the token never printed."""
import importlib.util
import io
import json
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "ansible/optional/skjump/src/skjump/authentik_provision.py"
# A unique module name: skrac's tests import their own authentik_provision.
_spec = importlib.util.spec_from_file_location("skjump_authentik_provision", SRC)
ap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ap)

TOKEN = "t" * 40


class FakeApi:
    def __init__(self, version):
        self.version = version
        self.provider = None
        self.application = None
        self.writes = []

    def get(self, path):
        assert path == "/admin/version/"
        return {"version_current": self.version}

    def first(self, path, **q):
        if path == "/providers/oauth2/":
            return dict(self.provider) if self.provider else None
        if path == "/flows/instances/":
            return {"pk": f"flow-{q['slug']}"}
        if path == "/crypto/certificatekeypairs/":
            return {"pk": "kp-1"}
        return {"pk": f"pm-{q.get('managed', q.get('scope_name'))}"}

    def call(self, method, path, body=None):
        if method != "GET":
            self.writes.append((method, path, body))
        if path.startswith("/core/applications/"):
            if method == "GET":
                if self.application is None:
                    raise ap.ApiError(f"GET {path}: HTTP 404")
                return dict(self.application)
            self.application = {**(self.application or {}), **body}
            return dict(self.application)
        if method == "POST":
            self.provider = {"pk": 7, **body}
        elif method == "PATCH":
            self.provider.update(body)
        return dict(self.provider)


CFG = {"provider_name": "skjump", "client_id": "skjump",
       "authorization_flow": "default-provider-authorization-implicit-consent",
       "invalidation_flow": "default-provider-invalidation-flow",
       "signing_key": "authentik Self-signed Certificate",
       "redirect_uris": ["https://jump.example.test/"],
       "app_name": "SKJump (Guacamole)", "app_slug": "skjump",
       "launch_url": "https://jump.example.test/", "open_in_new_tab": True}


def test_fresh_provider_is_a_public_implicit_client_on_2026(capsys):
    api = FakeApi("2026.8.5")
    ap.provision(api, CFG)
    p = api.provider
    assert p["client_type"] == "public" and "client_secret" not in p
    assert p["grant_types"] == ["implicit"]
    assert p["client_id"] == "skjump" and p["name"] == "skjump"
    assert p["include_claims_in_id_token"] is True
    assert p["issuer_mode"] == "per_provider" and p["sub_mode"] == "user_id"
    assert p["signing_key"] == "kp-1"
    assert p["authorization_flow"] == "flow-default-provider-authorization-implicit-consent"
    assert p["invalidation_flow"] == "flow-default-provider-invalidation-flow"
    assert p["redirect_uris"] == [{"matching_mode": "strict", "url": "https://jump.example.test/"}]
    assert p["property_mappings"] == [f"pm-{m}" for m in ap.MANAGED_SCOPES.values()]
    assert api.application == {"name": "SKJump (Guacamole)", "slug": "skjump", "provider": 7,
                               "meta_launch_url": "https://jump.example.test/", "open_in_new_tab": True}
    out = capsys.readouterr().out
    assert "provider: created" in out and "application: created" in out


def test_second_run_is_unchanged(capsys):
    api = FakeApi("2026.8.5")
    ap.provision(api, CFG)
    api.writes.clear()
    capsys.readouterr()
    # Authentik adds fields of its own to every redirect URI it returns
    api.provider["redirect_uris"] = [dict(u, redirect_uri_type="authorization") for u in api.provider["redirect_uris"]]
    ap.provision(api, CFG)
    assert api.writes == []
    out = capsys.readouterr().out
    assert "provider: unchanged" in out and "application: unchanged" in out


def test_drift_is_repaired_field_by_field(capsys):
    api = FakeApi("2026.8.5")
    ap.provision(api, CFG)
    api.provider.update(grant_types=[], client_type="confidential")
    api.writes.clear()
    ap.provision(api, CFG)
    assert api.writes == [("PATCH", "/providers/oauth2/7/", {"client_type": "public", "grant_types": ["implicit"]})]
    assert "provider: updated (client_type, grant_types)" in capsys.readouterr().out


def test_older_authentik_gets_no_grant_types_and_newline_redirects():
    api = FakeApi("2024.4.2")
    ap.provision(api, CFG)
    assert "grant_types" not in api.provider
    assert api.provider["redirect_uris"] == "https://jump.example.test/"


def test_2025_has_no_grant_types_but_structured_redirects():
    api = FakeApi("2025.12.3")
    ap.provision(api, CFG)
    assert "grant_types" not in api.provider
    assert api.provider["redirect_uris"][0]["matching_mode"] == "strict"


def test_open_in_new_tab_accepts_a_templated_string():
    api = FakeApi("2026.8.5")
    ap.provision(api, CFG | {"open_in_new_tab": "False"})
    assert api.application["open_in_new_tab"] is False


def run_main(monkeypatch, capsys, cfg):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(cfg)))
    rc = ap.main()
    out = capsys.readouterr()
    return rc, out.out + out.err


def test_missing_config_exits_2_without_a_secret_or_client_secret(monkeypatch, capsys):
    cfg = {"url": "http://sksso-prod_server:9000", "token": TOKEN} | CFG
    del cfg["signing_key"]
    rc, out = run_main(monkeypatch, capsys, cfg)
    assert rc == 2 and "missing config: signing_key" in out and TOKEN not in out
    assert "client_secret" not in ap.REQUIRED


def test_api_error_exits_1_without_the_token(monkeypatch, capsys):
    class Boom(ap.Api):
        def call(self, method, path, body=None, ok=(200, 201, 204)):
            raise ap.ApiError(f"{method} {path}: HTTP 403: forbidden")
    monkeypatch.setattr(ap, "Api", Boom)
    rc, out = run_main(monkeypatch, capsys, {"url": "http://sksso-prod_server:9000", "token": TOKEN} | CFG)
    assert rc == 1 and "authentik provisioning failed" in out and TOKEN not in out


def test_api_sends_the_token_as_a_header_and_the_host(monkeypatch):
    seen = {}

    class Resp:
        status = 200

        def read(self):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout):
        seen["auth"] = req.get_header("Authorization")
        seen["host"] = req.get_header("Host")
        seen["url"] = req.full_url
        return Resp()

    monkeypatch.setattr(ap.urllib.request, "urlopen", fake_urlopen)
    assert ap.Api("http://sksso-prod_server:9000/", "sso.example.test", TOKEN).get("/admin/version/") == {"ok": True}
    assert seen == {"auth": "Bearer " + TOKEN, "host": "sso.example.test",
                    "url": "http://sksso-prod_server:9000/api/v3/admin/version/"}


@pytest.mark.parametrize("version,want", [("2026.2.0", (2026, 2)), ("2024.8.1", (2024, 8)), ("2025.10-rc1", (2025, 10))])
def test_version_tuple(version, want):
    assert ap.version_tuple(version) == want

"""optional/skrac's Authentik provisioner sets OAuth2 grant_types on 2026.2+.

Authentik 2026.2 added OAuth2Provider.grant_types and gives a provider
created without it an empty list, so MeshCentral's sign-in would fail with
invalid_request on a fresh install. Happy path (2026.8 gets the code flow),
edge case (a provider left with [] by an older deploy is repaired), and the
older-API case (2025.12 is never sent the unknown field). Also reads the
version from the /admin/version/ shape of each release it supports,
including 2026.11's."""
import sys
from pathlib import Path

import pytest

from authentik_api_fixtures import VERSION_TAGS, admin_version

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ansible/optional/skrac/src/skrac"))
import authentik_provision as ap  # noqa: E402


class FakeApi:
    def __init__(self, version, version_body=None):
        self.version = version
        self.version_body = version_body
        self.provider = None
        self.application = None

    def get(self, path):
        assert path == "/admin/version/"
        return self.version_body if self.version_body is not None else {"version_current": self.version}

    def first(self, path, **q):
        if path == "/providers/oauth2/":
            return dict(self.provider) if self.provider else None
        return {"pk": f"pk-{path}"}

    def call(self, method, path, body=None):
        if path.startswith("/core/applications/"):
            if method == "GET":
                if self.application is None:
                    raise ap.ApiError(f"GET {path}: HTTP 404")
                return dict(self.application)
            self.application = {**(self.application or {}), **body}
            return self.application
        if method == "POST":
            self.provider = {"pk": 7, **body}
        elif method == "PATCH":
            self.provider.update(body)
        return dict(self.provider)


CFG = {"provider_name": "skrac", "client_id": "skrac", "client_secret": "s" * 32,
       "authorization_flow": "f", "invalidation_flow": "i", "signing_key": "k",
       "redirect_uris": ["https://rac.example.test/auth-oidc-callback"],
       "app_name": "SKRac", "app_slug": "skrac", "launch_url": "https://rac.example.test/"}


def test_code_flow_grant_types_on_2026():
    api = FakeApi("2026.8.5")
    ap.provision(api, CFG)
    assert api.provider["grant_types"] == ["authorization_code", "refresh_token"]


def test_empty_grant_list_is_repaired(capsys):
    api = FakeApi("2026.8.5")
    ap.provision(api, CFG)
    api.provider["grant_types"] = []
    ap.provision(api, CFG)
    assert api.provider["grant_types"] == ["authorization_code", "refresh_token"]
    assert "grant_types" in capsys.readouterr().out


def test_older_authentik_is_not_sent_grant_types():
    api = FakeApi("2025.12.3")
    ap.provision(api, CFG)
    assert "grant_types" not in api.provider


def test_redirect_uri_fields_added_by_authentik_are_not_drift(capsys):
    api = FakeApi("2026.8.5")
    ap.provision(api, CFG)
    api.provider["redirect_uris"] = [dict(u, redirect_uri_type="authorization") for u in api.provider["redirect_uris"]]
    capsys.readouterr()
    ap.provision(api, CFG)
    out = capsys.readouterr().out
    assert "provider: updated (client_secret (secret))" in out  # secrets always resend; nothing else drifts


@pytest.mark.parametrize("tag", VERSION_TAGS)
def test_reads_the_version_from_each_releases_answer(tag, capsys):
    body = admin_version(tag)
    api = FakeApi(None, version_body=body)
    ap.provision(api, CFG)
    assert f"authentik: {body['version_current']}" in capsys.readouterr().out
    version = ap.version_tuple(body["version_current"])
    assert isinstance(api.provider["redirect_uris"], list) is (version >= (2024, 8))
    assert ("grant_types" in api.provider) is (version >= (2026, 2))


@pytest.mark.parametrize("body", [{}, {"version_current": None}, {"version_current": ""},
                                  {"version_current": {"version": "2026.11.0"}}, []])
def test_a_version_answer_without_a_version_string_fails_clearly(body):
    api = FakeApi(None, version_body=body)
    with pytest.raises(ap.ApiError, match="no version_current string"):
        ap.provision(api, CFG)
    assert api.provider is None  # nothing written

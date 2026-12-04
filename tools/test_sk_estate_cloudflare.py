"""cloudflare_ro.py is read only: GET with a bearer header, token never in a URL or an error."""
from __future__ import annotations

import http.server
import json
import sys
import threading
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from sk_estate import cloudflare_ro as cf  # noqa: E402

TOKEN = "test-token-not-real"


def fixture_transport(table):
    seen = []

    def transport(url, headers, timeout):
        seen.append((url, dict(headers)))
        for key, (status, body) in table.items():
            if url.endswith(key) or key in url:
                return status, json.dumps(body).encode()
        return 404, b'{"success": false, "errors": [{"code": 7003, "message": "no route"}]}'
    transport.seen = seen
    return transport


def test_verify_find_zone_dns_and_tunnels_from_fixtures():
    t = fixture_transport({
        "/user/tokens/verify": (200, {"success": True, "result": {"status": "active"}}),
        "/zones?name=example.com": (200, {"success": True, "result": [{"id": "z1", "status": "active"}]}),
        "/zones/z1/dns_records?per_page=5&name=a.example.com": (200, {"success": True, "result": [{"type": "A"}]}),
        "/accounts/a1/cfd_tunnel": (200, {"success": True, "result": []}),
    })
    c = cf.CloudflareRO(TOKEN, transport=t)
    assert c.verify_token() == {"status": "active"}
    assert c.find_zones("example.com")[0]["id"] == "z1"
    assert c.list_dns_records("z1", name="a.example.com") == [{"type": "A"}]
    assert c.list_tunnels("a1") == []
    assert all(h["Authorization"] == f"Bearer {TOKEN}" for _, h in t.seen)
    assert all(TOKEN not in url for url, _ in t.seen)


def test_errors_carry_the_api_message_and_never_the_token():
    t = fixture_transport({"/user/tokens/verify": (401, {"success": False, "errors": [{"code": 1000, "message": "Invalid API Token"}]})})
    with pytest.raises(cf.CloudflareError) as exc:
        cf.CloudflareRO(TOKEN, transport=t).verify_token()
    assert exc.value.status == 401 and exc.value.codes == (1000,) and TOKEN not in str(exc.value)


def test_account_owned_tokens_fall_back_to_the_account_endpoint():
    t = fixture_transport({
        "/user/tokens/verify": (401, {"success": False, "errors": [{"code": 1000, "message": "Invalid API Token"}]}),
        "/accounts/a1/tokens/verify": (200, {"success": True, "result": {"status": "active"}}),
    })
    assert cf.CloudflareRO(TOKEN, transport=t).verify_token("a1") == {"status": "active"}
    with pytest.raises(cf.CloudflareError):
        cf.CloudflareRO(TOKEN, transport=t).verify_token()  # no account id: no fallback


def test_success_false_with_200_is_an_error_and_non_json_is_an_error():
    t = fixture_transport({"/zones": (200, {"success": False, "errors": [{"message": "nope"}]})})
    with pytest.raises(cf.CloudflareError, match="nope"):
        cf.CloudflareRO(TOKEN, transport=t).find_zones("x.example.com")
    with pytest.raises(cf.CloudflareError, match="not JSON"):
        cf.CloudflareRO(TOKEN, transport=lambda u, h, t: (502, b"<html>")).find_zones("x.example.com")


def test_module_has_no_write_verbs():
    src = (HERE / "sk_estate" / "cloudflare_ro.py").read_text()
    assert 'method="GET"' in src
    for verb in ("POST", "PUT", "PATCH", "DELETE"):
        assert f'"{verb}"' not in src and f"'{verb}'" not in src


def test_the_real_transport_only_sends_get_and_a_bearer_header_to_a_loopback_server():
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def _answer(self):
            seen.append((self.command, self.path, self.headers.get("Authorization"), self.headers.get("Content-Length")))
            body = json.dumps({"success": True, "result": {"status": "active"}}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = cf.CloudflareRO(TOKEN, base=f"http://127.0.0.1:{srv.server_port}/client/v4")
        c.verify_token()
        c.find_zones("example.com")
        c.list_dns_records("z1", per_page=1)
        c.list_tunnels("a1")
    finally:
        srv.shutdown()
    assert {s[0] for s in seen} == {"GET"} and len(seen) == 4
    assert all(s[2] == f"Bearer {TOKEN}" and TOKEN not in s[1] and s[3] is None for s in seen)


def test_unreachable_server_is_a_clean_error():
    c = cf.CloudflareRO(TOKEN, base="http://127.0.0.1:9/client/v4", timeout=1)
    with pytest.raises(cf.CloudflareError, match="request failed") as exc:
        c.verify_token()
    assert TOKEN not in str(exc.value)


def test_a_redirect_is_not_followed_and_the_token_is_not_resent():
    hits = {"target": []}

    class Target(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits["target"].append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    target = http.server.HTTPServer(("127.0.0.1", 0), Target)

    class Redirector(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target.server_port}/stolen")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    red = http.server.HTTPServer(("127.0.0.1", 0), Redirector)
    for s in (target, red):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        c = cf.CloudflareRO(TOKEN, base=f"http://127.0.0.1:{red.server_port}/client/v4")
        with pytest.raises(cf.CloudflareError, match="redirect") as exc:
            c.verify_token()
    finally:
        red.shutdown()
        target.shutdown()
    assert hits["target"] == [] and TOKEN not in str(exc.value)


@pytest.mark.parametrize("base", ["http://api.example.com/client/v4", "ftp://127.0.0.1/x", "api.example.com"])
def test_the_base_must_be_https_or_loopback_http(base):
    with pytest.raises(cf.CloudflareError, match="https"):
        cf.CloudflareRO(TOKEN, base=base)
    cf.CloudflareRO(TOKEN, base="https://api.example.com/client/v4")

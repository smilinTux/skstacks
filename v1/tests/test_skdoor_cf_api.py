"""skdoor's Cloudflare client (optional/skdoor/src/skdoor/cf_api.py).

Every test runs cf_api against a loopback fake of the Cloudflare API v4 whose
answers are built from the hand-written fixtures in fixtures/skdoor/ (same
envelope and object shapes as the real API, fake ids, fake token). Nothing
reaches the network. The fake keeps state (tunnels, ingress, DNS records) and
logs every call, so the tests can prove:

* idempotency: a second apply (and a plan after it) changes nothing and makes
  no write call;
* ownership: a tunnel or DNS record skdoor did not create is refused, unless
  ADOPT_DNS for DNS; teardown deletes only what the record file lists, and the
  tunnel only when the record says the kit created it;
* the ingress never lists a private or private-sso host and ends with a 404;
* the token never leaves CF_API_TOKEN: not in argv, not in stdout, not in the
  record file.
"""
from __future__ import annotations

import copy
import http.server
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import urllib.parse
import uuid
from pathlib import Path

import pytest

import http_test_server

TESTS = Path(__file__).resolve().parent
FIX = TESTS / "fixtures" / "skdoor"
CF_API = TESTS.parent / "ansible" / "optional" / "skdoor" / "src" / "skdoor" / "cf_api.py"
TOKEN = "test-token-not-real"
CONNECTOR_TOKEN = "connector-test-token-not-real"

_spec = importlib.util.spec_from_file_location("skdoor_cf_api", CF_API)
cf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cf)


def fixture(name):
    return json.loads((FIX / name).read_text())


ZONE = fixture("zones.json")["result"][0]
ZONE_ID = ZONE["id"]
ACCOUNT_ID = ZONE["account"]["id"]


class FakeCloudflare:
    """State plus a call log; the HTTP handler below maps routes onto it."""

    def __init__(self):
        self.zones = [copy.deepcopy(ZONE)]
        self.tunnels = {}
        self.configs = {}
        self.dns = {}
        self.calls = []
        self.deny = set()  # (method, path suffix) answered 403
        self.fail = {}  # (method, path suffix) -> list of HTTP codes to answer first
        self.redirect = set()  # (method, path suffix) answered 302 to /elsewhere
        self.user_verify_ok = True
        self.connector_token = CONNECTOR_TOKEN

    # helpers for seeding state
    def add_tunnel(self, name, config_src="cloudflare"):
        t = copy.deepcopy(fixture("tunnel.json")["result"])
        t.update(id=str(uuid.uuid4()), name=name, config_src=config_src)
        self.tunnels[t["id"]] = t
        self.configs[t["id"]] = copy.deepcopy(fixture("configurations.json")["result"]["config"])
        return t["id"]

    def add_dns(self, name, rtype, content, proxied=False, comment=""):
        r = copy.deepcopy(fixture("dns_record.json")["result"])
        r.update(id=uuid.uuid4().hex, name=name, type=rtype, content=content, proxied=proxied, comment=comment)
        self.dns[r["id"]] = r
        return r["id"]

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]

    def records(self, name=None):
        return sorted(((r["name"], r["type"], r["content"], r["proxied"]) for r in self.dns.values()
                       if name is None or r["name"] == name))


def _ok(result):
    return 200, {"success": True, "errors": [], "messages": [], "result": result}


def _err(code, fixture_name):
    return code, fixture(fixture_name)


def route(fake, method, path, query, body):
    for (m, suffix), codes in fake.fail.items():
        if m == method and path.endswith(suffix) and codes:
            return codes.pop(0), {"success": False, "errors": [{"code": 971, "message": "Please wait"}],
                                  "messages": [], "result": None}
    for m, suffix in fake.deny:
        if m == method and path.endswith(suffix):
            return _err(403, "error_auth.json")
    parts = [p for p in path.split("/") if p][2:]  # drop client/v4
    if parts == ["zones"] and method == "GET":
        return _ok([z for z in fake.zones if z["name"] == query.get("name")])
    if parts == ["user", "tokens", "verify"]:
        return _ok(fixture("token_verify.json")["result"]) if fake.user_verify_ok else _err(401, "error_auth.json")
    if parts[:1] == ["accounts"]:
        if parts[1] != ACCOUNT_ID:
            return _err(403, "error_auth.json")
        rest = parts[2:]
        if rest == ["tokens", "verify"]:
            return _ok(fixture("token_verify.json")["result"])
        if rest == ["cfd_tunnel"] and method == "GET":
            want_deleted = query.get("is_deleted") == "true"
            return _ok([t for t in fake.tunnels.values()
                        if t["name"] == query.get("name") and bool(t["deleted_at"]) == want_deleted])
        if rest == ["cfd_tunnel"] and method == "POST":
            tid = fake.add_tunnel(body["name"], body.get("config_src", "local"))
            return _ok(fake.tunnels[tid])
        if rest[:1] == ["cfd_tunnel"] and len(rest) >= 2:
            tid = rest[1]
            if tid not in fake.tunnels:
                return _err(404, "error_not_found.json")
            sub = rest[2:]
            if not sub and method == "GET":
                return _ok(fake.tunnels[tid])
            if not sub and method == "DELETE":
                if fake.tunnels[tid]["connections"]:
                    return _err(400, "error_auth.json")
                fake.tunnels[tid]["deleted_at"] = "2026-12-03T01:00:00Z"
                return _ok(fake.tunnels[tid])
            if sub == ["connections"] and method == "DELETE":
                fake.tunnels[tid]["connections"] = []
                return _ok(None)
            if sub == ["token"] and method == "GET":
                return _ok(fake.connector_token)
            if sub == ["configurations"] and method == "GET":
                return _ok({"tunnel_id": tid, "version": 1, "config": fake.configs[tid], "source": "cloudflare"})
            if sub == ["configurations"] and method == "PUT":
                fake.configs[tid] = body["config"]
                return _ok({"tunnel_id": tid, "version": 2, "config": body["config"]})
    if parts[:1] == ["zones"] and len(parts) >= 3 and parts[2] == "dns_records":
        if parts[1] != ZONE_ID:
            return _err(403, "error_auth.json")
        rid = parts[3] if len(parts) > 3 else None
        if rid is None and method == "GET":
            return _ok([r for r in fake.dns.values() if r["name"] == query.get("name")])
        if rid is None and method == "POST":
            for r in fake.dns.values():
                # Cloudflare's rule: below the apex a CNAME stands alone; at the
                # apex (flattened) it only excludes A and AAAA.
                if r["name"] != body["name"] or "CNAME" not in (r["type"], body["type"]):
                    continue
                other = body["type"] if r["type"] == "CNAME" else r["type"]
                if body["name"] != ZONE["name"] or other in ("A", "AAAA", "CNAME"):
                    return _err(400, "error_auth.json")
            new = fake.add_dns(body["name"], body["type"], body["content"], body.get("proxied", False),
                               body.get("comment", ""))
            return _ok(fake.dns[new])
        if rid not in fake.dns:
            return _err(404, "error_not_found.json")
        if method == "GET":
            return _ok(fake.dns[rid])
        if method == "PATCH":
            fake.dns[rid].update({k: v for k, v in body.items() if k in ("content", "proxied", "comment", "type")})
            return _ok(fake.dns[rid])
        if method == "DELETE":
            del fake.dns[rid]
            return _ok({"id": rid})
    return _err(404, "error_not_found.json")


def make_handler(fake):
    class Handler(http.server.BaseHTTPRequestHandler):
        def _serve(self):
            parsed = urllib.parse.urlparse(self.path)
            query = dict(urllib.parse.parse_qsl(parsed.query))
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            fake.calls.append((self.command, parsed.path, query, body, self.headers.get("Authorization")))
            if parsed.path == "/elsewhere":
                code, doc = _ok("redirected")
            elif any(m == self.command and parsed.path.endswith(sfx) for m, sfx in fake.redirect):
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            elif self.headers.get("Authorization") != "Bearer " + TOKEN:
                code, doc = _err(403, "error_auth.json")
            else:
                code, doc = route(fake, self.command, parsed.path, query, body)
            raw = json.dumps(doc).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _serve

        def log_message(self, *args):
            pass

    return Handler


@pytest.fixture
def fake(monkeypatch):
    state = FakeCloudflare()
    server = http_test_server.start(http_test_server.ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state)))
    monkeypatch.setenv("CF_API_BASE", f"http://127.0.0.1:{server.server_address[1]}/client/v4")
    monkeypatch.setenv("CF_API_TOKEN", TOKEN)
    monkeypatch.setattr(cf.Client, "retry_delay", 0)
    try:
        yield state
    finally:
        http_test_server.stop(server)


HOSTS = [
    {"name": "app.example.com", "visibility": "public"},
    {"name": "sso.example.com", "visibility": "sso"},
    {"name": "notes.example.com", "visibility": "private"},
    {"name": "admin.example.com", "visibility": "private-sso"},
]


def make_spec(tmp_path, **over):
    spec = {
        "version": 1, "mode": "tunnel", "tunnel_source": "api", "tunnel_name": "skdoor-render-prod",
        "tunnel_id": "", "account_id": "", "zone": "example.com",
        "origin_service": "https://skfence-prod_traefik:443", "hosts": copy.deepcopy(HOSTS),
        "private_address_v4": "198.51.100.10", "private_address_v6": "",
        "public_address_v4": "", "public_address_v6": "", "dns_proxied": False, "adopt_dns": False,
    }
    spec.update(over)
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec))
    return path


def cli(tmp_path, command, spec=None, token_out=True):
    spec = spec or tmp_path / "spec.json"
    argv = [command, "--spec", str(spec), "--record", str(tmp_path / "record.json")]
    if token_out:
        argv += ["--token-out", str(tmp_path / "tunnel_token")]
    out = io.StringIO()
    code = cf.run(argv, out=out)
    return code, json.loads(out.getvalue()), out.getvalue()


def record(tmp_path):
    return json.loads((tmp_path / "record.json").read_text())


def mode_of(path):
    return stat.S_IMODE(os.stat(path).st_mode)


# --------------------------------------------------------------------------
# apply: the happy path


def test_apply_creates_tunnel_ingress_dns_and_record(fake, tmp_path):
    make_spec(tmp_path)
    code, out, raw = cli(tmp_path, "apply")
    assert code == 0, out
    assert out["errors"] == [] and out["changed"] is True
    (tid,) = fake.tunnels
    assert out["tunnel_id"] == tid
    assert fake.tunnels[tid]["config_src"] == "cloudflare"
    assert [a["action"] for a in out["actions"]][:2] == ["create_tunnel", "put_ingress"]
    # DNS: tunnel CNAMEs for the door hosts, tailnet A records for the private ones
    assert fake.records() == sorted([
        ("app.example.com", "CNAME", f"{tid}.cfargotunnel.com", True),
        ("sso.example.com", "CNAME", f"{tid}.cfargotunnel.com", True),
        ("notes.example.com", "A", "198.51.100.10", False),
        ("admin.example.com", "A", "198.51.100.10", False),
    ])
    assert all(r["comment"] == "managed by skdoor skdoor-render-prod" for r in fake.dns.values())
    # the connector token went to the file, 0600, and nowhere else
    assert (tmp_path / "tunnel_token").read_text() == CONNECTOR_TOKEN
    assert mode_of(tmp_path / "tunnel_token") == 0o600
    assert CONNECTOR_TOKEN not in raw and TOKEN not in raw
    rec = record(tmp_path)
    assert mode_of(tmp_path / "record.json") == 0o600
    assert rec["tunnel"] == {"id": tid, "name": "skdoor-render-prod", "created_by_kit": True,
                             "ingress_written": True}
    assert rec["zone"] == "example.com" and rec["zone_id"] == ZONE_ID and rec["account_id"] == ACCOUNT_ID
    assert sorted(r["id"] for r in rec["dns_records"]) == sorted(fake.dns)
    text = (tmp_path / "record.json").read_text()
    assert TOKEN not in text and CONNECTOR_TOKEN not in text


def test_ingress_lists_door_hosts_only_and_ends_with_404(fake, tmp_path):
    make_spec(tmp_path)
    assert cli(tmp_path, "apply")[0] == 0
    (cfg,) = fake.configs.values()
    rules = cfg["ingress"]
    assert rules[-1] == {"service": "http_status:404"}
    assert [r.get("hostname") for r in rules[:-1]] == ["app.example.com", "sso.example.com"]
    for r in rules[:-1]:
        assert r["service"] == "https://skfence-prod_traefik:443"
        assert r["originRequest"] == {"originServerName": r["hostname"]}
    dumped = json.dumps(cfg)
    assert "notes.example.com" not in dumped and "admin.example.com" not in dumped


@pytest.mark.parametrize("hosts", [
    [],
    [{"name": "a.example.com", "visibility": "private"}],
    [{"name": "b.example.com", "visibility": "private-sso"}, {"name": "c.example.com", "visibility": "sso"}],
    HOSTS,
])
def test_desired_ingress_never_contains_a_private_host(hosts):
    spec = cf.validate_spec({"zone": "example.com", "tunnel_name": "t", "origin_service": "https://o:443",
                             "hosts": hosts, "private_address_v4": "198.51.100.1"})
    rules = cf.desired_ingress(spec)["ingress"]
    private = {h["name"] for h in hosts if h["visibility"].startswith("private")}
    assert not private & {r.get("hostname") for r in rules}
    assert rules[-1] == {"service": "http_status:404"} and "hostname" not in rules[-1]


# --------------------------------------------------------------------------
# idempotency


def test_second_apply_and_plan_change_nothing(fake, tmp_path):
    make_spec(tmp_path)
    assert cli(tmp_path, "apply")[0] == 0
    before = len(fake.calls)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 0 and out["changed"] is False and out["actions"] == []
    assert [c for c in fake.calls[before:] if c[0] != "GET"] == []
    code, out, _ = cli(tmp_path, "plan")
    assert code == 0 and out["changed"] is False and out["actions"] == []
    assert [c for c in fake.calls[before:] if c[0] != "GET"] == []


def test_ingress_compare_ignores_api_extras():
    # What GET returns (empty originRequest on the catch-all, warp-routing) equals what was PUT.
    got = {"ingress": [{"hostname": "app.example.com", "service": "https://o:443",
                        "originRequest": {"originServerName": "app.example.com", "noTLSVerify": None}},
                       {"service": "http_status:404", "originRequest": {}}],
           "warp-routing": {"enabled": False}}
    put = {"ingress": [{"hostname": "app.example.com", "service": "https://o:443",
                        "originRequest": {"originServerName": "app.example.com"}},
                       {"service": "http_status:404"}]}
    assert cf.normalize_ingress(got) == cf.normalize_ingress(put)
    put["ingress"][0]["service"] = "https://other:443"
    assert cf.normalize_ingress(got) != cf.normalize_ingress(put)


def test_echoed_ingress_defaults_cause_no_put(fake, tmp_path):
    make_spec(tmp_path)
    assert cli(tmp_path, "apply")[0] == 0
    (tid,) = fake.configs
    for rule in fake.configs[tid]["ingress"]:  # what the API sends back with its defaults filled in
        rule.setdefault("originRequest", {}).update(noTLSVerify=False, connectTimeout=30, http2Origin=False)
    fake.configs[tid]["warp-routing"] = {"enabled": False}
    before = len(fake.calls)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 0 and out["actions"] == []
    assert not [c for c in fake.calls[before:] if c[0] == "PUT"]


def test_plan_on_a_fresh_zone_writes_nothing(fake, tmp_path):
    make_spec(tmp_path)
    code, out, _ = cli(tmp_path, "plan")
    assert code == 0 and out["changed"] is True
    assert [a["action"] for a in out["actions"]][:2] == ["create_tunnel", "put_ingress"]
    assert fake.writes() == [] and fake.tunnels == {} and fake.dns == {}
    assert not (tmp_path / "record.json").exists() and not (tmp_path / "tunnel_token").exists()


def test_changed_hosts_update_ingress_and_remove_stale_records(fake, tmp_path):
    make_spec(tmp_path)
    assert cli(tmp_path, "apply")[0] == 0
    (tid,) = fake.tunnels
    foreign = fake.add_dns("blog.example.com", "A", "192.0.2.7")
    # app moves to private, sso is dropped
    make_spec(tmp_path, hosts=[{"name": "app.example.com", "visibility": "private"}, HOSTS[2]])
    code, out, _ = cli(tmp_path, "apply")
    assert code == 0, out
    kinds = [(a["action"], a.get("name"), a.get("type")) for a in out["actions"]]
    assert ("put_ingress", None, None) in kinds
    # the CNAME goes before the A is created at the same name
    assert kinds.index(("delete_dns", "app.example.com", "CNAME")) < kinds.index(("create_dns", "app.example.com", "A"))
    assert ("delete_dns", "sso.example.com", "CNAME") in kinds
    assert fake.configs[tid]["ingress"] == [{"service": "http_status:404"}]
    assert fake.records("app.example.com") == [("app.example.com", "A", "198.51.100.10", False)]
    assert fake.records("sso.example.com") == []
    assert foreign in fake.dns  # never touched
    assert sorted(r["name"] for r in record(tmp_path)["dns_records"]) == ["app.example.com", "notes.example.com"]


# --------------------------------------------------------------------------
# ownership refusals


def test_existing_tunnel_not_in_record_is_refused(fake, tmp_path):
    fake.add_tunnel("skdoor-render-prod")
    make_spec(tmp_path)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 1
    assert "not in the record file" in out["errors"][0]
    assert fake.writes() == []
    assert not (tmp_path / "tunnel_token").exists()


def test_recorded_tunnel_that_vanished_is_recreated(fake, tmp_path):
    make_spec(tmp_path)
    assert cli(tmp_path, "apply")[0] == 0
    (old,) = fake.tunnels
    fake.tunnels[old]["deleted_at"] = "2026-12-03T02:00:00Z"
    code, out, _ = cli(tmp_path, "apply")
    assert code == 0, out
    new = record(tmp_path)["tunnel"]["id"]
    assert new != old and any("no longer exists" in w for w in out["warnings"])
    assert fake.records("app.example.com") == [("app.example.com", "CNAME", f"{new}.cfargotunnel.com", True)]


def test_foreign_record_is_refused_without_adopt(fake, tmp_path):
    rid = fake.add_dns("app.example.com", "CNAME", "elsewhere.example.net", proxied=True)
    make_spec(tmp_path)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 1
    assert "app.example.com already has records skdoor did not create" in out["errors"][0]
    assert fake.dns[rid]["content"] == "elsewhere.example.net"
    assert not [c for c in fake.calls if c[0] in ("POST", "PATCH", "DELETE") and "dns_records" in c[1]]


def test_foreign_cname_blocks_a_private_a_record(fake, tmp_path):
    fake.add_dns("notes.example.com", "CNAME", "elsewhere.example.net")
    make_spec(tmp_path)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 1 and "notes.example.com" in out["errors"][0]


def test_adopt_dns_takes_over_and_records_it(fake, tmp_path):
    rid = fake.add_dns("app.example.com", "CNAME", "elsewhere.example.net")
    other = fake.add_dns("notes.example.com", "AAAA", "2001:db8::5")  # not a conflict for an A
    make_spec(tmp_path, adopt_dns=True)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 0, out
    tid = record(tmp_path)["tunnel"]["id"]
    assert fake.dns[rid]["content"] == f"{tid}.cfargotunnel.com" and fake.dns[rid]["proxied"] is True
    assert ("adopt_dns", "app.example.com") in [(a["action"], a.get("name")) for a in out["actions"]]
    assert rid in [r["id"] for r in record(tmp_path)["dns_records"]]
    assert fake.dns[other]["content"] == "2001:db8::5"
    assert other not in [r["id"] for r in record(tmp_path)["dns_records"]]


def test_adopt_refuses_a_cname_next_to_other_records_before_deleting_anything(fake, tmp_path):
    a = fake.add_dns("app.example.com", "A", "192.0.2.7")
    txt = fake.add_dns("app.example.com", "TXT", "v=spf1 -all")
    make_spec(tmp_path, adopt_dns=True)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 1
    msg = out["errors"][0]
    assert "a CNAME cannot sit next to" in msg and "TXT" in msg and "A 192.0.2.7" in msg
    assert a in fake.dns and txt in fake.dns  # nothing at the name was deleted
    assert not [c for c in fake.calls if c[0] == "DELETE" and "dns_records" in c[1]]


def test_a_foreign_txt_alone_blocks_a_cname_even_without_adopt(fake, tmp_path):
    txt = fake.add_dns("sso.example.com", "TXT", "verification")
    make_spec(tmp_path)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 1 and "sso.example.com" in out["errors"][0] and "TXT" in out["errors"][0]
    assert txt in fake.dns


def test_adopt_at_the_apex_replaces_a_and_aaaa_and_keeps_mx(fake, tmp_path):
    a = fake.add_dns("example.com", "A", "192.0.2.8")
    aaaa = fake.add_dns("example.com", "AAAA", "2001:db8::8")
    mx = fake.add_dns("example.com", "MX", "mail.example.com")
    make_spec(tmp_path, adopt_dns=True, hosts=[{"name": "example.com", "visibility": "public"}])
    code, out, _ = cli(tmp_path, "apply")
    assert code == 0, out
    tid = record(tmp_path)["tunnel"]["id"]
    assert a not in fake.dns and aaaa not in fake.dns and mx in fake.dns
    assert fake.records("example.com") == sorted([("example.com", "CNAME", f"{tid}.cfargotunnel.com", True),
                                                  ("example.com", "MX", "mail.example.com", False)])
    # without ADOPT_DNS the same apex is a refusal
    fake2_a = fake.add_dns("example.com", "A", "192.0.2.9")
    (tmp_path / "record.json").unlink()
    for t in list(fake.tunnels.values()):
        t["deleted_at"] = "2026-12-03T03:00:00Z"
    for rid in [r for r, v in fake.dns.items() if v["type"] == "CNAME"]:
        del fake.dns[rid]
    make_spec(tmp_path, hosts=[{"name": "example.com", "visibility": "public"}])
    code, out, _ = cli(tmp_path, "apply")
    assert code == 1 and "ADOPT_DNS" in out["errors"][0] and fake2_a in fake.dns


def test_adopted_records_are_recorded_and_teardown_deletes_them(fake, tmp_path):
    rid = fake.add_dns("app.example.com", "CNAME", "elsewhere.example.net")
    make_spec(tmp_path, adopt_dns=True)
    assert cli(tmp_path, "apply")[0] == 0
    entry = next(r for r in record(tmp_path)["dns_records"] if r["id"] == rid)
    assert entry["adopted"] is True
    assert all("adopted" not in r for r in record(tmp_path)["dns_records"] if r["id"] != rid)
    assert cli(tmp_path, "apply")[1]["actions"] == []  # still idempotent
    assert next(r for r in record(tmp_path)["dns_records"] if r["id"] == rid)["adopted"] is True
    code, out, _ = cli(tmp_path, "teardown")
    assert code == 0 and rid not in fake.dns


def test_unreadable_record_is_a_refusal(fake, tmp_path):
    make_spec(tmp_path)
    (tmp_path / "record.json").write_text("{not json")
    code, out, _ = cli(tmp_path, "apply")
    assert code == 1 and "unreadable" in out["errors"][0]
    assert fake.calls == []


def test_record_for_another_zone_is_a_refusal(fake, tmp_path):
    make_spec(tmp_path)
    (tmp_path / "record.json").write_text(json.dumps({"version": 1, "zone": "other.example.org"}))
    code, out, _ = cli(tmp_path, "apply")
    assert code == 1 and "other.example.org" in out["errors"][0]


# --------------------------------------------------------------------------
# teardown


def test_teardown_removes_only_what_the_record_lists(fake, tmp_path):
    make_spec(tmp_path)
    assert cli(tmp_path, "apply")[0] == 0
    (tid,) = fake.tunnels
    fake.tunnels[tid]["connections"] = [{"id": "c1"}]
    foreign_same_name = fake.add_dns("notes.example.com", "AAAA", "2001:db8::9")
    foreign_other = fake.add_dns("www.example.com", "CNAME", "elsewhere.example.net")
    other_tunnel = fake.add_tunnel("someone-elses-tunnel")
    code, out, _ = cli(tmp_path, "teardown")
    assert code == 0, out
    assert set(fake.dns) == {foreign_same_name, foreign_other}
    assert fake.tunnels[tid]["deleted_at"] and not fake.tunnels[other_tunnel]["deleted_at"]
    deletes = [c[1] for c in fake.calls if c[0] == "DELETE" and "cfd_tunnel" in c[1]]
    assert deletes == [f"/client/v4/accounts/{ACCOUNT_ID}/cfd_tunnel/{tid}/connections",
                       f"/client/v4/accounts/{ACCOUNT_ID}/cfd_tunnel/{tid}"]
    assert not (tmp_path / "record.json").exists()
    # and again: nothing left to do
    code, out, _ = cli(tmp_path, "teardown")
    assert code == 0 and out["changed"] is False


def test_teardown_keeps_a_tunnel_the_kit_did_not_create(fake, tmp_path):
    tid = fake.add_tunnel("dashboard-made")
    make_spec(tmp_path, tunnel_source="token", tunnel_id=tid)
    assert cli(tmp_path, "apply", token_out=False)[0] == 0
    assert record(tmp_path)["tunnel"]["created_by_kit"] is False
    code, out, _ = cli(tmp_path, "teardown", token_out=False)
    assert code == 0
    assert not fake.tunnels[tid]["deleted_at"]
    assert not [c for c in fake.calls if c[0] == "DELETE" and "cfd_tunnel" in c[1]]
    assert any("not created by skdoor" in w for w in out["warnings"])
    assert fake.dns == {}


def test_teardown_skips_records_already_gone(fake, tmp_path):
    make_spec(tmp_path)
    assert cli(tmp_path, "apply")[0] == 0
    fake.dns.clear()
    code, out, _ = cli(tmp_path, "teardown")
    assert code == 0, out
    assert [a["action"] for a in out["actions"]] == ["delete_tunnel_connections", "delete_tunnel"]


# --------------------------------------------------------------------------
# token mode, dns mode, status


def test_token_mode_uses_the_given_tunnel_and_fetches_no_token(fake, tmp_path):
    tid = fake.add_tunnel("dashboard-made")
    make_spec(tmp_path, tunnel_source="token", tunnel_id=tid)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 0, out
    assert len(fake.tunnels) == 1 and out["tunnel_id"] == tid
    assert not [c for c in fake.calls if c[1].endswith("/token")]
    assert not (tmp_path / "tunnel_token").exists()
    assert fake.configs[tid]["ingress"][-1] == {"service": "http_status:404"}


def test_token_mode_warns_before_replacing_a_foreign_ingress_and_teardown_resets_it(fake, tmp_path):
    tid = fake.add_tunnel("dashboard-made")
    fake.configs[tid]["ingress"] = [{"hostname": "old.example.com", "service": "http://192.0.2.5:80"},
                                    {"service": "http_status:404"}]
    make_spec(tmp_path, tunnel_source="token", tunnel_id=tid)
    code, out, _ = cli(tmp_path, "apply", token_out=False)
    assert code == 0, out
    assert any(f"replacing the ingress of tunnel {tid}, which skdoor did not create; removing old.example.com" in w
               for w in out["warnings"])
    assert record(tmp_path)["tunnel"]["ingress_written"] is True
    assert cli(tmp_path, "apply", token_out=False)[1]["warnings"] == []  # nothing replaced the second time
    code, out, _ = cli(tmp_path, "teardown", token_out=False)
    assert code == 0 and "reset_ingress" in [a["action"] for a in out["actions"]]
    assert fake.configs[tid] == {"ingress": [{"service": "http_status:404"}]}
    assert not fake.tunnels[tid]["deleted_at"]


def test_teardown_leaves_an_ingress_skdoor_never_wrote(fake, tmp_path):
    tid = fake.add_tunnel("dashboard-made")
    fake.deny |= {("PUT", "/configurations"), ("GET", "/configurations")}
    make_spec(tmp_path, tunnel_source="token", tunnel_id=tid)
    assert cli(tmp_path, "apply", token_out=False)[0] == 0
    fake.deny.clear()
    before = len(fake.calls)
    code, out, _ = cli(tmp_path, "teardown", token_out=False)
    assert code == 0 and not [c for c in fake.calls[before:] if c[0] == "PUT"]


def test_token_mode_without_tunnel_edit_prints_the_hosts(fake, tmp_path):
    tid = fake.add_tunnel("dashboard-made")
    fake.deny |= {("GET", "/configurations"), ("PUT", "/configurations"), ("GET", tid)}
    make_spec(tmp_path, tunnel_source="token", tunnel_id=tid)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 0, out
    assert out["status"]["ingress_verified"] is False
    hint = " ".join(out["warnings"])
    assert "app.example.com, sso.example.com" in hint and "notes.example.com" not in hint
    assert "remove any hostname not in this list" in hint
    assert fake.records("app.example.com") == [("app.example.com", "CNAME", f"{tid}.cfargotunnel.com", True)]


def test_api_mode_without_tunnel_edit_is_an_error(fake, tmp_path):
    fake.deny.add(("POST", "/cfd_tunnel"))
    make_spec(tmp_path)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 1 and "HTTP 403" in out["errors"][0]


def test_dns_mode_writes_a_records_and_never_touches_tunnels(fake, tmp_path):
    make_spec(tmp_path, mode="dns", public_address_v4="192.0.2.10", public_address_v6="2001:db8::10",
              dns_proxied=True)
    code, out, _ = cli(tmp_path, "apply", token_out=False)
    assert code == 0, out
    assert not [c for c in fake.calls if "cfd_tunnel" in c[1]]
    assert fake.records("app.example.com") == [("app.example.com", "A", "192.0.2.10", True),
                                               ("app.example.com", "AAAA", "2001:db8::10", True)]
    assert fake.records("notes.example.com") == [("notes.example.com", "A", "198.51.100.10", False)]
    assert record(tmp_path)["tunnel"] is None


def test_account_owned_token_is_verified_under_the_account(fake, tmp_path):
    fake.user_verify_ok = False
    make_spec(tmp_path)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 0, out
    assert any(c[1].endswith(f"/accounts/{ACCOUNT_ID}/tokens/verify") for c in fake.calls)


def test_status_reports_tunnel_ingress_and_dns(fake, tmp_path):
    make_spec(tmp_path)
    assert cli(tmp_path, "apply")[0] == 0
    before = len(fake.calls)
    code, out, _ = cli(tmp_path, "status")
    assert code == 0
    assert out["status"]["ingress_matches"] is True
    assert out["status"]["tunnel"]["status"] == "inactive"
    assert all(d["ok"] for d in out["status"]["dns"]) and len(out["status"]["dns"]) == 4
    assert [c for c in fake.calls[before:] if c[0] != "GET"] == []
    fake.dns.clear()
    code, out, _ = cli(tmp_path, "status")
    assert not any(d["ok"] for d in out["status"]["dns"])


# --------------------------------------------------------------------------
# usage and API errors


@pytest.mark.parametrize("over, message", [
    ({"hosts": [{"name": "app.example.org", "visibility": "public"}]}, "not inside zone"),
    ({"hosts": [{"name": "*.example.com", "visibility": "public"}]}, "wildcards"),
    ({"hosts": [{"name": "a.example.com", "visibility": "secret"}]}, "visibility must be"),
    ({"hosts": [HOSTS[0], HOSTS[0]]}, "listed twice"),
    ({"private_address_v4": ""}, "need private_address_v4"),
    ({"private_address_v4": "2001:db8::1"}, "not an IPv4"),
    ({"mode": "dns"}, "need public_address_v4"),
    ({"mode": "door"}, "mode must be"),
    ({"tunnel_source": "token"}, "needs tunnel_id"),
    ({"tunnel_name": ""}, "tunnel_name is required"),
])
def test_bad_spec_is_a_usage_error(fake, tmp_path, over, message):
    make_spec(tmp_path, **over)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 2 and message in out["errors"][0]
    assert fake.calls == []


def test_missing_token_is_a_usage_error(fake, tmp_path, monkeypatch):
    monkeypatch.delenv("CF_API_TOKEN")
    make_spec(tmp_path)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 2 and "CF_API_TOKEN" in out["errors"][0]


@pytest.mark.parametrize("base", ["http://192.0.2.1/client/v4", "https://api.example.com/client/v4",
                                  "https://api.cloudflare.com.example.com/client/v4",
                                  "http://api.cloudflare.com/client/v4"])
def test_api_base_override_must_be_cloudflare_or_loopback(fake, tmp_path, monkeypatch, base):
    monkeypatch.setenv("CF_API_BASE", base)
    make_spec(tmp_path)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 2 and "CF_API_BASE" in out["errors"][0]


def test_api_base_default_is_cloudflare(monkeypatch):
    monkeypatch.delenv("CF_API_BASE", raising=False)
    assert cf._api_base() == "https://api.cloudflare.com/client/v4"


def test_a_redirect_is_never_followed(fake, tmp_path):
    fake.redirect.add(("GET", "/zones"))
    make_spec(tmp_path)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 1 and "HTTP 302" in out["errors"][0]
    assert not [c for c in fake.calls if c[1] == "/elsewhere"]


def test_a_get_is_retried_once_on_429_and_5xx(fake, tmp_path):
    fake.fail[("GET", "/zones")] = [429]
    fake.fail[("GET", "/cfd_tunnel")] = [503]
    make_spec(tmp_path)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 0, out
    fake.fail[("GET", "/zones")] = [503, 503]
    code, out, _ = cli(tmp_path, "apply")
    assert code == 1 and "HTTP 503" in out["errors"][0]


def test_a_write_is_never_retried(fake, tmp_path):
    fake.fail[("POST", "/cfd_tunnel")] = [503]
    make_spec(tmp_path)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 1 and "HTTP 503" in out["errors"][0]
    assert len([c for c in fake.calls if c[0] == "POST"]) == 1


def test_an_unexpected_error_still_prints_json(fake, tmp_path, monkeypatch):
    def boom(self):
        raise KeyError("id")
    monkeypatch.setattr(cf.Door, "resolve_zone", boom)
    make_spec(tmp_path)
    code, out, raw = cli(tmp_path, "apply")
    assert code == 1 and out["errors"] == ["internal error: KeyError: 'id'"]
    assert TOKEN not in raw


def test_a_token_with_an_inner_newline_never_reaches_stdout(fake, tmp_path, monkeypatch):
    # http.client refuses the header with ValueError("Invalid header value b'Bearer ...'"),
    # which quotes the token; the catch-all must scrub it before printing.
    bad = "fakefirsthalf0123\nfakesecondhalf4567"
    monkeypatch.setenv("CF_API_TOKEN", bad)
    make_spec(tmp_path)
    code, out, raw = cli(tmp_path, "apply")
    assert code == 1 and out["errors"][0].startswith("internal error: ValueError")
    assert "<redacted>" in out["errors"][0]
    for piece in (bad, "fakefirsthalf0123", "fakesecondhalf4567", repr(bad)[1:-1]):
        assert piece not in raw


def test_the_connector_token_is_scrubbed_from_error_text(fake, tmp_path, monkeypatch):
    real = cf.write_private

    def boom(path, data):
        if str(path).endswith("tunnel_token"):
            raise OSError(f"cannot write {data}")
        real(path, data)
    monkeypatch.setattr(cf, "write_private", boom)
    make_spec(tmp_path)
    code, out, raw = cli(tmp_path, "apply")
    assert code == 1 and "<redacted>" in out["errors"][0]
    assert fake.connector_token not in raw


def test_punycode_names_are_accepted():
    spec = cf.validate_spec({"zone": "xn--bcher-kva.example", "tunnel_name": "t", "origin_service": "https://o:443",
                             "hosts": [{"name": "xn--caf-dma.xn--bcher-kva.example", "visibility": "public"}]})
    assert spec["hosts"][0]["name"] == "xn--caf-dma.xn--bcher-kva.example"
    assert cf.FQDN.match("app.example.xn--p1ai")


def test_unknown_zone_is_an_error(fake, tmp_path):
    fake.zones = []
    make_spec(tmp_path)
    code, out, _ = cli(tmp_path, "apply")
    assert code == 1 and "exactly one active zone" in out["errors"][0]


def test_wrong_token_is_an_api_error_that_never_echoes_it(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("CF_API_TOKEN", "wrong-test-token-not-real")
    make_spec(tmp_path)
    code, out, raw = cli(tmp_path, "apply")
    assert code == 1 and "HTTP 403" in out["errors"][0]
    assert "wrong-test-token-not-real" not in raw


def test_cli_subprocess_token_only_in_env(fake, tmp_path):
    spec = make_spec(tmp_path)
    argv = [sys.executable, str(CF_API), "apply", "--spec", str(spec), "--record", str(tmp_path / "r.json"),
            "--token-out", str(tmp_path / "tok")]
    assert not any(TOKEN in a for a in argv)
    proc = subprocess.run(argv, capture_output=True, text=True, env=dict(os.environ), timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(proc.stdout)["changed"] is True
    assert TOKEN not in proc.stdout + proc.stderr
    bad = subprocess.run([sys.executable, str(CF_API), "apply"], capture_output=True, text=True, timeout=60)
    assert bad.returncode == 2

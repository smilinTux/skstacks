#!/usr/bin/env python3
"""skdoor: the Cloudflare side of the door (tunnel, ingress, DNS).

Usage:
  cf_api.py {plan,apply,teardown,status} --spec FILE --record FILE [--token-out FILE]

The API token comes from the environment variable CF_API_TOKEN and never from
argv. CF_API_BASE overrides the API base URL for tests only (https, or plain
http to a loopback address).

  plan      read only: the actions `apply` would take.
  apply     create or adopt the tunnel (MODE tunnel), put the ingress list when
            it differs, create or update the DNS records, write the record file.
            With --token-out (TUNNEL_SOURCE api) the connector token is fetched
            and written there, mode 0600.
  teardown  delete what the record file says this kit created: its DNS
            records, and the tunnel only when the record says the kit made it.
  status    read only: tunnel health, whether the ingress and DNS match.

JSON on stdout: {"changed": bool, "actions": [...], "tunnel_id": "...",
"errors": [...], "warnings": [...]} (status adds "status"). Exit 0 ok, 1 an API
error or a refusal, 2 a usage error (bad arguments, spec or environment).

Standard library only: it runs on the deploy manager with the system python3.
"""
from __future__ import annotations

import argparse
import datetime
import ipaddress
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://api.cloudflare.com/client/v4"
TIMEOUT = 30
VISIBILITIES = ("public", "sso", "private", "private-sso")
DOOR_VISIBILITIES = ("public", "sso")  # the only ones that go through the tunnel
MANAGED_TYPES = ("A", "AAAA", "CNAME")
NEW_TUNNEL = "<new tunnel>"  # placeholder id in a plan
COMMENT_MAX = 100  # Cloudflare's comment limit on the free plan
# Labels of letters, digits and inner hyphens (punycode "xn--" included); the
# last label is alphabetic or a punycode TLD.
FQDN = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+([a-z]{2,63}|xn--[a-z0-9-]{1,59})$")
RETRY_STATUS = (429, 500, 502, 503, 504)


class UsageError(Exception):
    """Bad arguments, spec or environment: exit 2."""


class Refusal(Exception):
    """skdoor will not do it (ownership or safety rule): exit 1."""


class APIError(Exception):
    """Cloudflare answered with an error or could not be reached: exit 1."""

    def __init__(self, method, path, status, messages):
        self.method, self.path, self.status, self.messages = method, path, status, messages
        where = f"HTTP {status}" if status else "no answer"
        super().__init__(f"{method} {path}: {where}: {'; '.join(messages) or 'no detail'}")


# --------------------------------------------------------------------------
# HTTP


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: it would carry the Authorization header elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    retry_delay = 2.0  # seconds before the one retry of a GET (tests set 0)

    def __init__(self, token, base=API_BASE):
        self._token = token
        self.base = base.rstrip("/")
        self._opener = urllib.request.build_opener(_NoRedirect)

    def call(self, method, path, query=None, body=None):
        try:
            return self._call(method, path, query, body)
        except APIError as exc:
            # One backoff retry, reads only: a write may have landed before the error.
            if method != "GET" or not (exc.status is None or exc.status in RETRY_STATUS):
                raise
            time.sleep(self.retry_delay)
            return self._call(method, path, query, body)

    def _call(self, method, path, query=None, body=None):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self._token)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "skdoor-cf-api")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with self._opener.open(req, timeout=TIMEOUT) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raise APIError(method, path, exc.code, _messages(exc.read())) from None
        except (urllib.error.URLError, OSError) as exc:
            raise APIError(method, path, None, [str(getattr(exc, "reason", exc))]) from None
        try:
            doc = json.loads(raw or b"{}")
        except ValueError:
            raise APIError(method, path, 200, ["answer is not JSON"]) from None
        if not doc.get("success", False):
            raise APIError(method, path, 200, _messages(raw))
        return doc.get("result")


def _messages(raw):
    try:
        doc = json.loads(raw or b"{}")
    except ValueError:
        return []
    out = []
    for err in doc.get("errors") or []:
        if isinstance(err, dict):
            out.append(f"{err.get('code', '')} {err.get('message', '')}".strip())
        else:
            out.append(str(err))
    return out


def _api_base():
    base = os.environ.get("CF_API_BASE", "").strip() or API_BASE
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme == "https" and parsed.hostname == "api.cloudflare.com" and parsed.port in (None, 443):
        return base
    if parsed.scheme in ("http", "https") and parsed.hostname in ("127.0.0.1", "localhost", "::1"):
        return base
    raise UsageError("CF_API_BASE must be https://api.cloudflare.com/... or a loopback address (tests only)")


# --------------------------------------------------------------------------
# Spec, record, desired state


def load_spec(path):
    try:
        with open(path, encoding="utf-8") as fh:
            spec = json.load(fh)
    except (OSError, ValueError) as exc:
        raise UsageError(f"cannot read spec {path}: {exc}") from None
    return validate_spec(spec)


def validate_spec(spec):
    if not isinstance(spec, dict):
        raise UsageError("spec must be a JSON object")
    s = dict(spec)
    s.setdefault("mode", "tunnel")
    s.setdefault("tunnel_source", "api")
    s.setdefault("tunnel_id", "")
    s.setdefault("account_id", "")
    s.setdefault("hosts", [])
    for key in ("private_address_v4", "private_address_v6", "public_address_v4", "public_address_v6"):
        s[key] = str(s.get(key) or "").strip()
    s["dns_proxied"] = bool(s.get("dns_proxied", False))
    s["adopt_dns"] = bool(s.get("adopt_dns", False))
    if s["mode"] not in ("tunnel", "dns"):
        raise UsageError(f"mode must be tunnel or dns, not {s['mode']!r}")
    if s["tunnel_source"] not in ("api", "token"):
        raise UsageError(f"tunnel_source must be api or token, not {s['tunnel_source']!r}")
    zone = str(s.get("zone") or "").strip().lower().rstrip(".")
    if not FQDN.match(zone):
        raise UsageError(f"zone {zone!r} is not a domain name")
    s["zone"] = zone
    if not str(s.get("tunnel_name") or "").strip():
        raise UsageError("tunnel_name is required (the idempotency key)")
    if s["mode"] == "tunnel":
        origin = str(s.get("origin_service") or "")
        if not origin.startswith(("https://", "http://")):
            raise UsageError("origin_service must be an http(s) URL")
        if s["tunnel_source"] == "token" and not str(s["tunnel_id"]).strip():
            raise UsageError("tunnel_source token needs tunnel_id (taken from the tunnel token)")
    hosts, seen = [], set()
    if not isinstance(s["hosts"], list):
        raise UsageError("hosts must be a list")
    for h in s["hosts"]:
        if not isinstance(h, dict):
            raise UsageError(f"host entry {h!r} must be a mapping with name and visibility")
        name = str(h.get("name") or "").strip().lower().rstrip(".")
        vis = str(h.get("visibility") or "").strip()
        if not FQDN.match(name):
            raise UsageError(f"host {name!r} is not a domain name (wildcards are not allowed)")
        if name != zone and not name.endswith("." + zone):
            raise UsageError(f"host {name} is not inside zone {zone}")
        if vis not in VISIBILITIES:
            raise UsageError(f"host {name}: visibility must be one of {', '.join(VISIBILITIES)}")
        if name in seen:
            raise UsageError(f"host {name} is listed twice")
        seen.add(name)
        hosts.append({"name": name, "visibility": vis})
    s["hosts"] = hosts
    for key, version in (("private_address_v4", 4), ("private_address_v6", 6),
                         ("public_address_v4", 4), ("public_address_v6", 6)):
        if s[key]:
            try:
                if ipaddress.ip_address(s[key]).version != version:
                    raise ValueError
            except ValueError:
                raise UsageError(f"{key} {s[key]!r} is not an IPv{version} address") from None
    private = [h["name"] for h in hosts if h["visibility"] not in DOOR_VISIBILITIES]
    if private and not (s["private_address_v4"] or s["private_address_v6"]):
        raise UsageError(f"private hosts ({', '.join(private)}) need private_address_v4 or _v6")
    door = [h["name"] for h in hosts if h["visibility"] in DOOR_VISIBILITIES]
    if s["mode"] == "dns" and door and not (s["public_address_v4"] or s["public_address_v6"]):
        raise UsageError(f"dns mode: public hosts ({', '.join(door)}) need public_address_v4 or _v6")
    return s


def desired_ingress(spec):
    """The tunnel ingress: public and sso hosts only, in order, then a 404."""
    origin = spec["origin_service"]
    rules = [
        {"hostname": h["name"], "service": origin, "originRequest": {"originServerName": h["name"]}}
        for h in spec["hosts"] if h["visibility"] in DOOR_VISIBILITIES
    ]
    rules.append({"service": "http_status:404"})
    return {"ingress": rules}


def normalize_ingress(config):
    """Only the keys skdoor sets (hostname, path, service, originServerName), so
    defaults the API echoes back (noTLSVerify false, timeouts) never force a PUT."""
    out = []
    for rule in (config or {}).get("ingress") or []:
        if not isinstance(rule, dict):
            continue
        norm = {}
        for key in ("hostname", "path", "service"):
            if rule.get(key):
                norm[key] = rule[key]
        server_name = (rule.get("originRequest") or {}).get("originServerName")
        if server_name:
            norm["originServerName"] = server_name
        out.append(norm)
    return out


def desired_records(spec, tunnel_id):
    """{name: [{type, content, proxied}]} for every host."""
    out = {}
    for h in spec["hosts"]:
        recs = []
        if h["visibility"] in DOOR_VISIBILITIES:
            if spec["mode"] == "tunnel":
                recs.append({"type": "CNAME", "content": f"{tunnel_id}.cfargotunnel.com", "proxied": True})
            else:
                for rtype, key in (("A", "public_address_v4"), ("AAAA", "public_address_v6")):
                    if spec[key]:
                        recs.append({"type": rtype, "content": spec[key], "proxied": spec["dns_proxied"]})
        else:
            for rtype, key in (("A", "private_address_v4"), ("AAAA", "private_address_v6")):
                if spec[key]:
                    recs.append({"type": rtype, "content": spec[key], "proxied": False})
        out[h["name"]] = recs
    return out


def _same_content(rtype, a, b):
    a, b = str(a or ""), str(b or "")
    if rtype == "CNAME":
        return a.lower().rstrip(".") == b.lower().rstrip(".")
    if rtype in ("A", "AAAA"):
        try:
            return ipaddress.ip_address(a) == ipaddress.ip_address(b)
        except ValueError:
            return a == b
    return a == b


def empty_record():
    return {"version": 1, "account_id": "", "zone_id": "", "zone": "",
            "tunnel": None, "dns_records": [], "updated_at": ""}


def load_record(path):
    if not os.path.exists(path):
        return empty_record()
    try:
        with open(path, encoding="utf-8") as fh:
            rec = json.load(fh)
    except (OSError, ValueError) as exc:
        raise Refusal(f"record file {path} is unreadable ({exc}); refusing to guess what skdoor owns") from None
    if not isinstance(rec, dict) or rec.get("version") != 1:
        raise Refusal(f"record file {path} has an unknown format")
    base = empty_record()
    base.update(rec)
    base["dns_records"] = [r for r in base.get("dns_records") or [] if isinstance(r, dict) and r.get("id")]
    return base


def write_private(path, text):
    """Write atomically, mode 0600 from the start (never briefly readable)."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".skdoor-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# --------------------------------------------------------------------------
# The engine


class Door:
    def __init__(self, client, spec, record_path, dry=False, token_out=None):
        self.api = client
        self.spec = spec
        self.record_path = record_path
        self.dry = dry
        self.token_out = token_out
        self.record = load_record(record_path)
        self.actions, self.warnings = [], []
        self.zone_id = self.account_id = ""
        self.tunnel_id = ""
        self.connector_token = ""  # only so run() can scrub it from error text
        self.status = {}
        if self.record.get("zone") and self.record["zone"] != spec["zone"]:
            raise Refusal(f"record file belongs to zone {self.record['zone']}, the spec says {spec['zone']}")

    # -- bookkeeping
    def act(self, action, **detail):
        self.actions.append({"action": action, **detail})

    @property
    def changed(self):
        return bool(self.actions)

    def save(self):
        if self.dry:
            return
        self.record["updated_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        write_private(self.record_path, json.dumps(self.record, indent=2, sort_keys=True) + "\n")

    @property
    def comment(self):
        return f"managed by skdoor {self.spec['tunnel_name']}"[:COMMENT_MAX]

    # -- lookups
    def resolve_zone(self):
        zones = self.api.call("GET", "/zones", {"name": self.spec["zone"]}) or []
        active = [z for z in zones if z.get("name") == self.spec["zone"] and z.get("status") == "active"]
        if len(active) != 1:
            raise Refusal(f"expected exactly one active zone named {self.spec['zone']}, found {len(active)}")
        zone = active[0]
        self.zone_id = zone["id"]
        self.account_id = self.spec["account_id"] or (zone.get("account") or {}).get("id", "")
        if not self.account_id:
            raise Refusal("could not learn the account id from the zone; set ACCOUNT_ID")
        if self.record.get("zone_id") and self.record["zone_id"] != self.zone_id:
            raise Refusal("record file names another zone id than the live zone; refusing")
        self.record.update(zone=self.spec["zone"], zone_id=self.zone_id, account_id=self.account_id)

    def verify_token(self):
        try:
            res = self.api.call("GET", "/user/tokens/verify")
        except APIError as first:
            try:  # an account-owned token is verified under its account
                res = self.api.call("GET", f"/accounts/{self.account_id}/tokens/verify")
            except APIError:
                raise first from None
        if (res or {}).get("status") != "active":
            raise Refusal("the Cloudflare API token is not active")

    def _tunnel_path(self, tid=None):
        base = f"/accounts/{self.account_id}/cfd_tunnel"
        return f"{base}/{tid}" if tid else base

    # -- tunnel
    def ensure_tunnel(self):
        rec = self.record.get("tunnel") or None
        if self.spec["tunnel_source"] == "token":
            tid = self.spec["tunnel_id"]
            name = self.spec["tunnel_name"]
            try:
                live = self.api.call("GET", self._tunnel_path(tid)) or {}
                if live.get("deleted_at"):
                    raise Refusal(f"the tunnel in TUNNEL_TOKEN ({tid}) is deleted")
                name = live.get("name") or name
            except APIError as exc:
                if exc.status == 404:
                    raise Refusal(f"the tunnel in TUNNEL_TOKEN ({tid}) does not exist in this account") from None
                if exc.status not in (401, 403):
                    raise
                self.warnings.append("the API token cannot read tunnels (no Tunnel Edit): tunnel not verified")
            if rec and rec.get("created_by_kit") and rec.get("id") != tid:
                self.warnings.append(f"record holds tunnel {rec.get('id')} created by skdoor; it is no longer "
                                     "used (delete it in the dashboard)")
            if not rec or rec.get("id") != tid:
                self.record["tunnel"] = {"id": tid, "name": name, "created_by_kit": False}
                self.save()
            self.tunnel_id = tid
            return tid

        name = self.spec["tunnel_name"]
        found = self.api.call("GET", self._tunnel_path(), {"name": name, "is_deleted": "false"}) or []
        found = [t for t in found if t.get("name") == name and not t.get("deleted_at")]
        if len(found) > 1:
            raise Refusal(f"{len(found)} tunnels are named {name}; delete the extra ones in the dashboard")
        if found:
            tid = found[0]["id"]
            if not rec or rec.get("id") != tid:
                raise Refusal(f"a tunnel named {name} ({tid}) exists but is not in the record file "
                              f"{self.record_path}: skdoor did not create it. Delete it, pick another "
                              "TUNNEL_NAME, or use TUNNEL_SOURCE token with its token")
            if found[0].get("config_src") not in (None, "cloudflare"):
                self.warnings.append(f"tunnel {name} is locally configured; the ingress set here is ignored")
            self.tunnel_id = tid
            return tid
        if rec and rec.get("id"):
            self.warnings.append(f"recorded tunnel {rec['id']} no longer exists; creating a new one")
        self.act("create_tunnel", name=name)
        if self.dry:
            self.tunnel_id = NEW_TUNNEL
            return NEW_TUNNEL
        created = self.api.call("POST", self._tunnel_path(), body={"name": name, "config_src": "cloudflare"})
        tid = created["id"]
        self.record["tunnel"] = {"id": tid, "name": name, "created_by_kit": True}
        self.save()
        self.tunnel_id = tid
        return tid

    def fetch_token(self, tid):
        if self.dry or not self.token_out or self.spec["tunnel_source"] != "api":
            return
        token = self.api.call("GET", self._tunnel_path(tid) + "/token")
        if not isinstance(token, str) or not token:
            raise APIError("GET", self._tunnel_path(tid) + "/token", 200, ["empty connector token"])
        self.connector_token = token
        write_private(self.token_out, token)

    # -- ingress
    def ensure_ingress(self, tid):
        desired = desired_ingress(self.spec)
        hosts = [r["hostname"] for r in desired["ingress"] if "hostname" in r]
        manual = self.spec["tunnel_source"] == "token"
        if tid == NEW_TUNNEL:
            self.act("put_ingress", hosts=hosts)
            return
        path = self._tunnel_path(tid) + "/configurations"
        try:
            current = self.api.call("GET", path) or {}
        except APIError as exc:
            if manual and exc.status in (401, 403):
                self._manual_ingress(hosts)
                return
            raise
        if normalize_ingress(current.get("config")) == normalize_ingress(desired):
            return
        tun = self.record.get("tunnel") or {}
        if not tun.get("created_by_kit"):
            live_hosts = [r.get("hostname") for r in (current.get("config") or {}).get("ingress") or []
                          if isinstance(r, dict) and r.get("hostname")]
            dropped = [h for h in live_hosts if h not in hosts]
            self.warnings.append(f"replacing the ingress of tunnel {tid}, which skdoor did not create"
                                 + (f"; removing {', '.join(dropped)}" if dropped else ""))
        self.act("put_ingress", hosts=hosts)
        if self.dry:
            return
        try:
            self.api.call("PUT", path, body={"config": desired})
        except APIError as exc:
            if manual and exc.status in (401, 403):
                self.actions.pop()
                self._manual_ingress(hosts)
                return
            raise
        if tun:
            tun["ingress_written"] = True
            self.save()

    def _manual_ingress(self, hosts):
        self.status["ingress_verified"] = False
        self.warnings.append(
            "the API token has no Tunnel Edit: set the tunnel's public hostnames by hand, each to "
            f"{self.spec['origin_service']} with origin server name = the hostname, then a catch-all "
            f"http_status:404, and remove any hostname not in this list. Hostnames: {', '.join(hosts) or '(none)'}")

    # -- DNS
    def _all_records(self, name):
        found = self.api.call("GET", f"/zones/{self.zone_id}/dns_records", {"name": name, "per_page": 100}) or []
        return [r for r in found if str(r.get("name", "")).lower() == name]

    def _find_records(self, name):
        return [r for r in self._all_records(name) if r.get("type") in MANAGED_TYPES]

    def ensure_dns(self, tid):
        want_by_name = desired_records(self.spec, tid)
        owned = {r["id"]: r for r in self.record["dns_records"]}
        names = list(want_by_name)
        names += sorted({r["name"] for r in owned.values() if r["name"] not in want_by_name})
        for name in names:
            self._ensure_name(name, want_by_name.get(name, []), owned)
        self.record["dns_records"] = list(owned.values())
        self.save()

    def _ensure_name(self, name, want, owned):
        # Every type at the name, so nothing is deleted before we know the new
        # record can exist (a CNAME below the apex must stand alone).
        live_all = self._all_records(name)
        live = [r for r in live_all if r.get("type") in MANAGED_TYPES]
        others = [r for r in live_all if r.get("type") not in MANAGED_TYPES and r["id"] not in owned]
        live_ids = {r["id"] for r in live}
        for rid in [rid for rid, r in owned.items() if r["name"] == name and rid not in live_ids]:
            self.warnings.append(f"record {name} {owned[rid]['type']} was removed outside skdoor")
            owned.pop(rid)
        ours = [r for r in live if r["id"] in owned]
        foreign = [r for r in live if r["id"] not in owned]
        want_types = {w["type"] for w in want}

        def blocks(rec):
            if rec["type"] in want_types:
                return True
            return ("CNAME" in want_types) or (rec["type"] == "CNAME" and bool(want_types))

        blockers = [r for r in foreign if blocks(r)]
        if "CNAME" in want_types and name != self.spec["zone"]:
            stuck = [r for r in foreign if r["type"] != "CNAME"] + others
            if stuck:
                shown = ", ".join(f"{r['type']} {r.get('content', '')}" for r in stuck)
                raise Refusal(f"{name} has records skdoor did not create ({shown}); a CNAME cannot sit next to "
                              "other records below the zone apex. Remove them by hand (ADOPT_DNS only takes "
                              "over an existing CNAME at this name); nothing was changed")
        if blockers and not self.spec["adopt_dns"]:
            shown = ", ".join(f"{r['type']} {r.get('content', '')}" for r in blockers)
            raise Refusal(f"{name} already has records skdoor did not create ({shown}); remove them or set "
                          "ADOPT_DNS: true to take them over")
        adopt = {}
        deletes = []
        for rec in blockers:
            same = [r for r in blockers if r["type"] == rec["type"]]
            if len(same) > 1 and rec["type"] in want_types:
                raise Refusal(f"{name} has {len(same)} {rec['type']} records; clean them up by hand first")
            if rec["type"] in want_types and not any(o["type"] == rec["type"] for o in ours):
                adopt[rec["type"]] = rec
            else:
                deletes.append(rec)
        keep = {}
        for rec in ours:
            if rec["type"] in want_types and rec["type"] not in keep:
                keep[rec["type"]] = rec
            else:
                deletes.append(rec)
        # Deletes first: a CNAME cannot be created next to an A at the same name.
        for rec in deletes:
            self.act("delete_dns", name=name, type=rec["type"], content=rec.get("content", ""),
                     adopted=rec["id"] not in owned)
            if not self.dry:
                self.api.call("DELETE", f"/zones/{self.zone_id}/dns_records/{rec['id']}")
            owned.pop(rec["id"], None)
        for w in want:
            body = {"type": w["type"], "name": name, "content": w["content"], "proxied": w["proxied"],
                    "ttl": 1, "comment": self.comment}
            cur = keep.get(w["type"]) or adopt.get(w["type"])
            if cur is not None:
                adopted = w["type"] in adopt
                if (adopted or not _same_content(w["type"], cur.get("content"), w["content"])
                        or bool(cur.get("proxied")) != w["proxied"]):
                    self.act("adopt_dns" if adopted else "update_dns", name=name, type=w["type"],
                             content=w["content"], proxied=w["proxied"])
                    if not self.dry:
                        self.api.call("PATCH", f"/zones/{self.zone_id}/dns_records/{cur['id']}", body=body)
                entry = {"id": cur["id"], "name": name, "type": w["type"], "content": w["content"]}
                if adopted or owned.get(cur["id"], {}).get("adopted"):
                    entry["adopted"] = True
                owned[cur["id"]] = entry
                continue
            self.act("create_dns", name=name, type=w["type"], content=w["content"], proxied=w["proxied"])
            if self.dry:
                continue
            made = self.api.call("POST", f"/zones/{self.zone_id}/dns_records", body=body)
            owned[made["id"]] = {"id": made["id"], "name": name, "type": w["type"], "content": w["content"]}
            self.record["dns_records"] = list(owned.values())
            self.save()

    # -- commands
    def apply(self):
        self.resolve_zone()
        self.verify_token()
        tid = ""
        if self.spec["mode"] == "tunnel":
            tid = self.ensure_tunnel()
            self.fetch_token(tid)
            self.ensure_ingress(tid)
        elif (self.record.get("tunnel") or {}).get("created_by_kit"):
            self.warnings.append("dns mode, but the record holds a tunnel skdoor created: run teardown in "
                                 "tunnel mode first to delete it")
        self.ensure_dns(tid)
        self.save()

    def teardown(self):
        if not os.path.exists(self.record_path):
            self.warnings.append(f"no record file at {self.record_path}: nothing skdoor created is known")
            return
        if not self.record.get("zone_id"):
            self.resolve_zone()
        self.zone_id = self.record["zone_id"]
        self.account_id = self.record.get("account_id") or self.account_id
        for entry in list(self.record["dns_records"]):
            path = f"/zones/{self.zone_id}/dns_records/{entry['id']}"
            try:
                live = self.api.call("GET", path) or {}
            except APIError as exc:
                if exc.status != 404:
                    raise
                live = None
            if live and str(live.get("name", "")).lower() == entry["name"] and live.get("type") == entry["type"]:
                self.act("delete_dns", name=entry["name"], type=entry["type"], content=live.get("content", ""))
                if not self.dry:
                    self.api.call("DELETE", path)
            elif live:
                self.warnings.append(f"record id {entry['id']} is now {live.get('type')} {live.get('name')}; "
                                     "not deleting it")
            self.record["dns_records"].remove(entry)
            self.save()
        tun = self.record.get("tunnel") or None
        if tun and tun.get("created_by_kit"):
            self.tunnel_id = tun["id"]
            try:
                live = self.api.call("GET", self._tunnel_path(tun["id"])) or {}
            except APIError as exc:
                if exc.status != 404:
                    raise
                live = {"deleted_at": "gone"}
            if not live.get("deleted_at"):
                self.act("delete_tunnel_connections", tunnel_id=tun["id"])
                self.act("delete_tunnel", tunnel_id=tun["id"], name=tun.get("name", ""))
                if not self.dry:
                    self.api.call("DELETE", self._tunnel_path(tun["id"]) + "/connections")
                    self.api.call("DELETE", self._tunnel_path(tun["id"]))
        elif tun:
            self.tunnel_id = tun.get("id", "")
            self.warnings.append(f"tunnel {tun.get('id')} was not created by skdoor: left in place")
            if tun.get("ingress_written") and tun.get("id"):
                self.act("reset_ingress", tunnel_id=tun["id"])
                if not self.dry:
                    try:
                        self.api.call("PUT", self._tunnel_path(tun["id"]) + "/configurations",
                                      body={"config": {"ingress": [{"service": "http_status:404"}]}})
                    except APIError as exc:
                        if exc.status not in (401, 403, 404):
                            raise
                        self.actions.pop()
                        self.warnings.append(f"could not reset the ingress of tunnel {tun['id']} ({exc}); "
                                             "remove its public hostnames by hand")
        self.record["tunnel"] = None
        self.save()
        if not self.dry and not self.record["dns_records"]:
            os.unlink(self.record_path)

    def report_status(self):
        self.resolve_zone()
        tid = ""
        if self.spec["mode"] == "tunnel":
            tid = (self.spec["tunnel_id"] if self.spec["tunnel_source"] == "token"
                   else (self.record.get("tunnel") or {}).get("id", ""))
            self.tunnel_id = tid
            tunnel = {"id": tid, "status": "missing", "connections": 0}
            if tid:
                try:
                    live = self.api.call("GET", self._tunnel_path(tid)) or {}
                    tunnel.update(status=live.get("status", "unknown"),
                                  connections=len(live.get("connections") or []))
                    cfg = self.api.call("GET", self._tunnel_path(tid) + "/configurations") or {}
                    self.status["ingress_matches"] = (
                        normalize_ingress(cfg.get("config")) == normalize_ingress(desired_ingress(self.spec)))
                except APIError as exc:
                    if exc.status not in (401, 403, 404):
                        raise
                    tunnel["status"] = "missing" if exc.status == 404 else "not readable"
            self.status["tunnel"] = tunnel
        dns = []
        for name, want in desired_records(self.spec, tid).items():
            live = self._find_records(name)
            for w in want:
                match = [r for r in live if r["type"] == w["type"]
                         and _same_content(w["type"], r.get("content"), w["content"])
                         and bool(r.get("proxied")) == w["proxied"]]
                dns.append({"name": name, "type": w["type"], "ok": bool(match)})
        self.status["dns"] = dns


# --------------------------------------------------------------------------
# CLI


def parse_args(argv):
    p = argparse.ArgumentParser(prog="cf_api.py", description="skdoor Cloudflare tunnel, ingress and DNS")
    p.add_argument("command", choices=("plan", "apply", "teardown", "status"))
    p.add_argument("--spec", required=True)
    p.add_argument("--record", required=True)
    p.add_argument("--token-out", default=None, help="where apply writes the connector token (0600)")
    return p.parse_args(argv)


def _secret_forms(secret):
    """Every way a secret can show up in an exception message: as is, escaped
    by repr() of a str or of bytes (http.client's "Invalid header value b'...'"),
    escaped by JSON, and each long piece between control characters."""
    if not secret:
        return []
    forms = {secret, repr(secret)[1:-1], repr(secret.encode())[2:-1], json.dumps(secret)[1:-1]}
    forms.update(p for p in re.split(r"[\x00-\x20\x7f]+", secret) if len(p) >= 6)
    return sorted(forms, key=len, reverse=True)


def _scrub(value, forms):
    if isinstance(value, str):
        for form in forms:
            value = value.replace(form, "<redacted>")
        return value
    if isinstance(value, list):
        return [_scrub(v, forms) for v in value]
    if isinstance(value, dict):
        return {k: _scrub(v, forms) for k, v in value.items()}
    return value


def run(argv, out=sys.stdout):
    args = parse_args(argv)
    result = {"changed": False, "actions": [], "tunnel_id": "", "errors": [], "warnings": []}
    door = None
    code = 0
    token = os.environ.get("CF_API_TOKEN", "").strip()
    try:
        if not token:
            raise UsageError("CF_API_TOKEN is not set")
        spec = load_spec(args.spec)
        door = Door(Client(token, _api_base()), spec, args.record,
                    dry=args.command in ("plan", "status"), token_out=args.token_out)
        if args.command in ("plan", "apply"):
            door.apply()
        elif args.command == "teardown":
            door.teardown()
        else:
            door.report_status()
    except UsageError as exc:
        result["errors"].append(str(exc))
        code = 2
    except (APIError, Refusal) as exc:
        result["errors"].append(str(exc))
        code = 1
    except Exception as exc:  # never a traceback instead of JSON
        # This text can carry a secret: http.client puts a bad header value,
        # token included, in its ValueError. The scrub below removes it.
        result["errors"].append(f"internal error: {type(exc).__name__}: {exc}")
        code = 1
    if door is not None:
        result.update(changed=door.changed, actions=door.actions, tunnel_id=door.tunnel_id,
                      warnings=door.warnings)
        if args.command == "status" or door.status:
            result["status"] = door.status
    forms = _secret_forms(token) + _secret_forms(door.connector_token if door is not None else "")
    json.dump(_scrub(result, forms), out, indent=2, sort_keys=True)
    out.write("\n")
    return code


def main():
    try:
        return run(sys.argv[1:])
    except SystemExit as exc:  # argparse
        return 2 if exc.code not in (0, None) else 0


if __name__ == "__main__":
    sys.exit(main())

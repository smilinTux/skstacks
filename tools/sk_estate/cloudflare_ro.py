"""A read-only Cloudflare API client for preflight.

It can only GET: there is no method here that issues another verb, and the
transport is handed the URL and headers, never a body. The token is sent in an
Authorization header and never appears in a URL, a log line or an error text.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

BASE = "https://api.cloudflare.com/client/v4"

Transport = Callable[[str, dict, float], "tuple[int, bytes]"]


class CloudflareError(Exception):
    def __init__(self, message: str, status: int = 0, codes: tuple = ()):
        super().__init__(message)
        self.status = status
        self.codes = codes


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: it would carry the Authorization header along."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def urllib_transport(url: str, headers: dict, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise CloudflareError(f"request failed: {exc.__class__.__name__}") from None


class CloudflareRO:
    def __init__(self, token: str, base: str = BASE, transport: Transport | None = None, timeout: float = 15.0):
        parts = urllib.parse.urlsplit(base)
        if not (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost", "::1"))):
            raise CloudflareError("the API base must be https (http only on loopback)")
        self._token = token
        self._base = base.rstrip("/")
        self._transport = transport or urllib_transport
        self._timeout = timeout

    def _get(self, path: str, params: dict | None = None) -> dict:
        url = self._base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        status, body = self._transport(
            url, {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}, self._timeout)
        if 300 <= status < 400:
            raise CloudflareError(f"unexpected redirect (HTTP {status}); not followed", status)
        try:
            data = json.loads(body.decode("utf-8", "replace") or "{}")
        except ValueError:
            raise CloudflareError(f"HTTP {status}: not JSON", status) from None
        errors = data.get("errors") or []
        codes = tuple(e.get("code") for e in errors if isinstance(e, dict))
        if status >= 400 or data.get("success") is False:
            msg = "; ".join(str(e.get("message")) for e in errors if isinstance(e, dict)) or f"HTTP {status}"
            raise CloudflareError(msg, status, codes)
        return data

    def verify_token(self, account_id: str = "") -> dict:
        """`{'status': 'active'|...}`. Tries the user endpoint, then the account one."""
        try:
            return self._get("/user/tokens/verify")["result"]
        except CloudflareError as exc:
            if account_id and exc.status in (400, 401, 403):
                return self._get(f"/accounts/{account_id}/tokens/verify")["result"]
            raise

    def find_zones(self, name: str) -> list[dict]:
        return self._get("/zones", {"name": name})["result"]

    def list_dns_records(self, zone_id: str, name: str | None = None, per_page: int = 5) -> list[dict]:
        params: dict = {"per_page": per_page}
        if name:
            params["name"] = name
        return self._get(f"/zones/{zone_id}/dns_records", params)["result"]

    def list_tunnels(self, account_id: str) -> list[dict]:
        return self._get(f"/accounts/{account_id}/cfd_tunnel", {"per_page": 5, "is_deleted": "false"})["result"]

"""estate.yml schema 1 (DESIGN 4.6): load, validate strictly, fill defaults.

`validate(raw)` returns a list of problems (empty means valid); `normalize(raw)`
returns the full settings with every default filled in; `load(path)` does both
and raises EstateError(65) on bad data.
"""
from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from typing import Any

import yaml

from . import EXIT_DATA, EstateError
from . import backup_settings

# The ONE place the tailnet ranges are written down (Tailscale's own ranges).
# Everything else asks effective_private_client_cidrs(). Tests use documentation ranges.
TAILNET_CIDRS = ("100.64.0.0/10", "fd7a:115c:a1e0::/48")

DEFAULT_SSO_IMAGE = (
    "ghcr.io/goauthentik/server:2026.11.0@sha256:"
    "2621c13c611ef730d1c8bbc807bd4d7e2e786738347352f1c9cc05dcbd005398"
)
# role keys the renderer fills from secrets.vault.yml: never settable from estate.yml
SECRET_ROLE_KEYS = {
    "skfence": {"CLOUDFLARE_DNS_API_TOKEN"},
    "skdoor": {"CLOUDFLARE_API_TOKEN", "TUNNEL_TOKEN"},
    "sksso": {"postgres_password", "authentik_secret_key", "api_token", "extra_env"},
    "sktailnet": {"AUTH_KEY"},
    "skapp": {"apps"},
}
ACCOUNT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
ROLES = ("skfence", "sksec", "sksso", "skdoor", "sktailnet", "skhostfw", "skapp")

CLUSTER_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
DEFAULT_SSO_LABEL = "sso"
# Names the skapp schema reserves for apps (RESERVED_NAMES there) plus the 7 roles this tool deploys; `sso` itself
# stays allowed. This is deliberately narrower than the skapp schema's framework_role_names() (every directory under
# v1/ansible/{core,optional}): validate() here is a pure function of the settings dict with no framework checkout in
# reach, and loading app_schema needs one. A label that names another framework role (say `skmon`) is therefore
# accepted by this check; an app that takes the login label is still refused where apps are loaded.
RESERVED_LABELS = ("traefik", "www", "capauth") + ROLES
# Always use fullmatch with these patterns: `$` also matches before a final newline, so `match` would accept "login\n".
CA_BUNDLE_RE = re.compile(r"/[^\x00-\x1f\x7f]*")
LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
FRAMEWORK_REF_RE = re.compile(r"^skstacks-v\d+\.\d+\.\d+$")
AUTHENTIK_RE = re.compile(r"^ghcr\.io/goauthentik/server:\d{4}\.\d+\.\d+@sha256:[0-9a-f]{64}$")

PROFILES = ("tunnel", "tailnet", "direct")

# key -> allowed sub keys (None for scalars and free-form values)
SCHEMA: dict[str, Any] = {
    "schema": None, "domain": None, "cluster_name": None, "env": None, "profile": None,
    "hostnames": None, "framework_ref": None, "vault_password_file": None, "acme_email": None,
    "sso": {"admin_email", "image", "label"},
    "cloudflare": {"tunnel_source", "account_id", "dns_proxied"},
    "tailscale": {"enabled", "login", "login_server", "hostname", "accept_dns"},
    "ssh": {"tailnet_only"},
    "tls": {"ca_bundle"},
    "firewall": {"enabled"},
    "public_address": {"ipv4", "ipv6"},
    "private_client_cidrs": None,
    "swarm": {"default_addr_pool"},
    "dashboard": {"label"},
    "overrides": None,
    "backup": None,  # opt-in (SE-11); validated and normalized by backup_settings.py
}


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate(d: Any) -> list[str]:
    errs: list[str] = []
    if not isinstance(d, dict):
        return ["estate.yml: not a mapping"]
    for k, v in d.items():
        if k not in SCHEMA:
            errs.append(f"{k}: unknown key")
        elif SCHEMA[k] is not None:
            if not isinstance(v, dict):
                errs.append(f"{k}: must be a mapping")
            else:
                for sk in v:
                    if sk not in SCHEMA[k]:
                        errs.append(f"{k}.{sk}: unknown key")
    if not _is_int(d.get("schema")) or d.get("schema") != 1:
        errs.append("schema: required, must be 1")

    def sect(name: str) -> dict:
        v = d.get(name)
        return v if isinstance(v, dict) else {}

    domain = d.get("domain")
    if not isinstance(domain, str):
        errs.append("domain: required string")
    elif not (domain == domain.lower() and domain.count(".") >= 1
              and all(LABEL_RE.fullmatch(x) for x in domain.split("."))):
        errs.append("domain: lowercase, at least two labels")
    cn = d.get("cluster_name")
    if not isinstance(cn, str):
        errs.append("cluster_name: required string")
    elif not CLUSTER_RE.fullmatch(cn):
        errs.append("cluster_name: must match ^[a-z][a-z0-9-]{1,30}$")
    if d.get("env", "prod") != "prod":
        errs.append("env: only prod")
    profile = d.get("profile", "tunnel")
    if profile not in PROFILES:
        errs.append("profile: tunnel | tailnet | direct")
    hostnames = d.get("hostnames", "flat")
    if hostnames not in ("flat", "cluster"):
        errs.append("hostnames: flat | cluster")
    elif profile == "tunnel" and hostnames != "flat":
        errs.append("hostnames: the tunnel profile requires flat")
    ref = d.get("framework_ref")
    if ref is not None and not (isinstance(ref, str) and FRAMEWORK_REF_RE.fullmatch(ref)):
        errs.append("framework_ref: a released skstacks-vX.Y.Z tag")
    vpf = d.get("vault_password_file")
    if vpf is not None and not (isinstance(vpf, str) and vpf.startswith("/")):
        errs.append("vault_password_file: an absolute path")
    for key in ("acme_email",):
        if not (isinstance(d.get(key), str) and EMAIL_RE.fullmatch(d[key])):
            errs.append(f"{key}: required, an email address")

    sso = sect("sso")
    if not (isinstance(sso.get("admin_email"), str) and EMAIL_RE.fullmatch(sso["admin_email"])):
        errs.append("sso.admin_email: required, an email address")
    if "image" in sso and not (isinstance(sso["image"], str) and AUTHENTIK_RE.fullmatch(sso["image"])):
        errs.append("sso.image: ghcr.io/goauthentik/server:<version>@sha256:<digest>")

    cf = sect("cloudflare")
    if cf.get("tunnel_source", "api") not in ("api", "token"):
        errs.append("cloudflare.tunnel_source: api | token")
    acct = cf.get("account_id", "")
    if not (isinstance(acct, str) and (acct == "" or ACCOUNT_ID_RE.fullmatch(acct))):
        errs.append("cloudflare.account_id: 32 hex characters or empty")
    if not isinstance(cf.get("dns_proxied", False), bool):
        errs.append("cloudflare.dns_proxied: bool")

    ts = sect("tailscale")
    ts_enabled = ts.get("enabled", profile in ("tunnel", "tailnet"))
    if not isinstance(ts_enabled, bool):
        errs.append("tailscale.enabled: bool")
    elif profile == "tailnet" and not ts_enabled:
        errs.append("tailscale.enabled: must be true for tailnet")
    if ts.get("login", "authkey") not in ("authkey", "url"):
        errs.append("tailscale.login: authkey | url")
    for k in ("login_server", "hostname"):
        if not isinstance(ts.get(k, ""), str):
            errs.append(f"tailscale.{k}: string")
    if not isinstance(ts.get("accept_dns", False), bool):
        errs.append("tailscale.accept_dns: bool")

    ssh = sect("ssh")
    if not isinstance(ssh.get("tailnet_only", False), bool):
        errs.append("ssh.tailnet_only: bool")
    elif ssh.get("tailnet_only") and ts_enabled is not True:
        errs.append("ssh.tailnet_only: requires tailscale.enabled")

    ca = sect("tls").get("ca_bundle", "")
    if not (isinstance(ca, str) and (ca == "" or CA_BUNDLE_RE.fullmatch(ca))):
        errs.append("tls.ca_bundle: an absolute path (the file may be missing now; doctor reports it) or empty")

    fw_enabled = sect("firewall").get("enabled", True)
    if not isinstance(fw_enabled, bool):
        errs.append("firewall.enabled: bool")
    elif profile == "tailnet" and not fw_enabled:
        errs.append("firewall.enabled: must be true in the tailnet profile")

    pa = sect("public_address")
    for fam, cls in (("ipv4", ipaddress.IPv4Address), ("ipv6", ipaddress.IPv6Address)):
        v = pa.get(fam, "")
        if not isinstance(v, str):
            errs.append(f"public_address.{fam}: string")
        elif v and v != "auto":
            try:
                cls(v)
            except ValueError:
                errs.append(f"public_address.{fam}: an {fam} address or auto")
    if profile == "direct" and not (pa.get("ipv4") or pa.get("ipv6")):
        errs.append("public_address: the direct profile needs ipv4 or ipv6 (or auto)")

    cidrs = d.get("private_client_cidrs")
    if cidrs is None:
        cidrs = []
    if not (isinstance(cidrs, list) and all(isinstance(c, str) for c in cidrs)):
        errs.append("private_client_cidrs: list of CIDR strings")
    else:
        for c in cidrs:
            try:
                ipaddress.ip_network(c, strict=False)
            except ValueError:
                errs.append(f"private_client_cidrs: {c!r} is not a CIDR")

    pool = sect("swarm").get("default_addr_pool", "")
    if not isinstance(pool, str):
        errs.append("swarm.default_addr_pool: CIDR or empty")
    elif pool:
        try:
            net = ipaddress.ip_network(pool, strict=True)
            if net.version != 4:
                raise ValueError
        except ValueError:
            errs.append("swarm.default_addr_pool: an IPv4 CIDR (network address) or empty")

    label = sect("dashboard").get("label", "traefik")
    if not (isinstance(label, str) and LABEL_RE.fullmatch(label)):
        errs.append("dashboard.label: one DNS label")

    sso_label = sect("sso").get("label", "sso")
    if not (isinstance(sso_label, str) and LABEL_RE.fullmatch(sso_label)):
        errs.append("sso.label: one DNS label")
    elif sso_label == label:
        errs.append("sso.label: must differ from dashboard.label (both are planned host names)")
    elif sso_label in RESERVED_LABELS:
        errs.append(f"sso.label: {sso_label!r} is reserved (a framework hostname or role name)")

    if "backup" in d:
        errs += backup_settings.validate(d["backup"])

    ov = d.get("overrides", {})
    if not isinstance(ov, dict):
        errs.append("overrides: a map of role to map")
    else:
        for role, vals in ov.items():
            if role not in ROLES:
                errs.append(f"overrides.{role}: unknown role (one of {', '.join(ROLES)})")
            elif not isinstance(vals, dict):
                errs.append(f"overrides.{role}: must be a mapping")
            else:
                for k in vals:
                    if k in SECRET_ROLE_KEYS.get(role, ()):
                        errs.append(f"overrides.{role}.{k}: filled from secrets.vault.yml, not settable here")
    return errs


def normalize(d: dict) -> dict:
    """Full settings, every default filled in. Call only on validated data."""
    profile = d.get("profile", "tunnel")
    cn = d["cluster_name"]
    sso = d.get("sso", {})
    cf = d.get("cloudflare", {})
    ts = d.get("tailscale", {})
    pa = d.get("public_address", {})
    out = {
        "schema": 1,
        "domain": d["domain"],
        "cluster_name": cn,
        "env": "prod",
        "profile": profile,
        "hostnames": d.get("hostnames", "flat"),
        "framework_ref": d.get("framework_ref"),
        "vault_password_file": d.get("vault_password_file") or f"/etc/sk-estate/{cn}.vault-pass",
        "acme_email": d["acme_email"],
        "sso": {"admin_email": sso["admin_email"], "image": sso.get("image", DEFAULT_SSO_IMAGE),
                "label": sso.get("label", DEFAULT_SSO_LABEL)},
        "cloudflare": {
            "tunnel_source": cf.get("tunnel_source", "api"),
            "account_id": cf.get("account_id", ""),
            "dns_proxied": cf.get("dns_proxied", False),
        },
        "tailscale": {
            "enabled": ts.get("enabled", profile in ("tunnel", "tailnet")),
            "login": ts.get("login", "authkey"),
            "login_server": ts.get("login_server", ""),
            "hostname": ts.get("hostname", ""),
            "accept_dns": ts.get("accept_dns", False),
        },
        "ssh": {"tailnet_only": d.get("ssh", {}).get("tailnet_only", False)},
        "tls": {"ca_bundle": d.get("tls", {}).get("ca_bundle", "")},
        "firewall": {"enabled": d.get("firewall", {}).get("enabled", True)},
        "public_address": {"ipv4": pa.get("ipv4", ""), "ipv6": pa.get("ipv6", "")},
        "private_client_cidrs": d.get("private_client_cidrs"),
        "swarm": {"default_addr_pool": d.get("swarm", {}).get("default_addr_pool", "")},
        "dashboard": {"label": d.get("dashboard", {}).get("label", "traefik")},
        "overrides": d.get("overrides", {}),
    }
    if "backup" in d:  # opt-in: an estate.yml without the section normalizes exactly as before
        out["backup"] = backup_settings.normalize(d["backup"])
    return out


def parse(raw: Any) -> dict:
    errs = validate(raw)
    if errs:
        raise EstateError(
            "estate.yml is invalid: " + "; ".join(errs), EXIT_DATA,
            "fix estate.yml (see templates/config-repo/starter/estate.yml.example)",
        )
    return normalize(raw)


def load(path: Path) -> dict:
    try:
        raw = yaml.safe_load(Path(path).read_text())
    except (OSError, yaml.YAMLError) as exc:
        raise EstateError(f"cannot read {path}: {exc.__class__.__name__}", EXIT_DATA) from exc
    return parse(raw)


def effective_private_client_cidrs(s: dict) -> list[str]:
    """Who counts as 'on the tailnet'. Explicit list wins; else Tailscale's
    ranges when Tailscale is on; else none (direct without Tailscale)."""
    if s.get("private_client_cidrs") is not None:
        return list(s["private_client_cidrs"])
    return list(TAILNET_CIDRS) if s["tailscale"]["enabled"] else []


PRIVATE_APP_FIX = ("Tailscale is off in estate.yml: set tailscale.enabled: true and run `sk-estate up --execute` "
                   "to serve private apps on your tailnet (docs/starter-estate/TAILSCALE.md), or use visibility sso, "
                   "which keeps the app behind the login gate on the Cloudflare door")


def no_private_network(s: dict) -> bool:
    """True when nobody can count as private: Tailscale off and no explicit private_client_cidrs."""
    return not s["tailscale"]["enabled"] and s.get("private_client_cidrs") is None


PRIVATE_VISIBILITIES = ("private", "private-sso")


def private_app_hint(s: dict, err: str | None, visibility: object = None) -> str | None:
    """app_schema's refusal of an app, with the estate-level fix added when the cause is no tailnet.

    Without Tailscale and without an explicit private_client_cidrs list nobody counts as private, so the
    framework refuses `private` and `private-sso` (never opens them to the internet). The cause is read from
    the estate and the requested visibility, never from the framework's wording."""
    if err and visibility in PRIVATE_VISIBILITIES and no_private_network(s):
        return err + "; " + PRIVATE_APP_FIX
    return err


def fqdn(s: dict, label: str) -> str:
    """Host name for a one-label service name under the hostnames scheme (D1)."""
    if s["hostnames"] == "flat":
        return f"{label}.{s['domain']}"
    return f"{label}.{s['cluster_name']}.{s['domain']}"


AUTHENTIK_NO_REDIS_FROM = 202510  # sksso renders no redis service from Authentik 2025.10 (framework #681)


def sso_services(s: dict) -> list[str]:
    """The sksso-prod Swarm services the sksso role deploys for the estate's Authentik release.

    Authentik 2025.10 and newer never talk to Redis, so the role renders no redis service for them
    and its deploy removes a leftover one. Older releases keep redis. sso.image is validated as
    ghcr.io/goauthentik/server:YYYY.M.P@sha256:..., so the release is read from its tag."""
    m = re.match(r"^ghcr\.io/goauthentik/server:(\d{4})\.(\d+)\.", str(s["sso"]["image"]))
    series = int(m[1]) * 100 + int(m[2]) if m else 0
    names = ["server", "worker", "postgres"] + (["redis"] if series < AUTHENTIK_NO_REDIS_FROM else [])
    return [f"sksso-prod_{n}" for n in names]


def sso_host(s: dict) -> str:
    return fqdn(s, s["sso"]["label"])


def framework_host_clash(s: dict, label: str) -> str | None:
    """The framework host (login or dashboard) an app's one-label host would collide with, else None."""
    host = fqdn(s, label)
    if host == sso_host(s):
        return f"the login host ({host}, sso.label)"
    if host == dashboard_host(s):
        return f"the dashboard host ({host}, dashboard.label)"
    return None


def dashboard_host(s: dict) -> str:
    return fqdn(s, s["dashboard"]["label"])


def dump(s: dict) -> str:
    """estate.yml text for a settings dict (private_client_cidrs left out when unset)."""
    body = {k: v for k, v in s.items() if not (k == "private_client_cidrs" and v is None)}
    if body.get("framework_ref") is None:
        body.pop("framework_ref", None)
    if not body.get("tls", {}).get("ca_bundle"):  # unset is not written either
        body.pop("tls", None)
    if body.get("sso", {}).get("label") == DEFAULT_SSO_LABEL:  # the default is not written, so old files stay as they were
        body["sso"] = {k: v for k, v in body["sso"].items() if k != "label"}
    header = (
        "# Starter estate settings (schema 1), written by `sk-estate init`.\n"
        "# Edit it, then run `sk-estate up --execute`. Plaintext and secret free:\n"
        "# every secret lives in secrets.vault.yml.\n"
        "# Reference with every key explained: templates/config-repo/starter/estate.yml.example\n"
    )
    return header + yaml.safe_dump(body, sort_keys=False, default_flow_style=False)

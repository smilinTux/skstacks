"""The `init --answers FILE` schema (DESIGN 4.7), strict.

Secrets are never inline: each comes from a `*_file` path or an environment
variable. A key that looks like an inline secret is refused with exit 64; any
other unknown key, a wrong type or a bad enum is exit 65.
"""
from __future__ import annotations

import getpass
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from . import EXIT_DATA, EXIT_USAGE, EstateError
from . import settings as settings_mod

ENV_SECRETS = {
    "cloudflare_api_token": "SK_ESTATE_CLOUDFLARE_API_TOKEN",
    "cloudflare_acme_token": "SK_ESTATE_CLOUDFLARE_ACME_TOKEN",
    "cloudflare_tunnel_token": "SK_ESTATE_CLOUDFLARE_TUNNEL_TOKEN",
    "tailscale_auth_key": "SK_ESTATE_TAILSCALE_AUTH_KEY",
}

# allowed keys per section ("" is the top level). `vault_password_file` is an
# addition to the design's schema (a design deviation, see the PR).
ALLOWED: dict[str, set[str]] = {
    "": {"domain", "cluster_name", "profile", "hostnames", "acme_email", "sso", "cloudflare",
         "tailscale", "ssh", "public_address", "sample_app", "vault_password_file"},
    "sso": {"admin_email", "admin_password_file"},
    "cloudflare": {"api_token_file", "acme_token_file", "tunnel_source", "tunnel_token_file"},
    "tailscale": {"enabled", "login", "auth_key_file", "login_server"},
    "ssh": {"tailnet_only"},
    "public_address": {"ipv4", "ipv6"},
}
SECRET_LOOKING = re.compile(r"(token|password|passwd|secret|key)", re.I)


@dataclass
class Answers:
    """Parsed answers: `raw` is the validated answers mapping, `settings` the
    estate settings it implies (framework_ref filled in later), `secrets` the
    supplied secret values (never logged), `sample_app` whether to add hello."""

    raw: dict
    settings: dict
    secrets: dict[str, str] = field(default_factory=dict)
    sample_app: bool = True
    admin_password_supplied: bool = False
    # tailscale.enabled was stated in the answers. When it was not, init keeps an existing estate's
    # value, and a new estate gets new_estate_tailscale_default() (see tailscale_unstated_problem).
    tailscale_stated: bool = True
    # what in the answers sets up Tailscale (empty when nothing does), for the unstated case
    tailscale_intent: list[str] = field(default_factory=list)

    def __repr__(self) -> str:  # never show secret values
        return f"Answers(settings={self.settings.get('domain')!r}, secrets={sorted(self.secrets)})"


def _check_keys(raw: Any) -> None:
    if not isinstance(raw, dict):
        raise EstateError("answers file: not a mapping", EXIT_DATA)
    inline: list[str] = []
    unknown: list[str] = []
    for sect, allowed in ALLOWED.items():
        node = raw if sect == "" else raw.get(sect)
        if node is None:
            continue
        if not isinstance(node, dict):
            raise EstateError(f"answers file: {sect} must be a mapping", EXIT_DATA)
        for k, v in node.items():
            if k in allowed:
                continue
            where = k if sect == "" else f"{sect}.{k}"
            if SECRET_LOOKING.search(k) and not k.endswith("_file"):
                inline.append(where)
            else:
                unknown.append(where)
    if inline:
        raise EstateError(
            "answers file: inline secret refused (" + ", ".join(inline) + ")",
            EXIT_USAGE,
            "put the value in a file and use the matching *_file key, or an SK_ESTATE_* environment variable",
        )
    if unknown:
        raise EstateError("answers file: unknown key(s): " + ", ".join(unknown), EXIT_DATA)


def _str(raw: dict, key: str, errs: list[str], default: str | None = None) -> str | None:
    v = raw.get(key, default)
    if v is None:
        return None
    if not isinstance(v, str):
        errs.append(f"{key}: must be a string")
        return None
    return v


def _read_secret(path: str, label: str) -> str:
    try:
        value = Path(path).read_text().strip()
    except OSError as exc:
        raise EstateError(
            f"cannot read {label} file {path}: {exc.__class__.__name__}", EXIT_DATA
        ) from exc
    if not value:
        raise EstateError(f"{label} file {path} is empty", EXIT_DATA)
    return value


def from_mapping(raw: Any, env: dict[str, str] | None = None) -> Answers:
    env = os.environ if env is None else env
    _check_keys(raw)
    errs: list[str] = []
    sso = raw.get("sso") or {}
    cf = raw.get("cloudflare") or {}
    ts = raw.get("tailscale") or {}
    ssh = raw.get("ssh") or {}
    pa = raw.get("public_address") or {}

    for key, enum in (("profile", settings_mod.PROFILES), ("hostnames", ("flat", "cluster"))):
        v = raw.get(key)
        if v is not None and v not in enum:
            errs.append(f"{key}: one of {', '.join(enum)}")
    if cf.get("tunnel_source", "api") not in ("api", "token"):
        errs.append("cloudflare.tunnel_source: api | token")
    if ts.get("login", "authkey") not in ("authkey", "url"):
        errs.append("tailscale.login: authkey | url")
    for sect, key in (("tailscale", "enabled"), ("ssh", "tailnet_only")):
        v = (raw.get(sect) or {}).get(key)
        if v is not None and not isinstance(v, bool):
            errs.append(f"{sect}.{key}: bool")
    if "sample_app" in raw and not isinstance(raw["sample_app"], bool):
        errs.append("sample_app: bool")
    for sect, d in (("", raw), ("sso", sso), ("cloudflare", cf), ("tailscale", ts), ("public_address", pa)):
        for k, v in d.items():
            if k in ALLOWED[sect] and k not in ("enabled", "tailnet_only", "sample_app", "sso", "cloudflare",
                                                  "tailscale", "ssh", "public_address") and v is not None \
                    and not isinstance(v, str):
                errs.append(f"{k if not sect else sect + '.' + k}: must be a string")
    if errs:
        raise EstateError("answers file: " + "; ".join(errs), EXIT_DATA)

    profile = raw.get("profile", "tunnel")
    estate: dict[str, Any] = {
        "schema": 1,
        "domain": raw.get("domain"),
        "cluster_name": raw.get("cluster_name"),
        "profile": profile,
        "hostnames": raw.get("hostnames", "flat"),
        "acme_email": raw.get("acme_email"),
        "sso": {"admin_email": sso.get("admin_email")},
        "cloudflare": {"tunnel_source": cf.get("tunnel_source", "api")},
        "tailscale": {"login": ts.get("login", "authkey"), "login_server": ts.get("login_server", "") or ""},
        "ssh": {"tailnet_only": ssh.get("tailnet_only", False)},
        "public_address": {"ipv4": pa.get("ipv4", "") or "", "ipv6": pa.get("ipv6", "") or ""},
    }
    stated = ts.get("enabled") is not None
    intent = tailscale_intent(raw, env)
    if stated:
        estate["tailscale"]["enabled"] = ts["enabled"]
    else:
        # Not stated: validate the shape as if Tailscale were on when the answers set it up, so an answers file
        # written before the default changed still parses. init decides the real value (tailscale_unstated_problem).
        estate["tailscale"]["enabled"] = new_estate_tailscale_default(profile) or bool(intent)
    if raw.get("vault_password_file"):
        estate["vault_password_file"] = raw["vault_password_file"]
    missing = [k for k in ("domain", "cluster_name", "acme_email") if not raw.get(k)]
    if not sso.get("admin_email"):
        missing.append("sso.admin_email")
    if missing:
        raise EstateError("answers file: missing " + ", ".join(missing), EXIT_DATA)
    problems = settings_mod.validate(estate)
    if problems:
        raise EstateError("answers file: " + "; ".join(problems), EXIT_DATA)
    full = settings_mod.normalize(estate)

    secrets: dict[str, str] = {}
    files = {
        "cloudflare_api_token": (cf.get("api_token_file"), "cloudflare.api_token_file"),
        "cloudflare_acme_token": (cf.get("acme_token_file"), "cloudflare.acme_token_file"),
        "cloudflare_tunnel_token": (cf.get("tunnel_token_file"), "cloudflare.tunnel_token_file"),
        "tailscale_auth_key": (ts.get("auth_key_file"), "tailscale.auth_key_file"),
    }
    for name, (path, label) in files.items():
        if path:
            secrets[name] = _read_secret(path, label)
        elif env.get(ENV_SECRETS[name]):
            secrets[name] = env[ENV_SECRETS[name]].strip()
    admin_supplied = False
    if sso.get("admin_password_file"):
        secrets["sksso_bootstrap_password"] = _read_secret(sso["admin_password_file"], "sso.admin_password_file")
        admin_supplied = True
    return Answers(raw=raw, settings=full, secrets=secrets,
                   sample_app=raw.get("sample_app", True), admin_password_supplied=admin_supplied,
                   tailscale_stated=stated, tailscale_intent=intent)


def new_estate_tailscale_default(profile: str) -> bool:
    """tailscale.enabled for a NEW estate whose answers do not state it: on only in the tailnet profile.

    The Cloudflare door is the default (tunnel profile, admin pages behind the SSO gate), so a new
    starter estate needs one account. Tailscale is an add-on for private apps and SSH over the tailnet.
    An estate.yml without the key keeps its old meaning (settings.normalize: on in tunnel and tailnet),
    and init always writes the key, so no existing estate changes."""
    return profile == "tailnet"


def tailscale_intent(raw: dict, env: dict[str, str] | None = None) -> list[str]:
    """Answers keys (and the auth key variable) that only make sense with Tailscale on; empty when there are none."""
    ts = raw.get("tailscale") or {}
    found = []
    if ts.get("auth_key_file"):
        found.append("tailscale.auth_key_file")
    if (env or {}).get(ENV_SECRETS["tailscale_auth_key"], "").strip():
        found.append(ENV_SECRETS["tailscale_auth_key"])
    if ts.get("login") == "url":
        found.append("tailscale.login: url")
    if ts.get("login_server"):
        found.append("tailscale.login_server")
    if (raw.get("ssh") or {}).get("tailnet_only") is True:
        found.append("ssh.tailnet_only")
    return found


def tailscale_unstated_problem(a: Answers) -> str | None:
    """Why a NEW estate cannot be made from these answers as they stand, or None.

    When the answers do not state tailscale.enabled but do set Tailscale up (a key file or the
    SK_ESTATE_TAILSCALE_AUTH_KEY variable, url login, a login server or ssh.tailnet_only), init does not guess: Tailscale is off by default for a new
    estate outside the tailnet profile, so the user must say which they want."""
    if a.tailscale_stated or not a.tailscale_intent or a.settings["profile"] == "tailnet":
        return None
    return ("answers file: tailscale.enabled is not set, but " + ", ".join(a.tailscale_intent)
            + " is; Tailscale is off by default for a new estate outside the tailnet profile")


def load(path: Path, env: dict[str, str] | None = None) -> Answers:
    try:
        raw = yaml.safe_load(Path(path).read_text())
    except OSError as exc:
        raise EstateError(f"cannot read answers file {path}: {exc.__class__.__name__}", EXIT_USAGE) from exc
    except yaml.YAMLError as exc:
        raise EstateError(f"answers file {path} is not valid YAML", EXIT_DATA) from exc
    return from_mapping(raw, env)


def required_secrets(s: dict) -> list[str]:
    """Supplied secrets the settings need (a stored value also satisfies one)."""
    need = ["cloudflare_api_token", "cloudflare_acme_token"]
    if s["profile"] == "tunnel" and s["cloudflare"]["tunnel_source"] == "token":
        need.append("cloudflare_tunnel_token")
    if s["tailscale"]["enabled"] and s["tailscale"]["login"] == "authkey":
        need.append("tailscale_auth_key")
    return need


def prompt(input_fn: Callable[[str], str] = input,
           secret_fn: Callable[[str], str] = getpass.getpass,
           env: dict[str, str] | None = None) -> Answers:
    """Interactive init: ask the same questions the answers file answers.
    Secrets use secret_fn (no echo) and never touch disk."""
    if not sys.stdin.isatty() and input_fn is input:
        raise EstateError(
            "init needs a terminal to ask questions", EXIT_USAGE, "pass --answers FILE (see answers.yml.example)"
        )

    def ask(q: str, default: str = "") -> str:
        a = input_fn(f"{q}" + (f" [{default}]" if default else "") + ": ").strip()
        return a or default

    raw: dict[str, Any] = {"domain": ask("Cloudflare zone (your domain)"),
                           "cluster_name": ask("Estate name", "estate")}
    raw["profile"] = ask("Profile (tunnel, tailnet, direct)", "tunnel")
    raw["acme_email"] = ask("Contact email for certificates")
    raw["sso"] = {"admin_email": ask("Admin email for the login gate", raw["acme_email"])}
    raw["cloudflare"] = {}
    raw["tailscale"] = {}
    if raw["profile"] == "direct":
        raw["tailscale"]["enabled"] = ask("Use Tailscale as well (yes/no)", "no").lower().startswith("y")
        raw["public_address"] = {"ipv4": ask("Public IPv4 address, or auto", "auto")}
    raw["sample_app"] = ask("Add the sample app (yes/no)", "yes").lower().startswith("y")
    if raw["profile"] == "tunnel":
        raw["cloudflare"]["tunnel_source"] = ask("Tunnel source (api, token)", "api")
        # Enter keeps the default: off for a new estate, unchanged for an existing one
        ts_on = ask("Add Tailscale for private apps and SSH (yes/no, Enter for no)").lower()
        if ts_on:
            raw["tailscale"]["enabled"] = ts_on.startswith("y")
    # build with no secrets first (validates the shape), then ask for the secrets
    answers = from_mapping(raw, env)
    s = answers.settings
    for name in required_secrets(s):
        if name not in answers.secrets:
            answers.secrets[name] = secret_fn(f"{name.replace('_', ' ')} (hidden): ").strip()
    return answers

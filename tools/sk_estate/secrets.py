"""Secret generation and the merge rule: a stored secret is never regenerated.

Nothing here logs or returns a value in an error message; errors name keys.
"""
from __future__ import annotations

import secrets as _secrets
from typing import Callable

from . import EXIT_DATA, EstateError

# vault key -> bytes of entropy (token_urlsafe)
GENERATED = {
    "sksso_postgres_password": 24,
    "sksso_secret_key": 48,
    "sksso_bootstrap_password": 24,
    "sksso_bootstrap_token": 36,
}
# every key secrets.vault.yml carries, in file order
KEYS = (
    "cloudflare_api_token", "cloudflare_acme_token", "cloudflare_tunnel_token", "tailscale_auth_key",
    "sksso_postgres_password", "sksso_secret_key", "sksso_bootstrap_password", "sksso_bootstrap_token",
)


def generate(nbytes: int) -> str:
    return _secrets.token_urlsafe(nbytes)


def merge(existing: dict, supplied: dict[str, str], required: list[str], update: bool,
          gen: Callable[[int], str] = generate) -> tuple[dict, list[str]]:
    """Return (new secrets mapping, names that changed).

    - an existing non-empty value is kept; a supplied value that differs
      replaces it only with `update` (otherwise EstateError 65 naming the key)
    - generated keys are made when absent and never touched again
    - a required supplied key with neither a supplied nor stored value is an error
    """
    out = dict(existing)
    out.setdefault("skapp", existing.get("skapp") or {})
    changed: list[str] = []
    conflicts: list[str] = []
    for key in KEYS:
        have = out.get(key) or ""
        got = supplied.get(key)
        if key in GENERATED and key != "sksso_bootstrap_password":
            if not have:
                out[key] = gen(GENERATED[key])
                changed.append(key)
            continue
        if key == "sksso_bootstrap_password":
            if got and have and got != have:
                if update:
                    out[key] = got
                    changed.append(key)
                else:
                    conflicts.append(key)
            elif not have:
                out[key] = got or gen(GENERATED[key])
                changed.append(key)
            continue
        if got and have and got != have:
            if update:
                out[key] = got
                changed.append(key)
            else:
                conflicts.append(key)
        elif got and not have:
            out[key] = got
            changed.append(key)
        elif not have:
            out[key] = ""
    if conflicts:
        raise EstateError(
            "supplied secret(s) differ from the stored ones: " + ", ".join(conflicts),
            EXIT_DATA, "re-run with --update to replace them",
        )
    missing = [k for k in required if not out.get(k)]
    if missing:
        raise EstateError(
            "missing secret(s): " + ", ".join(missing), EXIT_DATA,
            "supply each from its *_file answer or its SK_ESTATE_* environment variable",
        )
    ordered = {k: out[k] for k in KEYS}
    ordered["skapp"] = out["skapp"]
    return ordered, changed

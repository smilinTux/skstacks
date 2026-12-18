"""`sk-estate status` (what is running and how to sign in) and `sk-estate reveal sso-admin-password`."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import EXIT_USAGE, EstateError
from . import instance as instance_mod
from . import settings as settings_mod
from .cli import Result
from .state import State
from .steps.base import Context, service_replicas

ADMIN_USER = "akadmin"
DUMP_DIR = "/var/data/sksso-prod/database-dump"
NOT_BACKED_UP = ("everything under /var/data except SSO's nightly database dump, your apps' volumes, the instance directory, "
                 "and the vault password file")


def stdout_is_tty() -> bool:  # a seam for tests
    return sys.stdout.isatty()


def collect(ctx: Context) -> dict:
    """Everything `status` shows, as the JSON keys DESIGN 4.7 names. Read only, no secret."""
    s = ctx.settings
    sso = settings_mod.sso_host(s)
    dash = settings_mod.dashboard_host(s)
    tailnet = s["profile"] == "tailnet"
    ts_on = bool(s["tailscale"]["enabled"])
    hosts = [{"name": sso, "visibility": "private" if tailnet else "public", "url": f"https://{sso}/"},
             {"name": dash, "visibility": "private-sso" if ts_on else "sso", "url": f"https://{dash}/"}]
    hosts += [{"name": a.host, "visibility": a.effective, "url": f"https://{a.host}/"} for a in ctx.apps()]
    services = [{"name": n, "replicas": f"{r}/{w}"} for n, (r, w) in sorted(service_replicas(ctx).items())]
    backups = {"offsite": False, "local": [f"SSO's nightly database dump in {DUMP_DIR}"], "not_backed_up": NOT_BACKED_UP}
    b = s.get("backup")
    if isinstance(b, dict) and b.get("enabled"):  # SE-11: opt-in
        from . import backup as backup_mod
        ok = (backup_mod.read_record(ctx.instance).get("last_success") or {}).get("finished_at")
        backups = {"configured": True, "offsite": b["target"] == "s3", "target": backup_mod.target_label(b), "last_success": ok,
                   "local": [f"SSO's nightly database dump in {DUMP_DIR}"],
                   "not_backed_up": "anything outside the instance directory and /var/data, and any database not listed in backup.databases"}
    return {
        "profile": s["profile"],
        "hosts": hosts,
        "services": services,
        "login": {"url": f"https://{sso}/", "username": ADMIN_USER, "email": s["sso"]["admin_email"],
                  "password_hint": "run `sk-estate reveal sso-admin-password` in a terminal on this machine",
                  "network": "reach it over Tailscale" if tailnet else "public"},
        "backups": backups,
    }


def summary_lines(ctx: Context) -> list[str]:
    d = collect(ctx)
    lines = ["", "What is running:"]
    lines += [f"  {h['url']}  ({h['visibility']})" for h in d["hosts"]]
    lines += [f"  {len(d['services'])} service(s)"]
    lg = d["login"]
    lines += ["How to sign in:", f"  {lg['url']} as {lg['username']} ({lg['email']}); password: {lg['password_hint']}"]
    bk = d["backups"]
    if bk.get("configured"):
        lines += ["What is backed up:", f"  the SSO database, the instance directory and /var/data, to {bk['target']} (last: {bk['last_success'] or 'never'})",
                  "What is not:", f"  {bk['not_backed_up']}"]
    else:
        lines += ["What is backed up:", f"  only {bk['local'][0]}; nothing leaves this machine",
                  "What is not:", f"  {bk['not_backed_up']}"]
    return lines


def run_status(args: argparse.Namespace) -> Result:
    from .doctor import make_context

    inst = Path(args.instance)
    settings = settings_mod.load(inst / instance_mod.SETTINGS_FILE)
    ctx = make_context(args, settings, State.load(inst))
    data = collect(ctx)
    lines = [f"profile: {data['profile']}"] + summary_lines(ctx)
    return Result("status", extra=data, lines=lines, next_action="run `sk-estate doctor` to prove the estate is closed and healthy")


def run_reveal(args: argparse.Namespace) -> Result:
    if getattr(args, "json", False):
        raise EstateError("reveal never prints a secret in --json mode", EXIT_USAGE, "run it on a terminal without --json")
    if not stdout_is_tty():
        raise EstateError("reveal prints only to a terminal, and stdout is not one", EXIT_USAGE,
                          "run it in an interactive shell on this machine, not in a pipe, a log or an agent's tool call")
    from .doctor import make_context

    inst = Path(args.instance)
    settings = settings_mod.load(inst / instance_mod.SETTINGS_FILE)
    ctx = make_context(args, settings, State.load(inst))
    password = ctx.secrets().get("sksso_bootstrap_password")
    if not password:
        raise EstateError("the vault holds no first admin password", EXIT_USAGE, "run `sk-estate init --update`")
    return Result("reveal", lines=[
        f"user:     {ADMIN_USER} ({settings['sso']['admin_email']})",
        f"password: {password}",
        "This is the password the estate was created with. If you changed it in the SSO, the new one is the real one.",
        "Clear your terminal's scrollback when you are done."])

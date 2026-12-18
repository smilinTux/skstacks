"""`sk-estate app add | list | remove | secret set` (DESIGN 4.5, 4.7).

The app file schema and the visibility rules are the framework's own
(`v1/ansible/optional/skapp/app_schema.py`, loaded by file path); nothing here copies them.
"""
from __future__ import annotations

import argparse
import getpass
import os
import re
import sys
from pathlib import Path

import yaml

from . import EXIT_DATA, EXIT_OK, EXIT_USAGE, EstateError
from . import instance as instance_mod
from . import settings as settings_mod
from .cli import Result
from .state import State
from .steps.base import ENV, Context

ENV_KEY = re.compile(r"^[A-Z_][A-Z0-9_]*$")
MAX_SECRET = 65536


def _ctx(args: argparse.Namespace) -> Context:
    from .doctor import make_context

    inst = Path(args.instance)
    return make_context(args, settings_mod.load(inst / instance_mod.SETTINGS_FILE), State.load(inst))


def run_app(args: argparse.Namespace) -> Result:
    sub = getattr(args, "app_command", None)
    if sub == "add":
        return _add(args)
    if sub == "list":
        return _list(args)
    if sub == "remove":
        return _remove(args)
    if sub == "secret" and getattr(args, "secret_command", None) == "set":
        return _secret_set(args)
    raise EstateError("usage: sk-estate app {add NAME | list | remove NAME | secret set NAME VAR}", EXIT_USAGE,
                      "run `sk-estate app --help`")


def _host_of(ctx: Context, data: dict) -> str:
    s = ctx.settings
    return ctx.schema().fqdn(data.get("hostname") or data["name"], ENV, s["hostnames"] == "flat", s["domain"], s["cluster_name"])


def _effective(ctx: Context, data: dict) -> tuple[str | None, str | None]:
    s = ctx.settings
    eff, err = ctx.schema().effective_visibility(data.get("visibility", "sso"), s["profile"] == "tailnet",
                                                 settings_mod.effective_private_client_cidrs(s))
    return eff, settings_mod.private_app_hint(s, err)


# ------------------------------------------------------------------- add ----

def _add(args: argparse.Namespace) -> Result:
    from .doctor import gwbridge_gateway
    from .up import Lock

    ctx = _ctx(args)
    kind = args.kind or "container"
    if kind not in ("container", "host"):
        raise EstateError("--kind must be container or host", EXIT_USAGE)
    if kind == "container" and not args.image:
        raise EstateError("--image is required for a container app", EXIT_USAGE,
                          "give an exact version, ideally with a digest: --image name:1.2.3@sha256:<64 hex>")
    if kind == "host" and args.image:
        raise EstateError("--image is not allowed for a host app", EXIT_USAGE)
    if not args.port:
        raise EstateError("--port is required", EXIT_USAGE, "the port the app listens on")
    try:
        port = int(args.port)
    except ValueError:
        raise EstateError("--port must be a number", EXIT_USAGE) from None
    data: dict = {"schema": 1, "name": args.name, "kind": kind}
    if kind == "container":
        data["image"] = args.image
    data["port"] = port
    data["visibility"] = args.visibility or "sso"
    if args.hostname:
        data["hostname"] = args.hostname
    if args.health:
        data["health"] = args.health
    schema = ctx.schema()
    errs = schema.validate(data, args.name)
    if not errs:
        clash = settings_mod.framework_host_clash(ctx.settings, data.get("hostname") or data["name"])
        if clash:
            errs = [f"name/hostname: would take {clash}"]
    eff, err = (None, None) if errs else _effective(ctx, data)
    if err:
        errs = [err]
    if errs:
        raise EstateError("; ".join(errs), EXIT_DATA, "fix the flags named above; nothing was written")
    dest = ctx.instance / "apps" / f"{args.name}.yml"
    with Lock(ctx.instance, exclusive=True):
        if dest.exists() and not args.force:
            raise EstateError(f"apps/{args.name}.yml already exists", EXIT_USAGE, "pass --force to replace it, or edit the file")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        with os.fdopen(fd, "w") as fh:
            fh.write("# Written by `sk-estate app add`; edit freely. `sk-estate up --execute` deploys it.\n")
            fh.write(yaml.safe_dump(data, sort_keys=False, default_flow_style=False))
        os.replace(tmp, dest)
    host = _host_of(ctx, data)
    warns = list(schema.warnings(data))
    lines = [f"wrote apps/{args.name}.yml", f"it will be served at https://{host}/ as {eff}"]
    if kind == "host":
        gw = gwbridge_gateway(ctx.runner)
        lines.append(f"make your process listen on {gw or 'the docker_gwbridge gateway address (docker network inspect docker_gwbridge)'}"
                     f" port {port}, not on 127.0.0.1: the edge cannot reach loopback")
    lines += [f"warning: {w}" for w in warns]
    nxt = "run `sk-estate up --execute` to deploy it"
    lines.append(f"next: {nxt}")
    return Result("app", EXIT_OK, next_action=nxt, lines=lines,
                  extra={"app": {"name": args.name, "file": f"apps/{args.name}.yml", "host": host, "visibility": data["visibility"],
                                 "effective": eff, "kind": kind}, "warnings": warns})


# ------------------------------------------------------------------ list ----

def _list(args: argparse.Namespace) -> Result:
    ctx = _ctx(args)
    schema = ctx.schema()
    rows, problems = [], []
    for f in sorted((ctx.instance / "apps").glob("*.yml")):
        try:
            data = yaml.safe_load(f.read_text())
        except (OSError, yaml.YAMLError):
            problems.append(f"apps/{f.name}: not valid YAML")
            continue
        errs = schema.validate(data, f.stem)
        eff, err = (None, None) if errs else _effective(ctx, data)
        if errs or err:
            problems += [f"apps/{f.name}: {e}" for e in (errs or [err])]
            continue
        host = _host_of(ctx, data)
        rows.append({"name": data["name"], "kind": data.get("kind", "container"), "visibility": data.get("visibility", "sso"),
                     "effective": eff, "host": host, "url": f"https://{host}/", "port": int(data["port"]),
                     "image": data.get("image"), "secrets": list(data.get("secrets") or [])})
    lines = [f"{r['name']:16} {r['kind']:9} {r['effective']:12} {r['url']}" for r in rows] or ["no apps"]
    lines += [f"invalid: {p}" for p in problems]
    return Result("app", EXIT_DATA if problems else EXIT_OK, lines=lines,
                  next_action="fix the app file(s) named above" if problems else None,
                  extra={"apps": rows, "problems": problems})


# ---------------------------------------------------------------- remove ----

APP_FILE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")  # a file name under apps/, never a path


def _remove(args: argparse.Namespace) -> Result:
    """Delete apps/NAME.yml and nothing else. `up --execute` already removes an app whose file is gone
    (its stack, route and DNS record, see steps.stacks.Apps); this adds no removal logic of its own."""
    from .up import Lock

    ctx = _ctx(args)
    if not APP_FILE_NAME.fullmatch(args.name or ""):
        raise EstateError(f"{args.name!r} is not an app name", EXIT_USAGE, "run `sk-estate app list` for the names")
    f = ctx.instance / "apps" / f"{args.name}.yml"
    with Lock(ctx.instance, exclusive=True):
        if not f.is_file() or f.is_symlink():
            raise EstateError(f"no app {args.name} (apps/{args.name}.yml)", EXIT_DATA,
                              "run `sk-estate app list` for the names")
        f.unlink()
    nxt = "run `sk-estate up --execute` to remove its stack, its route and its DNS record"
    lines = [f"removed apps/{args.name}.yml", "its stored secrets stay in secrets.vault.yml", f"next: {nxt}"]
    return Result("app", EXIT_OK, next_action=nxt, lines=lines,
                  extra={"app": {"name": args.name, "file": f"apps/{args.name}.yml", "removed": True}})


# ---------------------------------------------------------- secret set ----

def read_secret() -> str:
    """The value, from stdin only. On a terminal it is asked for without echo; it is never an argument."""
    if sys.stdin.isatty():
        return getpass.getpass("value (not shown): ")
    return sys.stdin.read(MAX_SECRET + 1)


def _secret_set(args: argparse.Namespace) -> Result:
    from .up import Lock

    ctx = _ctx(args)
    if not ENV_KEY.match(args.var):
        raise EstateError(f"{args.var!r} is not a variable name (A-Z, 0-9, _)", EXIT_USAGE)
    f = ctx.instance / "apps" / f"{args.name}.yml"
    if not f.is_file():
        raise EstateError(f"no app {args.name}", EXIT_DATA, "create it first: `sk-estate app add`")
    try:
        data = yaml.safe_load(f.read_text())
    except (OSError, yaml.YAMLError):
        raise EstateError(f"apps/{args.name}.yml is not valid YAML", EXIT_DATA) from None
    errs = ctx.schema().validate(data, args.name)
    if errs:
        raise EstateError("; ".join(errs), EXIT_DATA, f"fix apps/{args.name}.yml first")
    if data.get("kind", "container") != "container":
        raise EstateError("a host app has no secrets of ours: it keeps its own", EXIT_DATA)
    if args.var not in (data.get("secrets") or []):
        raise EstateError(f"apps/{args.name}.yml does not list {args.var} under secrets", EXIT_DATA,
                          f"add {args.var} to `secrets:` in apps/{args.name}.yml, then run this again")
    value = read_secret()
    if len(value) > MAX_SECRET:
        raise EstateError("the value is larger than 64 KiB", EXIT_USAGE)
    if value.endswith("\n"):
        value = value[:-1]
    if not value or "\0" in value:
        raise EstateError("the value is empty (or holds a NUL byte)", EXIT_USAGE, "pipe it in: `printf %s \"$VALUE\" | sk-estate app secret set NAME VAR`")
    ctx.redact.add_tree(value)
    path = ctx.instance / instance_mod.SECRETS_FILE
    with Lock(ctx.instance, exclusive=True):
        vault = ctx.vault()
        plain = vault.view_text(path)
        sec = yaml.safe_load(plain) or {}
        apps = sec.setdefault("skapp", {})
        slot = apps.setdefault(args.name, {}) or {}
        apps[args.name] = slot
        changed = slot.get(args.var) != value
        if changed:
            slot[args.var] = value
            header = "".join(ln + "\n" for ln in plain.splitlines() if ln.startswith("#"))
            vault.encrypt_text(instance_mod.dump_yaml(sec, header), path)
    nxt = "run `sk-estate up --execute` to give the app its new secret"
    return Result("app", EXIT_OK, next_action=nxt,
                  lines=[f"{'stored' if changed else 'unchanged'}: {args.var} for {args.name} (the value is not shown)", f"next: {nxt}"],
                  extra={"app": {"name": args.name, "secret": args.var, "changed": changed}})

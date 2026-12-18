"""sk-estate command line: argument parsing, the subcommand registry, output.

Adding a subcommand (SE-06b, SE-06c): write its module, then replace ONLY its
own line in COMMANDS below, pointing at your `add_args` and `run`. A `run`
takes the parsed args and returns a `Result`; raise EstateError for expected
failures (its `code` becomes the exit code). Everything in this file that is
not COMMANDS is shared and should not need to change.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import (APT_HINT, EXIT_FAILED, EXIT_INTERNAL, EXIT_NO_INSTANCE, EXIT_NOT_ROOT, EXIT_OK,
               EXIT_UNSUPPORTED, EXIT_USAGE, TOOL, EstateError)

DEFAULT_INSTANCE = "/srv/estate"


def geteuid() -> int:  # a seam for tests
    return os.geteuid()


@dataclass
class Result:
    command: str
    exit_code: int = EXIT_OK
    checks: list[dict] = field(default_factory=list)
    steps: list[dict] = field(default_factory=list)
    summary: dict | None = None
    needs_human: dict | None = None
    next_action: str | None = None
    extra: dict = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)  # human output

    @property
    def ok(self) -> bool:
        return self.exit_code == EXIT_OK


@dataclass
class Command:
    add_args: Callable[[argparse.ArgumentParser], None]
    run: Callable[[argparse.Namespace], Result]
    needs_instance: bool = True
    help: str = ""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # argparse exits 2; the contract says 64
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"{self.prog}: error: {message}\n")


# ------------------------------------------------------------ argument sets --

def _no_args(p: argparse.ArgumentParser) -> None:
    pass


def _init_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--answers", metavar="FILE", help="answers file (see answers.yml.example); omit to be asked")
    p.add_argument("--update", action="store_true", help="apply changed answers to an existing instance (secrets are kept)")
    p.add_argument("--framework-ref", metavar="TAG", help="released skstacks-vX.Y.Z tag to pin (default: the tag this tool runs from)")


def _preflight_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--check", action="append", metavar="ID", help="run only this check (repeatable)")


def _up_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--execute", action="store_true", help="do the work (the default is a dry run that changes nothing)")
    p.add_argument("--only", action="append", metavar="STEP", help="run only this step (repeatable)")
    p.add_argument("--from", dest="from_step", metavar="STEP", help="run this step and every step after it")
    p.add_argument("--console", action="store_true",
                   help="you are at the machine's console, not in an SSH session (lets the firewall step apply ssh.tailnet_only)")


def _doctor_args(p: argparse.ArgumentParser) -> None:  # SE-06c
    p.add_argument("--check", action="append", metavar="ID", help="run only this check (repeatable)")
    p.add_argument("--no-outside", action="store_true",
                   help="do not ask Cloudflare or this estate's public names (checks from inside only)")
    p.add_argument("--ban-public-address", action="store_true",
                   help="direct profile: let shield.ban_enforced ban this machine's own public address for a few minutes")


def _common(p: argparse.ArgumentParser, nested: bool = False) -> None:
    """--instance and --json. On a nested subparser (`app list`) they are accepted
    in that position too and only override the parent's value when given."""
    p.add_argument("--instance", metavar="DIR",
                   default=argparse.SUPPRESS if nested else os.environ.get("SK_ESTATE_INSTANCE", DEFAULT_INSTANCE))
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS if nested else False,
                   help="print one JSON object on stdout")


def _app_args(p: argparse.ArgumentParser) -> None:  # SE-06c
    sub = p.add_subparsers(dest="app_command", metavar="{add,list,remove,secret}", parser_class=_Parser)
    add = sub.add_parser("add", help="write apps/NAME.yml")
    _common(add, True)
    add.add_argument("name")
    for flag in ("--kind", "--image", "--port", "--visibility", "--health", "--hostname"):
        add.add_argument(flag)
    add.add_argument("--force", action="store_true")
    _common(sub.add_parser("list", help="list apps"), True)
    rm = sub.add_parser("remove", help="delete apps/NAME.yml (`up --execute` then removes the app)")
    _common(rm, True)
    rm.add_argument("name")
    rm.add_argument("--purge-secrets", action="store_true",
                    help="also delete the app's stored secrets from secrets.vault.yml")
    sec = sub.add_parser("secret", help="app secrets")
    _common(sec, True)
    sec_sub = sec.add_subparsers(dest="secret_command", parser_class=_Parser)
    setp = sec_sub.add_parser("set", help="set a secret from stdin")
    _common(setp, True)
    setp.add_argument("name")
    setp.add_argument("var")


def _down_args(p: argparse.ArgumentParser) -> None:  # SE-06c
    p.add_argument("--execute", action="store_true", help="do it (the default is a dry run that changes nothing)")
    p.add_argument("--teardown-cloudflare", action="store_true",
                   help="also delete the tunnel and the DNS records the kit created")


def _backup_args(p: argparse.ArgumentParser) -> None:  # SE-11
    from . import backup
    backup.add_args(p)


def _reveal_args(p: argparse.ArgumentParser) -> None:  # SE-06c
    p.add_argument("what", choices=["sso-admin-password"])


# ----------------------------------------------------------------- runners --

def _run_up(args: argparse.Namespace) -> Result:
    from . import up
    return up.run_up(args)


def _run_doctor(args: argparse.Namespace) -> Result:
    from . import doctor
    return doctor.run_doctor(args)


def _run_status(args: argparse.Namespace) -> Result:
    from . import status
    return status.run_status(args)


def _run_app(args: argparse.Namespace) -> Result:
    from . import apps_cmd
    return apps_cmd.run_app(args)


def _run_down(args: argparse.Namespace) -> Result:
    from . import down
    return down.run_down(args)


def _run_backup(args: argparse.Namespace) -> Result:
    from . import backup
    return backup.run_backup(args)


def _run_reveal(args: argparse.Namespace) -> Result:
    from . import status
    return status.run_reveal(args)


def _run_init(args: argparse.Namespace) -> Result:
    _require_init_prereqs()
    if args.update and (Path(args.instance) / "estate.yml").is_file():
        from .up import Lock  # `init --update` rewrites the vaults: not while `up` runs
        with Lock(Path(args.instance), exclusive=True):
            return _run_init_locked(args)
    return _run_init_locked(args)


def _run_init_locked(args: argparse.Namespace) -> Result:
    from . import answers as answers_mod
    from . import framework, instance

    ans = answers_mod.load(Path(args.answers)) if args.answers else answers_mod.prompt()
    ref = args.framework_ref or framework.running_tag()
    if args.framework_ref and not framework.TAG_RE.match(args.framework_ref):
        raise EstateError(f"--framework-ref {args.framework_ref!r} is not a skstacks-vX.Y.Z tag", EXIT_USAGE)
    report = instance.init_instance(Path(args.instance), ans, ref, update=args.update)
    lines = [f"{'changed' if s['changed'] else 'ok     '} {s['id']}: {s['detail']}" for s in report.steps]
    lines.append(f"instance ready at {args.instance}")
    return Result("init", steps=report.steps, next_action="run `sk-estate preflight`", lines=lines)


def _run_preflight(args: argparse.Namespace) -> Result:
    from . import preflight, settings, vault

    inst = Path(args.instance)
    s = settings.load(inst / "estate.yml")

    def load_secrets() -> dict:
        v = vault.Vault(Path(s["vault_password_file"]), vault.find_binary(inst))
        return v.load_yaml(inst / "secrets.vault.yml")

    ctx = preflight.Context(settings=s, host=preflight.HostFacts(), load_secrets=load_secrets,
                            cf_factory=preflight.CloudflareRO, load_apps=lambda: preflight.load_apps_dir(inst))
    results = preflight.run_checks(ctx, args.check)
    summary = preflight.summarize(results)
    failed = [r for r in results if r.status == preflight.FAIL]
    lines = [f"[{r.status:4}] {r.id}: {r.title}" + (f" ({r.detail})" if r.detail else "") for r in results]
    lines.append("summary: " + ", ".join(f"{k} {v}" for k, v in summary.items()))
    for r in failed:
        if r.next_action:
            lines.append(f"fix {r.id}: {r.next_action}")
    return Result("preflight", EXIT_FAILED if failed else EXIT_OK, checks=[r.as_dict() for r in results],
                  summary=summary, next_action=failed[0].next_action if failed else None, lines=lines)


# The registry. SE-06b and SE-06c each replaced only their own lines.
COMMANDS: dict[str, Command] = {
    "init": Command(_init_args, _run_init, needs_instance=False, help="create the instance directory"),
    "preflight": Command(_preflight_args, _run_preflight, help="read-only checks of this host and Cloudflare"),
    "up": Command(_up_args, _run_up, help="build the estate, step by step (dry run unless --execute)"),
    "doctor": Command(_doctor_args, _run_doctor, help="prove the estate is closed and healthy"),
    "status": Command(_no_args, _run_status, help="show what runs, how to sign in and what is backed up"),
    "app": Command(_app_args, _run_app, help="add, list and remove apps, set an app secret"),
    "down": Command(_down_args, _run_down, help="stop the estate's stacks and keep the data (dry run unless --execute)"),
    "backup": Command(_backup_args, _run_backup, help="opt-in backups to a restic repository, and the restore check"),
    "reveal": Command(_reveal_args, _run_reveal, help="show the first admin password on a terminal"),
}


# -------------------------------------------------------------- plumbing ----

def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog=TOOL, description="SKStacks Starter Estate tool")
    sub = p.add_subparsers(dest="command", metavar="COMMAND", parser_class=_Parser)
    for name, cmd in COMMANDS.items():
        sp = sub.add_parser(name, help=cmd.help)
        _common(sp)
        cmd.add_args(sp)
    return p


def _require_runtime() -> None:
    if sys.version_info < (3, 12):
        raise EstateError("python 3.12 or later is required", EXIT_UNSUPPORTED, APT_HINT)
    try:
        import yaml  # noqa: F401
    except ImportError:
        raise EstateError("PyYAML is not installed", EXIT_UNSUPPORTED, APT_HINT) from None


def _require_init_prereqs() -> None:
    import importlib.util
    import shutil

    missing = []
    if not shutil.which("git"):
        missing.append("git")
    if importlib.util.find_spec("venv") is None or importlib.util.find_spec("ensurepip") is None:
        missing.append("python3-venv")
    if missing:
        raise EstateError("missing: " + ", ".join(missing), EXIT_UNSUPPORTED, APT_HINT)


def _version() -> str:
    try:
        from .framework import framework_version
        return framework_version()
    except Exception:
        return "unknown"


def emit(res: Result, args: argparse.Namespace, error: str | None = None) -> None:
    if getattr(args, "json", False):
        obj = {"tool": TOOL, "version": _version(), "command": res.command, "instance": str(args.instance),
               "ok": res.ok, "exit_code": res.exit_code,
               "summary": res.summary or {"pass": 0, "warn": 0, "fail": 0, "skip": 0},
               "checks": res.checks, "steps": res.steps, "needs_human": res.needs_human,
               "next_action": res.next_action}
        obj.update(res.extra)
        if error:
            obj["error"] = error
        sys.stdout.write(json.dumps(obj, indent=2) + "\n")
        return
    for line in res.lines:
        print(line)
    if error:
        print(f"error: {error}", file=sys.stderr)
        if res.next_action:
            print(f"next: {res.next_action}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE
    if not args.command:
        parser.print_usage(sys.stderr)
        return EXIT_USAGE
    cmd = COMMANDS[args.command]
    try:
        if geteuid() != 0:
            raise EstateError("sk-estate must run as root (the instance and the vault password file are root only)",
                              EXIT_NOT_ROOT, "re-run with sudo")
        _require_runtime()
        if cmd.needs_instance and not (Path(args.instance) / "estate.yml").is_file():
            raise EstateError(f"no instance at {args.instance}", EXIT_NO_INSTANCE,
                              f"run `sk-estate init --instance {args.instance}`")
        res = cmd.run(args)
        emit(res, args)
        return res.exit_code
    except EstateError as exc:
        emit(Result(args.command, exc.code, next_action=exc.next_action), args, error=str(exc))
        return exc.code
    except Exception as exc:  # last resort: never a traceback with data in it
        emit(Result(args.command, EXIT_INTERNAL), args, error=f"internal error: {type(exc).__name__}")
        return EXIT_INTERNAL

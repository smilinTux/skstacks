"""`sk-estate up`: build the estate step by step, verify each step, resume after a kill (DESIGN 4.7, D10).

A dry run (the default) reads the host and renders into the run directory to show what would
change; `--execute` does it. The tool runs `ansible-playbook` itself under a lock on the
instance and never calls `skstacks-deploy`. Progress is `.sk-estate/state.json`: a step is
skipped when it is done, its fingerprint is unchanged and its verification still passes.
"""
from __future__ import annotations

import argparse
import fcntl
import os
from datetime import datetime, timezone
from pathlib import Path

from . import (EXIT_FAILED, EXIT_INTERNAL, EXIT_OK, EXIT_TRY_LATER, EXIT_USAGE, EstateError)
from . import instance as instance_mod
from . import settings as settings_mod
from .cli import Result
from .state import LOCK_REL, State
from .steps import build_steps
from .steps.base import Context, NeedsHuman, Redactor, Runner, Step, check_roles_present, utc_now


class Lock:
    """`fcntl.flock` on `.sk-estate/lock`. An executing run holds it exclusively, a dry run shares it."""

    def __init__(self, instance: Path, exclusive: bool):
        self.path = Path(instance) / LOCK_REL
        self.exclusive = exclusive
        self.fd: int | None = None

    def __enter__(self) -> "Lock":
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if self.exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            try:
                holder = os.pread(fd, 64, 0).decode(errors="replace").strip()
            except OSError:
                holder = ""
            os.close(fd)
            raise EstateError(
                "another sk-estate run holds the lock on this instance" + (f" ({holder})" if holder else ""),
                EXIT_TRY_LATER, "wait for it to finish, then run the command again") from None
        if self.exclusive:
            os.ftruncate(fd, 0)
            os.pwrite(fd, f"pid {os.getpid()}".encode(), 0)
        self.fd = fd
        return self

    def __exit__(self, *exc) -> None:
        if self.fd is not None:
            os.close(self.fd)  # closing releases the flock, also when the process is killed
            self.fd = None


def select(step_ids: tuple[str, ...], only: list[str] | None, from_step: str | None) -> set[str]:
    bad = [i for i in (only or []) + ([from_step] if from_step else []) if i not in step_ids]
    if bad:
        raise EstateError(f"unknown step id(s): {', '.join(bad)}", EXIT_USAGE, "valid ids: " + ", ".join(step_ids))
    if only and from_step:
        raise EstateError("--only and --from cannot be combined", EXIT_USAGE, "use one of them")
    if only:
        return set(only)
    if from_step:
        return set(step_ids[step_ids.index(from_step):])
    return set(step_ids)


SECURITY_STEPS = ("firewall", "edge", "shield", "gate", "gate.admin", "edge.final")


def check_security_order(steps: list[Step], chosen: set[str], ctx: Context, state: State) -> None:
    """A selected step may not run ahead of a security step that is neither selected nor done."""
    ids = [s.id for s in steps]
    for sid in sorted(chosen, key=ids.index):
        for sec in SECURITY_STEPS:
            step = steps[ids.index(sec)]
            if ids.index(sec) < ids.index(sid) and sec not in chosen and step.enabled(ctx) is None and not state.is_done(sec):
                raise EstateError(
                    f"cannot run {sid} before {sec}: {sec} has not completed on this estate",
                    EXIT_USAGE, f"run `sk-estate up --execute --from {sec}` (or select {sec} too); security steps are not skipped")


def make_context(args: argparse.Namespace, settings: dict, state: State, execute: bool, label: str | None = None) -> Context:
    """The real context: real subprocess runner, real host. Tests replace this function."""
    inst = Path(args.instance)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = inst / instance_mod.STATE_DIR / "runs" / f"{stamp}-{label or ('up' if execute else 'plan')}"
    run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    redact = Redactor()
    return Context(instance=inst, settings=settings, state=state, runner=Runner(redact, run_dir / "commands.log"),
                   redact=redact, run_dir=run_dir, execute=execute, console=bool(getattr(args, "console", False)))


def _framework_commit(ctx: Context) -> str:
    p = ctx.runner.run(["git", "-C", str(ctx.framework), "rev-parse", "HEAD"], timeout=20)
    return p.out.strip() if p.ok and p.out.strip() else "unknown"


def _row(step: Step, status: str, detail: str, changed: bool = False, verified: bool = False,
         next_action: str | None = None) -> dict:
    return {"id": step.id, "status": status, "changed": changed, "verified": verified,
            "detail": detail, "next_action": next_action}


def _default_next(step: Step) -> str:
    return f"fix the cause above, then run `sk-estate up --execute --from {step.id}` (it resumes here)"


def _run_step(step: Step, ctx: Context, state: State) -> dict:
    """Run, preview or skip one step. Raises EstateError or NeedsHuman; never returns a failure."""
    fp = step.fingerprint(ctx)
    if not step.always and state.is_current(step.id, fp):
        with ctx.impatient():
            v = step.verify(ctx)
        if v.ok:
            return _row(step, "skipped", "already done, nothing changed" + (f" ({v.detail})" if v.detail else ""), verified=True)
        # The step is done in the state but no longer holds: say why, so a repair is never silent
        # (a hand-edited firewall table that is simply reloaded would otherwise leave no trace).
        ctx.warn(f"{step.id}: it was done before but no longer holds ({v.detail}); "
                 + ("it is applied again" if ctx.execute else "an --execute run applies it again"))
    if not ctx.execute:
        pv = step.preview(ctx)
        return _row(step, "planned" if pv.changes else "skipped", pv.detail)
    state.started(step.id)
    state.save(ctx.now())
    out = step.apply(ctx)
    v = step.verify(ctx)
    if not v.ok:
        raise EstateError(f"{step.id} did not verify: {v.detail}", EXIT_FAILED, v.next_action or _default_next(step))
    state.mark_done(step.id, fp, ctx.now())
    state.pending_human = None
    state.save(ctx.now())
    return _row(step, "changed" if out.changed else "done", out.detail or v.detail, out.changed, True)


def run_steps(ctx: Context, state: State, steps: list[Step], chosen: set[str]) -> tuple[list[dict], int, dict | None, str | None]:
    rows: list[dict] = []
    code, human, nxt = EXIT_OK, None, None
    for step in steps:
        if step.id not in chosen:
            rows.append(_row(step, "skipped", "not selected (--only or --from)"))
            continue
        reason = step.enabled(ctx)
        if reason:
            rows.append(_row(step, "skipped", reason))
            continue
        if code != EXIT_OK:
            rows.append(_row(step, "pending", "waiting for the step above"))
            continue
        mark = len(ctx.warnings)
        try:
            rows.append(_run_step(step, ctx, state))
            if len(ctx.warnings) > mark:
                rows[-1]["detail"] += "; WARNING: " + " | ".join(ctx.warnings[mark:])
        except NeedsHuman as exc:
            msg = ctx.redact(str(exc))
            rows.append(_row(step, "pending", msg, next_action=exc.next_action))
            code, nxt = EXIT_TRY_LATER, exc.next_action
            human = {"kind": exc.kind, "url": exc.url}
            if ctx.execute:
                state.pending_human = human
                state.save(ctx.now())
        except EstateError as exc:
            msg = ctx.redact(str(exc))
            nxt = exc.next_action or _default_next(step)
            rows.append(_row(step, "failed", msg, next_action=nxt))
            code = exc.code if exc.code != EXIT_OK else EXIT_FAILED
            if ctx.execute:
                state.mark_failed(step.id, msg)
                state.save(ctx.now())
        except Exception as exc:  # a bug in a step: type only, a message can quote decrypted text
            msg = f"internal error in {step.id}: {type(exc).__name__}"
            nxt = "report this as a sk-estate bug with the run directory's commands.log"
            rows.append(_row(step, "failed", msg, next_action=nxt))
            code = EXIT_INTERNAL
            if ctx.execute:
                state.mark_failed(step.id, msg)
                state.save(ctx.now())
    return rows, code, human, nxt


def summarize(rows: list[dict]) -> dict:
    n = lambda *st: sum(1 for r in rows if r["status"] in st)  # noqa: E731
    return {"pass": n("done", "changed"), "warn": 0, "fail": n("failed"), "skip": n("skipped", "planned", "pending")}


def run_up(args: argparse.Namespace) -> Result:
    inst = Path(args.instance)
    execute = bool(getattr(args, "execute", False))
    steps = build_steps()
    chosen = select(tuple(s.id for s in steps), getattr(args, "only", None), getattr(args, "from_step", None))
    settings = settings_mod.load(inst / instance_mod.SETTINGS_FILE)
    with Lock(inst, exclusive=execute) as lock:
        state = State.load(inst)
        ctx = make_context(args, settings, state, execute)
        ctx.secrets()  # arms the redactor before any command runs, and fails early on a wrong vault password
        ctx.crowdsec_on()  # an unreadable edge or vault stops the run here, before anything is deployed
        ctx.apps()     # a bad app file or an unenforceable visibility is exit 65 before the host is touched
        check_roles_present(ctx, [pb for s in steps if s.id in chosen and s.enabled(ctx) is None for pb in s.playbooks])
        check_security_order(steps, chosen, ctx, state)
        state.set_framework_commit(_framework_commit(ctx))
        if execute and hasattr(ctx.runner, "lock_fd"):
            ctx.runner.lock_fd = lock.fd  # children inherit the lock: it outlives a killed parent while they run
        rows, code, human, nxt = run_steps(ctx, state, steps, chosen)
        if execute:
            state.save(ctx.now())
    changes = sum(1 for r in rows if r["changed"])
    mode = "execute" if execute else "dry run"
    lines = [f"sk-estate up ({mode}) on {inst}"]
    for r in rows:
        lines.append(f"[{r['status']:7}] {r['id']}: {r['detail']}")
        if r["status"] in ("failed", "pending") and r["next_action"]:
            lines.append(f"          next: {r['next_action']}")
    if code == EXIT_OK:
        if execute:
            lines.append("no changes: the estate already matched" if changes == 0 else f"{changes} step(s) changed the host")
            nxt = nxt or "run `sk-estate doctor` to prove the estate is closed and healthy"
        else:
            todo = [r["id"] for r in rows if r["status"] == "planned"]
            lines.append("dry run: nothing was changed. " + (f"{len(todo)} step(s) would run." if todo else "Nothing to do."))
            nxt = "run `sk-estate up --execute` to apply this plan" if todo else None
    lines += [f"warning: {w}" for w in ctx.warnings]
    lines.append(f"run directory: {ctx.run_dir}")
    return Result("up", code, steps=rows, summary=summarize(rows), needs_human=human, next_action=nxt,
                  extra={"execute": execute, "changes": changes, "run_dir": str(ctx.run_dir), "warnings": list(ctx.warnings)}, lines=lines)

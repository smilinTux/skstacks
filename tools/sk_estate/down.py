"""`sk-estate down`: stop the estate's stacks and keep everything else (DESIGN 4.7).

Removed: the app stacks, the door, the gate, the shield and the edge (in that order), with their
stack-scoped Swarm secrets (`up` makes them again from the vault). Kept: `/var/data`, Docker and the Swarm, Tailscale, the host firewall, the instance directory and
the vault. Cloudflare's tunnel and DNS records stay unless `--teardown-cloudflare` is given (skdoor's
own `skdoor_state=absent` run, which only deletes what the kit created). A dry run (the default) lists
what would happen. `sk-estate up --execute` brings the estate back from the kept data.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

from . import EXIT_FAILED, EXIT_OK, EstateError
from . import instance as instance_mod
from . import preflight as preflight_mod
from . import settings as settings_mod
from .cli import Result
from .state import State
from .steps.base import (Context, Verdict, play_changed, playbook_failure, role_playbook, run_playbook, service_replicas,
                         wait_until)

CORE_STACKS = (("door", "skdoor-prod"), ("gate", "sksso-prod"), ("shield", "sksec-prod"), ("edge", "skfence-prod"))
RESET_STEPS = ("edge", "shield", "gate", "gate.admin", "edge.final", "door", "apps", "verify")
# Overlay networks a role creates with `docker network create` OUTSIDE its stack file, so `docker stack rm`
# leaves them behind. Only the role-owned ones (`<role>-<env>`) are listed. The shared `cloud-*` networks
# (cloud-edge, cloud-public, cloud-socket-proxy, cloud-door) are never removed: the framework's own rule
# (sksso deploy.j2 network-safety block, shared/tasks/create_networks.yml) is that a shared cloud-* network is
# never deleted, other stacks join cloud-public, and `up` reuses them as they are.
STACK_NETWORKS = {
    "sksso-prod": ("sksso-prod",),
    "sksec-prod": ("sksec-prod",),
}
EDGE_STACK = "skfence-prod"
KEPT = ("kept: /var/data, Docker and the Swarm, Tailscale, the host firewall, the instance and its vault "
        "(the Swarm secrets of the removed stacks go with them; `up` makes them again from the vault)")


def _row(sid: str, status: str, detail: str, changed: bool = False, next_action: str | None = None) -> dict:
    return {"id": sid, "status": status, "changed": changed, "verified": status in ("done", "skipped"),
            "detail": detail, "next_action": next_action}


def deployed_stacks(ctx: Context) -> set[str]:
    p = ctx.runner.run(["docker", "stack", "ls", "--format", "{{.Name}}"], timeout=60)
    if not p.ok:  # an empty set would read as "nothing deployed" and leave live stacks running
        raise EstateError(f"docker stack ls failed: {ctx.redact((p.err or p.out).strip()[:160])}", EXIT_FAILED,
                          "check `docker info` (is the Swarm up?), then run `sk-estate down --execute` again")
    return {ln.strip() for ln in p.out.splitlines() if ln.strip()}


def remove_stack(ctx: Context, stack: str) -> None:
    p = ctx.runner.run(["docker", "stack", "rm", stack], timeout=120)
    if not p.ok:
        raise EstateError(f"docker stack rm {stack} failed: {ctx.redact(p.err.strip()[:160])}", EXIT_FAILED,
                          "check `docker info`, then run `sk-estate down --execute` again")
    gone = wait_until(ctx, lambda: Verdict(not any(n.startswith(stack + "_") for n in service_replicas(ctx))), 120, 3)
    if not gone.ok:
        raise EstateError(f"the services of {stack} are still running after two minutes", EXIT_FAILED,
                          f"read `docker service ps {stack}`, then run `sk-estate down --execute` again")
    # The services are gone before their containers stop; a host-mode container keeps its ports until it does.
    ps_failed: dict = {}
    stopped = wait_until(ctx, lambda: _no_containers(ctx, stack, ps_failed), 120, 3)
    if not stopped.ok:
        if ps_failed.get("err") is not None:
            raise EstateError(f"could not confirm the containers of {stack} stopped: docker ps failed: {ps_failed['err']}", EXIT_FAILED,
                              "check `docker info`, then run `sk-estate down --execute` again")
        raise EstateError(f"the containers of {stack} are still running after two minutes", EXIT_FAILED,
                          f"read `docker ps --filter name={stack}_`, then run `sk-estate down --execute` again")


def _no_containers(ctx: Context, stack: str, failed: dict) -> Verdict:
    p = ctx.runner.run(["docker", "ps", "-q", "--filter", f"name={stack}_"], timeout=60)
    failed["err"] = None if p.ok else ctx.redact((p.err or p.out).strip()[:160])  # the last answer decides the wording
    return Verdict(p.ok and not p.out.strip())  # a failed `docker ps` is unknown, not "none"


def _missing(p) -> bool:
    return "no such network" in (p.err + p.out).lower() or "not found" in (p.err + p.out).lower()


def remove_networks(ctx: Context, stack: str) -> list[dict]:
    """Remove the role-owned networks of a stack that is already gone (never `-f`). The swarm load-balancer
    endpoint can outlive the last task for a moment, so an "active endpoints" refusal is retried for 30 s.
    A network that does not exist is fine. Returns one row per network that was removed or needs attention."""
    rows: list[dict] = []
    for net in STACK_NETWORKS.get(stack, ()):
        sid = f"network.{net}"
        last: dict = {}

        def attempt() -> Verdict:
            r = ctx.runner.run(["docker", "network", "rm", net], timeout=60)
            last["r"] = r
            if r.ok or _missing(r):
                return Verdict(True)
            text = (r.err + r.out).lower()
            if "active endpoints" in text or "in use" in text:
                return Verdict(False)  # retry
            last["fatal"] = True
            return Verdict(True)  # another error: stop retrying and report it

        v = wait_until(ctx, attempt, 30, 3)
        r = last["r"]
        if v.ok and r.ok:
            rows.append(_row(sid, "done", f"removed network {net} (it outlives its stack)", True))
        elif v.ok and not last.get("fatal"):
            continue  # no such network: nothing to do
        elif last.get("fatal"):
            rows.append(_row(sid, "warn", f"could not remove network {net}: {ctx.redact((r.err or r.out).strip()[:160])}",
                             next_action=f"run `docker network rm {net}` once nothing uses it"))
        else:
            ins = ctx.runner.run(["docker", "network", "inspect", net, "--format", "{{len .Containers}}"], timeout=60)
            who = f" by {ins.out.strip()} container(s)" if ins.ok and ins.out.strip() not in ("", "0") else ""
            err = ctx.redact((r.err or r.out).strip()[:160])
            rows.append(_row(sid, "warn", f"network {net} is still in use{who}, so it was left in place ({err})",
                             next_action=f"stop what uses it (`docker network inspect {net}`), then `docker network rm {net}`; "
                                         "until then `sk-estate up` can fail at the edge step"))
    return rows


def wait_for_ports(ctx: Context) -> None:
    """Traefik publishes its ports in host mode: they stay held until its container is gone. An `up` straight
    after `down` fails preflight `ports.free` otherwise. Same check and same port list as preflight."""
    in_use = ctx.port_in_use or preflight_mod.HostFacts().port_in_use
    freed = wait_until(ctx, lambda: Verdict(not preflight_mod.busy_ports(in_use)), 120, 3)
    if not freed.ok:
        busy = ", ".join(map(str, preflight_mod.busy_ports(in_use)))
        raise EstateError(f"port(s) {busy} are still in use two minutes after the edge was removed", EXIT_FAILED,
                          "find the holder with `ss -ltnp`, stop it, then run `sk-estate down --execute` and `sk-estate up --execute`")


def run_down(args: argparse.Namespace) -> Result:
    from . import up as up_mod

    inst = Path(args.instance)
    execute = bool(getattr(args, "execute", False))
    teardown = bool(getattr(args, "teardown_cloudflare", False))
    settings = settings_mod.load(inst / instance_mod.SETTINGS_FILE)
    rows: list[dict] = []
    code, nxt = EXIT_OK, None
    with up_mod.Lock(inst, exclusive=execute):
        state = State.load(inst)
        ctx = up_mod.make_context(args, settings, state, execute, label="down")
        ctx.secrets()  # arms the redactor before any command runs
        todo: list = []
        try:
            present = deployed_stacks(ctx)  # raises when docker cannot answer: live stacks must never read as absent
            app_stacks = sorted(s for s in present if re.match(r"^skapp-[a-z][a-z0-9-]*-prod$", s))
            todo = [(f"app.{s[len('skapp-'):-len('-prod')]}", s) for s in app_stacks] + [(i, s) for i, s in CORE_STACKS if s in present]
            if teardown:
                if not execute:
                    rows.append(_row("cloudflare", "planned", "would delete the tunnel and DNS records this estate created (skdoor teardown)"))
                else:
                    proc = run_playbook(ctx, "down-cloudflare", role_playbook("skdoor"), ["skdoor_state=absent"])
                    if proc.rc != 0:
                        raise playbook_failure(ctx, "down-cloudflare", proc, "the Cloudflare teardown")
                    rows.append(_row("cloudflare", "done", "the tunnel and DNS records the kit created are removed", play_changed(proc.out)))
            present = deployed_stacks(ctx) if execute and teardown else present
            edge_removed = False
            for sid, stack in todo:
                if stack not in present:
                    rows.append(_row(sid, "skipped", f"{stack} is already gone"))
                elif not execute:
                    rows.append(_row(sid, "planned", f"would remove stack {stack}"))
                else:
                    remove_stack(ctx, stack)
                    rows.append(_row(sid, "done", f"removed stack {stack}", True))
                    rows += remove_networks(ctx, stack)
                    edge_removed = edge_removed or stack == EDGE_STACK
            if execute:
                for stack in STACK_NETWORKS:  # a network an earlier `down` left behind: its stack is provably gone
                    if stack not in present:
                        rows += remove_networks(ctx, stack)
            if not todo:
                rows.append(_row("stacks", "skipped", "no estate stack is deployed"))
            if execute:
                for sid in RESET_STEPS:
                    state.data["steps"].pop(sid, None)  # `up --execute` redoes them from the kept data
                state.save(ctx.now())
            if edge_removed:
                wait_for_ports(ctx)  # after the state reset: a timeout must not leave stale step state
        except EstateError as exc:
            code, nxt = exc.code, exc.next_action
            rows.append(_row("down", "failed", ctx.redact(str(exc)), next_action=exc.next_action))
    lines = [f"sk-estate down ({'execute' if execute else 'dry run'}) on {inst}"]
    lines += [f"[{r['status']:7}] {r['id']}: {r['detail']}" for r in rows]
    lines.append(KEPT)
    if not teardown:
        lines.append("Cloudflare: the tunnel and DNS records stay (the site is down until `up`); add --teardown-cloudflare to delete them")
    if code == EXIT_OK:
        nxt = "run `sk-estate up --execute` to bring the estate back" if execute else "run `sk-estate down --execute` to apply this plan"
    n = lambda *st: sum(1 for r in rows if r["status"] in st)  # noqa: E731
    return Result("down", code, steps=rows, summary={"pass": n("done"), "warn": n("warn"), "fail": n("failed"), "skip": n("skipped", "planned")},
                  next_action=nxt, lines=lines, extra={"execute": execute})

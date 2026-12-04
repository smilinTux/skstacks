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
# Overlay networks the roles create with `docker network create` OUTSIDE their stack file, so `docker stack rm`
# leaves them behind. Keyed by the stack whose removal frees them. sksso, sksec and skdoor each own one; the
# edge also creates the three shared defaults (skfence_prod_networks). skapp, sktailnet and skhostfw create none.
STACK_NETWORKS = {
    "skdoor-prod": ("cloud-door-prod",),
    "sksso-prod": ("sksso-prod",),
    "sksec-prod": ("sksec-prod",),
    "skfence-prod": ("cloud-edge-prod", "cloud-public-prod", "cloud-socket-proxy-prod"),
}
EDGE_STACK = "skfence-prod"
KEPT = ("kept: /var/data, Docker and the Swarm, Tailscale, the host firewall, the instance and its vault "
        "(the Swarm secrets of the removed stacks go with them; `up` makes them again from the vault)")


def _row(sid: str, status: str, detail: str, changed: bool = False, next_action: str | None = None) -> dict:
    return {"id": sid, "status": status, "changed": changed, "verified": status in ("done", "skipped"),
            "detail": detail, "next_action": next_action}


def deployed_stacks(ctx: Context) -> set[str]:
    p = ctx.runner.run(["docker", "stack", "ls", "--format", "{{.Name}}"], timeout=60)
    return {ln.strip() for ln in p.out.splitlines() if ln.strip()} if p.ok else set()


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
    stopped = wait_until(ctx, lambda: Verdict(not ctx.runner.run(["docker", "ps", "-q", "--filter", f"name={stack}_"], timeout=60).out.strip()), 120, 3)
    if not stopped.ok:
        raise EstateError(f"the containers of {stack} are still running after two minutes", EXIT_FAILED,
                          f"read `docker ps --filter name={stack}_`, then run `sk-estate down --execute` again")


def remove_networks(ctx: Context, stack: str) -> list[dict]:
    """Remove the standalone networks of a stack that is already gone. Returns one row per network that
    needs attention (still in use, or docker refused); a network that does not exist is fine."""
    rows: list[dict] = []
    for net in STACK_NETWORKS.get(stack, ()):
        sid = f"network.{net}"
        p = ctx.runner.run(["docker", "network", "inspect", net, "--format", "{{len .Containers}}"], timeout=60)
        if not p.ok:
            if "no such network" not in (p.err + p.out).lower():
                rows.append(_row(sid, "warn", f"could not inspect network {net}: {ctx.redact((p.err or p.out).strip()[:160])}",
                                 next_action=f"run `docker network inspect {net}`; `docker network rm {net}` once nothing uses it"))
            continue
        attached = p.out.strip()
        if attached not in ("", "0"):
            rows.append(_row(sid, "warn", f"network {net} is still in use by {attached} container(s), so it was left in place",
                             next_action=f"stop what uses it (`docker network inspect {net}`), then `docker network rm {net}`; "
                                         "until then `sk-estate up` can fail at the edge step"))
            continue
        r = ctx.runner.run(["docker", "network", "rm", net], timeout=60)
        if r.ok:
            rows.append(_row(sid, "done", f"removed network {net} (it outlives its stack)", True))
        elif "no such network" not in (r.err + r.out).lower():
            rows.append(_row(sid, "warn", f"could not remove network {net}: {ctx.redact((r.err or r.out).strip()[:160])}",
                             next_action=f"run `docker network rm {net}` once nothing uses it"))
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
        present = deployed_stacks(ctx)
        app_stacks = sorted(s for s in present if re.match(r"^skapp-[a-z][a-z0-9-]*-prod$", s))
        todo = [(f"app.{s[len('skapp-'):-len('-prod')]}", s) for s in app_stacks] + [(i, s) for i, s in CORE_STACKS if s in present]
        try:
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
            if edge_removed:
                wait_for_ports(ctx)
            if not todo:
                rows.append(_row("stacks", "skipped", "no estate stack is deployed"))
            if execute:
                for sid in RESET_STEPS:
                    state.data["steps"].pop(sid, None)  # `up --execute` redoes them from the kept data
                state.save(ctx.now())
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

"""The stack steps: tailnet, firewall, edge, shield, gate, gate.admin, edge.final, door, apps."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
from datetime import datetime
from urllib.parse import urlsplit
from pathlib import Path

import yaml

from .. import EXIT_FAILED, EstateError
from .. import instance as instance_mod
from .. import settings as settings_mod
from ..authentik import admin_script, outpost_script
from .base import (AppInfo, Context, NeedsHuman, Outcome, Preview, Step, Verdict, curl_status, play_changed,
                   read_probe, render_roles, role_playbook, role_text, run_playbook, playbook_failure,
                   service_replicas, services_up, wait_until, write_role_vault)
from .host import vault_diff

FACTS_FILE = "/var/lib/sktailnet/facts.json"
FIREWALL_FACT = "firewall_table"   # state fact: sha256 of the rule file and of the live table, and the nft version
FIREWALL_APPLIED = "firewall_applied"  # ctx.cache: this run applied the firewall role
LOGIN_RE = re.compile(r"SKTAILNET_NEEDS_LOGIN url=(\S+)")
ADMIN_USER = "akadmin"
SKADMIN_DEFAULT = "skadmin"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _fail(message: str, next_action: str) -> EstateError:
    return EstateError(message, EXIT_FAILED, next_action)


class RoleStep(Step):
    """A step that renders one role's vault, runs its playbook and verifies the result."""
    role = ""
    crowdsec: bool | None = None   # skfence only: the CrowdSec flag this step deploys with (None: what the estate has now)
    fp_crowdsec: bool | None = None  # ... and the flag its fingerprint is computed with (stable across the first install)

    def __init__(self) -> None:
        self.playbooks = (role_playbook(self.role),) if self.role else ()

    def content(self, ctx: Context) -> dict:
        return render_roles(ctx, self.crowdsec)[self.role][self.role]

    def text(self, ctx: Context) -> str:
        return role_text({self.role: self.content(ctx)})

    def inputs(self, ctx):
        if self.fp_crowdsec is None:
            return self.text(ctx)
        return role_text({self.role: render_roles(ctx, self.fp_crowdsec)[self.role][self.role]})

    def preview(self, ctx):
        diff = vault_diff(ctx, self.role, self.text(ctx))
        detail = f"would deploy {self.role}"
        if diff:
            plan = ctx.run_dir / "plan"
            plan.mkdir(parents=True, exist_ok=True, mode=0o700)
            f = plan / f"{self.role}.diff"
            f.write_text("\n".join(diff) + "\n")
            os.chmod(f, 0o600)
            detail += f" (vault differs, diff in {f})"
        return Preview(True, detail)

    def deploy(self, ctx: Context, extra: list[str] | None = None) -> Outcome:
        rewritten = write_role_vault(ctx, self.role, self.text(ctx))
        proc = run_playbook(ctx, self.id, role_playbook(self.role), extra)
        if proc.rc != 0:
            raise playbook_failure(ctx, self.id, proc, f"the {self.role} deploy")
        return Outcome(rewritten or play_changed(proc.out), f"{self.role} deployed")

    def apply(self, ctx):
        return self.deploy(ctx)


# --------------------------------------------------------------- tailnet ----

class Tailnet(RoleStep):
    id, title, role = "tailnet", "Tailscale on the host", "sktailnet"

    def enabled(self, ctx):
        return None if ctx.settings["tailscale"]["enabled"] else "tailscale.enabled is false"

    def apply(self, ctx):
        rewritten = write_role_vault(ctx, self.role, self.text(ctx))
        proc = run_playbook(ctx, self.id, role_playbook(self.role))
        m = LOGIN_RE.search(proc.out)
        if m:
            raise NeedsHuman("tailscale_login", m.group(1), "Tailscale is waiting for a login",
                             f"open {m.group(1)} in a browser and sign this machine in, then run `sk-estate up --execute` again")
        if proc.rc != 0:
            raise playbook_failure(ctx, self.id, proc, "the Tailscale deploy")
        return Outcome(rewritten or play_changed(proc.out), "tailscale deployed")

    def verify(self, ctx):
        f = ctx.path(FACTS_FILE)
        try:
            facts = json.loads(f.read_text())
        except (OSError, ValueError):
            return Verdict(False, f"{FACTS_FILE} is missing or unreadable", "run `sk-estate up --execute --from tailnet`")
        if facts.get("backend_state") != "Running":
            return Verdict(False, f"Tailscale is {facts.get('backend_state') or 'not running'}",
                           "sign the machine in (`tailscale status`), then `sk-estate up --execute --from tailnet`")
        cidrs = [ipaddress.ip_network(c, strict=False) for c in settings_mod.effective_private_client_cidrs(ctx.settings)]
        try:
            v4 = ipaddress.ip_address(facts.get("ipv4") or "")
        except ValueError:
            return Verdict(False, "Tailscale has no IPv4 address yet", "run `sk-estate up --execute --from tailnet`")
        if not any(v4 in n for n in cidrs):
            return Verdict(False, f"the tailnet address {v4} is outside private_client_cidrs",
                           "add the tailnet range to private_client_cidrs in estate.yml, then `sk-estate up --execute --from tailnet`")
        ctx.state.facts["tailnet_ipv4"] = str(v4)
        ctx.state.facts["tailnet_ipv6"] = facts.get("ipv6") or ""
        return Verdict(True, f"Running, address {v4}")


# -------------------------------------------------------------- firewall ----

def _parse_ssh(text: str) -> tuple[str, int, str, int] | None:
    parts = text.split()
    if len(parts) == 4:
        try:
            return str(ipaddress.ip_address(parts[0])), int(parts[1]), str(ipaddress.ip_address(parts[2])), int(parts[3])
        except ValueError:
            return None
    return None


def ssh_session(ctx: Context) -> tuple[str, int, str, int] | None:
    """(client address, client port, server address, server port) of the SSH session this command runs in.

    From SSH_CONNECTION; under `sudo` env_reset drops it, so the ancestor processes' /proc/<pid>/environ
    are searched too (root can read them all)."""
    found = _parse_ssh(str(ctx.environ.get("SSH_CONNECTION", "")))
    if found:
        return found
    pid, seen = ctx.getppid(), set()
    while pid and pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            raw = (ctx.proc_root / str(pid) / "environ").read_bytes()
        except OSError:
            raw = b""
        for item in raw.split(b"\0"):
            if item.startswith(b"SSH_CONNECTION="):
                found = _parse_ssh(item[len(b"SSH_CONNECTION="):].decode(errors="replace"))
                if found:
                    return found
        try:
            status = (ctx.proc_root / str(pid) / "status").read_text()
            pid = int(re.search(r"^PPid:\s*(\d+)", status, re.M).group(1))
        except (OSError, AttributeError, ValueError):
            break
    return None


class Firewall(RoleStep):
    id, title, role = "firewall", "Host firewall (nftables)", "skhostfw"

    def enabled(self, ctx):
        return None if ctx.settings["firewall"]["enabled"] else "firewall.enabled is false"

    def _lockout(self, ctx: Context) -> str | None:
        """Why applying this firewall would cut the session this command runs in, or None."""
        vars_ = self.content(ctx)
        sess = ssh_session(ctx)
        tailnet_only = vars_.get("SSH_ALLOW_FROM") == "tailnet"
        if sess is None:
            if tailnet_only and not ctx.console:
                return ("ssh.tailnet_only is on and no SSH session could be found to prove you are on the tailnet "
                        "(a console or a service account has none)")
            return None
        _client, _cport, server, port = sess
        want = int(vars_.get("SSH_PORT", 22))
        if port != want:
            return f"this session came in on SSH port {port} but the firewall will allow {want}"
        if tailnet_only:
            mine = {ctx.state.facts.get("tailnet_ipv4"), ctx.state.facts.get("tailnet_ipv6")} - {None, ""}
            if server not in mine:
                return (f"this session reached the server at {server}, not on the tailnet address, "
                        "and ssh.tailnet_only would cut it")
        return None

    def apply(self, ctx):
        why = self._lockout(ctx)
        if why:
            raise _fail(f"refusing to apply the firewall: {why}",
                        "reconnect over the tailnet (ssh to this machine's tailnet address), or pass --console when you are "
                        "at the console, or fix ssh.tailnet_only / overrides.skhostfw.SSH_PORT in estate.yml, "
                        "then `sk-estate up --execute --from firewall`")
        out = self.deploy(ctx)
        ctx.cache[FIREWALL_APPLIED] = True  # the role has just loaded the rule file: verify may record a baseline
        return out

    def _nft_version(self, ctx: Context) -> str:
        p = ctx.runner.run(["nft", "--version"], timeout=15)
        return p.out.strip() if p.ok else ""

    def verify(self, ctx):
        live = ctx.runner.run(["nft", "list", "table", "inet", "skhostfw"], timeout=30)
        if not live.ok:
            return Verdict(False, "the nftables table inet skhostfw is not loaded", "run `sk-estate up --execute --from firewall`")
        rule = ctx.path("/etc/skhostfw/skhostfw.nft")
        if not rule.is_file():
            return Verdict(False, "/etc/skhostfw/skhostfw.nft is missing", "run `sk-estate up --execute --from firewall`")
        # The rule file, loaded in a throwaway network namespace, must list exactly like the live table.
        # Only a missing `unshare` (127) or a namespace we are not allowed to make is a warning; a rule
        # file that `nft -f` rejects, or a listing that differs, fails the step. The live table's hash is
        # kept in the state facts (with the rule file's hash and the nft version, since the listing
        # format can change between nft releases): after a full check, and, on a host that cannot make a
        # namespace, right after this run's own apply (the role has just loaded the rule file, so the
        # table is the file's). A later run on such a host (an LXC container) compares the live table
        # with that hash, so a hand edit is caught without a namespace.
        live_hash = _sha256(live.out.strip())
        rule_hash = _sha256(rule.read_text(errors="replace"))
        nft_version = self._nft_version(ctx)
        probe = ctx.runner.run(["unshare", "-n", "true"], timeout=30)
        if not probe.ok:
            why = "unshare is not installed" if probe.rc == 127 else "this host does not allow a network namespace"
            known = ctx.state.facts.get(FIREWALL_FACT)
            if ctx.cache.get(FIREWALL_APPLIED):
                ctx.state.facts[FIREWALL_FACT] = {"rule": rule_hash, "table": live_hash, "nft": nft_version}
                ctx.warn(f"firewall: equality with /etc/skhostfw/skhostfw.nft was not checked ({why}); "
                         "the table the role just loaded is kept as the baseline for later runs")
                return Verdict(True, "table present (rule file equality not checked), baseline recorded")
            usable = (isinstance(known, dict) and known.get("rule") == rule_hash and known.get("table")
                      and known.get("nft", "") == nft_version)
            if usable:
                if known["table"] != live_hash:
                    return Verdict(False, "the live nftables table changed since it was last checked against /etc/skhostfw/skhostfw.nft "
                                          f"({why}, so it was compared by hash)",
                                   "`sk-estate up --execute --from firewall` reloads the rule file and records a new baseline "
                                   "(a deliberate hand edit of the table is overwritten)")
                return Verdict(True, f"table present and unchanged since the last full check ({why}, compared by hash)")
            if isinstance(known, dict) and known.get("rule") == rule_hash and known.get("nft", "") != nft_version:
                # The listing format can change between nft releases, so the old hash proves nothing. Fail the
                # skip check (the step is applied again and this run's apply records a new baseline) rather
                # than leave drift detection off for good; doctor shows it as a warning, not a failure.
                return Verdict(False, f"nft changed from {known.get('nft') or 'an unknown version'} to "
                                      f"{nft_version or 'an unknown version'}, so the recorded table hash no longer applies "
                                      f"({why}, the live table was not compared)",
                               "`sk-estate up --execute` (or `--from firewall`) reloads the rule file and records a new baseline",
                               stale=True)
            ctx.warn(f"firewall: equality with /etc/skhostfw/skhostfw.nft was not checked ({why})")
            return Verdict(True, "table present (rule file equality not checked)")
        want = ctx.runner.run(["unshare", "-n", "sh", "-c", 'nft -f "$1" && nft list table inet skhostfw', "sh", str(rule)], timeout=60)
        if not want.ok:
            return Verdict(False, f"nft rejects /etc/skhostfw/skhostfw.nft: {ctx.redact((want.err or want.out).strip()[:160])}",
                           "fix the skhostfw settings in estate.yml, then `sk-estate up --execute --from firewall`")
        if want.out.strip() != live.out.strip():
            ctx.state.facts.pop(FIREWALL_FACT, None)  # a stale baseline must never vouch for a table that differs
            return Verdict(False, "the live table differs from /etc/skhostfw/skhostfw.nft",
                           "reload it: `systemctl restart skhostfw`, then `sk-estate up --execute --from firewall`")
        ctx.state.facts[FIREWALL_FACT] = {"rule": rule_hash, "table": live_hash, "nft": nft_version}
        return Verdict(True, "table present and equal to the rule file")


# ------------------------------------------------------------- edge, shield ----

class Edge(RoleStep):
    # CrowdSec is off only on a true first install (ctx.crowdsec_on() reads the live edge and the vault);
    # the fingerprint always uses "off" so completing edge.final does not make this step look changed.
    id, title, role, fp_crowdsec = "edge", "Edge (Traefik, skfence)", "skfence", False

    def verify(self, ctx):
        def probe() -> Verdict:
            v = services_up(ctx, ["skfence-prod_traefik"])
            if not v.ok:
                return v
            ping = ctx.runner.run(["curl", "-fsS", "--max-time", "5", "http://127.0.0.1:8082/ping"], timeout=15)
            if ping.out.strip() != "OK":
                return Verdict(False, "Traefik's :8082/ping does not answer OK")
            code, _ = curl_status(ctx, "127.0.0.1", "/", pin=False)
            if code == 0:
                return Verdict(False, "HTTPS on 127.0.0.1:443 does not answer")
            return Verdict(True, f"traefik 1/1, ping OK, HTTPS answers ({code})")

        v = wait_until(ctx, probe, 300, 5)
        return Verdict(v.ok, v.detail, None if v.ok else "read `docker service ps --no-trunc skfence-prod_traefik`, then `sk-estate up --execute --from edge`")


def _container(ctx: Context, name: str) -> str:
    p = ctx.runner.run(["docker", "ps", "-q", "--filter", f"name={name}"], timeout=30)
    return p.out.split()[0] if p.ok and p.out.split() else ""


class Shield(RoleStep):
    id, title, role = "shield", "Shield (CrowdSec)", "sksec"

    def verify(self, ctx):
        def probe() -> Verdict:
            v = services_up(ctx, ["sksec-prod_crowdsec"])
            if not v.ok:
                return v
            cid = _container(ctx, "sksec-prod_crowdsec")
            if not cid:
                return Verdict(False, "no crowdsec container on this node yet")
            lapi = ctx.runner.run(["docker", "exec", cid, "cscli", "lapi", "status"], timeout=60)
            return Verdict(lapi.ok, "crowdsec 1/1, its local API answers" if lapi.ok else "the CrowdSec local API does not answer")

        v = wait_until(ctx, probe, 300, 5)
        return Verdict(v.ok, v.detail, None if v.ok else "read `docker service logs sksec-prod_crowdsec`, then `sk-estate up --execute --from shield`")


# ------------------------------------------------------------ gate, admin ----

class Gate(RoleStep):
    id, title, role = "gate", "SSO gate (Authentik)", "sksso"

    def verify(self, ctx):
        host = settings_mod.sso_host(ctx.settings)
        probe_def = read_probe(ctx.framework, "sksso")
        checks = [("/-/health/live/", 200)] + [(c["path"], int(c["expect_status"])) for c in probe_def.get("http_checks") or []]

        def probe() -> Verdict:
            v = services_up(ctx, settings_mod.sso_services(ctx.settings))
            if not v.ok:
                return v
            for path, want in checks:
                code, _ = curl_status(ctx, host, path)  # curl -k --resolve sso.<domain>:443:127.0.0.1 (DNS does not exist yet)
                if code != want:
                    return Verdict(False, f"https://{host}{path} through the edge gave {code}, want {want}")
            return Verdict(True, f"{', '.join(n.removeprefix('sksso-prod_') for n in settings_mod.sso_services(ctx.settings))} running; {host} answers through the edge")

        v = wait_until(ctx, probe, 900, 10)
        return Verdict(v.ok, v.detail, None if v.ok else "read `docker service logs sksso-prod_server`, then `sk-estate up --execute --from gate`")


def admin_group(ctx: Context) -> str:
    return str((ctx.settings["overrides"].get("sksso") or {}).get("FORWARD_AUTH_ADMIN_GROUP") or SKADMIN_DEFAULT)


def _ak_run(ctx: Context, script: str, env_name: str, cfg: dict, prefix: str, words: tuple[str, ...]) -> tuple[str, str]:
    """Run `script` through `ak shell` in the Authentik worker. Returns (status, detail): the script's last `<prefix>: ` line."""
    cid = _container(ctx, "sksso-prod_worker")
    if not cid:
        return "waiting", "no sksso-prod_worker container on this node yet"
    p = ctx.runner.run(["docker", "exec", "-i", "-e", f"{env_name}={json.dumps(cfg)}", cid, "ak", "shell"],
                       input=script, timeout=180)
    if "Traceback" in p.out or not p.ok:
        return "failed", f"ak shell failed (exit {p.rc}): " + ctx.redact(" | ".join(ln.strip()[:120] for ln in (p.out + p.err).splitlines() if ln.strip())[-300:])
    lines = [ln.strip() for ln in p.out.splitlines() if ln.strip().startswith(prefix + ": ")]
    if not lines:
        return "waiting", "ak shell printed no status yet"
    text = lines[-1][len(prefix) + 2:]
    for word in words:
        if text.startswith(word):
            return word, text
    return "waiting", text


def _ak(ctx: Context, mode: str) -> tuple[str, str]:
    """Run the admin script inside the Authentik worker. Returns (status, detail): the script's last `admin:` line."""
    cfg = {"mode": mode, "group": admin_group(ctx), "user": ADMIN_USER}
    return _ak_run(ctx, admin_script(), "SKESTATE_ADMIN", cfg, "admin", ("ok", "member", "absent", "refused", "waiting"))


OUTPOST_WROTE = "ok (set)"  # what outpost_host.py prints when it wrote authentik_host (not "ok (already set: ...)")


def outpost_name(ctx: Context) -> str:
    return str((ctx.settings["overrides"].get("sksso") or {}).get("FORWARD_AUTH_OUTPOST") or "authentik Embedded Outpost")


def _ak_outpost(ctx: Context, mode: str) -> tuple[str, str]:
    """Set (mode "set") or read (mode "query") the embedded outpost's authentik_host, only ever filling an empty one."""
    cfg = {"mode": mode, "outpost": outpost_name(ctx), "host": f"https://{settings_mod.sso_host(ctx.settings)}/"}
    return _ak_run(ctx, outpost_script(), "SKESTATE_OUTPOST", cfg, "outpost", ("ok", "set", "empty", "refused", "waiting"))


class GateAdmin(Step):
    id, title = "gate.admin", "First admin into the SSO admin group, outpost host set"

    def inputs(self, ctx):
        return {"group": admin_group(ctx), "user": ADMIN_USER, "email": ctx.settings["sso"]["admin_email"]}

    def preview(self, ctx):
        return Preview(True, f"would add {ADMIN_USER} to the {admin_group(ctx)} group and, if empty, set the embedded outpost's "
                             f"authentik_host to https://{settings_mod.sso_host(ctx.settings)}/ (ak shell, idempotent)")

    def apply(self, ctx):
        seen: dict[str, tuple[str, str]] = {}

        def probe() -> Verdict:
            seen["v"] = _ak(ctx, "add")  # the worker applies the blueprint a little after the stack is up: wait for it
            return Verdict(seen["v"][0] != "waiting", seen["v"][1])

        wait_until(ctx, probe, 600, 10)
        state, detail = seen["v"]
        if state in ("refused", "failed"):
            raise _fail(f"adding {ADMIN_USER} to {admin_group(ctx)} {'was refused' if state == 'refused' else 'failed'}: {detail}",
                        "see the sksso README (forward auth), fix the group in Authentik, then `sk-estate up --execute --from gate.admin`")
        if state != "ok":
            raise _fail(f"the bootstrap user is not ready: {detail}",
                        "wait for the sksso worker to finish starting (`docker service logs sksso-prod_worker`), then `sk-estate up --execute --from gate.admin`")
        changed = "added" in detail
        msg = f"{ADMIN_USER} is a member of {admin_group(ctx)}"
        host_state, host_detail = self._set_outpost_host(ctx)
        if host_state == "refused":
            raise _fail(f"the outpost {outpost_name(ctx)!r} has no authentik_host and sk-estate only writes the embedded outpost: {host_detail}",
                        "set authentik_host on that outpost in Authentik, or point FORWARD_AUTH_OUTPOST at the embedded outpost")
        if host_state != "ok":
            raise _fail(f"the outpost's authentik_host ({outpost_name(ctx)!r}) could not be set: {host_detail}",
                        "wait for the sksso server to finish starting (`docker service logs sksso-prod_server`), then "
                        "`sk-estate up --execute --from gate.admin`")
        if host_detail == OUTPOST_WROTE:
            changed = True
            msg += f"; outpost authentik_host set to https://{settings_mod.sso_host(ctx.settings)}/"
        return Outcome(changed, msg)

    def _set_outpost_host(self, ctx) -> tuple[str, str]:
        seen: dict[str, tuple[str, str]] = {}

        def probe() -> Verdict:
            seen["v"] = _ak_outpost(ctx, "set")
            return Verdict(seen["v"][0] != "waiting", seen["v"][1])

        wait_until(ctx, probe, 300, 10)  # the embedded outpost is created a little after the server starts
        return seen["v"]

    def verify(self, ctx):
        state, detail = _ak(ctx, "query")
        if state != "member":
            return Verdict(False, f"{ADMIN_USER} is not in {admin_group(ctx)} ({detail})", "run `sk-estate up --execute --from gate.admin`")
        host_state, host_detail = _ak_outpost(ctx, "query")
        if host_state != "set":
            return Verdict(False, f"the outpost's authentik_host ({outpost_name(ctx)!r}) is not set ({host_detail}); sign-in would redirect to http://localhost",
                           "run `sk-estate up --execute --from gate.admin`")
        return Verdict(True, f"{ADMIN_USER} is a member of {admin_group(ctx)}; the outpost's authentik_host is set")


# The plugin registers itself as `traefik`. When Traefik restarts on a new overlay address CrowdSec keeps the old row
# and registers the new instance as `traefik@<ip>`, so that form counts too and the freshest row decides.
BOUNCER_NAME = re.compile(r"traefik([-_.@].*)?", re.I)


def bouncer_pull_problem(ctx: Context, rows: list) -> str | None:
    """None when the Traefik bouncer pulled within twice its update interval, else what is wrong."""
    interval = int(((ctx.settings["overrides"].get("sksec") or {}).get("BOUNCER_UPDATE_INTERVAL_SECONDS")) or 60)
    mine = [r for r in rows if isinstance(r, dict) and BOUNCER_NAME.fullmatch(str(r.get("name", "")))]
    if not mine:
        names = ", ".join(str(r.get("name")) for r in rows if isinstance(r, dict)) or "none"
        return f"no bouncer named traefik is registered with CrowdSec (found: {names})"
    now = datetime.fromisoformat(ctx.now().replace("Z", "+00:00"))
    ages = []
    for r in mine:
        raw = str(r.get("last_pull") or "")
        try:
            raw = re.sub(r"(\.\d{6})\d+", r"\1", raw).replace("Z", "+00:00")
            ages.append((now - datetime.fromisoformat(raw)).total_seconds())
        except ValueError:
            continue
    if not ages:
        return "the Traefik bouncer has not pulled decisions from CrowdSec yet"
    if min(ages) < -30:
        return f"the Traefik bouncer's last pull is {int(-min(ages))}s in the future: the clock of this machine or of CrowdSec is wrong"
    if min(ages) > 2 * interval:
        return f"the Traefik bouncer last pulled {int(min(ages))}s ago, more than twice its {interval}s interval"
    return None


class EdgeFinal(RoleStep):
    id, title, role, crowdsec, fp_crowdsec = "edge.final", "Edge with CrowdSec on", "skfence", True, True

    def verify(self, ctx):
        mw = ctx.path("/var/data/config/skfence-prod/dynamic/middlewares.yml")
        try:
            chain = yaml.safe_load(mw.read_text())["http"]["middlewares"]["default"]["chain"]["middlewares"]
        except (OSError, KeyError, TypeError, yaml.YAMLError):
            return Verdict(False, f"cannot read the default chain from {mw}", "run `sk-estate up --execute --from edge.final`")
        if "crowdsec-bouncer@file" not in chain:
            return Verdict(False, "the default chain does not name crowdsec-bouncer@file", "run `sk-estate up --execute --from edge.final`")
        host = settings_mod.sso_host(ctx.settings)

        def probe() -> Verdict:
            code, _ = curl_status(ctx, host, "/-/health/live/")
            if code != 200:
                return Verdict(False, f"a default@file route ({host}) answered {code}, want 200 (403 means the bouncer blocks it)")
            cid = _container(ctx, "sksec-prod_crowdsec")
            b = ctx.runner.run(["docker", "exec", cid, "cscli", "bouncers", "list", "-o", "json"], timeout=60) if cid else None
            try:
                rows = json.loads(b.out) if b is not None and b.ok else []
            except ValueError:
                rows = []
            fresh = bouncer_pull_problem(ctx, rows)
            if fresh:
                return Verdict(False, fresh)
            return Verdict(True, "default chain names the bouncer, the bouncer pulled, default@file route answers 200")

        v = wait_until(ctx, probe, 300, 10)
        return Verdict(v.ok, v.detail, None if v.ok else "read `docker service logs skfence-prod_traefik`, then `sk-estate up --execute --from edge.final`")


# ------------------------------------------------------------------ door ----

class Door(RoleStep):
    id, title, role = "door", "Door (Cloudflare tunnel or DNS)", "skdoor"

    def _private_hosts(self, ctx: Context) -> list[str]:
        return [h["name"] for h in self.content(ctx)["HOSTS"] if h["visibility"] in ("private", "private-sso")]

    def apply(self, ctx):
        c = self.content(ctx)
        if self._private_hosts(ctx) and not (c.get("PRIVATE_ADDRESS_V4") or c.get("PRIVATE_ADDRESS_V6")):
            if not ctx.settings["tailscale"]["enabled"]:
                raise _fail("private names need a private address for their DNS records, and Tailscale is off",
                            "set tailscale.enabled: true in estate.yml (or overrides.skdoor.PRIVATE_ADDRESS_V4 for "
                            "your own private network), then `sk-estate up --execute`; or make the app sso")
            raise _fail("private names need the tailnet address, which is not known yet",
                        "run `sk-estate up --execute --from tailnet`")
        return self.deploy(ctx)

    def verify(self, ctx):
        c = self.content(ctx)
        tunnel = c["MODE"] == "tunnel"

        def probe() -> Verdict:
            if tunnel:
                v = services_up(ctx, ["skdoor-prod_cloudflared"])
                if not v.ok:
                    return v
                cid = _container(ctx, "skdoor-prod_cloudflared")
                ready = ctx.runner.run(["docker", "exec", cid, "cloudflared", "tunnel", "--metrics", "127.0.0.1:20241", "ready"],
                                       timeout=30) if cid else None
                if ready is None or not ready.ok:
                    return Verdict(False, "the connector is not ready")
            return self._api_status(ctx, c, tunnel)

        v = wait_until(ctx, probe, 300, 10)
        return Verdict(v.ok, v.detail, None if v.ok else "read the skdoor log in the run directory, then `sk-estate up --execute --from door`")

    def _api_status(self, ctx: Context, c: dict, tunnel: bool) -> Verdict:
        body, bad = cf_status(ctx, c)
        if bad is not None:
            return bad
        st = body.get("status") or {}
        if tunnel:
            t = st.get("tunnel") or {}
            if t.get("status") != "healthy":
                return Verdict(False, f"tunnel status is {t.get('status', 'unknown')}")
            if not st.get("ingress_matches"):
                return Verdict(False, "tunnel ingress differs from the plan")
        bad = [d["name"] for d in st.get("dns") or [] if not d.get("ok")]
        if bad:
            return Verdict(False, "DNS differs from the plan: " + ", ".join(bad))
        return Verdict(True, ("connector 1/1 and ready, " if tunnel else "") + "Cloudflare reports ingress and DNS as planned")


def cf_status(ctx: Context, c: dict) -> tuple[dict | None, Verdict | None]:
    """`cf_api.py status` for the door's vars `c`: (parsed body, None), or (None, the failing Verdict).

    Read-only; the token goes by environment, never argv. Shared by the `door` step and `doctor`."""
    token = c.get("CLOUDFLARE_API_TOKEN") or ""
    if not token:
        return None, Verdict(False, "no Cloudflare API token in the vault")
    p = ctx.runner.run(
        [str(ctx.venv_bin / "python"), str(ctx.path("/var/data/skdoor-prod/cf_api.py")), "status",
         "--spec", str(ctx.path("/var/data/config/skdoor-prod/cloudflare-spec.json")),
         "--record", str(ctx.path("/var/data/config/skdoor-prod/cloudflare-record.json"))],
        env=ctx.env_for_children({"CF_API_TOKEN": token}), timeout=120)  # the token goes by environment, never argv
    try:
        body = json.loads(p.out)  # cf_api.py prints one indented JSON document: the whole stdout, not its last line
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return None, Verdict(False, "cf_api.py status printed no JSON")
    if body.get("errors") or not p.ok:
        return None, Verdict(False, "Cloudflare status: " + ctx.redact("; ".join(map(str, body.get("errors") or ["failed"]))[:200]))
    return body, None


# ------------------------------------------------------------------ apps ----

def edge_answers(ctx: Context, app: AppInfo) -> Verdict:
    """Does the edge treat this app as its effective visibility says, as seen from this machine?"""
    sso = settings_mod.sso_host(ctx.settings)
    path = app.health or "/"
    code, redirect = curl_status(ctx, app.host, path)
    if app.effective == "public":
        ok = (200 <= code < 400) if app.health else (0 < code < 500)
        note = " (set `health:` in the app file for an exact check)" if code == 404 and not app.health else ""
        return Verdict(ok, f"{app.host} (public) answered {code}{note}")
    if app.effective == "sso":
        ok = code in (301, 302, 303, 307, 308) and urlsplit(redirect).hostname == sso
        return Verdict(ok, f"{app.host} (sso) answered {code}" + ("" if ok else f", want a redirect to {sso}"))
    ok = code == 404  # private and private-sso match tailnet peers only: this machine is not one
    return Verdict(ok, f"{app.host} ({app.effective}) answered {code} to a non-tailnet client" +
                   ("" if ok else ", want 404: a private app is reachable from outside the tailnet"))


def app_listening(ctx: Context, port: int) -> bool:
    p = ctx.runner.run(["ss", "-H", "-ltn"], timeout=15)
    return any(len(cols := ln.split()) >= 4 and cols[3].rsplit(":", 1)[-1] == str(port) for ln in p.out.splitlines())


class Apps(RoleStep):
    id, title, role = "apps", "Your apps", "skapp"

    def inputs(self, ctx):
        return {"vault": self.text(ctx), "apps": [(a.name, a.digest, a.effective, a.host) for a in ctx.apps()]}

    def _orphans(self, ctx: Context) -> list[str]:
        names = {a.name for a in ctx.apps()}
        found: set[str] = set()
        p = ctx.runner.run(["docker", "stack", "ls", "--format", "{{.Name}}"], timeout=60)
        for line in p.out.splitlines():
            m = re.match(r"^skapp-([a-z][a-z0-9-]*)-prod$", line.strip())
            if m:
                found.add(m.group(1))
        routes = ctx.path("/var/data/config/skfence-prod/dynamic")
        if routes.is_dir():
            for f in routes.glob("skapp-*.yml"):
                found.add(f.stem[len("skapp-"):])
        return sorted(found - names)

    def preview(self, ctx):
        base = super().preview(ctx)
        orph = self._orphans(ctx)
        extra = f"; {len(ctx.apps())} app(s)" + (f"; would remove {', '.join(orph)}" if orph else "")
        return Preview(True, base.detail + extra)

    def apply(self, ctx):
        rewritten = write_role_vault(ctx, self.role, self.text(ctx))
        changed = rewritten
        apps_dir = str(ctx.instance / "apps")
        for name in [a.name for a in ctx.apps()]:
            proc = run_playbook(ctx, f"apps-{name}", role_playbook(self.role), [f"skapp_app={name}", f"skapp_apps_dir={apps_dir}"])
            if proc.rc != 0:
                raise playbook_failure(ctx, f"apps-{name}", proc, f"deploying app {name}")
            changed |= play_changed(proc.out)
        for name in self._orphans(ctx):
            proc = run_playbook(ctx, f"apps-{name}-remove", role_playbook(self.role),
                                [f"skapp_app={name}", f"skapp_apps_dir={apps_dir}", "skapp_state=absent"])
            if proc.rc != 0:
                raise playbook_failure(ctx, f"apps-{name}-remove", proc, f"removing app {name}")
            changed = True
        return Outcome(changed, f"{len(ctx.apps())} app(s) deployed")

    def verify(self, ctx):
        def probe() -> Verdict:
            notes = []
            have = service_replicas(ctx)
            for a in ctx.apps():
                if a.kind == "host":
                    if not app_listening(ctx, a.port):
                        return Verdict(False, f"{a.name}: nothing is listening on port {a.port}")
                else:
                    run, want = have.get(f"skapp-{a.name}-prod_app", (-1, -1))
                    if want < 0 or run < want:
                        return Verdict(False, f"{a.name}: service skapp-{a.name}-prod_app is {'missing' if want < 0 else f'{run}/{want}'}")
                v = edge_answers(ctx, a)
                if not v.ok:
                    return Verdict(False, f"{a.name}: {v.detail}")
                notes.append(f"{a.name} {a.effective}")
            orph = self._orphans(ctx)
            if orph:
                return Verdict(False, "removed apps still deployed: " + ", ".join(orph))
            return Verdict(True, ", ".join(notes) if notes else "no apps")

        v = wait_until(ctx, probe, 300, 10)
        return Verdict(v.ok, v.detail, None if v.ok else "read the apps logs in the run directory, then `sk-estate up --execute --from apps`")

"""The host-level steps: preflight, packages, controller, render, Docker, Swarm, /var/data."""
from __future__ import annotations

import difflib
import json
import os
import re
from pathlib import Path

from .. import EXIT_FAILED, EstateError
from .. import instance as instance_mod
from .. import preflight as preflight_mod
from .. import vault as vault_mod
from .base import (Context, Outcome, Preview, Step, Verdict, default_route_address, render_roles, role_text,
                   wait_until)

PACKAGES = ("ca-certificates", "curl", "gnupg", "git", "python3-venv", "python3-yaml", "nftables", "logrotate")
DOCKER_PACKAGES = ("docker-ce", "docker-ce-cli", "containerd.io", "docker-buildx-plugin")
DOCKER_MIN = (25, 0)
# Docker's apt signing key (published at docs.docker.com/engine/install): refuse any other
DOCKER_KEY_FPR = "9DC858229FC7DD38854AE2D88D81803C0EBFCD88"
DATA_DIRS = ("config", "runtime", "logs")
REQUIREMENTS = Path(__file__).resolve().parent.parent / "requirements"
APT_ENV = {"DEBIAN_FRONTEND": "noninteractive"}


def _fail(message: str, next_action: str) -> EstateError:
    return EstateError(message, EXIT_FAILED, next_action)


# ------------------------------------------------------------- preflight ----

def real_preflight(ctx: Context) -> list:
    """The same checks `sk-estate preflight` runs, against this host."""
    def load_secrets() -> dict:
        return ctx.secrets()

    pctx = preflight_mod.Context(settings=ctx.settings, host=preflight_mod.HostFacts(), load_secrets=load_secrets,
                                 cf_factory=preflight_mod.CloudflareRO,
                                 load_apps=lambda: preflight_mod.load_apps_dir(ctx.instance), load_schema=ctx.schema)
    return preflight_mod.run_checks(pctx)


class Preflight(Step):
    id, title, always = "preflight", "Check the machine, DNS and credentials", True

    def _run(self, ctx: Context) -> str:
        results = (ctx.run_preflight or real_preflight)(ctx)
        failed = [r for r in results if r.status == preflight_mod.FAIL]
        if failed:
            first = failed[0]
            raise _fail("preflight failed: " + "; ".join(f"{r.id} ({r.detail or r.title})" for r in failed),
                        first.next_action or "run `sk-estate preflight` and fix what it reports")
        warn = sum(1 for r in results if r.status == preflight_mod.WARN)
        return f"{len(results)} checks, no failure" + (f", {warn} warning(s) (see `sk-estate preflight`)" if warn else "")

    def preview(self, ctx: Context) -> Preview:
        return Preview(False, self._run(ctx))

    def apply(self, ctx: Context) -> Outcome:
        return Outcome(False, self._run(ctx))


# ---------------------------------------------------------- host.packages ----

def _missing(ctx: Context, packages: tuple[str, ...]) -> list[str]:
    out = []
    for pkg in packages:
        p = ctx.runner.run(["dpkg", "-s", pkg], timeout=30)
        if not (p.ok and "install ok installed" in p.out):
            out.append(pkg)
    return out


def apt_install(ctx: Context, packages: list[str], what: str) -> None:
    for argv in (["apt-get", "update", "-q"], ["apt-get", "install", "-y", "-q", "--no-install-recommends", *packages]):
        p = ctx.runner.run(argv, env=ctx.env_for_children(APT_ENV), timeout=1800,
                           log_path=ctx.log_path("apt"))
        if not p.ok:
            raise _fail(f"{what}: `{' '.join(argv[:2])}` failed (exit {p.rc}, see {ctx.log_path('apt')})",
                        "check the network and apt sources, then run `sk-estate up --execute` again")


class HostPackages(Step):
    id, title = "host.packages", "Install the host packages"

    def inputs(self, ctx):
        return list(PACKAGES)

    def preview(self, ctx):
        m = _missing(ctx, PACKAGES)
        return Preview(bool(m), ("would apt-get install " + ", ".join(m)) if m else "all installed")

    def apply(self, ctx):
        m = _missing(ctx, PACKAGES)
        if m:
            apt_install(ctx, m, "installing host packages")
        return Outcome(bool(m), ("installed " + ", ".join(m)) if m else "all installed")

    def verify(self, ctx):
        m = _missing(ctx, PACKAGES)
        return Verdict(not m, "all installed" if not m else "missing: " + ", ".join(m),
                       "run `sk-estate up --execute --from host.packages`")


# ------------------------------------------------------------ controller ----

def _pins() -> tuple[str, dict[str, str]]:
    core = ""
    for line in (REQUIREMENTS / "controller.txt").read_text().splitlines():
        m = re.match(r"^ansible-core==(\S+)", line)
        if m:
            core = m.group(1)
    import yaml
    cols = yaml.safe_load((REQUIREMENTS / "collections.yml").read_text())["collections"]
    return core, {c["name"]: str(c["version"]) for c in cols}


def _controller_problems(ctx: Context) -> list[str]:
    core, cols = _pins()
    bad = []
    p = ctx.runner.run([str(ctx.venv_bin / "ansible-playbook"), "--version"], timeout=60)
    first = p.out.splitlines()[0] if p.ok and p.out.strip() else ""
    if f"core {core}" not in first:
        bad.append(f"ansible-core {core} is not what the controller venv runs ({first or 'not installed'})")
    g = ctx.runner.run([str(ctx.venv_bin / "ansible-galaxy"), "collection", "list", "--format", "json"], timeout=120)
    have: dict[str, str] = {}
    try:
        for paths in json.loads(g.out).values():
            for name, meta in paths.items():
                have.setdefault(name, str(meta.get("version")))
    except (ValueError, AttributeError):
        pass
    for name, ver in cols.items():
        if have.get(name) != ver:
            bad.append(f"collection {name} {ver} not installed ({have.get(name, 'absent')})")
    return bad


class Controller(Step):
    id, title = "controller", "Controller venv (ansible-core and collections)"

    def inputs(self, ctx):
        return {"pins": _pins()}

    def preview(self, ctx):
        bad = _controller_problems(ctx)
        return Preview(bool(bad), "; ".join(bad) if bad else "controller venv matches the pins")

    def apply(self, ctx):
        changed = ctx.build_venv(ctx.instance)
        if _controller_problems(ctx):  # a venv that exists but drifted from the pins: repair it in place
            for argv in ([str(ctx.venv_bin / "python"), "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                          "-r", str(REQUIREMENTS / "controller.txt")],
                         [str(ctx.venv_bin / "ansible-galaxy"), "collection", "install", "--upgrade",
                          "-r", str(REQUIREMENTS / "collections.yml")]):
                p = ctx.runner.run(argv, env=ctx.env_for_children(), timeout=1800, log_path=ctx.log_path("controller"))
                if not p.ok:
                    raise _fail(f"controller repair failed ({Path(argv[0]).name}, see {ctx.log_path('controller')})",
                                "check network access to pypi.org and galaxy.ansible.com, then run `sk-estate up --execute --from controller`")
            changed = True
        return Outcome(changed, "controller venv ready")

    def verify(self, ctx):
        bad = _controller_problems(ctx)
        return Verdict(not bad, "; ".join(bad) or "pins match",
                       "rebuild it: rm -rf <instance>/.sk-estate/venv, then `sk-estate up --execute --from controller`")


# ---------------------------------------------------------------- render ----

def _desired_role_texts(ctx: Context) -> dict[str, str]:
    return {role: role_text(content) for role, content in render_roles(ctx).items()}


def vault_diff(ctx: Context, role: str, new_text: str) -> list[str]:
    """Unified diff of a role vault against what is on disk now, secrets masked."""
    dest = ctx.instance / instance_mod.role_vault_rel(role)
    old = ""
    if dest.exists():
        try:
            old = ctx.vault().view_text(dest)
        except EstateError:
            old = "<unreadable>\n"
    a = ctx.redact(old).splitlines()
    b = ctx.redact(new_text).splitlines()
    return list(difflib.unified_diff(a, b, f"{role} (now)", f"{role} (planned)", lineterm="", n=1))


class Render(Step):
    id, title, always = "render", "Render the inventory and role vaults", True

    def preview(self, ctx):
        plan = ctx.run_dir / "plan"
        plan.mkdir(parents=True, exist_ok=True, mode=0o700)
        changed = []
        for role, text in _desired_role_texts(ctx).items():
            diff = vault_diff(ctx, role, text)
            if diff:
                changed.append(role)
                f = plan / f"{role}.diff"
                f.write_text("\n".join(diff) + "\n")
                os.chmod(f, 0o600)
        return Preview(bool(changed), ("would rewrite " + ", ".join(changed) + f" (diffs in {plan})") if changed
                       else "inventory and role vaults are current")

    def apply(self, ctx):
        s = ctx.settings
        inv = ctx.instance / instance_mod.INVENTORY_REL
        changed = instance_mod._write_text(inv, instance_mod.inventory_text(s, ctx.instance, ctx.hostname()))
        names = []
        for role, text in _desired_role_texts(ctx).items():
            dest = ctx.instance / instance_mod.role_vault_rel(role)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if ctx.vault().write_if_changed(dest, text):
                changed = True
                names.append(role)
        return Outcome(changed, ("rewrote " + ", ".join(names)) if names else "inventory and role vaults are current")

    def verify(self, ctx):
        for role, text in _desired_role_texts(ctx).items():
            dest = ctx.instance / instance_mod.role_vault_rel(role)
            if not vault_mod.is_encrypted(dest):
                return Verdict(False, f"{role} vault is not encrypted", "run `sk-estate up --execute --from render`")
            if ctx.vault().view_text(dest) != text:
                return Verdict(False, f"{role} vault does not decrypt to what was rendered", "run `sk-estate up --execute --from render`")
        p = ctx.runner.run([str(ctx.venv_bin / "ansible-inventory"), "-i", str(ctx.instance / instance_mod.INVENTORY_REL),
                            "--list"], env=ctx.env_for_children(), timeout=120)
        try:
            json.loads(p.out)
        except ValueError:
            return Verdict(False, "ansible-inventory --list did not parse the inventory",
                           "check v1/ansible/shared/hosts in the instance, then `sk-estate up --execute --from render`")
        return Verdict(p.ok, "role vaults decrypt to the rendered text; inventory parses")


# ---------------------------------------------------------------- docker ----

def docker_version(ctx: Context) -> tuple[int, ...] | None:
    p = ctx.runner.run(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=60)
    m = re.match(r"^(\d+)\.(\d+)", p.out.strip()) if p.ok else None
    return (int(m.group(1)), int(m.group(2))) if m else None


class Docker(Step):
    id, title = "docker", "Install Docker Engine"

    def _problem(self, ctx: Context) -> str | None:
        v = docker_version(ctx)
        if v is None:
            return "Docker is not installed or its daemon is not answering"
        if v < DOCKER_MIN:
            return f"Docker {v[0]}.{v[1]} is older than {DOCKER_MIN[0]}.{DOCKER_MIN[1]}"
        if not ctx.runner.run(["systemctl", "is-enabled", "docker"], timeout=30).ok:
            return "the docker service is not enabled"
        return None

    def preview(self, ctx):
        prob = self._problem(ctx)
        return Preview(bool(prob), ("would install docker-ce from Docker's apt repo (" + prob + ")") if prob else "Docker is in place")

    def apply(self, ctx):
        prob = self._problem(ctx)
        conflicts = [p for p in ("docker.io", "docker-doc", "podman-docker") if ctx.runner.run(["dpkg", "-s", p], timeout=30).ok]
        if ctx.runner.run(["snap", "list", "docker"], timeout=30).ok:
            conflicts.append("snap docker")
        if conflicts and prob is not None:
            raise _fail("Docker would be installed over: " + ", ".join(conflicts),
                        f"remove them first (apt-get remove {' '.join(c for c in conflicts if c != 'snap docker')}; snap remove docker), "
                        "then `sk-estate up --execute --from docker`")
        if conflicts:
            ctx.warn("docker: Docker comes from " + ", ".join(conflicts) + ", not Docker's own repo")
        if prob is None:
            return Outcome(False, "Docker is in place")
        try:
            rel = preflight_mod.parse_os_release(ctx.path("/etc/os-release").read_text())
        except OSError:
            rel = {}
        distro, codename = rel.get("ID", ""), rel.get("VERSION_CODENAME", "")
        if distro not in ("ubuntu", "debian") or not codename:
            raise _fail(f"cannot pick Docker's apt repo for {distro or 'this OS'} {codename}",
                        "use Ubuntu 24.04 or Debian 13 (see `sk-estate preflight`)")
        arch = ctx.runner.run(["dpkg", "--print-architecture"], timeout=15).out.strip() or "amd64"
        keyring = ctx.path("/etc/apt/keyrings/docker.asc")
        keyring.parent.mkdir(parents=True, exist_ok=True)
        url = f"https://download.docker.com/linux/{distro}"
        p = ctx.runner.run(["curl", "-fsSL", "--max-time", "60", "-o", str(keyring), f"{url}/gpg"], timeout=90)
        if not p.ok:
            raise _fail("could not download Docker's signing key", "check outbound HTTPS to download.docker.com, then run `sk-estate up --execute --from docker`")
        fp = ctx.runner.run(["gpg", "--show-keys", "--with-colons", str(keyring)], timeout=30).out
        if f"fpr:::::::::{DOCKER_KEY_FPR}:" not in fp:
            keyring.unlink(missing_ok=True)
            raise _fail("the key downloaded from download.docker.com is not Docker's published signing key",
                        "do not continue: check the network path to download.docker.com, then run `sk-estate up --execute --from docker`")
        os.chmod(keyring, 0o644)
        src = ctx.path("/etc/apt/sources.list.d/docker.sources")
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text(f"Types: deb\nURIs: {url}\nSuites: {codename}\nComponents: stable\n"
                       f"Architectures: {arch}\nSigned-By: /etc/apt/keyrings/docker.asc\n")
        apt_install(ctx, list(DOCKER_PACKAGES), "installing Docker")
        p = ctx.runner.run(["systemctl", "enable", "--now", "docker"], timeout=120)
        if not p.ok:
            raise _fail("could not enable and start the docker service", "run `journalctl -u docker -n 50`, fix it, then `sk-estate up --execute --from docker`")
        return Outcome(True, "installed docker-ce and enabled the service")

    def verify(self, ctx):
        v = wait_until(ctx, lambda: Verdict(self._problem(ctx) is None, self._problem(ctx) or "Docker answers"), 60, 3)
        if not v.ok:
            return Verdict(False, v.detail, "run `sk-estate up --execute --from docker`")
        ver = docker_version(ctx)
        return Verdict(True, f"Docker {ver[0]}.{ver[1]}")


# ----------------------------------------------------------------- swarm ----

def swarm_info(ctx: Context) -> dict:
    p = ctx.runner.run(["docker", "info", "--format", "{{json .Swarm}}"], timeout=60)
    try:
        data = json.loads(p.out)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def swarm_nodes(ctx: Context) -> list[dict]:
    p = ctx.runner.run(["docker", "node", "ls", "--format", "{{json .}}"], timeout=60)
    out = []
    for line in p.out.splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


class Swarm(Step):
    id, title = "swarm", "Single-node Swarm"

    def inputs(self, ctx):
        return {"pool": ctx.settings["swarm"]["default_addr_pool"]}

    def _state(self, ctx: Context) -> str:
        return str(swarm_info(ctx).get("LocalNodeState", "")).lower()

    def preview(self, ctx):
        st = self._state(ctx)
        if st == "active":
            return Preview(False, "Swarm is active")
        return Preview(True, "would run docker swarm init" + (f" with default pool {self.inputs(ctx)['pool']}" if self.inputs(ctx)["pool"] else ""))

    def apply(self, ctx):
        info = swarm_info(ctx)
        st = str(info.get("LocalNodeState", "")).lower()
        if st == "active":
            if not info.get("ControlAvailable") or int(info.get("Nodes") or 0) > 1:
                raise _fail("this machine is part of a multi-node Swarm or is not a manager",
                            "the starter estate is single-node: leave the swarm (`docker swarm leave --force`) or use another host")
            pool = ctx.settings["swarm"]["default_addr_pool"]
            if pool:
                got = ctx.runner.run(["docker", "info", "--format", "{{json .Swarm.Cluster.DefaultAddrPool}}"], timeout=30)
                try:
                    have = json.loads(got.out) if got.ok else None
                except ValueError:
                    have = None
                if isinstance(have, list) and pool not in have:
                    ctx.warn(f"swarm: it was created with address pool {', '.join(have) or 'the default'}, not {pool} "
                             "(a pool cannot change in place: `docker swarm leave --force` and re-run to apply it)")
            return Outcome(False, "Swarm already active")
        if st not in ("inactive", ""):
            raise _fail(f"Swarm is in state {st!r}", "run `docker swarm leave --force` on this machine, then `sk-estate up --execute --from swarm`")
        addr = default_route_address(ctx, 4)
        if not addr:
            raise _fail("cannot find this machine's default-route IPv4 address for --advertise-addr",
                        "give the machine a default route, then run `sk-estate up --execute --from swarm`")
        argv = ["docker", "swarm", "init", "--advertise-addr", addr]
        pool = ctx.settings["swarm"]["default_addr_pool"]
        if pool:
            argv += ["--default-addr-pool", pool]
        p = ctx.runner.run(argv, timeout=120)
        if not p.ok:
            raise _fail(f"docker swarm init failed: {ctx.redact(p.err.strip()[:200])}",
                        "fix the cause (`docker swarm init --help`), then `sk-estate up --execute --from swarm`")
        return Outcome(True, f"swarm initialised on {addr}" + (f", default pool {pool}" if pool else ""))

    def verify(self, ctx):
        info = swarm_info(ctx)
        nodes = swarm_nodes(ctx)
        ok = (str(info.get("LocalNodeState", "")).lower() == "active" and bool(info.get("ControlAvailable"))
              and len(nodes) == 1 and nodes[0].get("Status") == "Ready" and nodes[0].get("Availability") == "Active")
        if ok:
            ctx.state.facts["swarm_node_id"] = info.get("NodeID", "")
        return Verdict(ok, "one node, manager, active" if ok else "Swarm is not a single active manager node",
                       "run `docker node ls`; fix it or `sk-estate up --execute --from swarm`")


# --------------------------------------------------------------- datadir ----

class DataDir(Step):
    id, title = "datadir", "/var/data layout"

    def _missing(self, ctx: Context) -> list[str]:
        base = ctx.path("/var/data")
        return [str(base / d) for d in ("", *DATA_DIRS) if not (base / d).is_dir()]

    def preview(self, ctx):
        m = self._missing(ctx)
        return Preview(bool(m), ("would create " + ", ".join(m)) if m else "present")

    def apply(self, ctx):
        m = self._missing(ctx)
        base = ctx.path("/var/data")
        for d in ("", *DATA_DIRS):
            (base / d).mkdir(parents=True, exist_ok=True)
            os.chmod(base / d, 0o755)
        return Outcome(bool(m), "created /var/data/{config,runtime,logs}" if m else "present")

    def verify(self, ctx):
        m = self._missing(ctx)
        return Verdict(not m, "present" if not m else "missing " + ", ".join(m), "run `sk-estate up --execute --from datadir`")

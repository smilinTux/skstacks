"""What every `up` step shares: the process runner, the redactor, the context, the Step type.

All side effects of `up` go through `Runner.run` (subprocess), `Context.path` (files
on the host, rooted at `host_root` so tests can use a temp dir) and the context's
clock. Tests replace the runner with a fake; nothing here is imported by the CLI
before `up` runs.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import yaml

from .. import EXIT_DATA, EXIT_FAILED, EXIT_UNSUPPORTED, EstateError, scrubbed_env
from .. import framework as framework_mod
from .. import instance as instance_mod
from .. import settings as settings_mod
from .. import vault as vault_mod
from ..state import State

ENV = "prod"
ROLE_TIER = {"skfence": "core", "sksec": "core"}
MIN_SECRET_LEN = 6


# ------------------------------------------------------------- redaction ----

class Redactor:
    """Masks every known secret value in text that is logged, shown or stored."""

    def __init__(self) -> None:
        self._values: list[str] = []

    def add_tree(self, tree: object) -> None:
        if isinstance(tree, dict):
            for v in tree.values():
                self.add_tree(v)
        elif isinstance(tree, (list, tuple)):
            for v in tree:
                self.add_tree(v)
        elif isinstance(tree, str) and len(tree.strip()) >= MIN_SECRET_LEN:
            if tree not in self._values:
                self._values.append(tree)
                self._values.sort(key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for v in self._values:
            if v in text:
                text = text.replace(v, "<redacted>")
        return text


# ---------------------------------------------------------------- runner ----

@dataclass
class Proc:
    rc: int
    out: str = ""
    err: str = ""

    @property
    def ok(self) -> bool:
        return self.rc == 0


class Runner:
    """Runs child processes. A missing binary is rc 127, a timeout rc 124: never an exception.

    `argv` must never hold a secret (callers pass secrets by file or environment); every
    argv is appended, redacted, to the run's command log.
    """

    # How long to wait for the output reader after a child was killed, or has exited.
    JOIN_AFTER_KILL = 5
    JOIN_AFTER_EXIT = 30

    def __init__(self, redact: Callable[[str], str], command_log: Path | None = None, lock_fd: int | None = None):
        self.redact = redact
        self.command_log = command_log
        # The instance lock's descriptor: every child inherits it, so the flock outlives a killed
        # parent for as long as any child (ansible-playbook and its workers) is still running.
        self.lock_fd = lock_fd

    def _log(self, line: str) -> None:
        if self.command_log is not None:
            try:
                fd = os.open(self.command_log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with os.fdopen(fd, "a") as fh:
                    fh.write(self.redact(line) + "\n")
            except OSError:
                pass

    def run(self, argv: list[str], *, env: dict | None = None, input: str | None = None,
            timeout: int = 300, cwd: Path | None = None, log_path: Path | None = None) -> Proc:
        """Run `argv`. With `log_path` the output is streamed to that file (0600), then masked in place
        and returned (as `out`, the last 200 kB); without it stdout and stderr are returned."""
        self._log("$ " + " ".join(argv))
        if log_path is None:
            return self._exec(argv, env, input, timeout, cwd, None)
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "ab") as fh:
            proc = self._exec(argv, env, input, timeout, cwd, fh)
        text = self.redact(Path(log_path).read_text(errors="replace"))
        Path(log_path).write_text(text)
        return Proc(proc.rc, text[-200_000:], proc.err)

    def _exec(self, argv, env, input, timeout, cwd, fh) -> Proc:
        """The one place a child process starts (tests replace it).

        With `fh` the child's output is copied to it line by line through the redactor, so a secret
        never sits in a log, not even while the step is still running or after a kill."""
        keep = (self.lock_fd,) if self.lock_fd is not None else ()
        if env is None:
            env = scrubbed_env()  # never hand a child an exported SK_ESTATE_*_TOKEN
        try:
            if fh is None:
                res = subprocess.run(argv, input=input, capture_output=True, text=True, env=env, cwd=cwd,
                                     timeout=timeout, pass_fds=keep)
                return Proc(res.returncode, res.stdout, res.stderr)
            child = subprocess.Popen(argv, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=cwd, pass_fds=keep)

            stop = threading.Event()

            def pump() -> None:
                # Once the caller has given up on the pipe (stop is set, the log file is closed and
                # re-read), a grandchild that kept it open must not make this thread write to a closed
                # file: that would print a traceback to stderr, and it would bypass the final masking.
                try:
                    for line in iter(child.stdout.readline, b""):
                        if stop.is_set():
                            return
                        fh.write(self.redact(line.decode(errors="replace")).encode())
                        fh.flush()
                except (OSError, ValueError):
                    return  # the log file was closed under us, or the pipe went away: nothing left to copy

            reader = threading.Thread(target=pump, daemon=True)
            reader.start()
            if input is not None:
                try:
                    child.stdin.write(input.encode())
                    child.stdin.close()
                except OSError:
                    pass
            try:
                rc = child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                reader.join(self.JOIN_AFTER_KILL)
                stop.set()
                return Proc(124, "", f"{Path(argv[0]).name} timed out after {timeout}s")
            reader.join(self.JOIN_AFTER_EXIT)
            stop.set()
            return Proc(rc)
        except FileNotFoundError:
            return Proc(127, "", f"{argv[0]}: not found")
        except subprocess.TimeoutExpired:
            return Proc(124, "", f"{Path(argv[0]).name} timed out after {timeout}s")


# ------------------------------------------------------------------ apps ----

@dataclass
class AppInfo:
    name: str
    kind: str
    host: str
    requested: str
    effective: str
    port: int
    health: str | None
    digest: str


# --------------------------------------------------------------- results ----

@dataclass
class Verdict:
    ok: bool
    detail: str = ""
    next_action: str | None = None
    stale: bool = False  # not ok only because a recorded baseline no longer applies (nothing is known to be wrong)


@dataclass
class Outcome:
    changed: bool
    detail: str = ""


@dataclass
class Preview:
    changes: bool
    detail: str = ""


class NeedsHuman(Exception):
    """A human action is pending (exit 75). `kind` and `url` go into `needs_human`."""

    def __init__(self, kind: str, url: str, message: str, next_action: str):
        super().__init__(message)
        self.kind, self.url, self.next_action = kind, url, next_action


# --------------------------------------------------------------- context ----

def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Context:
    instance: Path
    settings: dict
    state: State
    runner: Runner
    redact: Redactor
    run_dir: Path
    execute: bool = False
    host_root: Path = Path("/")
    framework: Path = field(default_factory=framework_mod.framework_root)
    environ: dict = field(default_factory=lambda: dict(os.environ))
    now: Callable[[], str] = utc_now
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    wait_scale: float = 1.0           # tests shrink every wait
    run_preflight: Callable[["Context"], list] | None = None
    port_in_use: Callable[[int], bool] | None = None   # None: the real host check preflight uses
    console: bool = False              # --console: the operator is on a console, not an SSH session
    getppid: Callable[[], int] = os.getppid
    proc_root: Path = Path("/proc")
    warnings: list = field(default_factory=list)
    hostname: Callable[[], str] = instance_mod.short_hostname
    build_venv: Callable[[Path], bool] = instance_mod.build_controller_venv
    cache: dict = field(default_factory=dict)

    # ------------------------------------------------------------ paths ----
    def path(self, absolute: str | Path) -> Path:
        """A host path, relocated under host_root (identity in production)."""
        p = Path(absolute)
        return self.host_root / p.relative_to("/") if self.host_root != Path("/") else p

    @property
    def venv_bin(self) -> Path:
        return self.instance / instance_mod.STATE_DIR / "venv" / "bin"

    @property
    def env_name(self) -> str:
        return ENV

    # ---------------------------------------------------------- secrets ----
    def vault(self) -> vault_mod.Vault:
        if "vault" not in self.cache:
            pw = Path(self.settings["vault_password_file"])
            self.cache["vault"] = vault_mod.Vault(pw, vault_mod.find_binary(self.instance))
        return self.cache["vault"]

    def secrets(self) -> dict:
        if "secrets" not in self.cache:
            data = self.vault().load_yaml(self.instance / instance_mod.SECRETS_FILE)
            self.cache["secrets"] = data
            self.redact.add_tree(data)
        return self.cache["secrets"]

    # ------------------------------------------------------------- apps ----
    def schema(self):
        if "schema" not in self.cache:
            self.cache["schema"] = framework_mod.load_app_schema(self.framework)
        return self.cache["schema"]

    def apps(self) -> list[AppInfo]:
        if "apps" not in self.cache:
            self.cache["apps"] = load_apps(self)
        return self.cache["apps"]

    # ------------------------------------------------------------- misc ----
    def env_for_children(self, extra: dict | None = None) -> dict:
        env = scrubbed_env()
        env.update(extra or {})
        return env

    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    def crowdsec_on(self) -> bool:
        """Is CrowdSec on at the edge of this estate? Decided from durable signals, never the state file alone.

        Any one is enough: edge.final completed in state; the live skfence `middlewares.yml` already
        names the bouncer; the skfence vault already says CROWDSEC_ENABLED true (the vault `init`
        writes says false, so true was set by an earlier run); or BOTH the skfence Traefik service and
        the sksec CrowdSec service already exist. Only a true first install (none of them) deploys the
        edge with CrowdSec off, so a re-run of `edge` on a live estate (new framework commit, an
        override change, a deleted state file) never turns it off."""
        if self.state.is_done("edge.final"):
            return True
        if "crowdsec" in self.cache:
            return self.cache["crowdsec"]
        on = self._crowdsec_signal()
        if on:
            self.cache["crowdsec"] = True  # once seen on, always on for this run (never cache "off")
        return on

    def _estate_exists(self) -> bool:
        """Is there any sign of an estate on this host already (files or state, not Docker)?"""
        if self.path("/var/data/config/skfence-prod").exists():
            return True
        # Steps that run before Docker exists (preflight, host packages, controller, render) say nothing
        # about an estate: a first install interrupted there must still be able to start the daemon.
        before_docker = ("preflight", "controller", "render", "host.")
        return any(isinstance(rec, dict) and rec.get("status") == "done" and not sid.startswith(before_docker)
                   for sid, rec in self.state.data.get("steps", {}).items())

    def _crowdsec_signal(self) -> bool:
        """The durable signals, files and vault first, Docker last. A signal that exists but cannot be
        read is an error, never "off": guessing "first install" on a live estate would turn the shield off.

        Docker is asked only when the files and the vault have not already answered "on". If nothing on
        the host shows an estate (no skfence config, no finished step), a Docker that does not answer is
        a first install: the Docker step is the one that starts the daemon, and this runs before it. On a
        host that does show an estate, a Docker error stops the run."""
        mw = self.path("/var/data/config/skfence-prod/dynamic/middlewares.yml")
        if mw.exists():
            try:
                if "crowdsec-bouncer@file" in mw.read_text():
                    return True
            except OSError as exc:
                raise EstateError(f"cannot read {mw} ({type(exc).__name__}), so CrowdSec's state is unknown",
                                  EXIT_FAILED, "fix its permissions, then run `sk-estate up --execute` again") from None
        dest = self.instance / instance_mod.role_vault_rel("skfence")
        vault_on = False
        if dest.exists():
            try:
                data = yaml.safe_load(self.vault().view_text(dest))
            except (EstateError, yaml.YAMLError):
                raise EstateError(f"cannot decrypt or parse {dest.name}, so CrowdSec's state is unknown", EXIT_FAILED,
                                  "restore the vault password file this instance was created with, then run `sk-estate up --execute` again") from None
            vault_on = bool(((data or {}).get("skfence") or {}).get("CROWDSEC_ENABLED"))
        if vault_on:
            return True  # an existing estate whose vault answers: Docker is not asked
        # The edge service counts only together with the shield: an install interrupted after the first
        # edge deploy and before the shield has the traefik service but never had CrowdSec, so it keeps
        # first-install semantics (CrowdSec off until edge.final). The vault `init` writes says off.
        strict = self._estate_exists()
        try:
            both = self.service_exists("skfence-prod_traefik") and self.service_exists("sksec-prod_crowdsec")
        except EstateError:
            if strict:
                raise
            self.warn("docker did not answer: CrowdSec is treated as off, as on a first install (no estate was found on this host)")
            return False
        return both  # the edge and its shield already exist: this is not a first install

    def service_exists(self, name: str) -> bool:
        """Does this Swarm service exist? Only "no such service" (or no Swarm manager, or no Docker binary
        yet, as on a blank host) means no. Any other Docker error (daemon down, timeout, permission) is
        an error: guessing "absent" on a live estate would turn the shield off."""
        p = self.runner.run(["docker", "service", "inspect", name], timeout=60)
        if p.ok:
            return True
        said = (p.err + "\n" + p.out).lower()
        if p.rc == 127 or "no such service" in said or "not a swarm manager" in said:
            return False
        raise EstateError(f"cannot ask Docker whether {name} exists (exit {p.rc}: {self.redact((p.err or p.out).strip()[:160])}), "
                          "so CrowdSec's state is unknown", EXIT_FAILED,
                          "make sure Docker answers (`docker info`), then run `sk-estate up --execute` again")

    def impatient(self):
        """`with ctx.impatient():` verifications probe once and never wait (used for the skip check)."""
        return _Impatient(self)

    def log_path(self, name: str) -> Path:
        self.run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        return self.run_dir / f"{name}.log"


class _Impatient:
    def __init__(self, ctx: Context):
        self.ctx, self.saved = ctx, ctx.wait_scale

    def __enter__(self):
        self.ctx.wait_scale = 0.0

    def __exit__(self, *exc):
        self.ctx.wait_scale = self.saved


def render_roles(ctx: Context, crowdsec: bool | None = None) -> dict[str, dict]:
    """Every role vault's plaintext mapping for the estate as it stands now.

    Starts from init's renderer (instance.render_role_vaults) and adds what only `up` knows:
    the apps' hostnames at their effective visibility (from app_schema), the tailnet
    addresses once the tailnet step has run, an `auto` public address, and whether
    CrowdSec is on at the edge (`crowdsec`; default: once edge.final has completed).
    """
    s = ctx.settings
    hosts = [{"name": a.host, "visibility": a.effective} for a in ctx.apps()]
    roles = instance_mod.render_role_vaults(s, ctx.secrets(), hosts)
    roles["skfence"]["skfence"]["CROWDSEC_ENABLED"] = ctx.crowdsec_on() if crowdsec is None else crowdsec
    door, facts, pa = roles["skdoor"]["skdoor"], ctx.state.facts, s["public_address"]
    if facts.get("tailnet_ipv4"):
        door["PRIVATE_ADDRESS_V4"] = facts["tailnet_ipv4"]
    if facts.get("tailnet_ipv6"):
        door["PRIVATE_ADDRESS_V6"] = facts["tailnet_ipv6"]
    for fam in (4, 6):
        if pa[f"ipv{fam}"] == "auto":
            if not facts.get(f"public_ipv{fam}"):
                facts[f"public_ipv{fam}"] = default_route_address(ctx, fam)
            door[f"PUBLIC_ADDRESS_V{fam}"] = facts[f"public_ipv{fam}"]
    for role, extra in s["overrides"].items():  # overrides always win, as in init
        roles[role][role].update(extra)
    return roles


def role_text(content: dict) -> str:
    return instance_mod.dump_yaml(content, instance_mod.HEADER)


def load_apps(ctx: Context) -> list[AppInfo]:
    """Every apps/*.yml, validated and resolved by the framework's own app_schema (never a copy)."""
    s = ctx.settings
    schema = ctx.schema()
    cidrs = settings_mod.effective_private_client_cidrs(s)
    tailnet_only = s["profile"] == "tailnet"
    flat = s["hostnames"] == "flat"
    out: list[AppInfo] = []
    problems: list[str] = []
    for f in sorted((ctx.instance / "apps").glob("*.yml")):
        raw = f.read_bytes()
        try:
            data = yaml.safe_load(raw)
        except yaml.YAMLError:
            problems.append(f"apps/{f.name}: not valid YAML")
            continue
        errs = schema.validate(data, f.stem)
        if errs:
            problems += [f"apps/{f.name}: {e}" for e in errs]
            continue
        eff, err = framework_mod.effective_visibility(schema, data.get("visibility", "sso"), tailnet_only, cidrs,
                                                      s["swarm"]["default_addr_pool"])
        err = settings_mod.private_app_hint(s, err, data.get("visibility", "sso"))
        if err:
            problems.append(f"apps/{f.name}: {err}")
            continue
        label = data.get("hostname") or data["name"]
        clash = settings_mod.framework_host_clash(s, label)
        if clash:
            problems.append(f"apps/{f.name}: its host would take {clash}")
            continue
        out.append(AppInfo(
            name=data["name"], kind=data.get("kind", "container"),
            host=schema.fqdn(label, ENV, flat, s["domain"], s["cluster_name"]),
            requested=data.get("visibility", "sso"), effective=eff, port=int(data["port"]),
            health=data.get("health"), digest=hashlib.sha256(raw).hexdigest()))
    if problems:
        raise EstateError("; ".join(problems), EXIT_DATA,
                          "fix the app file(s) named above (`sk-estate app add --force`, or edit apps/<name>.yml)")
    return out


# ------------------------------------------------------------------ step ----

class Step:
    id = ""
    title = ""
    version = 1                    # bump when the step's own code changes meaning (part of the fingerprint)
    always = False                 # re-run every time (cheap, read-mostly): never skipped by state
    playbooks: tuple[str, ...] = ()  # framework-relative playbooks the step runs (checked before anything starts)

    def enabled(self, ctx: Context) -> str | None:
        """None to run, else the reason this step does not apply to the estate."""
        return None

    def inputs(self, ctx: Context) -> object:
        return None

    def fingerprint(self, ctx: Context) -> str:
        from ..state import fingerprint
        return fingerprint({"step": self.id, "version": self.version,
                            "framework": ctx.state.data.get("framework_commit", ""),
                            "inputs": self.inputs(ctx)})

    def preview(self, ctx: Context) -> Preview:
        return Preview(True, self.title)

    def apply(self, ctx: Context) -> Outcome:
        raise NotImplementedError

    def verify(self, ctx: Context) -> Verdict:
        return Verdict(True)


# --------------------------------------------------------------- helpers ----

def wait_until(ctx: Context, probe: Callable[[], Verdict], timeout: float, interval: float = 5.0) -> Verdict:
    """Poll `probe` until it passes or `timeout` (scaled) passes; return the last verdict."""
    limit = timeout * ctx.wait_scale
    start = ctx.clock()
    while True:
        v = probe()
        if v.ok or ctx.clock() - start >= limit:
            return v
        ctx.sleep(interval * ctx.wait_scale)


def service_replicas(ctx: Context) -> dict[str, tuple[int, int]]:
    """`docker service ls` as {name: (running, desired)}; empty when docker is not answering."""
    p = ctx.runner.run(["docker", "service", "ls", "--format", "{{.Name}} {{.Replicas}}"], timeout=60)
    out: dict[str, tuple[int, int]] = {}
    if not p.ok:
        return out
    for line in p.out.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            m = re.match(r"^(\d+)/(\d+)", parts[1])
            done = re.search(r"\((\d+)/(\d+) completed\)", line)  # a replicated job: "0/1 (1/1 completed)"
            if done and done.group(1) == done.group(2):
                out[parts[0]] = (int(done.group(2)), int(done.group(2)))
            elif m:
                out[parts[0]] = (int(m.group(1)), int(m.group(2)))
    return out


def services_up(ctx: Context, names: list[str]) -> Verdict:
    have = service_replicas(ctx)
    bad = []
    for n in names:
        run, want = have.get(n, (0, 0))
        if want < 1 or run < want:
            bad.append(f"{n} {run}/{want}" if n in have else f"{n} missing")
    if bad:
        return Verdict(False, "not running: " + ", ".join(bad))
    return Verdict(True, ", ".join(f"{n} {have[n][0]}/{have[n][1]}" for n in names))


def curl_status(ctx: Context, host: str, path: str = "/", pin: bool = True) -> tuple[int, str]:
    """HTTPS to 127.0.0.1 with the name pinned by --resolve (no DNS exists yet; -k, certificates are doctor's).

    Returns (status, redirect_url); (0, "") when nothing answered. Never follows a redirect."""
    argv = ["curl", "-sk", "-o", "/dev/null", "-w", "%{http_code} %{redirect_url}", "--max-time", "15"]
    if pin:
        argv += ["--resolve", f"{host}:443:127.0.0.1"]
    p = ctx.runner.run(argv + [f"https://{host}{path}"], timeout=30)
    m = re.match(r"^(\d{3})\s*(\S*)", p.out.strip())
    if not p.ok and not m:
        return 0, ""
    return (int(m.group(1)), m.group(2)) if m else (0, "")


def read_probe(framework: Path, role: str) -> dict:
    """services and http_checks from a role's probe.yml (the skstacks-deploy format); {} when absent."""
    for tier in ("optional", "core"):
        f = framework / "v1" / "ansible" / tier / role / "probe.yml"
        if f.is_file():
            try:
                data = yaml.safe_load(f.read_text()) or {}
            except yaml.YAMLError:
                return {}
            return data if isinstance(data, dict) else {}
    return {}


def role_playbook(role: str) -> str:
    return f"v1/ansible/{ROLE_TIER.get(role, 'optional')}/{role}/deploy_{role}-{ENV}.yml"


def write_role_vault(ctx: Context, role: str, text: str) -> bool:
    """Encrypt a role's plaintext vars into the instance unless the file already holds them. True if rewritten."""
    dest = ctx.instance / instance_mod.role_vault_rel(role)
    dest.parent.mkdir(parents=True, exist_ok=True)
    return ctx.vault().write_if_changed(dest, text)


def run_playbook(ctx: Context, step_id: str, playbook: str, extra: list[str] | None = None,
                 timeout: int = 3600) -> Proc:
    """ansible-playbook against the instance inventory. The vault password goes by file, secrets stay in
    the vaults; output goes to the run directory's log for the step, never to the terminal."""
    pb = ctx.framework / playbook
    cmd = [str(ctx.venv_bin / "ansible-playbook"), "-i", str(ctx.instance / instance_mod.INVENTORY_REL), str(pb),
           "--vault-password-file", str(ctx.settings["vault_password_file"]),
           "-e", f"skstacks_vault_dir={ctx.instance / 'v1' / 'ansible'}"]
    for item in extra or []:
        cmd += ["-e", item]
    env = ctx.env_for_children({
        "ANSIBLE_NOCOLOR": "1", "ANSIBLE_FORCE_COLOR": "0",
        "PATH": f"{ctx.venv_bin}{os.pathsep}{os.environ.get('PATH', '')}"})
    return ctx.runner.run(cmd, env=env, cwd=ctx.instance, timeout=timeout, log_path=ctx.log_path(step_id.replace('.', '-')))


def playbook_failure(ctx: Context, step_id: str, proc: Proc, what: str) -> EstateError:
    tail = [ln for ln in proc.out.splitlines() if ln.strip()][-6:]
    detail = " | ".join(ln.strip()[:160] for ln in tail) if tail else "no output"
    log = ctx.log_path(step_id.replace(".", "-"))
    return EstateError(
        f"{what} failed (ansible-playbook exit {proc.rc}): {ctx.redact(detail)}", EXIT_FAILED,
        f"read {log}, fix the cause, then run `sk-estate up --execute --from {step_id}` (it resumes here)")


def play_changed(output: str) -> bool:
    """True when the play recap reports `changed=N` with N > 0 on any host."""
    return any(int(n) > 0 for n in re.findall(r"\bchanged=(\d+)", output))


def default_route_address(ctx: Context, family: int) -> str:
    probe = "192.0.2.1" if family == 4 else "2001:db8::1"  # documentation addresses: only the route is read
    p = ctx.runner.run(["ip", "-j", f"-{family}", "route", "get", probe], timeout=15)
    try:
        return str(json.loads(p.out)[0]["prefsrc"]) if p.ok else ""
    except (ValueError, KeyError, IndexError, TypeError):
        return ""


def check_roles_present(ctx: Context, playbooks: list[str]) -> None:
    missing = [p for p in playbooks if not (ctx.framework / p).is_file()]
    if missing:
        raise EstateError(
            f"the framework at {ctx.framework} lacks: {', '.join(missing)}", EXIT_UNSUPPORTED,
            "pin a framework release that includes these roles (framework_ref in estate.yml, then `sk-estate init --update`)")

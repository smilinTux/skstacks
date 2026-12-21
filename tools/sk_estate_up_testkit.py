"""A simulated host for the `sk-estate up` tests (not a test file).

`FakeWorld` is a Runner whose subprocess layer is a small state machine: dpkg, apt, docker,
swarm services, nft, tailscale facts, ansible-playbook (per role), curl through the edge, `ak shell`
and cscli. It changes nothing on this machine: file effects land under `host_root` (a temp dir),
every command and its environment keys are recorded in `calls`, and a test can make any step fail,
hang up for a login, or die mid-run (`kill_on`).

The framework tree the tests use (`make_framework`) holds empty playbooks and the checkout's real
`app_schema.py`, so visibility and hostnames in these tests come from the framework's own functions.
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import sk_estate_testkit as kit  # noqa: E402
from sk_estate import scrubbed_env  # noqa: E402
from sk_estate.steps.base import Proc, Runner  # noqa: E402

REAL_SCHEMA = HERE.parent / "v1" / "ansible" / "optional" / "skapp" / "app_schema.py"

PROBE_SKSSO = ("services: [server, worker, postgres, postgres-db-backup, redis, capauth]\nmode: swarm\n"
               "schema_changing: true\nhttp_checks:\n  - {name: flow, path: /if/flow/default-authentication-flow/, "
               "method: GET, expect_status: 200}\n")
ROLES = {"skfence": "core", "sksec": "core", "sksso": "optional", "skdoor": "optional",
         "sktailnet": "optional", "skhostfw": "optional", "skapp": "optional"}


def make_framework(root: Path, roles=ROLES, schema: str | None = None) -> Path:
    for role, tier in roles.items():
        d = root / "v1" / "ansible" / tier / role
        d.mkdir(parents=True, exist_ok=True)
        (d / f"deploy_{role}-prod.yml").write_text("---\n")
    sso = root / "v1" / "ansible" / "optional" / "sksso"
    if sso.is_dir():
        (sso / "probe.yml").write_text(PROBE_SKSSO)
    if schema is None:  # the framework's own validator, read from this checkout (never a copy in the tree)
        schema = REAL_SCHEMA.read_text()
    if schema:
        d = root / "v1" / "ansible" / "optional" / "skapp"
        d.mkdir(parents=True, exist_ok=True)
        (d / "app_schema.py").write_text(schema)
    return root


class Killed(BaseException):
    """Stands for the process being killed: not an Exception, so nothing in `up` can catch it."""


def _found(argv: list[str], *words: str) -> bool:
    return all(w in argv for w in words)


@dataclass
class FakeWorld(Runner):
    host_root: Path = Path("/")
    instance: Path = Path("/")
    calls: list = field(default_factory=list)       # [(argv, env_keys, env_values, input)]
    # --- the machine
    packages: set = field(default_factory=lambda: {"base-files"})
    docker_version: str | None = None
    docker_enabled: bool = False
    docker_key_fpr: str = "9DC858229FC7DD38854AE2D88D81803C0EBFCD88"
    swarm: str = "inactive"
    services: dict = field(default_factory=dict)    # name -> (running, desired)
    stacks: set = field(default_factory=set)
    nft_loaded: bool = False
    nft_matches_file: bool = True
    nft_version: str = "nftables v1.0.9 (Old Doris #5)"
    nft_reload_resets: bool = True                  # the skhostfw play reloads the table from the rule file (drops a hand edit)
    nft_live_extra: str = ""                        # appended to the live table listing (a hand edit of the firewall)
    service_inspect_error: str = ""                 # stderr of `docker service inspect <missing>` (default: "no such service")
    service_inspect_error_until_swarm: bool = False  # the error holds only until the Swarm exists (a daemon not started yet)
    tailnet_login_needed: bool = False
    tailnet_ip: str = "198.51.100.77"
    # --- programmable behaviour
    fail_playbook: dict = field(default_factory=dict)   # role (or role:app) -> exit code
    play_output: dict = field(default_factory=dict)     # role -> extra output text
    kill_on: str | None = None                          # role: raise Killed when its playbook runs
    ak_replies: list = field(default_factory=list)      # queued `admin:` lines, then "ok (added)"
    curl_override: dict = field(default_factory=dict)   # (host, path) or host -> (code, redirect)
    bouncer_state: str = "fresh"                        # fresh | stale | future | wrong_name | none | renamed | renamed_stale | other_fresh | lookalike_fresh
    unshare_mode: str = "ok"                            # ok | missing | denied | nft_error
    ak_traceback: bool = False
    outpost_host: str = ""                              # the configured outpost's authentik_host in the fake Authentik
    outpost_present: bool = True                        # False: the outpost is not in Authentik yet
    outpost_reply: str = ""                             # a fixed `outpost:` line, when set
    outpost_traceback: bool = False                     # the outpost script fails inside `ak shell`
    swarm_pool: list = field(default_factory=lambda: ["10.0.0.0/8"])
    deploy_log: list = field(default_factory=list)      # every playbook run that succeeded: (role, app, vault vars)
    cf_status: dict | None = None
    deployed: dict = field(default_factory=dict)        # role -> vault plaintext at last deploy
    clock_now: object = None                            # callable returning the context's "now" (so pull times follow it)
    images: dict = field(default_factory=dict)          # service -> image reference in its spec (default: pinned)

    def __post_init__(self):
        Runner.__init__(self, lambda t: t, None)

    # ------------------------------------------------------------ helpers ----
    def names(self, argv_filter=None) -> list[list[str]]:
        return [c[0] for c in self.calls if argv_filter is None or argv_filter(c[0])]

    def playbook_calls(self, role: str | None = None) -> list[list[str]]:
        return [a for a in self.names(lambda a: a and Path(a[0]).name == "ansible-playbook" and "--version" not in a)
                if role is None or any(f"deploy_{role}-prod.yml" in x for x in a)]

    def _path(self, p: str) -> Path:
        return self.host_root / p.lstrip("/")

    def _write(self, p: str, text: str) -> None:
        f = self._path(p)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)

    def _sso_label(self) -> str:
        return self._vault("sksso").get("SSO_LABEL") or "sso"

    def _vault(self, role: str) -> dict:
        tier = ROLES[role]
        return kit.decrypt(self.instance / "v1" / "ansible" / tier / "group_vars" / "prod" / f"{role}-prod_vault.yml")[role]

    # ------------------------------------------------------------ the host ----
    def _exec(self, argv, env, input, timeout, cwd, fh) -> Proc:
        env = env if env is not None else scrubbed_env()  # what the real Runner passes to the child
        self.calls.append((list(argv), set(env), dict(env), input))
        proc = self._dispatch(list(argv), env or {}, input)
        if fh is not None:
            fh.write(proc.out.encode())
            return Proc(proc.rc)
        return proc

    def _dispatch(self, a: list[str], env: dict, input: str | None) -> Proc:
        exe = Path(a[0]).name
        if exe == "dpkg" and a[1] == "-s":
            ok = a[2] in self.packages
            return Proc(0 if ok else 1, "Status: install ok installed\n" if ok else "")
        if exe == "dpkg":
            return Proc(0, "amd64\n")
        if exe == "apt-get":
            if a[1] == "install":
                pk = [x for x in a[2:] if not x.startswith("-")]
                self.packages |= set(pk)
                if "docker-ce" in pk:
                    self.docker_version = "27.3.1"
            return Proc(0)
        if exe == "curl":
            return self._curl(a)
        if exe == "gpg":
            return Proc(0, f"fpr:::::::::{self.docker_key_fpr}:\n")
        if exe == "systemctl":
            if a[1] == "enable":
                self.docker_enabled = True
                return Proc(0)
            return Proc(0 if self.docker_enabled else 1)
        if exe == "docker":
            return self._docker(a, env, input)
        if exe == "ip":
            return Proc(0, json.dumps([{"dst": "192.0.2.1", "prefsrc": "192.0.2.10"}]))
        if exe == "git":
            return Proc(0, "0123abc\n")
        if exe == "ansible-playbook":
            return self._ansible(a)
        if exe == "ansible-galaxy":
            return Proc(0, json.dumps({"/x": {"community.docker": {"version": "4.8.11"},
                                              "community.general": {"version": "11.4.10"}}}))
        if exe == "ansible-inventory":
            return Proc(0, json.dumps({"_meta": {"hostvars": {}}}))
        if exe == "nft":
            if a[1:] == ["--version"]:
                return Proc(0, self.nft_version + "\n")
            return Proc(0 if self.nft_loaded else 1, ("table inet skhostfw {}\n" + self.nft_live_extra) if self.nft_loaded else "")
        if exe == "unshare":
            if a[2:] == ["true"]:
                return {"missing": Proc(127, "", "unshare: not found"), "denied": Proc(1, "", "Operation not permitted")}.get(
                    self.unshare_mode, Proc(0))
            if self.unshare_mode == "nft_error":
                return Proc(1, "", "Error: syntax error")
            return Proc(0, "table inet skhostfw {}\n" if self.nft_matches_file else "table inet skhostfw { other }\n")
        if exe == "snap":
            return Proc(127, "", "snap: not found")
        if exe == "ss":
            return Proc(0, "LISTEN 0 4096 192.0.2.1:8080 0.0.0.0:*\n")
        if exe == "python" or exe == "python3":
            return self._cf_status()
        return Proc(127, "", f"{a[0]}: not found")

    def _cf_status(self) -> Proc:
        body = self.cf_status or {"errors": [], "status": {"tunnel": {"status": "healthy", "connections": 4},
                                                          "ingress_matches": True, "dns": [{"name": "x", "ok": True}]}}
        return Proc(0, json.dumps(body, indent=2, sort_keys=True) + "\n")  # as cf_api.py prints it

    def _curl(self, a: list[str]) -> Proc:
        url = a[-1]
        if "-o" in a and a[a.index("-o") + 1] != "/dev/null":  # a download to a file
            self._write(a[a.index("-o") + 1].replace(str(self.host_root), ""), "KEY\n")
            return Proc(0)
        if url.endswith(":8082/ping"):
            return Proc(0 if "skfence-prod_traefik" in self.services else 7, "OK" if "skfence-prod_traefik" in self.services else "")
        m = re.match(r"https://([^/]+)(/.*)?$", url)
        host, path = m.group(1), m.group(2) or "/"
        for key in ((host, path), host):
            if key in self.curl_override:
                code, redirect = self.curl_override[key]
                return Proc(0, f"{code} {redirect}")
        if "skfence-prod_traefik" not in self.services:
            return Proc(7, "000 ")
        if host == "127.0.0.1":
            return Proc(0, "404 ")
        # the login router answers only for the label the sksso vault carries (SSO_LABEL, default sso)
        if host.startswith(self._sso_label() + ".") and "sksso-prod_server" in self.services:
            return Proc(0, "200 ")
        return Proc(0, "404 ")

    def _docker(self, a: list[str], env: dict, input: str | None) -> Proc:
        sub = a[1]
        if sub == "info":
            fmt = a[-1]
            if "DefaultAddrPool" in fmt:
                return Proc(0, json.dumps(self.swarm_pool))
            if "ServerVersion" in fmt:
                return Proc(0, self.docker_version + "\n") if self.docker_version else Proc(1, "", "Cannot connect")
            if not self.docker_version:
                return Proc(1)
            sw = {"LocalNodeState": self.swarm, "ControlAvailable": self.swarm == "active", "Nodes": 1 if self.swarm == "active" else 0,
                  "NodeID": "node123"}
            return Proc(0, json.dumps(sw))
        if sub == "swarm" and a[2] == "init":
            self.swarm = "active"
            return Proc(0, "Swarm initialized\n")
        if sub == "node":
            return Proc(0, json.dumps({"Status": "Ready", "Availability": "Active", "ManagerStatus": "Leader"}) + "\n") if self.swarm == "active" else Proc(1)
        if sub == "service" and a[2] == "inspect" and "--format" in a:
            fi = a.index("--format")
            names = [x for i, x in enumerate(a[3:], 3) if i not in (fi, fi + 1)]
            return Proc(0, "".join(f"{n} {self.images.get(n, 'registry.example/img:1.2.3@sha256:' + 'b' * 64)}\n"
                                   for n in names if n in self.services))
        if sub == "service" and a[2] == "inspect":
            if a[3] in self.services:
                return Proc(0, "[]", "")
            # what the docker CLI prints for a service that does not exist, or what a test sets instead
            broken = self.service_inspect_error and not (self.service_inspect_error_until_swarm and self.swarm == "active")
            return Proc(1, "[]", self.service_inspect_error if broken else f"Status: Error: no such service: {a[3]}, Code: 1")
        if sub == "service" and a[2] == "ls":
            return Proc(0, "".join(f"{n} {r}/{w}\n" for n, (r, w) in sorted(self.services.items())))
        if sub == "stack" and a[2] == "ls":
            return Proc(0, "".join(s + "\n" for s in sorted(self.stacks)))
        if sub == "ps":
            name = a[a.index("--filter") + 1].split("=", 1)[1]
            hit = any(n.startswith(name) for n in self.services)
            return Proc(0, f"cid-{name}\n" if hit else "")
        if sub == "exec":
            return self._exec_in(a, input)
        return Proc(127, "", "unhandled docker " + " ".join(a[1:3]))

    def _exec_in(self, a: list[str], input: str | None) -> Proc:
        if "ak" in a and "shell" in a and any(x.startswith("SKESTATE_OUTPOST=") for x in a):
            return self._outpost_shell(a)
        if "ak" in a and "shell" in a:
            if self.ak_traceback:
                return Proc(1, "Traceback (most recent call last):\nValueError: boom\n")
            if self.ak_replies:
                line = self.ak_replies.pop(0)
            else:
                cfg = json.loads(next(x for x in a if x.startswith("SKESTATE_ADMIN=")).split("=", 1)[1])
                line = "member" if cfg["mode"] == "query" else "ok (added)"
            return Proc(0, "banner noise\nadmin: " + line + "\n")
        if "cscli" in a and "bouncers" in a:
            from datetime import datetime, timedelta, timezone
            now = datetime.fromisoformat(self.clock_now().replace("Z", "+00:00")) if self.clock_now else datetime.now(timezone.utc)
            fmt = "%Y-%m-%dT%H:%M:%SZ"
            fresh, stale = now.strftime(fmt), (now - timedelta(hours=1)).strftime(fmt)
            if self.bouncer_state == "none":
                return Proc(0, "[]")
            # After Traefik restarts on a new overlay address CrowdSec keeps the old row and adds `traefik@<ip>`.
            rows = {
                "renamed": [("traefik", stale), ("traefik@192.0.2.15", fresh)],
                "renamed_stale": [("traefik", stale), ("traefik@192.0.2.15", stale)],
                "other_fresh": [("traefik", stale), ("traefik@192.0.2.15", stale), ("other", fresh)],
                "lookalike_fresh": [("traefik", stale), ("mytraefik", fresh)],
            }.get(self.bouncer_state)
            if rows is None:
                pull = {"fresh": fresh, "stale": stale, "future": (now + timedelta(hours=1)).strftime(fmt)}.get(self.bouncer_state, fresh)
                rows = [("other" if self.bouncer_state == "wrong_name" else "traefik", pull)]
            return Proc(0, json.dumps([{"name": n, "last_pull": t} for n, t in rows]))
        if "cscli" in a:
            return Proc(0, "ok\n")
        if "cloudflared" in a:
            return Proc(0, "ready\n")
        return Proc(1)

    def _outpost_shell(self, a: list[str]) -> Proc:
        if self.outpost_traceback:
            return Proc(1, "Traceback (most recent call last):\nOperationalError: boom\n")
        cfg = json.loads(next(x for x in a if x.startswith("SKESTATE_OUTPOST=")).split("=", 1)[1])
        if self.outpost_reply:
            line = self.outpost_reply
        elif not self.outpost_present:
            line = f"waiting (outpost {cfg['outpost']!r} is not in Authentik yet)"
        elif cfg["mode"] == "query":
            line = "set" if self.outpost_host else "empty"
        elif self.outpost_host:
            line = f"ok (already set: {self.outpost_host})"
        else:
            self.outpost_host = cfg["host"]
            line = "ok (set)"
        return Proc(0, "banner noise\noutpost: " + line + "\n")

    # ------------------------------------------------------------- ansible ----
    def _ansible(self, a: list[str]) -> Proc:
        if "--version" in a:
            return Proc(0, "ansible-playbook [core 2.21.7]\n")
        pb = next(x for x in a if x.endswith("-prod.yml"))
        role = re.match(r"deploy_(.+)-prod\.yml", Path(pb).name).group(1)
        extras = [a[i + 1] for i, x in enumerate(a) if x == "-e"]
        app = next((e.split("=", 1)[1] for e in extras if e.startswith("skapp_app=")), None)
        absent = "skapp_state=absent" in extras
        if self.kill_on == role:
            raise Killed(role)
        code = self.fail_playbook.get(f"{role}:{app}" if app else role, 0)
        out = self.play_output.get(role, "")
        if code:
            return Proc(code, out + f"fatal: [web-01]: FAILED! => {role}\n")
        if role == "sktailnet":
            if self.tailnet_login_needed:
                return Proc(2, "TASK\nSKTAILNET_NEEDS_LOGIN url=https://login.example.invalid/a/abc\n")
            self._write("/var/lib/sktailnet/facts.json", json.dumps(
                {"backend_state": "Running", "ipv4": self.tailnet_ip, "ipv6": "", "login_server": ""}))
        if role == "skhostfw":
            self.nft_loaded = True
            if self.nft_reload_resets:
                self.nft_live_extra = ""
            self._write("/etc/skhostfw/skhostfw.nft", "table inet skhostfw\n")
        if role == "skfence":
            self.services["skfence-prod_traefik"] = (1, 1)
            crowd = bool(self._vault("skfence").get("CROWDSEC_ENABLED"))
            chain = (["crowdsec-bouncer@file"] if crowd else []) + ["rate-limit@file"]
            self._write("/var/data/config/skfence-prod/dynamic/middlewares.yml",
                        json.dumps({"http": {"middlewares": {"default": {"chain": {"middlewares": chain}}}}}))
        if role == "sksec":
            self.services["sksec-prod_crowdsec"] = (1, 1)
        if role == "sksso":
            for n in ("server", "worker", "postgres", "redis"):
                self.services[f"sksso-prod_{n}"] = (1, 1)
        if role == "skdoor":
            self.services["skdoor-prod_cloudflared"] = (1, 1)
        if role == "skapp":
            if absent:
                self.services.pop(f"skapp-{app}-prod_app", None)
                self.stacks.discard(f"skapp-{app}-prod")
                f = self._path(f"/var/data/config/skfence-prod/dynamic/skapp-{app}.yml")
                f.unlink(missing_ok=True)
            else:
                self.services[f"skapp-{app}-prod_app"] = (1, 1)
                self.stacks.add(f"skapp-{app}-prod")
                # the edge answers as the door's plan says (the effective visibility the tool wrote into skdoor.HOSTS)
                import yaml
                data = yaml.safe_load((self.instance / "apps" / f"{app}.yml").read_text())
                host = f"{data.get('hostname') or app}.example.com"
                vis = {h["name"]: h["visibility"] for h in self._vault("skdoor")["HOSTS"]}.get(host, "sso")
                path = data.get("health", "/")
                if vis == "public":
                    self.curl_override.setdefault((host, path), (200, ""))
                elif vis == "sso":
                    self.curl_override.setdefault((host, path), (302, f"https://{self._sso_label()}.example.com/outpost/start"))
        text = self._vault(role) if role in ROLES else {}
        self.deploy_log.append((role, app, dict(text)))
        changed = 0 if self.deployed.get(f"{role}:{app}") == json.dumps(text, sort_keys=True, default=str) else 3
        self.deployed[f"{role}:{app}"] = json.dumps(text, sort_keys=True, default=str)
        return Proc(0, out + f"PLAY RECAP\nweb-01 : ok=20 changed={changed} unreachable=0 failed=0\n")


def all_secret_values(instance: Path, pw_file: Path) -> list[str]:
    """Every secret in the instance's secrets vault (the fakes use obvious test values)."""
    sec = kit.decrypt(instance / "secrets.vault.yml")
    vals = [v for k, v in sec.items() if isinstance(v, str) and v]
    for app in (sec.get("skapp") or {}).values():
        vals += [v for v in app.values() if isinstance(v, str) and v]
    return vals

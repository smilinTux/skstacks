"""A simulated, healthy single-node estate for the doctor, status, app and down tests (not a test file).

`DoctorWorld` extends the `up` tests' FakeWorld with the commands only doctor runs (probe containers,
`ss`, `df`, `timedatectl`, CrowdSec decisions, git). `DoctorEnv.heal()` puts the world in the state a
good `up` leaves it in; a test then breaks exactly one thing and asserts which check notices.
Nothing here touches this machine, Docker, Cloudflare or a tailnet. Addresses are documentation ranges.
"""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import sk_estate_testkit as kit  # noqa: E402
import sk_estate_up_testkit as upkit  # noqa: E402
from sk_estate import cli, doctor, instance, up  # noqa: E402
from sk_estate import settings as settings_mod  # noqa: E402
from sk_estate.state import State  # noqa: E402
from sk_estate.steps.base import Context, Proc, Redactor  # noqa: E402

REAL_MAKE_CONTEXT = up.make_context  # before any test patches it
REF = "skstacks-v2.26.39"
PINNED = "registry.example/img:1.2.3@sha256:" + "b" * 64
SSO_APP_DIGEST = "traefik/whoami:v1.12.0@sha256:" + "a" * 64
GATEWAY = "172.18.0.1"
SECRET_VALUES = ["test-token-not-real", "test-acme-token-not-real", "tskey-auth-not-real"]


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += max(s, 0.001)


@dataclass
class DoctorWorld(upkit.FakeWorld):
    listeners: list = field(default_factory=lambda: ["127.0.0.53:53", "0.0.0.0:22", "0.0.0.0:80", "0.0.0.0:443", "0.0.0.0:8082"])
    ntp: str = "yes"
    df_gib: float = 100.0
    git_head: str = "aaaa1111"
    git_ref: str = "aaaa1111"
    tailnet_codes: dict = field(default_factory=dict)   # host -> (code, redirect) from the tailnet address
    private_hosts: set = field(default_factory=set)     # names the edge refuses (404) off the tailnet
    decisions: set = field(default_factory=set)
    preexisting: set = field(default_factory=set)       # addresses that already have a decision of someone else
    enforce_ban: bool = True
    sticky_ban: bool = False                            # a decision that is not lifted by `delete`
    log_real_ip: bool = True
    probe_override: dict = field(default_factory=dict)  # forged Host -> status from the door network
    outside: dict = field(default_factory=dict)         # host -> (code, redirect) for a request with no --resolve
    public_ip: str = "198.51.100.10"
    probes: list = field(default_factory=list)          # (host, xff)
    removed: list = field(default_factory=list)         # docker stack rm, in order
    rm_fails: bool = False
    tailscale_nosnat: bool = True                       # `tailscale debug prefs` NoSNAT: no masquerade of tailnet traffic
    tailscale_prefs_ok: bool = True                     # False: the command fails (no tailscale, daemon down)
    networks: dict = field(default_factory=dict)        # standalone overlay name -> attached containers
    net_events: list = field(default_factory=list)      # (action, name, its owning stack was still deployed)
    net_owner: dict = field(default_factory=lambda: {"sksso-prod": "sksso-prod", "sksec-prod": "sksec-prod",
                                                     "cloud-door-prod": "skdoor-prod", "cloud-edge-prod": "skfence-prod",
                                                     "cloud-public-prod": "skfence-prod", "cloud-socket-proxy-prod": "skfence-prod"})
    ports_linger: int = 0                               # port polls the edge's host ports stay held after `stack rm skfence-prod`
    container_linger: int = 0                           # `docker ps` answers that still show a removed stack's containers
    port_hold: int = 0
    ps_hold: dict = field(default_factory=dict)
    port_polls: list = field(default_factory=list)
    bootstrap_token_rows: int = 0                       # rows the Authentik API returns for authentik-bootstrap-token
    token_api_rc: int = 0                               # nonzero: curl to the SSO API exits with this code (60: certificate did not verify)
    token_api_up: bool = True                           # False: the API does not answer
    service_env: dict = field(default_factory=dict)     # service -> its spec's Env list ("NAME=value"); default one harmless entry

    def port_in_use(self, port: int) -> bool:
        """What the context's port check sees. Port 80 is the first of the polled ports: one poll per hold step."""
        self.port_polls.append(port)
        if port != 80:
            return self.port_hold > 0
        held = self.port_hold > 0
        self.port_hold = max(self.port_hold - 1, 0)
        return held

    # -------------------------------------------------------------- dispatch --
    def _dispatch(self, a, env, input):
        exe = Path(a[0]).name
        if exe == "git" and "rev-parse" in a:
            return Proc(0, (self.git_head if a[-1] == "HEAD" else self.git_ref) + "\n")
        if exe == "timedatectl":
            return Proc(0 if self.ntp else 1, self.ntp + "\n")
        if exe == "df":
            return Proc(0, "     Avail\n" + str(int(self.df_gib * 1024 ** 3)) + "\n")
        if exe == "ss":
            return Proc(0, "".join(f"LISTEN 0 4096 {x} 0.0.0.0:*\n" for x in self.listeners))
        if exe == "docker" and a[1:3] == ["network", "inspect"] and a[3] in self.net_owner:
            if a[3] not in self.networks:
                return Proc(1, "", f"Error: No such network: {a[3]}")
            return Proc(0, f"{self.networks[a[3]]}\n")
        if exe == "docker" and a[1:3] == ["network", "rm"]:
            if a[3] not in self.networks:
                return Proc(1, "", f"Error response from daemon: network {a[3]} not found: No such network")
            if self.networks[a[3]] > 0:
                return Proc(1, "", f"network {a[3]} has active endpoints")
            self.net_events.append(("rm", a[3], self.net_owner.get(a[3]) in self.stacks))
            del self.networks[a[3]]
            return Proc(0, a[3] + "\n")
        if exe == "docker" and a[1] == "ps" and "--filter" in a and a[a.index("--filter") + 1].endswith("_") \
                and a[a.index("--filter") + 1][5:-1] in self.ps_hold:
            stack = a[a.index("--filter") + 1][5:-1]
            if self.ps_hold[stack] > 0:
                self.ps_hold[stack] -= 1
                return Proc(0, "cid-linger\n")
            return Proc(0, "")
        if exe == "docker" and a[1:3] == ["network", "inspect"]:
            return Proc(0, GATEWAY + " ")
        if exe == "docker" and a[1] == "run":
            return self._probe(a)
        if exe == "curl" and a[-1].startswith("https://") and "/api/v3/core/tokens/" in a[-1]:
            if not self.token_api_up:
                return Proc(7, "", "connection refused")
            self.token_queries = getattr(self, "token_queries", []) + [(list(a), input)]
            if self.token_api_rc:
                return Proc(self.token_api_rc, "", "curl failed")
            return Proc(0, json.dumps({"results": [{"identifier": "authentik-bootstrap-token"}] * self.bootstrap_token_rows}))
        if exe == "docker" and a[1:3] == ["service", "inspect"] and "--format" in a and "ContainerSpec.Env" in a[a.index("--format") + 1]:
            names = [x for i, x in enumerate(a[3:], 3) if i not in (a.index("--format"), a.index("--format") + 1)]
            return Proc(0, "".join(f"{n} {json.dumps(self.service_env.get(n, ['TZ=UTC']))}\n" for n in names if n in self.services))
        if exe == "docker" and a[1:3] == ["stack", "rm"]:
            self.removed.append(a[3])
            if self.rm_fails:
                return Proc(1, "", "boom")
            self.stacks.discard(a[3])
            if self.container_linger:
                self.ps_hold[a[3]] = self.container_linger
            if a[3] == "skfence-prod":
                self.port_hold = self.ports_linger
            for n in [n for n in self.services if n.startswith(a[3] + "_")]:
                del self.services[n]
            return Proc(0, "Removing\n")
        if exe == "docker" and a[1:3] == ["stack", "ls"]:
            return Proc(0, "".join(s + "\n" for s in sorted(self.stacks)))
        if exe == "tailscale" and a[1:] == ["debug", "prefs"]:
            if not self.tailscale_prefs_ok:
                return Proc(1, "", "failed to connect to local tailscaled")
            return Proc(0, json.dumps({"ControlURL": "https://controlplane.example.test", "NoSNAT": self.tailscale_nosnat}))
        if exe == "curl" and "--resolve" in a:
            return self._curl_resolved(a)
        if exe == "curl" and "--resolve" not in a and "-w" in a and not a[-1].endswith(":8082/ping") and "-k" not in a and "127.0.0.1" not in a[-1]:
            host = re.match(r"https://([^/]+)", a[-1]).group(1)
            code, red = self.outside.get(host, (200, ""))
            return Proc(0, f"{code} {red}")
        return super()._dispatch(a, env, input)

    def _exec_in(self, a, input):
        if "cscli" in a and "decisions" in a:
            ip = a[a.index("--ip") + 1]
            if "list" in a:
                return Proc(0, json.dumps([{"value": ip}]) if ip in self.preexisting else "null\n")
            if "add" in a:
                self.decisions.add(ip)
            elif not self.sticky_ban:
                self.decisions.discard(ip)
            return Proc(0, "ok\n")
        return super()._exec_in(a, input)

    def _curl_resolved(self, a):
        spec = a[a.index("--resolve") + 1]
        host, _port, ip = spec.split(":", 2)
        if ip in self.decisions and self.enforce_ban:
            return Proc(0, "403 ")
        if ip == self.public_ip:
            if self.log_real_ip:
                self._log_client(ip, "/" + a[-1].split("/", 3)[3])
            return Proc(0, "200 ")
        if ip == "127.0.0.1":
            return super()._dispatch(a, {}, None)
        code, red = self.tailnet_codes.get(host, (200, ""))
        path = "/" + a[-1].split("/", 3)[3]
        if host.startswith("traefik.") and path not in ("/api", "/dashboard", "/dashboard/"):
            code, red = 404, ""  # skfence's dashboard routers match only /api, /dashboard and /dashboard/
        return Proc(0, f"{code} {red}")

    def _log_client(self, addr, path="/"):
        f = self._path("/var/data/logs/skfence-prod/traefik/web-01/access.log")
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "a") as fh:
            fh.write(json.dumps({"ClientHost": addr, "ClientAddr": "172.16.196.5:4000", "RequestPath": path.split("?")[0], "RequestLine": f"GET {path} HTTP/1.1", "DownstreamStatus": 200}) + "\n")

    def _probe(self, a):
        host = next(x.split(": ", 1)[1] for x in a if x.startswith("Host: "))
        xff = next((x.split(": ", 1)[1] for x in a if x.startswith("X-Forwarded-For: ")), None)
        self.probes.append((host, xff))
        path = a[-1][len("https://skfence-prod_traefik:443"):]
        if host.startswith("traefik.") and path not in ("/api", "/dashboard", "/dashboard/"):
            code = 404  # skfence's dashboard routers match only these paths, exposed or not
        elif host in self.probe_override:
            code = self.probe_override[host]
        elif host in self.private_hosts:
            code = 404
        elif xff and xff in self.decisions and self.enforce_ban:
            code = 403
        else:
            code = 200
        if xff and self.log_real_ip and code != 404:
            self._log_client(xff, a[-1][len("https://skfence-prod_traefik:443"):])
        return Proc(0 if code < 400 else 1, "", f"Connecting\n  HTTP/1.1 {code} X\nwget: server returned error\n")


class DoctorEnv:
    """An initialised instance (tunnel profile by default) and a healthy DoctorWorld."""

    def __init__(self, tmp: Path, monkeypatch, capsys, **answers):
        self.tmp, self.mp, self.capsys = tmp, monkeypatch, capsys
        self.inst = tmp / "estate"
        self.host = tmp / "host"
        self.fw = upkit.make_framework(tmp / "fw")
        self.clock = Clock()
        self.redactor = Redactor()
        self.environ: dict = {}
        ans = kit.write_answers(tmp, **answers)
        code = cli.main(["init", "--instance", str(self.inst), "--answers", str(ans), "--framework-ref", REF])
        capsys.readouterr()
        assert code == 0
        self.edit_estate(private_client_cidrs=["198.51.100.0/24"])  # a documentation range stands for the tailnet
        monkeypatch.setenv("SK_ESTATE_FRAMEWORK_ROOT", str(self.fw))
        self.world = DoctorWorld(host_root=self.host, instance=self.inst)
        self.world.redact = self.redactor
        self.world.clock_now = lambda: "2026-12-04T12:00:00Z"
        monkeypatch.setattr(doctor, "make_context", lambda args, settings, state: self.context(settings, state))
        monkeypatch.setattr(up, "make_context", lambda args, settings, state, execute, label=None: self.context(settings, state, execute))
        monkeypatch.setattr(doctor, "tls_probe", lambda host, address="127.0.0.1": {"ok": True, "reason": "", "days_left": 60.0, "issuer": "Test CA"})
        self.app("hello", visibility="sso")
        self.heal()

    # ------------------------------------------------------------- the files --
    def edit_estate(self, **kv):
        p = self.inst / "estate.yml"
        d = yaml.safe_load(p.read_text())
        d.update(kv)
        p.write_text(yaml.safe_dump(d, sort_keys=False))

    def app(self, name, **fields):
        data = {"schema": 1, "name": name, "kind": "container", "image": SSO_APP_DIGEST, "port": 80, "visibility": "sso"}
        data.update(fields)
        (self.inst / "apps").mkdir(exist_ok=True)
        (self.inst / "apps" / f"{name}.yml").write_text(yaml.safe_dump(data))

    def remove_app(self, name):
        (self.inst / "apps" / f"{name}.yml").unlink()

    def settings(self) -> dict:
        from sk_estate import settings as settings_mod
        return settings_mod.load(self.inst / "estate.yml")

    def context(self, settings=None, state=None, execute=False) -> Context:
        run_dir = self.inst / ".sk-estate" / "runs" / "t"
        if execute:
            run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.world.command_log = run_dir / "commands.log"
        ctx = Context(instance=self.inst, settings=settings or self.settings(), state=state or State.load(self.inst),
                      runner=self.world, redact=self.redactor, run_dir=run_dir, execute=execute,
                      host_root=self.host, framework=self.fw, environ=self.environ, clock=self.clock.now,
                      sleep=self.clock.sleep, port_in_use=self.world.port_in_use, proc_root=self.tmp / "proc", build_venv=lambda i: False,
                      hostname=lambda: "web-01")
        ctx.now = lambda: "2026-12-04T12:00:00Z"
        return ctx

    def opts(self, **kw) -> doctor.Opts:
        kw.setdefault("tls", lambda host: {"ok": True, "reason": "", "days_left": 60.0, "issuer": "Test CA"})
        return doctor.Opts(**kw)

    def run(self, check_id, **opts):
        ctx = self.context()
        ctx.secrets()
        res = doctor.run_checks(ctx, [check_id], self.opts(**opts))
        assert len(res) == 1
        return res[0]

    # ----------------------------------------------------------- the machine --
    def heal(self):
        w, s = self.world, self.settings()
        w.docker_version, w.swarm, w.docker_enabled = "27.3.1", "active", True
        names = ["skfence-prod_traefik", "sksec-prod_crowdsec"] + settings_mod.sso_services(s)
        if s["profile"] == "tunnel":
            names.append("skdoor-prod_cloudflared")
        for p in sorted((self.inst / "apps").glob("*.yml")):
            d = yaml.safe_load(p.read_text())
            if d.get("kind", "container") == "container":
                names.append(f"skapp-{d['name']}-prod_app")
                w.stacks.add(f"skapp-{d['name']}-prod")
        w.services = {n: (1, 1) for n in names}
        w.stacks |= {"skfence-prod", "sksec-prod", "sksso-prod"} | ({"skdoor-prod"} if s["profile"] == "tunnel" else set())
        w.nft_loaded = True
        w._write("/etc/skhostfw/skhostfw.nft", 'table inet skhostfw\n  tcp dport 22 accept\n')
        w._write("/var/lib/sktailnet/facts.json", json.dumps({"backend_state": "Running", "ipv4": w.tailnet_ip, "ipv6": ""}))
        sso, dash = f"{s['sso']['label']}.{s['domain']}", f"traefik.{s['domain']}"
        w.curl_override.clear()
        w.private_hosts = set()
        w.tailnet_codes = {}
        w.curl_override[(sso, "/-/health/live/")] = (200, "")
        sso_redirect = f"https://{sso}/outpost.goauthentik.io/start"
        ts_on = s["tailscale"]["enabled"]
        w.curl_override[dash] = (404, "") if ts_on else (302, sso_redirect)
        if s["profile"] == "tailnet":  # sso.<domain> is private there, by DNS and firewall
            w.curl_override[sso] = (404, "")
            w.private_hosts.add(sso)
        if ts_on:
            w.private_hosts.add(dash)
            w.tailnet_codes[dash] = (302, sso_redirect)
        for p in sorted((self.inst / "apps").glob("*.yml")):
            d = yaml.safe_load(p.read_text())
            host = f"{d.get('hostname') or d['name']}.{s['domain']}"
            path = d.get("health", "/")
            vis = d.get("visibility", "sso")
            if s["profile"] == "tailnet" and vis == "sso":
                vis = "private-sso"
            if vis == "public":
                w.curl_override[(host, path)] = (200, "")
                w.outside[host] = (200, "")
            elif vis == "sso":
                w.curl_override[(host, path)] = (302, sso_redirect)
                w.outside[host] = (302, sso_redirect)
            else:
                w.curl_override[(host, path)] = (404, "")
                w.private_hosts.add(host)
                w.tailnet_codes[host] = (302, sso_redirect) if vis == "private-sso" else (200, "")
        w.listeners = ["127.0.0.53:53", "0.0.0.0:22", "0.0.0.0:80", "0.0.0.0:443", "0.0.0.0:8082"]
        w.decisions.clear()
        # files the checks read
        w._write("/var/data/config/skdoor-prod/cloudflare-spec.json", json.dumps({"hosts": self._spec_hosts(s)}))
        dump = w._path("/var/data/sksso-prod/database-dump/dump.sql")
        dump.parent.mkdir(parents=True, exist_ok=True)
        dump.write_text("-- dump\n")
        hour_before = datetime(2026, 12, 4, 11, 0, tzinfo=timezone.utc).timestamp()  # ctx.now is 12:00
        os.utime(dump, (hour_before, hour_before))
        State.load(self.inst).save("2026-12-04T11:00:00Z")
        st = State.load(self.inst)
        st.data["steps"]["gate"] = {"status": "done", "finished_at": "2026-11-01T00:00:00Z"}
        st.facts.update(tailnet_ipv4=w.tailnet_ip)
        st.save("2026-12-04T11:00:00Z")
        os.chmod(self.inst, 0o700)
        for f in [self.inst / "secrets.vault.yml", Path(s["vault_password_file"])]:
            os.chmod(f, 0o600)
        return self

    def _spec_hosts(self, s):
        out = [{"name": f"sso.{s['domain']}", "visibility": "private" if s["profile"] == "tailnet" else "public"},
               {"name": f"traefik.{s['domain']}", "visibility": "private-sso" if s["tailscale"]["enabled"] else "sso"}]
        ctx = self.context()
        out += [{"name": a.host, "visibility": a.effective} for a in ctx.apps()]
        return out

    def rewrite_spec(self):
        self.world._write("/var/data/config/skdoor-prod/cloudflare-spec.json", json.dumps({"hosts": self._spec_hosts(self.settings())}))

    def main(self, *argv, json_out=True):
        args = list(argv) + ["--instance", str(self.inst)] + (["--json"] if json_out else [])
        code = cli.main(args)
        out = self.capsys.readouterr()
        obj = json.loads(out.out) if json_out and out.out.strip().startswith("{") else None
        return code, obj, out


def install(tmp_path, monkeypatch, capsys, **answers) -> DoctorEnv:
    kit.install_fake_vault(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("SK_ESTATE_INSTANCE", raising=False)
    monkeypatch.setattr(cli, "geteuid", lambda: 0)
    monkeypatch.setattr(instance, "default_hooks", lambda: kit.hooks())
    return DoctorEnv(tmp_path, monkeypatch, capsys, **answers)

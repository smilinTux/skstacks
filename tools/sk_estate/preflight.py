"""preflight: read-only checks that a host and a Cloudflare zone can take the
starter estate (DESIGN 4.7). It changes nothing.

Every fact about the machine comes through a host object (`HostFacts` here,
a fake in tests), and every Cloudflare call through `CloudflareRO`, so the
checks themselves are pure and testable.
"""
from __future__ import annotations

import ipaddress
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import yaml

from . import EstateError, scrubbed_env
from . import framework as framework_mod
from . import settings as settings_mod
from .cloudflare_ro import CloudflareError, CloudflareRO

PASS, WARN, FAIL, SKIP = "pass", "warn", "fail", "skip"

SUPPORTED_OS = {("ubuntu", "24.04"), ("debian", "13")}
SUPPORTED_ARCH = {"x86_64", "aarch64"}
MIN_PYTHON = (3, 12)
GIB = 1024 ** 3
# (warn below, fail below). RAM warns at 3.5 GiB, not 4: the kernel reports a little less than
# the size a "4 GiB" machine is sold as. See docs/starter-estate/REQUIREMENTS.md.
RAM_GIB = (3.5, 3)
CPUS = (4, 2)
DISK_GIB = (20, 10)
PORTS = (80, 443, 8082)
DOCKER_MIN = (25, 0)

# Docker's own ranges: the default bridge and the swarm docker_gwbridge, and the
# 172.16.0.0/16 block the framework's overlay networks sit in (shared/networks).
FRAMEWORK_OVERLAY_BLOCK = "172.16.0.0/16"
DOCKER_BRIDGE_RANGES = ("172.17.0.0/16", "172.18.0.0/16")
SWARM_DEFAULT_POOL = "10.0.0.0/8"
OWN_IFACE_PREFIXES = ("lo", "docker", "br-", "veth", "tailscale", "cni", "flannel")
TAILNET_IFACE_PREFIX = "tailscale"

OUTBOUND = (
    ("Docker Hub", "https://registry-1.docker.io/v2/"),
    ("ghcr.io", "https://ghcr.io/v2/"),
    ("Docker apt repo", "https://download.docker.com/"),
    ("GitHub", "https://github.com/"),
    ("Cloudflare API", "https://api.cloudflare.com/client/v4/"),
    ("ACME directory", "https://acme-v02.api.letsencrypt.org/directory"),
)
TAILSCALE_PKGS = ("Tailscale package repo", "https://pkgs.tailscale.com/")
TAILSCALE_CONTROL = "https://controlplane.tailscale.com/"


@dataclass
class CheckResult:
    id: str
    status: str
    title: str
    detail: str = ""
    next_action: str | None = None
    evidence: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"id": self.id, "status": self.status, "title": self.title, "detail": self.detail,
                "next_action": self.next_action, "evidence": self.evidence}


# ------------------------------------------------------------ host facts ----

def parse_os_release(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def parse_meminfo(text: str) -> int:
    for line in text.splitlines():
        if line.startswith("MemTotal:"):
            return int(line.split()[1]) * 1024
    raise ValueError("no MemTotal")


def _net(text: str) -> ipaddress._BaseNetwork | None:
    if text == "default":
        return None
    try:
        return ipaddress.ip_network(text, strict=False)
    except ValueError:
        return None


def parse_ip_addr_json(text: str) -> list[tuple[str, ipaddress._BaseNetwork]]:
    out = []
    for link in json.loads(text):
        for a in link.get("addr_info", []):
            try:
                out.append((link["ifname"], ipaddress.ip_interface(f"{a['local']}/{a['prefixlen']}").network))
            except (KeyError, ValueError):
                continue
    return out


def parse_ip_route_json(text: str) -> list[tuple[str, ipaddress._BaseNetwork]]:
    out = []
    for r in json.loads(text):
        net = _net(str(r.get("dst", "")))
        if net is not None and r.get("dev"):
            out.append((r["dev"], net))
    return out


class HostFacts:
    """The real machine. Tests never construct this; they use a fake with the same methods."""

    def _run(self, *cmd: str, timeout: int = 15) -> subprocess.CompletedProcess:
        return subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, env=scrubbed_env())

    def os_release(self) -> dict[str, str]:
        return parse_os_release(Path("/etc/os-release").read_text())

    def machine(self) -> str:
        return platform.machine()

    def python_version(self) -> tuple[int, int]:
        return sys.version_info[:2]

    def euid(self) -> int:
        return os.geteuid()

    def cpu_count(self) -> int:
        return os.cpu_count() or 1

    def mem_total_bytes(self) -> int:
        return parse_meminfo(Path("/proc/meminfo").read_text())

    def disk_free_bytes(self, path: str) -> int:
        p = Path(path)
        while not p.exists() and p != p.parent:
            p = p.parent
        return shutil.disk_usage(p).free

    def port_in_use(self, port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("0.0.0.0", port))
            except OSError:
                return True
        return False

    def edge_running(self) -> bool:
        try:
            res = self._run("docker", "service", "ls", "--format", "{{.Name}}")
        except (OSError, subprocess.SubprocessError):
            return False
        return res.returncode == 0 and "skfence-prod_traefik" in res.stdout.split()

    def ntp_synchronized(self) -> bool | None:
        try:
            res = self._run("timedatectl", "show", "-p", "NTPSynchronized", "--value")
        except (OSError, subprocess.SubprocessError):
            return None
        if res.returncode != 0:
            return None
        return {"yes": True, "no": False}.get(res.stdout.strip())

    def http_reachable(self, url: str) -> tuple[bool, str]:
        import urllib.error
        import urllib.request

        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=8) as resp:  # noqa: S310
                return True, f"HTTP {resp.status}"
        except urllib.error.HTTPError as exc:
            return True, f"HTTP {exc.code}"
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            return False, exc.__class__.__name__

    def networks(self) -> list[tuple[str, ipaddress._BaseNetwork]]:
        found: list[tuple[str, ipaddress._BaseNetwork]] = []
        for cmd, parser in ((("ip", "-j", "addr"), parse_ip_addr_json), (("ip", "-j", "route"), parse_ip_route_json),
                            (("ip", "-j", "-6", "route"), parse_ip_route_json)):
            res = self._run(*cmd)
            if res.returncode != 0:
                raise OSError(f"{' '.join(cmd)} failed")
            found += parser(res.stdout)
        return found

    def tun_exists(self) -> bool:
        return Path("/dev/net/tun").exists()

    def docker_info(self) -> dict | None:
        if not shutil.which("docker"):
            return None
        res = self._run("docker", "info", "--format", "{{json .}}", timeout=30)
        if res.returncode != 0:
            return {"error": res.stderr.strip()[:200]}
        return json.loads(res.stdout)

    def ufw_active(self) -> bool:
        if not shutil.which("ufw"):
            return False
        res = self._run("ufw", "status")
        return res.returncode == 0 and "Status: active" in res.stdout


# --------------------------------------------------------------- context ----

@dataclass
class Context:
    settings: dict
    host: object
    load_secrets: Callable[[], dict]
    cf_factory: Callable[[str], CloudflareRO] = CloudflareRO
    load_apps: Callable[[], list[dict]] = lambda: []
    # the framework's app_schema, the module `up` uses for the same rule (steps.base.Context.schema)
    load_schema: Callable[[], object] = framework_mod.load_app_schema
    cache: dict = field(default_factory=dict)

    def secrets(self) -> dict:
        if "secrets" not in self.cache:
            self.cache["secrets"] = self.load_secrets()
        return self.cache["secrets"]

    def zone(self) -> dict:
        """The single active zone for the domain, found with the API token (memoised)."""
        if "zone" not in self.cache:
            token = self.secrets().get("cloudflare_api_token") or ""
            if not token:
                raise CloudflareError("cloudflare_api_token is empty")
            zones = self.cf_factory(token).find_zones(self.settings["domain"])
            active = [z for z in zones if z.get("status") == "active"]
            if len(active) != 1:
                raise CloudflareError(f"{len(active)} active zone(s) named {self.settings['domain']}")
            self.cache["zone"] = active[0]
        return self.cache["zone"]

    def account_id(self) -> str:
        return self.settings["cloudflare"]["account_id"] or (self.zone().get("account") or {}).get("id", "")


def _r(cid: str, status: str, title: str, detail: str = "", next_action: str | None = None, **evidence) -> CheckResult:
    return CheckResult(cid, status, title, detail, next_action, evidence)


# ---------------------------------------------------------------- checks ----

def check_os(ctx: Context) -> CheckResult:
    rel = ctx.host.os_release()
    key = (rel.get("ID", ""), rel.get("VERSION_ID", ""))
    name = f"{key[0]} {key[1]}".strip() or "unknown"
    if key in SUPPORTED_OS:
        return _r("os.supported", PASS, "Operating system is supported", name, os=name)
    return _r("os.supported", FAIL, "Operating system is not supported", f"{name}; supported: Ubuntu 24.04, Debian 13",
              "use a fresh Ubuntu 24.04 LTS or Debian 13 machine", os=name)


def check_arch(ctx: Context) -> CheckResult:
    m = ctx.host.machine()
    if m in SUPPORTED_ARCH:
        return _r("arch.supported", PASS, "CPU architecture is supported", m, arch=m)
    return _r("arch.supported", FAIL, "CPU architecture is not supported", f"{m}; supported: x86_64, aarch64",
              "use a 64-bit x86 or arm64 machine", arch=m)


def check_python(ctx: Context) -> CheckResult:
    v = ctx.host.python_version()
    if tuple(v) >= MIN_PYTHON:
        return _r("python.version", PASS, "Python is recent enough", f"{v[0]}.{v[1]}", python=f"{v[0]}.{v[1]}")
    return _r("python.version", FAIL, "Python is too old", f"{v[0]}.{v[1]}; need {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or later",
              "use Ubuntu 24.04 or Debian 13, which ship a recent enough python3", python=f"{v[0]}.{v[1]}")


def check_root(ctx: Context) -> CheckResult:
    if ctx.host.euid() == 0:
        return _r("host.root", PASS, "Running as root")
    return _r("host.root", FAIL, "Not running as root", "", "re-run with sudo")


def _threshold(cid: str, title: str, value: float, unit: str, limits: tuple[float, float], hint: str) -> CheckResult:
    warn_below, fail_below = limits
    shown = f"{value:.1f} {unit}"
    if value < fail_below:
        return _r(cid, FAIL, f"{title} is below the minimum", f"{shown}; need at least {fail_below} {unit}", hint, value=round(value, 2))
    if value < warn_below:
        return _r(cid, WARN, f"{title} is low", f"{shown}; {warn_below} {unit} or more is recommended", hint, value=round(value, 2))
    return _r(cid, PASS, f"{title} is enough", shown, value=round(value, 2))


def check_cpu(ctx: Context) -> CheckResult:
    return _threshold("cpu.count", "CPU count", ctx.host.cpu_count(), "CPUs", CPUS, "use a machine with 4 or more CPUs")


def check_ram(ctx: Context) -> CheckResult:
    return _threshold("ram.total", "Memory", ctx.host.mem_total_bytes() / GIB, "GiB", RAM_GIB, "use a machine with 4 GiB of RAM or more (8 GiB once you add apps)")


def check_disk(ctx: Context) -> CheckResult:
    return _threshold("disk.free", "Free disk space", ctx.host.disk_free_bytes("/var/data") / GIB, "GiB", DISK_GIB,
                      "free space on /var, or use a bigger disk")


def busy_ports(port_in_use: Callable[[int], bool]) -> list[int]:
    """The needed ports (`PORTS`) something is listening on. `down` waits on the same answer."""
    return [p for p in PORTS if port_in_use(p)]


def check_ports(ctx: Context) -> CheckResult:
    busy = busy_ports(ctx.host.port_in_use)
    if not busy:
        return _r("ports.free", PASS, "Ports 80, 443 and 8082 are free")
    if ctx.host.edge_running():
        return _r("ports.free", PASS, "Ports are held by this estate's own edge", ", ".join(map(str, busy)), ports=busy)
    return _r("ports.free", FAIL, "A needed port is already in use", ", ".join(map(str, busy)),
              "stop whatever listens on those ports (for example a web server), then re-run", ports=busy)


def check_time(ctx: Context) -> CheckResult:
    v = ctx.host.ntp_synchronized()
    if v is True:
        return _r("time.sync", PASS, "Clock is synchronised")
    if v is None:
        return _r("time.sync", WARN, "Could not tell whether the clock is synchronised", "timedatectl gave no answer",
                  "make sure an NTP service (systemd-timesyncd or chrony) is running")
    return _r("time.sync", FAIL, "Clock is not synchronised", "",
              "enable time sync: timedatectl set-ntp true (certificates and Tailscale need a correct clock)")


def outbound_targets(s: dict) -> list[tuple[str, str]]:
    targets = list(OUTBOUND)
    if s["tailscale"]["enabled"]:
        targets.append(TAILSCALE_PKGS)
        targets.append(("Tailscale control", s["tailscale"]["login_server"] or TAILSCALE_CONTROL))
    return targets


def check_outbound(ctx: Context) -> CheckResult:
    targets = outbound_targets(ctx.settings)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda t: ctx.host.http_reachable(t[1]), targets))
    bad = [name for (name, _), (ok, _) in zip(targets, results) if not ok]
    if not bad:
        return _r("net.outbound", PASS, "Every needed service is reachable", f"{len(targets)} checked")
    return _r("net.outbound", FAIL, "Some services are unreachable", ", ".join(bad),
              "allow outbound HTTPS to them (check DNS and any firewall or proxy)", unreachable=bad)


def _overlap(a, b) -> bool:
    return a.version == b.version and a.overlaps(b)


def check_subnets(ctx: Context) -> CheckResult:
    s = ctx.settings
    try:
        nets = ctx.host.networks()
    except OSError as exc:
        return _r("net.subnets", WARN, "Could not read the host's addresses and routes", str(exc), "check that the `ip` command works")
    pool_text = s["swarm"]["default_addr_pool"]
    reserved = [(FRAMEWORK_OVERLAY_BLOCK, "the framework's overlay networks (172.16.0.0/16)")]
    soft = [(r, "Docker's bridge ranges (Docker picks around host routes)") for r in DOCKER_BRIDGE_RANGES]
    warnings: list[dict] = []
    pool = ipaddress.ip_network(pool_text) if pool_text else None
    cidrs = [ipaddress.ip_network(c, strict=False) for c in settings_mod.effective_private_client_cidrs(s)]
    problems: list[dict] = []
    for iface, net in nets:
        if net.prefixlen == 0 or net.is_loopback or net.is_link_local or net.is_multicast:
            continue
        own = iface.startswith(OWN_IFACE_PREFIXES)
        if not own:
            for r, why in reserved:
                if _overlap(net, ipaddress.ip_network(r)):
                    problems.append({"interface": iface, "network": str(net), "rule": f"overlaps {why}"})
            for r, why in soft:
                if _overlap(net, ipaddress.ip_network(r)):
                    warnings.append({"interface": iface, "network": str(net), "rule": f"overlaps {why}"})
            ten = ipaddress.ip_network(SWARM_DEFAULT_POOL)
            if pool is None and _overlap(net, ten):
                problems.append({"interface": iface, "network": str(net), "rule": "inside Swarm's default pool 10.0.0.0/8"})
            elif pool is not None and _overlap(net, pool):
                problems.append({"interface": iface, "network": str(net), "rule": f"overlaps swarm.default_addr_pool {pool_text}"})
        if not iface.startswith(TAILNET_IFACE_PREFIX) and any(_overlap(net, c) for c in cidrs) and not iface.startswith("lo"):
            problems.append({"interface": iface, "network": str(net), "rule": "inside private_client_cidrs (a peer there would pass the private rule)"})
    if not problems and warnings:
        return _r("net.subnets", WARN, "An address or route overlaps a Docker bridge range",
                  "; ".join(f"{p['interface']} {p['network']} {p['rule']}" for p in warnings[:6]),
                  "usually harmless: Docker picks its bridge subnets around host routes", conflicts=warnings)
    if not problems:
        return _r("net.subnets", PASS, "No address or route clashes with the estate's ranges")
    hint = ("set swarm.default_addr_pool in estate.yml to a free range; for private_client_cidrs, "
            "set it to your Tailscale or headscale ranges only")
    return _r("net.subnets", FAIL, "An address or route clashes with a range the estate uses",
              "; ".join(f"{p['interface']} {p['network']} {p['rule']}" for p in problems[:6]), hint, conflicts=problems)


def check_tun(ctx: Context) -> CheckResult:
    if not ctx.settings["tailscale"]["enabled"]:
        return _r("net.tun", SKIP, "Tailscale is off, /dev/net/tun not needed")
    if ctx.host.tun_exists():
        return _r("net.tun", PASS, "/dev/net/tun exists")
    return _r("net.tun", FAIL, "/dev/net/tun is missing", "Tailscale cannot start without it",
              "in an LXC container, enable the tun device; on a VM, load the tun module")


def check_docker(ctx: Context) -> CheckResult:
    info = ctx.host.docker_info()
    if info is None:
        return _r("docker.existing", PASS, "Docker is not installed (sk-estate up installs it)")
    if "error" in info:
        return _r("docker.existing", WARN, "Docker is installed but not answering", info["error"],
                  "start it (systemctl start docker) or remove it")
    ver = str(info.get("ServerVersion", "0"))
    try:
        parts = tuple(int(x) for x in ver.split(".")[:2])
    except ValueError:
        parts = (0, 0)
    swarm = info.get("Swarm") or {}
    if parts < DOCKER_MIN:
        return _r("docker.existing", FAIL, "Docker is too old", f"{ver}; need 25.0 or later", "upgrade Docker", version=ver)
    if (swarm.get("Nodes") or 0) > 1:
        return _r("docker.existing", FAIL, "This machine is part of a multi-node swarm",
                  f"{swarm.get('Nodes')} nodes", "the starter estate is single node: use a machine that is not in a swarm")
    return _r("docker.existing", PASS, "Existing Docker is usable", ver, version=ver)


def check_ufw(ctx: Context) -> CheckResult:
    if ctx.host.ufw_active():
        return _r("firewall.ufw", WARN, "ufw is active", "it can fight with the estate's own firewall",
                  "disable ufw (ufw disable) before `sk-estate up`, or turn the estate firewall off in estate.yml")
    return _r("firewall.ufw", PASS, "ufw is not active")


# --- Cloudflare

def _cf_guard(cid: str, title: str, fn: Callable[[], CheckResult]) -> CheckResult:
    try:
        return fn()
    except EstateError as exc:
        return _r(cid, FAIL, title, f"cannot read the stored secrets: {exc}", exc.next_action or "check the vault password file")
    except CloudflareError as exc:
        return _r(cid, FAIL, title, str(exc), "check the token in the Cloudflare dashboard (scopes, zone, expiry)")


def check_cf_api_token(ctx: Context) -> CheckResult:
    title = "Cloudflare API token works"

    def run() -> CheckResult:
        tok = ctx.secrets().get("cloudflare_api_token") or ""
        if not tok:
            return _r("cf.api_token", FAIL, title, "cloudflare_api_token is empty", "supply it (answers cloudflare.api_token_file)")
        cf = ctx.cf_factory(tok)
        # zone first (needs Zone Read): its account id lets an account-owned token be verified
        zones = cf.find_zones(ctx.settings["domain"])
        acct = ctx.settings["cloudflare"]["account_id"] or next(
            ((z.get("account") or {}).get("id", "") for z in zones if z.get("status") == "active"), "")
        status = (cf.verify_token(acct) or {}).get("status")
        if status != "active":
            return _r("cf.api_token", FAIL, title, f"token status is {status!r}", "create a new token in the Cloudflare dashboard")
        return _r("cf.api_token", PASS, title, "active, and it can read zones")

    return _cf_guard("cf.api_token", title, run)


def check_cf_acme_token(ctx: Context) -> CheckResult:
    title = "Cloudflare ACME token works"

    def run() -> CheckResult:
        sec = ctx.secrets()
        tok = sec.get("cloudflare_acme_token") or ""
        if not tok:
            return _r("cf.acme_token", FAIL, title, "cloudflare_acme_token is empty", "supply it (answers cloudflare.acme_token_file)")
        if tok == sec.get("cloudflare_api_token"):
            return _r("cf.acme_token", FAIL, "ACME token must differ from the API token",
                      "the edge holds the ACME token, so it must only be able to edit DNS in one zone",
                      "create a second token with Zone DNS Edit on this one zone and nothing else")
        cf = ctx.cf_factory(tok)
        status = (cf.verify_token(ctx.account_id()) or {}).get("status")
        if status != "active":
            return _r("cf.acme_token", FAIL, title, f"token status is {status!r}", "create a new DNS Edit token")
        cf.list_dns_records(ctx.zone()["id"], per_page=1)
        return _r("cf.acme_token", PASS, title, "active, and it can list DNS records in the zone")

    return _cf_guard("cf.acme_token", title, run)


def check_cf_zone(ctx: Context) -> CheckResult:
    title = "Cloudflare zone found"

    def run() -> CheckResult:
        z = ctx.zone()
        acct = (z.get("account") or {}).get("id", "")
        want = ctx.settings["cloudflare"]["account_id"]
        if want and acct and want != acct:
            return _r("cf.zone", FAIL, "Zone belongs to a different account", "cloudflare.account_id does not match",
                      "fix cloudflare.account_id in estate.yml or leave it empty")
        return _r("cf.zone", PASS, title, ctx.settings["domain"], zone_id=z.get("id"))

    return _cf_guard("cf.zone", title, run)


def check_cf_tunnel(ctx: Context) -> CheckResult:
    s = ctx.settings
    if not (s["profile"] == "tunnel" and s["cloudflare"]["tunnel_source"] == "api"):
        return _r("cf.tunnel_access", SKIP, "Tunnel API access not needed", "only for the tunnel profile with tunnel_source api")
    title = "API token can manage tunnels"

    def run() -> CheckResult:
        ctx.cf_factory(ctx.secrets().get("cloudflare_api_token") or "").list_tunnels(ctx.account_id())
        return _r("cf.tunnel_access", PASS, title, "tunnels can be listed (read access shown; write is exercised by `up`)")

    return _cf_guard("cf.tunnel_access", title, run)


def check_cf_dns(ctx: Context) -> CheckResult:
    title = "API token can reach the zone's DNS records"

    def run() -> CheckResult:
        ctx.cf_factory(ctx.secrets().get("cloudflare_api_token") or "").list_dns_records(ctx.zone()["id"], per_page=1)
        return _r("cf.dns_access", PASS, title, "records can be listed (read access shown; write is exercised by `up`)")

    return _cf_guard("cf.dns_access", title, run)


def planned_names(ctx: Context) -> list[str]:
    s = ctx.settings
    names = [settings_mod.sso_host(s), settings_mod.dashboard_host(s)]
    for app in ctx.load_apps():
        label = app.get("hostname") or app.get("name")
        if isinstance(label, str):
            names.append(settings_mod.fqdn(s, label))
    return sorted(set(names))


def check_dns_conflicts(ctx: Context) -> CheckResult:
    title = "No planned name has a record the kit does not own"
    adopt = bool((ctx.settings["overrides"].get("skdoor") or {}).get("ADOPT_DNS"))
    taken = []
    for app in ctx.load_apps():
        label = app.get("hostname") or app.get("name")
        clash = settings_mod.framework_host_clash(ctx.settings, label) if isinstance(label, str) else None
        if clash:
            taken.append(f"apps/{app.get('name')}.yml would take {clash}")
    if taken:
        return _r("dns.conflicts", FAIL, "An app takes a framework host name", "; ".join(taken),
                  "rename the app or set its hostname to another label, or change sso.label or dashboard.label")

    def run() -> CheckResult:
        cf = ctx.cf_factory(ctx.secrets().get("cloudflare_api_token") or "")
        zone = ctx.zone()["id"]
        clashes = []
        ov = ctx.settings["overrides"].get("skdoor") or {}
        tunnel = ov.get("TUNNEL_NAME") or f"skdoor-{ctx.settings['cluster_name']}-prod"
        owned = f"managed by skdoor {tunnel}"[:100]  # the comment skdoor's cf_api.py writes
        for name in planned_names(ctx):
            for rec in cf.list_dns_records(zone, name=name, per_page=5):
                if str(rec.get("comment") or "") != owned:
                    clashes.append(f"{name} ({rec.get('type')})")
        if not clashes:
            return _r("dns.conflicts", PASS, title)
        if adopt:
            return _r("dns.conflicts", WARN, "Existing records will be adopted", ", ".join(clashes), conflicts=clashes)
        return _r("dns.conflicts", FAIL, "A planned name already has a DNS record", ", ".join(clashes),
                  "delete the record in Cloudflare, or set overrides.skdoor.ADOPT_DNS: true to let the kit take it over", conflicts=clashes)

    return _cf_guard("dns.conflicts", title, run)


def check_apps_private(ctx: Context) -> CheckResult:
    """Every app's visibility can be enforced, by the rule `up` applies (steps.base.load_apps): the framework's
    app_schema.effective_visibility with this estate's private client ranges. `up` refuses the others (exit 65)."""
    s = ctx.settings
    apps = ctx.load_apps()
    if not apps:
        return _r("apps.private_network", PASS, "No app to check")
    try:
        schema = ctx.load_schema()
    except EstateError as exc:
        return _r("apps.private_network", FAIL, "Cannot load the framework's app rules", str(exc), exc.next_action)
    cidrs = settings_mod.effective_private_client_cidrs(s)
    bad, problems = [], []
    for a in apps:
        vis = a.get("visibility", "sso")
        # the same call `up` makes (steps.base.load_apps), with the Swarm pool the estate will have
        _, err = framework_mod.effective_visibility(schema, vis, s["profile"] == "tailnet", cidrs,
                                                    s["swarm"]["default_addr_pool"])
        if err:
            bad.append(str(a.get("name")))
            problems.append(f"apps/{a.get('name')}.yml: {settings_mod.private_app_hint(s, err, vis)}")
    if not bad:
        return _r("apps.private_network", PASS, f"Every app's visibility can be enforced ({len(apps)} app(s))")
    return _r("apps.private_network", FAIL, "An app's visibility cannot be enforced, and `up` refuses it (exit 65)",
              "; ".join(problems),
              "fix the visibility or private_client_cidrs named above, or `sk-estate app remove NAME`", apps=sorted(bad))


def check_ts_control(ctx: Context) -> CheckResult:
    ts = ctx.settings["tailscale"]
    if not ts["enabled"]:
        return _r("tailscale.control", SKIP, "Tailscale is off")
    url = ts["login_server"] or TAILSCALE_CONTROL
    ok, detail = ctx.host.http_reachable(url)
    if ok:
        return _r("tailscale.control", PASS, "Tailscale control server is reachable", detail)
    return _r("tailscale.control", FAIL, "Tailscale control server is unreachable", f"{url}: {detail}",
              "check outbound HTTPS and DNS, or fix tailscale.login_server")


CHECKS: dict[str, Callable[[Context], CheckResult]] = {
    "os.supported": check_os, "arch.supported": check_arch, "python.version": check_python,
    "host.root": check_root, "cpu.count": check_cpu, "ram.total": check_ram, "disk.free": check_disk,
    "ports.free": check_ports, "time.sync": check_time, "net.outbound": check_outbound,
    "net.subnets": check_subnets, "net.tun": check_tun, "docker.existing": check_docker,
    "firewall.ufw": check_ufw, "cf.api_token": check_cf_api_token, "cf.acme_token": check_cf_acme_token,
    "cf.zone": check_cf_zone, "cf.tunnel_access": check_cf_tunnel, "cf.dns_access": check_cf_dns,
    "dns.conflicts": check_dns_conflicts, "tailscale.control": check_ts_control,
    "apps.private_network": check_apps_private,
}


def run_checks(ctx: Context, only: list[str] | None = None) -> list[CheckResult]:
    ids = list(CHECKS)
    if only:
        unknown = [i for i in only if i not in CHECKS]
        if unknown:
            raise EstateError("unknown check id(s): " + ", ".join(unknown), 64,
                              "valid ids: " + ", ".join(CHECKS))
        ids = [i for i in ids if i in only]
    out = []
    for cid in ids:
        try:
            out.append(CHECKS[cid](ctx))
        except Exception as exc:  # a check bug must not hide the other results
            # type only: a message can quote a line of decrypted secrets
            out.append(_r(cid, FAIL, "Check crashed", type(exc).__name__, "report this as a sk-estate bug"))
    return out


def summarize(results: list[CheckResult]) -> dict[str, int]:
    return {k: sum(1 for r in results if r.status == k) for k in (PASS, WARN, FAIL, SKIP)}


def load_apps_dir(instance: Path) -> list[dict]:
    apps = []
    for f in sorted((Path(instance) / "apps").glob("*.yml")):
        try:
            data = yaml.safe_load(f.read_text())
        except (OSError, yaml.YAMLError):
            continue
        if isinstance(data, dict):
            data.setdefault("name", f.stem)
            apps.append(data)
    return apps

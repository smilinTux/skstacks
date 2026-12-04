"""Shared fakes for the tools/test_sk_estate_*.py tests (not a test file).

Nothing here touches the network, a real Cloudflare account, a real docker
daemon, or this machine's interfaces. Secret values are obvious fakes.
"""
from __future__ import annotations

import base64
import ipaddress
import stat
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from sk_estate import instance as instance_mod  # noqa: E402

FAKE_VAULT = r'''#!%(python)s
"""fake ansible-vault: encrypt/view only, stdin in, base64 on disk. Logs argv."""
import base64, os, sys
args = sys.argv[1:]
log = os.environ.get("FAKE_VAULT_LOG")
if log:
    open(log, "a").write(" ".join(args) + "\n")
if os.environ.get("FAKE_VAULT_ENV_LOG"):
    open(os.environ["FAKE_VAULT_ENV_LOG"], "a").write(" ".join(sorted(os.environ)) + "\n")
pw = args[args.index("--vault-password-file") + 1]
if not os.path.getsize(pw):
    sys.exit(1)
HEAD = b"$ANSIBLE_VAULT;1.1;AES256\n"
if args[0] == "encrypt":
    out = args[args.index("--output") + 1]
    data = sys.stdin.buffer.read()
    open(out, "wb").write(HEAD + base64.b64encode(data))
elif args[0] == "view":
    raw = open(args[1], "rb").read()
    if not raw.startswith(HEAD):
        sys.stderr.write("not encrypted\n"); sys.exit(1)
    sys.stdout.write(base64.b64decode(raw[len(HEAD):]).decode())
else:
    sys.exit(2)
'''


def install_fake_vault(bin_dir: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    impl = bin_dir / "fake_vault_impl.py"
    impl.write_text(FAKE_VAULT % {"python": sys.executable})
    p = bin_dir / "ansible-vault"
    # a shell wrapper so the python start-up skips site-packages (fast: init calls it ~10 times)
    p.write_text(f'#!/bin/sh\nexec "{sys.executable}" -S -E "{impl}" "$@"\n')
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return p


def decrypt(path: Path) -> dict:
    raw = Path(path).read_bytes()
    head = b"$ANSIBLE_VAULT;1.1;AES256\n"
    assert raw.startswith(head), f"{path} is not encrypted"
    return yaml.safe_load(base64.b64decode(raw[len(head):]))


class FakeGit:
    """Stands in for instance.GitOps: no git binary, no network."""

    def __init__(self):
        self.calls: list[tuple] = []

    def init_repo(self, instance: Path) -> bool:
        self.calls.append(("init_repo",))
        if (instance / ".git").exists():
            return False
        (instance / ".git").mkdir()
        return True

    def pin_framework(self, instance: Path, url: str, tag: str) -> bool:
        self.calls.append(("pin", url, tag))
        fw = instance / "framework"
        marker = fw / "TAG"
        if marker.exists() and marker.read_text() == tag:
            return False
        fw.mkdir(exist_ok=True)
        marker.write_text(tag)
        return True


def hooks(git: FakeGit | None = None) -> instance_mod.Hooks:
    return instance_mod.Hooks(git=git or FakeGit(), build_venv=lambda inst: False,
                              hostname=lambda: "web-01", framework_url="https://example.invalid/skstacks.git")


def write_answers(tmp: Path, **over) -> Path:
    """An answers file plus its secret files, all under tmp. `over` overrides top-level keys."""
    for name, value in (("cf-token", "test-token-not-real"), ("cf-acme", "test-acme-token-not-real"),
                        ("ts-key", "tskey-auth-not-real")):
        if not (tmp / name).exists():  # a test may have changed one on purpose
            (tmp / name).write_text(value + "\n")
    data = {
        "domain": "example.com", "cluster_name": "estate", "profile": "tunnel", "hostnames": "flat",
        "acme_email": "admin@example.com",
        "sso": {"admin_email": "admin@example.com"},
        "cloudflare": {"api_token_file": str(tmp / "cf-token"), "acme_token_file": str(tmp / "cf-acme"),
                       "tunnel_source": "api"},
        "tailscale": {"enabled": True, "login": "authkey", "auth_key_file": str(tmp / "ts-key")},
        "ssh": {"tailnet_only": False}, "public_address": {"ipv4": "", "ipv6": ""},
        "sample_app": True,
        "vault_password_file": str(tmp / "etc" / "estate.vault-pass"),
    }
    data.update(over)
    path = tmp / "answers.yml"
    path.write_text(yaml.safe_dump(data))
    return path


def tree(root: Path) -> dict[str, bytes]:
    """Every file under root (skipping the git dir) as {relative path: bytes}."""
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and ".git" not in p.relative_to(root).parts:
            out[str(p.relative_to(root))] = p.read_bytes()
    return out


class FakeHost:
    """A host that passes every preflight check; tests change one attribute to fail one check."""

    def __init__(self):
        self.release = {"ID": "ubuntu", "VERSION_ID": "24.04"}
        self.arch = "x86_64"
        self.py = (3, 12)
        self.uid = 0
        self.cpus = 8
        self.mem_gib = 16.0
        self.disk_gib = 100.0
        self.busy_ports: set[int] = set()
        self.edge = False
        self.ntp: bool | None = True
        self.unreachable: set[str] = set()
        self.nets: list[tuple[str, str]] = [("eth0", "198.51.100.0/24"), ("lo", "127.0.0.0/8")]
        self.nets_error = False
        self.tun = True
        self.docker: dict | None = None
        self.ufw = False
        self.probed: list[str] = []

    def os_release(self): return self.release
    def machine(self): return self.arch
    def python_version(self): return self.py
    def euid(self): return self.uid
    def cpu_count(self): return self.cpus
    def mem_total_bytes(self): return int(self.mem_gib * 1024 ** 3)
    def disk_free_bytes(self, path): return int(self.disk_gib * 1024 ** 3)
    def port_in_use(self, port): return port in self.busy_ports
    def edge_running(self): return self.edge
    def ntp_synchronized(self): return self.ntp

    def http_reachable(self, url):
        self.probed.append(url)
        return (url not in self.unreachable, "fake")

    def networks(self):
        if self.nets_error:
            raise OSError("ip failed")
        return [(i, ipaddress.ip_network(n)) for i, n in self.nets]

    def tun_exists(self): return self.tun
    def docker_info(self): return self.docker
    def ufw_active(self): return self.ufw

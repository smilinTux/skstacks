"""Edge-only reachability for apps (opt-in): skapp NETWORK_MODE and skhostfw BRIDGE_POLICY.

Defaults must render byte-for-byte what the framework rendered before these keys existed
(fixtures/skapp_edge_golden, taken from main before the change). The opt-in modes are checked
on their own renders."""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

import test_skhostfw_render as fwt
from skapp_support import ROLE, Deployment, container, host, tasks_named
from test_compose_templates_schema import VALIDATOR, check_swarm

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "skapp_edge_golden"
VAULT = {"CLOUDFLARED": True, "PRIVATE_CLIENT_CIDRS": ["198.51.100.0/24", "2001:db8:100::/48"]}
SECRETS = {"apps": {"notes": {"secrets": {"API_KEY": "s3cret-value"}}}}
CASES = {
    "container_public": (container(visibility="public"), VAULT),
    "container_sso_full": (container(visibility="sso", health="/healthz", env={"LOG_LEVEL": "info"},
                                     volumes=["data:/data", "conf:/etc/x:ro"], replicas=2, command=["serve", "--x"],
                                     resources={"cpus": "1.00", "memory": "1G"}), VAULT),
    "container_private_secrets": (container(visibility="private", secrets=["API_KEY"]), dict(VAULT, **SECRETS)),
    "container_secret_env": (container(visibility="private-sso", secrets=["API_KEY"], secret_env=True), dict(VAULT, **SECRETS)),
}
MODE_TASK = "Refuse an unknown network mode, or per_app without a subnet for this app"
NAME_TASK = "Name this app's own edge network (per_app mode)"


def per_app(tmp_path, app=None, subnet="172.16.60.0/24", vault_extra=None):
    app = app or container(visibility="sso", health="/up", secrets=["API_KEY"])
    vault = dict(VAULT, NETWORK_MODE="per_app", APP_SUBNETS={app["name"]: subnet}, **SECRETS)
    vault.update(vault_extra or {})
    dep = Deployment(tmp_path, app, vault).run()
    dep._facts(NAME_TASK)
    return dep


# ------------------------------------------------------------ skapp: defaults unchanged
@pytest.mark.parametrize("name", list(CASES))
def test_default_stack_file_is_byte_identical_to_main(tmp_path, name):
    app, vault = CASES[name]
    dep = Deployment(tmp_path, app, vault).run()
    assert dep.ctx["skapp_network_mode"] == "shared"
    assert dep.compose_text() == (GOLDEN / f"{name}.compose.yml").read_text()


def test_explicit_shared_mode_is_the_default(tmp_path):
    app, vault = CASES["container_sso_full"]
    dep = Deployment(tmp_path, app, dict(vault, NETWORK_MODE="shared")).run()
    assert dep.compose_text() == (GOLDEN / "container_sso_full.compose.yml").read_text()


def test_default_host_route_is_byte_identical_to_main(tmp_path):
    dep = Deployment(tmp_path, host(visibility="sso"), VAULT).run()
    assert dep.route_text() == (GOLDEN / "host_sso.route.yml").read_text()


def test_shared_mode_passes_the_mode_check_without_any_subnet(tmp_path):
    dep = Deployment(tmp_path, container(), VAULT).run()
    assert dep.assert_passes(MODE_TASK) is None


# ------------------------------------------------------------ skapp: per_app
@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_per_app_joins_only_its_own_edge_network(tmp_path, env):
    app = container(visibility="sso", health="/up", env={"A": "b"}, volumes=["d:/d"], secrets=["API_KEY"])
    vault = dict(VAULT, NETWORK_MODE="per_app", APP_SUBNETS={"notes": "172.16.60.0/24"}, **SECRETS)
    dep = Deployment(tmp_path, app, vault, env=env).run()
    dep._facts(NAME_TASK)
    edge = f"skapp-notes-{env}-edge"
    assert dep.ctx["skapp_edge_network"] == edge
    doc = dep.compose()
    assert doc["services"]["app"]["networks"] == [edge]
    assert doc["networks"] == {edge: {"external": True}}
    assert dep.labels()["traefik.swarm.network"] == edge
    assert "cloud-public" not in dep.compose_text()
    assert not list(VALIDATOR.iter_errors(doc))
    swarm = []
    check_swarm(doc, swarm)
    assert swarm == []


def test_per_app_changes_only_the_network_lines(tmp_path):
    dep = per_app(tmp_path, container(visibility="private", secrets=["API_KEY"]))
    got = dep.compose_text()
    base = Deployment(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path,
                      container(visibility="private", secrets=["API_KEY"]), dict(VAULT, **SECRETS)).run().compose_text()
    diff = [(a, b) for a, b in zip(base.splitlines(), got.splitlines()) if a != b]
    assert len(base.splitlines()) == len(got.splitlines())
    assert all("cloud-public-prod" in a and "skapp-notes-prod-edge" in b for a, b in diff)
    assert len(diff) == 3  # the networks entry, the service's network, the traefik label


def test_host_apps_are_not_touched_by_the_mode(tmp_path):
    vault = dict(VAULT, NETWORK_MODE="per_app", APP_SUBNETS={})
    dep = Deployment(tmp_path, host(visibility="sso"), vault).run()
    assert dep.route_text() == (GOLDEN / "host_sso.route.yml").read_text()


@pytest.mark.parametrize("extra,ok,needle", [
    ({"NETWORK_MODE": "bogus"}, False, "NETWORK_MODE"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {}}, False, "APP_SUBNETS.notes is required"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "8.8.8.0/24"}}, False, "RFC 1918"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "172.16.60.0/24; x"}}, False, "not a network address"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "172.16.60.5/24"}}, False, "not a network address"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "172.16.60.0/30"}}, False, "/16 and /24"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "fd00::/64"}}, False, "RFC 1918"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "127.1.0.0/16"}}, False, "RFC 1918"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "169.254.4.0/24"}}, False, "RFC 1918"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "198.18.4.0/24"}}, False, "RFC 1918"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "192.0.0.0/24"}}, False, "RFC 1918"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "192.168.77.0/24"}}, True, ""),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "172.16.230.0/24"}}, False, "network registry"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "172.16.0.0/16"}}, False, "network registry"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "172.16.60.0/24", "other": "172.16.60.0/24"}}, False, "overlaps the subnet of app other"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"other": "172.16.60.0/24"}}, False, "APP_SUBNETS.notes is required"),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "172.16.60.0/24", "other": "172.16.61.0/24"}}, True, ""),
    ({"NETWORK_MODE": "per_app", "APP_SUBNETS": {"notes": "10.40.0.0/16"}}, True, ""),
])
def test_mode_and_subnet_checks(tmp_path, extra, ok, needle):
    dep = Deployment(tmp_path, container(), dict(VAULT, **extra))
    mode_msg = dep.run().assert_passes(MODE_TASK) if dep.check_ok or extra.get("NETWORK_MODE") == "bogus" else None
    if ok:
        assert dep.check_ok and mode_msg is None
        return
    if extra["NETWORK_MODE"] == "bogus":
        assert needle in mode_msg
    else:
        errors = " ".join(json.loads(dep.ctx["skapp_check"]["stdout"])["errors"]) if not dep.check_ok else ""
        assert needle in errors or (mode_msg and needle in mode_msg), (errors, mode_msg)


def test_the_play_hands_the_mode_subnets_and_registry_to_the_validator():
    t = tasks_named("prod")["Validate the app file and decide its effective visibility"]["command"]["argv"]
    for flag in ("--network-mode", "--app-subnets", "--registry"):
        assert flag in t


FOUNDATION = ("Validate the inputs of this run", "Resolve this app's paths",
              "Read the app file as data, nothing in it is ever templated", "Resolve the estate's settings",
              "Validate the app file and decide its effective visibility", "Refuse an invalid app file")


@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_the_foundation_tasks_always_run(env):
    """Every other task reads what these set (skapp_def, skapp_check, the paths), so no tag selection,
    `--tags networks` or `--skip-tags networks` included, may leave them out."""
    t = tasks_named(env)
    for name in FOUNDATION:
        assert t[name]["tags"] == ["always"], name
    for name in (MODE_TASK, NAME_TASK):
        assert "networks" in t[name]["tags"], name


def test_the_traefik_attach_check_fails_when_the_network_cannot_be_inspected():
    check = tasks_named("prod")["Check that Traefik is attached to this app's edge network (per_app mode)"]["shell"]
    assert '[ -z "$id" ]' in check and check.index('[ -z "$id" ]') < check.index('grep -qx "$id"')


def test_per_app_plays_attach_check_and_network_tasks():
    t = tasks_named("prod")
    shared = t["Ensure the shared edge network exists"]
    own = t["Ensure this app's own edge network exists (per_app mode)"]
    assert shared["when"] == "skapp_network_mode == 'shared'"
    assert own["when"] == "skapp_network_mode == 'per_app'"
    check = t["Check that Traefik is attached to this app's edge network (per_app mode)"]
    assert "skfence.EXTRA_NETWORKS" in check["shell"] and "docker service inspect" in check["shell"]
    assert "skfenceha" in check["shell"]  # says so when only the HA edge exists


def test_the_three_env_plays_differ_only_in_env_and_network_defaults():
    norm = []
    for e in ("dev", "staging", "prod"):
        t = (ROLE / f"deploy_skapp-{e}.yml").read_text()
        t = re.sub(r"skapp_%s_networks.*?\]\) \}\}\"" % e, "NETS", t, flags=re.S)
        norm.append(t.replace(f"deploy_skapp-{e}.yml", "P").replace(f"env: {e}", "env: X"))
    assert norm[0] == norm[1] == norm[2]


# ------------------------------------------------------------ skhostfw
FW_VAULTS = {
    "tunnel": {}, "direct": {"PUBLIC_TCP_PORTS": [80, 443]},
    "tailnet": {"TAILNET_ENABLED": True, "SSH_ALLOW_FROM": "tailnet", "TAILNET_CIDRS": ["198.51.100.0/24", "2001:db8:100::/48"]},
    "extra": {"TAILNET_ENABLED": True, "EXTRA_ALLOW": [
        {"proto": "tcp", "port": 9100, "from": "tailnet"}, {"proto": "udp", "port": 514, "from": "192.0.2.0/24"},
        {"proto": "tcp", "port": 5432, "from": "2001:db8::/32"}, {"proto": "tcp", "port": 25, "from": "any"}]},
}
RESTRICTED_ANY = {"BRIDGE_POLICY": "restricted", "PUBLIC_TCP_PORTS": [80, 443], "EXTRA_ALLOW": [{"proto": "tcp", "port": 9999, "from": "any"}],
                  "BRIDGE_ALLOW": [{"proto": "tcp", "port": 8081, "iface": "docker_gwbridge"}]}
RESTRICTED = {"BRIDGE_POLICY": "restricted", "PUBLIC_TCP_PORTS": [80, 443],
              "BRIDGE_ALLOW": [{"proto": "udp", "port": 53}, {"proto": "tcp", "port": 53},
                               {"proto": "tcp", "port": 8081, "iface": "docker_gwbridge"}]}


@pytest.fixture(scope="module")
def fw(tmp_path_factory):
    base = tmp_path_factory.mktemp("edgefw")
    out = {}
    for i, (name, vault) in enumerate(list(FW_VAULTS.items()) + [("restricted", RESTRICTED),
                                                                    ("restricted_default_allow", {"BRIDGE_POLICY": "restricted"}),
                                                                    ("restricted_any", RESTRICTED_ANY),
                                                                    ("restricted_tailnet", dict(FW_VAULTS["tailnet"], BRIDGE_POLICY="restricted"))]):
        out[name] = fwt.ok(base / str(i), "skhostfw", vault)
    return out


@pytest.mark.parametrize("name", list(FW_VAULTS))
def test_default_firewall_rules_are_byte_identical_to_main(fw, name):
    assert (fw[name] / fwt.RULES).read_text() == (GOLDEN / f"skhostfw_{name}.nft").read_text()


def test_explicit_open_policy_is_the_default(tmp_path):
    out = fwt.ok(tmp_path, "skhostfw", {"BRIDGE_POLICY": "open", "BRIDGE_ALLOW": [{"proto": "tcp", "port": 8081}]})
    assert (out / fwt.RULES).read_text() == (GOLDEN / "skhostfw_tunnel.nft").read_text()


def _bridge_rules(text):
    return [r for r in fwt.chains(text)["input"] if r.startswith("iifname") and "dport" in r]


@pytest.mark.parametrize("name", ["restricted", "restricted_default_allow", "restricted_tailnet", "restricted_any"])
def test_restricted_never_accepts_bridges_to_ssh_or_swarm(fw, name):
    text = (fw[name] / fwt.RULES).read_text()
    inp = fwt.chains(text)["input"]
    assert not any(r.startswith("iifname {") and "dport" not in r and not r.endswith("ct state new drop") for r in inp), "a blanket interface accept is left"
    for r in inp:
        if re.match(r'iifname \{[^}]*(docker|br-)', r):
            assert not re.search(r"dport (22|2377|7946|4789)\b", r), r
    assert "iifname \"lo\" accept" in inp
    assert not any('"docker0"' in r and "dport" not in r and not r.endswith("ct state new drop") for r in inp)


@pytest.mark.parametrize("name", ["restricted", "restricted_default_allow", "restricted_tailnet", "restricted_any"])
def test_restricted_drops_new_bridge_traffic_before_every_interface_blind_accept(fw, name):
    """SSH, PUBLIC_TCP_PORTS and EXTRA_ALLOW from any accept on any interface, so the bridge drop
    must come first in the input chain, after the BRIDGE_ALLOW accepts."""
    inp = fwt.chains((fw[name] / fwt.RULES).read_text())["input"]
    drop = next(i for i, r in enumerate(inp) if r.startswith("iifname {") and r.endswith("ct state new drop"))
    assert "docker0" in inp[drop] and "br-*" in inp[drop] and "docker_gwbridge" in inp[drop]
    allows = [i for i, r in enumerate(inp) if r.startswith("iifname {") and "dport" in r and "docker" in r]
    assert allows and max(allows) < drop
    blind = [i for i, r in enumerate(inp) if r.endswith("accept") and r.startswith(("tcp dport", "udp dport"))]
    assert blind and all(i > drop for i in blind), (drop, blind)
    for i, r in enumerate(inp):
        if r.startswith("iifname {") and "dport" in r and "docker" in r:
            assert i < drop


def test_restricted_allows_exactly_the_listed_ports(fw):
    inp = fwt.chains((fw["restricted"] / fwt.RULES).read_text())["input"]
    assert 'iifname { "docker0", "docker_gwbridge", "br-*" } udp dport 53 accept' in inp
    assert 'iifname { "docker0", "docker_gwbridge", "br-*" } tcp dport 53 accept' in inp
    assert 'iifname { "docker_gwbridge" } tcp dport 8081 accept' in inp
    assert len(_bridge_rules("\n".join(["chain input {"] + inp + ["}"]))) >= 3


def test_restricted_default_allow_is_dns_only(fw):
    inp = fwt.chains((fw["restricted_default_allow"] / fwt.RULES).read_text())["input"]
    ports = [re.search(r"(\w+) dport (\d+)", r).groups() for r in inp if r.startswith("iifname {") and "dport" in r and "docker" in r]
    assert sorted(ports) == [("tcp", "53"), ("udp", "53")]


def test_restricted_leaves_forward_and_the_rest_of_input_unchanged(fw):
    base = fwt.chains((fw["direct"] / fwt.RULES).read_text())
    got = fwt.chains((fw["restricted"] / fwt.RULES).read_text())
    assert got["forward"] == base["forward"]
    assert got["prerouting"] == base["prerouting"]
    rest = lambda c: [r for r in c["input"] if not r.startswith("iifname")]
    assert rest(got) == rest(base)
    # forwarded container traffic (egress, container to container) still passes
    assert any(r.startswith("iifname { \"lo\", \"docker0\"") and r.endswith("accept") for r in got["forward"])


@pytest.mark.parametrize("name", ["restricted", "restricted_default_allow", "restricted_tailnet", "restricted_any"])
def test_restricted_ruleset_passes_nft_check(fw, name):
    fwt.assert_nft_accepts(fw[name] / fwt.RULES)


NS_SCRIPT = r"""
import socket, subprocess, sys, time
rules = sys.argv[1]
def sh(*a, **k):
    return subprocess.run(a, check=True, **k)
sh("ip", "link", "set", "lo", "up")
sh("ip", "link", "add", "docker_gwbridge", "type", "veth", "peer", "name", "peer0")
sh("ip", "addr", "add", "10.99.0.1/24", "dev", "docker_gwbridge")
sh("ip", "link", "set", "docker_gwbridge", "up")
child = subprocess.Popen(["unshare", "-n", "sleep", "60"])
time.sleep(0.5)
try:
    sh("ip", "link", "set", "peer0", "netns", str(child.pid))
    ns = ["nsenter", "-t", str(child.pid), "-n"]
    sh(*ns, "ip", "link", "set", "lo", "up")
    sh(*ns, "ip", "addr", "add", "10.99.0.2/24", "dev", "peer0")
    sh(*ns, "ip", "link", "set", "peer0", "up")
    sh("nft", "-f", rules)
    ports = [22, 2377, 7946, 9999, 8081]
    socks = []
    for p in ports:
        s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", p)); s.listen(5); socks.append(s)
    probe = "import socket,sys\ns=socket.socket();s.settimeout(1.5)\ntry:\n s.connect(('10.99.0.1',int(sys.argv[1])));print('OPEN')\nexcept Exception:\n print('CLOSED')"
    for p in ports:
        out = subprocess.run(ns + [sys.executable, "-c", probe, str(p)], capture_output=True, text=True).stdout.strip()
        print(p, out)
finally:
    child.kill()
"""


def test_a_bridge_cannot_reach_ssh_swarm_or_an_any_source_port_when_restricted(fw, tmp_path):
    """Loaded into a throwaway network namespace only (never this host's firewall): a veth named
    docker_gwbridge stands in for the bridge. Skipped where user namespaces or netlink are not allowed."""
    import os
    if shutil.which("unshare") is None or shutil.which("nsenter") is None or shutil.which("nft") is None:
        if os.environ.get("CI"):
            pytest.fail("CI must run the namespace check, but unshare, nsenter or nft is not installed")
        pytest.skip("unshare, nsenter or nft not installed")
    script = tmp_path / "ns.py"
    script.write_text(NS_SCRIPT)
    rules = str(fw["restricted_any"] / fwt.RULES)
    r = subprocess.run(["unshare", "-rn", "python3", str(script), rules], capture_output=True, text=True, timeout=120)
    if r.returncode != 0 and os.environ.get("SKHOSTFW_NFT_SUDO") == "1":
        # no user namespaces: root in a fresh network namespace (nothing is loaded into the host's)
        r = subprocess.run(["sudo", "-n", "unshare", "-n", shutil.which("python3"), str(script), rules],
                           capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        if os.environ.get("CI"):
            pytest.fail("CI must run the namespace check: " + r.stderr[-500:])
        pytest.skip("cannot build a network namespace here: " + r.stderr[-200:])
    got = dict(line.split() for line in r.stdout.splitlines() if line.strip())
    assert got == {"22": "CLOSED", "2377": "CLOSED", "7946": "CLOSED", "9999": "CLOSED", "8081": "OPEN"}, got


@pytest.mark.parametrize("vault,needle", [
    ({"BRIDGE_POLICY": "strict"}, "BRIDGE_POLICY open or restricted"),
    ({"BRIDGE_POLICY": "restricted", "BRIDGE_ALLOW": [{"proto": "tcp", "port": 22}]}, "never gets SSH_PORT"),
    ({"BRIDGE_POLICY": "restricted", "BRIDGE_ALLOW": [{"proto": "tcp", "port": 2377}]}, "never gets SSH_PORT"),
    ({"BRIDGE_POLICY": "restricted", "BRIDGE_ALLOW": [{"proto": "udp", "port": 7946}]}, "never gets SSH_PORT"),
    ({"BRIDGE_POLICY": "restricted", "BRIDGE_ALLOW": [{"proto": "udp", "port": 4789}]}, "never gets SSH_PORT"),
    ({"BRIDGE_POLICY": "restricted", "BRIDGE_ALLOW": [{"proto": "tcp", "port": 8081, "iface": "eth0"}]}, "BRIDGE_ALLOW entries are"),
    ({"BRIDGE_POLICY": "restricted", "BRIDGE_ALLOW": [{"proto": "icmp", "port": 1}]}, "BRIDGE_ALLOW entries are"),
    ({"BRIDGE_POLICY": "restricted", "BRIDGE_ALLOW": "53"}, "BRIDGE_ALLOW entries are"),
])
def test_play_refuses_a_bridge_policy_that_would_open_ssh_or_swarm(tmp_path, vault, needle):
    assert needle in fwt.fails(tmp_path, "skhostfw", vault)


def test_the_bridge_keys_are_documented():
    readme = (fwt.ROLE / "README.md").read_text()
    assert "`BRIDGE_POLICY`" in readme and "`BRIDGE_ALLOW`" in readme
    assert "NETWORK_MODE" in (ROLE / "README.md").read_text()

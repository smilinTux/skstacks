"""optional/skhostfw (host firewall) rendered through REAL Ansible (the render
gate's rewriter) for the direct, tunnel and tailnet shapes: the exact rules,
what the play refuses, and that the role stays inert for everything else.

The ruleset is syntax-checked with `nft -c` (check mode: it never loads
anything). That needs netlink privileges, so it runs unprivileged only inside
a user namespace; otherwise set SKHOSTFW_NFT_SUDO=1 to use `sudo -n nft -c`.
The check is skipped, with that reason, only when none of these work.
"""
import contextlib
import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from role_render_support import fails, ok
import role_render_support as rrs

rp = rrs.rp
ROLE = rp.ANSIBLE / "optional" / "skhostfw"
# the play renders to the staging path and moves the file to the live path only after the
# confirmed load, so the rendered ruleset the gate sees is the staged one
RULES = "etc/skhostfw/skhostfw.nft.staged"
LIVE_RULES = "etc/skhostfw/skhostfw.nft"
UNIT = "etc/systemd/system/skhostfw.service"
TRUSTED = '"lo", "docker0", "docker_gwbridge", "br-*"'

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")


def chains(text: str) -> dict[str, list[str]]:
    """chain name -> its rule lines (the type/hook line excluded)."""
    out, cur = {}, None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("chain "):
            cur = s.split()[1]
            out[cur] = []
        elif cur and s == "}":
            cur = None
        elif cur and s and not s.startswith("#") and not s.startswith("type "):
            out[cur].append(s)
    return out


def _nft_check_cmds(path: Path):
    if shutil.which("nft") is None:
        return None, "nft is not installed"
    for cmd in (["nft"], ["unshare", "-rn", "nft"]):
        if cmd[0] != "nft" and shutil.which(cmd[0]) is None:
            continue
        r = subprocess.run(cmd + ["-c", "-f", str(path)], capture_output=True, text=True)
        if r.returncode == 0:
            return r, ""
        if "Operation not permitted" not in r.stderr and "write failed" not in r.stderr:
            return r, ""
    if os.environ.get("SKHOSTFW_NFT_SUDO") == "1":
        return subprocess.run(["sudo", "-n", "nft", "-c", "-f", str(path)], capture_output=True, text=True), ""
    return None, "nft -c needs netlink privileges here (no user namespace); set SKHOSTFW_NFT_SUDO=1 to use sudo -n"


def assert_nft_accepts(path: Path):
    r, why = _nft_check_cmds(path)
    if r is None:
        if os.environ.get("CI"):
            pytest.fail("CI must run the nft -c check, but it cannot here: " + why)
        pytest.skip(why)
    assert r.returncode == 0, r.stderr


@contextlib.contextmanager
def inventory(host_vars=None, extra_hosts=0):
    """Add vars to the gate's one inventory host, and optionally more hosts."""
    real = rp.write_inventory

    def patched(path, group):
        real(path, group)
        doc = yaml.safe_load(path.read_text())
        host = doc["all"]["hosts"]["localhost"]
        host.update(host_vars or {})
        for n in range(extra_hosts):
            name = f"localhost{n + 2}"
            doc["all"]["hosts"][name] = dict(host)
            for g in doc["all"]["children"].values():
                g["hosts"][name] = None
        path.write_text(yaml.safe_dump(doc))

    rp.write_inventory = patched
    try:
        yield
    finally:
        rp.write_inventory = real


@pytest.fixture(scope="module")
def shapes(tmp_path_factory):
    """Render each shape once: {name: out_dir}."""
    base = tmp_path_factory.mktemp("skhostfw")
    vaults = {
        "tunnel": {},
        "direct": {"PUBLIC_TCP_PORTS": [80, 443]},
        "tailnet": {"TAILNET_ENABLED": True, "SSH_ALLOW_FROM": "tailnet",
                    "TAILNET_CIDRS": ["198.51.100.0/24", "2001:db8:100::/48"]},
        "tailnet_public": {"TAILNET_ENABLED": True, "PUBLIC_TCP_PORTS": [80, 443], "SSH_PORT": 2222,
                           "TAILNET_INTERFACE": "ts0", "TAILNET_TCP_PORTS": [443, 8443],
                           "TRUSTED_INTERFACES": ["lo", "docker0"]},
        "extra": {"TAILNET_ENABLED": True, "EXTRA_ALLOW": [
            {"proto": "tcp", "port": 9100, "from": "tailnet"},
            {"proto": "udp", "port": 514, "from": "192.0.2.0/24"},
            {"proto": "tcp", "port": 5432, "from": "2001:db8::/32"},
            {"proto": "tcp", "port": 25, "from": "any"}]},
        "absent": {"STATE": "absent"},
    }
    out = {}
    for i, (name, vault) in enumerate(vaults.items()):
        port = {"ansible_port": vault["SSH_PORT"]} if "SSH_PORT" in vault else {}
        with inventory(port):
            out[name] = ok(base / str(i), "skhostfw", vault)
    return out


def test_tunnel_shape_opens_only_ssh(shapes):
    text = (shapes["tunnel"] / RULES).read_text()
    c = chains(text)
    assert c["prerouting"] == []
    assert c["input"] == [
        "ct state invalid drop",
        "ct state { established, related } accept",
        f"iifname {{ {TRUSTED} }} accept",
        "meta l4proto { icmp, ipv6-icmp } accept",
        "meta nfproto ipv4 udp sport 67 udp dport 68 accept",
        "ip6 saddr fe80::/10 udp sport 547 udp dport 546 accept",
        "tcp dport 22 accept",
        "ct state new drop",
    ]
    assert c["forward"] == [
        "ct state invalid drop",
        "ct state { established, related } accept",
        f"iifname {{ {TRUSTED} }} accept",
        "meta l4proto { icmp, ipv6-icmp } accept",
        "ct state new drop",
    ]
    assert "tailscale" not in text and "41641" not in text


def test_direct_shape_adds_public_ports_to_input_and_forward(shapes):
    c = chains((shapes["direct"] / RULES).read_text())
    assert "tcp dport { 80, 443 } accept" in c["input"]
    assert "ct status dnat meta l4proto tcp ct original proto-dst { 80, 443 } accept" in c["forward"]
    assert c["prerouting"] == []
    # the public rules sit between SSH and the final drop, so nothing else opens
    i = c["input"]
    assert i.index("tcp dport 22 accept") < i.index("tcp dport { 80, 443 } accept") < i.index("ct state new drop")
    assert i[-1] == c["forward"][-1] == "ct state new drop"


def test_tailnet_shape_ssh_only_on_the_tailnet_and_anti_spoof(shapes):
    text = (shapes["tailnet"] / RULES).read_text()
    c = chains(text)
    assert c["prerouting"] == [
        'iifname != { "tailscale0", "lo" } ip saddr { 198.51.100.0/24 } drop',
        'iifname != { "tailscale0", "lo" } ip6 saddr { 2001:db8:100::/48 } drop',
    ]
    assert c["input"][6:] == [
        'iifname "tailscale0" tcp dport 22 accept',
        "udp dport 41641 accept",
        'iifname "tailscale0" tcp dport { 80, 443 } accept',
        "ct state new drop",
    ]
    assert "tcp dport 22 accept" not in [r for r in c["input"] if not r.startswith("iifname")]
    assert c["forward"][4:] == [
        'iifname "tailscale0" ct status dnat meta l4proto tcp ct original proto-dst { 80, 443 } accept',
        "ct state new drop",
    ]


def test_tailnet_interface_is_never_trusted_and_swarm_ports_stay_closed(shapes):
    for name in ("tailnet", "tailnet_public", "extra", "direct", "tunnel"):
        text = (shapes[name] / RULES).read_text()
        c = chains(text)
        iface = "ts0" if name == "tailnet_public" else "tailscale0"
        for chain in ("input", "forward"):
            for rule in c[chain]:
                if rule.startswith("iifname {"):
                    assert iface not in rule, (name, rule)
            # an unconditional accept of the tailnet interface would end in "accept" with no port
            assert f'iifname "{iface}" accept' not in c[chain]
        for port in ("2377", "7946", "4789", "8082"):
            assert not re.search(rf"\b{port}\b", re.sub(r"#.*", "", text)), (name, port)


def test_tailnet_with_public_ports_custom_interface_and_ssh_port(shapes):
    c = chains((shapes["tailnet_public"] / RULES).read_text())
    # the default ranges come from the role's defaults file, the one place they are written
    dflt = yaml.safe_load((ROLE / "vars/defaults.yml").read_text())["skhostfw_defaults"]["TAILNET_CIDRS"]
    v4 = [x for x in dflt if ":" not in x]
    v6 = [x for x in dflt if ":" in x]
    assert c["prerouting"] == [
        f'iifname != {{ "ts0", "lo" }} ip saddr {{ {", ".join(v4)} }} drop',
        f'iifname != {{ "ts0", "lo" }} ip6 saddr {{ {", ".join(v6)} }} drop',
    ]
    assert "iifname { \"lo\", \"docker0\" } accept" in c["input"]
    assert "tcp dport 2222 accept" in c["input"]
    assert 'iifname "ts0" tcp dport { 443, 8443 } accept' in c["input"]
    assert "tcp dport { 80, 443 } accept" in c["input"]
    assert 'iifname "ts0" ct status dnat meta l4proto tcp ct original proto-dst { 443, 8443 } accept' in c["forward"]


def test_extra_allow_by_source_kind(shapes):
    c = chains((shapes["extra"] / RULES).read_text())
    assert c["input"][-5:-1] == [
        'iifname "tailscale0" tcp dport 9100 accept',
        "ip saddr 192.0.2.0/24 udp dport 514 accept",
        "ip6 saddr 2001:db8::/32 tcp dport 5432 accept",
        "tcp dport 25 accept",
    ]
    assert c["forward"][-5:-1] == [
        'iifname "tailscale0" ct status dnat meta l4proto tcp ct original proto-dst 9100 accept',
        "ip saddr 192.0.2.0/24 ct status dnat meta l4proto udp ct original proto-dst 514 accept",
        "ip6 saddr 2001:db8::/32 ct status dnat meta l4proto tcp ct original proto-dst 5432 accept",
        "ct status dnat meta l4proto tcp ct original proto-dst 25 accept",
    ]


def test_ruleset_is_its_own_atomic_table_and_never_flushes_or_touches_docker(shapes):
    for name in ("tunnel", "direct", "tailnet", "tailnet_public", "extra"):
        text = (shapes[name] / RULES).read_text()
        code = [l for l in text.splitlines() if not l.lstrip().startswith("#")]
        assert code[:2] == ["table inet skhostfw", "delete table inet skhostfw"]
        assert code[2] == "table inet skhostfw {"
        body = "\n".join(code)
        assert "flush" not in body and "DOCKER" not in body and "table ip " not in body
        assert body.count("hook ") == 3
        assert "hook prerouting priority raw;" in body
        assert "hook input priority filter - 10;" in body
        assert "hook forward priority filter - 10;" in body


@pytest.mark.parametrize("name", ["tunnel", "direct", "tailnet", "tailnet_public", "extra"])
def test_rendered_ruleset_passes_nft_check(shapes, name):
    assert_nft_accepts(shapes[name] / RULES)


def test_unit_orders_before_the_network_and_removes_only_its_table(shapes):
    unit = (shapes["tunnel"] / UNIT).read_text()
    assert "Type=oneshot" in unit and "RemainAfterExit=yes" in unit
    assert "Before=network-pre.target" in unit
    assert "ExecStart=/usr/sbin/nft -f /etc/skhostfw/skhostfw.nft" in unit
    assert "ExecStop=-/usr/sbin/nft delete table inet skhostfw" in unit
    assert "flush" not in unit
    assert "WantedBy=multi-user.target" in unit


def test_state_absent_renders_nothing(shapes):
    assert not (shapes["absent"] / RULES).exists()
    assert not (shapes["absent"] / LIVE_RULES).exists()
    assert not (shapes["absent"] / UNIT).exists()


SWARM = [{"proto": "tcp", "port": 2377, "from": "any"}, {"proto": "tcp", "port": 7946, "from": "any"},
         {"proto": "udp", "port": 7946, "from": "any"}, {"proto": "udp", "port": 4789, "from": "any"}]


def test_forward_accepts_all_require_dnat(shapes):
    for name in ("direct", "tailnet", "tailnet_public", "extra"):
        for rule in chains((shapes[name] / RULES).read_text())["forward"]:
            if "ct original proto-dst" in rule:
                assert "ct status dnat" in rule, (name, rule)


def test_play_source_modes_and_markers():
    for env in ("dev", "staging", "prod"):
        play = (ROLE / f"deploy_skhostfw-{env}.yml").read_text()
        assert "# skstacks: every-node" in play
        assert f"env: {env}" in play
    plays = [yaml.safe_load((ROLE / f"deploy_skhostfw-{e}.yml").read_text()) for e in ("dev", "staging", "prod")]
    for p in plays:
        tasks = p[1]["tasks"]
        rules = next(t for t in tasks if t["name"].startswith("Render the ruleset"))
        assert rules["template"]["mode"] == "0600"
        assert rules["template"]["validate"] == "{{ skhostfw_nft_bin }} -c -f %s"
    text = (ROLE / "deploy_skhostfw-prod.yml").read_text()
    assert "DOCKER-USER" not in "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    # the play only READS /etc/nftables.conf for a flush line (to warn); it never runs one
    assert not re.search(r"nft\b[^\n]*\bflush\b", text)


# ---- what the play refuses ------------------------------------------------

@pytest.mark.parametrize("vault, needle", [
    ({"TAILNET_ENABLED": True, "TRUSTED_INTERFACES": ["lo", "tailscale0"]}, "covers the tailnet interface"),
    ({"TAILNET_ENABLED": True, "TRUSTED_INTERFACES": ["lo", "tailscale*"]}, "covers the tailnet interface"),
    ({"TRUSTED_INTERFACES": ["*"]}, "covers the tailnet interface"),
    ({"TAILNET_INTERFACE": "ts0", "TRUSTED_INTERFACES": ["lo", "ts*"]}, "covers the tailnet interface"),
    ({"SSH_ALLOW_FROM": "tailnet"}, "needs TAILNET_ENABLED"),
    ({"EXTRA_ALLOW": [{"proto": "tcp", "port": 9100, "from": "tailnet"}]}, "from: tailnet needs TAILNET_ENABLED"),
    ({"PUBLIC_TCP_PORTS": [80, 70000]}, "PUBLIC_TCP_PORTS must be a list of integers"),
    ({"PUBLIC_TCP_PORTS": ["80"]}, "PUBLIC_TCP_PORTS must be a list of integers"),
    ({"EXTRA_ALLOW": [{"proto": "icmp", "port": 1, "from": "any"}]}, "EXTRA_ALLOW entries are"),
    ({"EXTRA_ALLOW": [{"proto": "tcp", "port": 80, "from": "192.0.2.0/33"}]}, "EXTRA_ALLOW entries are"),
    ({"SSH_ALLOW_FROM": "everyone"}, "SSH_ALLOW_FROM any or tailnet"),
    ({"TAILNET_INTERFACE": "tailscale0; drop"}, "TAILNET_INTERFACE"),
    ({"TAILNET_CIDRS": ["198.51.100.0/24", "not-a-cidr"]}, "TAILNET_CIDRS"),
])
def test_play_refuses(tmp_path, vault, needle):
    assert needle in fails(tmp_path, "skhostfw", vault)


def test_tailnet_ssh_is_refused_when_tailscale_is_not_running(tmp_path, monkeypatch):
    monkeypatch.setitem(rp.FAKE_STDOUT, "skhostfw_tailscale_status", '{"BackendState": "Stopped"}')
    log = fails(tmp_path, "skhostfw", {"TAILNET_ENABLED": True, "SSH_ALLOW_FROM": "tailnet"})
    assert "does not report Running" in log


def test_tailnet_ssh_is_accepted_when_tailscale_runs(tmp_path):
    # the gate's stand-in answers Running
    with inventory({"ansible_port": 2200}):
        out = ok(tmp_path, "skhostfw", {"TAILNET_ENABLED": True, "SSH_ALLOW_FROM": "tailnet", "SSH_PORT": 2200})
    assert 'iifname "tailscale0" tcp dport 2200 accept' in (out / RULES).read_text()


# ---- rule 8: nothing changes unless the role is run -----------------------

def test_no_other_role_or_template_references_skhostfw():
    hits = []
    for p in sorted(rp.ANSIBLE.rglob("*")):
        # the tailnet role's own docs may point at this one; no other role may reference it
        if not p.is_file() or ROLE in p.parents or ((rp.ANSIBLE / "optional/sktailnet") in p.parents and p.suffix == ".md"):
            continue
        try:
            if "skhostfw" in p.read_text():
                hits.append(str(p.relative_to(rp.ANSIBLE)))
        except UnicodeDecodeError:
            pass
    assert hits == []


def test_readme_documents_every_key_and_the_docker_interaction():
    readme = (ROLE / "README.md").read_text()
    defaults = yaml.safe_load((ROLE / "vars/defaults.yml").read_text())["skhostfw_defaults"]
    for key in defaults:
        assert f"`{key}`" in readme, key
    for must in ("DOCKER-USER", "DNAT", "ct original proto-dst", "UFW"):
        assert must in readme, must


# ---- lockout guards ---------------------------------------------------------

def test_play_refuses_when_the_connection_port_is_not_ssh_port(tmp_path):
    with inventory({"ansible_port": 2200, "skhostfw_assume_remote": True}):
        assert "connects on port 2200" in fails(tmp_path / "a", "skhostfw", {})
    with inventory({"ansible_port": 2200, "skhostfw_assume_remote": True}):
        ok(tmp_path / "b", "skhostfw", {"SSH_PORT": 2200})
    # a local run has no SSH connection to protect
    with inventory({"ansible_port": 2200}):
        ok(tmp_path / "c", "skhostfw", {})


def test_remote_tailnet_ssh_needs_a_tailnet_address(tmp_path, monkeypatch):
    vault = {"TAILNET_ENABLED": True, "SSH_ALLOW_FROM": "tailnet"}
    monkeypatch.setitem(rp.FAKE_STDOUT, "skhostfw_hostcheck", "outside")
    with inventory({"skhostfw_assume_remote": True}):
        assert "which is not inside" in fails(tmp_path / "a", "skhostfw", vault)
    monkeypatch.setitem(rp.FAKE_STDOUT, "skhostfw_hostcheck", "inside")
    with inventory({"skhostfw_assume_remote": True}):
        ok(tmp_path / "b", "skhostfw", vault)


def test_multi_node_play_is_refused_unless_swarm_ports_are_covered(tmp_path):
    with inventory({"skhostfw_nodes": 2}):
        assert "targets 2 hosts" in fails(tmp_path / "a", "skhostfw", {})
    with inventory({"skhostfw_nodes": 2}):
        log = fails(tmp_path / "b", "skhostfw", {"EXTRA_ALLOW": SWARM[:3]})
        assert "never any" in log
    # a node CIDR (or any other source) satisfies it: the guard checks the ports, not the source
    cidr = [dict(e, **{"from": "192.0.2.0/24"}) for e in SWARM]
    with inventory({"skhostfw_nodes": 2}):
        ok(tmp_path / "c", "skhostfw", {"EXTRA_ALLOW": cidr})
    with inventory({"skhostfw_multi_node_ok": True, "skhostfw_nodes": 2}):
        ok(tmp_path / "d", "skhostfw", {})


def test_play_refuses_when_the_host_network_overlaps_the_tailnet_ranges(tmp_path, monkeypatch):
    monkeypatch.setitem(rp.FAKE_STDOUT, "skhostfw_overlap", "default gateway 198.51.100.1")
    vault = {"TAILNET_ENABLED": True, "TAILNET_CIDRS": ["198.51.100.0/24"]}
    assert "default gateway 198.51.100.1" in fails(tmp_path / "a", "skhostfw", vault)
    # the overlap only matters when the tailnet rules are rendered
    ok(tmp_path / "b", "skhostfw", {})
    # a narrower TAILNET_CIDRS that excludes it passes (the host script then reports nothing)
    monkeypatch.setitem(rp.FAKE_STDOUT, "skhostfw_overlap", "")
    ok(tmp_path / "c", "skhostfw", {"TAILNET_ENABLED": True, "TAILNET_CIDRS": ["203.0.113.0/24"]})


def _filters():
    spec = importlib.util.spec_from_file_location("skhostfw_guard", ROLE / "src/guard/skhostfw_guard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return {"skhostfw_in_cidrs": mod.skhostfw_in_cidrs,
            "skhostfw_cgnat_conflicts": mod.skhostfw_cgnat_conflicts, "main": mod.main}


def test_cgnat_filter_finds_gateway_nameserver_and_interface_address():
    f = _filters()["skhostfw_cgnat_conflicts"]
    cidrs = ["198.51.100.0/24", "2001:db8:100::/48"]
    addr = ('[{"ifname": "lo", "addr_info": [{"local": "198.51.100.9"}]},'
            ' {"ifname": "tailscale0", "addr_info": [{"local": "198.51.100.7"}]},'
            ' {"ifname": "eth0", "addr_info": [{"local": "198.51.100.5"}, {"local": "192.0.2.5"}, {"local": "2001:db8:100::5"}]}]')
    got = f(addr, '[{"gateway": "198.51.100.1"}]', "nameserver 198.51.100.53\nnameserver 192.0.2.53\n", cidrs, "tailscale0")
    assert got == ["default gateway 198.51.100.1", "nameserver 198.51.100.53",
                   "address 198.51.100.5 on eth0", "address 2001:db8:100::5 on eth0"]
    # a resolver reached through the tailnet interface (MagicDNS) is not a conflict
    via = {"198.51.100.53": '[{"dst": "198.51.100.53", "dev": "tailscale0"}]',
           "198.51.100.54": '[{"dst": "198.51.100.54", "dev": "eth0"}]'}
    resolv = "nameserver 198.51.100.53\nnameserver 198.51.100.54\nnameserver 192.0.2.53\n"
    assert f("", "", resolv, cidrs, "tailscale0", route_get=lambda ns: via.get(ns, "")) == ["nameserver 198.51.100.54"]
    assert f("", "", resolv, cidrs, "tailscale0") == ["nameserver 198.51.100.53", "nameserver 198.51.100.54"]
    assert f("", "", "", cidrs, "tailscale0") == []
    assert f("not json", "{", "", cidrs, "tailscale0") == []


def test_in_cidrs_filter_for_the_tailnet_ssh_guard():
    f = _filters()["skhostfw_in_cidrs"]
    cidrs = ["198.51.100.0/24", "2001:db8:100::/48"]
    assert f("198.51.100.20", cidrs) and f("2001:db8:100::7", cidrs)
    assert not f("192.0.2.20", cidrs) and not f("2001:db8:200::7", cidrs)
    assert not f("no-such-host.invalid", cidrs)


def test_guard_script_cli(capsys):
    main = _filters()["main"]
    assert main(["g", "hostcheck", "192.0.2.9", "192.0.2.0/24"]) == 0
    assert capsys.readouterr().out.strip() == "inside"
    assert main(["g", "hostcheck", "192.0.2.9", "198.51.100.0/24"]) == 0
    assert capsys.readouterr().out.strip() == "outside"
    assert main(["g"]) == 2
    assert main(["g", "bogus", "x"]) == 2


def test_remote_runs_use_commit_confirm_and_local_runs_skip_it():
    play = yaml.safe_load((ROLE / "deploy_skhostfw-prod.yml").read_text())[1]
    t = play["tasks"]
    names = [x["name"] for x in t]

    def idx(prefix):
        return next(i for i, n in enumerate(names) if n.startswith(prefix))

    reset_failed, arm, load = idx("Clear a failed rollback"), idx("Arm the rollback"), idx("Load the staged ruleset")
    reconnect, ping, cancel = idx("Reconnect"), idx("Confirm the connection"), idx("Cancel the rollback")
    look, fail, enable = idx("Look for the table"), idx("Fail the host when the rollback fired"), idx("Enable the firewall unit")
    move, align = idx("Move the confirmed ruleset"), idx("Bring the unit state in line")
    svc, svc_fail = idx("Read whether the rollback service started"), idx("Fail the host when the rollback service has started")
    assert reset_failed < arm < load < reconnect < ping < cancel < svc < svc_fail < look < fail < move < enable < align
    assert "skhostfw_remote | bool" in t[svc]["when"] and "skhostfw_remote | bool" in t[svc_fail]["when"]
    # the unit is only enabled for boot after the load is confirmed, and nothing re-applies after a fired rollback
    assert not any(n.startswith("Re-enable") for n in names)
    assert not any("enable --now" in str(x.get("command", "")) for x in t)
    assert t[enable]["systemd"].get("enabled") is True
    assert not any(x.get("systemd", {}).get("enabled") is True for x in t[:cancel])
    assert "skhostfw_table.rc" in t[fail]["when"] and "fail" in t[fail]
    cmd = " ".join(t[arm]["command"].split())
    assert "systemd-run --on-active=120 --unit skhostfw-rollback" in cmd
    # a fired rollback must also stop and disable the unit, or a reboot re-locks the host
    assert "systemctl disable --now skhostfw.service" in cmd and cmd.endswith('delete table inet skhostfw"')
    assert t[reset_failed]["command"] == "systemctl reset-failed skhostfw-rollback.service"
    assert t[reconnect]["meta"] == "reset_connection"
    for i in (reset_failed, arm, reconnect, ping, cancel):
        assert "skhostfw_remote | bool" in t[i]["when"]
    # the load does not depend on the unit being active or the rules having changed, and it reads the
    # STAGED file: the live file is not touched until the load is confirmed
    assert t[load]["when"] == "fw.STATE == 'present'"
    assert t[load]["command"] == "{{ skhostfw_nft_bin }} -f {{ skhostfw_rules_staged }}"
    absent = next(x for x in t if x["name"].startswith("Remove the unit"))
    assert "{{ skhostfw_confdir }}" in absent["loop"]
    pre = {x["name"]: x for x in play["pre_tasks"]}
    guard = pre["Refuse tailnet-only SSH when this play does not connect over the tailnet"]
    assert "inside" in guard["assert"]["that"][0]
    check = pre["Check where the tailnet-only SSH connection comes in (remote runs)"]
    assert check["delegate_to"] == "localhost" and "skhostfw_remote | bool" in check["when"]
    port = pre["Refuse when the SSH port the play connects on is not SSH_PORT"]
    assert "skhostfw_remote | bool" in port["when"]
    assert "ansible_connection" in pre["Note whether this play runs over a remote connection"]["set_fact"]["skhostfw_remote"]


def test_assume_remote_can_only_make_the_play_stricter():
    import jinja2
    play = yaml.safe_load((ROLE / "deploy_skhostfw-prod.yml").read_text())[1]
    note = next(x for x in play["pre_tasks"] if x["name"].startswith("Note whether this play runs"))
    expr = note["set_fact"]["skhostfw_remote"]
    env = jinja2.Environment()
    env.filters["bool"] = lambda v: str(v).lower() in ("true", "1", "yes")

    def remote(**ctx):
        return env.from_string(expr).render(**ctx) == "True"

    assert remote(ansible_connection="ssh", skhostfw_assume_remote=False)  # false never loosens an ssh run
    assert remote(ansible_connection="ssh")
    assert not remote(ansible_connection="local")
    assert remote(ansible_connection="local", skhostfw_assume_remote=True)
    assert not remote(ansible_connection="local", skhostfw_assume_remote=False)


def test_the_three_env_plays_differ_only_in_env():
    texts = {e: (ROLE / f"deploy_skhostfw-{e}.yml").read_text() for e in ("dev", "staging", "prod")}
    for e, t in texts.items():
        assert t.replace(f"env: {e}", "env: X") == texts["prod"].replace("env: prod", "env: X")


def _jinja():
    import jinja2
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined)
    env.filters["bool"] = lambda v: str(v).lower() in ("true", "1", "yes")
    return env


def _when(expr, **ctx):
    return _jinja().from_string("{{ " + expr + " }}").render(**ctx) == "True"


def test_enable_needs_positive_evidence_that_the_table_was_confirmed():
    play = yaml.safe_load((ROLE / "deploy_skhostfw-prod.yml").read_text())[1]
    tasks = {x["name"].split(" (")[0]: x for x in play["tasks"]}
    look = tasks["Look for the table"]
    enable = tasks["Enable the firewall unit"]
    cond = enable["when"]
    fw = {"STATE": "present"}
    # a check that ran and found the table
    assert _when(cond, fw=fw, skhostfw_table={"rc": 0})
    # found nothing, never ran (skipped register), or not defined at all: never enable
    assert not _when(cond, fw=fw, skhostfw_table={"rc": 1})
    assert not _when(cond, fw=fw, skhostfw_table={"skipped": True})
    assert not _when(cond, fw=fw)
    assert not _when(cond, fw={"STATE": "absent"}, skhostfw_table={"rc": 0})
    # simulate --skip-tags: whichever tag skips the check, the enable either is skipped too or sees a skipped check
    for skip in ({"post-deploy"}, {"units"}):
        look_runs = not (set(look["tags"]) & skip)
        enable_runs = not (set(enable["tags"]) & skip)
        table = {"rc": 0} if look_runs else {"skipped": True}
        assert not enable_runs or not look_runs or _when(cond, fw=fw, skhostfw_table=table)
        if enable_runs and not look_runs:
            assert not _when(cond, fw=fw, skhostfw_table=table), skip


def test_partial_runs_are_refused_unless_explicitly_allowed():
    play = yaml.safe_load((ROLE / "deploy_skhostfw-prod.yml").read_text())[1]
    first = next(t for t in play["pre_tasks"] if t["name"].startswith("Refuse a partial run"))
    assert first["name"].startswith("Refuse a partial run") and first["tags"] == ["always"]
    cond = first["assert"]["that"][0]
    assert _when(cond, ansible_run_tags=["all"], ansible_skip_tags=[])
    assert not _when(cond, ansible_run_tags=["config"], ansible_skip_tags=[])
    assert not _when(cond, ansible_run_tags=["units", "config"], ansible_skip_tags=[])
    assert not _when(cond, ansible_run_tags=["all"], ansible_skip_tags=["post-deploy"])
    assert _when(cond, ansible_run_tags=["config"], ansible_skip_tags=["units"], skhostfw_partial_ok=True)
    assert not _when(cond, ansible_run_tags=["config"], ansible_skip_tags=[], skhostfw_partial_ok=False)
    # Ansible may hand the tag lists over as tuples or sets: the `| list` in the condition makes the
    # comparison with ['all'] hold (a tuple never equals a list, so a bare == would refuse every run)
    assert _when(cond, ansible_run_tags=("all",), ansible_skip_tags=())
    assert _when(cond, ansible_run_tags=frozenset({"all"}), ansible_skip_tags=frozenset())
    assert not _when(cond, ansible_run_tags=("config",), ansible_skip_tags=())
    assert not _when(cond, ansible_run_tags=("all",), ansible_skip_tags=("post-deploy",))
    assert _when(cond, ansible_run_tags=("config",), ansible_skip_tags=("units",), skhostfw_partial_ok=True)


def test_vault_and_defaults_tasks_carry_always():
    play = yaml.safe_load((ROLE / "deploy_skhostfw-prod.yml").read_text())[1]
    pre = {x["name"]: x for x in play["pre_tasks"]}
    for name in ("Select vault file based on domain and cluster", "Load vault file",
                 "Load the skhostfw defaults", "Merge the instance vault over the defaults"):
        assert pre[name]["tags"] == ["always"], name

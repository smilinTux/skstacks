"""skmesh HA estate links (optional/skmesh/src/estate-link): heal, allowlist sync, watch.

Each script is driven with fake wg / systemctl / netbird / iptables / ssh / alert
commands on PATH, so the tests need no root, no WireGuard and no network.
See optional/skmesh/docs/ha-estate-links.md for the pattern.
"""
import json
import os
import stat
import subprocess
import time
from pathlib import Path

D = Path(__file__).resolve().parents[1] / "ansible" / "optional" / "skmesh" / "src" / "estate-link"
HEAL, SYNC, WATCH = D / "estate-link-heal", D / "estate-allow-sync", D / "estate-link-watch"


def _stubs(tmp_path, stubs):
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    for n, body in stubs.items():
        p = b / n
        p.write_text(body)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return b


def _calls(tmp_path):
    c = tmp_path / "calls"
    return c.read_text().splitlines() if c.exists() else []


# ---------------------------------------------------------------- heal

def heal(tmp_path, wg_body, runs=1, upnp=""):
    b = _stubs(tmp_path, {"wg": wg_body,
                          "systemctl": f'#!/bin/sh\necho "$@" >> {tmp_path}/calls\n',
                          "logger": "#!/bin/sh\nexit 0\n"})
    env = dict(os.environ, PATH=f"{b}:/usr/bin:/bin", STATE=str(tmp_path / "st"), UPNP_UNIT=upnp)
    for _ in range(runs):
        subprocess.run(["bash", str(HEAL)], env=env, check=True, capture_output=True)
    return _calls(tmp_path)


def hs(age):
    return f"#!/bin/sh\necho 'peerkey\t{int(time.time()) - age}'\n"


def test_heal_fresh_link_left_alone(tmp_path):
    assert heal(tmp_path, hs(60)) == []


def test_heal_stale_link_restarts_once_per_cooldown(tmp_path):
    assert heal(tmp_path, hs(900), runs=3) == ["restart wg-quick@wg-estate"]


def test_heal_listening_side_renews_port_mapping_first(tmp_path):
    assert heal(tmp_path, hs(900), upnp="estate-link-upnp.service") == [
        "start estate-link-upnp.service", "restart wg-quick@wg-estate"]


def test_heal_down_interface_restarts_at_once(tmp_path):
    assert heal(tmp_path, "#!/bin/sh\nexit 1\n", runs=3, upnp="estate-link-upnp.service") == [
        "restart wg-quick@wg-estate"]


def test_heal_timer_ticks_every_10s():
    t = (D / "estate-link-heal.timer").read_text()
    assert "OnUnitActiveSec=10s" in t


# ---------------------------------------------------------------- allowlist sync

def sync(tmp_path, peers, hosts, chain=(), status_rc=0, own=("gw-b1", "198.51.100.1")):
    st = tmp_path / "st"
    st.mkdir(exist_ok=True)
    (st / "status.json").write_text(json.dumps({
        "fqdn": f"{own[0]}.mesh.example.org", "netbirdIp": f"{own[1]}/16",
        "peers": {"details": [{"fqdn": f"{n}.mesh.example.org", "netbirdIp": f"{ip}/16"} for n, ip in peers]}}))
    (st / "chain").write_text("".join(f"-A ESTATE-ALLOW -d {ip}/32 -j ACCEPT\n" for ip in chain))
    (tmp_path / "hosts").write_text("\n".join(hosts) + "\n")
    b = _stubs(tmp_path, {
        "netbird": f"#!/bin/sh\n[ {status_rc} = 0 ] || exit {status_rc}\ncat {st}/status.json\n",
        "logger": "#!/bin/sh\nexit 0\n",
        "iptables": f"""#!/bin/bash
c={st}/chain; shift 2
case "$1" in
  -N) exit 1 ;;
  -S) echo "-N $2"; cat $c ;;
  -F) : > $c; echo flush >> {tmp_path}/calls ;;
  -A) echo "-A $2 -d $4 -j ACCEPT" >> $c ;;
esac
"""})
    env = dict(os.environ, PATH=f"{b}:/usr/bin:/bin", HOSTS=str(tmp_path / "hosts"), TMPDIR=str(tmp_path))
    r = subprocess.run(["bash", str(SYNC)], env=env, capture_output=True, text=True)
    ips = sorted(l.split()[3].split("/")[0] for l in (st / "chain").read_text().splitlines() if l)
    return r, ips, "flush" in _calls(tmp_path)


def test_sync_resolves_names_including_own_host(tmp_path):
    r, ips, _ = sync(tmp_path, [("app-1", "198.51.100.5"), ("phone", "198.51.100.9")], ["app-1", "gw-b1"])
    assert r.returncode == 0 and ips == ["198.51.100.1", "198.51.100.5"]


def test_sync_reenrolled_host_gets_its_new_ip(tmp_path):
    r, ips, flushed = sync(tmp_path, [("app-1", "198.51.100.7")], ["app-1"], chain=["198.51.100.5"])
    assert ips == ["198.51.100.7"] and flushed
    assert "added: 198.51.100.7" in r.stdout and "removed: 198.51.100.5" in r.stdout


def test_sync_no_change_no_flush(tmp_path):
    _, ips, flushed = sync(tmp_path, [("app-1", "198.51.100.5")], ["app-1"], chain=["198.51.100.5"])
    assert ips == ["198.51.100.5"] and not flushed


def test_sync_netbird_down_leaves_chain_alone(tmp_path):
    r, ips, flushed = sync(tmp_path, [], ["app-1"], chain=["198.51.100.5"], status_rc=1)
    assert r.returncode == 1 and ips == ["198.51.100.5"] and not flushed


def test_sync_nothing_resolves_leaves_chain_alone(tmp_path):
    r, ips, flushed = sync(tmp_path, [("other", "198.51.100.8")], ["app-1"], chain=["198.51.100.5"],
                           own=("gw-b2", "198.51.100.2"))
    assert r.returncode == 1 and ips == ["198.51.100.5"] and not flushed


# ---------------------------------------------------------------- watch

def watch(tmp_path, ages, runs=1):
    st = tmp_path / "ages"
    st.mkdir(exist_ok=True)
    for link, age in ages.items():
        (st / link).write_text("" if age is None else str(int(time.time()) - age))
    b = _stubs(tmp_path, {
        # fake ssh: target is user@gw-<label>; print the handshake for that label
        "ssh": f'#!/bin/bash\nfor a; do case "$a" in *@gw-*) l=${{a##*@gw-}};; esac; done\n'
               f'v=$(cat {st}/$l); [ -n "$v" ] && printf "peer\\t%s\\n" "$v"\n',
        "alert": f'#!/bin/sh\necho "$@" >> {tmp_path}/calls\n'})
    env = dict(os.environ, PATH=f"{b}:/usr/bin:/bin", STATE=str(tmp_path / "state"), ALERT="alert",
               GATEWAYS="A:ops@gw-A:wg-estate B:ops@gw-B:wg-estate")
    for _ in range(runs):
        r = subprocess.run(["bash", str(WATCH)], env=env, check=True, capture_output=True, text=True)
    return r.stdout, _calls(tmp_path)


def test_watch_healthy_links_no_alert(tmp_path):
    out, calls = watch(tmp_path, {"A": 30, "B": 90})
    assert "link A OK" in out and "link B OK" in out and calls == []


def test_watch_alerts_once_then_resolves(tmp_path):
    _, calls = watch(tmp_path, {"A": 30, "B": 900}, runs=3)
    assert len(calls) == 1 and "estate-link/B" in calls[0] and "-l warn" in calls[0]
    _, calls = watch(tmp_path, {"A": 30, "B": 20})
    assert len(calls) == 2 and "--resolve" in calls[1]


def test_watch_unreadable_gateway_is_not_an_alert(tmp_path):
    out, calls = watch(tmp_path, {"A": None, "B": 30})
    assert "link A: cannot read" in out and calls == []


# ---------------------------------------------------------------- hygiene

def test_scripts_parse_and_carry_no_site_data():
    for f in sorted(D.iterdir()):
        text = f.read_text()
        if text.startswith("#!/bin/bash"):
            subprocess.run(["bash", "-n", str(f)], check=True)
        elif text.startswith("#!/bin/sh"):
            subprocess.run(["sh", "-n", str(f)], check=True)
        # public framework: documentation ranges only, no real estate addresses
        for bad in ("10.250.", "10.251.", "10.255.255", "10.0.0.", "192.168."):
            assert bad not in text, f"{f.name} carries {bad}"

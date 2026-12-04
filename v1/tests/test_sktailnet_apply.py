"""sktailnet-apply (the converge script) against a stub `tailscale`.

The stub records every argv (one JSON line per call) and answers `status
--json` and `debug prefs` from a state file that `up`, `set` and `logout`
update, so a test asserts on the exact arguments the script passed and on
what a second run does. No real tailscale, no network.
"""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "ansible" / "optional" / "sktailnet"
SCRIPT = APP / "src" / "sktailnet" / "sktailnet-apply"
FAKE_KEY = "tskey-auth-test-token-not-real"

STUB = r'''#!{python}
import json, os, sys
here = os.path.dirname(os.path.abspath(sys.argv[0]))
with open(os.path.join(here, "calls.jsonl"), "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\n")
UP_FLAGS = {{"reset", "timeout", "login-server", "accept-dns", "accept-routes", "ssh", "hostname",
            "advertise-tags", "auth-key", "snat-subnet-routes"}}
# the real `tailscale set` flags this role could meaningfully use: no advertise-tags (an `up` flag)
SET_FLAGS = {{"accept-dns", "accept-routes", "ssh", "hostname", "advertise-routes", "advertise-exit-node",
             "exit-node", "operator", "shields-up", "auto-update", "update-check", "webclient",
             "snat-subnet-routes", "stateful-filtering", "report-posture", "nickname"}}
ALLOWED = {{"status": ({{"json"}}, 0), "up": (UP_FLAGS, 0), "set": (SET_FLAGS, 0), "logout": (set(), 0)}}

def strict():
    """exit 2 on any flag or positional the real subcommand does not take"""
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    rest = sys.argv[2:]
    if cmd == "debug":
        if rest != ["prefs"]:
            sys.stderr.write("tailscale debug: unsupported " + repr(rest) + "\n"); sys.exit(2)
        return
    if cmd not in ALLOWED:
        sys.stderr.write("tailscale: unknown command " + cmd + "\n"); sys.exit(2)
    flags = ALLOWED[cmd][0]
    for a in rest:
        name = a[2:].split("=", 1)[0] if a.startswith("--") else None
        if name not in flags:
            sys.stderr.write("flag provided but not defined: " + a + "\n"); sys.exit(2)

strict()
st_path = os.path.join(here, "state.json")
st = json.load(open(st_path))
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
args = sys.argv[2:]

def flag(name):
    for a in args:
        if a.startswith("--" + name + "="):
            return a.split("=", 1)[1]
    return None

def save():
    json.dump(st, open(st_path, "w"))

if cmd == "status":
    out = {{"BackendState": st["backend"], "Self": st.get("node", {{}})}}
    if st.get("auth_url"):
        out["AuthURL"] = st["auth_url"]
    print(json.dumps(out))
elif cmd == "debug":
    print(json.dumps(st["prefs"]))
elif cmd == "up":
    p = st["prefs"]
    if "--reset" in args:
        p["NoSNAT"] = False  # like the real --reset: every pref not named goes back to its default
    if flag("snat-subnet-routes") is not None:
        p["NoSNAT"] = flag("snat-subnet-routes") == "false"
    if flag("login-server"):
        p["ControlURL"] = flag("login-server")
    for k, name in (("CorpDNS", "accept-dns"), ("RouteAll", "accept-routes"), ("RunSSH", "ssh")):
        if flag(name) is not None:
            p[k] = flag(name) == "true"
    if flag("hostname"):
        p["Hostname"] = flag("hostname")
    p["AdvertiseTags"] = [t for t in (flag("advertise-tags") or "").split(",") if t]
    keyarg = flag("auth-key")
    if st.get("up_fails"):
        sys.stderr.write("up failed, the key was " + open(keyarg[5:]).read().strip() + "\n")
        sys.exit(1)
    if keyarg:
        assert keyarg.startswith("file:"), keyarg
        st["backend"] = "Running"
        st["node"] = {{"TailscaleIPs": ["198.51.100.7", "2001:db8:100::7"], "DNSName": "web-01.tailnet.example.test."}}
    elif st.get("login_url_after_up"):
        st["backend"] = "NeedsLogin"
        st["auth_url"] = st["login_url_after_up"]
    save()
elif cmd == "set":
    p = st["prefs"]
    if flag("snat-subnet-routes") is not None:
        p["NoSNAT"] = flag("snat-subnet-routes") == "false"
    for k, name in (("CorpDNS", "accept-dns"), ("RouteAll", "accept-routes"), ("RunSSH", "ssh")):
        if flag(name) is not None:
            p[k] = flag(name) == "true"
    if flag("hostname"):
        p["Hostname"] = flag("hostname")
    p["AdvertiseTags"] = [t for t in (flag("advertise-tags") or "").split(",") if t]
    save()
elif cmd == "logout":
    if st.get("logout_fails"):
        sys.stderr.write("logout failed\n")
        sys.exit(1)
    st["backend"] = "NeedsLogin"
    st["node"] = {{}}
    save()
'''

DEFAULT_CONTROL = "https://controlplane.tailscale.com"


class Host:
    def __init__(self, root: Path, **cfg):
        self.root = root
        (root / "bin").mkdir()
        self.stub = root / "bin" / "tailscale"
        self.stub.write_text(STUB.format(python=sys.executable))
        self.stub.chmod(self.stub.stat().st_mode | stat.S_IXUSR)
        self.state = root / "bin" / "state.json"
        self.set_state(backend="NeedsLogin", prefs={"ControlURL": DEFAULT_CONTROL})
        self.key_file = root / "authkey"
        self.facts = root / "state" / "facts.json"
        self.cfg_path = root / "config.json"
        self.cfg = {
            "login_mode": "authkey", "login_server": "", "hostname": "web-01",
            "accept_dns": False, "accept_routes": False, "advertise_tags": [], "ssh": False,
            "snat_subnet_routes": False, "relogin": False, "auth_key_file": str(self.key_file), "facts_path": str(self.facts),
            "tailscale_bin": str(self.stub), "settle_seconds": 0,
        }
        self.cfg.update(cfg)
        self.write_cfg()

    def write_cfg(self):
        self.cfg_path.write_text(json.dumps(self.cfg))

    def set_state(self, **kw):
        cur = json.loads(self.state.read_text()) if self.state.exists() else {}
        cur.update(kw)
        self.state.write_text(json.dumps(cur))

    def put_key(self):
        self.key_file.write_text(FAKE_KEY + "\n")
        self.key_file.chmod(0o600)

    def run(self, command: str):
        res = subprocess.run([sys.executable, str(SCRIPT), "--config", str(self.cfg_path), command],
                             capture_output=True, text=True, timeout=60)
        return res

    def calls(self):
        path = self.root / "bin" / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def verbs(self):
        return [c[0] for c in self.calls() if c[0] in ("up", "set", "logout")]


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


def test_authkey_login_passes_the_key_as_a_file_only(host):
    host.put_key()
    res = host.run("apply")
    assert res.returncode == 0, res.stderr
    ups = [c for c in host.calls() if c[0] == "up"]
    assert len(ups) == 1
    assert "--auth-key=file:" + str(host.key_file) in ups[0]
    assert "--hostname=web-01" in ups[0]
    assert "--accept-dns=false" in ups[0]
    assert "--reset" in ups[0]
    # the key value is on no command line, in no output, and the file is gone
    assert FAKE_KEY not in json.dumps(host.calls())
    assert FAKE_KEY not in res.stdout + res.stderr
    assert not host.key_file.exists()


def test_login_server_flag_only_when_set(host):
    host.put_key()
    host.run("apply")
    up = [c for c in host.calls() if c[0] == "up"][0]
    assert not any(a.startswith("--login-server") for a in up)
    assert not any(a.startswith("--advertise-tags") for a in up)


def test_login_server_flag_rendered_when_set(tmp_path):
    h = Host(tmp_path, login_server="https://headscale.example.test")
    h.put_key()
    assert h.run("apply").returncode == 0
    up = [c for c in h.calls() if c[0] == "up"][0]
    assert "--login-server=https://headscale.example.test" in up
    assert json.loads(h.facts.read_text())["login_server"] == "https://headscale.example.test"


def test_facts_file_shape_and_mode(host):
    host.put_key()
    host.run("apply")
    facts = json.loads(host.facts.read_text())
    assert facts == {
        "backend_state": "Running",
        "ipv4": "198.51.100.7",
        "ipv6": "2001:db8:100::7",
        "dns_name": "web-01.tailnet.example.test",
        "login_server": DEFAULT_CONTROL,
    }
    assert stat.S_IMODE(host.facts.stat().st_mode) == 0o644


def test_second_run_is_a_no_op(host):
    host.put_key()
    host.run("apply")
    before = host.facts.read_text()
    host.state.write_text(host.state.read_text())  # keep state; clear the call log
    (host.root / "bin" / "calls.jsonl").unlink()
    res = host.run("apply")
    assert res.returncode == 0
    assert host.verbs() == []
    assert json.loads(res.stdout) == {"changed": False, "actions": []}
    assert host.facts.read_text() == before


def test_running_node_never_reruns_up_and_a_stray_key_file_is_removed(host):
    host.put_key()
    host.run("apply")
    host.put_key()
    (host.root / "bin" / "calls.jsonl").unlink()
    host.run("apply")
    assert "up" not in host.verbs()
    assert not host.key_file.exists()


def test_changed_settings_use_set_not_up(host):
    host.put_key()
    host.run("apply")
    host.cfg.update(accept_dns=True, ssh=True)
    host.write_cfg()
    (host.root / "bin" / "calls.jsonl").unlink()
    res = host.run("apply")
    assert res.returncode == 0
    assert host.verbs() == ["set"]
    setc = [c for c in host.calls() if c[0] == "set"][0]
    assert "--accept-dns=true" in setc and "--ssh=true" in setc and not any("advertise-tags" in a for a in setc)
    assert json.loads(res.stdout)["changed"] is True
    # and then it settles
    (host.root / "bin" / "calls.jsonl").unlink()
    host.run("apply")
    assert host.verbs() == []


def test_hostname_change_uses_set(host):
    host.put_key()
    host.run("apply")
    host.cfg["hostname"] = "web-02"
    host.write_cfg()
    (host.root / "bin" / "calls.jsonl").unlink()
    host.run("apply")
    assert host.verbs() == ["set"]


def test_authkey_mode_without_a_key_file_fails_cleanly(host):
    res = host.run("apply")
    assert res.returncode == 1
    assert "SKTAILNET_ERROR" in res.stderr and "auth key" in res.stderr
    assert "up" not in host.verbs()


def test_failed_up_scrubs_the_key_and_still_removes_the_file(host):
    host.put_key()
    host.set_state(up_fails=True)
    res = host.run("apply")
    assert res.returncode == 1
    assert FAKE_KEY not in res.stdout + res.stderr
    assert "[redacted]" in res.stderr
    assert not host.key_file.exists()


def test_url_mode_fails_with_the_exact_line(tmp_path):
    h = Host(tmp_path, login_mode="url")
    h.set_state(login_url_after_up="https://login.example.test/a/abc123")
    res = h.run("apply")
    assert res.returncode == 75
    assert res.stdout == "SKTAILNET_NEEDS_LOGIN url=https://login.example.test/a/abc123\n"
    up = [c for c in h.calls() if c[0] == "up"][0]
    assert not any(a.startswith("--auth-key") for a in up)
    assert json.loads(h.facts.read_text())["backend_state"] == "NeedsLogin"


def test_url_mode_without_a_url_is_a_failure_not_a_login_line(tmp_path):
    h = Host(tmp_path, login_mode="url")
    res = h.run("apply")
    assert res.returncode == 1
    assert "SKTAILNET_NEEDS_LOGIN" not in res.stdout


def test_url_mode_after_the_human_signed_in_applies_settings(tmp_path):
    h = Host(tmp_path, login_mode="url")
    h.set_state(backend="Running", node={"TailscaleIPs": ["198.51.100.9"], "DNSName": "web-01.t.example.test."},
                prefs={"ControlURL": DEFAULT_CONTROL, "Hostname": "web-01", "NoSNAT": True})
    res = h.run("apply")
    assert res.returncode == 0
    assert h.verbs() == []
    assert json.loads(h.facts.read_text())["ipv4"] == "198.51.100.9"
    assert json.loads(h.facts.read_text())["ipv6"] == ""


def test_state_command(host):
    assert host.run("state").stdout.strip() == "login-needed"
    host.put_key()
    host.run("apply")
    assert host.run("state").stdout.strip() == "running"


def test_login_server_change_is_refused_without_relogin(tmp_path):
    h = Host(tmp_path, login_server="https://headscale.example.test")
    h.set_state(backend="Running", node={"TailscaleIPs": ["198.51.100.9"]},
                prefs={"ControlURL": DEFAULT_CONTROL, "Hostname": "web-01"})
    res = h.run("apply")
    assert res.returncode == 1 and "sktailnet_relogin" in res.stderr
    assert h.verbs() == []
    assert h.run("state").stdout.strip() == "running"


def test_login_server_change_with_relogin_logs_out_and_in(tmp_path):
    h = Host(tmp_path, login_server="https://headscale.example.test", relogin=True)
    h.set_state(backend="Running", node={"TailscaleIPs": ["198.51.100.9"]},
                prefs={"ControlURL": DEFAULT_CONTROL, "Hostname": "web-01"})
    assert h.run("state").stdout.strip() == "login-needed"
    h.put_key()
    res = h.run("apply")
    assert res.returncode == 0, res.stderr
    assert h.verbs() == ["logout", "up"]
    assert json.loads(h.facts.read_text())["login_server"] == "https://headscale.example.test"


def test_remove_logs_out_and_drops_facts(host):
    host.put_key()
    host.run("apply")
    res = host.run("remove")
    assert res.returncode == 0
    assert "logout" in host.verbs()
    assert not host.facts.exists()


def test_missing_config_is_a_clean_failure(tmp_path):
    res = subprocess.run([sys.executable, str(SCRIPT), "--config", str(tmp_path / "nope.json"), "state"],
                         capture_output=True, text=True)
    assert res.returncode == 1 and "SKTAILNET_ERROR" in res.stderr


@pytest.mark.parametrize("osid,ver,arch,ok", [
    ("ubuntu", "24.04", "x86_64", True),
    ("debian", "13", "aarch64", True),
    ("debian", "12", "x86_64", False),
    ("ubuntu", "22.04", "x86_64", False),
    ("ubuntu", "24.04", "armv7l", False),
    ("fedora", "40", "x86_64", False),
])
def test_check_os(tmp_path, osid, ver, arch, ok):
    h = Host(tmp_path)
    rel = tmp_path / "os-release"
    rel.write_text('ID=%s\nVERSION_ID="%s"\n' % (osid, ver))
    h.cfg.update(os_release=str(rel), arch=arch)
    h.write_cfg()
    assert (h.run("check-os").returncode == 0) is ok


def test_stub_is_strict_about_flags(host):
    res = subprocess.run([str(host.stub), "set", "--advertise-tags=tag:x"], capture_output=True, text=True)
    assert res.returncode == 2 and "not defined" in res.stderr


def test_set_never_carries_advertise_tags(tmp_path):
    h = Host(tmp_path, advertise_tags=["tag:estate"])
    h.put_key()
    assert h.run("apply").returncode == 0
    h.cfg["accept_dns"] = True
    h.write_cfg()
    (h.root / "bin" / "calls.jsonl").unlink()
    res = h.run("apply")
    assert res.returncode == 0, res.stderr
    setc = [c for c in h.calls() if c[0] == "set"][0]
    assert not any("advertise-tags" in a for a in setc)


def test_tags_change_without_relogin_fails_clearly(tmp_path):
    h = Host(tmp_path)
    h.put_key()
    h.run("apply")
    h.cfg["advertise_tags"] = ["tag:estate"]
    h.write_cfg()
    (h.root / "bin" / "calls.jsonl").unlink()
    res = h.run("apply")
    assert res.returncode == 1 and "sktailnet_relogin" in res.stderr and "wanted ['tag:estate'], current []" in res.stderr
    assert h.verbs() == []
    assert h.run("state").stdout.strip() == "running"


def test_tags_change_with_relogin_logs_in_again_with_the_tags(tmp_path):
    h = Host(tmp_path, relogin=True)
    h.put_key()
    h.run("apply")
    h.cfg["advertise_tags"] = ["tag:estate"]
    h.write_cfg()
    assert h.run("state").stdout.strip() == "login-needed"
    h.put_key()
    (h.root / "bin" / "calls.jsonl").unlink()
    res = h.run("apply")
    assert res.returncode == 0, res.stderr
    assert h.verbs() == ["logout", "up"]
    up = [c for c in h.calls() if c[0] == "up"][0]
    assert "--advertise-tags=tag:estate" in up


def test_key_file_is_removed_when_logout_fails(tmp_path):
    h = Host(tmp_path, login_server="https://headscale.example.test", relogin=True)
    h.set_state(backend="Running", node={"TailscaleIPs": ["198.51.100.9"]}, logout_fails=True,
                prefs={"ControlURL": DEFAULT_CONTROL, "Hostname": "web-01"})
    h.put_key()
    res = h.run("apply")
    assert res.returncode == 1
    assert not h.key_file.exists()
    assert FAKE_KEY not in res.stdout + res.stderr


def test_key_file_is_removed_when_the_daemon_is_unreachable(tmp_path):
    h = Host(tmp_path)
    h.cfg["tailscale_bin"] = str(tmp_path / "missing-tailscale")
    h.write_cfg()
    h.put_key()
    res = h.run("apply")
    assert res.returncode == 1
    assert not h.key_file.exists()


def test_remove_twice_is_idempotent(host):
    host.put_key()
    host.run("apply")
    first = host.run("remove")
    assert json.loads(first.stdout)["changed"] is True
    (host.root / "bin" / "calls.jsonl").unlink()
    second = host.run("remove")
    assert second.returncode == 0
    assert json.loads(second.stdout) == {"changed": False}
    assert host.verbs() == []


def test_the_two_vendor_control_names_are_the_same_server(host):
    host.set_state(backend="Running", node={"TailscaleIPs": ["198.51.100.9"]},
                   prefs={"ControlURL": "https://login.tailscale.com", "Hostname": "web-01", "NoSNAT": True})
    res = host.run("apply")
    assert res.returncode == 0, res.stderr
    assert host.verbs() == []


def test_url_mode_reuses_a_pending_login_url(tmp_path):
    h = Host(tmp_path, login_mode="url")
    h.set_state(backend="NeedsLogin", auth_url="https://login.example.test/a/pending")
    res = h.run("apply")
    assert res.returncode == 75
    assert res.stdout == "SKTAILNET_NEEDS_LOGIN url=https://login.example.test/a/pending\n"
    assert h.verbs() == []


def test_check_os_works_before_any_config_exists(tmp_path):
    res = subprocess.run([sys.executable, str(SCRIPT), "--config", str(tmp_path / "none.json"), "check-os"],
                         capture_output=True, text=True)
    # the real /etc/os-release decides: either answer is fine, a config error is not
    assert "cannot read" not in res.stderr


def test_relogin_is_refused_in_url_mode(tmp_path):
    h = Host(tmp_path, login_mode="url", relogin=True, login_server="https://headscale.example.test")
    h.set_state(backend="Running", node={"TailscaleIPs": ["198.51.100.9"]},
                prefs={"ControlURL": DEFAULT_CONTROL, "Hostname": "web-01"})
    res = h.run("apply")
    assert res.returncode == 1 and "url mode" in res.stderr
    assert h.verbs() == []


# -- subnet SNAT (tailscale's default masquerades tailnet traffic, hiding the peer's address) --

SNAT_FLAG = "--snat-subnet-routes=false"


def ups(h):
    return [c for c in h.calls() if c[0] == "up"]


def test_up_passes_no_snat_by_default_and_the_pref_sticks(host):
    host.put_key()
    assert host.run("apply").returncode == 0
    assert SNAT_FLAG in ups(host)[0]
    assert json.loads(host.state.read_text())["prefs"]["NoSNAT"] is True


def test_snat_on_is_passed_explicitly_when_asked_for(tmp_path):
    h = Host(tmp_path, snat_subnet_routes=True)
    h.put_key()
    assert h.run("apply").returncode == 0
    assert "--snat-subnet-routes=true" in ups(h)[0]
    assert json.loads(h.state.read_text())["prefs"]["NoSNAT"] is False
    (h.root / "bin" / "calls.jsonl").unlink()
    assert h.run("apply").returncode == 0 and h.verbs() == []  # settled, SNAT on is not drift


def test_a_missing_config_key_means_no_snat(tmp_path):
    h = Host(tmp_path)
    del h.cfg["snat_subnet_routes"]
    h.write_cfg()
    h.put_key()
    assert h.run("apply").returncode == 0
    assert SNAT_FLAG in ups(h)[0]


def test_running_node_with_snat_on_is_fixed_with_set_and_reports_changed(host):
    host.put_key()
    host.run("apply")
    host.set_state(prefs={**json.loads(host.state.read_text())["prefs"], "NoSNAT": False})
    (host.root / "bin" / "calls.jsonl").unlink()
    res = host.run("apply")
    assert res.returncode == 0
    assert host.verbs() == ["set"]
    assert SNAT_FLAG in [c for c in host.calls() if c[0] == "set"][0]
    assert json.loads(res.stdout) == {"changed": True, "actions": ["set"]}
    assert json.loads(host.state.read_text())["prefs"]["NoSNAT"] is True
    (host.root / "bin" / "calls.jsonl").unlink()
    res = host.run("apply")
    assert host.verbs() == [] and json.loads(res.stdout)["changed"] is False


def test_a_node_with_no_noSNAT_pref_at_all_counts_as_snat_on(tmp_path):
    h = Host(tmp_path)
    h.set_state(backend="Running", node={"TailscaleIPs": ["198.51.100.9"]},
                prefs={"ControlURL": DEFAULT_CONTROL, "Hostname": "web-01"})
    assert h.run("apply").returncode == 0
    assert h.verbs() == ["set"]


def test_the_reset_path_cannot_drop_the_setting(tmp_path):
    """A node that is not Running gets `up --reset`, which defaults every pref it does not name."""
    h = Host(tmp_path)
    h.set_state(backend="NeedsLogin", prefs={"ControlURL": DEFAULT_CONTROL, "NoSNAT": True})
    h.put_key()
    assert h.run("apply").returncode == 0
    (up,) = ups(h)
    assert "--reset" in up and SNAT_FLAG in up
    assert json.loads(h.state.read_text())["prefs"]["NoSNAT"] is True


def test_url_mode_up_carries_the_flag_too(tmp_path):
    h = Host(tmp_path, login_mode="url")
    h.set_state(login_url_after_up="https://login.example.test/a/abc123")
    assert h.run("apply").returncode == 75
    assert all(SNAT_FLAG in c for c in ups(h)) and ups(h)


def test_relogin_up_carries_the_flag_too(tmp_path):
    h = Host(tmp_path, login_server="https://headscale.example.test", relogin=True)
    h.set_state(backend="Running", node={"TailscaleIPs": ["198.51.100.9"]},
                prefs={"ControlURL": DEFAULT_CONTROL, "Hostname": "web-01", "NoSNAT": True})
    h.put_key()
    assert h.run("apply").returncode == 0
    assert ups(h) and all("--reset" in c and SNAT_FLAG in c for c in ups(h))
    assert json.loads(h.state.read_text())["prefs"]["NoSNAT"] is True


def test_tailscale_up_is_built_in_exactly_one_place_from_the_shared_flags():
    """Guards the stub tests above: a second `up` invocation would be a path the tests did not walk."""
    src = SCRIPT.read_text()
    assert src.count('["up"') == 1
    assert 'self.setting_flags()' in src.split('def up(')[1].split("def set_flags")[0]
    assert '"snat-subnet-routes"' in src.split("def setting_flags")[1].split("def tags_drift")[0]

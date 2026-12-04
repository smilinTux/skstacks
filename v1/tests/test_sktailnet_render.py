"""sktailnet's deploy rendered through REAL Ansible (the render gate's
rewriter, render/render_playbooks.py) with a given vault, plus static checks
of the playbook: what lands on a node, what the asserts refuse, and that the
auth key never reaches a command line, a rendered file or a log."""
import json
import shutil
import sys
from pathlib import Path

import jinja2
import pytest
import yaml

ROLE = Path(__file__).resolve().parent.parent / "ansible" / "optional" / "sktailnet"
ANSIBLE = ROLE.parent.parent
FAKE_KEY = "test-token-not-real"

sys.path.insert(0, str(Path(__file__).resolve().parent / "render"))
import render_playbooks as rp  # noqa: E402

needs_ansible = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")


def render(tmp: Path, vault: dict, env: str = "prod") -> tuple[dict, Path, str]:
    work = tmp / "work"
    if not (work / "ansible").exists():
        shutil.copytree(rp.ANSIBLE, work / "ansible")
        for task_file in (work / "ansible").glob("**/tasks/*.yml"):
            if task_file.name != "select_vault_file.yml":
                rp.rewrite_task_file(task_file)
    vars_dir = tmp / "vars"
    vars_dir.mkdir(exist_ok=True)
    (vars_dir / "sktailnet.example.yml").write_text(yaml.safe_dump({"sktailnet": vault}))
    run_dir = work / f"sktailnet-{env}-base"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    saved = rp.VARS
    rp.VARS = vars_dir
    try:
        pb = work / "ansible" / "optional" / "sktailnet" / f"deploy_sktailnet-{env}.yml"
        res = rp.run_one(work, "optional", "sktailnet", env, pb, "base")
    finally:
        rp.VARS = saved
    log = (run_dir / "ansible.log").read_text() if (run_dir / "ansible.log").exists() else ""
    return res, run_dir / "out", log


def all_text(out: Path) -> str:
    return "\n".join(p.read_text() for p in out.rglob("*") if p.is_file())


def playbook(env="prod"):
    return yaml.safe_load((ROLE / f"deploy_sktailnet-{env}.yml").read_text())


def _flat(items):
    for t in items:
        if "block" in t:
            yield t
            for part in ("block", "rescue", "always"):
                yield from _flat(t.get(part) or [])
        else:
            yield t


def tasks(env="prod"):
    """pre_tasks then tasks, blocks flattened in block, rescue, always order"""
    play = [p for p in playbook(env) if "tasks" in p][0]
    return list(_flat((play.get("pre_tasks") or []) + play["tasks"]))


def task_named(prefix: str, env="prod") -> dict:
    return next(t for t in tasks(env) if t.get("name", "").startswith(prefix))


# -- rendered through real Ansible ------------------------------------------

@needs_ansible
def test_authkey_render_has_no_secret_and_no_login_server(tmp_path):
    res, out, log = render(tmp_path, {"AUTH_KEY": FAKE_KEY})
    cfg = json.loads((out / "etc/sktailnet/config.json").read_text())
    assert cfg["login_mode"] == "authkey"
    assert cfg["login_server"] == ""
    assert cfg["accept_dns"] is False and cfg["accept_routes"] is False and cfg["ssh"] is False
    assert cfg["advertise_tags"] == [] and cfg["relogin"] is False
    assert cfg["snat_subnet_routes"] is False  # no masquerade by default, so a tailnet peer keeps its address
    assert cfg["auth_key_file"] == "/etc/sktailnet/authkey"
    assert cfg["hostname"]
    assert FAKE_KEY not in all_text(out)
    assert FAKE_KEY not in log


@needs_ansible
def test_set_render_carries_every_knob(tmp_path):
    res, out, log = render(tmp_path, {
        "LOGIN_MODE": "url", "LOGIN_SERVER": "https://headscale.example.test", "HOSTNAME": "web-01",
        "ACCEPT_DNS": True, "ACCEPT_ROUTES": True, "ADVERTISE_TAGS": ["tag:estate"], "SSH": True,
        "SNAT_SUBNET_ROUTES": True})
    cfg = json.loads((out / "etc/sktailnet/config.json").read_text())
    assert cfg["login_mode"] == "url"
    assert cfg["login_server"] == "https://headscale.example.test"
    assert cfg["hostname"] == "web-01"
    assert cfg["accept_dns"] is True and cfg["ssh"] is True and cfg["relogin"] is False
    assert cfg["advertise_tags"] == ["tag:estate"]
    assert cfg["snat_subnet_routes"] is True


@needs_ansible
def test_url_mode_needs_no_auth_key(tmp_path):
    res, out, log = render(tmp_path, {"LOGIN_MODE": "url"})
    assert (out / "etc/sktailnet/config.json").exists(), log[-2000:]


@needs_ansible
def test_apt_source_is_signed_by_the_vendor_key_only(tmp_path):
    res, out, log = render(tmp_path, {"AUTH_KEY": FAKE_KEY})
    line = (out / "etc/apt/sources.list.d/tailscale.list").read_text().strip()
    assert line.startswith("deb [signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg] "
                           "https://pkgs.tailscale.com/stable/")
    assert line.endswith(" main") and "trusted=yes" not in line


@needs_ansible
@pytest.mark.parametrize("vault,why", [
    ({"AUTH_KEY": FAKE_KEY, "VERSION": ""}, "empty version"),
    ({"AUTH_KEY": FAKE_KEY, "VERSION": "latest"}, "floating version"),
    ({"AUTH_KEY": FAKE_KEY, "VERSION": "1.104"}, "no patch level"),
    ({"AUTH_KEY": FAKE_KEY, "LOGIN_MODE": "magic"}, "unknown mode"),
    ({"AUTH_KEY": FAKE_KEY, "STATE": "maybe"}, "unknown state"),
    ({"AUTH_KEY": FAKE_KEY, "LOGIN_SERVER": "headscale.example.test"}, "server without a scheme"),
    ({"AUTH_KEY": FAKE_KEY, "APT_REPO": "http://pkgs.example.test/stable"}, "plain http apt source"),
    ({"AUTH_KEY": FAKE_KEY, "HOSTNAME": "web 01"}, "bad hostname"),
    ({"AUTH_KEY": FAKE_KEY, "ADVERTISE_TAGS": ["estate"]}, "tag without the tag: prefix"),
    ({"AUTH_KEY": FAKE_KEY, "ADVERTISE_TAGS": "tag:estate"}, "tags as a string"),
    ({"AUTH_KEY": FAKE_KEY, "SSH": "yes please"}, "ssh not a bool"),
    ({"AUTH_KEY": FAKE_KEY, "SNAT_SUBNET_ROUTES": "no thanks"}, "snat not a bool"),
])
def test_invalid_settings_are_refused(tmp_path, vault, why):
    res, out, log = render(tmp_path, vault)
    assert not (out / "etc/sktailnet/config.json").exists(), why
    assert "invalid sktailnet setting" in log, why


@needs_ansible
@pytest.mark.parametrize("key", ["", "two words", "line\nbreak"])
def test_authkey_mode_refuses_a_missing_or_malformed_key_without_logging_it(tmp_path, key):
    res, out, log = render(tmp_path, {"AUTH_KEY": key})
    assert not (out / "etc/sktailnet/config.json").exists()
    assert "AUTH_KEY" in log or "censored" in log
    # the value itself is never echoed (no_log hides the failed assert)
    assert not key or key not in log


@needs_ansible
def test_authkey_mode_without_any_key_is_refused(tmp_path):
    res, out, log = render(tmp_path, {})
    assert not (out / "etc/sktailnet/config.json").exists()


@needs_ansible
def test_absent_state_renders_without_a_key(tmp_path):
    res, out, log = render(tmp_path, {"STATE": "absent"})
    assert "FAILED" not in log and "fatal" not in log, log[-2000:]
    # absent writes nothing: no config, no apt source, no script
    assert not (out / "etc/sktailnet/config.json").exists()
    assert not (out / "etc/apt/sources.list.d/tailscale.list").exists()


# -- static checks of the playbook --------------------------------------------

def test_triad_differs_only_in_env():
    prod = (ROLE / "deploy_sktailnet-prod.yml").read_text()
    for env in ("dev", "staging"):
        assert (ROLE / f"deploy_sktailnet-{env}.yml").read_text() == prod.replace("env: prod", f"env: {env}")


def test_every_node_marker_with_a_reason():
    text = (ROLE / "deploy_sktailnet-prod.yml").read_text()
    line = next(l for l in text.splitlines() if "# skstacks: every-node" in l)
    assert len(line.split("every-node", 1)[1].strip(" -")) >= 10


def test_package_is_pinned_to_the_knob_and_held():
    install = task_named("Install the pinned Tailscale")
    assert install["apt"]["name"] == "tailscale={{ skt.VERSION }}"
    assert "latest" not in json.dumps(install["apt"])
    hold = task_named("Hold the package")
    assert hold["dpkg_selections"] == {"name": "tailscale", "selection": "hold"}
    names = [t["name"] for t in tasks()]
    assert names.index(install["name"]) < names.index(hold["name"])
    # no other task installs tailscale unpinned
    for t in tasks():
        if "apt" in t and t["name"] != install["name"]:
            assert "tailscale" not in json.dumps(t["apt"]).replace("tailscale-archive", "") or t["apt"].get("state") == "absent"


def test_default_version_is_a_concrete_release():
    defaults = yaml.safe_load((ROLE / "vars" / "defaults.yml").read_text())["sktailnet_defaults"]
    assert defaults["VERSION"] == "1.104.7"
    assert defaults["APT_REPO"] == "https://pkgs.tailscale.com/stable"
    assert defaults["LOGIN_MODE"] == "authkey" and defaults["ACCEPT_DNS"] is False
    assert defaults["LOGIN_SERVER"] == "" and defaults["SSH"] is False and defaults["STATE"] == "present"
    assert defaults["SNAT_SUBNET_ROUTES"] is False


def test_the_snat_knob_is_documented_in_the_readme():
    assert "`SNAT_SUBNET_ROUTES` | `false`" in (ROLE / "README.md").read_text()


def test_nothing_outside_sktailnet_knows_the_snat_setting():
    """Existing estates keep Tailscale's default: no other role, template or playbook names the flag."""
    needles = ("snat-subnet-routes", "SNAT_SUBNET_ROUTES", "NoSNAT")
    repo = ANSIBLE.parent.parent
    hits = []
    for base in (ANSIBLE, repo / "templates"):
        for p in base.rglob("*"):
            if p.is_file() and ROLE not in p.parents and p.suffix in (".yml", ".yaml", ".j2", ".py", ".md", ".json", ""):
                try:
                    text = p.read_text()
                except (UnicodeDecodeError, OSError):
                    continue
                if any(n in text for n in needles):
                    hits.append(str(p.relative_to(repo)))
    assert hits == []


def test_auth_key_is_only_ever_written_to_a_root_file_under_no_log():
    play_text = (ROLE / "deploy_sktailnet-prod.yml").read_text()
    carriers = [t for t in tasks() if "block" not in t and "AUTH_KEY" in json.dumps(t)]
    assert carriers, "something must handle the key"
    for t in carriers:
        assert t.get("no_log") is True, t["name"]
    key_task = task_named("Write the auth key")
    assert key_task["copy"]["dest"] == "{{ skt_keyfile }}" and key_task["copy"]["mode"] == "0600"
    assert key_task["copy"]["owner"] == "root"
    assert "login-needed" in json.dumps(key_task["when"])
    # never on a command line or in an environment
    for t in tasks():
        for module in ("command", "shell"):
            if module in t:
                assert "AUTH_KEY" not in json.dumps(t[module]) and "keyfile" not in json.dumps(t[module])
        assert "environment" not in t
    assert "AUTH_KEY" not in (ROLE / "src" / "config" / "sktailnet" / "config.json.j2").read_text()
    # a leftover key file is removed after the converge
    names = [t.get("name") for t in tasks()]
    assert names.index("Make sure no auth key file is left behind") > names.index("Converge the login and the settings")
    assert "skt_keyfile" in play_text


def test_the_merged_settings_fact_hides_the_key():
    assert task_named("Merge the instance vault")["no_log"] is True


def test_url_mode_failure_line_is_exact():
    fail = task_named("Stop here until a human signs in")
    assert fail["fail"]["msg"].count("SKTAILNET_NEEDS_LOGIN url=") == 1
    apply = task_named("Converge the login and the settings")
    assert apply["failed_when"] == "skt_apply.rc not in [0, 75]"
    assert "75" in str(fail["when"])


def test_converge_runs_only_after_the_state_probe_and_the_package():
    names = [t.get("name") for t in tasks()]
    assert names.index("Install the pinned Tailscale") < names.index("Enable and start the Tailscale daemon")
    assert names.index("Read the login state (changes nothing)") < names.index(
        "Write the auth key for the login (root only, removed by the converge script)")
    check = next(n for n in names if n and n.startswith("Refuse an unsupported OS"))
    for later in ("Create the config and state directories", "Render the config (no secret in it)",
                  "Fetch the Tailscale package signing key (every run, so a rotation is seen)",
                  "Install the pinned Tailscale"):
        assert names.index(check) < names.index(later)


def test_play_never_touches_shared_storage_or_the_swarm():
    body = (ROLE / "deploy_sktailnet-prod.yml").read_text()
    code = "\n".join(l for l in body.splitlines() if not l.lstrip().startswith("#"))
    assert "/var/data" not in code and "docker" not in code


@pytest.mark.parametrize("distro,release", [("Ubuntu", "noble"), ("Debian", "trixie")])
def test_apt_source_template_for_each_supported_distro(distro, release):
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["regex_replace"] = lambda s, pat, rep: __import__("re").sub(pat, rep, s)
    text = env.from_string((ROLE / "src/config/sktailnet/tailscale.list.j2").read_text()).render(
        skt={"APT_REPO": "https://pkgs.tailscale.com/stable/"},
        ansible_facts={"distribution": distro, "distribution_release": release})
    assert text.strip() == ("deb [signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg] "
                            "https://pkgs.tailscale.com/stable/%s %s main" % (distro.lower(), release))


def test_no_existing_role_references_sktailnet():
    """Rule 8: the new role changes nothing an existing estate renders."""
    hits = []
    for p in ANSIBLE.rglob("*"):
        if p.is_file() and ROLE not in p.parents and p.suffix in (".yml", ".j2", ".sh", ".py", ".json"):
            try:
                if "sktailnet" in p.read_text():
                    hits.append(str(p.relative_to(ANSIBLE)))
            except UnicodeDecodeError:
                pass
    assert hits == []


def test_key_file_cleanup_runs_in_an_always_section():
    play = [p for p in playbook() if "tasks" in p][0]
    blk = next(t for t in play["tasks"] if t.get("name", "").startswith("Log in and converge"))
    assert [t["name"] for t in blk["block"]][:2] == [
        "Write the auth key for the login (root only, removed by the converge script)",
        "Converge the login and the settings"]
    assert blk["always"][0]["file"] == {"path": "{{ skt_keyfile }}", "state": "absent"}


HOST_RE = None


def _hostname_regex():
    cond = task_named("Validate the hostname")["assert"]["that"][0]
    return cond[cond.index("match('") + len("match('"):cond.rindex("')")]


@pytest.mark.parametrize("name,ok", [
    ("web-01", True), ("web01", True), ("a", True), ("localhost", False), ("203", False),
    ("web_01", False), ("web.example.com", False), ("-web", False), ("web-", False), ("", False),
    ("a" * 64, False)])
def test_hostname_must_be_one_real_label(name, ok):
    import re
    assert bool(re.match(_hostname_regex(), name)) is ok


def test_hostname_falls_back_to_the_host_fact_not_the_inventory_name():
    fact = task_named("Resolve the Tailscale hostname")["set_fact"]["skt_hostname"]
    assert "ansible_facts['hostname']" in fact and "inventory_hostname" not in fact
    play = json.dumps(playbook())
    assert "inventory_hostname" not in play


@needs_ansible
@pytest.mark.parametrize("name", ["web_01", "203", "localhost"])
def test_unusable_hostnames_are_refused(tmp_path, name):
    res, out, log = render(tmp_path, {"AUTH_KEY": FAKE_KEY, "HOSTNAME": name})
    assert not (out / "etc/sktailnet/config.json").exists()
    assert "invalid sktailnet setting" in log or "is not usable" in log


@needs_ansible
def test_wrong_key_fingerprint_is_refused(tmp_path):
    res, out, log = render(tmp_path, {"AUTH_KEY": FAKE_KEY, "APT_KEY_FINGERPRINT": "A" * 40})
    assert "exactly one" in log


@needs_ansible
@pytest.mark.parametrize("fpr", ["", "abc", "2596a99eaab33821893c0a79458ca832957f5868", "Z" * 40])
def test_malformed_fingerprint_knob_is_refused(tmp_path, fpr):
    res, out, log = render(tmp_path, {"AUTH_KEY": FAKE_KEY, "APT_KEY_FINGERPRINT": fpr})
    assert "invalid sktailnet setting" in log


def test_key_is_verified_before_it_is_trusted():
    names = [t.get("name") for t in tasks()]
    fetch = names.index("Fetch the Tailscale package signing key (every run, so a rotation is seen)")
    read = names.index("Read the fingerprints of the fetched key")
    check = names.index("Refuse a key file that is not exactly the pinned key")
    install = names.index("Install the verified key (replaced only if it differs)")
    source = names.index("Add the Tailscale apt source (signed-by that key only)")
    assert fetch < read < check < install < source
    fetch_t = task_named("Fetch the Tailscale package signing key")
    assert fetch_t["get_url"]["force"] is True and fetch_t["changed_when"] is False
    assert fetch_t["get_url"]["dest"].endswith(".gpg.new")
    assert "APT_KEY_FINGERPRINT" in json.dumps(task_named("Refuse a key file that is not exactly the pinned key"))
    assert "--show-keys --with-colons" in task_named("Read the fingerprints")["command"]


def test_default_fingerprint_is_the_vendor_primary_key():
    defaults = yaml.safe_load((ROLE / "vars" / "defaults.yml").read_text())["sktailnet_defaults"]
    assert defaults["APT_KEY_FINGERPRINT"] == "2596A99EAAB33821893C0A79458CA832957F5868"


def test_absent_state_is_idempotent_by_construction():
    present_only = ("Create the config and state directories", "Render the config (no secret in it)",
                    "Install the converge script (the OS check below needs it)")
    for name in present_only:
        assert task_named(name)["when"] == "skt.STATE == 'present'", name
    gone = task_named("Remove the apt source, key, script, config and state")
    assert "{{ skt_bin }}" in gone["loop"] and "{{ skt_confdir }}" in gone["loop"]
    # a missing script is skipped rather than failing, and an empty reply parses
    remove = task_named("Log out and remove the facts (STATE absent)")
    assert "skt_script.stat.exists" in remove["when"]
    env = jinja2.Environment()
    env.filters["from_json"] = json.loads
    for task_name, reg in (("Log out and remove the facts (STATE absent)", "skt_remove"),
                           ("Converge the login and the settings", "skt_apply")):
        expr = task_named(task_name)["changed_when"]
        for stdout in ("", '{"changed": true}'):
            ctx = {reg: {"stdout": stdout, "rc": 0}}
            val = env.from_string("{{ " + expr + " }}").render(**ctx)
            assert val in ("False", "True")


@needs_ansible
def test_relogin_vault_key_is_refused(tmp_path):
    res, out, log = render(tmp_path, {"AUTH_KEY": FAKE_KEY, "RELOGIN": False})
    assert not (out / "etc/sktailnet/config.json").exists()
    assert "no longer a vault key" in log


def test_relogin_is_a_one_shot_extra_var_refused_in_url_mode():
    cfg = task_named("Build the runtime config")["set_fact"]["skt_runtime"]["relogin"]
    assert "sktailnet_relogin" in cfg and "skt." not in cfg
    guard = task_named("Refuse a relogin in url mode")
    assert "sktailnet_relogin" in guard["assert"]["that"][0] and "url" in guard["assert"]["that"][0]
    defaults = yaml.safe_load((ROLE / "vars" / "defaults.yml").read_text())["sktailnet_defaults"]
    assert "RELOGIN" not in defaults


def _env():
    env = jinja2.Environment()
    import re
    env.tests["match"] = lambda v, pat: re.match(pat, str(v)) is not None
    return env


FPR = "2596A99EAAB33821893C0A79458CA832957F5868"
KEY1 = ["pub:-:4096:1:458CA832957F5868:1582602680:::-:::scESC::::::23::0:", "fpr:::::::::" + FPR + ":",
        "uid:-::::1582602680::AAAA::Tailscale Inc.::::::::::0:", "sub:-:4096:1:1111111111111111:1:::::s::::::23:",
        "fpr:::::::::2F625B3A774B946822EDDBEEB1547A3DDAAF03C6:"]
KEY2 = ["pub:-:4096:1:9999999999999999:1582602680:::-:::scESC::::::23::0:",
        "fpr:::::::::ABCDEF0123456789ABCDEF0123456789ABCDEF01:"]


def _key_ok(lines):
    conds = task_named("Refuse a key file that is not exactly the pinned key")["assert"]["that"]
    env = _env()
    ctx = {"sktailnet_key_info": {"stdout_lines": lines}, "skt": {"APT_KEY_FINGERPRINT": FPR}}
    return all(env.from_string("{{ " + c + " }}").render(**ctx) == "True" for c in conds)


def test_only_a_single_pinned_key_passes():
    assert _key_ok(KEY1)
    assert not _key_ok(KEY1 + KEY2)            # a second key appended
    assert not _key_ok(KEY2 + KEY1)            # the pinned key second
    assert not _key_ok(KEY2)                   # another key alone
    assert not _key_ok([])
    assert not _key_ok(["fpr:::::::::" + FPR + ":"])   # no pub line


def test_fetched_key_is_removed_in_always_without_reporting_a_change():
    play = [p for p in playbook() if "tasks" in p][0]
    blk = next(t for t in play["tasks"] if t.get("name", "").startswith("Fetch, verify and install"))
    rm = blk["always"][0]
    assert rm["file"]["state"] == "absent" and rm["file"]["path"].endswith(".gpg.new")
    assert rm["changed_when"] is False


def test_a_converged_rerun_reports_no_change_by_construction():
    """On a converged node every task of the present path is idempotent: commands carry a
    changed_when, the temporary-file tasks never report a change, and the key write is skipped."""
    for t in tasks():
        if "block" in t or t.get("name", "").endswith("(STATE absent)"):
            continue
        if "command" in t or "shell" in t:
            assert "changed_when" in t, t["name"]
        if "get_url" in t:
            assert t["changed_when"] is False, t["name"]
        if "file" in t and t["file"].get("state") == "absent":
            # only the temp key file and the (unneeded) auth key file are removed on this path
            assert t.get("changed_when") is False or t["file"]["path"] == "{{ skt_keyfile }}", t["name"]
    assert "login-needed" in json.dumps(task_named("Write the auth key")["when"])

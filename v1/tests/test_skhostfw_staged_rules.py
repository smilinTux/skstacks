"""optional/skhostfw: the staged rules file (SE-16) and the review fixes (SE-17).

The render gate drops every command task, so it cannot show the ORDER in which the play touches a
host. This file walks the real play (the same YAML the deploy runs) against a model host:

* tags are selected the way Ansible selects them (`--tags`, `--skip-tags`, `always`);
* `when:` conditions and templated command lines are evaluated with Jinja, on top of the play's own
  variables and the registered results of the tasks that ran;
* the host is a small model: files, the loaded table, the unit, the rollback timer.

A command the model does not know raises, so a new command in the play cannot slip past unchecked.

What it proves, for a first install and a rerun, remote and local, with and without a rollback that
fires early, and for EVERY combination of `--tags` and `--skip-tags` (with
`skhostfw_partial_ok=true`, the only way a partial run starts): the live rules file is written only
by the move that follows the staged load, the cancel and a table check that found the table; a host
whose load was never confirmed keeps the ruleset it had; and no run ends with a loaded-then-lost
firewall and no error.
"""
import itertools
import os
import re
import shutil
import subprocess
from pathlib import Path

import jinja2
import pytest
import yaml

ROLE = Path(__file__).resolve().parent.parent / "ansible" / "optional" / "skhostfw"
PLAY = yaml.safe_load((ROLE / "deploy_skhostfw-prod.yml").read_text())[1]
DEFAULTS = yaml.safe_load((ROLE / "vars/defaults.yml").read_text())["skhostfw_defaults"]
LIVE = "/etc/skhostfw/skhostfw.nft"
STAGED = LIVE + ".staged"
UNIT = "/etc/systemd/system/skhostfw.service"
ALL_TAGS = ["config", "units", "packages", "post-deploy"]
META = {"name", "tags", "when", "register", "loop", "vars", "changed_when", "failed_when",
        "check_mode", "delegate_to", "become", "args", "loop_control"}
# plain modules whose effect this model does not need: they never touch the rules, the table or the unit
NOOP = {"debug", "include_vars", "import_tasks", "apt", "set_fact", "meta", "assert"}
# the asserts the model evaluates (the rest is covered by the render gate)
EVALUATED_ASSERTS = (
    "Refuse a partial run",
    "Refuse to skip post-deploy",
    "Refuse tailnet-only SSH when this play does not connect over the tailnet",
    "Refuse tailnet-only SSH unless Tailscale is Running",
)


class Fail(Exception):
    pass


def _env():
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined)

    def to_bool(v):
        if isinstance(v, jinja2.Undefined):  # Ansible: "'x' is undefined"
            raise Fail(f"undefined variable in a bool filter ({v!r})")
        return str(v).lower() in ("true", "1", "yes")

    env.filters["bool"] = to_bool
    env.filters["regex_search"] = lambda v, pat: (m.group(0) if (m := re.search(pat, str(v))) else None)
    env.tests["skipped"] = lambda r: isinstance(r, dict) and bool(r.get("skipped"))
    return env


ENV = _env()


def render(text, ctx):
    return ENV.from_string(text).render(**ctx)


def truth(expr, ctx):
    if isinstance(expr, list):
        return all(truth(e, ctx) for e in expr)
    if isinstance(expr, bool):
        return expr
    return render("{{ (" + str(expr) + ") }}", ctx) == "True"


def module_of(task):
    return next(k for k in task if k not in META)


def selected(tags, run, skip):
    """Does a task with these tags run under --tags `run` (default ['all']) and --skip-tags `skip`?"""
    tags = set(tags or [])
    if tags & set(skip):
        return False
    if list(run) == ["all"]:
        return True
    return "always" in tags or bool(tags & set(run))


class Host:
    def __init__(self, live=None, enabled=False, table=None):
        self.files = {LIVE: live} if live else {}
        self.table = table
        self.enabled = enabled
        self.active = bool(table)
        self.timer = False
        self.events = []  # (kind, detail)

    def event(self, kind, detail=""):
        self.events.append((kind, detail))

    def kinds(self):
        return [k for k, _ in self.events]


def first_index(host, kind, detail=None):
    for i, (k, d) in enumerate(host.events):
        if k == kind and (detail is None or d == detail):
            return i
    return None


def simulate(run=("all",), skip=(), *, partial_ok=True, remote=True, fire=False, check_mode=False,
             vault=None, live=None, table=None, enabled=False):
    """Walk the play. Returns (host, refused, failed): `refused` is the message of a pre-task assert
    that stopped the run before any change, `failed` the message of a task failure."""
    host = Host(live=live, enabled=enabled, table=table)
    fw = {**DEFAULTS, **(vault or {})}
    ctx = dict(PLAY["vars"])
    ctx.update(
        fw=fw, ansible_run_tags=list(run), ansible_skip_tags=list(skip), ansible_check_mode=check_mode,
        ansible_connection="ssh" if remote else "local", ansible_host="192.0.2.10",
        inventory_hostname="web-01", playbook_dir=str(ROLE), ansible_playbook_python="python3",
        skhostfw_partial_ok=partial_ok,
    )
    if partial_ok is None:
        del ctx["skhostfw_partial_ok"]
    for task in PLAY["pre_tasks"] + PLAY["tasks"]:
        module = module_of(task)
        if not selected(task.get("tags"), run, skip):
            continue
        if module in NOOP and not (module == "assert" and task["name"].startswith(EVALUATED_ASSERTS)) \
                and not (module == "set_fact" and task["name"].startswith("Note whether this play runs")):
            continue
        items = [None]
        if "loop" in task:
            items = [render(i, ctx) for i in task["loop"]]
        for item in items:
            tctx = dict(ctx, item=item)
            try:
                if not truth(task.get("when", True), tctx):
                    if "register" in task:
                        ctx[task["register"]] = {"changed": False, "skipped": True}
                    continue
                if module == "assert":
                    if not all(truth(c, tctx) for c in task["assert"]["that"]):
                        return host, " ".join(render(task["assert"]["fail_msg"], tctx).split()), None
                    continue
                if module == "set_fact":
                    for k, v in task["set_fact"].items():
                        ctx[k] = render(v, tctx) == "True"
                    continue
                if module == "fail":
                    raise Fail(" ".join(render(task["fail"]["msg"], tctx).split()))
                result = act(host, task, module, tctx, remote=remote, fire=fire, check_mode=check_mode)
                if "register" in task:
                    ctx[task["register"]] = result
            except Fail as exc:
                return host, None, str(exc)
    return host, None, None


def act(host, task, module, ctx, *, remote, fire, check_mode):
    spec = task[module]
    skipped = {"changed": False, "skipped": True}
    if check_mode and module in ("command", "script", "systemd", "file") and task.get("check_mode") is not False:
        return skipped  # a command task is skipped in check mode unless it says check_mode: false
    if module == "template":
        dest = render(spec["dest"], ctx)
        if not check_mode:
            host.files[dest] = "new" if spec["src"].endswith("skhostfw.nft.j2") else "unit"
            host.event("write", dest)
        return {"changed": True}
    if module == "file":
        path = render(spec["path"], ctx)
        if spec["state"] == "absent":
            for f in [f for f in host.files if f == path or f.startswith(path.rstrip("/") + "/")]:
                del host.files[f]
            host.event("remove", path)
        return {"changed": True}
    if module == "systemd":
        if "enabled" in spec:
            host.enabled = bool(spec["enabled"])
            host.event("enable" if spec["enabled"] else "disable")
        if spec.get("state") == "stopped":
            host.active = False
        return {"changed": True}
    if module == "ping":
        host.event("ping")
        if host.timer and fire:  # the timer fires before the host confirmed: disable the unit, delete the table
            host.timer, host.table, host.enabled, host.active = False, None, False, False
            host.event("rollback-fired")
        return {"changed": False}
    if module == "script":  # the address-overlap probe: it reads the host and reports nothing here
        return {"changed": False, "rc": 0, "stdout": ""}
    if module == "command":
        return command(host, " ".join(render(spec if isinstance(spec, str) else spec["cmd"], ctx).split()))
    raise AssertionError(f"the simulator does not know the module {module!r} (task {task['name']!r})")


def command(host, cmd):
    ok = {"changed": True, "rc": 0, "stdout": ""}
    if "skhostfw_guard.py hostcheck" in cmd:
        return dict(ok, stdout="inside")
    if cmd == "tailscale status --json":
        return dict(ok, stdout='{"BackendState": "Running"}')
    if cmd == "systemctl stop skhostfw-rollback.timer skhostfw-rollback.service":
        host.timer = False
        return ok
    if cmd == "systemctl reset-failed skhostfw-rollback.service":
        return ok
    if cmd.startswith("systemd-run --on-active=120 --unit skhostfw-rollback"):
        host.timer = True
        host.event("arm")
        return ok
    if (m := re.fullmatch(r"/usr/sbin/nft -f (\S+)", cmd)):
        path = m.group(1)
        if path not in host.files:
            raise Fail(f"nft: {path}: No such file or directory")
        host.table = host.files[path]
        host.event("load", path)
        return ok
    if cmd == "systemctl reload-or-restart skhostfw.service":
        if LIVE not in host.files:
            raise Fail(f"nft: {LIVE}: No such file or directory")
        host.table, host.active = host.files[LIVE], True
        host.event("unit-load", LIVE)
        return ok
    if cmd == "systemctl stop skhostfw-rollback.timer":
        host.timer = False
        host.event("cancel")
        return ok
    if cmd == "/usr/sbin/nft list table inet skhostfw":
        host.event("table-check", "found" if host.table else "missing")
        return dict(ok, rc=0 if host.table else 1, changed=False)
    if (m := re.fullmatch(r"mv -f (\S+) (\S+)", cmd)):
        src, dst = m.groups()
        if src not in host.files:
            raise Fail(f"mv: cannot stat {src}")
        host.files[dst] = host.files.pop(src)
        host.event("write", dst)
        host.event("move", dst)
        return ok
    if cmd == "/usr/sbin/nft delete table inet skhostfw":
        host.table = None
        return ok
    if cmd.startswith(("systemctl is-enabled nftables.service", "grep -scE", "ufw status")):
        return dict(ok, rc=1, stdout="", changed=False)
    raise AssertionError(f"the simulator does not know the command {cmd!r}")


# ---- a full run, first install and rerun ---------------------------------------------------------

FRESH = dict(live=None, table=None, enabled=False)
RERUN = dict(live="old", table="old", enabled=True)


@pytest.mark.parametrize("remote", [True, False], ids=["remote", "local"])
@pytest.mark.parametrize("host_state", [FRESH, RERUN], ids=["first-install", "rerun"])
def test_full_run_loads_from_staging_and_moves_to_live_only_after_confirmation(host_state, remote):
    host, refused, failed = simulate(partial_ok=None, remote=remote, **host_state)
    assert refused is None and failed is None
    # end state: the confirmed ruleset is live, loaded and enabled; no staging file is left behind
    assert host.files[LIVE] == "new" and STAGED not in host.files
    assert host.table == "new" and host.enabled and host.active and not host.timer
    kinds = host.events
    # the first write of the live path is the move, after every confirmation step
    live_writes = [i for i, e in enumerate(kinds) if e == ("write", LIVE)]
    assert len(live_writes) == 1
    at = live_writes[0]
    before = host.events[:at]
    assert ("write", STAGED) in before
    assert ("load", STAGED) in before and ("load", LIVE) not in host.events
    assert ("table-check", "found") in before
    assert ("cancel", "") in before if remote else ("cancel", "") not in host.events
    assert (("arm", "") in before) == remote
    if remote:
        order = [host.events.index(e) for e in
                 [("write", STAGED), ("arm", ""), ("load", STAGED), ("ping", ""), ("cancel", ""),
                  ("table-check", "found"), ("move", LIVE)]]
        assert order == sorted(order)
    # the unit is enabled only once the live file exists, and re-aligned from it afterwards
    assert host.events.index(("enable", "")) > at
    assert host.events.index(("unit-load", LIVE)) > host.events.index(("enable", ""))


def test_rerun_keeps_the_old_live_file_until_the_new_ruleset_is_confirmed():
    host, _, failed = simulate(partial_ok=None, remote=True, fire=True, **RERUN)
    assert failed and "rollback timer fired before this host confirmed" in failed
    assert host.files[LIVE] == "old" and ("write", LIVE) not in host.events  # never replaced
    assert STAGED in host.files  # kept for the operator, never loaded again
    assert host.table is None and not host.enabled and not host.timer  # the rollback undid the load, as designed


def test_first_install_with_a_rollback_that_fires_leaves_no_live_file():
    host, _, failed = simulate(partial_ok=None, remote=True, fire=True, **FRESH)
    assert failed and "NO firewall" in failed
    assert LIVE not in host.files and not host.enabled and host.table is None


def test_a_load_that_fails_leaves_the_live_file_alone():
    host = Host(live="old", table="old", enabled=True)
    with pytest.raises(Fail):
        command(host, "/usr/sbin/nft -f /etc/skhostfw/missing.nft")
    assert host.files[LIVE] == "old" and host.table == "old"


def test_state_absent_removes_everything_including_a_leftover_staging_file():
    host, refused, failed = simulate(partial_ok=None, vault={"STATE": "absent"}, live="old", table="old", enabled=True)
    assert refused is None and failed is None
    assert host.table is None and not host.enabled
    assert not [f for f in host.files if f.startswith("/etc/skhostfw")]
    assert not [e for e in host.events if e[0] in ("write", "load", "arm")]


# ---- every tag combination -----------------------------------------------------------------------

def tag_combinations():
    subsets = [c for n in range(len(ALL_TAGS) + 1) for c in itertools.combinations(ALL_TAGS, n)]
    for skip in subsets:
        yield ["all"], list(skip)
    for run in subsets[1:]:
        for skip in subsets:
            yield list(run), list(skip)


def violations(host, refused, failed, *, remote, fire, previous_live):
    out = []
    # 1. the live path is written only by the move, after the load, the cancel (remote) and a found table
    for i, (kind, detail) in enumerate(host.events):
        if kind == "write" and detail == LIVE:
            before = host.events[:i]
            if ("load", STAGED) not in before:
                out.append("live written before the staged load")
            if remote and ("cancel", "") not in before:
                out.append("live written before the cancel")
            if ("table-check", "found") not in before:
                out.append("live written before a table check that found the table")
    if any(k == "write" and d == LIVE for k, d in host.events) and ("move", LIVE) not in host.events:
        out.append("live written by something other than the move")
    # 2. an unconfirmed run leaves the ruleset the host had
    wrote_live = ("write", LIVE) in host.events
    if not wrote_live and host.files.get(LIVE) != previous_live:
        out.append("live file changed without a confirmed move")
    # 3. a load followed by a missing table and no error is the silent loss the card closes
    loaded = first_index(host, "load") is not None
    if loaded and refused is None and failed is None and host.table is None:
        out.append("loaded, then no table and no error")
    if loaded and refused is None and failed is None and first_index(host, "table-check") is None:
        out.append("loaded and finished without a table check")
    # 4. the load is always armed first on a remote run
    if loaded and remote and (first_index(host, "arm") is None or first_index(host, "arm") > first_index(host, "load")):
        out.append("loaded with no rollback armed first")
    # 5. the unit is never enabled for boot without a live file to load
    if host.enabled and LIVE not in host.files:
        out.append("unit enabled with no live rules file")
    # 6. a failure must be a message, never an undefined variable
    if failed and "undefined" in failed:
        out.append(f"undefined variable: {failed}")
    # 7. a run stopped by the staged-ruleset guard never armed a timer
    if failed and "staged ruleset was not rendered" in failed:
        if first_index(host, "arm") is not None or host.timer:
            out.append("armed a rollback before refusing to load")
    return out


@pytest.mark.parametrize("fire", [False, True], ids=["rollback-quiet", "rollback-fires"])
@pytest.mark.parametrize("remote", [True, False], ids=["remote", "local"])
@pytest.mark.parametrize("host_state", [FRESH, RERUN], ids=["first-install", "rerun"])
def test_no_tag_combination_writes_live_before_a_confirmed_load(host_state, remote, fire):
    seen = {"ran": 0, "refused": 0, "failed": 0, "ok": 0}
    problems = []
    for run, skip in tag_combinations():
        host, refused, failed = simulate(run, skip, partial_ok=True, remote=remote, fire=fire and remote, **host_state)
        found = violations(host, refused, failed, remote=remote, fire=fire and remote, previous_live=host_state["live"])
        if found:
            problems.append((run, skip, found, refused or failed))
        seen["ran"] += 1
        seen["refused" if refused else "failed" if failed else "ok"] += 1
    assert seen["ran"] == 16 + 15 * 16
    assert not problems, problems[:5]
    assert seen["ok"] and seen["failed"] and seen["refused"]  # the sweep reaches all three outcomes


def test_a_partial_run_is_still_refused_without_partial_ok():
    for run, skip in tag_combinations():
        host, refused, failed = simulate(run, skip, partial_ok=None, **FRESH)
        partial = run != ["all"] or skip
        assert bool(refused) == bool(partial), (run, skip)
        if partial:
            assert "skhostfw must run whole" in refused
            assert host.events == []  # nothing happened on the host


def test_skip_post_deploy_with_partial_ok_is_refused_before_anything_changes():
    for state in (FRESH, RERUN):
        host, refused, failed = simulate(["all"], ["post-deploy"], partial_ok=True, fire=True, **state)
        assert failed is None
        assert "--skip-tags post-deploy" in refused and "no firewall and no error" in refused
        assert host.events == [] and host.files.get(LIVE) == state["live"]
    # it does not get in the way of a run that does not load: the check is never skipped without a load
    host, refused, failed = simulate(["config"], ["post-deploy"], partial_ok=True, **FRESH)
    assert refused is None and failed is None and host.kinds() == ["write"]
    host, refused, failed = simulate(["all"], ["post-deploy", "units"], partial_ok=True, **FRESH)
    assert refused is None and failed is None and ("load", STAGED) not in host.events
    host, refused, failed = simulate(["all"], ["post-deploy"], partial_ok=True, vault={"STATE": "absent"}, **RERUN)
    assert refused is None and failed is None and host.table is None


def test_units_alone_never_loads_a_file_it_did_not_render_and_never_arms():
    for state in (FRESH, RERUN):
        host, refused, failed = simulate(["units"], [], partial_ok=True, remote=True, **state)
        assert refused is None and "staged ruleset was not rendered in this run" in failed
        assert "arm" not in host.kinds() and not host.timer and host.table == state["table"]


def test_config_alone_renders_to_staging_and_changes_nothing_else():
    host, refused, failed = simulate(["config"], [], partial_ok=True, **RERUN)
    assert refused is None and failed is None
    assert host.events == [("write", STAGED)]
    assert host.files[LIVE] == "old" and host.table == "old"


def test_the_remote_note_is_defined_whatever_the_tags():
    # SE-17 (1): with the note tagged only `config`, `--tags units` died on an undefined variable
    note = next(t for t in PLAY["pre_tasks"] if t["name"].startswith("Note whether this play runs over a remote connection"))
    assert note["tags"] == ["always"]
    for run, skip in tag_combinations():
        host, refused, failed = simulate(run, skip, partial_ok=True, remote=True, **RERUN)
        assert not (failed and "undefined" in failed), (run, skip, failed)


# ---- SE-17 (2): check mode ------------------------------------------------------------------------

READ_ONLY = ("Check where the tailnet-only SSH connection comes in (remote runs)",
             "Read the Tailscale state (only when SSH is limited to the tailnet)")


def test_the_two_read_only_guard_commands_run_in_check_mode_and_nothing_else_does():
    tasks = PLAY["pre_tasks"] + PLAY["tasks"]
    off = sorted(t["name"] for t in tasks if t.get("check_mode") is False)
    assert off == sorted(READ_ONLY)
    for t in tasks:  # the table check must keep its normal check-mode behaviour, or --check would run it for real
        if t["name"].startswith(("Look for the table", "Load the staged", "Move the confirmed")):
            assert "check_mode" not in t


def test_check_run_with_tailnet_only_ssh_is_not_refused():
    vault = {"TAILNET_ENABLED": True, "SSH_ALLOW_FROM": "tailnet"}
    host, refused, failed = simulate(partial_ok=None, remote=True, check_mode=True, vault=vault, **RERUN)
    assert refused is None and failed is None
    assert [e for e in host.events if e[0] != "ping"] == []  # --check changed nothing: no write, no load, no move
    # and a real run still gets the guards' answers, so the same checks protect it
    host, refused, failed = simulate(partial_ok=None, remote=True, vault=vault, **RERUN)
    assert refused is None and failed is None and host.files[LIVE] == "new"


def test_the_check_mode_fix_is_what_lets_the_check_run_pass(monkeypatch):
    # prove the test has teeth: without check_mode: false the guards see a skipped command and refuse
    for t in PLAY["pre_tasks"]:
        if t["name"] in READ_ONLY:
            monkeypatch.setitem(t, "check_mode", True)
    vault = {"TAILNET_ENABLED": True, "SSH_ALLOW_FROM": "tailnet"}
    host, refused, failed = simulate(partial_ok=None, remote=True, check_mode=True, vault=vault, **RERUN)
    assert refused and ("does not report Running" in refused or "which is not inside" in refused)


# ---- static shape ----------------------------------------------------------------------------------

def test_only_the_move_names_the_live_path_as_a_destination():
    for task in PLAY["pre_tasks"] + PLAY["tasks"]:
        module = module_of(task)
        spec = task[module]
        if module == "template":
            assert spec["dest"] != "{{ skhostfw_rules }}", task["name"]
        if module == "command" and isinstance(spec, str) and "skhostfw_rules }}" in spec:
            assert task["name"].startswith("Move the confirmed ruleset"), task["name"]
            assert spec == "mv -f {{ skhostfw_rules_staged }} {{ skhostfw_rules }}"
    assert PLAY["vars"]["skhostfw_rules_staged"].startswith(PLAY["vars"]["skhostfw_rules"] + ".")


def test_three_env_plays_stay_identical_apart_from_env():
    texts = {e: (ROLE / f"deploy_skhostfw-{e}.yml").read_text() for e in ("dev", "staging", "prod")}
    for e, t in texts.items():
        assert t.replace(f"env: {e}", "env: X") == texts["prod"].replace("env: prod", "env: X")


# ---- real Ansible: the tag lists, ansible.cfg and the new refusal ----------------------------------

needs_ansible = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")


def _mini_play(tmp_path, cfg=""):
    """The play's own tag asserts, verbatim, in a play that does nothing else."""
    pre = [t for t in PLAY["pre_tasks"] if t["name"].startswith(("Refuse a partial run", "Refuse to skip post-deploy"))]
    assert len(pre) == 2
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
             "vars": {"fw": {"STATE": "present"}}, "pre_tasks": pre,
             "tasks": [{"name": "reached", "debug": {"msg": "REACHED"}, "tags": ["config"]}]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play))
    (tmp_path / "ansible.cfg").write_text(cfg)


def _run(tmp_path, *args):
    return subprocess.run(["ansible-playbook", "-i", "localhost,", "play.yml", *args], cwd=tmp_path,
                          capture_output=True, text=True, env={"PATH": os.environ["PATH"], "HOME": str(tmp_path),
                                                                "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg")})


@needs_ansible
def test_real_ansible_accepts_a_whole_run_and_refuses_partial_ones(tmp_path):
    _mini_play(tmp_path)
    assert "REACHED" in _run(tmp_path).stdout
    out = _run(tmp_path, "--tags", "config")
    assert out.returncode != 0 and "skhostfw must run whole" in out.stdout
    out = _run(tmp_path, "--tags", "config", "-e", "skhostfw_partial_ok=true")
    assert out.returncode == 0 and "REACHED" in out.stdout


@needs_ansible
def test_real_ansible_refuses_skip_post_deploy_even_with_partial_ok(tmp_path):
    _mini_play(tmp_path)
    out = _run(tmp_path, "--skip-tags", "post-deploy", "-e", "skhostfw_partial_ok=true")
    assert out.returncode != 0 and "--skip-tags post-deploy" in out.stdout and "REACHED" not in out.stdout
    out = _run(tmp_path, "--skip-tags", "units", "-e", "skhostfw_partial_ok=true")
    assert out.returncode == 0 and "REACHED" in out.stdout


@needs_ansible
@pytest.mark.parametrize("cfg", ["[tags]\nskip = some_tag\n", "[tags]\nrun = config\n"], ids=["skip-list", "run-list"])
def test_real_ansible_a_tags_list_in_ansible_cfg_makes_the_play_refuse_every_run(tmp_path, cfg):
    # SE-17 (4): the README says so; this is the proof that it is true
    _mini_play(tmp_path, cfg)
    out = _run(tmp_path)
    assert out.returncode != 0 and "skhostfw must run whole" in out.stdout
    out = _run(tmp_path, "-e", "skhostfw_partial_ok=true")
    assert out.returncode == 0 and "REACHED" in out.stdout


def test_readme_documents_the_ansible_cfg_tag_lists_and_the_staged_ordering():
    readme = (ROLE / "README.md").read_text()
    flat = " ".join(readme.split())
    assert "`[tags]`" in readme and "ansible.cfg" in readme and "ANSIBLE_SKIP_TAGS" in readme
    assert "refuses every run" in flat or "refuse every run" in flat
    assert "skhostfw.nft.staged" in readme
    assert "--skip-tags post-deploy" in readme

"""optional/skhostfw: the staged rules file (SE-16) and the review fixes (SE-17).

The render gate drops every command task, so it cannot show the ORDER in which the play touches a
host. This file walks the real play (the same YAML the deploy runs) against a model host:

* tags are selected the way Ansible selects them (`Taggable.evaluate_tags`: `all`, `tagged`,
  `untagged`, `always`, `never`); a test checks that rule against real `ansible-playbook
  --list-tasks` on the play's own task tags;
* `when:` conditions and templated command lines are evaluated with Jinja, on top of the play's own
  variables and the registered results of the tasks that ran;
* the host is a small model: files, the loaded table, the unit, the rollback timer and service.

A command the model does not know raises, so a new command in the play cannot slip past unchecked.

What it proves, for a first install and a rerun, remote and local, with a rollback that never fires,
one that fires before the confirmation and one whose service starts just before the cancel, and for
EVERY combination of `--tags` and `--skip-tags` (including `all` next to other tags and `tagged`)
with `skhostfw_partial_ok=true`, the only way a partial run starts: the live rules file is written
only by the move that follows the staged load, the cancel, the rollback-service check and a table
check that found the table; a host whose load was never confirmed keeps the ruleset it had; a
refused run changes nothing; and no run ends with a loaded-then-lost firewall and no error.
"""
import functools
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
META = {"name", "tags", "when", "register", "loop", "vars", "changed_when", "failed_when",
        "check_mode", "delegate_to", "become", "args", "loop_control", "diff"}
# plain modules whose effect this model does not need: they never touch the rules, the table or the unit
NOOP = {"debug", "include_vars", "import_tasks", "apt", "set_fact", "meta", "assert"}
# the asserts the model evaluates (the rest is covered by the render gate)
EVALUATED_ASSERTS = (
    "Refuse a partial run",
    "Refuse a run that did not start at the first task",
    "Refuse a run that loads rules without rendering them",
    "Refuse tailnet-only SSH when this play does not connect over the tailnet",
    "Refuse tailnet-only SSH unless Tailscale is Running",
)
SERVICE_CHECK = "systemctl show skhostfw-rollback.service --property=ActiveState --value"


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


@functools.lru_cache(maxsize=None)
def _template(text):
    return ENV.from_string(text)


def render(text, ctx):
    try:
        return _template(text).render(**ctx)
    except jinja2.UndefinedError as exc:  # a variable Ansible would call undefined (a loud failure)
        raise Fail(f"undefined variable: {exc}")


def truth(expr, ctx):
    if isinstance(expr, list):
        return all(truth(e, ctx) for e in expr)
    if isinstance(expr, bool):
        return expr
    return render("{{ (" + str(expr) + ") }}", ctx) == "True"


def module_of(task):
    return next(k for k in task if k not in META)


def selected(tags, run, skip):
    """Does a task with these tags run under --tags `run` and --skip-tags `skip`? Ansible's own rule
    (ansible.playbook.taggable.Taggable.evaluate_tags): `run` defaults to ['all']."""
    tags = set(tags or []) or {"untagged"}
    untagged = tags == {"untagged"}
    run, skip = set(run), set(skip)
    ok = True
    if run:
        if "always" in tags:
            ok = True
        elif "all" in run and "never" not in tags:
            ok = True
        elif tags & run:
            ok = True
        elif "tagged" in run and not untagged and "never" not in tags:
            ok = True
        else:
            ok = False
    if ok and skip:
        if "all" in skip:
            ok = "always" in tags and "always" not in skip
        elif tags & skip:
            ok = False
        elif "tagged" in skip and not untagged:
            ok = False
        elif "untagged" in skip and untagged:
            ok = False
    return ok


class Host:
    def __init__(self, live=None, enabled=False, table=None):
        self.files = {LIVE: live} if live else {}
        self.table = table
        self.enabled = enabled
        self.active = bool(table)
        self.timer = False
        self.service = "inactive"  # skhostfw-rollback.service
        self.pending_delete = False  # a started rollback service whose table delete has not landed yet
        self.events = []  # (kind, detail)
        self.registers = {}  # what the tasks registered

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
             vault=None, live=None, table=None, enabled=False, play=None, start_at=None, skip_pre_tasks_after_start=False):
    """Walk the play. Returns (host, refused, failed): `refused` is the message of a pre-task assert
    that stopped the run before any change, `failed` the message of a task failure.
    `fire`: False, "early" (the rollback fires before the host confirmed) or "late" (its service
    starts just before the timer is cancelled and its table delete lands after the table check).
    `start_at`: the exact name of the task `--start-at-task` begins with (every task before it is skipped).
    `skip_pre_tasks_after_start`: ansible-core 2.20 also drops the rest of the pre-tasks when the start
    lands inside them (checked by hand on 2.20.2); older releases carry on with the later ones."""
    play = play or PLAY
    host = Host(live=live, enabled=enabled, table=table)
    fw = {**DEFAULTS, **(vault or {})}
    ctx = dict(play["vars"])
    ctx.update(
        fw=jinja2.StrictUndefined(name="fw"),  # defined only once the merge task has run
        ansible_run_tags=list(run), ansible_skip_tags=list(skip), ansible_check_mode=check_mode,
        ansible_connection="ssh" if remote else "local", ansible_host="192.0.2.10",
        inventory_hostname="web-01", playbook_dir=str(ROLE), ansible_playbook_python="python3",
        skhostfw_partial_ok=partial_ok,
    )
    if partial_ok is None:
        del ctx["skhostfw_partial_ok"]
    host.registers = ctx
    host.changed = []
    started = start_at is None
    pre_names = {t["name"] for t in play["pre_tasks"]}
    for task in play["pre_tasks"] + play["tasks"]:
        module = module_of(task)
        if not started:  # --start-at-task: nothing before the named task runs, not even the always-tagged ones
            if task["name"] != start_at:
                continue
            started = True
            if skip_pre_tasks_after_start and start_at in pre_names and start_at != play["pre_tasks"][0]["name"]:
                start_at = None
                started = "tasks"  # resume at the first task of `tasks:`
                continue
        if started == "tasks" and task["name"] in pre_names:
            continue
        if not selected(task.get("tags"), run, skip):
            continue
        if task["name"].startswith("Merge the instance vault"):  # --skip-tags always: never reached, fw stays undefined
            ctx["fw"] = fw
            continue
        if module in NOOP and not (module == "assert" and task["name"].startswith(EVALUATED_ASSERTS)) \
                and not (module == "set_fact" and task["name"].startswith(("Note whether this play runs", "Note that this play started"))):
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
                        ctx[k] = v if isinstance(v, bool) else render(v, tctx) == "True"
                    continue
                if module == "fail":
                    raise Fail(" ".join(render(task["fail"]["msg"], tctx).split()))
                result = act(host, task, module, tctx, remote=remote, fire=fire, check_mode=check_mode)
                if task.get("changed_when") is False:
                    result = dict(result, changed=False)
                if "register" in task:
                    ctx[task["register"]] = result
                if result.get("changed"):
                    host.changed.append(task["name"])
                if module == "command" and not result.get("skipped"):
                    seen = dict(tctx, **({task["register"]: result} if "register" in task else {}))
                    if truth(task["failed_when"], seen) if "failed_when" in task else result.get("rc", 0) != 0:
                        raise Fail(f"{task['name']}: command failed with rc {result.get('rc')}")
            except Fail as exc:
                return host, None, str(exc)
    if host.pending_delete:  # the rollback service finishes its work after the play is done
        host.table, host.enabled, host.active, host.pending_delete = None, False, False, False
        host.event("rollback-delete-landed")
    return host, None, None


def act(host, task, module, ctx, *, remote, fire, check_mode):
    spec = task[module]
    skipped = {"changed": False, "skipped": True}
    if check_mode and module in ("command", "script", "systemd", "file") and task.get("check_mode") is not False:
        return skipped  # a command task is skipped in check mode unless it says check_mode: false
    if module == "template":
        dest = render(spec["dest"], ctx)
        content = "new" if spec["src"].endswith("skhostfw.nft.j2") else "unit"
        changed = host.files.get(dest) != content
        if check_mode or task.get("check_mode") is True:  # a forced check-mode template never writes
            host.event("diff", dest)
        else:
            host.files[dest] = content
            host.event("write", dest)
        return {"changed": changed}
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
        if host.timer and fire == "early":  # the timer fires before the host confirmed: disable the unit, delete the table
            host.timer, host.table, host.enabled, host.active = False, None, False, False
            host.event("rollback-fired")
        return {"changed": False}
    if module == "script":  # the address-overlap probe: it reads the host and reports nothing here
        return {"changed": False, "rc": 0, "stdout": ""}
    if module == "command":
        return command(host, " ".join(render(spec if isinstance(spec, str) else spec["cmd"], ctx).split()), fire)
    raise AssertionError(f"the simulator does not know the module {module!r} (task {task['name']!r})")


def command(host, cmd, fire=False):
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
        if not host.timer:  # the timer fired and was collected (RemainAfterElapse=no): "Unit not loaded"
            host.event("cancel", "gone")
            return dict(ok, rc=5, changed=False)
        if host.timer and fire == "late":  # the service had already started: stopping the timer does not stop it
            host.service, host.pending_delete = "active", True
            host.event("rollback-service-started")
        host.timer = False
        host.event("cancel")
        return ok
    if cmd == SERVICE_CHECK:
        host.event("service-check", host.service)
        return dict(ok, stdout=host.service, changed=False)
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


FRESH = dict(live=None, table=None, enabled=False)
RERUN = dict(live="old", table="old", enabled=True)
STATES = pytest.mark.parametrize("host_state", [FRESH, RERUN], ids=["first-install", "rerun"])


# ---- the tag model is Ansible's ---------------------------------------------------------------------

def _mini_tasks_play(tmp_path):
    tasks = []
    for i, t in enumerate(PLAY["pre_tasks"] + PLAY["tasks"]):
        item = {"name": f"{i:03d} {t['name']}", "debug": {"msg": "x"}}
        if "tags" in t:
            item["tags"] = t["tags"]
        tasks.append(item)
    (tmp_path / "list.yml").write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": tasks}]))
    return [t.get("tags") for t in PLAY["pre_tasks"] + PLAY["tasks"]]


COMBOS = [
    (["all"], []), (["all"], ["post-deploy"]), (["tagged"], ["post-deploy"]), (["all", "config"], ["post-deploy"]),
    (["config"], []), (["units"], []), (["tagged"], []), (["untagged"], []), (["all"], ["tagged"]),
    (["all"], ["all"]), (["config", "units"], ["units"]), (["post-deploy"], []), (["all"], ["always"]),
    (["tagged"], ["units"]), (["untagged", "config"], []), (["all", "tagged"], ["config"]),
]


@pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")
def test_model_tag_selection_matches_real_ansible(tmp_path):
    tags = _mini_tasks_play(tmp_path)
    (tmp_path / "ansible.cfg").write_text("")
    for run, skip in COMBOS:
        args = ["ansible-playbook", "-i", "localhost,", "list.yml", "--list-tasks", "--tags", ",".join(run)]
        if skip:
            args += ["--skip-tags", ",".join(skip)]
        out = subprocess.run(args, cwd=tmp_path, capture_output=True, text=True,
                             env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg")})
        assert out.returncode == 0, out.stderr
        listed = {int(m.group(1)) for m in re.finditer(r"^\s+(\d{3}) ", out.stdout, re.M)}
        expected = {i for i, t in enumerate(tags) if selected(t, run, skip)}
        assert listed == expected, (run, skip, sorted(listed ^ expected))


def test_model_tag_selection_rules():
    assert selected(["units"], ["all"], ["post-deploy"])
    assert not selected(["units", "post-deploy"], ["all"], ["post-deploy"])
    assert selected(["units"], ["tagged"], [])          # --tags tagged runs every tagged task
    assert not selected([], ["tagged"], [])
    assert selected(["units"], ["all", "config"], [])   # `all` anywhere in the list runs everything
    assert selected(None, ["all", "config"], [])
    assert selected(["always"], ["config"], [])
    assert not selected(["always"], ["config"], ["always"])
    assert not selected(["config"], ["all"], ["all"]) and selected(["always"], ["all"], ["all"])


# ---- a full run, first install and rerun ------------------------------------------------------------

@pytest.mark.parametrize("remote", [True, False], ids=["remote", "local"])
@STATES
def test_full_run_loads_from_staging_and_moves_to_live_only_after_confirmation(host_state, remote):
    host, refused, failed = simulate(partial_ok=None, remote=remote, **host_state)
    assert refused is None and failed is None
    # end state: the confirmed ruleset is live, loaded and enabled; no staging file is left behind
    assert host.files[LIVE] == "new" and STAGED not in host.files
    assert host.table == "new" and host.enabled and host.active and not host.timer
    live_writes = [i for i, e in enumerate(host.events) if e == ("write", LIVE)]
    assert len(live_writes) == 1
    at = live_writes[0]
    before = host.events[:at]
    assert ("write", STAGED) in before
    assert ("load", STAGED) in before and ("load", LIVE) not in host.events
    assert ("table-check", "found") in before
    assert (("cancel", "") in before) == remote
    assert (("arm", "") in before) == remote
    assert (("service-check", "inactive") in before) == remote
    if remote:
        order = [host.events.index(e) for e in
                 [("write", STAGED), ("arm", ""), ("load", STAGED), ("ping", ""), ("cancel", ""),
                  ("service-check", "inactive"), ("table-check", "found"), ("move", LIVE)]]
        assert order == sorted(order)
    # the unit is enabled only once the live file exists, and re-aligned from it afterwards
    assert host.events.index(("enable", "")) > at
    assert host.events.index(("unit-load", LIVE)) > host.events.index(("enable", ""))


@STATES
def test_the_live_delta_task_never_writes_and_reports_the_real_change(host_state):
    # a forced check-mode template aimed at the live path: it never writes, and `--check --diff` still
    # shows what would change there
    host, _, _ = simulate(partial_ok=None, remote=False, **host_state)
    assert ("diff", LIVE) in host.events
    assert [e for e in host.events if e == ("write", LIVE)] == [("write", LIVE)]  # only the move
    delta = host.registers["skhostfw_ruleset_delta"]
    assert delta["changed"] is True  # first install: nothing live; rerun with "old": a different ruleset
    # the staging render never reports a change (it is rewritten every run): the delta does
    assert host.registers["skhostfw_ruleset"]["changed"] is False


def test_a_rerun_with_nothing_to_change_reports_the_render_as_unchanged():
    # the live file already holds this ruleset: no render task reports a change
    host, refused, failed = simulate(partial_ok=None, remote=False, live="new", table="new", enabled=True)
    assert refused is None and failed is None
    assert host.registers["skhostfw_ruleset"]["changed"] is False
    assert host.registers["skhostfw_ruleset_delta"]["changed"] is False


def test_the_move_is_not_a_reported_change():
    # the delta task carries the real change: a rerun with nothing to change reports no render, delta or move
    move = next(t for t in PLAY["tasks"] if t["name"].startswith("Move the confirmed ruleset"))
    assert move["changed_when"] is False
    host, refused, failed = simulate(partial_ok=None, remote=True, live="new", table="new", enabled=True)
    assert refused is None and failed is None and ("move", LIVE) in host.events
    assert not [n for n in host.changed if n.startswith(("Move the confirmed", "Render the ruleset", "Show what the ruleset"))]
    # a real change shows on the delta task, once
    host, _, _ = simulate(partial_ok=None, remote=True, **RERUN)
    assert [n for n in host.changed if n.startswith("Show what the ruleset")] and not [n for n in host.changed if n.startswith("Move")]


def test_check_diff_run_shows_the_delta_and_changes_nothing():
    host, refused, failed = simulate(partial_ok=None, remote=True, check_mode=True, **RERUN)
    assert refused is None and failed is None
    assert sorted(e for e in host.events if e[0] != "ping") == sorted([("diff", STAGED), ("diff", LIVE), ("diff", UNIT)])
    assert host.files == {LIVE: "old"} and host.table == "old"
    assert host.registers["skhostfw_ruleset_delta"]["changed"] is True


def test_rerun_keeps_the_old_live_file_until_the_new_ruleset_is_confirmed():
    host, _, failed = simulate(partial_ok=None, remote=True, fire="early", **RERUN)
    assert failed and "rollback timer fired before this host confirmed" in failed
    assert host.files[LIVE] == "old" and ("write", LIVE) not in host.events  # never replaced
    assert STAGED in host.files  # kept for the operator, never loaded again
    assert host.table is None and not host.enabled and not host.timer  # the rollback undid the load, as designed


def test_first_install_with_a_rollback_that_fires_leaves_no_live_file():
    host, _, failed = simulate(partial_ok=None, remote=True, fire="early", **FRESH)
    assert failed and "NO firewall" in failed
    assert LIVE not in host.files and not host.enabled and host.table is None


@STATES
def test_a_rollback_service_that_started_before_the_cancel_fails_the_host(host_state):
    # L5: stopping the timer does not stop a service that already started; its table delete lands after
    # the table check, so without the service check the move and the enable would run on a host that
    # then loses its table
    host, refused, failed = simulate(partial_ok=None, remote=True, fire="late", **host_state)
    assert refused is None and failed and "skhostfw-rollback.service started" in failed
    assert ("service-check", "active") in host.events
    assert "move" not in host.kinds() and "enable" not in host.kinds() and ("write", LIVE) not in host.events
    assert host.files.get(LIVE) == host_state["live"]


@STATES
def test_a_rollback_that_already_fired_still_ends_in_the_explained_failure(host_state):
    # the timer fired and finished before the cancel: `systemctl stop` finds no unit and exits 5. That must
    # not end the run with a bare error; the table check says what happened
    host, refused, failed = simulate(partial_ok=None, remote=True, fire="early", **host_state)
    assert refused is None and "rollback timer fired before this host confirmed" in failed and "NO firewall" in failed
    assert ("cancel", "gone") in host.events and ("table-check", "missing") in host.events
    assert host.files.get(LIVE) == host_state["live"]


def test_without_failed_when_5_the_fired_rollback_dies_with_a_bare_error():
    cancel = next(t for t in PLAY["tasks"] if t["name"].startswith("Cancel the rollback"))
    assert cancel["failed_when"] == "skhostfw_cancel.rc | default(0) | int not in [0, 5]"
    tasks = [{k: v for k, v in t.items() if k != "failed_when"} if t is cancel else t for t in PLAY["tasks"]]
    host, refused, failed = simulate(partial_ok=None, remote=True, fire="early", play=dict(PLAY, tasks=tasks), **RERUN)
    assert "Cancel the rollback" in failed and "NO firewall" not in failed


def test_without_the_service_check_a_late_rollback_goes_unnoticed():
    # the test has teeth: drop the two tasks and the run ends "ok" with no table
    play = dict(PLAY, tasks=[t for t in PLAY["tasks"] if "rollback service" not in t["name"]])
    assert len(play["tasks"]) == len(PLAY["tasks"]) - 2
    host, refused, failed = simulate(partial_ok=None, remote=True, fire="late", play=play, **RERUN)
    assert refused is None and failed is None and host.table is None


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
    assert not [e for e in host.events if e[0] in ("write", "load", "arm", "diff")]


# ---- every tag combination ---------------------------------------------------------------------------

RUN_TAGS = ["config", "units", "packages", "post-deploy", "all", "tagged"]
SKIP_TAGS = ["config", "units", "post-deploy", "all", "tagged", "untagged"]


def tag_combinations():
    def subsets(universe, empty):
        for n in range(0 if empty else 1, len(universe) + 1):
            for c in itertools.combinations(universe, n):
                yield sorted(c)
    for run in subsets(RUN_TAGS, empty=False):
        for skip in subsets(SKIP_TAGS, empty=True):
            yield run, skip


def would_load_unrendered(run, skip):
    return selected(["units"], run, skip) and not selected(["config"], run, skip)


def violations(host, refused, failed, *, remote, fire, previous_live, run, skip):
    out = []
    # 0. a refused run changed nothing, and only the render-before-load refusal exists once partial_ok is set
    if refused and host.events:
        out.append("a refused run changed the host")
    if bool(refused) != would_load_unrendered(run, skip):
        out.append(f"refusal mismatch (refused={bool(refused)})")
    if failed and "staged ruleset was not rendered" in failed:
        out.append("the backstop fired: the pre-task refusal missed a combination")
    # 1. the live path is written only by the move, after the load, the cancel (remote), the service check
    #    (remote) and a table check that found the table
    for i, (kind, detail) in enumerate(host.events):
        if kind == "write" and detail == LIVE:
            before = host.events[:i]
            if ("load", STAGED) not in before:
                out.append("live written before the staged load")
            if remote and ("cancel", "") not in before:
                out.append("live written before the cancel")
            if remote and ("service-check", "inactive") not in before:
                out.append("live written without a clean rollback-service check")
            if ("table-check", "found") not in before:
                out.append("live written before a table check that found the table")
    if any(k == "write" and d == LIVE for k, d in host.events) and ("move", LIVE) not in host.events:
        out.append("live written by something other than the move")
    # 2. an unconfirmed run leaves the ruleset the host had
    if ("write", LIVE) not in host.events and host.files.get(LIVE) != previous_live:
        out.append("live file changed without a confirmed move")
    # 3. a load that is followed by no table check, or by no table, and no error is the silent loss
    loaded = first_index(host, "load") is not None
    clean = refused is None and failed is None
    if loaded and clean and host.table is None:
        out.append("loaded, then no table and no error")
    if loaded and clean and first_index(host, "table-check") is None:
        out.append("loaded and finished without a table check")
    if clean and remote and first_index(host, "cancel") is not None and host.service != "inactive":
        out.append("a started rollback service went unnoticed")
    # 4. the load is always armed first on a remote run
    if loaded and remote and (first_index(host, "arm") is None or first_index(host, "arm") > first_index(host, "load")):
        out.append("loaded with no rollback armed first")
    # 5. the unit is never enabled for boot without a live file to load
    if host.enabled and LIVE not in host.files:
        out.append("unit enabled with no live rules file")
    # 6. a failure must be a message, never an undefined variable
    if failed and "undefined" in failed and not ("'fw' is undefined" in failed and not selected(["always"], run, skip)):
        out.append(f"undefined variable: {failed}")
    return out


FIRES = [(True, False), (True, "early"), (True, "late"), (False, False)]


@pytest.mark.parametrize("remote, fire", FIRES, ids=["remote-quiet", "remote-fires-early", "remote-fires-late", "local"])
@STATES
def test_no_tag_combination_writes_live_before_a_confirmed_load(host_state, remote, fire):
    seen = {"ran": 0, "refused": 0, "failed": 0, "ok": 0}
    problems = []
    for run, skip in tag_combinations():
        host, refused, failed = simulate(run, skip, partial_ok=True, remote=remote, fire=fire, **host_state)
        found = violations(host, refused, failed, remote=remote, fire=fire, previous_live=host_state["live"],
                           run=run, skip=skip)
        if found:
            problems.append((run, skip, found, refused or failed))
        seen["ran"] += 1
        seen["refused" if refused else "failed" if failed else "ok"] += 1
    assert seen["ran"] == 63 * 64
    assert not problems, (len(problems), problems[:4])
    assert seen["ok"] and seen["refused"]  # the sweep reaches all three outcomes
    assert seen["failed"] or fire is False


def test_the_sweep_catches_the_post_deploy_bypass():
    # M1: with the table check and its failure tagged post-deploy as well, `--tags tagged` or
    # `--tags all,config` plus `--skip-tags post-deploy` load without checking
    tasks = [dict(t, tags=["units", "post-deploy"]) if t["name"].startswith(("Look for the table", "Fail the host when the rollback fired")) else t
             for t in PLAY["tasks"]]
    weak = dict(PLAY, tasks=tasks)
    for run in (["tagged"], ["all", "config"], ["all"]):
        host, refused, failed = simulate(run, ["post-deploy"], partial_ok=True, remote=True, fire="early", play=weak, **RERUN)
        found = violations(host, refused, failed, remote=True, fire="early", previous_live="old", run=run, skip=["post-deploy"])
        assert "loaded, then no table and no error" in found, (run, found)


def test_a_partial_run_is_still_refused_without_partial_ok():
    for run, skip in tag_combinations():
        host, refused, failed = simulate(run, skip, partial_ok=None, **FRESH)
        # `--skip-tags tagged` (or `always`) skips the always-tagged refusal itself; the units step is
        # skipped with it, so only an untagged directory task is left (and `fw` is undefined: a failure)
        partial = (run != ["all"] or skip) and selected(["always"], run, skip)
        assert bool(refused) == bool(partial), (run, skip)
        if partial:
            assert "skhostfw must run whole" in refused
            assert host.events == []  # nothing happened on the host


@STATES
def test_skip_post_deploy_loads_and_still_checks_the_table(host_state):
    # SE-17: the table check no longer hides behind post-deploy, so the old hazard (a rollback that
    # fired early, no firewall, no error) ends in a failure whatever the tag form
    for run in (["all"], ["tagged"], ["all", "config"], ["units", "config"]):
        host, refused, failed = simulate(run, ["post-deploy"], partial_ok=True, remote=True, fire="early", **host_state)
        assert refused is None and failed and "rollback timer fired before this host confirmed" in failed, run
        assert host.files.get(LIVE) == host_state["live"]
    host, refused, failed = simulate(["all"], ["post-deploy"], partial_ok=True, remote=True, **host_state)
    assert refused is None and failed is None and host.files[LIVE] == "new" and host.table == "new"
    assert ("table-check", "found") in host.events


@STATES
def test_units_without_config_is_refused_before_the_host_is_touched(host_state):
    # L3: the refusal is a pre-task, so a refused run does not even re-render the unit or reload systemd
    for run, skip in ((["units"], []), (["all"], ["config"]), (["tagged"], ["config"]), (["units", "post-deploy"], [])):
        host, refused, failed = simulate(run, skip, partial_ok=True, remote=True, **host_state)
        assert failed is None and refused and "without rendering them" in refused, (run, skip)
        assert host.events == [] and host.table == host_state["table"] and not host.timer


def test_skip_always_fails_loudly_before_changing_the_host():
    # the vault and defaults tasks are `always`: without them nothing can run, and Ansible says so
    host, refused, failed = simulate(["all"], ["always"], partial_ok=True, remote=True, **RERUN)
    assert refused is None and failed and "'fw' is undefined" in failed
    assert host.events == [] and host.files == {LIVE: "old"}


def test_config_alone_renders_to_staging_and_changes_nothing_else():
    host, refused, failed = simulate(["config"], [], partial_ok=True, **RERUN)
    assert refused is None and failed is None
    assert sorted(e for e in host.events if e[0] == "write") == [("write", STAGED)]
    assert host.files[LIVE] == "old" and host.table == "old"


def test_the_remote_note_is_defined_whatever_the_tags():
    # SE-17 (1): with the note tagged only `config`, `--tags units` died on an undefined variable
    note = next(t for t in PLAY["pre_tasks"] if t["name"].startswith("Note whether this play runs over a remote connection"))
    assert note["tags"] == ["always"]
    for run, skip in tag_combinations():
        host, refused, failed = simulate(run, skip, partial_ok=True, remote=True, **RERUN)
        # only `fw` may be undefined, and only when the always-tagged vault tasks are skipped
        assert not (failed and "undefined" in failed and not ("'fw' is undefined" in failed and not selected(["always"], run, skip))), (run, skip, failed)


# ---- --start-at-task ---------------------------------------------------------------------------------

def test_start_at_task_is_refused_wherever_it_lands():
    # --start-at-task skips every task before the named one, always-tagged ones included: the vault would
    # not load and the role defaults (SSH only) would apply, dropping the instance's ports
    names = [t["name"] for t in PLAY["pre_tasks"] + PLAY["tasks"]]
    assert names[0].startswith("Note that this play started at its first task")
    for state, quirk in itertools.product((FRESH, RERUN), (False, True)):
        host, refused, failed = simulate(partial_ok=None, start_at=names[0], skip_pre_tasks_after_start=quirk, **state)
        assert refused is None and failed is None and host.files[LIVE] == "new"
        for name in names[1:]:
            host, refused, failed = simulate(partial_ok=None, start_at=name, skip_pre_tasks_after_start=quirk, **state)
            assert refused or failed, (name, quirk)  # never a silent run on defaults
            assert host.events == [] and host.files.get(LIVE) == state["live"], (name, quirk)
    # the one place the loud failure is the guard itself: starting right at the defaults
    _, refused, _ = simulate(partial_ok=None, start_at="Load the skhostfw defaults", **RERUN)
    assert refused and "--start-at-task" in refused


# ---- SE-17 (2): check mode ---------------------------------------------------------------------------

READ_ONLY = ("Check where the tailnet-only SSH connection comes in (remote runs)",
             "Read the Tailscale state (only when SSH is limited to the tailnet)")


def test_only_the_two_read_only_guards_run_in_check_mode_and_one_template_is_forced_into_it():
    tasks = PLAY["pre_tasks"] + PLAY["tasks"]
    off = sorted(t["name"] for t in tasks if t.get("check_mode") is False)
    assert off == sorted(READ_ONLY)
    forced = [t["name"] for t in tasks if t.get("check_mode") is True]
    assert len(forced) == 1 and forced[0].startswith("Show what the ruleset changes at the live path")
    for t in tasks:  # the table check must keep its normal check-mode behaviour, or --check would run it for real
        if t["name"].startswith(("Look for the table", "Load the staged", "Move the confirmed", "Read whether the rollback service")):
            assert "check_mode" not in t


def test_check_run_with_tailnet_only_ssh_is_not_refused():
    vault = {"TAILNET_ENABLED": True, "SSH_ALLOW_FROM": "tailnet"}
    host, refused, failed = simulate(partial_ok=None, remote=True, check_mode=True, vault=vault, **RERUN)
    assert refused is None and failed is None
    assert not [e for e in host.events if e[0] not in ("ping", "diff")]  # --check changed nothing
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


# ---- static shape ------------------------------------------------------------------------------------

def test_only_the_move_writes_the_live_path_and_the_delta_task_is_forced_into_check_mode():
    delta = 0
    for task in PLAY["pre_tasks"] + PLAY["tasks"]:
        module = module_of(task)
        spec = task[module]
        if module == "template" and spec["dest"] == "{{ skhostfw_rules }}":
            # the one allowed exception: it never writes (check_mode: true is forced), it only gives
            # `--check --diff` the real delta against the live file
            # no `diff: true`: that prints the whole ruleset on every plain run (allowed CIDRs, ports, interfaces
            # into job logs); `--diff` and `--check --diff` still show the delta without it
            assert task["check_mode"] is True and "diff" not in task and "validate" not in spec
            assert task["name"].startswith("Show what the ruleset changes at the live path")
            delta += 1
        if module == "command" and isinstance(spec, str) and "skhostfw_rules }}" in spec:
            assert task["name"].startswith("Move the confirmed ruleset"), task["name"]
            assert spec == "mv -f {{ skhostfw_rules_staged }} {{ skhostfw_rules }}"
    assert delta == 1
    assert PLAY["vars"]["skhostfw_rules_staged"].startswith(PLAY["vars"]["skhostfw_rules"] + ".")
    render_task = next(t for t in PLAY["tasks"] if t["name"].startswith("Render the ruleset to the staging path"))
    assert render_task["changed_when"] is False and render_task["diff"] is False


def test_the_table_check_and_its_failure_are_not_under_post_deploy():
    for name in ("Look for the table", "Fail the host when the rollback fired"):
        task = next(t for t in PLAY["tasks"] if t["name"].startswith(name))
        assert task["tags"] == ["units"], name
    post = [t["name"] for t in PLAY["tasks"] if "post-deploy" in (t.get("tags") or [])]
    assert post and all(n.startswith(("Read whether nftables", "Count flush", "Warn", "Read the UFW")) for n in post), post


def test_three_env_plays_stay_identical_apart_from_env():
    texts = {e: (ROLE / f"deploy_skhostfw-{e}.yml").read_text() for e in ("dev", "staging", "prod")}
    for e, t in texts.items():
        assert t.replace(f"env: {e}", "env: X") == texts["prod"].replace("env: prod", "env: X")


# ---- real Ansible -------------------------------------------------------------------------------------

needs_ansible = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")


def _ansible(tmp_path, *args, play="play.yml", cfg=""):
    (tmp_path / "ansible.cfg").write_text(cfg)
    return subprocess.run(["ansible-playbook", "-i", "localhost,", play, *args], cwd=tmp_path, capture_output=True, text=True,
                          env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "ANSIBLE_CONFIG": str(tmp_path / "ansible.cfg")})


def _mini_play(tmp_path, pre_names, extra_tasks=()):
    pre = [t for t in PLAY["pre_tasks"] if t["name"].startswith(pre_names)]
    assert len(pre) == len(pre_names)
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
             "vars": {"fw": {"STATE": "present"}}, "pre_tasks": pre,
             "tasks": [{"name": "reached", "debug": {"msg": "REACHED"}, "tags": ["config"]}, *extra_tasks]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play))


@needs_ansible
def test_real_ansible_accepts_a_whole_run_and_refuses_partial_ones(tmp_path):
    _mini_play(tmp_path, ("Refuse a partial run",))
    assert "REACHED" in _ansible(tmp_path).stdout
    out = _ansible(tmp_path, "--tags", "config")
    assert out.returncode != 0 and "skhostfw must run whole" in out.stdout
    out = _ansible(tmp_path, "--tags", "config", "-e", "skhostfw_partial_ok=true")
    assert out.returncode == 0 and "REACHED" in out.stdout


@needs_ansible
@pytest.mark.parametrize("cfg", ["[tags]\nskip = some_tag\n", "[tags]\nrun = config\n"], ids=["skip-list", "run-list"])
def test_real_ansible_a_tags_list_in_ansible_cfg_makes_the_play_refuse_every_run(tmp_path, cfg):
    # SE-17 (4): the README says so; this is the proof that it is true
    _mini_play(tmp_path, ("Refuse a partial run",))
    out = _ansible(tmp_path, cfg=cfg)
    assert out.returncode != 0 and "skhostfw must run whole" in out.stdout
    out = _ansible(tmp_path, "-e", "skhostfw_partial_ok=true", cfg=cfg)
    assert out.returncode == 0 and "REACHED" in out.stdout


@needs_ansible
@pytest.mark.parametrize("args, refused", [
    (["--tags", "units"], True),
    (["--tags", "tagged", "--skip-tags", "config"], True),
    (["--tags", "all,config", "--skip-tags", "config"], True),
    (["--tags", "units,config"], False),
    (["--tags", "all", "--skip-tags", "post-deploy"], False),
    (["--tags", "tagged", "--skip-tags", "post-deploy"], False),
    (["--tags", "config"], False),
], ids=lambda v: " ".join(v) if isinstance(v, list) else str(v))
def test_real_ansible_refuses_units_without_config_before_anything_runs(tmp_path, args, refused):
    _mini_play(tmp_path, ("Refuse a run that loads rules without rendering them",),
               extra_tasks=[{"name": "unit step", "debug": {"msg": "UNITS-RAN"}, "tags": ["units"]}])
    out = _ansible(tmp_path, *args, "-e", "skhostfw_partial_ok=true")
    if refused:
        assert out.returncode != 0 and "ERROR: this run would load rules" in out.stdout and "UNITS-RAN" not in out.stdout
    else:
        assert out.returncode == 0 and "ERROR: this run would load rules" not in out.stdout


@needs_ansible
def test_real_ansible_the_remote_note_exists_for_a_units_only_task(tmp_path):
    # L1: behaviour, not YAML. A task that reads skhostfw_remote under `--tags units` needs the note to run.
    note = next(t for t in PLAY["pre_tasks"] if t["name"].startswith("Note whether this play runs over a remote connection"))
    use = {"name": "reads the note", "debug": {"msg": "REMOTE={{ skhostfw_remote | bool }}"},
           "when": "skhostfw_remote | bool", "tags": ["units"]}

    def run(tags):
        play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
                 "pre_tasks": [dict(note, tags=tags)], "tasks": [use]}]
        (tmp_path / "play.yml").write_text(yaml.safe_dump(play))
        return _ansible(tmp_path, "--tags", "units", "-e", "skhostfw_assume_remote=true")

    out = run(note["tags"])
    assert out.returncode == 0 and "REMOTE=True" in out.stdout
    out = run(["config"])  # the old tag: the variable is undefined
    assert out.returncode != 0 and "skhostfw_remote" in out.stdout and "undefined" in out.stdout


@needs_ansible
def test_real_ansible_check_diff_shows_the_live_delta_and_a_noop_rerun_is_unchanged(tmp_path):
    # M3: the two render tasks of the real play, aimed at a temporary directory
    names = ("Render the ruleset to the staging path", "Show what the ruleset changes at the live path")
    tasks = []
    for name in names:
        task = dict(next(t for t in PLAY["tasks"] if t["name"].startswith(name)))
        spec = dict(task["template"])
        spec["src"] = str(ROLE / "src/config/skhostfw/skhostfw.nft.j2")
        for key in ("owner", "group", "validate"):
            spec.pop(key, None)
        task["template"] = spec
        task["tags"] = []
        task.pop("when")
        tasks.append(task)
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
             "vars": {**PLAY["vars"], "fw": {**DEFAULTS},
                      "skhostfw_rules": str(tmp_path / "live.nft"), "skhostfw_rules_staged": str(tmp_path / "live.nft.staged")},
             "tasks": tasks}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play))

    def status(out):
        blocks = {}
        for m in re.finditer(r"^TASK \[(.*?)\] \**\n(.*?)(?=^TASK |^PLAY RECAP)", out.stdout, re.M | re.S):
            blocks[m.group(1)] = m.group(2)
        first = lambda n: next(v for k, v in blocks.items() if k.startswith(n))
        return first(names[0]), first(names[1])

    # a plain run (no --diff) prints no ruleset line: allowed CIDRs, ports and interfaces stay out of job logs
    plain = _ansible(tmp_path)
    assert plain.returncode == 0 and "table inet skhostfw" not in plain.stdout and "tcp dport" not in plain.stdout
    assert not re.search(r"^\+", plain.stdout, re.M) and "--- before" not in plain.stdout
    (tmp_path / "live.nft.staged").unlink()
    # first run, nothing live: the staged file is written and reported unchanged, the live file is not
    # written, and --diff shows the whole new ruleset once, on the delta task only
    out = _ansible(tmp_path, "--diff")
    staged, delta = status(out)
    assert out.returncode == 0
    assert staged.startswith("ok:") and "+table inet skhostfw" not in staged
    assert delta.lstrip().startswith("--- before") and "+table inet skhostfw" in delta and "\nchanged:" in delta
    assert (tmp_path / "live.nft.staged").exists() and not (tmp_path / "live.nft").exists()
    # the move happened: a rerun reports both as ok
    shutil.copy(tmp_path / "live.nft.staged", tmp_path / "live.nft")
    staged, delta = status(_ansible(tmp_path, "--diff"))
    assert staged.startswith("ok:") and delta.startswith("ok:")
    # a live file that differs by one line: --check --diff shows only that delta and writes nothing
    (tmp_path / "live.nft").write_text((tmp_path / "live.nft").read_text() + "# stale\n")
    before = (tmp_path / "live.nft").read_text()
    staged, delta = status(_ansible(tmp_path, "--check", "--diff"))
    assert "-# stale" in delta and "+table inet skhostfw" not in delta and "\nchanged:" in delta
    assert staged.startswith("ok:")
    assert (tmp_path / "live.nft").read_text() == before


@needs_ansible
def test_real_ansible_start_at_task_is_refused_unless_it_starts_at_the_first_task(tmp_path):
    first = next(t for t in PLAY["pre_tasks"] if t["name"].startswith("Note that this play started"))
    guard = next(t for t in PLAY["pre_tasks"] if t["name"].startswith("Refuse a run that did not start at the first task"))
    vault = {"name": "Load the vault", "debug": {"msg": "VAULT-LOADED"}, "tags": ["always"]}
    merge = {"name": "Merge", "set_fact": {"fw": {"STATE": "present"}}, "tags": ["always"]}
    reads_fw = {"name": "reached", "debug": {"msg": "REACHED-{{ 1 + 1 }}"}, "when": "fw.STATE == 'present'"}
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "pre_tasks": [first, vault, merge, guard],
             "tasks": [reads_fw]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play))
    out = _ansible(tmp_path)
    assert out.returncode == 0 and "VAULT-LOADED" in out.stdout and "REACHED-2" in out.stdout
    # whichever way this ansible-core treats the rest of the pre-tasks (2.20 drops them, so `fw` is undefined;
    # older ones carry on and the guard stops the run) the run stops loudly before the task that reads the vault
    for start in ("Load the vault", "Merge"):
        out = _ansible(tmp_path, "--start-at-task", start)
        assert out.returncode != 0 and "REACHED-2" not in out.stdout, start
        assert "--start-at-task" in out.stdout or "'fw' is undefined" in out.stdout, start
    out = _ansible(tmp_path, "--start-at-task", first["name"])
    assert out.returncode == 0 and "REACHED-2" in out.stdout


def test_readme_documents_the_ansible_cfg_tag_lists_and_the_staged_ordering():
    readme = (ROLE / "README.md").read_text()
    flat = " ".join(readme.split())
    assert "`[tags]`" in readme and "ansible.cfg" in readme and "ANSIBLE_SKIP_TAGS" in readme
    assert "refuse every run" in flat
    assert "skhostfw.nft.staged" in readme
    # an interrupted run: the new rules run, the old confirmed set stays on disk and at boot
    assert "interrupted after the cancel" in flat and "a rerun fixes it" in flat.lower()
    assert "skhostfw-rollback.service" in readme
    assert "--check --diff" in readme
    assert "--start-at-task" in readme and "exits 5" in flat
    assert "--skip-tags post-deploy" not in readme.replace("`--skip-tags post-deploy` no longer", "")

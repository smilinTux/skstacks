"""skhub.DEMO_FILES: false empties skeletondirectory and templatedirectory so new
Nextcloud accounts start without the demo files (manual, sample photos, Templates
folder). The default (true) must leave both settings alone, so estates that did not
opt in keep upstream behaviour. It was first applied live by hand on one estate; this
carries it into the framework so the next deploy does not undo it.

The when: expression is evaluated with Jinja2 (Ansible's own templating engine, with
the bool filter and the default filter's undefined handling reproduced), and the
shell body is run against a fake docker that stores occ system config in a file, so
both the gate and the idempotency are exercised, not just grepped.
"""
import os
import pathlib
import stat
import subprocess
import textwrap

import jinja2
import pytest
import yaml

SKHUB = pathlib.Path(__file__).resolve().parents[1] / "ansible/optional/skhub"
PLAYBOOKS = sorted(SKHUB.glob("deploy_skhub-*.yml"))
TASK = "Turn off Nextcloud demo files for new accounts (DEMO_FILES false)"
KEYS = ("skeletondirectory", "templatedirectory")


def _tasks(playbook):
    plays = yaml.safe_load(playbook.read_text())
    return [t for play in plays for t in play.get("tasks", [])]


def _find(playbook):
    matches = [t for t in _tasks(playbook) if t.get("name") == TASK]
    assert len(matches) == 1, f"{playbook.name}: expected exactly one task named {TASK!r}, found {len(matches)}"
    return matches[0]


def _ansible_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("yes", "on", "1", "true", "y", "t")


def _env():
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined)
    env.filters["bool"] = _ansible_bool
    return env


def _gate(task, skhub, **extra):
    """Evaluate the task's when: with the container lookup satisfied."""
    expr = " ".join(str(task["when"]).split())
    ctx = {"skhub": skhub, "nextcloud_container": {"stdout": "abc123\n"}, **extra}
    return _env().from_string("{{ (" + expr + ") | string }}").render(ctx) == "True"


def test_all_three_envs_present():
    assert [p.name for p in PLAYBOOKS] == [
        "deploy_skhub-dev.yml",
        "deploy_skhub-prod.yml",
        "deploy_skhub-staging.yml",
    ]


@pytest.mark.parametrize("playbook", PLAYBOOKS, ids=lambda p: p.name)
def test_default_leaves_demo_files_alone(playbook):
    task = _find(playbook)
    assert _gate(task, {}) is False
    assert _gate(task, {"DEMO_FILES": True}) is False
    assert _gate(task, {"DEMO_FILES": "true"}) is False


@pytest.mark.parametrize("playbook", PLAYBOOKS, ids=lambda p: p.name)
def test_false_turns_demo_files_off(playbook):
    task = _find(playbook)
    assert _gate(task, {"DEMO_FILES": False}) is True
    assert _gate(task, {"DEMO_FILES": "false"}) is True


@pytest.mark.parametrize("playbook", PLAYBOOKS, ids=lambda p: p.name)
def test_inventory_fallback_for_vaulted_skhub_dict(playbook):
    """A vaulted skhub dict replaces a plain group_vars one, so instances set the
    top-level skhub_demo_files instead. skhub.DEMO_FILES still wins when set."""
    task = _find(playbook)
    assert _gate(task, {}, skhub_demo_files=False) is True
    assert _gate(task, {"DEMO_FILES": True}, skhub_demo_files=False) is False
    assert _gate(task, {"DEMO_FILES": False}, skhub_demo_files=True) is True


@pytest.mark.parametrize("playbook", PLAYBOOKS, ids=lambda p: p.name)
def test_task_is_best_effort_and_reports_changes(playbook):
    task = _find(playbook)
    assert task.get("ignore_errors") in (True, "yes", "true")
    assert "CHANGED:" in str(task.get("changed_when", ""))
    assert task.get("register") in str(task.get("changed_when", ""))


@pytest.mark.parametrize("playbook", PLAYBOOKS, ids=lambda p: p.name)
def test_task_never_deletes_config(playbook):
    shell = _find(playbook)["shell"]
    assert "config:system:delete" not in shell
    for key in KEYS:
        assert key in shell


def test_playbooks_carry_the_same_task():
    tasks = [_find(p) for p in PLAYBOOKS]
    assert all(t == tasks[0] for t in tasks)


# --- run the shell body against a fake docker/occ ----------------------------------

FAKE_DOCKER = textwrap.dedent(
    """\
    #!/usr/bin/env python3
    # fake: docker exec <id> php occ config:system:{get,set} KEY [--value=V]
    import json, os, sys
    store = os.environ["FAKE_OCC_STORE"]
    log = os.environ["FAKE_OCC_LOG"]
    cfg = json.load(open(store))
    args = sys.argv[1:]
    assert args[:2] == ["exec", "abc123"] and args[2:4] == ["php", "occ"], args
    cmd, key = args[4], args[5]
    with open(log, "a") as fh:
        fh.write(" ".join(args[4:]) + "\\n")
    if cmd == "config:system:get":
        if key not in cfg:
            sys.exit(1)
        print(cfg[key])
    elif cmd == "config:system:set":
        value = [a for a in args[6:] if a.startswith("--value=")][0][len("--value="):]
        cfg[key] = value
        json.dump(cfg, open(store, "w"))
        print(f"System config value {key} set to string {value}")
    else:
        sys.exit(2)
    """
)


def _run(tmp_path, playbook, config):
    import json

    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    docker = bindir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    store = tmp_path / "config.json"
    if not store.exists():
        store.write_text(json.dumps(config))
    log = tmp_path / "occ.log"
    log.write_text("")
    script = _env().from_string(_find(playbook)["shell"]).render(nextcloud_container={"stdout": "abc123\n"})
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_OCC_STORE": str(store), "FAKE_OCC_LOG": str(log)}
    res = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
    return res, json.loads(store.read_text()), log.read_text()


@pytest.mark.parametrize("playbook", PLAYBOOKS, ids=lambda p: p.name)
def test_unset_keys_are_set_empty_then_second_run_is_ok(tmp_path, playbook):
    res, cfg, log = _run(tmp_path, playbook, {})
    assert res.returncode == 0, res.stderr
    assert cfg == {"skeletondirectory": "", "templatedirectory": ""}
    assert res.stdout.count("CHANGED:") == 2

    res, cfg, log = _run(tmp_path, playbook, None)
    assert res.returncode == 0, res.stderr
    assert "CHANGED:" not in res.stdout
    assert res.stdout.count("OK:") == 2
    assert "config:system:set" not in log


@pytest.mark.parametrize("playbook", PLAYBOOKS, ids=lambda p: p.name)
def test_only_the_differing_key_is_changed(tmp_path, playbook):
    res, cfg, log = _run(
        tmp_path, playbook, {"skeletondirectory": "", "templatedirectory": "/var/www/html/core/skeleton/Templates"}
    )
    assert res.returncode == 0, res.stderr
    assert cfg == {"skeletondirectory": "", "templatedirectory": ""}
    assert "OK: skeletondirectory" in res.stdout
    assert "CHANGED: templatedirectory" in res.stdout
    assert "config:system:set skeletondirectory" not in log

"""Follow-ups to the error-pages source tag work (skfence, skfenceha deploy playbooks).

* skfence: the tasks that make `skfence_build_node` and the directories exist are tagged
  `always`, so a tag-limited run does not reach the stack template with an undefined variable.
* skfenceha: the Docker SDK is installed on the node that builds (the ACME master label
  holder), through an apt task delegated to it, the same package skstor installs.
* skfenceha: `--check` on a first deploy (no manager carries the label yet, because the label
  task is skipped in check mode) falls back to the selected manager instead of failing at the
  holder read; a real run still refuses.
"""
import json
import os
import pathlib
import shutil
import subprocess

import pytest
import yaml

CORE = pathlib.Path(__file__).resolve().parents[1] / "ansible/core"
ENVS = ["dev", "staging", "prod"]
needs_ansible = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")
HOLDER_TASK = "Find the ACME master label holder (error-pages is built there)"


def _walk(tasks, inherited=(), host=None):
    for t in tasks:
        tags = list(dict.fromkeys(list(inherited) + list(t.get("tags") or [])))
        delegate = t.get("delegate_to", host)
        if "block" in t:
            yield from _walk(t["block"], tags, delegate)
        else:
            yield {**t, "tags": tags, "delegate_to": delegate}


def _tasks(app, env):
    play = yaml.safe_load((CORE / app / f"deploy_{app}-{env}.yml").read_text())[-1]
    return list(_walk(play["tasks"]))


def _task(app, env, name):
    return next(t for t in _tasks(app, env) if t.get("name") == name)


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("name", ["Read this node's Swarm node ID (error-pages runs where it was built)",
                                  "Create the {{ app }} directories"])
def test_skfence_tasks_the_stack_depends_on_are_always_tagged(env, name):
    assert "always" in _task("skfence", env, name)["tags"]


@pytest.mark.parametrize("env", ENVS)
def test_skfenceha_installs_the_docker_sdk_on_the_label_holder_before_building(env):
    tasks = _tasks("skfenceha", env)
    names = [t.get("name") for t in tasks]
    sdk = next(t for t in tasks if "python3-docker" in str(t.get("apt", "")))
    assert sdk["apt"]["name"] == "python3-docker" and sdk["apt"]["state"] == "present"
    assert sdk["delegate_to"] == "{{ error_pages_label_holder.stdout | trim }}"
    assert "always" in sdk["tags"]
    assert names.index(sdk["name"]) < names.index("Build error-pages Docker image")


def _run_holder_read(tmp_path, env, check, labeled, pin=None):
    task = _task("skfenceha", env, HOLDER_TASK)
    task.pop("delegate_to", None)
    task["tags"] = []
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "docker"
    stub.write_text('#!/bin/sh\n' + ('echo true\n' if labeled else 'echo\n'))
    stub.chmod(0o755)
    inv = tmp_path / "inv.ini"
    inv.write_text("[managers]\nlocalhost ansible_connection=local\n")
    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False,
                                     "vars": {"target_manager_group": "managers", "selected_manager": "localhost",
                                              "skfenceha": {"ACME_MASTER_NODE": pin} if pin else {}},
                                     "tasks": [task, {"debug": {"var": "error_pages_label_holder.stdout"}}]}]))
    argv = ["ansible-playbook", "-i", str(inv), str(play)] + (["--check"] if check else [])
    return subprocess.run(argv, capture_output=True, text=True, timeout=180,
                          env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "ANSIBLE_NOCOLOR": "1",
                               "ANSIBLE_RETRY_FILES_ENABLED": "0"})


@needs_ansible
@pytest.mark.parametrize("env", ENVS)
def test_check_mode_on_a_first_deploy_falls_back_to_the_selected_manager(tmp_path, env):
    proc = _run_holder_read(tmp_path, env, check=True, labeled=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert '"error_pages_label_holder.stdout": "localhost"' in proc.stdout


@needs_ansible
@pytest.mark.parametrize("env", ENVS)
def test_a_real_run_still_refuses_when_no_manager_holds_the_label(tmp_path, env):
    proc = _run_holder_read(tmp_path, env, check=False, labeled=False)
    assert proc.returncode != 0
    assert "expected exactly one manager labeled traefik.acme.master=true" in proc.stdout + proc.stderr


@needs_ansible
@pytest.mark.parametrize("env", ENVS)
def test_a_labeled_holder_is_used_in_both_modes(tmp_path, env):
    for check in (True, False):
        proc = _run_holder_read(tmp_path / f"c{int(check)}", env, check=check, labeled=True) \
            if (tmp_path / f"c{int(check)}").mkdir() is None else None
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert '"error_pages_label_holder.stdout": "localhost"' in proc.stdout


@needs_ansible
@pytest.mark.parametrize("env", ENVS)
def test_check_mode_fallback_echoes_the_pin_when_acme_master_node_is_set(tmp_path, env):
    proc = _run_holder_read(tmp_path, env, check=True, labeled=False, pin="pinned-manager")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert '"error_pages_label_holder.stdout": "pinned-manager"' in proc.stdout

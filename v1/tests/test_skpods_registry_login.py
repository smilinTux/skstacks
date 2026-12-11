"""skpods: the private registry login reaches every swarm node, not only the manager.

The pre-pull (shared/tasks/prepull_images.yml) pulls the engine image on each
node that may run it, with that node's own docker login. With the login only
on the manager, a worker without one failed the pre-pull ("no basic auth
credentials", pods-dev 2026-12-05). The registry tasks of
tasks/engine_nextcloud.yml run here through REAL Ansible and bash, against a
fake `docker` that plays `docker node ls` and records each login.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")

TASKS = Path(__file__).resolve().parents[1] / "ansible" / "optional" / "skpods" / "tasks" / "engine_nextcloud.yml"
NAMES = (
    "Find the swarm nodes for the registry login (skpods.REGISTRY_LOGIN)",
    "Log in to the private image registry on every swarm node (skpods.REGISTRY_LOGIN)",
    "Report swarm nodes the registry login could not reach",
)
SECRET = "pull-token-not-on-the-command-line"

FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if args[:2] == ["node", "ls"]:
    print(open(os.environ["FAKE_NODES"]).read(), end="")
elif args[:1] == ["login"]:
    with open(os.environ["FAKE_LOGINS"], "a") as log:
        log.write(json.dumps({"argv": args, "stdin": sys.stdin.read()}) + "\n")
else:
    sys.exit("unexpected docker call: " + " ".join(args))
"""

NODES = "\n".join([
    "manager1 Ready Active",
    "worker1 Ready Active",
    "worker2 Ready Active",
    "drained1 Ready Drain",
    "down1 Down Active",
    "unknown1 Ready Active",
]) + "\n"


def tasks():
    by_name = {t["name"]: t for t in yaml.safe_load(TASKS.read_text())}
    return [by_name[n] for n in NAMES]


def run(tmp: Path, skpods: dict):
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "docker").write_text(FAKE_DOCKER)
    (bindir / "docker").chmod(0o755)
    nodes, logins = tmp / "nodes.txt", tmp / "logins.jsonl"
    nodes.write_text(NODES)
    logins.write_text("")
    # Every inventory host runs locally; unknown1 is a swarm node the inventory does not know.
    inventory = {"all": {"hosts": {h: {"ansible_connection": "local", "ansible_python_interpreter": "{{ ansible_playbook_python }}"}
                                   for h in ("manager1", "worker1", "worker2", "drained1", "down1")}}}
    (tmp / "inventory.yml").write_text(yaml.safe_dump(inventory))
    play = [{"hosts": "manager1", "gather_facts": False, "vars": {"skpods": skpods}, "tasks": tasks()}]
    (tmp / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False, width=100000))
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", FAKE_NODES=str(nodes), FAKE_LOGINS=str(logins),
               ANSIBLE_NOCOLOR="1", ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false")
    result = subprocess.run(["ansible-playbook", "-i", str(tmp / "inventory.yml"), str(tmp / "play.yml")],
                            cwd=tmp, env=env, capture_output=True, text=True)
    return result, [json.loads(line) for line in logins.read_text().splitlines()]


def test_logs_in_on_every_ready_active_node_the_inventory_knows(tmp_path):
    result, logins = run(tmp_path, {"REGISTRY_LOGIN": {"registry": "registry.test", "username": "pull-bot", "password": SECRET}})

    assert result.returncode == 0, result.stdout + result.stderr
    # manager1, worker1, worker2: not the drained, the down or the unknown node
    assert len(logins) == 3
    for login in logins:
        assert login["argv"] == ["login", "registry.test", "-u", "pull-bot", "--password-stdin"]
        assert login["stdin"] == SECRET
    assert SECRET not in result.stdout + result.stderr
    assert "NOT logged in to registry.test: unknown1." in result.stdout


def test_does_nothing_without_a_registry_login(tmp_path):
    result, logins = run(tmp_path, {})

    assert result.returncode == 0, result.stdout + result.stderr
    assert logins == []

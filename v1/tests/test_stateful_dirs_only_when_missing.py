"""A deploy must not change the owner or mode of an existing data directory.

The skhub deploy re-asserted root:root 0755 on the live MariaDB datadir. The
image entrypoint only chowns it back when the db task restarts, and a deploy
that leaves the db spec unchanged does not restart it, so mysqld could no
longer write its own datadir (tc.log, ib_buffer_pool). Data directories are
now created only when missing: stat first, then `file` guarded on not-exists.

Two checks: a static one over every playbook and task file, and a behavioural
one that runs skhub's real db and redis directory tasks twice on localhost.
"""
import grp
import os
import pathlib
import pwd
import re
import shutil
import stat
import subprocess

import pytest
import yaml

ANSIBLE = pathlib.Path(__file__).resolve().parents[1] / "ansible"
FILES = sorted(p for p in ANSIBLE.rglob("*.yml")
               if p.name.startswith("deploy_") or p.parent.name == "tasks" or p.name in ("agent.yml", "live.yml"))

# Database data directories: guarded whatever owner the task names.
DATABASE = re.compile(
    r"(db_data_path|redis_data_path|crowdsec_db_path|_pg_path|pg_path|ska_db_path|postgres_data_path"
    r"|skgraph_data_path)\b|/(db|db-data|redis|redis-data|postgres)$")
# Other state a service writes: never (re)assigned to root.
STATE = re.compile(
    r"(skg|skr|skh|skp|ska)_data_path\b|skr_files_path\b"
    r"|/(data|state|workspaces|plugins|uptime-kuma|capauth|mailstate|clamav|trainingData|extraConfigs"
    r"|customFiles|pipeline)$")
# Parent directories only root writes; the deploy keeps their mode.
PARENTS = {("optional/skaegis", "{{ ska_data_path }}")}


def _tasks(node):
    if isinstance(node, list):
        for item in node:
            yield from _tasks(item)
    elif isinstance(node, dict):
        yield node
        for key in ("pre_tasks", "tasks", "post_tasks", "handlers", "block", "rescue", "always"):
            yield from _tasks(node.get(key))


def _sub(value, item):
    """Resolve {{ item }} / {{ item.x }} from a literal loop entry."""
    def repl(m):
        if m.group(1) is None:
            return str(item)
        return str(item.get(m.group(1), m.group(0))) if isinstance(item, dict) else m.group(0)
    return re.sub(r"\{\{\s*item(?:\.(\w+))?\s*\}\}", repl, str(value))


def _directory_targets(task):
    args = task.get("file") or task.get("ansible.builtin.file")
    if not isinstance(args, dict) or args.get("state") != "directory":
        return
    loop = task.get("loop", task.get("with_items"))
    for item in loop if isinstance(loop, list) else [None]:
        path = str(args.get("path", args.get("dest", "")))
        owner = str(args.get("owner", ""))
        if item is not None:
            path, owner = _sub(path, item), _sub(owner, item)
        yield path, owner


GUARD = re.compile(r"\s*not \(+\s*(\w+)(\.results\[[^\]]+\])?\.stat\b.*\.exists")


def _stats(tasks):
    """register name -> (path, loop) of every stat task in the file."""
    out = {}
    for t in tasks:
        args = t.get("stat") or t.get("ansible.builtin.stat")
        if isinstance(args, dict) and t.get("register"):
            out[t["register"]] = (str(args.get("path", "")), t.get("loop", t.get("with_items")))
    return out


def _guarded(task, stats):
    """True only when the guard reads a stat registered in the same file on the
    same path (and the same loop, read through .results[...] when looped)."""
    when = task.get("when")
    args = task.get("file") or task.get("ansible.builtin.file") or {}
    path = str(args.get("path", args.get("dest", "")))
    loop = task.get("loop", task.get("with_items"))
    for c in when if isinstance(when, list) else [when]:
        m = GUARD.match(str(c))
        if not m or m.group(1) not in stats:
            continue
        spath, sloop = stats[m.group(1)]
        if spath != path or sloop != loop or bool(m.group(2)) != (sloop is not None):
            continue
        return True
    return False


def _offenders(path):
    tasks = list(_tasks(yaml.safe_load(path.read_text())))
    stats = _stats(tasks)
    for task in tasks:
        if _guarded(task, stats):
            continue
        for target, owner in _directory_targets(task):
            if (str(path.parent.relative_to(ANSIBLE)) if path.is_relative_to(ANSIBLE) else "", target) in PARENTS:
                continue
            if "/config/" in target:
                continue  # rendered configuration, written by the deploy
            if DATABASE.search(target) or (owner in ("root", "0") and STATE.search(target)):
                yield f"{task.get('name')}: {target} (owner {owner or 'unset'})"


@pytest.mark.parametrize("path", FILES, ids=lambda p: str(p.relative_to(ANSIBLE)))
def test_existing_data_dirs_are_left_alone(path):
    assert list(_offenders(path)) == []


def test_the_check_sees_an_unguarded_datadir(tmp_path):
    bad = tmp_path / "bad.yml"
    bad.write_text(
        "- name: db dir\n  file: { path: '{{ x_db_data_path }}', state: directory, owner: root }\n"
        "- name: loop\n  file: { path: '{{ item }}', state: directory, owner: root }\n"
        "  loop: ['/var/data/a/data']\n")
    assert len(list(_offenders(bad))) == 2


def test_the_check_rejects_a_guard_that_reads_the_wrong_stat(tmp_path):
    bad = tmp_path / "bad.yml"
    bad.write_text(
        "- stat: { path: '{{ x_db_data_path }}' }\n  register: x_db\n"
        "- name: misspelled register\n  file: { path: '{{ x_db_data_path }}', state: directory, owner: root }\n"
        "  when: not (x_dbb.stat.exists | default(false))\n"
        "- name: stat of another path\n  file: { path: '{{ y_db_data_path }}', state: directory, owner: root }\n"
        "  when: not (x_db.stat.exists | default(false))\n"
        "- stat: { path: '{{ item }}' }\n  loop: ['/var/data/a/db']\n  register: loop_st\n"
        "- name: looped stat read as a single one\n  file: { path: '{{ item }}', state: directory, owner: root }\n"
        "  loop: ['/var/data/a/db']\n  when: not (loop_st.stat.exists | default(false))\n"
        "- name: good\n  file: { path: '{{ x_db_data_path }}', state: directory, owner: root }\n"
        "  when: not (x_db.stat.exists | default(false))\n"
        "- name: good loop\n  file: { path: '{{ item }}', state: directory, owner: root }\n"
        "  loop: ['/var/data/a/db']\n  loop_control: { index_var: i }\n"
        "  when: not (loop_st.results[i].stat.exists | default(false))\n")
    names = [o.split(":")[0] for o in _offenders(bad)]
    assert names == ["misspelled register", "stat of another path", "looped stat read as a single one"]


# ---- behaviour -----------------------------------------------------------------

def _skhub_dir_tasks(env):
    """The stat and create tasks for skhub's db and redis directories."""
    plays = yaml.safe_load((ANSIBLE / f"optional/skhub/deploy_skhub-{env}.yml").read_text())
    paths = ("{{ skhub_db_data_path }}", "{{ skhub_redis_data_path }}")
    return [t for t in _tasks(plays)
            if any((t.get(m) or {}).get("path") in paths for m in ("file", "stat"))]


@pytest.mark.skipif(not shutil.which("ansible-playbook"), reason="ansible-playbook not installed")
@pytest.mark.parametrize("env", ("dev", "staging", "prod"))
@pytest.mark.parametrize("shared", (True, False), ids=("shared-path", "local-path"))
def test_second_deploy_leaves_the_datadirs_alone(tmp_path, env, shared):
    tasks = _skhub_dir_tasks(env)
    assert len(tasks) == 8, [t["name"] for t in tasks]
    for task in tasks:
        if "file" in task:  # a test user cannot chown to root
            task["file"]["owner"] = pwd.getpwuid(os.getuid()).pw_name
            task["file"]["group"] = grp.getgrgid(os.getgid()).gr_name
    # The playbooks pick shared vs local tasks by the /var/data/ prefix.
    text = yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": tasks,
                            "vars": {"app": "skhub", "env": env, "skhub": {},
                                     "skhub_db_data_path": str(tmp_path / "db"),
                                     "skhub_redis_data_path": str(tmp_path / "redis")}}], width=1000)
    if shared:
        text = text.replace("/var/data/", f"{tmp_path}/")
    playbook = tmp_path / "play.yml"
    playbook.write_text(text)

    def deploy():
        run = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook)],
                             capture_output=True, text=True, env={**os.environ, "ANSIBLE_NOCOLOR": "1"})
        assert run.returncode == 0, run.stdout + run.stderr

    def mode(name):
        return stat.S_IMODE((tmp_path / name).stat().st_mode)

    deploy()
    assert (mode("db"), mode("redis")) == (0o755, 0o777)  # first install, as before
    (tmp_path / "db").chmod(0o700)  # what the container made of it
    (tmp_path / "redis").chmod(0o750)
    deploy()
    assert (mode("db"), mode("redis")) == (0o700, 0o750)

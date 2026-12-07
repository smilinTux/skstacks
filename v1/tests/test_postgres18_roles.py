"""Postgres 18 for skai, and the shared major guard's two new readings.

skai moves from pgvector/pgvector:0.8.7-pg17-bookworm to 0.8.7-pg18-trixie (Debian 13: OpenSSL 3.5,
which the hybrid TLS group X25519MLKEM768 needs; bookworm ships 3.0). Two things made that unsafe
before this change, and both are pinned here:

  * the guard read the major from the leading number of the tag, so `0.8.7-pg18-trixie` read as
    major 0; it now prefers a `pg<N>` token;
  * skai sets PGDATA=/var/lib/postgresql/data/pgdata, so its 17 cluster is one directory down
    (`<DB_PATH>/pgdata/PG_VERSION`). The guard saw no PG_VERSION, called it a fresh install and
    passed, and an 18 image with that PGDATA would initdb an EMPTY cluster (the image's own
    old-data check only runs on its default PGDATA). The guard now finds a cluster one directory
    down, and on 18 skai leaves PGDATA to the image.

skflow and skbom (default 18 now) are covered in test_postgres18_guard.py.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

import role_render_support as rs
from image_pins import is_pinned

ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
ROLE = ANSIBLE / "optional/skai"
GUARD = ANSIBLE / "shared/tasks/postgres_major_guard.yml"
ENVS = ("dev", "staging", "prod")
MOUNT18, MOUNT_OLD = "/var/lib/postgresql", "/var/lib/postgresql/data"
DB18 = "pgvector/pgvector:0.8.7-pg18-trixie@sha256:ab49524d18df7200b74ac9a475e1db6297fc1eb57da4c214c63d10ecc4b754fa"
DB17 = "pgvector/pgvector:0.8.7-pg17-bookworm@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd"
BASE = rs.example("skai")

needs_ansible = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")


def _cfg(out, env="prod"):
    return out / f"var/data/config/skai-{env}"


def _compose(out, env="prod"):
    return yaml.safe_load((_cfg(out, env) / "skai.yml").read_text())


def _db_volumes(doc):
    return [v for v in doc["services"]["db"]["volumes"] if v.split(":")[0].endswith("/postgres")]


# ---- skai: new instances on 18, existing ones pinned to 17 unchanged ---------------------

@pytest.fixture(scope="module")
def default_out(tmp_path_factory):
    return rs.ok(tmp_path_factory.mktemp("skai-pg18"), "skai", BASE)


@pytest.fixture(scope="module")
def pin17_out(tmp_path_factory):
    return rs.ok(tmp_path_factory.mktemp("skai-pg17"), "skai", {**BASE, "DB_IMAGE": DB17})


@needs_ansible
def test_skai_default_is_pgvector_18_on_trixie_at_the_parent_mount(default_out):
    doc = _compose(default_out)
    assert doc["services"]["db"]["image"] == doc["services"]["db-backup"]["image"] == DB18
    assert is_pinned(DB18, "pgvector/pgvector", "0.8.7-pg18-trixie")
    assert _db_volumes(doc) == [f"/var/data/skai-prod/postgres:{MOUNT18}"]
    assert "PGDATA" not in rs.env_file(_cfg(default_out) / "postgres.env")


@needs_ansible
def test_skai_17_pin_keeps_the_old_mount_and_pgdata(pin17_out):
    doc = _compose(pin17_out)
    assert doc["services"]["db"]["image"] == doc["services"]["db-backup"]["image"] == DB17
    assert _db_volumes(doc) == [f"/var/data/skai-prod/postgres:{MOUNT_OLD}"]
    assert rs.env_file(_cfg(pin17_out) / "postgres.env")["PGDATA"] == "/var/lib/postgresql/data/pgdata"


def _before_this_change(work):
    """Stage the previous release's skai files (17 default, literal mount, PGDATA always)."""
    tpl = work / "ansible/optional/skai/src/config/skai/skai.yml.j2"
    text = tpl.read_text()
    text = re.sub(r"\{# Postgres 18\+ images keep the cluster.*?#\}\n\{% set _pg_data_mount = [^\n]*%\}\n", "",
                  text, flags=re.S)
    text = text.replace("{{ _pg_data_mount }}", MOUNT_OLD).replace(DB18, DB17)
    assert "_pg_data_mount" not in text and DB18 not in text
    tpl.write_text(text)
    env = work / "ansible/optional/skai/src/config/skai/postgres.env.j2"
    etext = re.sub(r"\{% if [^\n]*< 18 %\}\n(PGDATA=[^\n]*\n)\{% endif %\}\n", r"\1", env.read_text())
    assert "{% if" not in etext
    env.write_text(etext)
    for e in ENVS:
        pb = work / f"ansible/optional/skai/deploy_skai-{e}.yml"
        pb.write_text(pb.read_text().replace(DB18, DB17))


@needs_ansible
def test_skai_17_pin_renders_what_the_previous_default_rendered(tmp_path, pin17_out):
    rs.ok(tmp_path, "skai", BASE)  # stage a private copy of the ansible tree
    _before_this_change(tmp_path / "work")
    before = rs.ok(tmp_path, "skai", BASE)
    assert (_cfg(before) / "postgres.env").read_text() == (_cfg(pin17_out) / "postgres.env").read_text()
    assert _compose(before) == _compose(pin17_out)


@needs_ansible
@pytest.mark.parametrize("pin,mount,pgdata", [
    ("pgvector/pgvector:0.8.7-pg16-bookworm@sha256:" + "a" * 64, MOUNT_OLD, True),
    ("pgvector/pgvector:pg17@sha256:" + "b" * 64, MOUNT_OLD, True),
    ("pgvector/pgvector:pg18@sha256:" + "c" * 64, MOUNT18, False),
    ("registry.example.test:5000/pgvector/pgvector:0.8.7-pg18-bookworm@sha256:" + "d" * 64, MOUNT18, False),
    ("postgres:18.7@sha256:" + "e" * 64, MOUNT18, False),
])
def test_skai_mount_and_pgdata_follow_the_pinned_major(tmp_path, pin, mount, pgdata):
    out = rs.ok(tmp_path, "skai", {**BASE, "DB_IMAGE": pin})
    assert _db_volumes(_compose(out)) == [f"/var/data/skai-prod/postgres:{mount}"]
    assert ("PGDATA" in rs.env_file(_cfg(out) / "postgres.env")) == pgdata


def test_skai_defaults_agree_in_template_and_every_playbook():
    tpl = (ROLE / "src/config/skai/skai.yml.j2").read_text()
    assert tpl.count(f"default('{DB18}', true)") == 2 and DB17 not in tpl
    for env in ENVS:
        assert f'ska_default_db_image: "{DB18}"' in (ROLE / f"deploy_skai-{env}.yml").read_text(), env


def _skai_play(env):
    return yaml.safe_load((ROLE / f"deploy_skai-{env}.yml").read_text())[-1]


@pytest.mark.parametrize("env", ENVS)
def test_skai_guard_runs_before_anything_is_written(env):
    play = _skai_play(env)
    names = [t.get("name", "") for t in play["tasks"]]
    guard = next(t for t in play["tasks"] if "postgres_major_guard.yml" in str(t.get("include_tasks", "")))
    at = names.index(guard["name"])
    assert at == 1, names[:3]  # right after the banner: before every directory and template
    assert guard["tags"] == ["always"] and guard["include_tasks"]["apply"]["tags"] == ["always"]
    v = guard["vars"]
    assert (v["pg_guard_app"], v["pg_guard_pin_var"]) == ("skai", "skai.DB_IMAGE")
    assert v["pg_guard_image"] == "{{ ska_db_image }}" and v["pg_guard_data_path"] == "{{ ska_db_path }}"
    assert sum("postgres_major_guard.yml" in str(t) for t in play["tasks"]) == 1
    fact = next(t for t in play["pre_tasks"] if "ska_db_major" in t.get("set_fact", {}))
    assert fact["tags"] == ["always"]


def _run(tmp_path, play):
    pb = tmp_path / "pb.yml"
    pb.write_text(yaml.safe_dump(play, sort_keys=False))
    return subprocess.run(["ansible-playbook", str(pb)], capture_output=True, text=True, cwd=tmp_path,
                          env={"PATH": os.environ["PATH"], "HOME": str(tmp_path),
                               "ANSIBLE_LOCAL_TEMP": str(tmp_path / "t")})


@needs_ansible
@pytest.mark.parametrize("path,placement,node", [
    ("/var/data/skai-prod/postgres", ["node.role == worker"], ""),
    ("/var/data/skai-prod/postgres", ["node.hostname == node-b"], ""),
    ("/srv/local/skai/postgres", ["node.role == worker", "node.hostname == node-b"], "node-b"),
    ("/srv/local/skai/postgres", ["node.hostname==node-c"], "node-c"),
])
def test_skai_guard_reads_a_local_db_path_on_its_placement_node(tmp_path, path, placement, node):
    guard = next(t for t in _skai_play("prod")["tasks"] if "postgres_major_guard.yml" in str(t.get("include_tasks", "")))
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
             "vars": {"ska_db_path": path, "ska_db_placement": placement},
             "tasks": [{"debug": {"msg": "NODE=[" + guard["vars"]["pg_guard_node"] + "]"}}]}]
    r = _run(tmp_path, play)
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"NODE=[{node}]" in r.stdout


# ---- the shared guard: pg<N> tags and a cluster one directory down -----------------------

def _disk(tmp_path, disk):
    data = tmp_path / "pgdata"
    if disk is not None:
        data.mkdir()
        layout, major = disk
        target = {"flat": data, "nested": data / str(major) / "docker", "subdir": data / "pgdata"}[layout]
        target.mkdir(parents=True, exist_ok=True)
        (target / "PG_VERSION").write_text(f"{major}\n")
        if layout == "nested":  # a real 18 cluster also has base/<oid>/PG_VERSION further down
            (target / "base/1").mkdir(parents=True)
            (target / "base/1/PG_VERSION").write_text(f"{major}\n")
    return data


@needs_ansible
@pytest.mark.parametrize("disk,image,ok", [
    (("flat", 17), "pgvector/pgvector:0.8.7-pg17-bookworm@sha256:" + "a" * 64, True),
    (("flat", 17), "pgvector/pgvector:0.8.7-pg18-trixie@sha256:" + "a" * 64, False),
    (("nested", 18), "pgvector/pgvector:0.8.7-pg18-trixie@sha256:" + "a" * 64, True),
    (("nested", 18), "pgvector/pgvector:0.8.7-pg17-bookworm", False),
    (("subdir", 17), DB18, False),          # skai's 17 data under PGDATA=.../data/pgdata, 18 default
    (("subdir", 17), DB17, True),           # skai pinned to 17: unchanged
    (("subdir", 17), "postgres:17.7", True),
    (("subdir", 16), DB17, False),
    (("nested", 18), "pgvector/pgvector:pg18", True),
    (("nested", 18), "postgres:18.7-alpine", True),
    (None, DB18, True),                     # fresh install
])
def test_guard_reads_pg_tokens_and_a_cluster_one_directory_down(tmp_path, disk, image, ok):
    data = _disk(tmp_path, disk)
    play = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": [
        {"import_tasks": str(GUARD), "vars": {"pg_guard_app": "demo", "pg_guard_image": image,
                                              "pg_guard_data_path": str(data), "pg_guard_pin_var": "demo.DB_IMAGE"}}]}]
    r = _run(tmp_path, play)
    assert (r.returncode == 0) == ok, r.stdout + r.stderr
    if not ok:
        assert "demo.DB_IMAGE" in r.stdout and "nothing was changed" in " ".join(r.stdout.split())


@needs_ansible
def test_skai_db_major_and_the_guard_read_every_tag_the_same_way(tmp_path):
    refs = [DB18, DB17, "pgvector/pgvector:pg18", "pgvector/pgvector:pg17-trixie", "postgres:18.7-alpine",
            "registry.example.test:5000/postgres:16.15@sha256:" + "f" * 64, "pgvector/pgvector:0.8.7-pg19-trixie"]
    expect = ["18", "17", "18", "17", "18", "16", "19"]
    fact = next(t for t in _skai_play("prod")["pre_tasks"] if "ska_db_major" in t.get("set_fact", {}))
    tasks = []
    for ref in refs:
        tasks += [
            {"set_fact": {"ska_db_image": ref}},
            {"set_fact": fact["set_fact"], "vars": fact["vars"]},
            {"import_tasks": str(GUARD), "vars": {"pg_guard_app": "demo", "pg_guard_image": ref,
                                                  "pg_guard_data_path": str(tmp_path / "none"),
                                                  "pg_guard_pin_var": "demo.DB_IMAGE"}},
            {"debug": {"msg": "PAIR={{ [ska_db_major | trim, pg_guard_target_major | trim] | to_json }}"}},
        ]
    r = _run(tmp_path, [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks}])
    assert r.returncode == 0, r.stdout + r.stderr
    pairs = [json.loads(m.replace('\\"', '"')) for m in re.findall(r'"msg": "PAIR=(\[.*?\])"', r.stdout)]
    assert pairs == [[e, e] for e in expect], pairs


# ---- docs and Renovate --------------------------------------------------------------------

def test_skai_readme_has_the_runbook_with_the_current_pins():
    text = (ROLE / "README.md").read_text()
    section = text.split("## Upgrading Postgres to 18", 1)[1].split("\n## ", 1)[0]
    assert "### Runbook: dump and restore (17 to 18)" in section and "postgres_major_guard.yml" in section
    assert f'DB_IMAGE: "{DB17}"' in section
    assert f"IMG='{DB18}'" in section
    assert "-e PGDATA=/var/lib/postgresql/18/docker" in section
    assert "\u2014" not in text and "\u2013" not in text


def test_renovate_holds_only_skmem_pg_below_18():
    rules = json.loads((ANSIBLE.parents[1] / "renovate.json").read_text())["packageRules"]
    below18 = [r for r in rules if r.get("allowedVersions") == "<18"]
    assert below18 and all(r["matchFileNames"] == ["v1/ansible/optional/skmem-pg/**"] for r in below18)


def test_pqc_inventory_lists_the_moved_roles_on_18():
    doc = (ANSIBLE.parents[1] / "docs/PQC.md").read_text()
    section = doc.split("## Postgres majors and the hybrid key exchange", 1)[1].split("\n## ", 1)[0]
    rows = {ln.split("|")[1].strip(): ln for ln in section.splitlines() if ln.startswith("| sk")}
    for role in ("skpods", "skflow", "skbom", "skai"):
        assert "| on 18" in rows[role], rows[role]
    assert "0.8.7-pg18-trixie" in rows["skai"]

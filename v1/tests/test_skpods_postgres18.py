"""skpods on Postgres 18: the default image, the data mount and the fail-closed guard.

Postgres 18 is the first major with `ssl_groups`, the setting that can offer the hybrid
post-quantum key exchange (X25519MLKEM768, FIPS 203) on the database link; 17 and older take one
classical curve. So the skpods default moves to postgres:18.7-alpine, and:

  * the compose file mounts POSTGRES_PATH at /var/lib/postgresql for an 18+ image (PGDATA is
    /var/lib/postgresql/18/docker there) and keeps /var/lib/postgresql/data for a pinned older one;
  * shared/tasks/postgres_major_guard.yml runs before ANY file is rendered and refuses a data
    directory from another major, so an existing 17 instance that redeploys unchanged is stopped
    with a message and keeps running (doing nothing is safe);
  * pinning the old 17 image renders exactly what the previous release rendered.

Rendered through REAL Ansible (render/render_playbooks.py), like test_skpods_identity_domain.py.
"""
import os
import re
import shutil
import subprocess

import pytest
import yaml

import test_skpods_identity_domain as sp
from image_pins import is_pinned

pytestmark = sp.pytestmark

ROLE = sp.ROLE
TEMPLATE = ROLE / "src/config/skpods/skpods.yml.j2"
ENGINE = ROLE / "tasks/engine_nextcloud.yml"
README = ROLE / "README.md"
GUARD = ROLE.parents[1] / "shared/tasks/postgres_major_guard.yml"
MOUNT18, MOUNT_OLD = "/var/lib/postgresql", "/var/lib/postgresql/data"
PG18 = "postgres:18.7-alpine@sha256:0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71"
PG17 = "postgres:17.7-alpine@sha256:bb377b7239d2774ac8cc76f481596ce96c5a6b5e9d141f6d0a0ee371a6e7c0f2"
PIN16 = "postgres:16.15-alpine@sha256:" + "a" * 64


def services(out, env="prod"):
    return yaml.safe_load(sp.compose_text(out, env))["services"]


def pg_volumes(svc):
    return [v for v in svc["volumes"] if v.split(":")[0].endswith("/postgres")]


@pytest.fixture(scope="module")
def default_out(tmp_path_factory):
    return sp.ok(tmp_path_factory.mktemp("pg18-default"), sp.BASE)


@pytest.fixture(scope="module")
def pin17_out(tmp_path_factory):
    return sp.ok(tmp_path_factory.mktemp("pg18-pin17"), sp.BASE | {"POSTGRES_IMAGE": PG17})


# ---- new instances: 18 by default, on the parent mount ---------------------------------

def test_default_server_and_dump_sidecar_are_the_pinned_18_image(default_out):
    s = services(default_out)
    assert s["postgres"]["image"] == PG18
    assert s["pgdump"]["image"] == PG18
    assert is_pinned(PG18, "postgres", "18.")


@pytest.mark.parametrize("env", sp.ENVS)
def test_default_mounts_the_data_directory_at_the_parent(tmp_path, env):
    s = services(sp.ok(tmp_path, sp.BASE, env), env)
    assert pg_volumes(s["postgres"]) == [f"/var/data/runtime/skpods-{env}/postgres:{MOUNT18}"]
    assert not any(v.endswith(":" + MOUNT_OLD) for v in s["postgres"]["volumes"])
    assert f"PGTEMP={MOUNT18}/tmp" in s["postgres"]["environment"]


def test_custom_postgres_path_on_a_data_node_follows_the_same_rule(tmp_path):
    vault = sp.BASE | {"DATA_NODE": "node-a", "POSTGRES_PATH": "/srv/local/skpods/postgres"}
    assert pg_volumes(services(sp.ok(tmp_path, vault))["postgres"]) == [f"/srv/local/skpods/postgres:{MOUNT18}"]


# ---- existing instances: a pinned older image keeps the old layout -----------------------

def test_pinning_17_keeps_the_old_image_and_mount(pin17_out):
    s = services(pin17_out)
    assert s["postgres"]["image"] == s["pgdump"]["image"] == PG17
    assert pg_volumes(s["postgres"]) == [f"/var/data/runtime/skpods-prod/postgres:{MOUNT_OLD}"]
    assert f"PGTEMP={MOUNT_OLD}/tmp" in s["postgres"]["environment"]


def _template_before_this_change():
    """The template as the previous release had it: 17 default, literal old mount, no switch."""
    text = TEMPLATE.read_text()
    before = re.sub(r"\{# Postgres 18\+ images keep the cluster.*?#\}\n\{% set _pg_data_mount = [^\n]*%\}\n", "",
                    text, flags=re.S)
    before = before.replace("{{ _pg_data_mount }}", MOUNT_OLD).replace(PG18, PG17)
    assert before != text and "_pg_data_mount" not in before and PG18 not in before
    return before


def test_a_17_pin_renders_byte_identical_to_the_previous_default(tmp_path, pin17_out):
    """Staying on 17 must change nothing: same compose file as before this change, unpinned."""
    sp.ok(tmp_path, sp.BASE)  # stage a private copy of the ansible tree
    staged = tmp_path / "work/ansible/optional/skpods/src/config/skpods/skpods.yml.j2"
    staged.write_text(_template_before_this_change())
    before = sp.ok(tmp_path, sp.BASE)
    assert sp.compose_text(before) == sp.compose_text(pin17_out)


@pytest.mark.parametrize("pin,expect", [
    (PIN16, MOUNT_OLD),
    ("postgres:17.12-alpine@sha256:" + "b" * 64, MOUNT_OLD),
    ("registry.example.test:5000/postgres:18.6@sha256:" + "c" * 64, MOUNT18),
    ("ghcr.io/example/postgres:18.7-bookworm@sha256:" + "d" * 64, MOUNT18),
    ("postgres:19.1-alpine@sha256:" + "e" * 64, MOUNT18),
])
def test_mount_target_follows_the_pinned_major(tmp_path, pin, expect):
    s = services(sp.ok(tmp_path, sp.BASE | {"POSTGRES_IMAGE": pin}))
    assert s["postgres"]["image"] == s["pgdump"]["image"] == pin
    assert pg_volumes(s["postgres"]) == [f"/var/data/runtime/skpods-prod/postgres:{expect}"]


# ---- the guard: wired before anything is written, and it refuses a mismatch -------------

def _guard_task():
    tasks = yaml.safe_load(ENGINE.read_text())
    hits = [t for t in tasks if "postgres_major_guard.yml" in str(t.get("include_tasks", ""))]
    assert len(hits) == 1
    return tasks, hits[0]


def test_guard_runs_before_any_directory_template_or_deploy():
    tasks, guard = _guard_task()
    names = [t.get("name", "") for t in tasks]
    at = names.index(guard["name"])
    for later in ("Ensure the Postgres and Redis data directories exist (0700)",
                  "Process {{ app }} environment templates (secrets, root-only)",
                  "Process {{ app }} Docker Compose template",
                  "Process {{ app }} deploy script template",
                  "Pre-pull the stack images (a registry refusal must not take a running service down)",
                  "Deploy {{ app }} stack"):
        assert at < names.index(later), later
    # No tag selection (--tags compose, templates, deploy ...) can render past it.
    assert guard["tags"] == ["always"]
    assert guard["include_tasks"]["apply"]["tags"] == ["always"]
    assert (ENGINE.parent / guard["include_tasks"]["file"]).resolve() == GUARD.resolve()


def test_guard_inputs_name_the_skpods_knobs():
    _, guard = _guard_task()
    v = guard["vars"]
    assert v["pg_guard_app"] == "skpods"
    assert v["pg_guard_pin_var"] == "skpods.POSTGRES_IMAGE"
    assert v["pg_guard_data_path"] == "{{ skp_pg_path }}"
    assert v["pg_guard_node"] == "{{ skp_data_node }}"
    assert v["pg_guard_image"].startswith("{{ skpods.POSTGRES_IMAGE | default(")


def _major(ref):
    tag = ref.split("@")[0].split("/")[-1].split(":")[1]
    return re.match(r"(?:pg)?(\d+)", tag).group(1)


def test_default_majors_agree_across_image_mount_and_guard():
    """Moving the default to another major must be a deliberate change in all three places."""
    text = TEMPLATE.read_text()
    images = re.findall(r"image: \{\{ skpods\.POSTGRES_IMAGE \| default\('([^']+)', true\) \}\}", text)
    assert images == [PG18, PG18]  # postgres and pgdump
    mount_default = re.search(r"_pg_data_mount = .*?POSTGRES_IMAGE \| default\('([^']+)', true\)", text).group(1)
    guard_default = re.search(r"default\('([^']+)', true\)", _guard_task()[1]["vars"]["pg_guard_image"]).group(1)
    assert _major(PG18) == _major(mount_default) == _major(guard_default) == "18"


@pytest.mark.skipif(not shutil.which("ansible-playbook"), reason="ansible not installed")
@pytest.mark.parametrize("disk,pin,ok", [
    (None, None, True),                 # new instance: no directory yet
    ("empty", None, True),              # new instance: directory created, never started
    (("nested", 18), None, True),       # redeploy of an 18 instance
    (("flat", 17), None, False),        # existing 17 instance on the new default: refused
    (("flat", 17), PG17, True),         # existing 17 instance that pinned 17: unchanged
    (("nested", 18), PG17, False),      # rollback pin onto 18 data: refused
    (("flat", 16), PG17, False),        # a sideways pre-18 major
])
def test_skpods_guard_include_refuses_a_major_mismatch(tmp_path, disk, pin, ok):
    data = tmp_path / "pgdata"
    if disk is not None:
        data.mkdir()
        if disk != "empty":
            layout, major = disk
            target = data if layout == "flat" else data / str(major) / "docker"
            target.mkdir(parents=True, exist_ok=True)
            (target / "PG_VERSION").write_text(f"{major}\n")
    _, guard = _guard_task()
    play = [{
        "hosts": "localhost", "connection": "local", "gather_facts": False,
        "vars": {"skpods": {"POSTGRES_IMAGE": pin} if pin else {}, "skp_pg_path": str(data), "skp_data_node": ""},
        "tasks": [{"import_tasks": str(GUARD), "vars": guard["vars"]}],
    }]
    pb = tmp_path / "pb.yml"
    pb.write_text(yaml.safe_dump(play, sort_keys=False))
    r = subprocess.run(["ansible-playbook", str(pb)], capture_output=True, text=True, cwd=tmp_path,
                       env={"PATH": os.environ["PATH"], "HOME": str(tmp_path),
                            "ANSIBLE_LOCAL_TEMP": str(tmp_path / "t")})
    assert (r.returncode == 0) == ok, r.stdout + r.stderr
    if not ok:
        out = " ".join(r.stdout.split())
        assert "skpods.POSTGRES_IMAGE" in out and "nothing was changed" in out
        assert "skpods README" in out and "Upgrading Postgres to 18" in out


# ---- DB_TLS (skpods README "Internal links and TLS") on the 18 default ---------------------

def _pg_command(out):
    cmd = services(out)["postgres"]["command"]
    return [cmd[i + 1] for i, a in enumerate(cmd) if a == "-c"]


def test_db_tls_on_the_default_18_image_offers_the_hybrid_group_first(tmp_path):
    from test_skpods_internal_tls import TLS
    out = sp.ok(tmp_path, sp.BASE | TLS)
    assert services(out)["postgres"]["image"] == PG18
    flags = _pg_command(out)
    assert "ssl_groups=X25519MLKEM768:X25519:prime256v1" in flags
    assert "ssl_min_protocol_version=TLSv1.3" in flags


@pytest.mark.parametrize("pin,groups", [
    (PG17, False),
    (PIN16, False),
    ("registry.example.test:5000/postgres:16.15@sha256:" + "f" * 64, False),  # not major 5000
    ("registry.example.test:5000/postgres:18.6@sha256:" + "f" * 64, True),
])
def test_db_tls_passes_ssl_groups_only_on_an_18_image(tmp_path, pin, groups):
    from test_skpods_internal_tls import TLS
    flags = _pg_command(sp.ok(tmp_path, sp.BASE | TLS | {"POSTGRES_IMAGE": pin}))
    assert "ssl=on" in flags
    assert any(f.startswith("ssl_groups=") for f in flags) == groups


# ---- the runbook the guard names ---------------------------------------------------------

def test_readme_has_the_runbook_with_the_current_pins():
    text = README.read_text()
    assert "## Upgrading Postgres to 18" in text and "### Runbook: dump and restore (17 to 18)" in text
    assert "postgres_major_guard.yml" in text
    section = text.split("## Upgrading Postgres to 18", 1)[1].split("\n## ", 1)[0]
    assert f'POSTGRES_IMAGE: "{PG17}"' in section, "the stay-on-17 pin must be the previous default"
    assert f"IMG='{PG18}'" in section, "the restore image must be the current default"
    assert "pg_isready -h 127.0.0.1" in section
    assert "\u2014" not in text and "\u2013" not in text


def test_pqc_doc_lists_skpods_on_18():
    doc = (ROLE.parents[3] / "docs/PQC.md").read_text()
    section = doc.split("## Postgres majors and the hybrid key exchange", 1)[1].split("\n## ", 1)[0]
    row = next(ln for ln in section.splitlines() if ln.startswith("| skpods "))
    assert "18" in row
    assert "ssl_groups" in section

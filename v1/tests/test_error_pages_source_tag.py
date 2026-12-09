"""skfence and skfenceha rebuild their error-pages image when its source changes.

The image is built on the deploy node (it is in no registry). It used to be
tagged :latest and built only when missing or when force_rebuild_error_pages
was set, so an upgrade that changed server.py or the Dockerfile left the old
image running. The playbook now hashes the build context on the node, tags the
image src-<12 hex>, and the stack file references that tag, so a changed
source builds a new image and the stack update rolls the service.
"""
import hashlib
import pathlib
import shutil
import subprocess

import jinja2
import pytest
import yaml

V1 = pathlib.Path(__file__).resolve().parents[1]
CORE = V1 / "ansible/core"
APPS = ["skfence", "skfenceha"]
ENVS = ["dev", "staging", "prod"]
TEMPLATE = {a: CORE / a / f"src/config/{a}/{a}.yml.j2" for a in APPS}
HASH_TASK = "Hash the error-pages build context"
BUILD_TASK = "Build error-pages Docker image"


def _flat(tasks, inherited=(), host=None):
    """Every task, blocks flattened, each with its effective tags and delegation."""
    for t in tasks:
        tags = list(dict.fromkeys(list(inherited) + list(t.get("tags") or [])))
        delegate = t.get("delegate_to", host)
        if "block" in t:
            yield from _flat(t["block"], tags, delegate)
        else:
            yield {**t, "tags": tags, "delegate_to": delegate}


def _tasks(app, env):
    play = yaml.safe_load((CORE / app / f"deploy_{app}-{env}.yml").read_text())[-1]
    return list(_flat(play["tasks"]))


def _task(app, env, name):
    return next(t for t in _tasks(app, env) if t.get("name") == name)


def _render(app, env="prod", **extra):
    j = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True)
    j.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("yes", "true", "1", "on")
    out = j.from_string(TEMPLATE[app].read_text()).render(
        app=app, env=env, skfence={"ACME_ENABLED": False}, skfenceha={"ACME_ENABLED": False},
        cluster_name="test", domain="example.com", **extra)
    return yaml.safe_load(out)["services"]["error-pages"]


@pytest.mark.parametrize("app", APPS)
@pytest.mark.parametrize("env", ENVS)
def test_stack_references_the_source_tag(app, env):
    assert _render(app, env, error_pages_src_tag="src-0123456789ab")["image"] == \
        f"{app}-{env}-error-pages:src-0123456789ab"


@pytest.mark.parametrize("app", APPS)
@pytest.mark.parametrize("env", ENVS)
def test_build_is_for_the_hash_tag_and_only_missing_tag_or_force(app, env):
    tasks = _tasks(app, env)
    names = [t.get("name", "") for t in tasks]
    copies = [i for i, n in enumerate(names) if "error-pages" in n and n.startswith(("Deploy", "Copy"))]
    assert len(copies) == 2
    assert max(copies) < names.index(HASH_TASK) < names.index(BUILD_TASK)
    build = tasks[names.index(BUILD_TASK)]
    img = build["community.docker.docker_image"]
    # The image name carries the source tag, never :latest, so an existing
    # image is only reused when it was built from this exact source.
    assert img["name"] == f"{{{{ app }}}}-{{{{ env }}}}-error-pages:{{{{ error_pages_src_tag }}}}"
    assert img["source"] == "build"
    assert img["force_source"] == "{{ force_rebuild_error_pages | default(false) }}"
    assert "when" not in build
    assert "always" in build["tags"]
    hashed = tasks[names.index(HASH_TASK)]
    assert hashed["register"] == "error_pages_src_hash"
    assert hashed["check_mode"] is False and hashed["changed_when"] is False


def test_hash_and_build_tasks_are_identical_across_envs_and_apps():
    def norm(app, env, name):
        return yaml.safe_dump({k: v for k, v in _task(app, env, name).items() if k != "delegate_to"}).replace(app, "APP").replace(env, "ENV")
    for name in (HASH_TASK, BUILD_TASK):
        assert len({norm(a, e, name) for a in APPS for e in ENVS}) == 1, name


def _run_hash(app, env, ctx):
    """Run the playbook's own hash command against a directory."""
    cmd = _task(app, env, HASH_TASK)
    shell = cmd["shell"]
    script = shell["cmd"] if isinstance(shell, dict) else shell
    script = jinja2.Template(script).render(app="X", env="Y").replace("/var/data/config/X-Y/error-pages", str(ctx))
    assert str(ctx) in script
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout.strip()
    return out


@pytest.mark.parametrize("app", APPS)
def test_hash_follows_content_only(app, tmp_path):
    src = CORE / app / "src/error-pages"
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    for d in (a, b):
        shutil.copy(src / "Dockerfile", d)
        shutil.copy(src / "server.py", d)
        shutil.copy(src / "error.html.j2", d / "error.html")
    h = _run_hash(app, "prod", a)
    assert len(h) == 12 and int(h, 16) >= 0
    # Same bytes, different mtimes and creation order: same hash.
    (b / "server.py").touch()
    assert _run_hash(app, "prod", b) == h
    # One byte changed in server.py, the Dockerfile or the template: new hash.
    for name in ("server.py", "Dockerfile", "error.html"):
        c = tmp_path / ("c" + name)
        shutil.copytree(a, c)
        with open(c / name, "ab") as f:
            f.write(b"#")
        assert _run_hash(app, "prod", c) != h, name


@pytest.mark.parametrize("app", APPS)
def test_deployed_files_are_the_whole_build_context(app):
    # The hash covers every file in the deployed directory; the Dockerfile
    # must not COPY anything the playbook does not put there.
    src = CORE / app / "src/error-pages"
    copies = [l.split()[1] for l in (src / "Dockerfile").read_text().splitlines() if l.startswith("COPY ")]
    assert sorted(copies) == ["error.html", "server.py"]


NAMES = ["Deploy error-pages source files", "Copy error-pages HTML template (server.py fills it per request)",
         HASH_TASK, "Name the error-pages image after its source", BUILD_TASK]


@pytest.mark.parametrize("app", APPS)
@pytest.mark.parametrize("env", ENVS)
def test_source_tag_tasks_run_with_any_tag_selection(app, env):
    """--tags compose,deploy must still copy, hash and build, or the stack
    would render without the tag (and a default would roll back to a stale image)."""
    for name in NAMES:
        assert "always" in _task(app, env, name)["tags"], name


@pytest.mark.parametrize("app", APPS)
def test_the_stack_template_has_no_latest_fallback(app):
    j = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True)
    j.filters["bool"] = lambda v: bool(v)
    with pytest.raises(jinja2.UndefinedError):
        j.from_string(TEMPLATE[app].read_text()).render(
            app=app, env="prod", skfence={"ACME_ENABLED": False}, skfenceha={"ACME_ENABLED": False},
            cluster_name="t", domain="example.com")
    assert "default('latest')" not in TEMPLATE[app].read_text()


@pytest.mark.parametrize("env", ENVS)
def test_skfenceha_builds_on_the_label_holder(env):
    holder = _task("skfenceha", env, "Find the ACME master label holder (error-pages is built there)")
    assert "always" in holder["tags"] and "exactly one" in holder["shell"]
    want = "{{ error_pages_label_holder.stdout | trim }}"
    for name in NAMES[:1] + NAMES[1:2] + [HASH_TASK, BUILD_TASK,
                                         "Create the error-pages build directory on the label holder"]:
        assert _task("skfenceha", env, name)["delegate_to"] == want, name
    names = [t.get("name") for t in _tasks("skfenceha", env)]
    assert names.index(holder["name"]) < names.index(HASH_TASK)
    # after the sticky label task, so a moved label is the one read
    assert names.index("Keep or place the ACME master label (sticky)") < names.index(holder["name"])


@pytest.mark.parametrize("env", ENVS)
def test_skfence_builds_on_its_own_node(env):
    assert all(_task("skfence", env, n)["delegate_to"] is None for n in NAMES)


PRUNE = "Remove superseded error-pages images"


@pytest.mark.parametrize("app", APPS)
@pytest.mark.parametrize("env", ENVS)
def test_prune_task_runs_after_the_stack_deploy_on_the_build_host(app, env):
    names = [t.get("name") for t in _tasks(app, env)]
    assert names.index(f"Deploy {{{{ app }}}} stack") < names.index(PRUNE)
    task = _task(app, env, PRUNE)
    assert task["tags"] == ["deploy"] and task["failed_when"] is False
    assert "image rm -f" not in task["shell"] and "--force" not in task["shell"]
    assert task["delegate_to"] == ("{{ error_pages_label_holder.stdout | trim }}" if app == "skfenceha" else None)


def test_prune_keeps_current_and_previous_and_drops_the_rest(tmp_path):
    state = tmp_path / "images"
    # CreatedAt|Tag|in-use; newest first does not matter, the script sorts.
    state.write_text("\n".join([
        "2026-12-01 10:00:00 +0000 UTC|latest|0",
        "2026-12-02 10:00:00 +0000 UTC|src-aaaaaaaaaaaa|0",
        "2026-12-03 10:00:00 +0000 UTC|src-bbbbbbbbbbbb|0",
        "2026-12-04 10:00:00 +0000 UTC|src-cccccccccccc|1",
        "2026-12-05 10:00:00 +0000 UTC|src-dddddddddddd|0",
    ]) + "\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    docker = bindir / "docker"
    docker.write_text(f"""#!/bin/bash
S={state}
if [ "$1 $2" = "image ls" ]; then
  case "$5" in
    "{{{{.CreatedAt}}}}|{{{{.Tag}}}}") sed 's/|[01]$//' "$S" ;;
    "{{{{.Tag}}}}") cut -d'|' -f2 "$S" ;;
  esac
elif [ "$1 $2" = "image rm" ]; then
  tag="${{3#*:}}"
  grep -q "|$tag|1$" "$S" && exit 1   # in use: no -f, refused
  grep -v "|$tag|" "$S" > "$S.new"; mv "$S.new" "$S"
fi
""")
    docker.chmod(0o755)
    script = jinja2.Template(_task("skfence", "prod", PRUNE)["shell"]).render(
        app="skfence", env="prod", error_pages_src_tag="src-dddddddddddd")
    import os
    subprocess.run(["bash", "-c", script], check=True, env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"})
    left = [l.split("|")[1] for l in state.read_text().splitlines()]
    # current (dddd) and the newest other (cccc, in use anyway) stay; bbbb, aaaa and latest go.
    assert sorted(left) == ["src-cccccccccccc", "src-dddddddddddd"]

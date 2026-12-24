"""sksso bind mounts must match what a live Authentik needs: every /var/data
directory mounted is created by the deploy playbook, and the optional
user_settings.py override is a single file mounted on server and worker only
when the instance provides it. The old template mounted a /data directory
nobody created, so swarm rejected every server task (skstack06 v2.17.0 run)."""
import pathlib
import re

import jinja2
import yaml

SKSSO = pathlib.Path(__file__).resolve().parents[1] / "ansible/optional/sksso"


def render(**sksso):
    base = {"CLUSTERNAME": "cluster1", "DOMAIN": "example.com"}
    base.update(sksso)
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True)
    out = env.from_string((SKSSO / "src/config/sksso/sksso.yml.j2").read_text()).render(env="dev", app="sksso", sksso=base)
    return yaml.safe_load(out)["services"]


def test_no_data_dir_mount_by_default():
    for name in ("server", "worker"):
        vols = [str(v) for v in render()[name].get("volumes", [])]
        assert not any(v.split(":")[1] == "/data" for v in vols if v.count(":") >= 1), (name, vols)
        assert not any(":/data/user_settings.py" in v for v in vols), (name, vols)


def test_user_settings_file_mounted_when_set():
    svcs = render(user_settings_py="TENANT_APPS = []\n")
    for name in ("server", "worker"):
        vols = [str(v) for v in svcs[name]["volumes"]]
        assert any(v.startswith("/var/data/config/sksso-dev/custom/user_settings.py:/data/user_settings.py") for v in vols), (name, vols)


def test_every_mounted_var_data_dir_is_created():
    created = set()
    pb = (SKSSO / "deploy_sksso-dev.yml").read_text()
    for m in re.finditer(r"^\s+- (/var/data/.+?)\s*$", pb, re.M):
        created.add(m.group(1).replace("{{ app }}", "sksso").replace("{{ env }}", "dev"))
    # file-task loops over play vars (the postgres/redis data paths), with
    # their per-item `when`, resolved the way Ansible would
    jenv = jinja2.Environment(undefined=jinja2.ChainableUndefined)
    ctx = {"app": "sksso", "env": "dev", "sksso": {"CLUSTERNAME": "cluster1", "DOMAIN": "example.com"}}
    for play in yaml.safe_load(pb):
        if not isinstance(play, dict):
            continue
        for k, v in (play.get("vars") or {}).items():
            ctx[k] = jenv.from_string(str(v)).render(**ctx)
        for task in play.get("tasks") or []:
            if "file" not in task or task.get("delegate_to"):
                continue
            if "loop" not in task:  # a single directory task, e.g. the media dir
                created.add(jenv.from_string(str(task["file"].get("path", ""))).render(**ctx))
            if not isinstance(task.get("loop"), list):
                continue
            for item in task["loop"]:
                path = jenv.from_string(str(item)).render(**ctx)
                when = task.get("when")
                if isinstance(when, list):
                    when = when[0]  # the rest only skips a directory that already exists
                if when is not None and not jenv.compile_expression(str(when))(item=path, **ctx):
                    continue
                created.add(path)
    for name, svc in render(user_settings_py="x = 1\n").items():
        for v in svc.get("volumes", []):
            src = str(v).split(":")[0]
            if not src.startswith("/var/data/") or src.endswith((".py", ".env", ".yml", ".ini")):
                continue
            assert src in created, f"{name}: {src} is mounted but never created by the playbook"


def test_media_dir_is_writable_by_authentik():
    """Authentik (uid 1000 in the image) creates /media/public on first migration;
    a root-owned 0755 media dir fails with PermissionError (skstack06 v2.17.0 run 7)."""
    import yaml
    for env in ("dev", "staging", "prod"):
        plays = yaml.safe_load((SKSSO / f"deploy_sksso-{env}.yml").read_text())
        found = False
        for play in plays:
            for task in play.get("tasks") or []:
                f = task.get("file") or {}
                if str(f.get("path", "")).endswith("-{{ env }}/media"):
                    assert str(f.get("owner")) == "{{ sksso.authentik_uid | default(1000) }}", (env, f)
                    found = True
        assert found, f"{env}: no task sets ownership of the media dir"

"""sksso settings gated on the Authentik release the stack runs.

The deploy derives `sksso_authentik_series` once (YYYY * 100 + M of the image tag, 0 for a
tag that is not a version) and `sksso_web_base_url`, both with set_fact in pre_tasks:

- 2025.10 and newer: no redis service, no AUTHENTIK_REDIS__HOST, no Redis data dir, and the
  deploy script removes a leftover <stack>_redis service;
- 2026.8 and newer: AUTHENTIK_WEB__BASE_URL=https://<sso host>; sksso.WEB_BASE_URL wins and
  renders on any release;
- the media dir stays mounted at /media on EVERY release: from 2025.12.0 through 2026.11.0
  upstream's Dockerfile runs `ln -s /media /data/media`, so a /data/media bind mount would
  land on that link while the instance's files already live in the /media mount.

Three layers:
- the pre_tasks themselves, copied verbatim from the playbook, through real Ansible with one
  inventory host per case (tag parsing, base URL, the WEB_BASE_URL assert);
- the templates in plain Jinja with the facts given (fast, every gate edge);
- whole deploys through real Ansible (render/render_playbooks.py): the default render is
  byte-identical to main's render before this change (fixtures/sksso_release_gates_main,
  rendered from the prod example vault; refresh it with
  `python v1/tests/render/render_playbooks.py --service sksso --env prod --pass base --keep DIR`
  only when a later change to the default render is intended), and a 2026.11 render.
"""
import copy
import itertools
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import jinja2
import pytest
import yaml

HERE = Path(__file__).resolve().parent
SKSSO = HERE.parent / "ansible" / "optional" / "sksso"
GOLDEN = HERE / "fixtures" / "sksso_release_gates_main"
ENVS = ("dev", "staging", "prod")

sys.path.insert(0, str(HERE / "render"))
import render_playbooks as rp  # noqa: E402

needs_ansible = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")
BASE = yaml.safe_load((rp.VARS / "sksso.example.yml").read_text())["sksso"]
FACT_TASKS = (
    "Work out the Authentik release from the image tag",
    "Work out the Authentik base URL",
    "Fail closed on an unusable sksso.WEB_BASE_URL",
)


def _pre_tasks(env):
    plays = yaml.safe_load((SKSSO / f"deploy_sksso-{env}.yml").read_text())
    return [t for p in plays if isinstance(p, dict) for t in (p.get("pre_tasks") or [])]


def _fact_tasks(env):
    out = []
    for prefix in FACT_TASKS:
        hits = [t for t in _pre_tasks(env) if str(t.get("name", "")).startswith(prefix)]
        assert len(hits) == 1, (env, prefix)
        out.append(copy.deepcopy(hits[0]))
    return out


def test_the_fact_tasks_are_the_same_in_every_env_and_use_no_task_vars():
    # the secret-files walker renders task-level vars: blocks outside Ansible
    first = _fact_tasks("prod")
    for env in ENVS:
        tasks = _fact_tasks(env)
        assert tasks == first, env
        for t in tasks:
            assert "vars" not in t, t["name"]


def test_the_facts_are_set_for_every_tag_so_compose_only_and_deploy_only_runs_see_them():
    for t in _fact_tasks("prod")[:2]:
        assert "always" in t.get("tags", []), t["name"]


# ------------------------------------------------- the pre_tasks, through real Ansible

CASES = {
    # tag parsing (expected sksso_authentik_series)
    "default": ({}, "prod", 202404),
    "explicit_default": ({"authentik_version": "2024.4.2"}, "prod", 202404),
    "v2025_8": ({"authentik_version": "2025.8.6"}, "prod", 202508),
    "v2025_9": ({"authentik_version": "2025.9.9"}, "prod", 202509),
    "v2025_10": ({"authentik_version": "2025.10.0"}, "prod", 202510),
    "v2025_12": ({"authentik_version": "2025.12.6"}, "prod", 202512),
    "v2026_5": ({"authentik_version": "2026.5.9"}, "prod", 202605),
    "v2026_8": ({"authentik_version": "2026.8.7"}, "prod", 202608),
    "v2026_11": ({"authentik_version": "2026.11.0"}, "prod", 202611),
    "rc": ({"authentik_version": "2026.11.0-rc3"}, "prod", 202611),
    "version_with_digest": ({"authentik_version": "2026.8.7@sha256:" + "a" * 64}, "prod", 202608),
    "image_tag_digest": ({"IMAGE": "registry.example.test:5000/authentik/server:2026.8.7@sha256:" + "b" * 64}, "prod", 202608),
    "image_wins_over_version": ({"IMAGE": "ghcr.io/goauthentik/server:2024.8.3", "authentik_version": "2026.8.7"}, "prod", 202408),
    "image_digest_only": ({"IMAGE": "registry.example.test:5000/authentik/server@sha256:" + "c" * 64}, "prod", 0),
    "image_no_tag": ({"IMAGE": "registry.example.test:5000/authentik/server"}, "prod", 0),
    "latest": ({"authentik_version": "latest"}, "prod", 0),
    # base URL host derivation
    "url_dev": ({"authentik_version": "2026.8.7"}, "dev", 202608),
    "url_cloudflared_label": ({"authentik_version": "2026.11.0", "CLOUDFLARED": True, "SSO_LABEL": "login"}, "prod", 202611),
    "url_capauth_host": ({"authentik_version": "2026.11.0", "CAPAUTH_SSO_HOST": "id.example.test"}, "prod", 202611),
    "url_override": ({"authentik_version": "2026.11.0", "WEB_BASE_URL": "https://auth.example.test"}, "prod", 202611),
    "url_override_old": ({"WEB_BASE_URL": "https://auth.example.test"}, "prod", 202404),
    "url_override_digest": ({"IMAGE": "registry.example.test/authentik/server@sha256:" + "d" * 64,
                             "WEB_BASE_URL": "https://auth.example.test"}, "prod", 0),
    # the WEB_BASE_URL assert
    "bad_override": ({"authentik_version": "2026.11.0", "WEB_BASE_URL": "auth.example.test"}, "prod", 202611),
    "override_and_extra_env": ({"authentik_version": "2026.11.0", "WEB_BASE_URL": "https://auth.example.test",
                                "extra_env": {"AUTHENTIK_WEB__BASE_URL": "https://x.example.test"}}, "prod", 202611),
    "extra_env_only": ({"authentik_version": "2026.11.0",
                        "extra_env": {"AUTHENTIK_WEB__BASE_URL": "https://x.example.test"}}, "prod", 202611),
}
REFUSED = {"bad_override", "override_and_extra_env"}


@pytest.fixture(scope="module")
def facts(tmp_path_factory):
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not installed")
    tmp = tmp_path_factory.mktemp("sksso-gates")
    hosts = {}
    for name, (over, env, _) in CASES.items():
        hosts[name] = {"ansible_connection": "local", "ansible_python_interpreter": sys.executable,
                       "env": env, "sksso": BASE | over}
    (tmp / "hosts.yml").write_text(yaml.safe_dump({"all": {"hosts": hosts}}))
    tasks = _fact_tasks("prod")
    tasks[2]["register"] = "web_base_url_assert"
    tasks[2]["ignore_errors"] = True
    tasks.append({"name": "record", "copy": {
        "dest": str(tmp) + "/{{ inventory_hostname }}.json",
        "content": "{{ {'series': sksso_authentik_series | int, 'url': sksso_web_base_url, "
                   "'refused': web_base_url_assert is failed} | to_json }}"}})
    (tmp / "pb.yml").write_text(yaml.safe_dump([{"hosts": "all", "gather_facts": False, "tasks": tasks}], sort_keys=False))
    env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(tmp / ".tmp"), ANSIBLE_NOCOLOR="1",
               ANSIBLE_RETRY_FILES_ENABLED="False", ANSIBLE_DEPRECATION_WARNINGS="False")
    run = subprocess.run(["ansible-playbook", "-f", "10", "-i", str(tmp / "hosts.yml"), str(tmp / "pb.yml")],
                         cwd=tmp, env=env, capture_output=True, text=True, timeout=600)
    assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-2000:]
    return {name: json.loads((tmp / f"{name}.json").read_text()) for name in CASES}


@pytest.mark.parametrize("name", list(CASES))
def test_the_release_is_read_from_the_image_tag(facts, name):
    assert facts[name]["series"] == CASES[name][2], (name, facts[name])


def test_no_base_url_before_2026_8_or_for_an_unreadable_tag(facts):
    for name in ("default", "explicit_default", "v2025_10", "v2025_12", "v2026_5", "image_digest_only", "latest"):
        assert facts[name]["url"] == "", name


def test_the_base_url_is_the_sso_host_from_2026_8(facts):
    assert facts["v2026_8"]["url"] == "https://sso.render.example.test"
    assert facts["v2026_11"]["url"] == "https://sso.render.example.test"
    assert facts["url_dev"]["url"] == "https://sso-dev.render.example.test"
    assert facts["url_cloudflared_label"]["url"] == "https://login.example.test"
    assert facts["url_capauth_host"]["url"] == "https://id.example.test"


def test_web_base_url_wins_and_renders_on_any_release(facts):
    for name in ("url_override", "url_override_old", "url_override_digest"):
        assert facts[name]["url"] == "https://auth.example.test", name


def test_an_unusable_web_base_url_or_two_sources_are_refused(facts):
    for name in CASES:
        assert facts[name]["refused"] is (name in REFUSED), name


# ------------------------------------------------------- the templates, plain Jinja

def _jinja():
    return jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True, keep_trailing_newline=True)


def _render(path, env="prod", series=None, url=None, **over):
    ctx = {"app": "sksso", "env": env, "sksso": BASE | over, "app_networks": []}
    if series is not None:
        ctx["sksso_authentik_series"] = series
    if url is not None:
        ctx["sksso_web_base_url"] = url
    return _jinja().from_string((SKSSO / path).read_text()).render(**ctx)


def compose(**kw):
    return yaml.safe_load(_render("src/config/sksso/sksso.yml.j2", **kw))


def env_file(**kw):
    return _render("src/config/sksso/sksso.env.j2", **kw)


def deploy(**kw):
    return _render("src/sksso/deploy.j2", **kw)


@pytest.mark.parametrize("series", [None, 0, 202404, 202508, 202509])
def test_redis_stays_before_2025_10(series):
    assert "redis" in compose(series=series)["services"]
    assert "\nAUTHENTIK_REDIS__HOST=redis\n" in env_file(series=series)
    assert "_redis" not in deploy(series=series)


@pytest.mark.parametrize("series", [202510, 202512, 202608, 202611])
def test_no_redis_from_2025_10(series):
    doc = compose(series=series)
    assert "redis" not in doc["services"]
    for svc in doc["services"].values():
        assert "redis" not in json.dumps(svc.get("depends_on", [])), svc
    assert "AUTHENTIK_REDIS__" not in env_file(series=series)
    script = deploy(series=series)
    assert 'docker service rm "${STACK_NAME}_redis"' in script
    # the leftover service is removed only when it exists, after the stack deploy
    assert script.index("docker stack deploy") < script.index('docker service rm "${STACK_NAME}_redis"')


def test_no_redis_in_swarm_secrets_mode_either():
    ids = {"db": "a", "signing": "b", "smtp": "c", "dump": "d"}
    out = _jinja().from_string((SKSSO / "src/config/sksso/sksso.yml.j2").read_text()).render(
        app="sksso", env="prod", sksso=BASE | {"SENSITIVE_STORE": "swarm"}, sksso_swarm_ids=ids,
        sksso_authentik_series=202611)
    doc = yaml.safe_load(out)
    assert "redis" not in doc["services"] and {"server", "worker", "postgres"} <= set(doc["services"])


def test_dropping_redis_changes_nothing_else():
    old, new = compose(series=0), compose(series=202611)
    old["services"].pop("redis")
    assert old == new
    old_env = env_file(series=0).replace("AUTHENTIK_REDIS__HOST=redis\n", "")
    assert old_env == env_file(series=202611)


@pytest.mark.parametrize("series", [None, 0, 202404, 202510, 202512, 202602, 202605, 202608, 202611])
def test_media_stays_at_media_on_every_release(series):
    # upstream 2025.12.0 to 2026.11.0: `ln -s /media /data/media` in the image, so the files
    # Authentik writes under /data/media reach this mount and nothing has to move
    for name in ("server", "worker"):
        vols = [str(v) for v in compose(series=series)["services"][name]["volumes"]]
        assert "/var/data/sksso-prod/media:/media" in vols, (name, vols)
        assert not any(":/data/media" in v or v.split(":")[1] == "/data" for v in vols), (name, vols)


def test_the_branding_helpers_keep_using_media():
    for rel in ("branding/skworld/apply-branding.sh", "branding/_email/apply-email-branding.sh",
                "branding/skworld/media/apply_branding.py"):
        text = (SKSSO / rel).read_text()
        assert "/media/public/" in text and "/data/media" not in text, rel


def test_the_base_url_line_follows_the_fact():
    assert "AUTHENTIK_WEB__BASE_URL" not in env_file()
    assert "AUTHENTIK_WEB__BASE_URL" not in env_file(series=202611, url="")
    text = env_file(series=202611, url="https://sso.render.example.test")
    assert "\nAUTHENTIK_WEB__BASE_URL=https://sso.render.example.test\n" in text
    assert text.count("AUTHENTIK_WEB__BASE_URL=") == 1


def test_an_extra_env_base_url_replaces_the_rendered_line():
    text = env_file(series=202611, url="https://sso.render.example.test",
                    extra_env={"AUTHENTIK_WEB__BASE_URL": "https://x.example.test"})
    assert text.count("AUTHENTIK_WEB__BASE_URL=") == 1
    assert "\nAUTHENTIK_WEB__BASE_URL=https://x.example.test\n" in text


def test_the_base_url_only_fills_an_empty_stored_value_and_the_readme_says_so():
    # Authentik 2026.8 (tenants/apps.py) and 2026.11 (admin/apps.py) read
    # AUTHENTIK_WEB__BASE_URL only to backfill an empty stored Base URL: a UI value wins
    readme = (SKSSO / "README.md").read_text()
    assert "WEB_BASE_URL" in readme and "Base URL precedence" in readme
    assert "never overwritten" in readme
    assert "ln -s /media /data/media" in readme


# ----------------------------------------------- whole deploys, real Ansible

_n = itertools.count()


def _deploy(tmp, vault, env="prod"):
    work = tmp / "work"
    if not (work / "ansible").exists():
        shutil.copytree(rp.ANSIBLE, work / "ansible")
        for task_file in (work / "ansible").glob("**/tasks/*.yml"):
            if task_file.name != "select_vault_file.yml":
                rp.rewrite_task_file(task_file)
    vars_dir = tmp / "vars"
    vars_dir.mkdir(exist_ok=True)
    (vars_dir / "sksso.example.yml").write_text(yaml.safe_dump({"sksso": vault}))
    run_dir = work / f"sksso-{env}-base"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    saved = rp.VARS
    rp.VARS = vars_dir
    try:
        res = rp.run_one(work, "optional", "sksso", env, work / "ansible/optional/sksso" / f"deploy_sksso-{env}.yml", "base")
    finally:
        rp.VARS = saved
    log = (run_dir / "ansible.log").read_text() if (run_dir / "ansible.log").exists() else ""
    assert res["status"] == "PASS", (res["findings"], log[-3000:])
    keep = tmp / f"out{next(_n)}"
    shutil.copytree(run_dir / "out", keep)
    return keep / "var/data"


@pytest.fixture(scope="module")
def tmp_mod(tmp_path_factory):
    return tmp_path_factory.mktemp("sksso-gates-deploy")


@needs_ansible
def test_the_default_deploy_renders_byte_identical_to_main(tmp_mod):
    out = _deploy(tmp_mod, BASE)
    assert (out / "config/sksso-prod/sksso.yml").read_text() == (GOLDEN / "sksso.yml").read_text()
    assert (out / "config/sksso-prod/sksso.env").read_text() == (GOLDEN / "sksso.env").read_text()
    assert (out / "sksso-prod/deploy").read_text() == (GOLDEN / "deploy").read_text()


@needs_ansible
def test_a_2026_11_deploy_drops_redis_keeps_media_and_sets_the_base_url(tmp_mod):
    out = _deploy(tmp_mod, BASE | {"authentik_version": "2026.11.0"})
    doc = yaml.safe_load((out / "config/sksso-prod/sksso.yml").read_text())
    assert "redis" not in doc["services"]
    assert doc["services"]["server"]["image"] == "ghcr.io/goauthentik/server:2026.11.0"
    for name in ("server", "worker"):
        assert "/var/data/sksso-prod/media:/media" in doc["services"][name]["volumes"]
    text = (out / "config/sksso-prod/sksso.env").read_text()
    assert "AUTHENTIK_REDIS__" not in text
    assert "\nAUTHENTIK_WEB__BASE_URL=https://sso.render.example.test\n" in text
    assert 'docker service rm "${STACK_NAME}_redis"' in (out / "sksso-prod/deploy").read_text()


@needs_ansible
def test_web_base_url_overrides_the_computed_host_in_a_deploy(tmp_mod):
    out = _deploy(tmp_mod, BASE | {"authentik_version": "2026.8.7", "WEB_BASE_URL": "https://auth.example.test"})
    text = (out / "config/sksso-prod/sksso.env").read_text()
    assert "\nAUTHENTIK_WEB__BASE_URL=https://auth.example.test\n" in text
    assert text.count("AUTHENTIK_WEB__BASE_URL=") == 1

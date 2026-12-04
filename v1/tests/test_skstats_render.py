"""skstats (Umami) rendered through REAL Ansible (render/render_playbooks.py)
with a given vault, plus the dump sidecar run under bash and the first-install
compose rendered with plain Jinja.

What it pins down:
* every env renders; Umami and Postgres pinned by digest and equal to the
  playbook defaults; Postgres 18 mounts the parent data directory;
* state is bind mounts only: Postgres under /var/data/runtime/skstats-<env>/,
  the nightly dumps under /var/data/skstats-<env>/database-dump, no named
  volume a `--prune` could orphan;
* the public router (`skstats[-env]-api`: tracker script and its renamed
  copies, /api/ with the collect endpoint, shares, links, pixels) NEVER carries
  SSO_MIDDLEWARE and has no error pages; the dashboard router gets
  SSO_MIDDLEWARE only when the vault sets it (default none);
* the routers stay unpublished until the seeded admin/umami login was replaced
  (tasks/admin_bootstrap.yml), and are published from the start once the
  marker exists;
* a missing, short or default APP_SECRET / DB_PASSWORD / ADMIN_PASSWORD fails
  closed without printing the value, as do unpinned images, bad tracker paths
  and a local data path without DATA_NODE.
"""
import re
import shutil
import sys
from pathlib import Path

import jinja2
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "render"))
import render_playbooks as rp  # noqa: E402
import role_render_support as rs  # noqa: E402
import test_db_dump_sidecars as dumps  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")

ROLE = rp.ANSIBLE / "optional" / "skstats"
TEMPLATE = ROLE / "src/config/skstats/skstats.yml.j2"
BASE = rs.example("skstats")
SET = rs.example("skstats", "set")
IMAGE = ("ghcr.io/umami-software/umami:3.5.1@sha256:"
         "3a7d6bc4a873db874c0674fd38cddb2507d416dc7beccacd19e2d196d02222a0")
PG_IMAGE = ("postgres:18.7-alpine@sha256:"
            "0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71")
SECRETS = ("APP_SECRET", "DB_PASSWORD", "ADMIN_PASSWORD")


def ok(tmp, vault, env="prod"):
    return rs.ok(tmp, "skstats", vault, env)


def fails(tmp, vault, env="prod"):
    return rs.fails(tmp, "skstats", vault, env)


def compose(out, env="prod"):
    return yaml.safe_load((out / f"var/data/config/skstats-{env}/skstats.yml").read_text())


def envfile(out, name="skstats.env", env="prod"):
    return rs.env_file(out / f"var/data/config/skstats-{env}/{name}")


def labels(svc):
    return dict(label.split("=", 1) for label in svc["deploy"]["labels"])


def routers(lab, router):
    return {k: v for k, v in lab.items() if k.startswith(f"traefik.http.routers.{router}.")}


@pytest.fixture(scope="module")
def base_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skstats-base"), BASE)


@pytest.fixture(scope="module")
def set_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skstats-set"), BASE | SET)


# --- happy path: defaults ------------------------------------------------------

def test_default_services_and_pinned_images(base_out):
    svcs = compose(base_out)["services"]
    assert sorted(svcs) == ["postgres", "postgres-db-backup", "umami"]
    assert svcs["umami"]["image"] == IMAGE
    assert svcs["postgres"]["image"] == PG_IMAGE == svcs["postgres-db-backup"]["image"]
    for svc in svcs.values():
        assert "@sha256:" in svc["image"]
        assert svc["deploy"]["restart_policy"]["condition"] == "any"
        assert svc["deploy"]["placement"]["constraints"] == ["node.role == worker"]
    assert svcs["umami"]["deploy"]["replicas"] == 1
    assert svcs["postgres"]["deploy"]["replicas"] == 1
    assert svcs["postgres"]["deploy"]["update_config"]["order"] == "stop-first"
    assert svcs["umami"]["networks"] == ["skstats-prod", "cloud-public-prod"]
    assert svcs["postgres"]["networks"] == ["skstats-prod"]
    assert "/api/heartbeat" in svcs["umami"]["healthcheck"]["test"][1]


def test_state_is_bind_mounts_under_var_data_never_named_volumes(base_out):
    doc = compose(base_out)
    assert "volumes" not in doc, "no top-level named volumes"
    svcs = doc["services"]
    assert "volumes" not in svcs["umami"], "Umami is stateless"
    # Postgres 18 keeps its cluster in <mount>/18/docker: mount the parent.
    assert svcs["postgres"]["volumes"] == ["/var/data/runtime/skstats-prod/postgres:/var/lib/postgresql"]
    assert svcs["postgres-db-backup"]["volumes"] == ["/var/data/skstats-prod/database-dump:/dump"]
    for svc in svcs.values():
        for vol in svc.get("volumes", []):
            assert vol.startswith("/var/data/"), vol


def test_default_env(base_out):
    e = envfile(base_out)
    assert e["DATABASE_URL"] == f"postgresql://umami:{BASE['DB_PASSWORD']}@postgres:5432/umami"
    assert e["APP_SECRET"] == BASE["APP_SECRET"]
    assert e["DISABLE_TELEMETRY"] == "1" and e["DISABLE_UPDATES"] == "1"
    for key in ("TWO_FACTOR_ENCRYPTION_KEY", "TRACKER_SCRIPT_NAME", "COLLECT_API_ENDPOINT", "PRIVATE_MODE"):
        assert key not in e
    # the visitor IP and country come from the edge, not from headers a visitor can send
    assert e["CLIENT_IP_HEADER"] == "x-real-ip" and e["SKIP_LOCATION_HEADERS"] == "1"
    assert "ADMIN_PASSWORD" not in (base_out / "var/data/config/skstats-prod/skstats.env").read_text()
    pg = envfile(base_out, "postgres.env")
    assert pg["POSTGRES_PASSWORD"] == BASE["DB_PASSWORD"] and pg["POSTGRES_DB"] == "umami"
    bk = envfile(base_out, "postgres-backup.env")
    assert bk["PGPASSWORD"] == BASE["DB_PASSWORD"] and bk["BACKUP_KEEP_DAYS"] == "7"
    assert bk["BACKUP_FREQUENCY"] == "86400"


def test_default_routers_public_paths_and_no_sso(base_out):
    lab = labels(compose(base_out)["services"]["umami"])
    assert lab["traefik.enable"] == "true"
    assert lab["traefik.http.routers.skstats.rule"] == "Host(`skstats.render.example.test`)"
    assert lab["traefik.http.routers.skstats.middlewares"] == "default-no-crowdsec@file"
    assert "traefik.http.routers.skstats.tls.options" not in lab
    api = lab["traefik.http.routers.skstats-api.rule"]
    assert api.startswith("Host(`skstats.render.example.test`) && (")
    for part in ("Path(`/script.js`)", "Path(`/recorder.js`)", "PathPrefix(`/api/`)",
                 "PathPrefix(`/share/`)", "PathPrefix(`/q/`)", "PathPrefix(`/p/`)",
                 "PathPrefix(`/_next/`)", "PathPrefix(`/images/`)", "Path(`/datamaps.world.json`)"):
        assert part in api, part
    assert lab["traefik.http.routers.skstats-api.middlewares"] == "default-no-error-pages@file"
    assert int(lab["traefik.http.routers.skstats-api.priority"]) > int(lab["traefik.http.routers.skstats.priority"])
    assert lab["traefik.http.services.skstats.loadbalancer.server.port"] == "3000"
    assert not any(k.startswith("traefik.http.routers.skstats-outpost") for k in lab)


def test_password_with_url_special_characters_is_encoded(tmp_path):
    special = "p@ss/w:rd?with#chars-0123"  # URL-special characters, not a credential
    out = ok(tmp_path, BASE | {"DB_PASSWORD": special})
    assert envfile(out)["DATABASE_URL"].startswith("postgresql://umami:p%40ss%2Fw%3Ard%3Fwith%23chars-0123@postgres:5432/")
    assert envfile(out, "postgres.env")["POSTGRES_PASSWORD"] == special


@pytest.mark.parametrize("env,host,router,subnet", [
    ("dev", "skstats-dev.render.example.test", "skstats-dev", "172.16.95.0/24"),
    ("staging", "skstats-staging.render.example.test", "skstats-staging", "172.16.94.0/24"),
    ("prod", "skstats.render.example.test", "skstats", "172.16.93.0/24"),
])
def test_every_env_renders_with_its_host_router_and_subnet(tmp_path, env, host, router, subnet):
    out = ok(tmp_path, BASE, env)
    svcs = compose(out, env)["services"]
    lab = labels(svcs["umami"])
    assert lab[f"traefik.http.routers.{router}.rule"] == f"Host(`{host}`)"
    assert "authentik" not in lab[f"traefik.http.routers.{router}-api.middlewares"]
    assert svcs["postgres"]["volumes"] == [f"/var/data/runtime/skstats-{env}/postgres:/var/lib/postgresql"]
    assert f"skstats-{env}" in svcs["umami"]["networks"]
    assert subnet in (ROLE / f"deploy_skstats-{env}.yml").read_text()


# --- every knob set: SSO on the dashboard, renamed tracker ------------------------

def test_sso_only_on_the_dashboard_never_on_the_public_router(set_out):
    lab = labels(compose(set_out)["services"]["umami"])
    assert lab["traefik.http.routers.skstats.middlewares"] == "crowdsec-bouncer@file,default@file,authentik@file"
    api = routers(lab, "skstats-api")
    assert api, "the public router must exist with SSO on"
    assert not any("authentik" in v for v in api.values()), api
    assert lab["traefik.http.routers.skstats-api.middlewares"] == "crowdsec-bouncer@file,default-no-error-pages@file"
    assert lab["traefik.http.routers.skstats-outpost.rule"] == (
        "Host(`stats.example.test`) && PathPrefix(`/outpost.goauthentik.io/`)")
    assert lab["traefik.http.routers.skstats-outpost.service"] == "sksso-alt-server@swarm"
    assert lab["traefik.http.routers.skstats.tls.options"] == "modern@file"


@pytest.mark.parametrize("sso", ["authentik@file", "authentik-alt@file"])
def test_public_router_never_gets_any_sso_middleware(tmp_path, sso):
    out = ok(tmp_path, BASE | {"SSO_MIDDLEWARE": sso})
    lab = labels(compose(out)["services"]["umami"])
    assert lab["traefik.http.routers.skstats.middlewares"].endswith("," + sso)
    assert sso not in lab["traefik.http.routers.skstats-api.middlewares"]
    assert lab["traefik.http.routers.skstats-outpost.service"] == "sksso-server@swarm"


def test_renamed_tracker_and_collect_endpoint_stay_public(set_out):
    lab = labels(compose(set_out)["services"]["umami"])
    api = lab["traefik.http.routers.skstats-api.rule"]
    for part in ("Path(`/insights.js`)", "Path(`/assets/app.js`)", "Path(`/api/hello`)",
                 "Path(`/script.js`)", "PathPrefix(`/pixel/`)"):
        assert part in api, part
    e = envfile(set_out)
    assert e["TRACKER_SCRIPT_NAME"] == "/insights.js,/assets/app.js"
    assert e["COLLECT_API_ENDPOINT"] == "/api/hello"


def test_tracker_names_as_a_list_and_a_collect_path_outside_api(tmp_path):
    out = ok(tmp_path, BASE | {"TRACKER_SCRIPT_NAME": ["a.js", "/b/c.js"], "COLLECT_API_ENDPOINT": "collect"})
    api = labels(compose(out)["services"]["umami"])["traefik.http.routers.skstats-api.rule"]
    assert "Path(`/a.js`)" in api and "Path(`/b/c.js`)" in api and "Path(`/collect`)" in api
    assert envfile(out)["COLLECT_API_ENDPOINT"] == "/collect"


def test_set_pass_settings(set_out):
    svcs = compose(set_out)["services"]
    assert svcs["umami"]["image"] == SET["UMAMI_IMAGE"]
    assert svcs["postgres"]["image"] == SET["POSTGRES_IMAGE"] == svcs["postgres-db-backup"]["image"]
    assert svcs["umami"]["deploy"]["replicas"] == 2
    assert svcs["umami"]["deploy"]["placement"]["constraints"] == SET["PLACEMENT_CONSTRAINTS"]
    pin = "node.hostname == render-node-1"
    assert pin in svcs["postgres"]["deploy"]["placement"]["constraints"]
    assert pin in svcs["postgres-db-backup"]["deploy"]["placement"]["constraints"]
    assert pin not in svcs["umami"]["deploy"]["placement"]["constraints"]
    assert svcs["postgres"]["volumes"] == ["/var/lib/skstats-render/postgres:/var/lib/postgresql"]
    e = envfile(set_out)
    assert e["TWO_FACTOR_ENCRYPTION_KEY"] == SET["TWO_FACTOR_ENCRYPTION_KEY"]
    assert e["DISABLE_TELEMETRY"] == "0" and "DISABLE_UPDATES" not in e and e["PRIVATE_MODE"] == "1"
    assert e["IGNORE_IP"] == "192.0.2.0/24" and e["SALT_ROTATION"] == "week"
    assert e["REMOVE_TRAILING_SLASH"] == "1"
    assert e["CLIENT_IP_HEADER"] == "x-forwarded-for"
    assert "SKIP_LOCATION_HEADERS" not in e, "CLOUDFLARED: Cloudflare's country headers are trusted"
    bk = envfile(set_out, "postgres-backup.env")
    assert bk["BACKUP_KEEP_DAYS"] == "14" and bk["BACKUP_FREQUENCY"] == "43200"


def test_cloudflared_reads_the_cloudflare_client_ip(tmp_path):
    out = ok(tmp_path, BASE | {"CLOUDFLARED": True})
    e = envfile(out)
    assert e["CLIENT_IP_HEADER"] == "cf-connecting-ip" and "SKIP_LOCATION_HEADERS" not in e


# --- the seeded admin login gates publishing -------------------------------------

def _first_install_compose(publish):
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True)
    text = env.from_string(TEMPLATE.read_text()).render(
        env="prod", skstats={}, sks_host="skstats.example.test", sks_router="skstats",
        sks_middlewares="default-no-crowdsec@file", sks_sso_middleware="", sks_tls_options="none",
        sks_public_paths=["/script.js"], sks_public_prefixes=["/api/"], sks_pg_image=PG_IMAGE,
        sks_pg_path="/var/data/runtime/skstats-prod/postgres",
        sks_dump_path="/var/data/skstats-prod/database-dump", sks_data_node="", sks_publish=publish)
    return labels(yaml.safe_load(text)["services"]["umami"])


def test_first_install_compose_is_unpublished_until_the_bootstrap_ran():
    assert _first_install_compose(False)["traefik.enable"] == "false"
    assert _first_install_compose(True)["traefik.enable"] == "true"


def test_first_install_runs_the_bootstrap_then_publishes(base_out):
    # No marker on the render host: the bootstrap ran, wrote the marker and
    # the second (publishing) deploy was rendered.
    assert (base_out / "_copy/var/data/runtime/skstats-prod/postgres/.skstats-admin-bootstrapped").exists()
    assert any("admin_bootstrap" in p.name for p in (base_out / "_shell").iterdir())


def test_redeploy_with_marker_publishes_from_the_start(tmp_path):
    pg = tmp_path / "pg"
    pg.mkdir()
    (pg / ".skstats-admin-bootstrapped").write_text("x\n")
    out = ok(tmp_path, BASE | {"POSTGRES_PATH": str(pg), "DATA_NODE": "render-node-1"})
    assert labels(compose(out)["services"]["umami"])["traefik.enable"] == "true"
    assert not (out / "_copy" / str(pg).lstrip("/") / ".skstats-admin-bootstrapped").exists()
    assert not any("admin_bootstrap" in p.name for p in (out / "_shell").iterdir())


def test_bootstrap_sends_the_password_on_stdin_only_and_is_no_log():
    tasks = yaml.safe_load((ROLE / "tasks/admin_bootstrap.yml").read_text())
    run = tasks[0]
    assert run["no_log"] is True
    assert "ADMIN_PASSWORD" in run["command"]["stdin"]
    assert not any("ADMIN_PASSWORD" in a for a in run["command"]["argv"])
    assert "{{ sks_image }}" in run["command"]["argv"], "the bootstrap runs the pinned Umami image"
    fail = next(t for t in tasks if "fail" in t)
    assert "changed-elsewhere" in fail["when"]


# --- refusals ----------------------------------------------------------------------

@pytest.mark.parametrize("key", SECRETS)
def test_missing_secret_fails_closed(tmp_path, key):
    log = fails(tmp_path, {k: v for k, v in BASE.items() if k != key})
    assert "skstats needs APP_SECRET" in log


@pytest.mark.parametrize("key,value", [
    ("APP_SECRET", "s3cr3tVal9-too-short"),
    ("DB_PASSWORD", "s3cr3tVal9"),
    ("ADMIN_PASSWORD", "s3cr3tVal9"),
    ("ADMIN_PASSWORD", "umami"),
    ("TWO_FACTOR_ENCRYPTION_KEY", "s3cr3tVal9-not-64-hex"),
])
def test_short_default_or_malformed_secret_fails_without_printing_it(tmp_path, key, value):
    log = fails(tmp_path, BASE | {key: value})
    assert "skstats needs APP_SECRET" in log
    assert "s3cr3tVal9" not in log


def test_missing_vault_block_fails(tmp_path):
    res, _ = rs.render(tmp_path, "skstats", {})
    assert res["status"] != "PASS"


@pytest.mark.parametrize("knob", ["UMAMI_IMAGE", "POSTGRES_IMAGE"])
def test_unpinned_image_fails(tmp_path, knob):
    assert "must be pinned by digest" in fails(tmp_path, BASE | {knob: "example/image:latest"})


@pytest.mark.parametrize("over", [
    {"TRACKER_SCRIPT_NAME": "bad name.js"},
    {"COLLECT_API_ENDPOINT": "/api/send?x=1"},
    {"EXTRA_PUBLIC_PREFIXES": "/pixel/"},
    {"REPLICAS": -1},
])
def test_bad_path_knobs_fail(tmp_path, over):
    fails(tmp_path, BASE | over)


def test_local_postgres_path_without_data_node_fails(tmp_path):
    assert "DATA_NODE is empty" in fails(tmp_path, BASE | {"POSTGRES_PATH": "/srv/skstats/pg"})


# --- dump sidecar, run for real under bash ------------------------------------------

SIDECAR = (
    "skstats/src/config/skstats/skstats.yml.j2",
    "postgres-db-backup",
    "skstats/src/config/skstats/postgres-backup.env.j2",
    ".psql",
    lambda knobs: {"app": "skstats", "env": "prod", "skstats": dict(DB_PASSWORD="x", **knobs)},
    "BACKUP_KEEP_DAYS", None,
)


@pytest.fixture
def sidecar(monkeypatch):
    monkeypatch.setitem(dumps.SIDECARS, "skstats", SIDECAR)
    return "skstats"


def test_dump_script_shape(sidecar):
    script = dumps._script(sidecar)
    assert "<<" not in script and "`" not in script
    assert "$" not in script.replace("$$", ""), "every $ must be $$ for docker stack deploy"
    assert "pg_dump " in script and "-Fc" in script


def test_dump_each_run_writes_a_new_file_and_failures_keep_good_ones(sidecar, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    finals, others, dump = dumps._run(sidecar, tmp_path / "a", iterations=3, fail_after=99)
    assert len(finals) == 3 and others == []
    finals, others, dump = dumps._run(sidecar, tmp_path / "b", iterations=4, fail_after=2)
    assert len(finals) == 2 and others == [], (finals, others)


def test_dump_retention_prunes_only_old_dumps(sidecar, tmp_path):
    old, recent = "dump_01-01-2020_00_00_00.psql", "dump_02-01-2020_00_00_00.psql"
    finals, _, _ = dumps._run(sidecar, tmp_path, iterations=1, fail_after=99,
                              keep_days="7", pre_existing=[(old, 8), (recent, 3)])
    assert old not in finals and recent in finals and len(finals) == 2


# --- static ------------------------------------------------------------------------

def test_playbook_default_images_equal_the_compose_literals():
    template = TEMPLATE.read_text()
    for env in ("dev", "staging", "prod"):
        pb = (ROLE / f"deploy_skstats-{env}.yml").read_text()
        assert re.search(r'sks_default_image: "([^"]+)"', pb).group(1) == IMAGE, env
        assert re.search(r'sks_default_pg_image: "([^"]+)"', pb).group(1) == PG_IMAGE, env
    assert template.count(f"default('{IMAGE}', true)") == 1
    assert template.count(f"default('{PG_IMAGE}', true)") == 2


def test_env_playbooks_differ_only_in_env_and_subnets():
    def norm(text):
        text = re.sub(r"(?<![A-Za-z])(dev|staging|prod)(?![A-Za-z])", "ENV", text)
        return re.sub(r"\d+\.\d+\.\d+\.\d+/\d+", "CIDR", text)
    prod = norm((ROLE / "deploy_skstats-prod.yml").read_text())
    for env in ("dev", "staging"):
        assert norm((ROLE / f"deploy_skstats-{env}.yml").read_text()) == prod, env


def test_env_files_are_root_only_and_never_logged():
    pb = (ROLE / "deploy_skstats-prod.yml").read_text()
    block = pb.split("Process {{ app }} environment templates")[1].split("- name:")[0]
    assert "mode: '0600'" in block and "no_log: true" in block

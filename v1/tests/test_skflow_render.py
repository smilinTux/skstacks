"""skflow's deploy rendered through REAL Ansible (render/render_playbooks.py)
with a given vault: the digest-pinned Windmill and Postgres images, the
service set with the stack's own database and with an external DATABASE_URL,
the URL-encoded database password, the router set without and with
SSO_MIDDLEWARE (the API router never gets forward auth, the outpost route goes
to sksso), the data path / data node guard, and loud failures for a missing
or short password, an unpinned image and a bad SSO_EXEMPT_PREFIXES."""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "render"))
import render_playbooks as rp  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")

ROLE = rp.ANSIBLE / "optional" / "skflow"
BASE = yaml.safe_load((rp.VARS / "skflow.example.yml").read_text())["skflow"]
SET = yaml.safe_load((rp.VARS / "skflow.set.yml").read_text())["skflow"]
IMAGE = ("ghcr.io/windmill-labs/windmill:1.882.0@sha256:"
         "c5d60c73d12ed2839a8598edfcbe29f13eb1062b8e2e7e8112b985b0fb24ebc8")
PG_IMAGE = ("postgres:18.7-alpine@sha256:"
            "0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71")
PG_BACKUP_IMAGE = ("postgres:18.7-bookworm@sha256:"
                   "194e55feb2597b1465dbee81cc9fd8d204566cd2eb42c8d22fd6c931a38781b1")


def render(tmp: Path, vault, env: str = "prod") -> tuple[dict, Path]:
    work = tmp / "work"
    if not (work / "ansible").exists():
        shutil.copytree(rp.ANSIBLE, work / "ansible")
        for task_file in (work / "ansible").glob("**/tasks/*.yml"):
            if task_file.name != "select_vault_file.yml":
                rp.rewrite_task_file(task_file)
    vars_dir = tmp / "vars"
    vars_dir.mkdir(exist_ok=True)
    doc = {} if vault is None else {"skflow": vault}
    (vars_dir / "skflow.example.yml").write_text(yaml.safe_dump(doc))
    run_dir = work / f"skflow-{env}-base"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    saved = rp.VARS
    rp.VARS = vars_dir
    try:
        pb = work / "ansible" / "optional" / "skflow" / f"deploy_skflow-{env}.yml"
        res = rp.run_one(work, "optional", "skflow", env, pb, "base")
    finally:
        rp.VARS = saved
    res["log"] = (run_dir / "ansible.log").read_text() if (run_dir / "ansible.log").exists() else ""
    return res, run_dir / "out"


def ok(tmp, vault, env="prod"):
    res, out = render(tmp, vault, env)
    assert res["status"] == "PASS", (res["findings"], res["log"][-3000:])
    return out


def fails(tmp, vault, env="prod"):
    res, _ = render(tmp, vault, env)
    assert res["status"] == "FAIL", "the deploy rendered although it must refuse this vault"
    return res["log"]


def compose(out, env="prod"):
    return yaml.safe_load((out / f"var/data/config/skflow-{env}/skflow.yml").read_text())


def envfile(out, name="skflow.env", env="prod"):
    lines = (out / f"var/data/config/skflow-{env}/{name}").read_text().splitlines()
    return dict(l.split("=", 1) for l in lines if l and not l.startswith("#"))


def labels(svc):
    return dict(l.split("=", 1) for l in svc["deploy"]["labels"])


@pytest.fixture(scope="module")
def base_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skflow-base"), BASE)


@pytest.fixture(scope="module")
def set_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skflow-set"), BASE | SET)


# --- happy path: defaults --------------------------------------------------

def test_default_services_images_and_modes(base_out):
    svcs = compose(base_out)["services"]
    assert sorted(svcs) == ["postgres", "postgres-db-backup", "server", "worker"]
    assert svcs["server"]["image"] == IMAGE and svcs["worker"]["image"] == IMAGE
    assert svcs["postgres"]["image"] == PG_IMAGE and svcs["postgres-db-backup"]["image"] == PG_BACKUP_IMAGE
    assert svcs["server"]["environment"] == ["MODE=server"]
    assert svcs["worker"]["environment"] == ["MODE=worker", "WORKER_GROUP=default"]
    assert svcs["worker"]["deploy"]["replicas"] == 2
    assert svcs["postgres"]["deploy"]["replicas"] == 1
    assert svcs["postgres"]["deploy"]["update_config"]["order"] == "stop-first"
    for svc in svcs.values():
        assert svc["deploy"]["restart_policy"]["condition"] == "any"
        assert svc["deploy"]["placement"]["constraints"] == ["node.role == worker"]
    assert svcs["server"]["networks"] == ["skflow-prod", "cloud-public-prod"]
    assert svcs["worker"]["networks"] == ["skflow-prod"]
    assert "8000/api/version" in svcs["server"]["healthcheck"]["test"][1]
    assert svcs["postgres"]["volumes"] == ["/var/data/runtime/skflow-prod/postgres:/var/lib/postgresql"]
    assert svcs["postgres-db-backup"]["volumes"] == ["/var/data/skflow-prod/database-dump:/dump"]
    assert "pg_dumpall" in svcs["postgres-db-backup"]["entrypoint"][2]


def test_default_env_points_at_the_stack_postgres(base_out):
    e = envfile(base_out)
    assert e["DATABASE_URL"] == (
        f"postgres://windmill:{BASE['DB_PASSWORD']}@postgres:5432/windmill?sslmode=disable")
    assert e["BASE_URL"] == "https://skflow.render.example.test"
    assert e["DISABLE_NSJAIL"] == "true"
    assert "SUPERADMIN_SECRET" not in e and "COOKIE_DOMAIN" not in e
    assert envfile(base_out, "postgres.env")["POSTGRES_PASSWORD"] == BASE["DB_PASSWORD"]
    assert envfile(base_out, "postgres-backup.env")["PGPASSWORD"] == BASE["DB_PASSWORD"]


def test_default_single_router_no_sso(base_out):
    lab = labels(compose(base_out)["services"]["server"])
    assert lab["traefik.http.routers.skflow.rule"] == "Host(`skflow.render.example.test`)"
    assert lab["traefik.http.routers.skflow.middlewares"] == "default-no-crowdsec@file"
    assert "traefik.http.routers.skflow.tls.options" not in lab  # default TLS options (skstacks #463)
    assert lab["traefik.http.services.skflow.loadbalancer.server.port"] == "8000"
    assert not any(k.startswith("traefik.http.routers.skflow-outpost") for k in lab)
    # the API (webhooks, job runs, tokens) gets its own router without error-pages (test_error_pages_api_paths.py)
    assert lab["traefik.http.routers.skflow-api.rule"] == "Host(`skflow.render.example.test`) && (PathPrefix(`/api/`))"
    assert lab["traefik.http.routers.skflow-api.middlewares"] == "default-no-crowdsec-no-error-pages@file"


def test_env_files_are_root_only_and_never_logged():
    pb = (ROLE / "deploy_skflow-prod.yml").read_text()
    block = pb.split("Process {{ app }} environment templates")[1].split("- name:")[0]
    assert "mode: '0600'" in block and "no_log: true" in block


def test_password_with_url_special_characters_is_encoded(tmp_path):
    special = "p@ss/w:rd?with#chars"  # URL-special characters, not a credential
    out = ok(tmp_path, BASE | {"DB_PASSWORD": special})
    encoded = "p%40ss%2Fw%3Ard%3Fwith%23chars"
    assert envfile(out)["DATABASE_URL"].startswith("postgres://windmill:" + encoded + "@postgres:5432/")
    assert envfile(out, "postgres.env")["POSTGRES_PASSWORD"] == special


@pytest.mark.parametrize("env,host,router,subnet", [
    ("dev", "skflow-dev.render.example.test", "skflow-dev", "172.16.248.0/24"),
    ("staging", "skflow-staging.render.example.test", "skflow-staging", "172.16.247.0/24"),
])
def test_dev_and_staging_hosts_routers_and_subnets(tmp_path, env, host, router, subnet):
    out = ok(tmp_path, BASE, env)
    lab = labels(compose(out, env)["services"]["server"])
    assert lab[f"traefik.http.routers.{router}.rule"] == f"Host(`{host}`)"
    assert subnet in (ROLE / f"deploy_skflow-{env}.yml").read_text()


# --- every knob set: external db, SSO --------------------------------------

def test_set_pass_external_database_drops_postgres_and_backup(set_out):
    svcs = compose(set_out)["services"]
    assert sorted(svcs) == ["server", "worker", "worker-catchup", "worker-native"]
    assert envfile(set_out)["DATABASE_URL"] == SET["DATABASE_URL"]
    assert svcs["server"]["image"] == SET["WINDMILL_IMAGE"]


def test_set_pass_workers_and_settings(set_out):
    svcs = compose(set_out)["services"]
    assert svcs["worker"]["deploy"]["replicas"] == 3
    assert svcs["worker"]["environment"] == ["MODE=worker", "WORKER_GROUP=docs", "DATABASE_CONNECTIONS=5"]
    assert svcs["worker-native"]["environment"] == ["MODE=worker", "WORKER_GROUP=native", "NATIVE_MODE=true",
                                                     "DATABASE_CONNECTIONS=5"]
    assert svcs["server"]["deploy"]["replicas"] == 2
    assert svcs["server"]["deploy"]["placement"]["constraints"] == SET["PLACEMENT_CONSTRAINTS"]
    e = envfile(set_out)
    assert e["SUPERADMIN_SECRET"] == SET["SUPERADMIN_SECRET"]
    assert e["COOKIE_DOMAIN"] == "example.test" and e["DISABLE_NSJAIL"] == "false"
    assert e["ZOMBIE_JOB_TIMEOUT"] == "60" and e["RUST_LOG"] == "debug" and e["JSON_FMT"] == "true"


def test_set_pass_sso_routers(set_out):
    lab = labels(compose(set_out)["services"]["server"])
    assert lab["traefik.http.routers.skflow.middlewares"] == "crowdsec-bouncer@file,default@file,authentik@file"
    assert lab["traefik.http.routers.skflow-api.rule"] == (
        "Host(`skflow.example.test`) && (PathPrefix(`/api/`) || PathPrefix(`/ws/`))")
    assert "authentik" not in lab["traefik.http.routers.skflow-api.middlewares"]
    assert lab["traefik.http.routers.skflow-outpost.rule"] == (
        "Host(`skflow.example.test`) && PathPrefix(`/outpost.goauthentik.io/`)")
    assert lab["traefik.http.routers.skflow-outpost.service"] == "sksso-alt-server@swarm"
    assert not any(k.endswith(".tls.options") for k in lab)


@pytest.mark.parametrize("env,service", [("prod", "sksso-server@swarm"), ("dev", "sksso-dev-server@swarm")])
def test_sso_outpost_defaults_to_the_sksso_server_of_the_same_env(tmp_path, env, service):
    out = ok(tmp_path, BASE | {"SSO_MIDDLEWARE": "authentik@file"}, env)
    sfx = "" if env == "prod" else f"-{env}"
    lab = labels(compose(out, env)["services"]["server"])
    assert lab[f"traefik.http.routers.skflow{sfx}-outpost.service"] == service
    assert lab[f"traefik.http.routers.skflow{sfx}-api.rule"].endswith("(PathPrefix(`/api/`))")


def test_empty_exempt_list_puts_everything_behind_sso(tmp_path):
    out = ok(tmp_path, BASE | {"SSO_MIDDLEWARE": "authentik@file", "SSO_EXEMPT_PREFIXES": []})
    lab = labels(compose(out)["services"]["server"])
    assert not any(k.startswith("traefik.http.routers.skflow-api") for k in lab)
    assert "traefik.http.routers.skflow-outpost.rule" in lab


def test_data_node_pins_only_the_database_services(tmp_path):
    out = ok(tmp_path, BASE | {"DATA_NODE": "node-1", "POSTGRES_PATH": "/srv/skflow/pg", "DUMP_PATH": "/srv/skflow/dump"})
    svcs = compose(out)["services"]
    pin = "node.hostname == node-1"
    assert pin in svcs["postgres"]["deploy"]["placement"]["constraints"]
    assert pin in svcs["postgres-db-backup"]["deploy"]["placement"]["constraints"]
    assert pin not in svcs["server"]["deploy"]["placement"]["constraints"]
    assert svcs["postgres"]["volumes"] == ["/srv/skflow/pg:/var/lib/postgresql"]


# --- refusals ----------------------------------------------------------------

@pytest.mark.parametrize("vault", [
    {k: v for k, v in BASE.items() if k != "DB_PASSWORD"},
    BASE | {"DB_PASSWORD": "x" * 10},  # shorter than the 16-character minimum
])
def test_missing_or_short_db_password_fails(tmp_path, vault):
    log = fails(tmp_path, vault)
    assert "needs DB_PASSWORD" in log
    assert "s3cr3tVal9" not in log  # the refusal never prints the value


def test_external_database_url_needs_no_password(tmp_path):
    vault = {k: v for k, v in BASE.items() if k != "DB_PASSWORD"} | {"DATABASE_URL": "postgres://u@db.example.test/w"}
    ok(tmp_path, vault)


def test_short_superadmin_secret_fails(tmp_path):
    assert "SUPERADMIN_SECRET" in fails(tmp_path, BASE | {"SUPERADMIN_SECRET": "too-short"})


def test_missing_vault_block_fails(tmp_path):
    assert "no skflow vault block" in fails(tmp_path, None)


@pytest.mark.parametrize("knob", ["WINDMILL_IMAGE", "POSTGRES_IMAGE", "POSTGRES_BACKUP_IMAGE"])
def test_unpinned_image_fails(tmp_path, knob):
    assert "must be pinned by digest" in fails(tmp_path, BASE | {knob: "example/image:latest"})


@pytest.mark.parametrize("value", ["/api/", ["api/"], ["/api/ with space"]])
def test_bad_exempt_prefixes_fail(tmp_path, value):
    fails(tmp_path, BASE | {"SSO_MIDDLEWARE": "authentik@file", "SSO_EXEMPT_PREFIXES": value})


def test_negative_worker_replicas_fail(tmp_path):
    fails(tmp_path, BASE | {"WORKER_REPLICAS": -1})


def test_local_postgres_path_without_data_node_fails(tmp_path):
    assert "DATA_NODE is empty" in fails(tmp_path, BASE | {"POSTGRES_PATH": "/srv/skflow/pg"})


# --- static ------------------------------------------------------------------

def test_playbook_default_images_equal_the_compose_literals():
    template = (ROLE / "src/config/skflow/skflow.yml.j2").read_text()
    for env in ("dev", "staging", "prod"):
        pb = (ROLE / f"deploy_skflow-{env}.yml").read_text()
        assert re.search(r'sf_default_image: "([^"]+)"', pb).group(1) == IMAGE, env
        assert re.search(r'sf_default_pg_image: "([^"]+)"', pb).group(1) == PG_IMAGE, env
        assert re.search(r'sf_default_pg_backup_image: "([^"]+)"', pb).group(1) == PG_BACKUP_IMAGE, env
    # server, worker, worker-native, and the TAGGED_WORKERS pool.
    assert template.count(f"default('{IMAGE}', true)") == 4
    assert template.count(f"default('{PG_IMAGE}', true)") == 1
    assert template.count(f"default('{PG_BACKUP_IMAGE}', true)") == 1


def test_env_playbooks_differ_only_in_env_and_subnets():
    def norm(text):
        text = re.sub(r"(?<![A-Za-z])(dev|staging|prod)(?![A-Za-z])", "ENV", text)
        return re.sub(r"\d+\.\d+\.\d+\.\d+/\d+", "CIDR", text)
    prod = norm((ROLE / "deploy_skflow-prod.yml").read_text())
    for env in ("dev", "staging"):
        assert norm((ROLE / f"deploy_skflow-{env}.yml").read_text()) == prod, env


# ---------------------------------------------------------------------------
# TAGGED_WORKERS: a tag-scoped pool, so a slow or bursty script gets its own
# workers instead of starving the shared ones.
#
# Added 2026-11-04 after comparing a live production stack with this config.
# The fwe talk_catchup pool existed only as a hand-made standalone service
# (`docker service create skflow-catchup-worker`, no stack namespace label), so
# it was invisible here: a rebuild from this config would simply not have it.
# ---------------------------------------------------------------------------


def test_tagged_workers_absent_by_default(base_out):
    """Existing deployments must render exactly as before."""
    svcs = compose(base_out)["services"]
    assert not [n for n in svcs if n.startswith("worker-") and n != "worker-native"]


def test_tagged_worker_renders_one_service_per_entry(set_out):
    svcs = compose(set_out)["services"]
    assert "worker-catchup" in svcs, sorted(svcs)
    w = svcs["worker-catchup"]
    assert w["environment"] == [
        "MODE=worker",
        "WORKER_GROUP=default",
        "WORKER_TAGS=fwe-catchup",
        "DATABASE_CONNECTIONS=5",
    ]
    assert w["deploy"]["replicas"] == 2
    assert w["image"] == SET["WINDMILL_IMAGE"]


def test_tagged_worker_inherits_shared_worker_resources(set_out):
    """An entry that names no limits follows the shared worker, not a new default."""
    svcs = compose(set_out)["services"]
    shared = svcs["worker"]["deploy"]["resources"]
    tagged = svcs["worker-catchup"]["deploy"]["resources"]
    assert tagged["limits"] == shared["limits"]
    assert tagged["reservations"] == shared["reservations"]


def test_tagged_worker_is_labelled_with_its_tags(set_out):
    labels = compose(set_out)["services"]["worker-catchup"]["deploy"]["labels"]
    assert "com.skt.worker-tags=fwe-catchup" in labels
    assert "com.skt.app=skflow" in labels


# --- Postgres 18 data-mount layout (default 18; a 17 pin keeps the old mount) ---------

def test_default_postgres_mounts_the_parent_dir(base_out):
    pg = compose(base_out)["services"]["postgres"]
    assert pg["image"] == PG_IMAGE
    assert "/var/data/runtime/skflow-prod/postgres:/var/lib/postgresql" in pg["volumes"]
    assert not any(v.endswith(":/var/lib/postgresql/data") for v in pg["volumes"])


def test_postgres_17_pin_keeps_the_pre_18_data_dir(tmp_path):
    pin17 = "postgres:17.12-alpine@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73"
    out = ok(tmp_path, BASE | {"POSTGRES_IMAGE": pin17,
                               "POSTGRES_BACKUP_IMAGE": "postgres:17.12-bookworm@sha256:" + "e" * 64})
    pg = compose(out)["services"]["postgres"]
    assert pg["image"] == pin17
    assert pg["volumes"] == ["/var/data/runtime/skflow-prod/postgres:/var/lib/postgresql/data"]


def test_postgres_18_pin_mounts_the_parent_dir(tmp_path):
    pin18 = "postgres:18.6-alpine@sha256:" + "d" * 64
    out = ok(tmp_path, BASE | {"POSTGRES_IMAGE": pin18,
                               "POSTGRES_BACKUP_IMAGE": "postgres:18.6@sha256:" + "e" * 64})
    pg = compose(out)["services"]["postgres"]
    assert pg["image"] == pin18
    assert "/var/data/runtime/skflow-prod/postgres:/var/lib/postgresql" in pg["volumes"]
    assert not any(v.endswith(":/var/lib/postgresql/data") for v in pg["volumes"])


# DNS: optional resolvers for the job-running services only (worker,
# worker-native, tagged pools); the server and the database never need it.
def test_dns_absent_by_default(base_out):
    assert not any("dns" in s for s in compose(base_out)["services"].values())


def test_dns_on_every_worker_and_nowhere_else(tmp_path):
    out = ok(tmp_path, BASE | {"DNS": ["192.0.2.53", "192.0.2.54"],
                               "TAGGED_WORKERS": [{"name": "slow", "tags": "slow"}]})
    services = compose(out)["services"]
    with_dns = sorted(n for n, s in services.items() if s.get("dns") == ["192.0.2.53", "192.0.2.54"])
    assert with_dns == sorted(n for n in services if n.startswith("worker")), with_dns
    assert "worker-slow" in with_dns and "server" not in with_dns


def test_worker_stop_grace_absent_by_default(base_out):
    assert not any("stop_grace_period" in s for s in compose(base_out)["services"].values())


def test_worker_stop_grace_on_every_worker_and_nowhere_else(tmp_path):
    out = ok(tmp_path, BASE | {"WORKER_STOP_GRACE_PERIOD": "20m",
                               "TAGGED_WORKERS": [{"name": "slow", "tags": "slow"}]})
    services = compose(out)["services"]
    graced = sorted(n for n, s in services.items() if s.get("stop_grace_period") == "20m")
    assert graced == sorted(n for n in services if n.startswith("worker")), graced


# --- Postgres connection budget ------------------------------------------------

sys.path.insert(0, str(ROLE / "filter_plugins"))
from skflow_budget import skflow_connection_budget as budget  # noqa: E402

KNOBS = {"POSTGRES_MAX_CONNECTIONS": 250, "SERVER_DATABASE_CONNECTIONS": 30, "WORKER_DATABASE_CONNECTIONS": 4}


def test_budget_one_server_two_workers_at_defaults_fits():
    b = budget({})
    assert (b["needed"], b["required"], b["effective"], b["ok"]) == (60, 78, 100, True)


def test_budget_seventeen_workers_at_defaults_is_refused():
    b = budget({"WORKER_REPLICAS": 17})
    assert (b["needed"], b["required"], b["effective"], b["ok"]) == (135, 176, 100, False)


def test_budget_tuned_with_external_workers_fits():
    b = budget({"WORKER_REPLICAS": 17, "EXTERNAL_WORKERS": 3, "POSTGRES_MAX_CONNECTIONS": 250,
                "SERVER_DATABASE_CONNECTIONS": 30, "WORKER_DATABASE_CONNECTIONS": 5})
    assert (b["needed"], b["required"], b["ok"]) == (130, 169, True)


def test_budget_counts_every_pool():
    b = budget({"SERVER_REPLICAS": 2, "WORKER_REPLICAS": 1, "NATIVE_WORKER_REPLICAS": 1,
                "TAGGED_WORKERS": [{"name": "a", "tags": "a"}, {"name": "b", "tags": "b", "replicas": 2,
                                                                "group": "native"}],
                "EXTERNAL_WORKERS": 2, "EXTERNAL_WORKER_DATABASE_CONNECTIONS": 7})
    # 2 x 50 + 5 + 12 (native) + 5 + 2 x 12 + 2 x 7
    assert b["needed"] == 160


def test_budget_honours_extra_env_and_external_database():
    assert budget({"EXTRA_ENV": {"DATABASE_CONNECTIONS": "10"}})["needed"] == 30
    unknown = budget({"WORKER_REPLICAS": 50}, external_db=True)
    assert unknown["effective"] is None and unknown["ok"]
    assert not budget({"WORKER_REPLICAS": 50, "POSTGRES_MAX_CONNECTIONS": 100}, external_db=True)["ok"]


def test_connection_knobs_unset_render_nothing(base_out):
    svcs = compose(base_out)["services"]
    assert "command" not in svcs["postgres"]
    assert "DATABASE_CONNECTIONS" not in (base_out / "var/data/config/skflow-prod/skflow.yml").read_text()


def test_connection_knobs_render_on_windmill_services_only(tmp_path):
    out = ok(tmp_path, BASE | KNOBS | {"NATIVE_WORKER_REPLICAS": 1, "TAGGED_WORKERS": [{"name": "slow", "tags": "slow"}]})
    svcs = compose(out)["services"]
    assert svcs["postgres"]["command"] == ["postgres", "-c", "max_connections=250"]
    assert "DATABASE_CONNECTIONS=30" in svcs["server"]["environment"]
    for name in ("worker", "worker-native", "worker-slow"):
        assert "DATABASE_CONNECTIONS=4" in svcs[name]["environment"], name
    for name in ("postgres", "postgres-db-backup"):
        assert not any("DATABASE_CONNECTIONS" in e for e in svcs[name]["environment"]), name


def test_deploy_refuses_an_over_budget_configuration(tmp_path):
    log = fails(tmp_path, BASE | {"WORKER_REPLICAS": 17})
    assert "needed 135" in log and "required with 30 percent reserve 176" in log
    assert "effective max_connections 100" in log and "POSTGRES_MAX_CONNECTIONS" in log


# --- DB_SECRETS: database credentials as Swarm secrets ------------------------

WINDMILL = ("server", "worker", "worker-native", "worker-slow")
POOLS = {"NATIVE_WORKER_REPLICAS": 1, "POSTGRES_MAX_CONNECTIONS": 200, "TAGGED_WORKERS": [{"name": "slow", "tags": "slow"}]}


def secret_file(out, name, env="prod"):
    return (out / f"_copy/var/data/config/skflow-{env}/secrets/{name}").read_text()


@pytest.fixture(scope="module")
def secrets_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skflow-secrets"), BASE | POOLS | {"DB_SECRETS": True})


def test_db_secrets_off_renders_no_secret_anything(base_out):
    text = (base_out / "var/data/config/skflow-prod/skflow.yml").read_text()
    assert "secret" not in text and "_FILE" not in text and "/run/" not in text
    assert "docker secret" not in (base_out / "var/data/skflow-prod/deploy").read_text()
    assert not (base_out / "_copy/var/data/config/skflow-prod/secrets").exists()


def test_db_secrets_leave_no_credential_in_env(secrets_out):
    password = BASE["DB_PASSWORD"]
    for name in ("skflow.env", "postgres.env", "postgres-backup.env"):
        env = envfile(secrets_out, name)
        assert not {"DATABASE_URL", "POSTGRES_PASSWORD", "PGPASSWORD"} & set(env), name
        assert password not in "".join(env.values()), name
    text = (secrets_out / "var/data/config/skflow-prod/skflow.yml").read_text()
    assert password not in text
    for svc in compose(secrets_out)["services"].values():
        for item in svc.get("environment", []):
            assert item.split("=", 1)[0] not in ("DATABASE_URL", "POSTGRES_PASSWORD", "PGPASSWORD")


def test_db_secrets_are_mounted_by_every_service(secrets_out):
    doc = compose(secrets_out)
    svcs = doc["services"]
    for name in WINDMILL:
        assert svcs[name]["secrets"] == ["db_url"], name
        assert "DATABASE_URL_FILE=/run/secrets/db_url" in svcs[name]["environment"], name
    assert svcs["postgres"]["secrets"] == ["db_password"]
    assert "POSTGRES_PASSWORD_FILE=/run/secrets/db_password" in svcs["postgres"]["environment"]
    backup = svcs["postgres-db-backup"]
    assert backup["secrets"] == ["db_password"]
    assert 'export PGPASSWORD="$$(cat /run/secrets/db_password)"' in backup["entrypoint"][2]
    assert re.fullmatch(r"skflow-prod_db_url_[0-9a-f]{12}", doc["secrets"]["db_url"]["name"])
    assert re.fullmatch(r"skflow-prod_db_password_[0-9a-f]{12}", doc["secrets"]["db_password"]["name"])
    assert doc["secrets"]["db_url"]["file"] == "/var/data/config/skflow-prod/secrets/db_url"


def test_db_secret_files_hold_the_url_and_password(secrets_out):
    assert secret_file(secrets_out, "db_url") == (
        f"postgres://windmill:{BASE['DB_PASSWORD']}@postgres:5432/windmill?sslmode=disable")
    assert secret_file(secrets_out, "db_password") == BASE["DB_PASSWORD"]
    deploy = (secrets_out / "var/data/skflow-prod/deploy").read_text()
    for secret in compose(secrets_out)["secrets"].values():
        assert secret["name"] in deploy  # the cleanup loop keeps the current ones
    subprocess.run(["bash", "-n"], input=deploy, text=True, check=True)


def test_db_secret_names_follow_the_password(tmp_path, secrets_out):
    out = ok(tmp_path, BASE | {"DB_SECRETS": True, "DB_PASSWORD": "another-fake-password-000"})
    old, new = compose(secrets_out)["secrets"], compose(out)["secrets"]
    for key in ("db_url", "db_password"):
        assert old[key]["name"] != new[key]["name"], key


def test_db_secrets_with_an_external_database_need_only_the_url(tmp_path):
    url = "postgres://u:fake-value@db.example.test/w"
    out = ok(tmp_path, BASE | {"DB_SECRETS": True, "DATABASE_URL": url})
    doc = compose(out)
    assert sorted(doc["secrets"]) == ["db_url"]
    assert secret_file(out, "db_url") == url
    assert "DATABASE_URL" not in envfile(out)


@pytest.mark.parametrize("key", ["DATABASE_URL", "PGPASSWORD"])
def test_db_secrets_refuse_credentials_in_extra_env(tmp_path, key):
    log = fails(tmp_path, BASE | {"DB_SECRETS": True, "EXTRA_ENV": {key: "fake-value"}})
    assert "EXTRA_ENV must not carry" in log


@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_db_secret_tasks_are_no_log(env):
    tasks = [t for play in yaml.safe_load((ROLE / f"deploy_skflow-{env}.yml").read_text())
             for key in ("pre_tasks", "tasks") for t in play.get(key, [])]
    by_name = {t.get("name"): t for t in tasks}
    for name in ("Resolve the database URL", "Name the database Swarm secrets (skflow.DB_SECRETS)",
                 "Write the {{ app }} database secret files (Swarm secret sources, root only; skflow.DB_SECRETS)"):
        assert by_name[name]["no_log"] is True, name


def test_db_user_defaults_to_windmill_in_url_and_dump(base_out):
    assert envfile(base_out)["DATABASE_URL"].startswith("postgres://windmill:")
    assert envfile(base_out, "postgres-backup.env")["PGUSER"] == "windmill"
    # the image superuser stays windmill whatever DB_USER says
    assert envfile(base_out, "postgres.env")["POSTGRES_USER"] == "windmill"


def test_db_user_second_role_reaches_every_holder(tmp_path):
    # rotation via a second login role: the URL secret, the dump user and the
    # secret names all follow DB_USER; the image superuser does not
    out = ok(tmp_path, BASE | {"DB_SECRETS": True, "DB_USER": "windmill_b"})
    assert secret_file(out, "db_url") == (
        f"postgres://windmill_b:{BASE['DB_PASSWORD']}@postgres:5432/windmill?sslmode=disable")
    assert envfile(out, "postgres-backup.env")["PGUSER"] == "windmill_b"
    assert envfile(out, "postgres.env")["POSTGRES_USER"] == "windmill"
    plain = ok(tmp_path / "plain", BASE | {"DB_SECRETS": True})
    assert compose(out)["secrets"]["db_url"]["name"] != compose(plain)["secrets"]["db_url"]["name"]

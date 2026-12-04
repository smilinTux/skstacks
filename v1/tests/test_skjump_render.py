"""skjump's deploy rendered through REAL Ansible (render/render_playbooks.py)
with a given vault: digest-pinned Guacamole, guacd and Postgres images, one
replica of the web app and of Postgres, the routers (the UI with the
optional forward-auth layer, /api/ never behind it), the AUTH_MODE default
(oidc when sksso's vault sits beside this one, local otherwise), the OpenID
settings, the bootstrap SQL that replaces the upstream default admin
password with the vault's, opt-in session recording, the data path / data
node guard, and loud failures for a missing or weak secret, an unpinned
image or a contradictory vault."""
import functools
import hashlib
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "render"))
import render_playbooks as rp  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")

ROLE = rp.ANSIBLE / "optional" / "skjump"
BASE = yaml.safe_load((rp.VARS / "skjump.example.yml").read_text())["skjump"]
SET = yaml.safe_load((rp.VARS / "skjump.set.yml").read_text())["skjump"]
SKSSO = (rp.VARS / "skjump.with.sksso.yml").read_text()
GUACAMOLE = ("guacamole/guacamole:1.6.0@sha256:"
             "f344085e618bb05e22b964b0208dbd06d3468275bac70206f93805245e067b40")
GUACD = ("guacamole/guacd:1.6.0@sha256:"
         "8974eaa9ba32f713daf311e7cc8cd7e4cdfba1edea39eed75524e78ef4b08f4f")
PG = ("postgres:18.7-alpine@sha256:"
      "0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71")
PG_BACKUP = ("postgres:18.7-bookworm@sha256:"
             "e742a2668255221388004f3a42b6150a2103f5054ab3a4a93ae9e4f01e551c35")
# Upstream's own default admin row (schema/002-create-admin-user.sql in the
# pinned image): password "guacadmin", this salt, this hash.
UPSTREAM_SALT = "FE24ADC5E11E2B25288D1704ABE67A79E342ECC26064CE69C5B3177795A82264"
UPSTREAM_HASH = "CA458A7D494E3BE824F5E1E175A1556C0F8EEF2C2D7DF3633BEC4A29C4411960"


def guac_hash(password: str, salt_hex: str) -> str:
    """Guacamole's JDBC password hash: SHA-256 of the password followed by the
    salt as upper-case hex (SHA256PasswordEncryptionService)."""
    return hashlib.sha256((password + salt_hex).encode()).hexdigest().upper()


def render(tmp: Path, vault, env: str = "prod", sksso: bool = True) -> tuple[dict, Path]:
    work = tmp / "work"
    if not (work / "ansible").exists():
        shutil.copytree(rp.ANSIBLE, work / "ansible")
        for task_file in (work / "ansible").glob("**/tasks/*.yml"):
            if task_file.name != "select_vault_file.yml":
                rp.rewrite_task_file(task_file)
    vars_dir = tmp / "vars"
    if vars_dir.exists():
        shutil.rmtree(vars_dir)
    vars_dir.mkdir()
    doc = {} if vault is None else {"skjump": vault}
    (vars_dir / "skjump.example.yml").write_text(yaml.safe_dump(doc))
    if sksso:
        (vars_dir / "skjump.with.sksso.yml").write_text(SKSSO)
    run_dir = work / f"skjump-{env}-base"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    saved_vars, saved_stage = rp.VARS, rp.stage_companion_vaults
    rp.VARS = vars_dir
    rp.stage_companion_vaults = functools.partial(saved_stage, vars_dir=vars_dir)
    try:
        pb = work / "ansible" / "optional" / "skjump" / f"deploy_skjump-{env}.yml"
        res = rp.run_one(work, "optional", "skjump", env, pb, "base")
    finally:
        rp.VARS, rp.stage_companion_vaults = saved_vars, saved_stage
    res["log"] = (run_dir / "ansible.log").read_text() if (run_dir / "ansible.log").exists() else ""
    return res, run_dir / "out"


def ok(tmp, vault, env="prod", sksso=True):
    res, out = render(tmp, vault, env, sksso)
    assert res["status"] == "PASS", (res["findings"], res["log"][-3000:])
    return out


def fails(tmp, vault, env="prod", sksso=True):
    res, _ = render(tmp, vault, env, sksso)
    assert res["status"] == "FAIL", "the deploy rendered although it must refuse this vault"
    return res["log"]


def compose(out, env="prod"):
    return yaml.safe_load((out / f"var/data/config/skjump-{env}/skjump.yml").read_text())


def labels(svc):
    return dict(l.split("=", 1) for l in svc["deploy"]["labels"])


def env_file(out, name="skjump.env", env="prod"):
    return dict(l.split("=", 1) for l in (out / f"var/data/config/skjump-{env}/{name}").read_text()
                .splitlines() if l and not l.startswith("#"))


def sql(out, env="prod"):
    return (out / f"var/data/config/skjump-{env}/bootstrap.sql").read_text()


@pytest.fixture(scope="module")
def base_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skjump-base"), BASE)


@pytest.fixture(scope="module")
def local_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skjump-local"), BASE, sksso=False)


@pytest.fixture(scope="module")
def set_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skjump-set"), BASE | SET)


# --- happy path: defaults --------------------------------------------------

def test_default_services_images_and_single_replicas(base_out):
    svcs = compose(base_out)["services"]
    assert sorted(svcs) == ["guacamole", "guacd", "postgres", "postgres-db-backup"]
    assert svcs["guacamole"]["image"] == GUACAMOLE and svcs["guacd"]["image"] == GUACD
    assert svcs["postgres"]["image"] == PG and svcs["postgres-db-backup"]["image"] == PG_BACKUP
    for name, svc in svcs.items():
        assert "@sha256:" in svc["image"], name
        assert svc["deploy"]["replicas"] == 1, name
        assert svc["deploy"]["restart_policy"]["condition"] == "any", name
        assert svc["deploy"]["placement"]["constraints"] == ["node.role == worker"], name
    assert svcs["postgres"]["deploy"]["update_config"]["order"] == "stop-first"
    # guacd and Postgres never sit on the edge network
    assert svcs["guacd"]["networks"] == ["skjump-prod"] and svcs["postgres"]["networks"] == ["skjump-prod"]
    assert svcs["guacamole"]["networks"] == ["skjump-prod", "cloud-public-prod"]
    assert not any(k.startswith("traefik") for k in labels(svcs["guacd"]))
    assert "volumes" not in svcs["guacd"] and "volumes" not in svcs["guacamole"]  # recording off


def test_default_data_lives_under_var_data(base_out):
    svcs = compose(base_out)["services"]
    # Postgres 18: the bind mount targets the parent of PGDATA
    assert svcs["postgres"]["volumes"] == ["/var/data/runtime/skjump-prod/postgres:/var/lib/postgresql"]
    assert svcs["postgres-db-backup"]["volumes"] == ["/var/data/skjump-prod/database-dump:/dump"]
    for svc in svcs.values():
        for vol in svc.get("volumes", []):
            assert vol.startswith("/var/data/"), vol
            assert "/var/data/skjump-prod/" in vol or "/var/data/runtime/skjump-prod/" in vol, vol


def test_default_routers_ui_and_api_with_no_forward_auth(base_out):
    lab = labels(compose(base_out)["services"]["guacamole"])
    assert lab["traefik.http.routers.skjump.rule"] == "Host(`skjump.render.example.test`)"
    assert lab["traefik.http.routers.skjump.middlewares"] == "default-no-error-pages@file"
    assert lab["traefik.http.routers.skjump-api.rule"] == \
        "Host(`skjump.render.example.test`) && PathPrefix(`/api/`)"
    assert lab["traefik.http.routers.skjump-api.middlewares"] == "default-no-error-pages@file"
    assert lab["traefik.http.routers.skjump.service"] == lab["traefik.http.routers.skjump-api.service"] == "skjump"
    assert lab["traefik.http.services.skjump.loadbalancer.server.port"] == "8080"
    assert lab["traefik.swarm.network"] == "cloud-public-prod"
    assert not any(k.endswith(".tls.options") for k in lab)
    assert not any("authentik" in v for v in lab.values())


def test_default_auth_mode_is_oidc_when_sksso_vault_is_present(base_out):
    env = env_file(base_out)
    assert env["OPENID_AUTHORIZATION_ENDPOINT"] == "https://sso.render.example.test/application/o/authorize/"
    assert env["OPENID_JWKS_ENDPOINT"] == "https://sso.render.example.test/application/o/skjump/jwks/"
    assert env["OPENID_ISSUER"] == "https://sso.render.example.test/application/o/skjump/"
    assert env["OPENID_CLIENT_ID"] == "skjump"
    assert env["OPENID_REDIRECT_URI"] == "https://skjump.render.example.test/"
    assert env["OPENID_USERNAME_CLAIM_TYPE"] == "preferred_username"
    assert env["OPENID_GROUPS_CLAIM_TYPE"] == "groups"
    # the login form stays (break-glass), with an SSO link
    assert env["EXTENSION_PRIORITY"] == "*, openid"
    assert env["POSTGRESQL_AUTO_CREATE_ACCOUNTS"] == "true"
    assert env["WEBAPP_CONTEXT"] == "ROOT" and env["GUACD_HOSTNAME"] == "guacd"
    assert env["POSTGRESQL_HOSTNAME"] == "postgres" and env["REMOTE_IP_VALVE_ENABLED"] == "true"
    assert not any(k.startswith("RECORDING_") for k in env)  # the prefix alone would load the extension


def test_default_oidc_provisions_authentik_and_admin_groups(base_out):
    assert (base_out / "_copy/var/data/config/skjump-prod/authentik_provision.py").read_text() == \
        (ROLE / "src/skjump/authentik_provision.py").read_text()
    text = sql(base_out)
    # admin-only: skadmin and the per-app admins group become Guacamole admins
    for group in ("skadmin", "app-skjump-admins"):
        assert f"VALUES ('{group}', 'USER_GROUP')" in text
        assert re.search(rf"'ADMINISTER'::guacamole_system_permission_type\s+FROM guacamole_entity WHERE name = '{group}'",
                         text)
    assert "app-skjump-users" not in text


def test_bootstrap_sets_the_vault_admin_password_with_guacamoles_hash(base_out):
    # the formula reproduces upstream's own default row ...
    assert guac_hash("guacadmin", UPSTREAM_SALT) == UPSTREAM_HASH
    # ... and the rendered SQL holds the vault password's hash, salted per instance
    salt = hashlib.sha256((BASE["DB_PASSWORD"] + ":skjump-prod:guacadmin").encode()).hexdigest().upper()
    want = guac_hash(BASE["ADMIN_PASSWORD"], salt)
    text = sql(base_out)
    assert f"password_hash = decode('{want}', 'hex')" in text
    assert f"password_salt = decode('{salt}', 'hex')" in text
    assert UPSTREAM_HASH not in text
    assert "SET disabled = false" in text
    assert "BEGIN" not in text and "COMMIT" not in text  # psql --single-transaction wraps it


def test_secrets_land_only_in_root_only_files(base_out):
    pw, admin = BASE["DB_PASSWORD"], BASE["ADMIN_PASSWORD"]
    holders = set()
    for f in (base_out / "var").rglob("*"):
        if f.is_file():
            text = f.read_text()
            assert admin not in text, f
            if pw in text:
                holders.add(f.name)
    assert holders == {"skjump.env", "postgres.env", "postgres-backup.env"}
    pb = (ROLE / "deploy_skjump-prod.yml").read_text()
    for marker in ("Process {{ app }} environment templates", "Process the database bootstrap SQL"):
        block = pb.split(marker)[1].split("- name:")[0]
        assert "mode: '0600'" in block and "no_log: true" in block, marker


def test_schema_init_runs_with_the_bootstrap_in_one_transaction(base_out):
    tasks = (ROLE / "tasks/database.yml").read_text()
    first = tasks.split("First install, initialise the schema")[1].split("- name:")[0]
    assert "--single-transaction" in first and "/sql/initdb.sql" in first and "/sql/bootstrap.sql" in first
    assert first.index("/sql/initdb.sql\n") < first.index("/sql/bootstrap.sql\n")
    assert "skj_schema.stdout | trim == 'f'" in first
    every = tasks.split("Apply the bootstrap SQL")[1].split("- name:")[0]
    assert "--single-transaction" in every and "skj_schema.stdout | trim == 't'" in every
    # the schema comes from the pinned web app image itself
    gen = tasks.split("Generate Guacamole's PostgreSQL schema")[1].split("- name:")[0]
    assert "/opt/guacamole/bin/initdb.sh" in gen and "skj_guacamole_image" in gen
    # the database password reaches psql through the root-only env file, never argv
    assert "PGPASSWORD" not in tasks and "--env-file" in tasks


def test_backup_sidecar_and_retention(base_out):
    backup = compose(base_out)["services"]["postgres-db-backup"]
    assert backup["entrypoint"][:2] == ["bash", "-c"]
    assert "pg_dumpall -h postgres" in backup["entrypoint"][2]
    env = env_file(base_out, "postgres-backup.env")
    assert env["BACKUP_KEEP_DAYS"] == "7" and env["BACKUP_FREQUENCY"] == "86400"
    assert env["PGUSER"] == "guacamole" and env["PGDATABASE"] == "guacamole"


def test_local_mode_when_no_sksso_vault(local_out):
    env = env_file(local_out)
    assert not any(k.startswith("OPENID_") for k in env)  # the prefix alone would load the extension
    assert "EXTENSION_PRIORITY" not in env
    assert env["POSTGRESQL_AUTO_CREATE_ACCOUNTS"] == "false"
    text = sql(local_out)
    assert "USER_GROUP" not in text and "password_hash = decode(" in text
    assert not (local_out / "_copy/var/data/config/skjump-prod/authentik_provision.py").exists()


@pytest.mark.parametrize("mode", ["OIDC", "oidc", ""])
def test_auth_mode_oidc_spellings_render_like_the_default(tmp_path, base_out, mode):
    out = ok(tmp_path, BASE | {"AUTH_MODE": mode})
    for rel in ("var/data/config/skjump-prod/skjump.yml", "var/data/config/skjump-prod/skjump.env"):
        assert (out / rel).read_text() == (base_out / rel).read_text(), rel


def test_explicit_local_mode_with_sksso_present(tmp_path, local_out):
    out = ok(tmp_path, BASE | {"AUTH_MODE": "local"})
    assert not any(k.startswith("OPENID_") for k in env_file(out))


@pytest.mark.parametrize("env,host,router,subnet", [
    ("dev", "skjump-dev.render.example.test", "skjump-dev", "172.16.89.0/24"),
    ("staging", "skjump-staging.render.example.test", "skjump-staging", "172.16.88.0/24"),
])
def test_dev_and_staging_hosts_routers_and_subnets(tmp_path, env, host, router, subnet):
    out = ok(tmp_path, BASE, env)
    lab = labels(compose(out, env)["services"]["guacamole"])
    assert lab[f"traefik.http.routers.{router}.rule"] == f"Host(`{host}`)"
    assert lab[f"traefik.http.routers.{router}-api.rule"] == f"Host(`{host}`) && PathPrefix(`/api/`)"
    e = env_file(out, env=env)
    assert e["OPENID_CLIENT_ID"] == router and e["OPENID_REDIRECT_URI"] == f"https://{host}/"
    assert e["OPENID_ISSUER"] == f"https://sso-{env}.render.example.test/application/o/{router}/"
    assert subnet in (ROLE / f"deploy_skjump-{env}.yml").read_text()
    svcs = compose(out, env)["services"]
    assert svcs["postgres"]["volumes"] == [f"/var/data/runtime/skjump-{env}/postgres:/var/lib/postgresql"]
    assert svcs["postgres-db-backup"]["volumes"] == [f"/var/data/skjump-{env}/database-dump:/dump"]


# --- every knob set --------------------------------------------------------

def test_set_pass_forward_auth_on_the_ui_router_only(set_out):
    lab = labels(compose(set_out)["services"]["guacamole"])
    assert lab["traefik.http.routers.skjump.rule"] == "Host(`jump.example.test`)"
    assert lab["traefik.http.routers.skjump.middlewares"] == \
        "crowdsec-bouncer@file,default-no-error-pages@file,authentik@file"
    # the API router never carries the SSO middleware
    assert lab["traefik.http.routers.skjump-api.middlewares"] == "default-no-error-pages@file"
    assert "authentik" not in lab["traefik.http.routers.skjump-api.middlewares"]
    assert lab["traefik.http.routers.skjump.tls.options"] == "modern@file"
    assert lab["traefik.http.routers.skjump-api.tls.options"] == "modern@file"


def test_set_pass_recording_mounts_extension_and_pruner(set_out):
    svcs = compose(set_out)["services"]
    assert "recordings-prune" in svcs
    assert svcs["guacd"]["volumes"] == ["/var/lib/skjump-render/recordings:/var/lib/guacamole/recordings"]
    assert svcs["guacamole"]["volumes"] == ["/var/lib/skjump-render/recordings:/var/lib/guacamole/recordings:ro"]
    assert svcs["recordings-prune"]["volumes"] == ["/var/lib/skjump-render/recordings:/recordings"]
    assert svcs["recordings-prune"]["environment"] == {"RECORDING_KEEP_DAYS": "14"}
    assert env_file(set_out)["RECORDING_SEARCH_PATH"] == "/var/lib/guacamole/recordings"
    want = ["node.role == worker", "node.labels.skjump == true", "node.hostname == render-node-1"]
    for name in ("guacd", "guacamole", "recordings-prune", "postgres", "postgres-db-backup"):
        assert svcs[name]["deploy"]["placement"]["constraints"] == want, name


def test_set_pass_images_paths_and_sso_host_pin(set_out):
    svcs = compose(set_out)["services"]
    assert svcs["guacamole"]["image"] == SET["GUACAMOLE_IMAGE"] and svcs["guacd"]["image"] == SET["GUACD_IMAGE"]
    assert svcs["postgres"]["image"] == SET["POSTGRES_IMAGE"]
    assert svcs["postgres-db-backup"]["image"] == SET["POSTGRES_BACKUP_IMAGE"]
    assert svcs["recordings-prune"]["image"] == SET["POSTGRES_BACKUP_IMAGE"]
    assert svcs["postgres"]["volumes"] == ["/var/lib/skjump-render/postgres:/var/lib/postgresql"]
    assert svcs["guacamole"]["extra_hosts"] == ["sso.example.test:192.0.2.10"]
    assert svcs["guacamole"]["deploy"]["resources"]["limits"] == {"cpus": "2.00", "memory": "1536M"}


def test_set_pass_env_and_sql_carry_every_setting(set_out):
    env = env_file(set_out)
    assert env["OPENID_CLIENT_ID"] == "skjump-example" and env["OPENID_USERNAME_CLAIM_TYPE"] == "email"
    assert env["OPENID_REDIRECT_URI"] == "https://jump.example.test/"
    assert env["EXTENSION_PRIORITY"] == "openid"  # OIDC_AUTO_REDIRECT
    assert env["POSTGRESQL_AUTO_CREATE_ACCOUNTS"] == "false"
    assert (env["BAN_MAX_INVALID_ATTEMPTS"], env["BAN_ADDRESS_DURATION"]) == ("3", "900")
    assert env["TOTP_ENABLED"] == "false" and env["TZ"] == "Europe/Zurich"
    text = sql(set_out)
    assert "SET disabled = true" in text  # LOCAL_ADMIN_DISABLED
    # SSO_ACCESS app-groups: the users group exists without admin rights
    assert "VALUES ('app-skjump-example-users', 'USER_GROUP')" in text
    assert not re.search(r"ADMINISTER'::guacamole_system_permission_type\s+FROM guacamole_entity "
                         r"WHERE name = 'app-skjump-example-users'", text)
    assert env_file(set_out, "postgres-backup.env")["BACKUP_KEEP_DAYS"] == "14"


def test_empty_knobs_render_like_unset(tmp_path, base_out):
    empty = {k: "" for k in ("HOSTNAME", "GUACAMOLE_IMAGE", "GUACD_IMAGE", "POSTGRES_IMAGE", "POSTGRES_BACKUP_IMAGE",
                             "POSTGRES_PATH", "DUMP_PATH", "DATA_NODE", "TRAEFIK_MIDDLEWARES", "SSO_MIDDLEWARE",
                             "TLS_OPTIONS", "AUTH_MODE", "OIDC_CLIENT_ID", "SSO_HOST", "SSO_HOST_IP")}
    out = ok(tmp_path, BASE | empty)
    for rel in ("var/data/config/skjump-prod/skjump.yml", "var/data/config/skjump-prod/skjump.env",
                "var/data/config/skjump-prod/bootstrap.sql"):
        assert (out / rel).read_text() == (base_out / rel).read_text(), rel


# --- failures ---------------------------------------------------------------

# Rejected values, built rather than spelled out (they are not secrets, but a
# literal password-shaped string trips secret scanners).
SHORT = "x" * 12
SPACED = " ".join(["x" * 4] * 5)


@pytest.mark.parametrize("vault", [
    None,                                                              # no skjump block at all
    {k: v for k, v in BASE.items() if k != "DB_PASSWORD"},             # no database password
    {k: v for k, v in BASE.items() if k != "ADMIN_PASSWORD"},          # no admin password
    BASE | {"DB_PASSWORD": ""},
    BASE | {"ADMIN_PASSWORD": SHORT},                                  # under 16 characters
    BASE | {"ADMIN_PASSWORD": SPACED},                                 # whitespace inside
    BASE | {"ADMIN_PASSWORD": "guacadmin"},                            # the upstream default
], ids=["no-block", "no-db", "no-admin", "empty-db", "short-admin", "space-admin", "default-admin"])
def test_missing_or_weak_secret_fails_closed(tmp_path, vault):
    log = fails(tmp_path, vault)
    assert "skjump.DB_PASSWORD and skjump.ADMIN_PASSWORD are required" in log
    for leaked in (SHORT, SPACED, BASE["ADMIN_PASSWORD"]):
        assert leaked not in log


@pytest.mark.parametrize("knob", ["GUACAMOLE_IMAGE", "GUACD_IMAGE", "POSTGRES_IMAGE", "POSTGRES_BACKUP_IMAGE"])
def test_unpinned_image_fails(tmp_path, knob):
    log = fails(tmp_path, BASE | {knob: "guacamole/guacamole:latest"})
    assert "must be" in log and "pinned by digest" in log


@pytest.mark.parametrize("mode", ["sso", "none", "saml"])
def test_unknown_auth_mode_fails(tmp_path, mode):
    log = fails(tmp_path, BASE | {"AUTH_MODE": mode})
    assert "skjump.AUTH_MODE must be 'oidc' or 'local'" in log


@pytest.mark.parametrize("extra", [
    {"OIDC_CLIENT_ID": "skjump"},
    {"OIDC_AUTO_REDIRECT": True},
    {"AUTHENTIK_PROVISION": True},
    {"SSO_HOST_IP": "192.0.2.10"},
])
def test_local_mode_refuses_oidc_keys(tmp_path, extra):
    log = fails(tmp_path, BASE | {"AUTH_MODE": "local"} | extra)
    assert "AUTH_MODE is 'local'" in log and next(iter(extra)) in log


def test_local_mode_accepts_oidc_flags_set_to_false(tmp_path):
    ok(tmp_path, BASE | {"AUTH_MODE": "local", "OIDC_AUTO_REDIRECT": False, "AUTHENTIK_PROVISION": False})


def test_forward_auth_in_traefik_middlewares_is_refused(tmp_path):
    log = fails(tmp_path, BASE | {"TRAEFIK_MIDDLEWARES": "default-no-error-pages@file,authentik@file"})
    assert "TRAEFIK_MIDDLEWARES carries forward auth" in log


@pytest.mark.parametrize("over", [
    {"POSTGRES_PATH": "/srv/skjump/postgres"},
    {"DUMP_PATH": "/srv/skjump/dump"},
    {"RECORDING_ENABLED": True, "RECORDING_PATH": "/srv/skjump/recordings"},
])
def test_local_data_path_without_data_node_fails(tmp_path, over):
    log = fails(tmp_path, BASE | over)
    assert "DATA_NODE is empty" in log


def test_local_recording_path_is_fine_while_recording_is_off(tmp_path):
    ok(tmp_path, BASE | {"RECORDING_PATH": "/srv/skjump/recordings"})


@pytest.mark.parametrize("over", [
    {"HOSTNAME": "jump example.test"},
    {"OIDC_CLIENT_ID": "Skjump_Prod"},
    {"OIDC_ISSUER": "http://sso.example.test/application/o/skjump/"},
    {"SSO_HOST_IP": "sso.example.test"},
    {"RECORDING_KEEP_DAYS": 0},
])
def test_malformed_settings_fail(tmp_path, over):
    log = fails(tmp_path, BASE | over)
    assert "ERROR: skjump.AUTH_MODE must be" in log


# --- static ------------------------------------------------------------------

def test_playbook_default_images_equal_the_compose_literals():
    template = (ROLE / "src/config/skjump/skjump.yml.j2").read_text()
    for env in ("dev", "staging", "prod"):
        pb = (ROLE / f"deploy_skjump-{env}.yml").read_text()
        pins = {k: re.search(rf'{k}: "([^"]+)"', pb).group(1) for k in (
            "skj_default_guacamole_image", "skj_default_guacd_image",
            "skj_default_pg_image", "skj_default_pg_backup_image")}
        assert pins == {"skj_default_guacamole_image": GUACAMOLE, "skj_default_guacd_image": GUACD,
                        "skj_default_pg_image": PG, "skj_default_pg_backup_image": PG_BACKUP}, env
    assert template.count(f"default('{GUACAMOLE}', true)") == 1
    assert template.count(f"default('{GUACD}', true)") == 1
    assert template.count(f"default('{PG}', true)") == 1
    assert template.count(f"default('{PG_BACKUP}', true)") == 2  # dump sidecar and recordings-prune
    # guacd and the web app always run the same Guacamole release
    assert GUACAMOLE.split("@")[0].split(":")[1] == GUACD.split("@")[0].split(":")[1]


def test_env_playbooks_differ_only_in_env_and_subnets():
    def norm(text):
        text = re.sub(r"(?<![A-Za-z])(dev|staging|prod)(?![A-Za-z])", "ENV", text)
        return re.sub(r"\d+\.\d+\.\d+\.\d+/\d+", "CIDR", text)
    prod = norm((ROLE / "deploy_skjump-prod.yml").read_text())
    for env in ("dev", "staging"):
        assert norm((ROLE / f"deploy_skjump-{env}.yml").read_text()) == prod, env

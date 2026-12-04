"""skinvoice's deploy rendered through REAL Ansible (render/render_playbooks.py)
with a given vault.

What it holds the role to:

* Invoice Ninja v5 (the official invoiceninja-debian image: php-fpm, two queue
  workers and the scheduler under supervisord), an nginx sidecar, MariaDB and
  Redis, every image pinned by digest, the playbook defaults equal to the
  compose literals;
* exactly one app replica (the scheduler and the first-run migrations must
  never run twice), stop-first;
* the client portal, payment pages, payment webhooks and the API stay public:
  the `-public` router never carries the SSO middleware, whatever the vault
  says, and never carries error-pages either (JSON errors, Livewire, gateway
  callbacks);
* SSO_MIDDLEWARE (default none) guards only the admin web app;
* fail closed: a missing APP_KEY, database password, root password or initial
  admin stops the deploy with a message that names the key and never prints a
  value; a malformed APP_KEY, a short admin password, an unpinned image, a
  half-set OIDC block, forward auth smuggled into TRAEFIK_MIDDLEWARES or local
  data without a DATA_NODE stop it too;
* state lives in bind mounts under /var/data/skinvoice-<env>/ (no named
  volumes a `--prune` could orphan), and the nightly backup sidecar is on by
  default.
"""
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "render"))
import render_playbooks as rp  # noqa: E402
from role_render_support import env_file as parse_env  # noqa: E402
from role_render_support import fails as _fails  # noqa: E402
from role_render_support import ok as _ok  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")

SVC = "skinvoice"
ROLE = rp.ANSIBLE / "optional" / SVC
BASE = yaml.safe_load((rp.VARS / "skinvoice.example.yml").read_text())[SVC]
SET = yaml.safe_load((rp.VARS / "skinvoice.set.yml").read_text())[SVC]

APP_IMAGE = ("invoiceninja/invoiceninja-debian:5.14.1@sha256:"
             "e1b63474b7d95268eb82430b78d759ca5872e8cf626d15cbb76e5d078c577f7f")
WEB_IMAGE = ("nginx:1.30.8-alpine@sha256:"
             "8eb04fe3b385090e9aa02961f77398ad09b6bf33ab07f6669a5bb7acce22c0d3")
DB_IMAGE = ("mariadb:12.3.3@sha256:"
            "4ebbcf100a3ba320766dfa0e1af008df12261301db6ef72798c7650f70794aed")
REDIS_IMAGE = ("redis:8.10.3-alpine@sha256:"
               "7958cfbb9d152f87dadfbc89f1b0b15938f0b81ff8982feb327476f4911935c3")
SUBNETS = {"prod": "172.16.109.0/24", "staging": "172.16.110.0/24", "dev": "172.16.111.0/24"}
SECRETS = ("APP_KEY", "DB_PASSWORD", "DB_ROOT_PASSWORD", "ADMIN_PASSWORD")
# What a client, a payment gateway or an app reaches without an SSO session.
PUBLIC_PATHS = ["/client", "/client/invoice/abc123", "/client/pay/abc123", "/client/login",
                "/client/payments/process", "/payments/process/response", "/livewire/update",
                "/payment_webhook/ck/1", "/payment_notification_webhook/ck/1/cl",
                "/api/v1/login", "/api/v1/invoices", "/api/v1/oidc/config", "/documents/abc",
                "/storage/logo.png", "/build/assets/app.css", "/vendor/purchase_order/abc",
                "/checkout/3ds_redirect/a/b/c", "/stripe/completed", "/auth/oidc", "/health",
                "/.well-known/apple-developer-merchantid-domain-association"]


def ok(tmp, vault, env="prod"):
    return _ok(tmp, SVC, vault, env)


def fails(tmp, vault, env="prod"):
    return _fails(tmp, SVC, vault, env)


def compose(out, env="prod"):
    return yaml.safe_load((out / f"var/data/config/skinvoice-{env}/skinvoice.yml").read_text())


def env_of(out, name="skinvoice.env", env="prod"):
    return parse_env(out / f"var/data/config/skinvoice-{env}/{name}")


def labels(svc):
    return dict(l.split("=", 1) for l in svc["deploy"]["labels"])


def routers(svc):
    out = {}
    for k, v in labels(svc).items():
        m = re.match(r"traefik\.http\.routers\.([^.]+)\.(.+)$", k)
        if m:
            out.setdefault(m[1], {})[m[2]] = v
    return out


def rule_matches(rule, host, path):
    def m(name, arg):
        if name == "Host":
            return arg == host
        if name == "Path":
            return path == arg
        if name == "PathPrefix":
            return path.startswith(arg)
        raise AssertionError(f"unexpected matcher {name}")
    expr = re.sub(r"(\w+)\(`([^`]*)`\)", lambda x: f"_m({x[1]!r},{x[2]!r})", rule)
    expr = expr.replace("&&", " and ").replace("||", " or ")
    return bool(eval(expr, {"__builtins__": {}}, {"_m": m}))  # noqa: S307 - our own label text


def winner(rs, host, path):
    cands = sorted(((int(r.get("priority") or len(r["rule"])), n) for n, r in rs.items()
                    if rule_matches(r["rule"], host, path)), reverse=True)
    assert cands, f"no router for {host}{path}"
    return cands[0][1]


@pytest.fixture(scope="module")
def base_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skinvoice-base"), BASE)


@pytest.fixture(scope="module")
def set_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skinvoice-set"), BASE | SET)


@pytest.fixture(scope="module")
def sso_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skinvoice-sso"), BASE | {"SSO_MIDDLEWARE": "authentik@file"})


# --- happy path: defaults ---------------------------------------------------

def test_default_services_and_digest_pinned_images(base_out):
    svcs = compose(base_out)["services"]
    assert sorted(svcs) == ["app", "backup", "db", "redis", "web"]
    assert svcs["app"]["image"] == APP_IMAGE
    assert svcs["web"]["image"] == WEB_IMAGE
    assert svcs["db"]["image"] == svcs["backup"]["image"] == DB_IMAGE
    assert svcs["redis"]["image"] == REDIS_IMAGE
    for name, svc in svcs.items():
        assert "@sha256:" in svc["image"], name
        assert svc["deploy"]["restart_policy"]["condition"] == "any", name
        assert "max_attempts" not in svc["deploy"]["restart_policy"], name


def test_one_app_replica_stop_first_so_the_scheduler_never_runs_twice(base_out):
    app = compose(base_out)["services"]["app"]
    assert app["deploy"]["replicas"] == 1
    assert app["deploy"]["update_config"]["order"] == "stop-first"
    # first-run migrations and seeding must not be killed by the health check
    assert app["healthcheck"]["start_period"] == "600s"
    assert "/health" in app["healthcheck"]["test"][1]
    # queue workers get time to finish the job they hold
    assert app["stop_grace_period"] == "120s"


def test_state_is_bind_mounted_under_var_data_and_no_named_volume(base_out):
    doc = compose(base_out)
    assert "volumes" not in doc, "a named volume can be orphaned by --prune; use bind mounts"
    svcs = doc["services"]
    root = "/var/data/skinvoice-prod"
    assert svcs["app"]["volumes"] == [f"{root}/public:/var/www/html/public", f"{root}/storage:/var/www/html/storage"]
    assert svcs["web"]["volumes"] == ["/var/data/config/skinvoice-prod/nginx:/etc/nginx/conf.d:ro",
                                      f"{root}/public:/var/www/html/public:ro",
                                      f"{root}/storage:/var/www/html/storage:ro"]
    assert svcs["db"]["volumes"] == [f"{root}/db:/var/lib/mysql"]
    assert svcs["redis"]["volumes"] == [f"{root}/redis:/data"]
    assert svcs["backup"]["volumes"] == [f"{root}/storage:/storage:ro", f"{root}/backup:/backup",
                                         f"{root}/bin/skinvoice-backup:/usr/local/bin/skinvoice-backup:ro"]


def test_only_web_is_on_the_public_network(base_out):
    svcs = compose(base_out)["services"]
    assert svcs["web"]["networks"] == ["skinvoice-prod", "cloud-public-prod"]
    for name in ("app", "db", "redis", "backup"):
        assert svcs[name]["networks"] == ["skinvoice-prod"], name
        assert not any(k.startswith("traefik") for k in labels(svcs[name])), name


def test_default_admin_router_has_no_sso_and_no_error_pages(base_out):
    rs = routers(compose(base_out)["services"]["web"])
    assert sorted(rs) == ["skinvoice", "skinvoice-public"]
    assert rs["skinvoice"]["rule"] == "Host(`skinvoice.render.example.test`)"
    assert rs["skinvoice"]["middlewares"] == "default-no-error-pages@file"
    assert "authentik" not in rs["skinvoice"]["middlewares"]
    assert rs["skinvoice"]["service"] == rs["skinvoice-public"]["service"] == "skinvoice"
    lab = labels(compose(base_out)["services"]["web"])
    assert lab["traefik.http.services.skinvoice.loadbalancer.server.port"] == "8080"
    assert lab["traefik.swarm.network"] == "cloud-public-prod"


@pytest.mark.parametrize("path", PUBLIC_PATHS)
def test_portal_payment_and_api_paths_never_meet_sso(sso_out, path):
    rs = routers(compose(sso_out)["services"]["web"])
    name = winner(rs, "skinvoice.render.example.test", path)
    assert name == "skinvoice-public", (path, name)
    assert "authentik" not in rs[name]["middlewares"], path


@pytest.mark.parametrize("path", ["/", "/setup", "/react/index.html", "/main.dart.js", "/password/reset"])
def test_sso_middleware_guards_the_admin_app_only(sso_out, path):
    rs = routers(compose(sso_out)["services"]["web"])
    name = winner(rs, "skinvoice.render.example.test", path)
    assert name == "skinvoice", (path, name)
    assert rs[name]["middlewares"] == "default-no-error-pages@file,authentik@file"


def test_public_router_carries_no_sso_even_with_a_custom_sso_middleware(tmp_path):
    out = ok(tmp_path, BASE | {"SSO_MIDDLEWARE": "authentik-other@file",
                               "TRAEFIK_MIDDLEWARES": "crowdsec-bouncer@file,default@file"})
    rs = routers(compose(out)["services"]["web"])
    assert rs["skinvoice"]["middlewares"] == "crowdsec-bouncer@file,default@file,authentik-other@file"
    # CrowdSec kept, error pages swapped out, no SSO
    assert rs["skinvoice-public"]["middlewares"] == "crowdsec-bouncer@file,default-no-error-pages@file"
    assert int(rs["skinvoice-public"]["priority"]) > len(rs["skinvoice"]["rule"])


def test_public_middlewares_knob_replaces_the_derived_chain_but_refuses_sso(tmp_path):
    out = ok(tmp_path, BASE | {"PUBLIC_MIDDLEWARES": "example-mw@file"})
    assert routers(compose(out)["services"]["web"])["skinvoice-public"]["middlewares"] == "example-mw@file"
    log = fails(tmp_path, BASE | {"SSO_MIDDLEWARE": "authentik@file", "PUBLIC_MIDDLEWARES": "authentik@file"})
    assert "PUBLIC_MIDDLEWARES" in log


def test_extra_public_paths_join_the_public_router(tmp_path):
    out = ok(tmp_path, BASE | {"SSO_MIDDLEWARE": "authentik@file", "PUBLIC_PATHS_EXTRA": ["/webcron"]})
    rs = routers(compose(out)["services"]["web"])
    assert winner(rs, "skinvoice.render.example.test", "/webcron") == "skinvoice-public"


def test_app_env_defaults(base_out):
    env = env_of(base_out)
    assert env["APP_URL"] == "https://skinvoice.render.example.test"
    assert env["APP_KEY"] == BASE["APP_KEY"]
    assert (env["APP_ENV"], env["APP_DEBUG"], env["REQUIRE_HTTPS"]) == ("production", "false", "true")
    assert (env["DB_HOST"], env["DB_DATABASE"], env["DB_USERNAME"]) == ("db", "ninja", "ninja")
    assert env["DB_PASSWORD"] == BASE["DB_PASSWORD"]
    assert (env["IN_USER_EMAIL"], env["IN_PASSWORD"]) == (BASE["ADMIN_EMAIL"], BASE["ADMIN_PASSWORD"])
    assert (env["QUEUE_CONNECTION"], env["CACHE_DRIVER"], env["SESSION_DRIVER"]) == ("redis", "redis", "redis")
    assert env["REDIS_HOST"] == "redis"
    assert (env["PDF_GENERATOR"], env["FILESYSTEM_DISK"], env["IS_DOCKER"]) == ("snappdf", "debian_docker", "true")
    assert env["TRUSTED_PROXIES"] == "*"
    # no SMTP configured: mail goes to the log instead of failing every send
    assert env["MAIL_MAILER"] == "log" and "MAIL_HOST" not in env
    assert not any(k.startswith("OIDC_") for k in env)


def test_db_and_backup_env(base_out):
    db = env_of(base_out, "skinvoice-db.env")
    assert db == {"MARIADB_ROOT_PASSWORD": BASE["DB_ROOT_PASSWORD"], "MARIADB_DATABASE": "ninja",
                  "MARIADB_USER": "ninja", "MARIADB_PASSWORD": BASE["DB_PASSWORD"], "MARIADB_AUTO_UPGRADE": "1"}
    bk = env_of(base_out, "skinvoice-backup.env")
    assert bk == {"DB_HOST": "db", "DB_NAME": "ninja", "DB_USER": "ninja", "MYSQL_PWD": BASE["DB_PASSWORD"],
                  "BACKUP_TIME": "02:30", "BACKUP_TZ": "UTC", "BACKUP_KEEP_DAYS": "14"}


def test_secrets_live_only_in_root_only_env_files(base_out):
    for f in (base_out / "var").rglob("*"):
        if f.is_file() and not f.name.endswith(".env"):
            text = f.read_text()
            for key in SECRETS:
                assert BASE[key] not in text, (f, key)
    pb = (ROLE / "deploy_skinvoice-prod.yml").read_text()
    block = pb.split("Process the skinvoice env files (root only)")[1].split("- name:")[0]
    assert "mode: '0600'" in block


def test_backup_script_is_copied_verbatim(base_out):
    copied = base_out / "_copy/var/data/skinvoice-prod/bin/skinvoice-backup"
    assert copied.read_text() == (ROLE / "src/skinvoice/skinvoice-backup").read_text()
    bk = compose(base_out)["services"]["backup"]
    assert bk["entrypoint"] == ["/bin/bash", "/usr/local/bin/skinvoice-backup"] and bk["command"] == ["loop"]


def test_nginx_conf_points_at_the_app_through_the_swarm_resolver(base_out):
    conf = (base_out / "var/data/config/skinvoice-prod/nginx/default.conf").read_text()
    assert "listen 8080" in conf and "root /var/www/html/public;" in conf
    assert "resolver 127.0.0.11" in conf and "app:9000" in conf
    assert "client_max_body_size 20M;" in conf
    assert "location = /nginx-health" in conf


def test_db_keeps_the_mariadb_tclog_guard_and_auto_upgrade(base_out):
    db = compose(base_out)["services"]["db"]
    assert db["entrypoint"][:2] == ["/bin/sh", "-c"] and "tc.log" in db["entrypoint"][2]
    assert db["stop_grace_period"] == "120s"
    assert db["healthcheck"]["test"] == ["CMD", "healthcheck.sh", "--connect", "--innodb_initialized"]


@pytest.mark.parametrize("env,host,router", [
    ("dev", "skinvoice-dev.render.example.test", "skinvoice-dev"),
    ("staging", "skinvoice-staging.render.example.test", "skinvoice-staging"),
    ("prod", "skinvoice.render.example.test", "skinvoice"),
])
def test_every_env_renders_its_own_host_router_data_dir_and_subnet(tmp_path, env, host, router):
    out = ok(tmp_path, BASE, env)
    svcs = compose(out, env)["services"]
    rs = routers(svcs["web"])
    assert rs[router]["rule"] == f"Host(`{host}`)"
    assert rs[f"{router}-public"]["rule"].startswith(f"Host(`{host}`) && (")
    assert env_of(out, env=env)["APP_URL"] == f"https://{host}"
    assert svcs["db"]["volumes"] == [f"/var/data/skinvoice-{env}/db:/var/lib/mysql"]
    assert svcs["app"]["networks"] == [f"skinvoice-{env}"]
    pb = (ROLE / f"deploy_skinvoice-{env}.yml").read_text()
    assert SUBNETS[env] in pb and f"skinvoice_{env}_networks" in pb


# --- every knob set ----------------------------------------------------------

def test_set_pass_images_host_placement_and_paths(set_out):
    svcs = compose(set_out)["services"]
    assert svcs["app"]["image"] == SET["IMAGE"] and svcs["web"]["image"] == SET["WEB_IMAGE"]
    assert svcs["db"]["image"] == SET["MARIADB_IMAGE"] and svcs["redis"]["image"] == SET["REDIS_IMAGE"]
    want = ["node.role == worker", "node.labels.skinvoice == true", "node.hostname == render-node-1"]
    for name in ("app", "web", "db", "redis", "backup"):
        assert svcs[name]["deploy"]["placement"]["constraints"] == want, name
    assert svcs["app"]["volumes"][0] == "/srv/skinvoice-render/public:/var/www/html/public"
    assert svcs["db"]["volumes"] == ["/srv/skinvoice-render/db:/var/lib/mysql"]
    assert svcs["backup"]["volumes"][1] == "/srv/skinvoice-render/backup:/backup"
    assert svcs["web"]["deploy"]["replicas"] == 2
    rs = routers(svcs["web"])
    assert rs["skinvoice"]["rule"] == "Host(`invoices.example.test`)"
    assert rs["skinvoice"]["tls.options"] == "modern@file"


def test_set_pass_env_carries_mail_oidc_and_extra_env(set_out):
    env = env_of(set_out)
    assert env["APP_URL"] == "https://invoices.example.test"
    assert (env["MAIL_MAILER"], env["MAIL_HOST"], env["MAIL_PORT"]) == ("smtp", "smtp.example.test", "465")
    assert (env["MAIL_ENCRYPTION"], env["MAIL_FROM_ADDRESS"]) == ("ssl", "billing@example.test")
    assert env["MAIL_FROM_NAME"] == "Example Services LLC"
    assert env["OIDC_ISSUER"] == "https://sso.example.test/application/o/skinvoice"
    assert (env["OIDC_CLIENT_ID"], env["OIDC_AUTO"]) == ("skinvoice", "true")
    assert env["OIDC_PROVIDER_LABEL"] == "Example SSO"
    assert (env["DB_DATABASE"], env["DB_USERNAME"]) == ("invoices", "invoices")
    assert env["TRUSTED_PROXIES"] == "172.16.0.0/12"
    assert env["REQUIRE_HTTPS"] == "false"
    assert env["NORDIGEN_SECRET_ID"] == "example-nordigen-id"
    bk = env_of(set_out, "skinvoice-backup.env")
    assert (bk["BACKUP_TIME"], bk["BACKUP_TZ"], bk["BACKUP_KEEP_DAYS"]) == ("04:15", "Europe/Zurich", "30")


def test_backup_disabled_removes_the_sidecar_only(tmp_path):
    svcs = compose(ok(tmp_path, BASE | {"BACKUP_ENABLED": False}))["services"]
    assert sorted(svcs) == ["app", "db", "redis", "web"]


def test_empty_knobs_render_like_unset(tmp_path, base_out):
    empty = {k: "" for k in ("HOSTNAME", "IMAGE", "WEB_IMAGE", "MARIADB_IMAGE", "REDIS_IMAGE", "DATA_PATH",
                             "DATA_NODE", "TRAEFIK_MIDDLEWARES", "SSO_MIDDLEWARE", "PUBLIC_MIDDLEWARES",
                             "TLS_OPTIONS", "DB_DATABASE", "DB_USER", "TRUSTED_PROXIES")}
    out = ok(tmp_path, BASE | empty)
    for rel in ("skinvoice.yml", "skinvoice.env", "skinvoice-db.env", "skinvoice-backup.env"):
        rel = f"var/data/config/skinvoice-prod/{rel}"
        assert (out / rel).read_text() == (base_out / rel).read_text(), rel


# --- failures: fail closed ---------------------------------------------------

@pytest.mark.parametrize("key", ["APP_KEY", "DB_PASSWORD", "DB_ROOT_PASSWORD", "ADMIN_EMAIL", "ADMIN_PASSWORD"])
@pytest.mark.parametrize("how", ["missing", "empty"])
def test_a_missing_required_secret_fails_closed_and_prints_no_value(tmp_path, key, how):
    vault = {k: v for k, v in BASE.items() if k != key} if how == "missing" else BASE | {key: ""}
    log = fails(tmp_path, vault)
    assert f"skinvoice.{key}" in log
    for secret in SECRETS:
        if secret != key:
            assert BASE[secret] not in log, secret


def test_no_skinvoice_block_fails_closed(tmp_path):
    log = fails(tmp_path, None)
    assert "skinvoice.APP_KEY" in log


@pytest.mark.parametrize("app_key", ["not-base64", "base64:dG9vLXNob3J0", "ZXhhbXBsZS1hcHAta2V5LW5vdC1hLXNlY3JldC0wMTI="])
def test_a_malformed_app_key_fails(tmp_path, app_key):
    log = fails(tmp_path, BASE | {"APP_KEY": app_key})
    assert "skinvoice.APP_KEY" in log and app_key not in log


def test_a_short_admin_password_fails_without_printing_it(tmp_path):
    log = fails(tmp_path, BASE | {"ADMIN_PASSWORD": "short-pw"})
    assert "skinvoice.ADMIN_PASSWORD" in log and "short-pw" not in log


def test_an_admin_email_without_an_at_sign_fails(tmp_path):
    assert "skinvoice.ADMIN_EMAIL" in fails(tmp_path, BASE | {"ADMIN_EMAIL": "admin"})


@pytest.mark.parametrize("knob", ["IMAGE", "WEB_IMAGE", "MARIADB_IMAGE", "REDIS_IMAGE"])
def test_an_unpinned_image_fails(tmp_path, knob):
    assert "must be pinned by digest" in fails(tmp_path, BASE | {knob: "example/image:latest"})


def test_forward_auth_in_traefik_middlewares_is_refused(tmp_path):
    # it would put the client portal, payment webhooks and the API behind SSO
    log = fails(tmp_path, BASE | {"TRAEFIK_MIDDLEWARES": "default-no-error-pages@file,authentik@file"})
    assert "TRAEFIK_MIDDLEWARES" in log and "SSO_MIDDLEWARE" in log


@pytest.mark.parametrize("missing", ["OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET"])
def test_a_half_set_oidc_block_fails(tmp_path, missing):
    oidc = {"OIDC_ISSUER": "https://sso.example.test/application/o/skinvoice", "OIDC_CLIENT_ID": "skinvoice",
            "OIDC_CLIENT_SECRET": "example-oidc-secret-not-a-secret"}
    oidc.pop(missing)
    log = fails(tmp_path, BASE | oidc)
    assert "OIDC_ISSUER, OIDC_CLIENT_ID and OIDC_CLIENT_SECRET" in log
    assert "example-oidc-secret-not-a-secret" not in log


def test_local_data_path_without_data_node_fails(tmp_path):
    assert "DATA_NODE is empty" in fails(tmp_path, BASE | {"DATA_PATH": "/srv/skinvoice/data"})


@pytest.mark.parametrize("when", ["2:30", "24:00", "noon"])
def test_a_bad_backup_time_fails(tmp_path, when):
    assert "skinvoice.BACKUP_TIME" in fails(tmp_path, BASE | {"BACKUP_TIME": when})


def test_an_unknown_backup_time_zone_fails(tmp_path):
    assert "skinvoice.BACKUP_TZ" in fails(tmp_path, BASE | {"BACKUP_TZ": "Mars/Olympus_Mons"})


# --- static ------------------------------------------------------------------

def test_playbook_default_images_equal_the_compose_literals():
    template = (ROLE / "src/config/skinvoice/skinvoice.yml.j2").read_text()
    for env in ("dev", "staging", "prod"):
        pb = (ROLE / f"deploy_skinvoice-{env}.yml").read_text()
        got = {k: re.search(rf'ski_default_{k}_image: "([^"]+)"', pb).group(1) for k in ("app", "web", "db", "redis")}
        assert got == {"app": APP_IMAGE, "web": WEB_IMAGE, "db": DB_IMAGE, "redis": REDIS_IMAGE}, env
    for image in (APP_IMAGE, WEB_IMAGE, DB_IMAGE, REDIS_IMAGE):
        assert f"default('{image}', true)" in template, image


def test_env_playbooks_differ_only_in_env_tokens_and_subnets():
    norm = {}
    for env in ("dev", "staging", "prod"):
        text = (ROLE / f"deploy_skinvoice-{env}.yml").read_text()
        text = re.sub(r"172\.16\.\d+\.0/24", "SUBNET", text)
        norm[env] = re.sub(r"(?<![A-Za-z])(dev|staging|prod)(?![A-Za-z])", "ENV", text)
    assert norm["dev"] == norm["prod"] and norm["staging"] == norm["prod"]


def test_readme_states_the_license_and_the_public_paths():
    readme = (ROLE / "README.md").read_text()
    assert "Elastic License 2.0" in readme and "white-label" in readme.lower()
    for path in ("/client/", "/payment_webhook/", "/api/"):
        assert path in readme, path

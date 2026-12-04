"""skpass's deploy rendered through REAL Ansible (render/render_playbooks.py)
with a given vault: Vaultwarden pinned by digest, one app replica, the two
routers (the Bitwarden client paths never behind forward auth, the web vault
optionally behind SSO_MIDDLEWARE), the env file Vaultwarden reads through
ENV_FILE (single-quoted values, root only, the only place the admin token
lands), the data path / data node guard, and loud failures for a missing or
plaintext admin token, an unpinned image, half-configured SSO, SMTP or push,
and forward auth on the client router."""
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "render"))
import render_playbooks as rp  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")

ROLE = rp.ANSIBLE / "optional" / "skpass"
BASE = yaml.safe_load((rp.VARS / "skpass.example.yml").read_text())["skpass"]
SET = yaml.safe_load((rp.VARS / "skpass.set.yml").read_text())["skpass"]
IMAGE = ("vaultwarden/server:1.37.5@sha256:"
         "4fe17f415f90087377d37c755e0ea3cf189dcc6794e49cdd2a9adbb4937d9e1f")
API_RULE = ("Host(`{host}`) && (PathPrefix(`/api/`) || PathPrefix(`/identity/`) || PathPrefix(`/notifications/`)"
            " || PathPrefix(`/events/`) || PathPrefix(`/icons/`) || PathPrefix(`/attachments/`)"
            " || Path(`/alive`) || Path(`/app-id.json`) || PathPrefix(`/.well-known/`))")
# The paths every Bitwarden client (browser extension, desktop, mobile, CLI) calls.
CLIENT_PATHS = ["/api/sync", "/api/config", "/identity/connect/token", "/identity/connect/oidc-signin",
                "/notifications/hub", "/notifications/hub/negotiate", "/notifications/anonymous-hub",
                "/events/collect", "/icons/example.com/icon.png", "/attachments/c1/f1", "/alive", "/app-id.json",
                "/.well-known/appspecific/com.chrome.devtools.json"]


def render(tmp: Path, vault, env: str = "prod") -> tuple[dict, Path]:
    work = tmp / "work"
    if not (work / "ansible").exists():
        shutil.copytree(rp.ANSIBLE, work / "ansible")
        for task_file in (work / "ansible").glob("**/tasks/*.yml"):
            if task_file.name != "select_vault_file.yml":
                rp.rewrite_task_file(task_file)
    vars_dir = tmp / "vars"
    vars_dir.mkdir(exist_ok=True)
    doc = {} if vault is None else {"skpass": vault}
    (vars_dir / "skpass.example.yml").write_text(yaml.safe_dump(doc))
    shutil.copy(rp.VARS / "skpass.with.sksso.yml", vars_dir / "skpass.with.sksso.yml")
    run_dir = work / f"skpass-{env}-base"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    saved = rp.VARS
    rp.VARS = vars_dir
    try:
        pb = work / "ansible" / "optional" / "skpass" / f"deploy_skpass-{env}.yml"
        res = rp.run_one(work, "optional", "skpass", env, pb, "base")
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
    return yaml.safe_load((out / f"var/data/config/skpass-{env}/skpass.yml").read_text())


def labels(svc):
    return dict(l.split("=", 1) for l in svc["deploy"]["labels"])


def env_text(out, env="prod"):
    return (out / f"var/data/config/skpass-{env}/skpass.env").read_text()


def env_file(out, env="prod"):
    """KEY='value' lines (Vaultwarden's ENV_FILE, read by dotenvy and by the
    image's healthcheck with sh): every value single-quoted, so the `$` of an
    argon2 PHC string is never expanded."""
    found = {}
    for line in env_text(out, env).splitlines():
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"([A-Z][A-Z0-9_]*)='([^'\n]*)'", line)
        assert m, f"not a single-quoted KEY='value' line: {line!r}"
        found[m[1]] = m[2]
    return found


@pytest.fixture(scope="module")
def base_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skpass-base"), BASE)


@pytest.fixture(scope="module")
def set_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skpass-set"), BASE | SET)


# --- happy path: defaults --------------------------------------------------

def test_default_services_image_and_single_app_replica(base_out):
    svcs = compose(base_out)["services"]
    assert sorted(svcs) == ["app", "backup"]
    app, backup = svcs["app"], svcs["backup"]
    assert app["image"] == IMAGE and backup["image"] == IMAGE
    assert app["deploy"]["replicas"] == 1 and app["deploy"]["update_config"]["order"] == "stop-first"
    for svc in (app, backup):
        assert svc["deploy"]["restart_policy"]["condition"] == "any"
        assert "max_attempts" not in svc["deploy"]["restart_policy"]
        assert svc["deploy"]["placement"]["constraints"] == ["node.role == worker"]
    assert app["volumes"] == ["/var/data/skpass-prod/data:/data",
                              "/var/data/config/skpass-prod/skpass.env:/run/skpass/skpass.env:ro"]
    assert app["environment"] == {"ENV_FILE": "/run/skpass/skpass.env"}
    assert backup["volumes"] == ["/var/data/skpass-prod/data:/data", "/var/data/skpass-prod/backup:/backup",
                                 "/var/data/skpass-prod/bin/skpass-backup:/usr/local/bin/skpass-backup:ro"]
    assert backup["environment"]["DATA_FOLDER"] == "/data"
    assert backup["environment"]["ENABLE_DB_WAL"] == "false"
    assert app["networks"] == ["skpass-prod", "cloud-public-prod"]
    assert backup["networks"] == ["skpass-prod"]
    assert app["healthcheck"]["test"] == ["CMD", "/healthcheck.sh"]
    assert (app["healthcheck"]["interval"], app["healthcheck"]["timeout"], app["healthcheck"]["retries"],
            app["healthcheck"]["start_period"]) == ("30s", "10s", 3, "30s")
    assert backup["healthcheck"] == {"disable": True}
    assert backup["entrypoint"] == ["/bin/sh", "/usr/local/bin/skpass-backup"] and backup["command"] == ["loop"]


def test_data_lives_under_var_data_skpass_env_never_a_named_volume(base_out):
    doc = compose(base_out)
    assert "volumes" not in doc  # no named volume a --prune could orphan
    for svc in doc["services"].values():
        for v in svc["volumes"]:
            assert v.startswith("/var/data/"), v


def test_client_router_never_carries_forward_auth_by_default(base_out):
    lab = labels(compose(base_out)["services"]["app"])
    host = "skpass.render.example.test"
    assert lab["traefik.http.routers.skpass-api.rule"] == API_RULE.format(host=host)
    assert lab["traefik.http.routers.skpass-api.middlewares"] == "default-no-error-pages@file"
    assert lab["traefik.http.routers.skpass-api.priority"] == "150"
    assert lab["traefik.http.routers.skpass-api.service"] == "skpass"
    assert lab["traefik.http.routers.skpass.rule"] == f"Host(`{host}`)"
    # default SSO_MIDDLEWARE: none, the web vault is not behind forward auth either
    assert lab["traefik.http.routers.skpass.middlewares"] == "default-no-error-pages@file"
    assert not any(k.endswith(".tls.options") for k in lab)
    assert lab["traefik.http.services.skpass.loadbalancer.server.port"] == "80"
    assert lab["traefik.http.services.skpass.loadbalancer.healthcheck.path"] == "/alive"
    assert not any(k.startswith("traefik") for k in labels(compose(base_out)["services"]["backup"]))


def test_sso_middleware_guards_the_web_vault_only(tmp_path):
    out = ok(tmp_path, BASE | {"SSO_MIDDLEWARE": "authentik@file"})
    lab = labels(compose(out)["services"]["app"])
    assert lab["traefik.http.routers.skpass.middlewares"] == "default-no-error-pages@file,authentik@file"
    # the router every Bitwarden client talks to stays outside forward auth
    assert "authentik" not in lab["traefik.http.routers.skpass-api.middlewares"]
    assert lab["traefik.http.routers.skpass-api.middlewares"] == "default-no-error-pages@file"
    assert int(lab["traefik.http.routers.skpass-api.priority"]) > len(lab["traefik.http.routers.skpass.rule"])


@pytest.mark.parametrize("path", CLIENT_PATHS)
def test_every_client_path_matches_the_api_router(path):
    # Path(`x`) and PathPrefix(`x`) as Traefik reads them
    rule = API_RULE.format(host="h")
    exact = re.findall(r"Path\(`([^`]+)`\)", rule)
    prefixes = re.findall(r"PathPrefix\(`([^`]+)`\)", rule)
    assert path in exact or any(path.startswith(p) for p in prefixes), path


def test_default_env_file_is_locked_down(base_out):
    env = env_file(base_out)
    assert env["DOMAIN"] == "https://skpass.render.example.test"
    assert env["ADMIN_TOKEN"] == BASE["ADMIN_TOKEN"]
    want = {
        "SIGNUPS_ALLOWED": "false", "INVITATIONS_ALLOWED": "true", "SIGNUPS_VERIFY": "false",
        "SHOW_PASSWORD_HINT": "false", "PASSWORD_HINTS_ALLOWED": "false", "EMERGENCY_ACCESS_ALLOWED": "true",
        "SENDS_ALLOWED": "true", "ENABLE_WEBSOCKET": "true", "ENABLE_DB_WAL": "false",
        "DATA_FOLDER": "/data", "ROCKET_PORT": "80", "SSO_ENABLED": "false", "PUSH_ENABLED": "false",
        "IP_HEADER": "X-Real-IP", "LOG_LEVEL": "info", "TZ": "UTC", "ADMIN_SESSION_LIFETIME": "20",
    }
    assert {k: env[k] for k in want} == want
    for absent in ("SMTP_HOST", "SMTP_PASSWORD", "SSO_CLIENT_SECRET", "SSO_AUTHORITY", "PUSH_INSTALLATION_KEY",
                   "DATABASE_URL", "SIGNUPS_DOMAINS_WHITELIST"):
        assert absent not in env, absent


def test_admin_token_lands_only_in_the_root_only_env_file(base_out):
    token = BASE["ADMIN_TOKEN"]
    hits = [f for f in (base_out / "var").rglob("*") if f.is_file() and token in f.read_text()]
    assert hits == [base_out / "var/data/config/skpass-prod/skpass.env"]
    pb = (ROLE / "deploy_skpass-prod.yml").read_text()
    block = pb.split("Process the Vaultwarden env file")[1].split("- name:")[0]
    assert "mode: '0600'" in block and "no_log: true" in block


def test_backup_script_is_copied_verbatim(base_out):
    copied = base_out / "_copy/var/data/skpass-prod/bin/skpass-backup"
    assert copied.read_text() == (ROLE / "src/skpass/skpass-backup").read_text()


@pytest.mark.parametrize("env,host,router,subnet", [
    ("dev", "skpass-dev.render.example.test", "skpass-dev", "172.16.74.0/24"),
    ("staging", "skpass-staging.render.example.test", "skpass-staging", "172.16.73.0/24"),
    ("prod", "skpass.render.example.test", "skpass", "172.16.72.0/24"),
])
def test_every_env_host_router_and_subnet(tmp_path, env, host, router, subnet):
    out = ok(tmp_path, BASE, env)
    app = compose(out, env)["services"]["app"]
    lab = labels(app)
    assert lab[f"traefik.http.routers.{router}-api.rule"] == API_RULE.format(host=host)
    assert lab[f"traefik.http.routers.{router}.rule"] == f"Host(`{host}`)"
    assert lab[f"traefik.http.routers.{router}-api.service"] == router
    assert app["volumes"][0] == f"/var/data/skpass-{env}/data:/data"
    assert env_file(out, env)["DOMAIN"] == f"https://{host}"
    assert subnet in (ROLE / f"deploy_skpass-{env}.yml").read_text()


# --- every knob set --------------------------------------------------------

def test_set_pass_routers(set_out):
    lab = labels(compose(set_out)["services"]["app"])
    assert lab["traefik.http.routers.skpass.rule"] == "Host(`vault.example.test`)"
    assert lab["traefik.http.routers.skpass.middlewares"] == "crowdsec-bouncer@file,default@file,authentik@file"
    # derived: CrowdSec kept (the login endpoint is the brute-force target), error pages and SSO dropped
    assert lab["traefik.http.routers.skpass-api.middlewares"] == "crowdsec-bouncer@file,default-no-error-pages@file"
    assert lab["traefik.http.routers.skpass-api.rule"] == API_RULE.format(host="vault.example.test")
    assert lab["traefik.http.routers.skpass.tls.options"] == "modern@file"
    assert lab["traefik.http.routers.skpass-api.tls.options"] == "modern@file"


def test_set_pass_pins_both_services_to_the_data_node(set_out):
    svcs = compose(set_out)["services"]
    want = ["node.role == worker", "node.labels.skpass == true", "node.hostname == render-node-1"]
    assert svcs["app"]["deploy"]["placement"]["constraints"] == want
    assert svcs["backup"]["deploy"]["placement"]["constraints"] == want
    assert svcs["app"]["image"] == SET["IMAGE"] and svcs["backup"]["image"] == SET["IMAGE"]
    assert svcs["app"]["volumes"][0] == "/var/lib/skpass-render/data:/data"
    assert svcs["app"]["deploy"]["resources"]["limits"] == {"cpus": "1.00", "memory": "512M"}
    assert svcs["backup"]["environment"] == {"DATA_FOLDER": "/data", "ENABLE_DB_WAL": "true",
                                             "BACKUP_FREQUENCY": "3600", "BACKUP_KEEP_DAYS": "14",
                                             "BACKUP_START_DELAY": "10"}


def test_set_pass_env_carries_every_setting(set_out):
    env = env_file(set_out)
    assert env["DOMAIN"] == "https://vault.example.test"
    assert (env["SIGNUPS_ALLOWED"], env["SIGNUPS_VERIFY"], env["SIGNUPS_DOMAINS_WHITELIST"]) == \
        ("true", "true", "example.test,example.org")
    assert env["INVITATION_ORG_NAME"] == "Example Vault" and env["ORG_CREATION_USERS"] == "admin@example.test"
    assert (env["EMERGENCY_ACCESS_ALLOWED"], env["SENDS_ALLOWED"]) == ("false", "false")
    assert (env["ICON_SERVICE"], env["DISABLE_ICON_DOWNLOAD"]) == ("duckduckgo", "true")
    assert (env["ENABLE_DB_WAL"], env["LOG_LEVEL"], env["TZ"], env["ADMIN_SESSION_LIFETIME"]) == \
        ("true", "warn", "Europe/Zurich", "10")
    assert {k: env[k] for k in ("SMTP_HOST", "SMTP_FROM", "SMTP_FROM_NAME", "SMTP_PORT", "SMTP_SECURITY",
                                "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_TIMEOUT")} == {
        "SMTP_HOST": "smtp.example.test", "SMTP_FROM": "vault@example.test", "SMTP_FROM_NAME": "Example Vault",
        "SMTP_PORT": "465", "SMTP_SECURITY": "force_tls", "SMTP_USERNAME": "vault@example.test",
        "SMTP_PASSWORD": "example-smtp-password-not-a-secret", "SMTP_TIMEOUT": "30"}
    assert {k: env[k] for k in env if k.startswith("SSO_")} == {
        "SSO_ENABLED": "true", "SSO_ONLY": "false", "SSO_AUTHORITY": "https://sso.example.test/application/o/skpass/",
        "SSO_CLIENT_ID": "skpass", "SSO_CLIENT_SECRET": "example-sso-client-secret-not-a-secret-0123456789",
        "SSO_SCOPES": "email profile offline_access", "SSO_PKCE": "true", "SSO_SIGNUPS_ALLOWED": "true",
        "SSO_SIGNUPS_MATCH_EMAIL": "true", "SSO_ALLOW_UNKNOWN_EMAIL_VERIFICATION": "false"}
    assert (env["PUSH_ENABLED"], env["PUSH_INSTALLATION_ID"], env["PUSH_INSTALLATION_KEY"]) == \
        ("true", "00000000-0000-0000-0000-000000000000", "example-push-key-not-a-secret")
    assert (env["PUSH_RELAY_URI"], env["PUSH_IDENTITY_URI"]) == ("https://api.bitwarden.eu",
                                                                  "https://identity.bitwarden.eu")
    assert env["TRASH_AUTO_DELETE_DAYS"] == "30"


def test_sso_off_by_default_and_sso_signups_follow_signups_when_on(tmp_path):
    out = ok(tmp_path, BASE | {"SSO_ENABLED": True, "SSO_AUTHORITY": "https://sso.example.test/application/o/skpass/",
                               "SSO_CLIENT_ID": "skpass", "SSO_CLIENT_SECRET": "x" * 40})
    env = env_file(out)
    assert env["SSO_ENABLED"] == "true" and env["SSO_ONLY"] == "false"
    # invitations only, like the password signup, unless the vault opens it
    assert env["SSO_SIGNUPS_ALLOWED"] == "false"
    assert env["SSO_SIGNUPS_MATCH_EMAIL"] == "true" and env["SSO_PKCE"] == "true"
    assert env["SSO_SCOPES"] == "email profile offline_access"


# --- knob off / edge ----------------------------------------------------------

def test_backup_disabled_removes_the_sidecar_only(tmp_path):
    svcs = compose(ok(tmp_path, BASE | {"BACKUP_ENABLED": False}))["services"]
    assert sorted(svcs) == ["app"]


def test_empty_knobs_render_like_unset(tmp_path, base_out):
    empty = {k: "" for k in ("HOSTNAME", "IMAGE", "DATA_PATH", "BACKUP_PATH", "DATA_NODE", "TRAEFIK_MIDDLEWARES",
                             "API_MIDDLEWARES", "SSO_MIDDLEWARE", "TLS_OPTIONS", "DB_WAL", "SMTP_HOST")}
    out = ok(tmp_path, BASE | empty)
    for rel in ("var/data/config/skpass-prod/skpass.yml", "var/data/config/skpass-prod/skpass.env"):
        assert (out / rel).read_text() == (base_out / rel).read_text(), rel


def test_local_data_path_turns_wal_on_and_shared_storage_keeps_it_off(tmp_path):
    out = ok(tmp_path, BASE | {"DATA_PATH": "/srv/skpass/data", "BACKUP_PATH": "/var/data/skpass-prod/backup",
                               "DATA_NODE": "node-1"})
    assert env_file(out)["ENABLE_DB_WAL"] == "true"
    assert compose(out)["services"]["backup"]["environment"]["ENABLE_DB_WAL"] == "true"


def test_api_middlewares_knob_replaces_the_derived_chain(tmp_path):
    out = ok(tmp_path, BASE | {"API_MIDDLEWARES": "ipallowlist@file,default-no-error-pages@file"})
    lab = labels(compose(out)["services"]["app"])
    assert lab["traefik.http.routers.skpass-api.middlewares"] == "ipallowlist@file,default-no-error-pages@file"


def test_signups_open_is_allowed_but_reported(tmp_path):
    out = ok(tmp_path, BASE | {"SIGNUPS_ALLOWED": True})
    assert env_file(out)["SIGNUPS_ALLOWED"] == "true"
    res, _ = render(tmp_path, BASE | {"SIGNUPS_ALLOWED": True})
    assert "SIGNUPS_ALLOWED is true" in res["log"]


# --- failures -------------------------------------------------------------------

TOKEN_MSG = "skpass.ADMIN_TOKEN is required as an argon2id PHC string"
# Public, malformed test values (never valid hashes of anything).
PHC_ARGON2I = "$argon2i$v=19$m=4096,t=3,p=1$c2FsdHNhbHQ$aGFzaGhhc2hoYXNo"
PHC_TRUNCATED = "$argon2id$v=19$m=65540,t=3,p=4$broken"


@pytest.mark.parametrize("vault", [
    None,                                                                  # no skpass block at all
    {k: v for k, v in BASE.items() if k != "ADMIN_TOKEN"},                 # no token
    BASE | {"ADMIN_TOKEN": ""},                                            # empty
    BASE | {"ADMIN_TOKEN": "plaintext-admin-token-0123456789abcdef"},      # plaintext
    BASE | {"ADMIN_TOKEN": PHC_ARGON2I},                                  # argon2i, not id
    BASE | {"ADMIN_TOKEN": PHC_TRUNCATED},                                # truncated PHC
], ids=["no-block", "missing", "empty", "plaintext", "argon2i", "truncated"])
def test_missing_or_plaintext_admin_token_fails_closed(tmp_path, vault):
    log = fails(tmp_path, vault)
    assert TOKEN_MSG in log and "vaultwarden hash" in log
    assert "plaintext-admin-token-0123456789abcdef" not in log


def test_unpinned_image_fails(tmp_path):
    log = fails(tmp_path, BASE | {"IMAGE": "vaultwarden/server:latest"})
    assert "must be pinned by digest" in log


@pytest.mark.parametrize("drop,extra", [
    ("SSO_CLIENT_SECRET", {}),
    ("SSO_AUTHORITY", {}),
    ("SSO_CLIENT_ID", {}),
    (None, {"SSO_AUTHORITY": "http://sso.example.test/application/o/skpass/"}),
    (None, {"SSO_CLIENT_SECRET": "short"}),
])
def test_half_configured_sso_fails(tmp_path, drop, extra):
    sso = {"SSO_ENABLED": True, "SSO_AUTHORITY": "https://sso.example.test/application/o/skpass/",
           "SSO_CLIENT_ID": "skpass", "SSO_CLIENT_SECRET": "x" * 40}
    if drop:
        sso.pop(drop)
    log = fails(tmp_path, BASE | sso | extra)
    assert "SSO_ENABLED" in log and "SSO_AUTHORITY" in log
    assert "x" * 40 not in log


def test_sso_only_without_sso_fails(tmp_path):
    log = fails(tmp_path, BASE | {"SSO_ONLY": True})
    assert "SSO_ONLY" in log


def test_smtp_username_without_password_fails(tmp_path):
    log = fails(tmp_path, BASE | {"SMTP_HOST": "smtp.example.test", "SMTP_FROM": "v@example.test",
                                  "SMTP_USERNAME": "v@example.test"})
    assert "SMTP_PASSWORD" in log


def test_smtp_host_without_from_fails(tmp_path):
    log = fails(tmp_path, BASE | {"SMTP_HOST": "smtp.example.test"})
    assert "SMTP_FROM" in log


def test_push_without_installation_key_fails(tmp_path):
    log = fails(tmp_path, BASE | {"PUSH_ENABLED": True, "PUSH_INSTALLATION_ID": "abc"})
    assert "PUSH_INSTALLATION_KEY" in log


@pytest.mark.parametrize("knob", ["TRAEFIK_MIDDLEWARES", "API_MIDDLEWARES"])
def test_forward_auth_on_the_client_router_is_refused(tmp_path, knob):
    log = fails(tmp_path, BASE | {knob: "default-no-error-pages@file,authentik@file"})
    assert knob in log and "forward auth" in log


def test_a_single_quote_in_a_value_is_refused(tmp_path):
    log = fails(tmp_path, BASE | {"SMTP_HOST": "smtp.example.test", "SMTP_FROM": "v@example.test",
                                  "SMTP_FROM_NAME": "Bob's vault"})
    assert "single quote" in log and "SMTP_FROM_NAME" in log


@pytest.mark.parametrize("key", ["DATABASE_URL", "ADMIN_TOKEN", "DOMAIN", "DATA_FOLDER"])
def test_extra_env_cannot_override_what_the_role_owns(tmp_path, key):
    log = fails(tmp_path, BASE | {"extra_env": {key: "x"}})
    assert "extra_env" in log and key in log


def test_unknown_db_wal_fails(tmp_path):
    log = fails(tmp_path, BASE | {"DB_WAL": "sometimes"})
    assert "DB_WAL" in log


def test_local_data_path_without_data_node_fails(tmp_path):
    log = fails(tmp_path, BASE | {"DATA_PATH": "/srv/skpass/data"})
    assert "DATA_NODE is empty" in log


# --- static ------------------------------------------------------------------

def test_playbook_default_image_equals_the_compose_literals():
    template = (ROLE / "src/config/skpass/skpass.yml.j2").read_text()
    for env in ("dev", "staging", "prod"):
        pb = (ROLE / f"deploy_skpass-{env}.yml").read_text()
        assert re.search(r'skv_default_image: "([^"]+)"', pb).group(1) == IMAGE, env
    assert template.count(f"default('{IMAGE}', true)") == 2


def test_env_playbooks_differ_only_in_env_and_subnets():
    def norm(text):
        text = re.sub(r"(?<![A-Za-z])(dev|staging|prod)(?![A-Za-z])", "ENV", text)
        return re.sub(r"\d+\.\d+\.\d+\.\d+/\d+", "CIDR", text)
    prod = norm((ROLE / "deploy_skpass-prod.yml").read_text())
    for env in ("dev", "staging"):
        assert norm((ROLE / f"deploy_skpass-{env}.yml").read_text()) == prod, env


def test_readme_documents_the_client_paths_and_token_hashing():
    readme = (ROLE / "README.md").read_text()
    assert "vaultwarden hash" in readme and "SSO_MIDDLEWARE" in readme
    for p in ("/api/", "/identity/", "/notifications/"):
        assert p in readme, p

"""sktunes's deploy rendered through REAL Ansible (render/render_playbooks.py)
with a given vault: Navidrome pinned by tag and digest, one replica, data and
backups under /var/data/sktunes-<env>/, the music folder mounted read-only
from an instance-set path, and the routers.

The router split is the point of this role. Phone apps (DSub, Symfonium,
Substreamer, ...) speak the Subsonic API at /rest/ with their own credentials
and cannot pass a forward-auth login, so the `sktunes[-env]-api` router never
carries the SSO middleware, whatever the vault says. When the instance turns
SSO on for the web UI, Navidrome's external auth (ExtAuth) trusts the user
header Authentik's forward auth sets, but only from the Traefik network, and
every router strips a client-sent copy of that header first: on /rest/ a
forged header would otherwise sign anyone in as anyone.

Failures: a missing or weak password encryption key, a missing music path,
an unpinned image, forward auth smuggled into the chains, a trusted-source
list that trusts everybody, and local paths without a pinned data node.
"""
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "render"))
import render_playbooks as rp  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")

ROLE = rp.ANSIBLE / "optional" / "sktunes"
BASE = yaml.safe_load((rp.VARS / "sktunes.example.yml").read_text())["sktunes"]
SET = yaml.safe_load((rp.VARS / "sktunes.set.yml").read_text())["sktunes"]
IMAGE = ("deluan/navidrome:0.65.0@sha256:"
         "9e53a54af883627d7c4ca54a7a11c804e4b89844544eb715656fa93badce0ce4")
SSO = {"SSO_MIDDLEWARE": "authentik@file"}
CLOUD_PUBLIC = {"prod": "172.16.200.0/24", "staging": "172.16.201.0/24", "dev": "172.16.202.0/24"}


def render(tmp: Path, vault, env: str = "prod") -> tuple[dict, Path]:
    work = tmp / "work"
    if not (work / "ansible").exists():
        shutil.copytree(rp.ANSIBLE, work / "ansible")
        for task_file in (work / "ansible").glob("**/tasks/*.yml"):
            if task_file.name != "select_vault_file.yml":
                rp.rewrite_task_file(task_file)
    vars_dir = tmp / "vars"
    vars_dir.mkdir(exist_ok=True)
    doc = {} if vault is None else {"sktunes": vault}
    (vars_dir / "sktunes.example.yml").write_text(yaml.safe_dump(doc))
    run_dir = work / f"sktunes-{env}-base"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    saved = rp.VARS
    rp.VARS = vars_dir
    try:
        pb = work / "ansible" / "optional" / "sktunes" / f"deploy_sktunes-{env}.yml"
        res = rp.run_one(work, "optional", "sktunes", env, pb, "base")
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
    return yaml.safe_load((out / f"var/data/config/sktunes-{env}/sktunes.yml").read_text())


def labels(out, env="prod"):
    return dict(l.split("=", 1) for l in compose(out, env)["services"]["navidrome"]["deploy"]["labels"])


def env_file(out, env="prod"):
    return dict(l.split("=", 1) for l in (out / f"var/data/config/sktunes-{env}/sktunes.env").read_text()
                .splitlines() if l and not l.startswith("#"))


def toml(out, data="/var/data/sktunes-prod/data"):
    return (out / f"_copy{data}/navidrome.toml").read_text()


def mws(lab, router):
    return lab[f"traefik.http.routers.{router}.middlewares"].split(",")


@pytest.fixture(scope="module")
def base_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("sktunes-base"), BASE)


@pytest.fixture(scope="module")
def sso_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("sktunes-sso"), BASE | SSO)


@pytest.fixture(scope="module")
def set_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("sktunes-set"), BASE | SET)


# --- happy path: defaults --------------------------------------------------

def test_default_service_image_mounts_and_single_replica(base_out):
    svcs = compose(base_out)["services"]
    assert sorted(svcs) == ["navidrome"]
    nd = svcs["navidrome"]
    assert nd["image"] == IMAGE
    assert nd["deploy"]["replicas"] == 1 and nd["deploy"]["update_config"]["order"] == "stop-first"
    assert nd["deploy"]["restart_policy"]["condition"] == "any"
    assert "max_attempts" not in nd["deploy"]["restart_policy"]
    assert nd["deploy"]["placement"]["constraints"] == ["node.role == worker"]
    assert nd["volumes"] == ["/var/data/sktunes-prod/data:/data",
                             "/var/data/skfetch-prod/media/music:/music:ro",
                             "/var/data/sktunes-prod/backup:/backup"]
    assert nd["env_file"] == ["/var/data/config/sktunes-prod/sktunes.env"]
    assert nd["user"] == "4533:4533"  # never root (Navidrome's security docs)
    assert nd["networks"] == ["sktunes-prod", "cloud-public-prod"]
    assert nd["healthcheck"]["test"] == ["CMD", "wget", "-q", "--spider", "http://127.0.0.1:4533/ping"]
    assert (nd["healthcheck"]["interval"], nd["healthcheck"]["timeout"], nd["healthcheck"]["retries"],
            nd["healthcheck"]["start_period"]) == ("30s", "10s", 3, "60s")


def test_default_routers_split_rest_from_the_ui_without_sso(base_out):
    lab = labels(base_out)
    assert lab["traefik.http.routers.sktunes-api.rule"] == "Host(`sktunes.render.example.test`) && PathPrefix(`/rest/`)"
    assert lab["traefik.http.routers.sktunes.rule"] == "Host(`sktunes.render.example.test`)"
    assert mws(lab, "sktunes-api") == ["default-no-error-pages@file"]
    assert mws(lab, "sktunes") == ["default-no-error-pages@file"]
    assert lab["traefik.http.routers.sktunes-api.service"] == "sktunes"
    assert lab["traefik.http.routers.sktunes.service"] == "sktunes"
    assert lab["traefik.http.services.sktunes.loadbalancer.server.port"] == "4533"
    assert lab["traefik.http.services.sktunes.loadbalancer.healthcheck.path"] == "/ping"
    assert lab["traefik.swarm.network"] == "cloud-public-prod"
    assert not any(k.endswith(".tls.options") for k in lab)
    # no SSO, so no header stripping and no external auth at all
    assert not any("strip-user" in k or "authentik" in v for k, v in lab.items())


def test_default_env_keeps_extauth_off_and_insights_off(base_out):
    assert env_file(base_out) == {
        "ND_MUSICFOLDER": "/music", "ND_DATAFOLDER": "/data", "ND_PORT": "4533", "ND_ENFORCENONROOTUSER": "true",
        "ND_LOGLEVEL": "info", "ND_SCANNER_SCHEDULE": "@every 1h",
        "ND_ENABLEINSIGHTSCOLLECTOR": "false", "ND_ENABLESHARING": "false",
        "ND_BACKUP_PATH": "/backup", "ND_BACKUP_SCHEDULE": "0 3 * * *", "ND_BACKUP_COUNT": "7",
        "TZ": "UTC",
    }


def test_encryption_key_lands_only_in_the_root_only_config_file(base_out):
    key = BASE["PASSWORD_ENCRYPTION_KEY"]
    assert toml(base_out) == f'# Written by the sktunes deploy. Settings come from the env file.\nPasswordEncryptionKey = "{key}"\n'
    for f in (base_out / "var").rglob("*"):
        if f.is_file():
            assert key not in f.read_text(), f
    pb = (ROLE / "deploy_sktunes-prod.yml").read_text()
    block = pb.split("Write the password encryption key")[1].split("- name:")[0]
    assert "mode: '0600'" in block and "no_log: true" in block


@pytest.mark.parametrize("env,host,router", [
    ("dev", "sktunes-dev.render.example.test", "sktunes-dev"),
    ("staging", "sktunes-staging.render.example.test", "sktunes-staging"),
])
def test_dev_and_staging_hosts_routers_and_subnets(tmp_path, env, host, router):
    out = ok(tmp_path, BASE | SSO, env)
    lab = labels(out, env)
    assert lab[f"traefik.http.routers.{router}-api.rule"] == f"Host(`{host}`) && PathPrefix(`/rest/`)"
    assert lab[f"traefik.http.routers.{router}.rule"] == f"Host(`{host}`)"
    assert "authentik@file" not in mws(lab, f"{router}-api")
    assert mws(lab, router)[-1] == "authentik@file"
    assert env_file(out, env)["ND_EXTAUTH_TRUSTEDSOURCES"] == CLOUD_PUBLIC[env]
    subnet = {"dev": "172.16.86.0/24", "staging": "172.16.85.0/24"}[env]
    assert subnet in (ROLE / f"deploy_sktunes-{env}.yml").read_text()
    assert compose(out, env)["services"]["navidrome"]["volumes"][0] == f"/var/data/sktunes-{env}/data:/data"


def test_prod_subnet_is_the_reserved_one():
    assert "172.16.84.0/24" in (ROLE / "deploy_sktunes-prod.yml").read_text()


# --- SSO on: the web UI behind forward auth, /rest/ never --------------------

def test_sso_puts_forward_auth_on_the_ui_router_only(sso_out):
    lab = labels(sso_out)
    assert mws(lab, "sktunes") == ["sktunes-strip-user", "default-no-error-pages@file", "authentik@file"]
    assert mws(lab, "sktunes-api") == ["sktunes-strip-user", "default-no-error-pages@file"]


def test_rest_router_never_carries_the_sso_middleware(sso_out, set_out):
    for out, sso in ((sso_out, "authentik@file"), (set_out, SET["SSO_MIDDLEWARE"])):
        lab = labels(out)
        assert "PathPrefix(`/rest/`)" in lab["traefik.http.routers.sktunes-api.rule"]
        assert sso not in mws(lab, "sktunes-api")
        assert not any("authentik" in m for m in mws(lab, "sktunes-api"))


def test_sso_strips_the_client_user_header_on_every_router(sso_out):
    lab = labels(sso_out)
    # An empty customRequestHeaders value REMOVES the header (Traefik headers middleware).
    assert lab["traefik.http.middlewares.sktunes-strip-user.headers.customrequestheaders.X-authentik-username"] == ""
    routers = {k.split(".")[3] for k in lab if k.startswith("traefik.http.routers.")}
    assert routers == {"sktunes", "sktunes-api"}
    for r in routers:
        assert mws(lab, r)[0] == "sktunes-strip-user", r


def test_sso_wires_navidrome_extauth_to_authentiks_header_from_the_traefik_network_only(sso_out):
    env = env_file(sso_out)
    assert env["ND_EXTAUTH_USERHEADER"] == "X-authentik-username"
    assert env["ND_EXTAUTH_TRUSTEDSOURCES"] == CLOUD_PUBLIC["prod"]
    assert "ND_EXTAUTH_LOGOUTURL" not in env


def test_sso_with_extauth_off_gates_the_ui_but_trusts_no_header(tmp_path):
    out = ok(tmp_path, BASE | SSO | {"EXTAUTH": False})
    lab = labels(out)
    assert mws(lab, "sktunes") == ["default-no-error-pages@file", "authentik@file"]
    assert mws(lab, "sktunes-api") == ["default-no-error-pages@file"]
    assert not any(k.startswith("ND_EXTAUTH") for k in env_file(out))


def test_sharing_adds_share_to_the_public_router(tmp_path):
    out = ok(tmp_path, BASE | SSO | {"ENABLE_SHARING": True})
    lab = labels(out)
    assert lab["traefik.http.routers.sktunes-api.rule"] == (
        "Host(`sktunes.render.example.test`) && (PathPrefix(`/rest/`) || PathPrefix(`/share/`))")
    assert env_file(out)["ND_ENABLESHARING"] == "true"


# --- every knob set --------------------------------------------------------

def test_set_pass_routers_chains_and_tls(set_out):
    lab = labels(set_out)
    assert lab["traefik.http.routers.sktunes-api.rule"] == (
        "Host(`music.example.test`) && (PathPrefix(`/rest/`) || PathPrefix(`/share/`))")
    assert lab["traefik.http.routers.sktunes.rule"] == "Host(`music.example.test`)"
    assert mws(lab, "sktunes") == ["sktunes-strip-user", "crowdsec-bouncer@file", "default@file", "authentik@file"]
    assert mws(lab, "sktunes-api") == ["sktunes-strip-user", "crowdsec-bouncer@file", "default-no-error-pages@file"]


def test_set_pass_pins_to_the_data_node_with_local_paths(set_out):
    nd = compose(set_out)["services"]["navidrome"]
    assert nd["image"] == SET["IMAGE"]
    assert nd["user"] == "1000:1000"
    assert nd["deploy"]["placement"]["constraints"] == [
        "node.role == worker", "node.labels.sktunes == true", "node.hostname == render-node-1"]
    assert nd["volumes"] == ["/var/lib/sktunes-render/data:/data", "/srv/media/music:/music:ro",
                             "/var/lib/sktunes-render/backup:/backup"]
    assert nd["deploy"]["resources"]["limits"] == {"cpus": "2.00", "memory": "1G"}
    assert nd["deploy"]["resources"]["reservations"] == {"memory": "256M"}
    assert toml(set_out, "/var/lib/sktunes-render/data").startswith("# Written by the sktunes deploy")


def test_set_pass_env_carries_every_setting(set_out):
    env = env_file(set_out)
    assert env["ND_EXTAUTH_TRUSTEDSOURCES"] == "172.16.200.0/24,10.0.9.0/24"
    assert env["ND_EXTAUTH_LOGOUTURL"] == SET["EXTAUTH_LOGOUT_URL"]
    assert (env["ND_SCANNER_SCHEDULE"], env["ND_ENABLEINSIGHTSCOLLECTOR"], env["ND_LOGLEVEL"]) == (
        "@every 30m", "true", "debug")
    assert (env["ND_BACKUP_SCHEDULE"], env["ND_BACKUP_COUNT"]) == ("30 4 * * *", "14")
    assert env["TZ"] == "Europe/Zurich" and env["ND_DEFAULTTHEME"] == "Light"


# --- knob off ---------------------------------------------------------------

def test_backup_disabled_drops_the_mount_and_the_schedule(tmp_path):
    out = ok(tmp_path, BASE | {"BACKUP_ENABLED": False})
    nd = compose(out)["services"]["navidrome"]
    assert nd["volumes"] == ["/var/data/sktunes-prod/data:/data", "/var/data/skfetch-prod/media/music:/music:ro"]
    assert not any(k.startswith("ND_BACKUP") for k in env_file(out))


def test_empty_knobs_render_like_unset(tmp_path, base_out):
    empty = {k: "" for k in ("HOSTNAME", "IMAGE", "DATA_PATH", "BACKUP_PATH", "DATA_NODE", "TRAEFIK_MIDDLEWARES",
                             "API_MIDDLEWARES", "SSO_MIDDLEWARE", "TLS_OPTIONS", "EXTAUTH_TRUSTED_SOURCES",
                             "EXTAUTH_USER_HEADER", "SCAN_SCHEDULE", "BACKUP_SCHEDULE")}
    out = ok(tmp_path, BASE | empty)
    for rel in ("var/data/config/sktunes-prod/sktunes.yml", "var/data/config/sktunes-prod/sktunes.env"):
        assert (out / rel).read_text() == (base_out / rel).read_text(), rel


def test_api_chain_is_derived_without_error_pages(tmp_path):
    out = ok(tmp_path, BASE | {"TRAEFIK_MIDDLEWARES": "crowdsec-bouncer@file,default-no-crowdsec@file"})
    lab = labels(out)
    assert mws(lab, "sktunes") == ["crowdsec-bouncer@file", "default-no-crowdsec@file"]
    assert mws(lab, "sktunes-api") == ["crowdsec-bouncer@file", "default-no-error-pages@file"]


# --- failures ---------------------------------------------------------------

@pytest.mark.parametrize("vault", [
    None,                                                                   # no sktunes block at all
    {k: v for k, v in BASE.items() if k != "PASSWORD_ENCRYPTION_KEY"},      # no key
    BASE | {"PASSWORD_ENCRYPTION_KEY": ""},                                 # empty key
    BASE | {"PASSWORD_ENCRYPTION_KEY": "too-short-key"},                    # under 32 characters
    BASE | {"PASSWORD_ENCRYPTION_KEY": 'has "quotes" and spaces 0123456789abcdef'},  # breaks the TOML string
], ids=["no-block", "missing", "empty", "short", "bad-chars"])
def test_missing_or_weak_encryption_key_fails_loudly(tmp_path, vault):
    log = fails(tmp_path, vault)
    assert "sktunes.PASSWORD_ENCRYPTION_KEY is required" in log
    assert "too-short-key" not in log and "quotes" not in log


@pytest.mark.parametrize("path", [None, "", "music", "/srv/music:/etc", "/srv/mu sic"])
def test_missing_or_unsafe_music_path_fails(tmp_path, path):
    vault = {k: v for k, v in BASE.items() if k != "MUSIC_PATH"}
    if path is not None:
        vault["MUSIC_PATH"] = path
    log = fails(tmp_path, vault | {"DATA_NODE": "render-node-1"})
    assert "sktunes.MUSIC_PATH" in log


@pytest.mark.parametrize("run_as", ["root", "1000", "navidrome:navidrome", "0:0:0"])
def test_non_numeric_run_as_fails(tmp_path, run_as):
    log = fails(tmp_path, BASE | {"RUN_AS": run_as})
    assert "RUN_AS a numeric uid:gid" in log


def test_run_as_root_turns_the_non_root_guard_off(tmp_path):
    out = ok(tmp_path, BASE | {"RUN_AS": "0:0"})
    assert compose(out)["services"]["navidrome"]["user"] == "0:0"
    assert env_file(out)["ND_ENFORCENONROOTUSER"] == "false"


def test_data_dirs_and_key_file_belong_to_run_as():
    pb = (ROLE / "deploy_sktunes-prod.yml").read_text()
    for name in ("data and backup directories on shared storage", "local data and backup directories",
                 "Write the password encryption key"):
        block = pb.split(name)[1].split("- name:")[0]
        assert "owner: \"{{ skt_run_as.split(':')[0] }}\"" in block, name
        assert "group: \"{{ skt_run_as.split(':')[1] }}\"" in block, name


def test_unpinned_image_fails(tmp_path):
    log = fails(tmp_path, BASE | {"IMAGE": "deluan/navidrome:latest"})
    assert "must be pinned by digest" in log


@pytest.mark.parametrize("knob", ["TRAEFIK_MIDDLEWARES", "API_MIDDLEWARES"])
def test_forward_auth_in_a_chain_is_refused(tmp_path, knob):
    # in TRAEFIK_MIDDLEWARES it would also guard /rest/ through the derived chain;
    # in API_MIDDLEWARES it would lock every phone app out
    log = fails(tmp_path, BASE | {knob: "default-no-error-pages@file,authentik@file"})
    assert knob in log and "forward auth" in log


@pytest.mark.parametrize("sources", ["0.0.0.0/0", "172.16.200.0/24,0.0.0.0/0", "::/0", "everyone", "172.16.200.0"])
def test_extauth_trusting_everybody_or_garbage_is_refused(tmp_path, sources):
    log = fails(tmp_path, BASE | SSO | {"EXTAUTH_TRUSTED_SOURCES": sources})
    assert "EXTAUTH_TRUSTED_SOURCES" in log


def test_extauth_header_must_be_a_header_name(tmp_path):
    log = fails(tmp_path, BASE | SSO | {"EXTAUTH_USER_HEADER": "X-User: admin"})
    assert "EXTAUTH_USER_HEADER" in log


@pytest.mark.parametrize("knob,value", [("DATA_PATH", "/srv/sktunes/data"), ("BACKUP_PATH", "/srv/sktunes/backup"),
                                        ("MUSIC_PATH", "/srv/media/music")])
def test_local_path_without_data_node_fails(tmp_path, knob, value):
    log = fails(tmp_path, BASE | {knob: value})
    assert "DATA_NODE is empty" in log


# --- static ------------------------------------------------------------------

def test_playbook_default_image_equals_the_compose_literal():
    template = (ROLE / "src/config/sktunes/sktunes.yml.j2").read_text()
    for env in ("dev", "staging", "prod"):
        pb = (ROLE / f"deploy_sktunes-{env}.yml").read_text()
        assert re.search(r'skt_default_image: "([^"]+)"', pb).group(1) == IMAGE, env
    assert template.count(f"default('{IMAGE}', true)") == 1


def test_env_playbooks_differ_only_in_env_and_subnets():
    def norm(text):
        text = re.sub(r"(?<![A-Za-z])(dev|staging|prod)(?![A-Za-z])", "ENV", text)
        return re.sub(r"\d+\.\d+\.\d+\.\d+/\d+", "CIDR", text)
    prod = norm((ROLE / "deploy_sktunes-prod.yml").read_text())
    for env in ("dev", "staging"):
        assert norm((ROLE / f"deploy_sktunes-{env}.yml").read_text()) == prod, env


def test_portal_tile_resolves_sso_access():
    pb = (ROLE / "deploy_sktunes-prod.yml").read_text()
    assert "shared/tasks/sso_access_resolve.yml" in pb
    assert "shared/tasks/authentik_portal_tile.yml" in pb
    assert 'access: "{{ sso_access }}"' in pb

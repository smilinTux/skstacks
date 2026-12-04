"""skcinema's deploy rendered through REAL Ansible (render/render_playbooks.py)
with a given vault: Jellyfin pinned by tag and digest, one replica, config,
cache and backup under /var/data/skcinema-<env>/ by default, the media
libraries mounted read-only, the router built from the framework's host
expressions, and the guards that fail closed.

Native Jellyfin apps (TV, phone, desktop) sign in against the Jellyfin API
with Jellyfin accounts and cannot follow an SSO redirect. So the main router
(the API and everything else) NEVER carries forward auth once the first-run
wizard is done; WEB_SSO: true only adds a separate `-web` router for the
browser UI (`/web`) behind SSO_MIDDLEWARE. Until the wizard is done (no
system.xml saying so), the whole host sits behind SSO_MIDDLEWARE so nobody
on the internet can claim the admin account first (FIRST_RUN_ACCESS sso, the
default); FIRST_RUN_ACCESS open lifts that on purpose."""
import base64
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "render"))
import render_playbooks as rp  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")

ROLE = rp.ANSIBLE / "optional" / "skcinema"
BASE = yaml.safe_load((rp.VARS / "skcinema.example.yml").read_text())["skcinema"]
SET = yaml.safe_load((rp.VARS / "skcinema.set.yml").read_text())["skcinema"]
IMAGE = ("jellyfin/jellyfin:12.4@sha256:"
         "fea863d0cd9ec445985d9c75fc6ed64e38a1d2766cf0c250a33d553f4fc1b771")
DONE_XML = (b'<?xml version="1.0" encoding="utf-8"?>\n<ServerConfiguration>\n'
            b"  <IsStartupWizardCompleted>true</IsStartupWizardCompleted>\n</ServerConfiguration>\n")
FRESH_XML = DONE_XML.replace(b">true<", b">false<")


@pytest.fixture
def wizard(monkeypatch):
    """wizard(xml): the deploy reads this system.xml (b"" = no file yet)."""
    def set_xml(raw: bytes):
        monkeypatch.setitem(rp.FAKE_CONTENT, "skcinema_system_xml", base64.b64encode(raw).decode())
    return set_xml


def render(tmp: Path, vault, env: str = "prod") -> tuple[dict, Path]:
    work = tmp / "work"
    if not (work / "ansible").exists():
        shutil.copytree(rp.ANSIBLE, work / "ansible")
        for task_file in (work / "ansible").glob("**/tasks/*.yml"):
            if task_file.name != "select_vault_file.yml":
                rp.rewrite_task_file(task_file)
    vars_dir = tmp / "vars"
    vars_dir.mkdir(exist_ok=True)
    doc = {} if vault is None else {"skcinema": vault}
    (vars_dir / "skcinema.example.yml").write_text(yaml.safe_dump(doc))
    run_dir = work / f"skcinema-{env}-base"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    saved = rp.VARS
    rp.VARS = vars_dir
    try:
        pb = work / "ansible" / "optional" / "skcinema" / f"deploy_skcinema-{env}.yml"
        res = rp.run_one(work, "optional", "skcinema", env, pb, "base")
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
    return yaml.safe_load((out / f"var/data/config/skcinema-{env}/skcinema.yml").read_text())


def labels(svc):
    return dict(l.split("=", 1) for l in svc["deploy"]["labels"])


def routers(svc):
    """router name -> {setting: value} from the traefik labels."""
    found = {}
    for k, v in labels(svc).items():
        m = re.match(r"traefik\.http\.routers\.([^.]+)\.(.+)$", k)
        if m:
            found.setdefault(m[1], {})[m[2]] = v
    return found


def env_file(out, env="prod"):
    return dict(l.split("=", 1) for l in (out / f"var/data/config/skcinema-{env}/skcinema.env").read_text()
                .splitlines() if l and not l.startswith("#"))


@pytest.fixture(scope="module")
def fresh_out(tmp_path_factory):
    """First install: no system.xml yet (the harness's empty slurp)."""
    return ok(tmp_path_factory.mktemp("skcinema-fresh"), BASE)


@pytest.fixture(scope="module")
def done_out(tmp_path_factory):
    """The wizard is done: the steady state every later deploy renders."""
    mp = pytest.MonkeyPatch()
    mp.setitem(rp.FAKE_CONTENT, "skcinema_system_xml", base64.b64encode(DONE_XML).decode())
    try:
        return ok(tmp_path_factory.mktemp("skcinema-done"), BASE)
    finally:
        mp.undo()


@pytest.fixture(scope="module")
def set_out(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    mp.setitem(rp.FAKE_CONTENT, "skcinema_system_xml", base64.b64encode(DONE_XML).decode())
    try:
        return ok(tmp_path_factory.mktemp("skcinema-set"), BASE | SET)
    finally:
        mp.undo()


# --- happy path: defaults --------------------------------------------------

def test_default_services_image_pin_and_single_replica(done_out):
    svcs = compose(done_out)["services"]
    assert sorted(svcs) == ["backup", "jellyfin"]
    jf, backup = svcs["jellyfin"], svcs["backup"]
    assert jf["image"] == IMAGE and backup["image"] == IMAGE
    assert re.search(r":\d+\.\d+@sha256:[0-9a-f]{64}$", jf["image"])
    assert jf["deploy"]["replicas"] == 1 and jf["deploy"]["update_config"]["order"] == "stop-first"
    assert backup["deploy"]["replicas"] == 1
    for svc in (jf, backup):
        assert svc["deploy"]["restart_policy"]["condition"] == "any"
        assert "max_attempts" not in svc["deploy"]["restart_policy"]
        assert svc["deploy"]["placement"]["constraints"] == ["node.role == worker"]
    assert jf["user"] == "1000:1000"
    assert jf["networks"] == ["skcinema-prod", "cloud-public-prod"]
    assert backup["networks"] == ["skcinema-prod"]
    assert jf["healthcheck"]["test"] == ["CMD", "curl", "--noproxy", "localhost", "-fsS", "http://localhost:8096/health"]
    assert backup["healthcheck"] == {"disable": True}
    assert backup["entrypoint"] == ["/bin/sh", "/usr/local/bin/skcinema-backup"] and backup["command"] == ["loop"]


def test_default_state_lives_under_var_data_and_media_is_read_only(done_out):
    jf = compose(done_out)["services"]["jellyfin"]
    mounts = {m["target"]: m for m in jf["volumes"]}
    assert mounts["/config"]["source"] == "/var/data/skcinema-prod/config"
    assert mounts["/cache"]["source"] == "/var/data/skcinema-prod/cache"
    assert not mounts["/config"].get("read_only") and not mounts["/cache"].get("read_only")
    assert mounts["/media/movies"] == {"type": "bind", "source": "/var/data/skfetch-prod/media/movies",
                                       "target": "/media/movies", "read_only": True}
    assert mounts["/media/tv"]["source"] == "/var/data/skfetch-prod/media/tv" and mounts["/media/tv"]["read_only"]
    assert sorted(mounts) == ["/cache", "/config", "/media/movies", "/media/tv"]
    backup = compose(done_out)["services"]["backup"]
    assert backup["volumes"] == ["/var/data/skcinema-prod/config:/config:ro",
                                 "/var/data/skcinema-prod/backup:/backup",
                                 "/var/data/skcinema-prod/bin/skcinema-backup:/usr/local/bin/skcinema-backup:ro"]
    assert backup["environment"] == {"BACKUP_FREQUENCY": "86400", "BACKUP_KEEP_DAYS": "7",
                                     "BACKUP_START_DELAY": "300", "BACKUP_METADATA": "1"}


def test_steady_state_main_router_has_no_sso_and_no_error_pages(done_out):
    rs = routers(compose(done_out)["services"]["jellyfin"])
    assert sorted(rs) == ["skcinema"]
    main = rs["skcinema"]
    assert main["rule"] == "Host(`skcinema.render.example.test`)"
    assert main["middlewares"] == "default-no-error-pages@file"
    assert "authentik" not in main["middlewares"]
    lab = labels(compose(done_out)["services"]["jellyfin"])
    assert lab["traefik.http.services.skcinema.loadbalancer.server.port"] == "8096"
    assert lab["traefik.http.services.skcinema.loadbalancer.healthcheck.path"] == "/health"
    assert "traefik.http.routers.skcinema.tls.options" not in lab


def test_first_install_puts_the_whole_host_behind_sso_until_the_wizard_is_done(fresh_out):
    rs = routers(compose(fresh_out)["services"]["jellyfin"])
    assert sorted(rs) == ["skcinema"]
    assert rs["skcinema"]["middlewares"] == "default-no-error-pages@file,authentik@file"


@pytest.mark.parametrize("raw", [FRESH_XML, b"<not xml", b""], ids=["wizard-not-done", "garbage", "empty"])
def test_an_unfinished_or_unreadable_wizard_state_keeps_the_gate(tmp_path, wizard, raw):
    wizard(raw)
    rs = routers(compose(ok(tmp_path, BASE))["services"]["jellyfin"])
    assert rs["skcinema"]["middlewares"].endswith(",authentik@file")


def test_first_run_access_open_lifts_the_gate_on_purpose(tmp_path, fresh_out):
    out = ok(tmp_path, BASE | {"FIRST_RUN_ACCESS": "open"})
    rs = routers(compose(out)["services"]["jellyfin"])
    assert rs["skcinema"]["middlewares"] == "default-no-error-pages@file"


def test_web_sso_adds_a_web_only_router_and_leaves_the_api_router_alone(tmp_path, wizard):
    wizard(DONE_XML)
    out = ok(tmp_path, BASE | {"WEB_SSO": True})
    rs = routers(compose(out)["services"]["jellyfin"])
    assert sorted(rs) == ["skcinema", "skcinema-web"]
    assert rs["skcinema"]["rule"] == "Host(`skcinema.render.example.test`)"
    assert rs["skcinema"]["middlewares"] == "default-no-error-pages@file"
    assert rs["skcinema-web"]["rule"] == "Host(`skcinema.render.example.test`) && PathPrefix(`/web`)"
    assert rs["skcinema-web"]["middlewares"] == "default-no-error-pages@file,authentik@file"
    assert rs["skcinema-web"]["service"] == "skcinema"
    # the web router must win for /web: Traefik's default priority is the rule length
    assert len(rs["skcinema-web"]["rule"]) > len(rs["skcinema"]["rule"])


def test_env_publishes_the_server_url(done_out):
    assert env_file(done_out) == {
        "JELLYFIN_PublishedServerUrl": "https://skcinema.render.example.test",
        "TZ": "UTC",
    }


def test_backup_script_is_copied_verbatim(done_out):
    copied = done_out / "_copy/var/data/skcinema-prod/bin/skcinema-backup"
    assert copied.read_text() == (ROLE / "src/skcinema/skcinema-backup").read_text()


@pytest.mark.parametrize("env,host,router,subnet", [
    ("dev", "skcinema-dev.render.example.test", "skcinema-dev", "172.16.77.0/24"),
    ("staging", "skcinema-staging.render.example.test", "skcinema-staging", "172.16.76.0/24"),
])
def test_dev_and_staging_hosts_routers_and_subnets(tmp_path, wizard, env, host, router, subnet):
    wizard(DONE_XML)
    out = ok(tmp_path, BASE, env)
    jf = compose(out, env)["services"]["jellyfin"]
    rs = routers(jf)
    assert rs[router]["rule"] == f"Host(`{host}`)"
    assert rs[router]["middlewares"] == "default-no-error-pages@file"
    assert labels(jf)[f"traefik.http.services.{router}.loadbalancer.server.port"] == "8096"
    assert {m["target"]: m["source"] for m in jf["volumes"]}["/config"] == f"/var/data/skcinema-{env}/config"
    assert env_file(out, env)["JELLYFIN_PublishedServerUrl"] == f"https://{host}"
    assert subnet in (ROLE / f"deploy_skcinema-{env}.yml").read_text()


def test_prod_subnet():
    assert "'skcinema-prod', 'subnet': '172.16.75.0/24'" in (ROLE / "deploy_skcinema-prod.yml").read_text()


# --- every knob set --------------------------------------------------------

def test_set_pass_routers(set_out):
    rs = routers(compose(set_out)["services"]["jellyfin"])
    assert rs["skcinema"]["rule"] == "Host(`cinema.example.test`)"
    assert rs["skcinema"]["middlewares"] == "crowdsec-bouncer@file,default-no-error-pages@file"
    assert rs["skcinema-web"]["middlewares"] == "crowdsec-bouncer@file,default-no-error-pages@file,authentik@file"
    assert not any(k.endswith("tls.options") for r in rs.values() for k in r)


def test_set_pass_pins_to_the_data_node_with_local_config_and_cache(set_out):
    svcs = compose(set_out)["services"]
    want = ["node.role == worker", "node.labels.skcinema == true", "node.hostname == render-node-1"]
    jf, backup = svcs["jellyfin"], svcs["backup"]
    assert jf["deploy"]["placement"]["constraints"] == want
    assert backup["deploy"]["placement"]["constraints"] == want
    mounts = {m["target"]: m for m in jf["volumes"]}
    assert mounts["/config"]["source"] == "/var/lib/skcinema-render/config"
    assert mounts["/cache"]["source"] == "/var/lib/skcinema-render/cache"
    assert mounts["/media/debrid"] == {"type": "bind", "source": "/var/data/skstream-prod/zurg/mnt",
                                       "target": "/media/debrid", "read_only": True,
                                       "bind": {"propagation": "rslave"}}
    assert mounts["/media/home-videos"]["source"] == "/srv/media/home-videos"
    assert jf["image"] == SET["IMAGE"] and backup["image"] == SET["IMAGE"]
    assert jf["user"] == "1001:1001"
    assert jf["deploy"]["resources"]["limits"] == {"cpus": "2.00", "memory": "2G"}
    assert jf["deploy"]["resources"]["reservations"] == {"memory": "256M"}
    assert (jf["healthcheck"]["interval"], jf["healthcheck"]["retries"], jf["healthcheck"]["start_period"]) == \
        ("15s", 5, "120s")
    assert backup["environment"] == {"BACKUP_FREQUENCY": "43200", "BACKUP_KEEP_DAYS": "14",
                                     "BACKUP_START_DELAY": "10", "BACKUP_METADATA": "0"}
    assert backup["volumes"][0] == "/var/lib/skcinema-render/config:/config:ro"


def test_set_pass_env(set_out):
    env = env_file(set_out)
    assert env == {"JELLYFIN_PublishedServerUrl": "https://cinema.example.test", "TZ": "Europe/Zurich",
                   "JELLYFIN_FFMPEG__probesize": "50000000"}


# --- knob off ---------------------------------------------------------------

def test_backup_disabled_removes_the_sidecar_only(tmp_path, wizard):
    wizard(DONE_XML)
    svcs = compose(ok(tmp_path, BASE | {"BACKUP_ENABLED": False}))["services"]
    assert sorted(svcs) == ["jellyfin"]


def test_empty_knobs_render_like_unset(tmp_path, wizard, done_out):
    wizard(DONE_XML)
    empty = {k: "" for k in ("HOSTNAME", "IMAGE", "CONFIG_PATH", "CACHE_PATH", "BACKUP_PATH", "DATA_NODE",
                             "TRAEFIK_MIDDLEWARES", "SSO_MIDDLEWARE", "TLS_OPTIONS", "RUN_AS",
                             "FIRST_RUN_ACCESS", "PUBLISHED_SERVER_URL")}
    out = ok(tmp_path, BASE | empty)
    for rel in ("var/data/config/skcinema-prod/skcinema.yml", "var/data/config/skcinema-prod/skcinema.env"):
        assert (out / rel).read_text() == (done_out / rel).read_text(), rel


# --- failures ---------------------------------------------------------------

@pytest.mark.parametrize("vault", [
    None,
    {k: v for k, v in BASE.items() if k != "MEDIA_LIBRARIES"},
    BASE | {"MEDIA_LIBRARIES": []},
], ids=["no-block", "missing", "empty"])
def test_missing_media_libraries_fail_loudly(tmp_path, vault):
    log = fails(tmp_path, vault)
    assert "skcinema.MEDIA_LIBRARIES is required" in log


@pytest.mark.parametrize("lib", [
    {"name": "movies"},                                              # no source
    {"name": "movies", "source": "relative/path"},                   # not absolute
    {"name": "movies", "source": "/srv/has space"},                  # space
    {"name": "movies", "source": "/srv/a:b"},                        # colon
    {"name": "../escape", "source": "/srv/media"},                   # bad name
    {"name": "movies", "source": "/srv/media", "propagation": "shared"},  # write-back propagation
    "/srv/media",                                                    # not a mapping
], ids=["no-source", "relative", "space", "colon", "bad-name", "propagation", "string"])
def test_malformed_media_library_fails(tmp_path, lib):
    log = fails(tmp_path, BASE | {"MEDIA_LIBRARIES": [lib]})
    assert "MEDIA_LIBRARIES" in log


def test_duplicate_library_names_fail(tmp_path):
    libs = [{"name": "movies", "source": "/srv/a"}, {"name": "movies", "source": "/srv/b"}]
    log = fails(tmp_path, BASE | {"MEDIA_LIBRARIES": libs})
    assert "unique" in log


def test_unpinned_image_fails(tmp_path):
    log = fails(tmp_path, BASE | {"IMAGE": "jellyfin/jellyfin:latest"})
    assert "must be pinned by digest" in log


@pytest.mark.parametrize("chain", ["default-no-error-pages@file,authentik@file", "authentik-other@file"])
def test_forward_auth_in_the_main_chain_is_refused(tmp_path, chain):
    # it would lock every native Jellyfin app out of the API
    log = fails(tmp_path, BASE | {"TRAEFIK_MIDDLEWARES": chain, "SSO_MIDDLEWARE": "authentik-other@file"})
    assert "TRAEFIK_MIDDLEWARES" in log and "native" in log


def test_web_sso_without_an_sso_middleware_fails(tmp_path):
    log = fails(tmp_path, BASE | {"WEB_SSO": True, "SSO_MIDDLEWARE": "none"})
    assert "WEB_SSO" in log


def test_first_run_gate_without_an_sso_middleware_fails_on_a_fresh_install(tmp_path):
    log = fails(tmp_path, BASE | {"SSO_MIDDLEWARE": "none"})
    assert "FIRST_RUN_ACCESS" in log


def test_no_sso_middleware_is_fine_once_the_wizard_is_done(tmp_path, wizard):
    wizard(DONE_XML)
    rs = routers(compose(ok(tmp_path, BASE | {"SSO_MIDDLEWARE": "none"}))["services"]["jellyfin"])
    assert rs["skcinema"]["middlewares"] == "default-no-error-pages@file"


@pytest.mark.parametrize("knob,value", [("FIRST_RUN_ACCESS", "public"), ("RUN_AS", "jellyfin"),
                                        ("RUN_AS", "0:0")])
def test_unknown_values_fail(tmp_path, knob, value):
    log = fails(tmp_path, BASE | {knob: value})
    assert knob in log


@pytest.mark.parametrize("knob", ["CONFIG_PATH", "CACHE_PATH", "BACKUP_PATH"])
def test_local_path_without_data_node_fails(tmp_path, knob):
    log = fails(tmp_path, BASE | {knob: "/srv/skcinema/x"})
    assert "DATA_NODE is empty" in log


def test_system_xml_read_is_on_the_data_host():
    pb = (ROLE / "deploy_skcinema-prod.yml").read_text()
    block = pb.split("Read whether the Jellyfin first-run wizard is done")[1].split("- name:")[0]
    assert "failed_when: false" in block and "delegate_to:" in block and "/config/system.xml" in block


# --- static ------------------------------------------------------------------

def test_playbook_default_image_equals_the_compose_literal():
    template = (ROLE / "src/config/skcinema/skcinema.yml.j2").read_text()
    assert template.count(f"default('{IMAGE}', true)") == 2
    for env in ("dev", "staging", "prod"):
        pb = (ROLE / f"deploy_skcinema-{env}.yml").read_text()
        assert re.search(r'skc_default_image: "([^"]+)"', pb).group(1) == IMAGE, env


def test_env_playbooks_differ_only_in_env_and_subnets():
    def norm(text):
        text = re.sub(r"(?<![A-Za-z])(dev|staging|prod)(?![A-Za-z])", "ENV", text)
        return re.sub(r"\d+\.\d+\.\d+\.\d+/\d+", "CIDR", text)
    prod = norm((ROLE / "deploy_skcinema-prod.yml").read_text())
    for env in ("dev", "staging"):
        assert norm((ROLE / f"deploy_skcinema-{env}.yml").read_text()) == prod, env


def test_no_gpu_device_or_privileged_mode(set_out):
    # swarm services cannot take devices; the role must not pretend otherwise
    for name, svc in compose(set_out)["services"].items():
        for key in ("devices", "privileged", "cap_add", "device_cgroup_rules"):
            assert key not in svc, (name, key)
        assert "generic_resources" not in svc["deploy"]["resources"].get("reservations", {}), name
        assert not any("/dev/" in str(v) for v in svc.get("volumes", [])), name

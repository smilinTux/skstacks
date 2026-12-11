"""skbom on Dependency-Track 5.x (skbom.DTRACK_MAJOR: 5), rendered through REAL
Ansible with the same harness as test_skbom_render.py.

4.x security support ended 2026-12-09. 5.x is not an image swap: the v4
migrator loads a NEW database from the stopped v4 one (MIGRATING-TO-V5.md), the
config names change from ALPINE_* to DT_*, and health moves to port 9000. The
guards keep a 5.x image off the v4 database and refuse 5 until the operator says
the v5 database is migrated (or a fresh install).
"""
import pytest

from test_skbom_render import BASE, compose, envfile, fails, labels, ok

A5 = "dependencytrack/apiserver:5.2.3@sha256:d676e488cd25b4d4fc20c0354521ae0a647778da2c8bb81482b8959c32474535"
F5 = "dependencytrack/frontend:5.2.3@sha256:14520c3742eecb1cb20d76824468264db56c40ead217445ac57a558c68b2d2a3"
V5 = {"DTRACK_MAJOR": 5, "V5_DATABASE": "migrated"}
OIDC = {"OIDC_ENABLED": True, "OIDC_ISSUER": "https://sso.render.example.test/application/o/skbom/",
        "OIDC_CLIENT_ID": "skbom-render-client"}


@pytest.fixture(scope="module")
def v5_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("skbom-v5"), BASE | V5)


def test_v5_images_and_health(v5_out):
    svcs = compose(v5_out)["services"]
    assert svcs["apiserver"]["image"] == A5
    assert svcs["frontend"]["image"] == F5
    check = svcs["apiserver"]["healthcheck"]["test"][1]
    assert "127.0.0.1:9000/health" in check and "8080" not in check
    lb = labels(svcs["apiserver"])
    assert lb["traefik.http.services.skbom-api.loadbalancer.healthcheck.port"] == "9000"
    assert lb["traefik.http.services.skbom-api.loadbalancer.healthcheck.path"] == "/health/ready"
    # The router still targets the API port only; 9000 (metrics) is never routed.
    assert lb["traefik.http.services.skbom-api.loadbalancer.server.port"] == "8080"
    assert svcs["apiserver"]["volumes"] == ["/var/data/skbom-prod/apiserver-data:/data"]


def test_v5_env_uses_dt_names_and_its_own_database(v5_out):
    e = envfile(v5_out)
    assert e["DT_DATASOURCE_URL"] == "jdbc:postgresql://postgres:5432/dtrack5"
    assert e["DT_DATASOURCE_USERNAME"] == "dtrack"
    assert e["DT_DATASOURCE_PASSWORD"] == BASE["DB_PASSWORD"]
    assert e["DT_METRICS_ENABLED"] == "true"
    assert not [k for k in e if k.startswith("ALPINE_")]
    assert "TZ" not in e  # v5 must stay on the image's UTC
    # A migrated install keeps the v4 database as Postgres's initdb database.
    assert envfile(v5_out, "postgres.env")["POSTGRES_DB"] == "dtrack"


def test_v4_default_is_unchanged(tmp_path):
    e = envfile(ok(tmp_path, BASE))
    assert e["ALPINE_DATABASE_URL"] == "jdbc:postgresql://postgres:5432/dtrack"
    assert not [k for k in e if k.startswith("DT_")]


def test_v5_oidc_keeps_the_v4_username_claim(tmp_path):
    out = ok(tmp_path, BASE | V5 | OIDC)
    e = envfile(out)
    assert e["DT_OIDC_ENABLED"] == "true"
    assert e["DT_OIDC_ISSUER"] == OIDC["OIDC_ISSUER"]
    assert e["DT_OIDC_CLIENT_ID"] == OIDC["OIDC_CLIENT_ID"]
    assert e["DT_OIDC_USERNAME_CLAIM"] == "preferred_username"
    f = envfile(out, "frontend.env")
    assert f["OIDC_ISSUER"] == OIDC["OIDC_ISSUER"] and f["OIDC_CLIENT_ID"] == OIDC["OIDC_CLIENT_ID"]


def test_v5_fresh_install_creates_its_database(tmp_path):
    out = ok(tmp_path, BASE | {"DTRACK_MAJOR": 5, "V5_DATABASE": "fresh", "DB_NAME_V5": "dtrack_v5"})
    assert envfile(out, "postgres.env")["POSTGRES_DB"] == "dtrack_v5"
    assert envfile(out)["DT_DATASOURCE_URL"].endswith("/dtrack_v5")


@pytest.mark.parametrize("vault", [
    {"DTRACK_MAJOR": 5},                                            # migration not confirmed
    {"DTRACK_MAJOR": 5, "V5_DATABASE": "yes"},                      # not migrated/fresh
    {"DTRACK_MAJOR": 6, "V5_DATABASE": "migrated"},                 # unknown major
    V5 | {"DB_NAME_V5": "dtrack"},                                  # v5 on the v4 database
    V5 | {"APISERVER_IMAGE": "dependencytrack/apiserver:4.14.8@sha256:" + "0" * 64},
    {"APISERVER_IMAGE": "dependencytrack/apiserver:5.2.3@sha256:" + "0" * 64},  # 5.x image, major 4
    V5 | {"EXTRA_ENV": {"ALPINE_OIDC_ENABLED": "true"}},            # v4 names v5 ignores
], ids=["unconfirmed", "bad-state", "major-6", "v4-database", "v4-image", "v5-image-on-v4", "alpine-extra-env"])
def test_v5_guards_refuse(tmp_path, vault):
    log = fails(tmp_path, BASE | vault)
    assert "DTRACK_MAJOR" in log


def test_v5_skips_the_v4_osv_automation():
    import yaml
    from test_skbom_render import ROLE
    for env in ("dev", "staging", "prod"):
        plays = yaml.safe_load((ROLE / f"deploy_skbom-{env}.yml").read_text())
        osv = [t for p in plays if isinstance(p, dict) for t in (p.get("tasks") or [])
               if "osv_source.yml" in str(t.get("include_tasks"))]
        assert len(osv) == 1 and "skb_major == '4'" in osv[0]["when"], env

"""skpods internal TLS (opt-in): Postgres server TLS with a verified client, and the S3 side.

Rendered through REAL Ansible (render/render_playbooks.py). Off (the default)
the rendered files are exactly what they were before the knobs existed. On
(skpods.DB_TLS), Postgres serves TLS 1.3 from swarm secrets, Nextcloud, cron
and the dump sidecar verify it (libpq sslmode verify-full), and `ssl_groups`
with the hybrid group is only passed to a Postgres major that has it (18+):
Postgres 17 takes a single curve, so TLS there stays classical. Bad input
fails the play before anything is rendered or deployed.
"""
import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "render"))
import render_playbooks as rp  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")

ROLE = rp.ANSIBLE / "optional" / "skpods"
BASE = yaml.safe_load((rp.VARS / "skpods.example.yml").read_text())["skpods"]
PG18 = "postgres:18.7-alpine@sha256:" + "0" * 64
PEM = "-----BEGIN CERTIFICATE-----\nEXAMPLE-{}\n-----END CERTIFICATE-----"
KEY = "-----BEGIN PRIVATE KEY-----\nEXAMPLE-NOT-A-KEY\n-----END PRIVATE KEY-----"  # gitleaks:allow (fake PEM, structure only)
TLS = {"DB_TLS": True, "DB_TLS_CA_CERT": PEM.format("CA"), "DB_TLS_SERVER_CERT": PEM.format("SRV"),
       "DB_TLS_SERVER_KEY": KEY}


def render(tmp: Path, vault: dict, env: str = "prod") -> tuple[dict, Path]:
    work = tmp / "work"
    if not (work / "ansible").exists():
        shutil.copytree(rp.ANSIBLE, work / "ansible")
        for task_file in (work / "ansible").glob("**/tasks/*.yml"):
            if task_file.name != "select_vault_file.yml":
                rp.rewrite_task_file(task_file)
    vars_dir = tmp / "vars"
    vars_dir.mkdir(exist_ok=True)
    (vars_dir / "skpods.example.yml").write_text(yaml.safe_dump({"skpods": vault}))
    for companion in rp.VARS.glob("skpods.with.*.yml"):
        shutil.copy(companion, vars_dir / companion.name)
    run_dir = work / f"skpods-{env}-base"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    saved = rp.VARS
    rp.VARS = vars_dir
    try:
        pb = work / "ansible" / "optional" / "skpods" / f"deploy_skpods-{env}.yml"
        res = rp.run_one(work, "optional", "skpods", env, pb, "base")
    finally:
        rp.VARS = saved
    log = run_dir / "ansible.log"
    res["log"] = log.read_text() if log.exists() else ""
    return res, run_dir / "out"


def ok(tmp, vault, env="prod"):
    res, out = render(tmp, vault, env)
    assert res["status"] == "PASS", (res["findings"], res["log"][-3000:])
    return out


def fails(tmp, vault, env="prod"):
    res, _ = render(tmp, vault, env)
    assert res["status"] == "FAIL", "the deploy rendered although it must refuse this vault"
    return res["log"]


def ok(tmp, vault, env="prod"):
    res, out = render(tmp, vault, env)
    assert res["status"] == "PASS", (res["findings"], res["log"][-3000:])
    return out


def fails(tmp, vault, env="prod"):
    res, _ = render(tmp, vault, env)
    assert res["status"] == "FAIL", "the deploy rendered although it must refuse this vault"
    return res["log"]


def cfg(out, name, env="prod"):
    return (out / f"var/data/config/skpods-{env}/{name}").read_text()


def compose(out, env="prod"):
    return yaml.safe_load(cfg(out, "skpods.yml", env))


def secret_names(svc):
    return {s["target"]: s["source"] for s in svc.get("secrets", [])}


@pytest.fixture(scope="module")
def base_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("base"), BASE)


@pytest.fixture(scope="module")
def pg18_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("pg18"), BASE | TLS | {"POSTGRES_IMAGE": PG18})


def test_off_by_default_renders_no_tls(base_out):
    text = cfg(base_out, "skpods.yml") + cfg(base_out, "nextcloud.env")
    for needle in ("secrets", "ssl=", "ssl_", "PGSSL", "/run/secrets", "command: [", "- postgres"):
        assert needle not in text, needle
    assert "command" not in compose(base_out)["services"]["postgres"]
    assert not (base_out / "_copy/var/data/config/skpods-prod/tls").exists()


def test_explicit_false_is_identical_to_unset(tmp_path, base_out):
    out = ok(tmp_path, BASE | {"DB_TLS": False})
    for name in ("skpods.yml", "nextcloud.env", "postgres.env"):
        assert cfg(out, name) == cfg(base_out, name), name


def test_on_postgres18_serves_tls13_with_the_hybrid_group_first(pg18_out):
    pg = compose(pg18_out)["services"]["postgres"]
    cmd = pg["command"]
    assert cmd[0] == "postgres"
    flags = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-c"]
    assert "ssl=on" in flags
    assert "ssl_min_protocol_version=TLSv1.3" in flags
    assert "ssl_cert_file=/run/secrets/db-server.crt" in flags
    assert "ssl_key_file=/run/secrets/db-server.key" in flags
    assert "ssl_groups=X25519MLKEM768:X25519:prime256v1" in flags


def test_on_server_key_is_a_secret_owned_by_postgres_mode_0400(pg18_out):
    pg = compose(pg18_out)["services"]["postgres"]
    key = next(s for s in pg["secrets"] if s["target"] == "db-server.key")
    assert (key["uid"], key["gid"], key["mode"]) == ("70", "70", 0o400)
    assert "db-ca.crt" not in secret_names(pg)


def test_on_clients_verify_the_server_certificate(pg18_out):
    c = compose(pg18_out)["services"]
    env = cfg(pg18_out, "nextcloud.env").splitlines()
    assert "PGSSLMODE=verify-full" in env
    assert "PGSSLROOTCERT=/run/secrets/db-ca.crt" in env
    assert "PGSSLMINPROTOCOLVERSION=TLSv1.3" in env
    assert "PGSSLMODE=verify-full" in c["pgdump"]["environment"]
    # libpq must not look for a client certificate: under `su -p www-data` HOME is /root
    # and the EACCES on /root/.postgresql/postgresql.crt is fatal (found on pods-dev).
    assert "PGSSLCERTMODE=disable" in env
    assert "PGSSLCERTMODE=disable" in c["pgdump"]["environment"]
    for svc in ("nextcloud", "cron", "pgdump"):
        assert "db-ca.crt" in secret_names(c[svc]), svc


def test_on_declares_the_secrets_from_root_only_files(pg18_out):
    sec = compose(pg18_out)["secrets"]
    assert sorted(v["file"] for v in sec.values()) == [
        "/var/data/config/skpods-prod/tls/db-ca.crt",
        "/var/data/config/skpods-prod/tls/db-server.crt",
        "/var/data/config/skpods-prod/tls/db-server.key"]
    ca = (pg18_out / "_copy/var/data/config/skpods-prod/tls/db-ca.crt").read_text()
    assert ca == "-----BEGIN CERTIFICATE-----\nEXAMPLE-CA\n-----END CERTIFICATE-----\n"


def test_on_postgres17_keeps_tls_but_sets_no_group_list(tmp_path):
    # Postgres 17 has ssl_ecdh_curve (one curve) and no ssl_groups: a group
    # list would stop the server from starting. The default is 18 since the
    # Postgres 18 move, so an instance that stays on 17 pins it.
    pg17 = "postgres:17.7-alpine@sha256:bb377b7239d2774ac8cc76f481596ce96c5a6b5e9d141f6d0a0ee371a6e7c0f2"
    out = ok(tmp_path, BASE | TLS | {"POSTGRES_IMAGE": pg17})
    cmd = compose(out)["services"]["postgres"]["command"]
    assert "ssl=on" in cmd and "ssl_min_protocol_version=TLSv1.3" in cmd
    assert not [a for a in cmd if "ssl_groups" in a or "ssl_ecdh" in a]


def test_custom_groups_are_passed_on_postgres18(tmp_path):
    out = ok(tmp_path, BASE | TLS | {"POSTGRES_IMAGE": PG18, "DB_TLS_GROUPS": "X25519MLKEM768"})
    assert "ssl_groups=X25519MLKEM768" in compose(out)["services"]["postgres"]["command"]


def test_secret_names_follow_the_content(tmp_path, pg18_out):
    other = ok(tmp_path, BASE | TLS | {"POSTGRES_IMAGE": PG18, "DB_TLS_SERVER_CERT": PEM.format("ROTATED")})
    a = secret_names(compose(pg18_out)["services"]["postgres"])
    b = secret_names(compose(other)["services"]["postgres"])
    assert a["db-server.crt"] != b["db-server.crt"]
    assert a["db-server.key"] == b["db-server.key"]


@pytest.mark.parametrize("env", ["dev", "staging"])
def test_other_envs_render(tmp_path, env):
    out = ok(tmp_path, BASE | TLS | {"POSTGRES_IMAGE": PG18}, env)
    assert "ssl=on" in compose(out, env)["services"]["postgres"]["command"]


@pytest.mark.parametrize("drop", ["DB_TLS_CA_CERT", "DB_TLS_SERVER_CERT", "DB_TLS_SERVER_KEY"])
def test_missing_material_fails(tmp_path, drop):
    vault = {k: v for k, v in (BASE | TLS).items() if k != drop}
    assert "DB_TLS needs" in fails(tmp_path, vault)


def test_key_in_the_certificate_slot_fails(tmp_path):
    fails(tmp_path, BASE | TLS | {"DB_TLS_SERVER_CERT": "not a pem"})


@pytest.mark.parametrize("groups", ["X25519MLKEM768;X25519", "a b", "X25519:", "x\ny"])
def test_bad_groups_fail(tmp_path, groups):
    fails(tmp_path, BASE | TLS | {"POSTGRES_IMAGE": PG18, "DB_TLS_GROUPS": groups})


def test_untagged_postgres_image_fails_closed(tmp_path):
    fails(tmp_path, BASE | TLS | {"POSTGRES_IMAGE": "postgres@sha256:" + "0" * 64})


def test_s3_network_joins_nextcloud_and_cron_only(tmp_path):
    out = ok(tmp_path, BASE | {"S3_NETWORK": "skstor-prod"})
    c = compose(out)
    assert c["networks"]["skstor-prod"] == {"external": True}
    assert "skstor-prod" in c["services"]["nextcloud"]["networks"]
    assert "skstor-prod" in c["services"]["cron"]["networks"]
    for svc in ("postgres", "redis", "pgdump"):
        assert "skstor-prod" not in c["services"][svc]["networks"], svc


def test_s3_network_unset_adds_nothing(base_out):
    assert "skstor" not in cfg(base_out, "skpods.yml")


def test_s3_ca_is_imported_into_the_nextcloud_store(tmp_path):
    res, out = render(tmp_path, BASE | {"S3_TLS_CA_CERT": PEM.format("S3CA")})
    assert res["status"] == "PASS", res["findings"]
    bodies = [p.read_text() for p in out.rglob("*") if p.is_file() and "security:certificates:import" in p.read_text(errors="ignore")]
    assert bodies and "skpods-s3-ca-" in bodies[0]


def test_s3_ca_unset_imports_nothing(base_out):
    assert not [p for p in base_out.rglob("*") if p.is_file() and "security:certificates:import" in p.read_text(errors="ignore")]


@pytest.mark.parametrize("vault", [{"S3_NETWORK": "bad name"}, {"S3_NETWORK": "-x"}, {"S3_TLS_CA_CERT": "no pem"}])
def test_bad_s3_values_fail(tmp_path, vault):
    fails(tmp_path, BASE | vault)

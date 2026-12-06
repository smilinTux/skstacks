"""skstor.S3_TLS (opt-in): a TLS 1.3 front for the Garage S3 API.

Garage's S3 endpoint has no TLS, so S3_TLS adds a pinned Caddy sidecar on the
skstor overlay, pinned to Garage's node (META_NODE) so the plain hop stays on
one host. Rendered through REAL Ansible. Off (the default) nothing is added and
the files are what they were. Bad input fails the play first.
"""
import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "render"))
import render_playbooks as rp  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")

ROLE = rp.ANSIBLE / "optional" / "skstor"
BASE = yaml.safe_load((rp.VARS / "skstor.example.yml").read_text())["skstor"]
TLS = {"S3_TLS": True, "META_NODE": "node-a",
       "S3_TLS_CERT": "-----BEGIN CERTIFICATE-----\nEXAMPLE-S3\n-----END CERTIFICATE-----",
       "S3_TLS_KEY": "-----BEGIN PRIVATE KEY-----\nEXAMPLE-NOT-A-KEY\n-----END PRIVATE KEY-----"}  # gitleaks:allow (fake PEM, structure only)


def render(tmp: Path, vault: dict, env: str = "prod") -> tuple[dict, Path]:
    work = tmp / "work"
    if not (work / "ansible").exists():
        shutil.copytree(rp.ANSIBLE, work / "ansible")
        for task_file in (work / "ansible").glob("**/tasks/*.yml"):
            if task_file.name != "select_vault_file.yml":
                rp.rewrite_task_file(task_file)
    vars_dir = tmp / "vars"
    vars_dir.mkdir(exist_ok=True)
    (vars_dir / "skstor.example.yml").write_text(yaml.safe_dump({"skstor": vault}))
    for companion in rp.VARS.glob("skstor.with.*.yml"):
        shutil.copy(companion, vars_dir / companion.name)
    run_dir = work / f"skstor-{env}-base"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    saved = rp.VARS
    rp.VARS = vars_dir
    try:
        pb = work / "ansible" / "optional" / "skstor" / f"deploy_skstor-{env}.yml"
        res = rp.run_one(work, "optional", "skstor", env, pb, "base")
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


def cfg(out, name, env="prod"):
    return (out / f"var/data/config/skstor-{env}/{name}").read_text()


@pytest.fixture(scope="module")
def base_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("base"), BASE)


@pytest.fixture(scope="module")
def tls_out(tmp_path_factory):
    return ok(tmp_path_factory.mktemp("tls"), BASE | TLS)


def test_off_by_default_adds_nothing(base_out):
    doc = yaml.safe_load(cfg(base_out, "skstor.yml"))
    assert list(doc["services"]) == ["garage"]
    assert "secrets" not in doc
    assert not (base_out / "var/data/config/skstor-prod/s3-tls.Caddyfile").exists()
    assert not (base_out / "_copy/var/data/config/skstor-prod/tls").exists()


def test_explicit_false_is_identical_to_unset(tmp_path, base_out):
    out = ok(tmp_path, BASE | {"S3_TLS": False})
    assert cfg(out, "skstor.yml") == cfg(base_out, "skstor.yml")


def test_on_adds_a_sidecar_pinned_to_the_garage_node(tls_out):
    svc = yaml.safe_load(cfg(tls_out, "skstor.yml"))["services"]
    assert svc["s3tls"]["deploy"]["placement"]["constraints"] == ["node.hostname == node-a"]
    assert svc["garage"]["deploy"]["placement"]["constraints"] == ["node.hostname == node-a"]
    assert "@sha256:" in svc["s3tls"]["image"]
    assert "ports" not in svc["s3tls"]
    assert not [l for l in svc["s3tls"]["deploy"].get("labels", []) if "traefik" in l]
    assert svc["s3tls"]["networks"] == {"skstor-prod": {"aliases": ["skstor-prod-s3-tls"]}}


def test_on_key_and_cert_are_secrets_from_root_only_files(tls_out):
    doc = yaml.safe_load(cfg(tls_out, "skstor.yml"))
    files = sorted(v["file"] for v in doc["secrets"].values())
    assert files == ["/var/data/config/skstor-prod/tls/s3-tls.crt", "/var/data/config/skstor-prod/tls/s3-tls.key"]
    key = next(s for s in doc["services"]["s3tls"]["secrets"] if s["target"] == "s3-tls.key")
    assert key["mode"] == 0o400
    assert (tls_out / "_copy/var/data/config/skstor-prod/tls/s3-tls.key").read_text().endswith("PRIVATE KEY-----\n")


def test_caddyfile_is_tls13_only_and_forwards_to_garage_unchanged(tls_out):
    text = cfg(tls_out, "s3-tls.Caddyfile")
    assert ":3943 {" in text
    assert "protocols tls1.3" in text
    assert "reverse_proxy skstor-prod-garage:3900" in text
    assert "auto_https off" in text and "admin off" in text
    assert "curves" not in text and "header_up" not in text


def test_custom_port(tmp_path):
    out = ok(tmp_path, BASE | TLS | {"S3_TLS_PORT": 4443})
    assert ":4443 {" in cfg(out, "s3-tls.Caddyfile")
    assert "4443" in yaml.safe_load(cfg(out, "skstor.yml"))["services"]["s3tls"]["healthcheck"]["test"][1]


@pytest.mark.parametrize("env", ["dev", "staging"])
def test_other_envs(tmp_path, env):
    out = ok(tmp_path, BASE | TLS, env)
    assert "skstor-%s-garage:3900" % env in cfg(out, "s3-tls.Caddyfile", env)


def test_without_meta_node_fails_closed(tmp_path):
    log = fails(tmp_path, {k: v for k, v in (BASE | TLS).items() if k != "META_NODE"})
    assert "S3_TLS needs skstor.META_NODE" in log


@pytest.mark.parametrize("drop", ["S3_TLS_CERT", "S3_TLS_KEY"])
def test_missing_material_fails(tmp_path, drop):
    fails(tmp_path, {k: v for k, v in (BASE | TLS).items() if k != drop})


@pytest.mark.parametrize("port", ["3900", "3901", "abc", "7", "99999999"])
def test_bad_port_fails(tmp_path, port):
    fails(tmp_path, BASE | TLS | {"S3_TLS_PORT": port})

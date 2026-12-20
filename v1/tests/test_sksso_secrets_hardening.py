"""sksso.SENSITIVE_STORE (opt-in) and sksso.BOOTSTRAP_RETIRED: secrets out of the service specs.

Rendered through REAL Ansible (the render gate's harness), because the secret names carry a hash
computed in the playbook.

* default (`env`, or unset): byte-identical to the render before this change. The golden digests in
  fixtures/sksso_secrets/golden_default_render.json were taken from main (the commit named in the
  file) BEFORE the template and playbook edits, not from this branch's output.
* `swarm`: the five values (postgres password, Authentik secret key, bootstrap password and token,
  and the backup sidecar's PGPASSWORD) are not literal in any `environment` or `env_file` of
  postgres, redis, the backup sidecar, or (except the bootstrap pair, which Authentik cannot read
  from a file) server and worker. Each service mounts only the secrets it uses; redis none.
* `BOOTSTRAP_RETIRED: true`: the bootstrap variables are in no service spec, in either mode.
"""
import hashlib
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "render"))
import render_playbooks as rp  # noqa: E402
import role_render_support as rs  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")

GOLDEN = json.loads((Path(__file__).parent / "fixtures/sksso_secrets/golden_default_render.json").read_text())
BASE = yaml.safe_load((rp.VARS / "sksso.example.yml").read_text())["sksso"]
SET = yaml.safe_load((rp.VARS / "sksso.set.yml").read_text())["sksso"]
# Knobs added to sksso.set.yml after the golden baseline render a label of their own
# (test_skfenceha_proxy_and_backend_tls.py covers it); the golden compares main's set.
SET.pop("SERVER_BACKEND_TRANSPORT", None)
BOOT = {"AUTHENTIK_BOOTSTRAP_EMAIL": "admin@example.test",
        "AUTHENTIK_BOOTSTRAP_PASSWORD": "example-bootstrap-password-not-a-secret",
        "AUTHENTIK_BOOTSTRAP_TOKEN": "example-bootstrap-token-not-a-secret"}
RICH = rp.deep_merge(rp.deep_merge(BASE, SET), {"extra_env": {"AUTHENTIK_EXAMPLE_FLAG": "true", **BOOT}})
STARTER = rp.deep_merge(BASE, {
    "CLOUDFLARED": True, "placement_use_worker_constraint": False, "IMAGE": "registry.example.test/authentik:0.0.0",
    "router_middlewares": ["default@file"], "api_token": "example-api-token-not-a-secret-0123456789",
    "extra_env": dict(BOOT)})
# the swarm-mode subject: email, the bootstrap trio, an OIDC client secret read with !Env, an API token
SWARM = rp.deep_merge(BASE, {
    "email_host": "smtp.example.test", "email_username": "authentik@example.test",
    "email_password": "example-email-password-not-a-secret", "email_from": "authentik@example.test",
    "api_token": "example-api-token-not-a-secret-0123456789",
    "SKFLOW_OIDC_CLIENT_SECRET": "example-skflow-oidc-secret-not-a-secret-0123456789",
    "extra_env": {"AUTHENTIK_EXAMPLE_FLAG": "true", **BOOT},
    "SENSITIVE_STORE": "swarm"})
CASES = {"base-prod": (BASE, "prod"), "base-staging": (BASE, "staging"), "base-dev": (BASE, "dev"),
         "rich-prod": (RICH, "prod"), "rich-dev": (RICH, "dev"), "starter-prod": (STARTER, "prod")}
CFG = "var/data/config/sksso-{env}"
LITERALS = {"pg": BASE["postgres_password"], "key": BASE["authentik_secret_key"],
            "email": SWARM["email_password"], "boot_pw": BOOT["AUTHENTIK_BOOTSTRAP_PASSWORD"],
            "boot_tok": BOOT["AUTHENTIK_BOOTSTRAP_TOKEN"]}


def render(vault: dict, env: str = "prod") -> Path:
    """Render sksso for `env` with `vault` through real Ansible; the README contract findings are not
    this test's business (they only list undocumented optional keys of the merged vaults)."""
    tmp = Path(tempfile.mkdtemp(prefix="sksso-sec-"))
    res, out = rs.render(tmp, "sksso", vault, env)
    assert "failed=0" in res["log"], res["log"][-3000:]
    assert all(f.startswith("README.md:") for f in res["findings"]), res["findings"]
    return out


def tree(out: Path) -> dict[str, str]:
    return {str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(out.rglob("*")) if p.is_file() and p.name != "_render_files.json"}


def summary(files: dict[str, str]) -> dict:
    """What the golden file stores (a short combined digest: a bare list of 64-hex values reads as keys to scanners)."""
    lines = "".join(f"{k}\t{v}\n" for k, v in sorted(files.items()))
    return {"files": len(files), "combined": hashlib.sha256(lines.encode()).hexdigest()[:24]}


def compose(out: Path, env: str = "prod") -> dict:
    return yaml.safe_load((out / CFG.format(env=env) / "sksso.yml").read_text())


def envfile(out: Path, name: str, env: str = "prod") -> dict[str, str]:
    p = out / CFG.format(env=env) / name
    return dict(line.split("=", 1) for line in p.read_text().splitlines() if line and not line.startswith("#"))


def service_env(out: Path, svc: dict, env: str = "prod") -> dict[str, str]:
    """What the container is started with: its env_file(s) then `environment`."""
    merged: dict[str, str] = {}
    files = svc.get("env_file") or []
    for f in ([files] if isinstance(files, str) else files):
        merged.update(envfile(out, Path(f).name, env))
    for item in svc.get("environment") or []:
        k, _, v = item.partition("=")
        merged[k] = v
    return merged


def secret_files(out: Path, env: str = "prod") -> dict[str, str]:
    d = out / "_copy" / CFG.format(env=env) / "secrets"
    return {p.name: p.read_text() for p in sorted(d.glob("*"))} if d.is_dir() else {}


def mounted(svc: dict) -> dict[str, dict]:
    """target -> long-form entry of the secrets a service mounts."""
    return {s["target"]: s for s in (svc.get("secrets") or [])}


# ------------------------------------------------------------ default unchanged --

@pytest.mark.parametrize("case", sorted(CASES))
def test_default_render_is_byte_identical_to_main(case):
    """The golden digests come from main at GOLDEN['baseline_commit'], taken before this change."""
    vault, env = CASES[case]
    assert "SENSITIVE_STORE" not in vault and "BOOTSTRAP_RETIRED" not in vault
    assert summary(tree(render(vault, env))) == GOLDEN["cases"][case]


def test_an_explicit_env_mode_is_the_default_render():
    out = render(rp.deep_merge(BASE, {"SENSITIVE_STORE": "env"}), "prod")
    assert summary(tree(out)) == GOLDEN["cases"]["base-prod"]


def test_the_default_still_carries_the_values_it_always_did():
    out = render(RICH)
    for name in ("postgres", "redis", "server", "worker"):
        assert compose(out)["services"][name]["env_file"].endswith("/sksso.env"), name
    e = envfile(out, "sksso.env")
    assert e["POSTGRES_PASSWORD"] == LITERALS["pg"] and e["AUTHENTIK_SECRET_KEY"] == LITERALS["key"]
    assert e["AUTHENTIK_BOOTSTRAP_TOKEN"] == LITERALS["boot_tok"]
    assert envfile(out, "sksso-backup.env")["PGPASSWORD"] == LITERALS["pg"]
    assert "secrets" not in compose(out)
    assert not secret_files(out)


# ------------------------------------------------------------------- swarm mode --

@pytest.fixture(scope="module")
def swarm():
    return render(SWARM)


def test_swarm_mode_has_no_literal_secret_in_any_spec_except_the_bootstrap_pair(swarm):
    svcs = compose(swarm)["services"]
    for name in ("postgres", "postgres-db-backup", "redis", "server", "worker"):
        env = service_env(swarm, svcs[name])
        blob = "\n".join(f"{k}={v}" for k, v in env.items())
        for label in ("pg", "key", "email"):
            assert LITERALS[label] not in blob, (name, label)
        assert "PGPASSWORD" not in env and "POSTGRES_PASSWORD" not in env, name
        if name not in ("server", "worker"):
            assert LITERALS["boot_pw"] not in blob and LITERALS["boot_tok"] not in blob, name
    # the whole rendered tree outside the secrets dir: the three values are nowhere
    for rel, body in {str(p.relative_to(swarm)): p.read_text() for p in swarm.rglob("*") if p.is_file()}.items():
        if "/secrets/" in rel or rel.endswith("_render_files.json"):
            continue
        for label in ("pg", "key", "email"):
            assert LITERALS[label] not in body, (rel, label)


def test_swarm_mode_postgres(swarm):
    pg = compose(swarm)["services"]["postgres"]
    assert pg["env_file"].endswith("/sksso-postgres.env")
    e = envfile(swarm, "sksso-postgres.env")
    assert e["POSTGRES_PASSWORD_FILE"] == "/run/secrets/pg_password"
    assert e["POSTGRES_USER"] == BASE["postgres_user"] and "POSTGRES_PASSWORD" not in e
    assert set(mounted(pg)) == {"pg_password"}
    assert "AUTHENTIK_SECRET_KEY" not in e


def test_swarm_mode_redis_gets_nothing(swarm):
    r = compose(swarm)["services"]["redis"]
    assert not r.get("env_file") and not r.get("environment") and not r.get("secrets")


def test_swarm_mode_server_and_worker_get_only_what_they_use(swarm):
    for name in ("server", "worker"):
        svc = compose(swarm)["services"][name]
        assert set(mounted(svc)) == {"pg_password", "secret_key", "email_password"}, name
        e = service_env(swarm, svc)
        assert e["AUTHENTIK_POSTGRESQL__PASSWORD"] == "file:///run/secrets/pg_password"
        assert e["AUTHENTIK_SECRET_KEY"] == "file:///run/secrets/secret_key"
        assert e["AUTHENTIK_EMAIL__PASSWORD"] == "file:///run/secrets/email_password"
        assert "POSTGRES_PASSWORD" not in e and "POSTGRES_USER" not in e


def test_swarm_mode_without_email_mounts_no_email_secret():
    out = render(rp.deep_merge(BASE, {"SENSITIVE_STORE": "swarm"}))
    assert set(mounted(compose(out)["services"]["server"])) == {"pg_password", "secret_key"}
    assert "email_password" not in secret_files(out)


def test_swarm_mode_bootstrap_values_go_to_one_file_for_server_and_worker_only(swarm):
    svcs = compose(swarm)["services"]
    for name in ("server", "worker"):
        files = [Path(f).name for f in svcs[name]["env_file"]]
        assert files == ["sksso.env", "sksso-bootstrap.env"], name
    b = envfile(swarm, "sksso-bootstrap.env")
    assert b == BOOT
    main = envfile(swarm, "sksso.env")
    assert not [k for k in main if k.startswith("AUTHENTIK_BOOTSTRAP_")]
    assert main["AUTHENTIK_EXAMPLE_FLAG"] == "true"        # other extra_env passes through unchanged
    for name in ("postgres", "postgres-db-backup", "redis"):
        files = svcs[name].get("env_file") or []
        assert "sksso-bootstrap.env" not in str(files), name


def test_swarm_mode_backup_sidecar_uses_a_pgpass_secret(swarm):
    bk = compose(swarm)["services"]["postgres-db-backup"]
    sec = mounted(bk)
    assert set(sec) == {"backup_pgpass"} and sec["backup_pgpass"]["mode"] == 0o400
    e = service_env(swarm, bk)
    assert e["PGPASSFILE"] == "/run/secrets/backup_pgpass" and "PGPASSWORD" not in e
    assert e["PGUSER"] == BASE["postgres_user"] and e["PGHOST"] == "postgres"
    assert secret_files(swarm)["backup_pgpass"] == f"postgres:5432:authentik:{BASE['postgres_user']}:{LITERALS['pg']}"
    assert 'pg_dump -Fc -h postgres -U "$${PGUSER}"' in "\n".join(bk["entrypoint"])   # same dump command as before


def test_swarm_mode_secret_files_and_names(swarm):
    files = secret_files(swarm)
    assert files == {"pg_password": LITERALS["pg"], "secret_key": LITERALS["key"], "email_password": LITERALS["email"],
                     "backup_pgpass": files["backup_pgpass"]}
    top = compose(swarm)["secrets"]
    assert len(top) == 4
    for sid, spec in top.items():
        assert re.fullmatch(r"sksso-prod-[a-z_]+-[0-9a-f]{12}", sid), sid
        assert spec["file"].startswith("/var/data/config/sksso-prod/secrets/")
    used = {s["source"] for svc in compose(swarm)["services"].values() for s in (svc.get("secrets") or [])}
    assert used == set(top)                                  # every declared secret is used, none is missing


def test_swarm_secret_name_suffix_is_not_a_bare_hash_of_the_value(swarm):
    """The suffix is keyed (by another secret of the vault): it is not sha256(value)[:12], so the spec does not
    confirm a guessed value."""
    top = compose(swarm)["secrets"]
    for value in (LITERALS["pg"], LITERALS["key"], LITERALS["email"], secret_files(swarm)["backup_pgpass"]):
        assert not [s for s in top if s.endswith("-" + hashlib.sha256(value.encode()).hexdigest()[:12])], value
        assert not [s for s in top if s.endswith("-" + hashlib.sha256((value + "\n").encode()).hexdigest()[:12])]


def test_swarm_mode_refuses_a_value_with_edge_whitespace():
    tmp = Path(tempfile.mkdtemp(prefix="sksso-sec-"))
    res, _ = rs.render(tmp, "sksso", rp.deep_merge(BASE, {"SENSITIVE_STORE": "swarm", "postgres_password": "abc "}), "prod")
    assert res["status"] != "PASS" and "whitespace" in res["log"]


def test_swarm_mode_a_rotated_value_gets_a_new_secret_name(swarm):
    other = render(rp.deep_merge(SWARM, {"email_password": "example-rotated-smtp-value-not-real"}))
    old, new = compose(swarm)["secrets"], compose(other)["secrets"]
    assert {k.rsplit("-", 1)[0] for k in set(new) ^ set(old)} == {"sksso-prod-email_password"}
    keyed = render(rp.deep_merge(SWARM, {"authentik_secret_key": "example-rotated-signing-value-not-real"}))
    assert "sksso-prod-secret_key" in {k.rsplit("-", 1)[0] for k in set(compose(keyed)["secrets"]) ^ set(old)}


def test_retire_script_refuses_while_the_variable_is_still_set():
    text = (Path(rp.ANSIBLE) / "optional/sksso/src/sksso/retire-bootstrap-token.sh").read_text()
    assert 'os.environ.get("AUTHENTIK_BOOTSTRAP_TOKEN")' in text and text.index("os.environ.get") < text.index(".delete()")


def test_swarm_mode_secret_dir_is_root_only():
    text = (Path(rp.ANSIBLE) / "optional/sksso/deploy_sksso-prod.yml").read_text()
    task = text[text.index("Write the {{ app }} secret files"):]
    task = task[:task.index("\n    - name:", 10)]
    assert "no_log: true" in task and "mode: '0600'" in task
    assert "mode: '0700'" in text[text.index("secrets directory"):text.index("secrets directory") + 400]


# ------------------------------------------------------------ retiring bootstrap --

def test_bootstrap_retired_in_swarm_mode_drops_the_file_and_every_reference():
    out = render(rp.deep_merge(SWARM, {"BOOTSTRAP_RETIRED": True}))
    assert not (out / CFG.format(env="prod") / "sksso-bootstrap.env").exists()
    for name in ("server", "worker"):
        assert [Path(f).name for f in compose(out)["services"][name]["env_file"]] == ["sksso.env"] \
            or compose(out)["services"][name]["env_file"].endswith("/sksso.env")
    assert "BOOTSTRAP" not in "".join(p.read_text() for p in out.rglob("*") if p.is_file() and "secrets" not in str(p)
                                      and p.name not in ("_render_files.json",) and "_shell" not in str(p)
                                      and "blueprints" not in str(p))


def test_bootstrap_retired_in_env_mode_only_strips_the_bootstrap_variables():
    out = render(rp.deep_merge(RICH, {"BOOTSTRAP_RETIRED": True}))
    new = (out / CFG.format(env="prod") / "sksso.env").read_text().splitlines()
    rel = f"{CFG.format(env='prod')}/sksso.yml"
    assert (out / rel).read_bytes() == (render(RICH) / rel).read_bytes()     # the compose file is not touched
    assert not [l for l in new if "BOOTSTRAP" in l]
    assert "AUTHENTIK_EXAMPLE_FLAG=true" in new and any(l.startswith("POSTGRES_PASSWORD=") for l in new)


def test_bootstrap_retired_is_a_noop_when_no_bootstrap_variable_is_set():
    out = render(rp.deep_merge(BASE, {"BOOTSTRAP_RETIRED": True}))
    assert summary(tree(out)) == GOLDEN["cases"]["base-prod"]


# ---------------------------------------------------------------- bad input --

def test_an_unknown_secrets_mode_fails_the_play_first():
    tmp = Path(tempfile.mkdtemp(prefix="sksso-sec-"))
    res, _ = rs.render(tmp, "sksso", rp.deep_merge(BASE, {"SENSITIVE_STORE": "swarms"}), "prod")
    assert res["status"] != "PASS"
    assert "SENSITIVE_STORE" in res["log"]

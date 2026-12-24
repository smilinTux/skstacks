"""sk-estate init: the instance tree, secrets, vaults, idempotence.

ansible-vault is a fake on PATH (the real one is exercised in one skippable
test), git is a fake (the real one in one skippable test), and the controller
venv is stubbed. No network.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sk_estate_testkit as kit  # noqa: E402
from sk_estate import EstateError, answers, instance, vault  # noqa: E402

REF = "skstacks-v2.26.39"
SECRET_VALUES = ["test-token-not-real", "test-acme-token-not-real", "tskey-auth-not-real"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    kit.install_fake_vault(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    log = tmp_path / "vault-argv.log"
    monkeypatch.setenv("FAKE_VAULT_LOG", str(log))
    return tmp_path


def run_init(tmp, inst=None, ref=REF, update=False, git=None, **over):
    inst = inst or tmp / "estate"
    ans = answers.load(kit.write_answers(tmp, **over), env={})
    return inst, instance.init_instance(inst, ans, ref, update=update, hooks=kit.hooks(git))


def test_fresh_init_creates_the_documented_tree(env):
    git = kit.FakeGit()
    inst, rep = run_init(env, git=git)
    for rel in ("estate.yml", "secrets.vault.yml", "apps/hello.yml", "CONFIG_SCHEMA", ".gitignore",
                "v1/ansible/shared/hosts", "framework/TAG"):
        assert (inst / rel).exists(), rel
    assert (inst / "CONFIG_SCHEMA").read_text() == "1\n"
    assert (inst / ".gitignore").read_text() == ".sk-estate/\n"
    assert (inst / ".git").is_dir() and ("pin", "https://example.invalid/skstacks.git", REF) in git.calls
    assert stat.S_IMODE(inst.stat().st_mode) == 0o700
    assert {s["id"] for s in rep.steps} >= {"repo", "controller", "vault.password", "secrets", "settings",
                                            "inventory", "apps", "vaults", "framework"}
    est = yaml.safe_load((inst / "estate.yml").read_text())
    assert est["framework_ref"] == REF and est["profile"] == "tunnel" and est["schema"] == 1
    assert "private_client_cidrs" not in est
    for role, tier in [("skfence", "core"), ("sksec", "core"), ("sksso", "optional"), ("skdoor", "optional"),
                       ("sktailnet", "optional"), ("skhostfw", "optional"), ("skapp", "optional")]:
        f = inst / f"v1/ansible/{tier}/group_vars/prod/{role}-prod_vault.yml"
        assert vault.is_encrypted(f), role
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert vault.is_encrypted(inst / "secrets.vault.yml")


def test_inventory_is_single_host_local(env):
    inst, _ = run_init(env)
    text = (inst / "v1/ansible/shared/hosts").read_text()
    assert "[estate-managers]\nweb-01 ansible_connection=local ansible_python_interpreter=" in text
    assert f"{inst}/.sk-estate/venv/bin/python" in text
    assert "[estate:vars]\ndomain=example.com\ncluster_name=estate" in text
    assert "[swarm_managers:children]\nestate-managers" in text and text.rstrip().endswith("[swarm_workers]")


def test_vault_password_file_is_0600_and_outside_the_instance(env):
    inst, _ = run_init(env)
    pw = env / "etc" / "estate.vault-pass"
    assert pw.is_file() and stat.S_IMODE(pw.stat().st_mode) == 0o600 and len(pw.read_text().strip()) >= 32
    assert pw.parent not in inst.parents and not any(inst.rglob("*vault-pass*"))


def test_secrets_generated_and_supplied(env):
    inst, _ = run_init(env)
    sec = kit.decrypt(inst / "secrets.vault.yml")
    assert sec["cloudflare_api_token"] == "test-token-not-real"
    assert sec["cloudflare_acme_token"] == "test-acme-token-not-real"
    assert sec["tailscale_auth_key"] == "tskey-auth-not-real" and sec["cloudflare_tunnel_token"] == ""
    for k in ("sksso_postgres_password", "sksso_secret_key", "sksso_bootstrap_password", "sksso_bootstrap_token"):
        assert len(sec[k]) >= 24
    assert len({sec[k] for k in sec if k.startswith("sksso_")}) == 4
    assert sec["skapp"] == {"hello": {}}


def test_role_vaults_follow_the_design(env):
    inst, _ = run_init(env)
    g = lambda role, tier: kit.decrypt(inst / f"v1/ansible/{tier}/group_vars/prod/{role}-prod_vault.yml")[role]  # noqa: E731
    sec = kit.decrypt(inst / "secrets.vault.yml")
    fence, sksec, sso = g("skfence", "core"), g("sksec", "core"), g("sksso", "optional")
    door, tail, fw, app = g("skdoor", "optional"), g("sktailnet", "optional"), g("skhostfw", "optional"), g("skapp", "optional")
    # the edge only ever holds the DNS-only token
    assert fence["CLOUDFLARE_DNS_API_TOKEN"] == sec["cloudflare_acme_token"] != sec["cloudflare_api_token"]
    assert door["CLOUDFLARE_API_TOKEN"] == sec["cloudflare_api_token"]
    assert fence["DROP_FORWARDED_HEADERS"] == instance.FORWARDED_HEADERS and len(fence["DROP_FORWARDED_HEADERS"]) == 7
    assert fence["CROWDSEC_ENABLED"] is False and fence["SKAPP_ROUTES_ENABLED"] is True
    assert fence["DASHBOARD_HOST"] == "traefik.example.com" and fence["DASHBOARD_AUTH_MODE"] == "sso"
    assert fence["TRUSTED_PROXIES"] == [instance.DOOR_SUBNET]
    assert fence["EXTRA_NETWORKS"] == [{"name": "cloud-door-prod", "subnet": instance.DOOR_SUBNET}]
    assert sksec["BOUNCER_TRUSTED_PROXIES"][-1] == instance.DOOR_SUBNET
    assert sso["CLOUDFLARED"] is True and sso["DOMAIN"] == "example.com" and sso["CLUSTERNAME"] == "estate"
    assert sso["postgres_password"] == sec["sksso_postgres_password"]
    assert sso["extra_env"]["AUTHENTIK_BOOTSTRAP_PASSWORD"] == sec["sksso_bootstrap_password"]
    assert sso["extra_env"]["AUTHENTIK_BOOTSTRAP_EMAIL"] == "admin@example.com"
    assert door["MODE"] == "tunnel" and door["TUNNEL_SOURCE"] == "api"
    assert door["HOSTS"] == [{"name": "sso.example.com", "visibility": "public"},
                             {"name": "traefik.example.com", "visibility": "private-sso"}]
    assert tail["AUTH_KEY"] == "tskey-auth-not-real" and tail["LOGIN_MODE"] == "authkey"
    assert tail["SNAT_SUBNET_ROUTES"] is False  # set explicitly: a starter does not lean on the role default
    assert fw == {"PUBLIC_TCP_PORTS": [], "SSH_ALLOW_FROM": "any", "TAILNET_ENABLED": True}
    assert app["CLOUDFLARED"] is True and app["TAILNET_ONLY"] is False and app["apps"] == {"hello": {"secrets": {}}}
    assert app["PRIVATE_CLIENT_CIDRS"] == fence["PRIVATE_CLIENT_CIDRS"] != []


def test_only_the_sktailnet_vault_carries_the_snat_setting(env):
    inst, _ = run_init(env)
    for role in ("skfence", "sksec", "sksso", "skdoor", "skhostfw", "skapp"):
        tier = "core" if role in ("skfence", "sksec") else "optional"
        vault = kit.decrypt(inst / f"v1/ansible/{tier}/group_vars/prod/{role}-prod_vault.yml")[role]
        assert "SNAT_SUBNET_ROUTES" not in vault, role


def test_tailnet_profile(env):
    inst, _ = run_init(env, profile="tailnet", hostnames="flat")
    g = lambda role, tier: kit.decrypt(inst / f"v1/ansible/{tier}/group_vars/prod/{role}-prod_vault.yml")[role]  # noqa: E731
    door, app, fence = g("skdoor", "optional"), g("skapp", "optional"), g("skfence", "core")
    assert door["MODE"] == "dns" and app["TAILNET_ONLY"] is True
    assert door["HOSTS"][0] == {"name": "sso.example.com", "visibility": "private"}
    assert "TRUSTED_PROXIES" not in fence and "EXTRA_NETWORKS" not in fence
    est = yaml.safe_load((inst / "estate.yml").read_text())
    assert est["firewall"]["enabled"] is True and est["tailscale"]["enabled"] is True


def test_direct_profile_without_tailscale(env):
    inst, _ = run_init(env, profile="direct", tailscale={"enabled": False}, public_address={"ipv4": "192.0.2.10"})
    g = lambda role, tier: kit.decrypt(inst / f"v1/ansible/{tier}/group_vars/prod/{role}-prod_vault.yml")[role]  # noqa: E731
    door, app, fw, fence = g("skdoor", "optional"), g("skapp", "optional"), g("skhostfw", "optional"), g("skfence", "core")
    assert door["MODE"] == "dns" and door["PUBLIC_ADDRESS_V4"] == "192.0.2.10"
    assert app["PRIVATE_CLIENT_CIDRS"] == [] and fence["DASHBOARD_CLIENT_CIDRS"] == []
    assert fw["PUBLIC_TCP_PORTS"] == [80, 443] and fw["TAILNET_ENABLED"] is False
    assert door["HOSTS"][1]["visibility"] == "sso"
    assert kit.decrypt(inst / "secrets.vault.yml")["tailscale_auth_key"] == ""


def test_overrides_merge_last(env):
    inst, _ = run_init(env)
    est = yaml.safe_load((inst / "estate.yml").read_text())
    est["overrides"] = {"skdoor": {"REPLICAS": 2}}
    (inst / "estate.yml").write_text(yaml.safe_dump(est))
    ans = answers.load(env / "answers.yml", env={})
    instance.init_instance(inst, ans, None, hooks=kit.hooks())
    door = kit.decrypt(inst / "v1/ansible/optional/group_vars/prod/skdoor-prod_vault.yml")["skdoor"]
    assert door["REPLICAS"] == 2


def test_a_fresh_sso_vault_does_not_opt_in_to_swarm_secrets_or_retire_the_bootstrap(env):
    """sksso.SENSITIVE_STORE and sksso.BOOTSTRAP_RETIRED are opt-in: init renders neither, so a starter estate
    keeps the role defaults (env, not retired) until estate.yml's overrides.sksso sets them."""
    inst, _ = run_init(env)
    sso = kit.decrypt(inst / "v1/ansible/optional/group_vars/prod/sksso-prod_vault.yml")["sksso"]
    assert "SENSITIVE_STORE" not in sso and "BOOTSTRAP_RETIRED" not in sso
    assert set(sso["extra_env"]) == {"AUTHENTIK_BOOTSTRAP_EMAIL", "AUTHENTIK_BOOTSTRAP_PASSWORD", "AUTHENTIK_BOOTSTRAP_TOKEN"}


def test_the_sso_secret_mode_and_retirement_are_set_through_overrides(env):
    inst, _ = run_init(env)
    est = yaml.safe_load((inst / "estate.yml").read_text())
    est["overrides"] = {"sksso": {"SENSITIVE_STORE": "swarm", "BOOTSTRAP_RETIRED": True}}
    (inst / "estate.yml").write_text(yaml.safe_dump(est))
    ans = answers.load(env / "answers.yml", env={})
    instance.init_instance(inst, ans, None, hooks=kit.hooks())
    sso = kit.decrypt(inst / "v1/ansible/optional/group_vars/prod/sksso-prod_vault.yml")["sksso"]
    assert sso["SENSITIVE_STORE"] == "swarm" and sso["BOOTSTRAP_RETIRED"] is True


def test_edge_only_keys_are_off_by_default_and_flow_through_overrides(env):
    """skapp NETWORK_MODE and skhostfw BRIDGE_POLICY are opt-in: a fresh estate renders neither
    key (the roles' defaults apply), and `overrides` carries them to the role vaults."""
    inst, _ = run_init(env)
    g = lambda role: kit.decrypt(inst / f"v1/ansible/optional/group_vars/prod/{role}-prod_vault.yml")[role]  # noqa: E731
    assert not {"NETWORK_MODE", "APP_SUBNETS"} & set(g("skapp"))
    assert not {"BRIDGE_POLICY", "BRIDGE_ALLOW"} & set(g("skhostfw"))
    est = yaml.safe_load((inst / "estate.yml").read_text())
    est["overrides"] = {"skapp": {"NETWORK_MODE": "per_app", "APP_SUBNETS": {"hello": "172.16.60.0/24"}},
                        "skhostfw": {"BRIDGE_POLICY": "restricted"}}
    (inst / "estate.yml").write_text(yaml.safe_dump(est))
    instance.init_instance(inst, answers.load(env / "answers.yml", env={}), None, hooks=kit.hooks())
    assert g("skapp")["NETWORK_MODE"] == "per_app" and g("skapp")["APP_SUBNETS"] == {"hello": "172.16.60.0/24"}
    assert g("skhostfw")["BRIDGE_POLICY"] == "restricted"


def test_sample_app_can_be_left_out(env):
    inst, _ = run_init(env, sample_app=False)
    assert (inst / "apps").is_dir() and not (inst / "apps" / "hello.yml").exists()
    assert kit.decrypt(inst / "secrets.vault.yml")["skapp"] == {}


def test_sample_app_is_the_template_file(env):
    inst, _ = run_init(env)
    src = HERE.parent / "templates/config-repo/starter/apps/hello.yml.example"
    assert (inst / "apps/hello.yml").read_text() == src.read_text()


def test_second_run_gives_the_same_tree_and_keeps_secrets(env):
    inst, _ = run_init(env)
    before = kit.tree(inst)
    sec_before = kit.decrypt(inst / "secrets.vault.yml")
    pw_before = (env / "etc" / "estate.vault-pass").read_bytes()
    _, rep = run_init(env, inst=inst, ref=None)
    assert kit.tree(inst) == before
    assert kit.decrypt(inst / "secrets.vault.yml") == sec_before
    assert (env / "etc" / "estate.vault-pass").read_bytes() == pw_before
    assert not any(s["changed"] for s in rep.steps)


def test_second_run_does_not_need_the_secret_files_again(env):
    inst, _ = run_init(env)
    for f in ("cf-token", "cf-acme", "ts-key"):
        (env / f).unlink()
    ans = answers.from_mapping({**yaml.safe_load((env / "answers.yml").read_text()),
                                "cloudflare": {"tunnel_source": "api"}, "tailscale": {"enabled": True, "login": "authkey"}}, env={})
    instance.init_instance(inst, ans, None, hooks=kit.hooks())  # stored secrets satisfy the requirement
    assert kit.decrypt(inst / "secrets.vault.yml")["cloudflare_api_token"] == "test-token-not-real"


def test_user_edits_outside_the_answers_survive_a_rerun(env):
    inst, _ = run_init(env)
    est = yaml.safe_load((inst / "estate.yml").read_text())
    est["dashboard"]["label"] = "admin"
    (inst / "estate.yml").write_text(yaml.safe_dump(est))
    run_init(env, inst=inst, ref=None)
    assert yaml.safe_load((inst / "estate.yml").read_text())["dashboard"]["label"] == "admin"


def test_rerun_with_different_answers_is_65_without_update(env):
    inst, _ = run_init(env)
    before = kit.tree(inst)
    with pytest.raises(EstateError) as exc:
        run_init(env, inst=inst, ref=None, domain="other.example.com")
    assert exc.value.code == 65 and "domain" in str(exc.value) and "--update" in exc.value.next_action
    assert kit.tree(inst) == before


def test_update_applies_answers_and_keeps_generated_secrets(env):
    inst, _ = run_init(env)
    sec = kit.decrypt(inst / "secrets.vault.yml")
    run_init(env, inst=inst, ref=None, update=True, domain="other.example.com", acme_email="ops@example.com")
    est = yaml.safe_load((inst / "estate.yml").read_text())
    assert est["domain"] == "other.example.com" and est["acme_email"] == "ops@example.com"
    after = kit.decrypt(inst / "secrets.vault.yml")
    assert {k: after[k] for k in after if k.startswith("sksso_")} == {k: sec[k] for k in sec if k.startswith("sksso_")}
    door = kit.decrypt(inst / "v1/ansible/optional/group_vars/prod/skdoor-prod_vault.yml")["skdoor"]
    assert door["HOSTS"][0]["name"] == "sso.other.example.com"


def test_changed_supplied_secret_needs_update(env):
    inst, _ = run_init(env)
    (env / "cf-token").write_text("test-token-rotated-not-real\n")
    with pytest.raises(EstateError) as exc:
        run_init(env, inst=inst, ref=None)
    assert exc.value.code == 65 and "cloudflare_api_token" in str(exc.value)
    assert "test-token" not in str(exc.value)
    run_init(env, inst=inst, ref=None, update=True)
    assert kit.decrypt(inst / "secrets.vault.yml")["cloudflare_api_token"] == "test-token-rotated-not-real"


def test_a_pre_existing_generated_value_is_never_regenerated(env):
    inst, _ = run_init(env)
    pw = (env / "etc" / "estate.vault-pass")
    v = vault.Vault(pw, vault.find_binary(inst))
    sec = v.load_yaml(inst / "secrets.vault.yml")
    sec["sksso_secret_key"] = "hand-set-not-a-secret"
    v.encrypt_text(yaml.safe_dump(sec, sort_keys=False), inst / "secrets.vault.yml")
    run_init(env, inst=inst, ref=None, update=True)
    assert kit.decrypt(inst / "secrets.vault.yml")["sksso_secret_key"] == "hand-set-not-a-secret"


def test_missing_required_secret_is_65_and_names_it(env):
    (env / "cf-acme").write_text("x")
    raw = yaml.safe_load(kit.write_answers(env).read_text())
    raw["cloudflare"].pop("acme_token_file")
    ans = answers.from_mapping(raw, env={})
    with pytest.raises(EstateError) as exc:
        instance.init_instance(env / "estate", ans, REF, hooks=kit.hooks())
    assert exc.value.code == 65 and "cloudflare_acme_token" in str(exc.value)


def test_missing_vault_password_with_existing_vaults_refuses_to_make_a_new_one(env):
    inst, _ = run_init(env)
    (env / "etc" / "estate.vault-pass").unlink()
    with pytest.raises(EstateError) as exc:
        run_init(env, inst=inst, ref=None)
    assert "vault password file" in str(exc.value)
    assert not (env / "etc" / "estate.vault-pass").exists()


def test_fresh_init_without_a_release_tag_is_64(env):
    with pytest.raises(EstateError) as exc:
        run_init(env, ref=None)
    assert exc.value.code == 64 and "--framework-ref" in exc.value.next_action


def test_invalid_answers_leave_no_instance_behind(env):
    with pytest.raises(EstateError):
        run_init(env, profile="tunnel", hostnames="cluster")
    assert not (env / "estate").exists()


def test_no_secret_reaches_the_command_line_of_ansible_vault(env):
    inst, _ = run_init(env)
    sec = kit.decrypt(inst / "secrets.vault.yml")
    logged = (env / "vault-argv.log").read_text()
    assert "encrypt" in logged and "--vault-password-file" in logged
    for value in SECRET_VALUES + [sec["sksso_secret_key"], sec["sksso_bootstrap_password"]]:
        assert value not in logged
    assert env.joinpath("etc/estate.vault-pass").read_text().strip() not in logged


def test_no_plaintext_secret_is_left_in_the_tree(env):
    inst, _ = run_init(env)
    sec = kit.decrypt(inst / "secrets.vault.yml")
    needles = [v.encode() for v in SECRET_VALUES + [sec["sksso_secret_key"], sec["sksso_postgres_password"]]]
    for rel, data in kit.tree(inst).items():
        for n in needles:
            assert n not in data, rel
    assert not list(inst.rglob("*.tmp"))


def test_the_instance_matches_the_starter_template(env):
    """init produces the shapes templates/config-repo/starter documents (answers without a tailscale block)."""
    inst, _ = run_init(env, tailscale={})
    starter = HERE.parent / "templates/config-repo/starter"
    ex = yaml.safe_load((starter / "estate.yml.example").read_text())
    est = yaml.safe_load((inst / "estate.yml").read_text())
    assert set(est) == set(ex) - {"private_client_cidrs"}
    for key in ex:
        if key in ("framework_ref", "private_client_cidrs", "vault_password_file"):
            continue
        assert est[key] == ex[key], key
    sec = kit.decrypt(inst / "secrets.vault.yml")
    example_sec = yaml.safe_load((starter / "secrets.vault-example.yml").read_text())
    assert set(sec) == set(example_sec)
    for role in ("skfence", "sksec", "sksso", "skdoor", "sktailnet", "skhostfw", "skapp"):
        ex_role = yaml.safe_load((starter / "vault-examples" / f"{role}-prod.vault-example.yml").read_text())
        tier = "core" if role in ("skfence", "sksec") else "optional"
        got = kit.decrypt(inst / f"v1/ansible/{tier}/group_vars/prod/{role}-prod_vault.yml")
        assert set(ex_role[role]) <= set(got[role]) | {"TRUSTED_PROXIES", "EXTRA_NETWORKS"}, role


def test_every_generated_file_carries_the_generated_header(env):
    inst, _ = run_init(env)
    assert (inst / "v1/ansible/shared/hosts").read_text().startswith("# GENERATED by sk-estate")
    raw = kit.decrypt  # decrypt returns parsed yaml; check the header on the plaintext
    plain = vault.Vault(env / "etc" / "estate.vault-pass", vault.find_binary(inst)).view_text(
        inst / "v1/ansible/core/group_vars/prod/skfence-prod_vault.yml")
    assert plain.startswith("# GENERATED by sk-estate") and raw


def test_build_controller_venv_is_skipped_when_present(tmp_path):
    (tmp_path / ".sk-estate" / "venv" / "bin").mkdir(parents=True)
    (tmp_path / ".sk-estate" / "venv" / "bin" / "ansible-vault").write_text("")
    assert instance.build_controller_venv(tmp_path) is False


def test_requirements_files_pin_ansible_core():
    req = (HERE / "sk_estate" / "requirements" / "controller.txt").read_text()
    assert "ansible-core==2.21.7" in req and "PyYAML==" in req
    assert (HERE / "sk_estate" / "requirements" / ".." / ".." / ".." / "v1/ansible/requirements-controller.txt").exists()
    cols = yaml.safe_load((HERE / "sk_estate" / "requirements" / "collections.yml").read_text())["collections"]
    assert {c["name"] for c in cols} == {"community.docker", "community.general"} and all(c["version"] for c in cols)


# --------------------------------------------------- real tools, skippable --

@pytest.mark.skipif(not shutil.which("ansible-vault"), reason="ansible-vault not installed")
def test_real_ansible_vault_round_trip_and_no_rewrite(tmp_path):
    pw = tmp_path / "pass"
    vault.ensure_password_file(pw, vaults_exist=False)
    v = vault.Vault(pw, shutil.which("ansible-vault"))
    dest = tmp_path / "v.yml"
    assert v.write_if_changed(dest, "a: 1\n") is True
    assert vault.is_encrypted(dest) and b"a: 1" not in dest.read_bytes()
    first = dest.read_bytes()
    assert v.write_if_changed(dest, "a: 1\n") is False and dest.read_bytes() == first
    assert v.write_if_changed(dest, "a: 2\n") is True and v.load_yaml(dest) == {"a": 2}


@pytest.mark.skipif(not shutil.which("git"), reason="git not installed")
def test_real_git_pins_a_submodule_to_a_tag(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "protocol.file.allow")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "always")
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "test")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "test@example.com")
    src = tmp_path / "src"
    src.mkdir()
    run = lambda *a, cwd=src: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)  # noqa: E731
    run("init", "-q", "-b", "main")
    (src / "a.txt").write_text("1")
    run("add", ".")
    run("commit", "-q", "-m", "one")
    run("tag", "skstacks-v1.0.0")
    (src / "a.txt").write_text("2")
    run("commit", "-qam", "two")
    inst = tmp_path / "inst"
    inst.mkdir()
    ops = instance.GitOps()
    assert ops.init_repo(inst) is True and ops.init_repo(inst) is False
    assert ops.pin_framework(inst, str(src), "skstacks-v1.0.0") is True
    assert (inst / "framework" / "a.txt").read_text() == "1" and (inst / ".gitmodules").exists()
    assert ops.pin_framework(inst, str(src), "skstacks-v1.0.0") is False
    with pytest.raises(EstateError) as exc:
        ops.pin_framework(tmp_path / "inst2", str(src), "skstacks-v9.9.9") if (tmp_path / "inst2").mkdir() is None else None
    assert exc.value.code == 65


# ------------------------------------------------ review fixes: safety ----

def test_a_non_empty_foreign_directory_is_refused_and_left_alone(env):
    target = env / "srv"
    target.mkdir()
    (target / "important.txt").write_text("keep")
    mode = target.stat().st_mode
    with pytest.raises(EstateError) as exc:
        run_init(env, inst=target)
    assert exc.value.code == 65 and "important.txt" in str(exc.value)
    assert target.stat().st_mode == mode and not (target / ".git").exists() and not (target / "estate.yml").exists()


def test_an_empty_directory_or_our_own_partial_run_is_accepted(env):
    empty = env / "empty"
    empty.mkdir()
    run_init(env, inst=empty)
    partial = env / "partial"
    (partial / "v1").mkdir(parents=True)
    (partial / ".sk-estate").mkdir()
    (partial / "CONFIG_SCHEMA").write_text("1\n")
    (partial / ".git").mkdir()
    run_init(env, inst=partial)
    assert (partial / "estate.yml").exists()


def test_a_leftover_tmp_file_from_an_interrupted_run_is_not_stray(tmp_path):
    inst = tmp_path / "inst"
    (inst / ".sk-estate").mkdir(parents=True)
    (inst / "estate.yml.tmp").write_text("partial\n")
    instance.check_instance_root(inst)
    (inst / "notes.txt").write_text("x\n")
    with pytest.raises(EstateError) as exc:
        instance.check_instance_root(inst)
    assert exc.value.code == 65 and "notes.txt" in str(exc.value)


def test_root_and_system_directories_are_refused():
    for p in (Path("/"), Path("/usr"), Path("/etc")):
        with pytest.raises(EstateError) as exc:
            instance.check_instance_root(p)
        assert exc.value.code == 65


def test_a_symlinked_instance_root_is_refused(env):
    real = env / "real"
    real.mkdir()
    link = env / "link"
    link.symlink_to(real)
    with pytest.raises(EstateError) as exc:
        run_init(env, inst=link)
    assert exc.value.code == 65 and "symlink" in str(exc.value)
    assert not (real / "estate.yml").exists()


def test_a_file_as_instance_is_refused(env):
    f = env / "afile"
    f.write_text("x")
    with pytest.raises(EstateError) as exc:
        run_init(env, inst=f)
    assert exc.value.code == 65


def test_vault_password_file_inside_the_instance_is_refused(env):
    inst = env / "estate"
    for rel in ("estate/vault-pass", "estate/sub/../vault-pass"):
        with pytest.raises(EstateError) as exc:
            run_init(env, inst=inst, vault_password_file=str(env / rel))
        assert exc.value.code == 65 and "outside the instance" in str(exc.value)
    assert not inst.exists()


def test_vault_password_file_inside_via_a_symlinked_parent_is_refused(env):
    inst = env / "estate"
    inst.mkdir()
    (env / "alias").symlink_to(inst)
    with pytest.raises(EstateError) as exc:
        run_init(env, inst=inst, vault_password_file=str(env / "alias" / "pass"))
    assert exc.value.code == 65


def test_ensure_password_file_refuses_a_symlink(tmp_path):
    target = tmp_path / "elsewhere"
    target.write_text("pw\n")
    link = tmp_path / "pass"
    link.symlink_to(target)
    for exists in (False, True):
        with pytest.raises(EstateError, match="symlink"):
            vault.ensure_password_file(link, exists)
    assert target.read_text() == "pw\n"


def test_malformed_decrypted_yaml_never_quotes_the_secret(env):
    inst, _ = run_init(env)
    v = vault.Vault(env / "etc" / "estate.vault-pass", vault.find_binary(inst))
    v.encrypt_text("ok: 1\nbad: [test-secret-not-real-LEAK: : :\n", inst / "secrets.vault.yml")
    with pytest.raises(EstateError) as exc:
        v.load_yaml(inst / "secrets.vault.yml")
    assert exc.value.code == 65 and "LEAK" not in str(exc.value) and exc.value.__cause__ is None
    with pytest.raises(EstateError) as exc:
        run_init(env, inst=inst, ref=None)
    assert "LEAK" not in str(exc.value)


def test_child_processes_do_not_see_sk_estate_secret_variables(env, monkeypatch):
    from sk_estate import scrubbed_env
    monkeypatch.setenv("SK_ESTATE_CLOUDFLARE_API_TOKEN", "test-token-not-real")
    monkeypatch.setenv("SK_ESTATE_TAILSCALE_AUTH_KEY", "tskey-auth-not-real")
    monkeypatch.setenv("SK_ESTATE_INSTANCE", "/srv/estate")
    clean = scrubbed_env()
    assert "SK_ESTATE_CLOUDFLARE_API_TOKEN" not in clean and "SK_ESTATE_TAILSCALE_AUTH_KEY" not in clean
    assert clean["SK_ESTATE_INSTANCE"] == "/srv/estate" and "PATH" in clean
    envlog = env / "vault-env.log"
    monkeypatch.setenv("FAKE_VAULT_ENV_LOG", str(envlog))
    run_init(env)
    assert envlog.read_text() and "SK_ESTATE_CLOUDFLARE_API_TOKEN" not in envlog.read_text()


def test_a_half_made_framework_directory_is_detected(tmp_path):
    (tmp_path / "framework").mkdir()
    with pytest.raises(EstateError) as exc:
        instance.GitOps().pin_framework(tmp_path, "https://example.invalid/x.git", REF)
    assert exc.value.code == 65 and "rm -rf" in exc.value.next_action


def test_secret_role_keys_in_overrides_stop_init(env):
    inst, _ = run_init(env)
    est = yaml.safe_load((inst / "estate.yml").read_text())
    est["overrides"] = {"skdoor": {"CLOUDFLARE_API_TOKEN": "test-token-not-real"}}
    (inst / "estate.yml").write_text(yaml.safe_dump(est))
    with pytest.raises(EstateError) as exc:
        run_init(env, inst=inst, ref=None)
    assert exc.value.code == 65 and "test-token-not-real" not in str(exc.value)


def _vaults(inst):
    out = {}
    for role, tier in [("skfence", "core"), ("sksec", "core"), ("sksso", "optional"), ("skdoor", "optional"),
                       ("sktailnet", "optional"), ("skhostfw", "optional"), ("skapp", "optional")]:
        out[role] = kit.decrypt(inst / f"v1/ansible/{tier}/group_vars/prod/{role}-prod_vault.yml")[role]
    return out


def test_default_sso_label_renders_exactly_what_it_did_before_the_setting(env):
    """No sso.label: the sksso vault has no label key, and the only sso host is sso.<domain>."""
    inst, _ = run_init(env)
    v = _vaults(inst)
    assert "SSO_LABEL" not in v["sksso"]
    assert v["skdoor"]["HOSTS"] == [{"name": "sso.example.com", "visibility": "public"},
                                    {"name": "traefik.example.com", "visibility": "private-sso"}]
    est = (inst / "estate.yml").read_text()
    assert "label: sso" not in est and "label: traefik" in est


@pytest.mark.parametrize("hostnames,profile", [("flat", "tunnel"), ("cluster", "direct")])
def test_a_custom_sso_label_reaches_every_rendered_place(env, hostnames, profile):
    over = {"hostnames": hostnames, "profile": profile}
    if profile == "direct":
        over.update(tailscale={"enabled": False}, public_address={"ipv4": "192.0.2.10"})
    inst, _ = run_init(env, **over)
    est_path = inst / "estate.yml"
    est = yaml.safe_load(est_path.read_text())
    est["sso"]["label"] = "mylogin"
    est_path.write_text(yaml.safe_dump(est, sort_keys=False))
    from sk_estate import settings as settings_mod
    s = settings_mod.load(est_path)
    sec = kit.decrypt(inst / "secrets.vault.yml")
    roles = instance.render_role_vaults(s, sec)
    base = "example.com" if hostnames == "flat" else "estate.example.com"
    assert roles["skdoor"]["skdoor"]["HOSTS"][0]["name"] == f"mylogin.{base}"
    assert roles["sksso"]["sksso"]["SSO_LABEL"] == "mylogin"
    text = yaml.safe_dump(roles)
    assert f"sso.{base}" not in text and f"mylogin.{base}" in text


# Digests taken from the code as it was BEFORE sso.label existed. With no sso section the rendered role
# vaults and the written estate.yml must hash the same, so the default is byte-identical.
# Re-taken 2026-12-11 for the 2026.11.0 starter image only: with the old image they still match.
# SE-27 (2026-12-17): the example now shows tailscale.enabled false (the new default for a new estate). The
# tunnel and tailnet cases put back the tailscale block every estate made before then holds. estate.yml
# is unchanged. The role vaults change in exactly one place, on purpose (SE-27 F5, owner decision A,
# 2026-12-18, a listed bug fix for every starter estate): the skfence vault gains
# DASHBOARD_REDIRECT_FULL_URL: true. ROLE_DIFF names that one key; GOLDEN_NOW pins the full render with it.
# 2026-12-24: the three CrowdSec healthcheck values in the sksec vault are raised, on purpose, for every
# starter estate (a slow db after a reboot restart-looped CrowdSec). ROLE_CHANGED names them as (old, new).
OLD_TAILSCALE = {"enabled": True, "login": "authkey", "login_server": "", "hostname": "", "accept_dns": False}
ROLE_DIFF = {("skfence", "skfence", "DASHBOARD_REDIRECT_FULL_URL"): True}
ROLE_CHANGED = {
    ("sksec", "sksec", "HEALTH_CHECK_TIMEOUT"): ("5s", "30s"),
    ("sksec", "sksec", "HEALTH_CHECK_RETRIES"): ("3", "5"),
    ("sksec", "sksec", "HEALTH_CHECK_START_PERIOD"): ("10s", "5m"),
}
GOLDEN_NOW = {
    "tunnel-flat": "8f2da20826daf6d68bda19de10445b3950f8545e518ece684fa23b1f927956c5",
    "direct-cluster": "2abf1e0f238be477e1a61b2b0bb7b028e4a984ff8ae52eb6da91bec8019a5987",
    "tailnet": "274935e06207d4a1f7f3755319c5a46d830870262df77aadd21947491ff2054b",
}
GOLDEN_DEFAULT = {
    "tunnel-flat": ({"tailscale": OLD_TAILSCALE}, "5ae39ae12b6b4f90e0d1b1bac54b963fdd45b7902c6a742b852e08ebc3f76610",
                    "aa415c32eb72ec8e93114d7ec92f7a667f6e579a7fc4392e98d00f2ea876bc51"),
    "direct-cluster": ({"profile": "direct", "hostnames": "cluster", "tailscale": {"enabled": False},
                        "public_address": {"ipv4": "192.0.2.10"}},
                       "02ad5c2dff7d5b9078afa4ffdd3e3e2efaf8ad8f3d8cf0b415ac66b5b7caf783",
                       "4b0e51a64d9181f56c6d22c36654f9940e5399e906c3b277829ea0e937e5fae5"),
    "tailnet": ({"profile": "tailnet", "tailscale": OLD_TAILSCALE}, "52447cfa51fe39c2dfbed4a3d2a65b1b580923453746f3721b7e950299265e00",
                "f076cd52ec2a0d4d8fe09cfb476d4bb1d1c5e72ff1d20706e7dcd6d920838559"),
}


@pytest.mark.parametrize("case", sorted(GOLDEN_DEFAULT))
def test_default_output_differs_from_before_sso_label_only_by_the_listed_fixes(case):
    import copy
    import hashlib
    import json

    from sk_estate import settings as settings_mod
    mut, want_roles, want_dump = GOLDEN_DEFAULT[case]
    raw = yaml.safe_load((HERE.parent / "templates/config-repo/starter/estate.yml.example").read_text())
    assert "label" not in raw["sso"]
    raw = copy.deepcopy(raw)
    raw.update(mut)
    s = settings_mod.normalize(raw)
    sec = {"cloudflare_api_token": "a", "cloudflare_acme_token": "b", "cloudflare_tunnel_token": "",
           "tailscale_auth_key": "c", "sksso_postgres_password": "p", "sksso_secret_key": "k",
           "sksso_bootstrap_password": "w", "sksso_bootstrap_token": "t"}
    rendered = instance.render_role_vaults(s, sec, [{"name": "hello.example.com", "visibility": "sso"}])
    digest = lambda v: hashlib.sha256(json.dumps(v, sort_keys=True).encode()).hexdigest()  # noqa: E731

    def leaves(v, path=()):
        if isinstance(v, dict):
            for k, x in v.items():
                yield from leaves(x, path + (k,))
        else:
            yield path, v

    assert digest(rendered) == GOLDEN_NOW[case]
    # Only the listed differences: undo ROLE_DIFF and ROLE_CHANGED and every byte is as before.
    before = copy.deepcopy(rendered)
    for (role, section, key), value in ROLE_DIFF.items():
        assert before[role][section].pop(key) is value
    for (role, section, key), (was, new) in ROLE_CHANGED.items():
        assert before[role][section][key] == new
        before[role][section][key] = was
    assert digest(before) == want_roles
    now, old = dict(leaves(rendered)), dict(leaves(before))
    assert {k: v for k, v in now.items() if old.get(k, object()) != v} == {
        **ROLE_DIFF, **{k: new for k, (_, new) in ROLE_CHANGED.items()}} and set(old) <= set(now)
    assert hashlib.sha256(settings_mod.dump(s).encode()).hexdigest() == want_dump


# ---- SE-27: the Cloudflare door is the default for a NEW estate; existing estates never change ----

def _se27_vaults(inst):
    g = lambda role, tier: kit.decrypt(inst / f"v1/ansible/{tier}/group_vars/prod/{role}-prod_vault.yml")[role]  # noqa: E731
    return {r: g(r, "core" if r in ("skfence", "sksec") else "optional")
            for r in ("skfence", "sksec", "skdoor", "skhostfw", "skapp")}


def test_a_new_estate_without_a_tailscale_block_is_the_cloudflare_door_alone(env):
    (env / "ts-key").unlink(missing_ok=True)
    inst, _ = run_init(env, tailscale={})
    est_text = (inst / "estate.yml").read_text()
    assert "\n  enabled: false\n" in est_text.split("tailscale:", 1)[1]  # written explicitly, never left implicit
    v = _se27_vaults(inst)
    assert v["skdoor"]["MODE"] == "tunnel"
    assert v["skdoor"]["HOSTS"] == [{"name": "sso.example.com", "visibility": "public"},
                                    {"name": "traefik.example.com", "visibility": "sso"}]  # admin pages behind the gate
    assert v["skfence"]["DASHBOARD_AUTH_MODE"] == "sso" and v["skfence"]["DASHBOARD_CLIENT_CIDRS"] == []
    assert v["skfence"]["PRIVATE_CLIENT_CIDRS"] == [] == v["skapp"]["PRIVATE_CLIENT_CIDRS"]
    assert v["skhostfw"] == {"PUBLIC_TCP_PORTS": [], "SSH_ALLOW_FROM": "any", "TAILNET_ENABLED": False}
    assert v["sksec"]["ALLOWLIST_CIDRS"] == instance.PRIVATE_RANGES  # no tailnet range is trusted
    assert kit.decrypt(inst / "secrets.vault.yml")["tailscale_auth_key"] == ""


def _old_default_estate(env):
    """An estate as `init` made it before SE-27: tunnel, Tailscale on by the old default (written explicitly)."""
    inst, _ = run_init(env)  # the testkit answers state enabled: true, the value the old default wrote
    est = yaml.safe_load((inst / "estate.yml").read_text())
    assert est["profile"] == "tunnel" and est["tailscale"]["enabled"] is True
    return inst


@pytest.mark.parametrize("ts_answers", [
    {},                                                                   # no tailscale block at all
    {"login": "authkey", "auth_key_file": "TS"},                          # an old answers file without enabled
])
def test_rerunning_init_on_an_existing_estate_keeps_tailscale_on(env, ts_answers):
    inst = _old_default_estate(env)
    before = kit.tree(inst)
    ts = {k: (str(env / "ts-key") if v == "TS" else v) for k, v in ts_answers.items()}
    _, rep = run_init(env, inst=inst, ref=None, tailscale=ts)
    assert kit.tree(inst) == before  # byte-identical: estate.yml, inventory and every role vault
    assert not any(s["changed"] for s in rep.steps)
    # an --update for another answer keeps it on too
    run_init(env, inst=inst, ref=None, update=True, tailscale=ts, acme_email="ops@example.com")
    est = yaml.safe_load((inst / "estate.yml").read_text())
    assert est["tailscale"]["enabled"] is True and est["acme_email"] == "ops@example.com"
    assert _se27_vaults(inst)["skhostfw"]["TAILNET_ENABLED"] is True


def test_switching_tailscale_off_on_an_existing_estate_is_explicit(env):
    inst = _old_default_estate(env)
    before = kit.tree(inst)
    with pytest.raises(EstateError) as exc:
        run_init(env, inst=inst, ref=None, tailscale={"enabled": False})
    assert exc.value.code == 65 and "tailscale.enabled" in str(exc.value) and kit.tree(inst) == before
    run_init(env, inst=inst, ref=None, update=True, tailscale={"enabled": False})
    assert yaml.safe_load((inst / "estate.yml").read_text())["tailscale"]["enabled"] is False


def test_an_existing_cloudflare_only_estate_stays_off(env):
    inst, _ = run_init(env, tailscale={})
    before = kit.tree(inst)
    run_init(env, inst=inst, ref=None, tailscale={})
    assert kit.tree(inst) == before


@pytest.mark.parametrize("over,needle", [
    ({"tailscale": {"auth_key_file": "TS"}}, "tailscale.auth_key_file"),
    ({"tailscale": {"login": "url"}}, "tailscale.login: url"),
    ({"tailscale": {}, "ssh": {"tailnet_only": True}}, "ssh.tailnet_only"),
])
def test_a_new_estate_with_tailscale_set_up_but_not_stated_is_refused(env, over, needle):
    over = {k: ({kk: (str(env / "ts-key") if vv == "TS" else vv) for kk, vv in v.items()} if isinstance(v, dict) else v)
            for k, v in over.items()}
    with pytest.raises(EstateError) as exc:
        run_init(env, **over)
    assert exc.value.code == 65 and needle in str(exc.value) and "tailscale.enabled: true" in exc.value.next_action
    assert not (env / "estate").exists()


def test_the_tailnet_profile_still_turns_tailscale_on_without_being_told(env):
    inst, _ = run_init(env, profile="tailnet", tailscale={"auth_key_file": str(env / "ts-key")})
    assert yaml.safe_load((inst / "estate.yml").read_text())["tailscale"]["enabled"] is True

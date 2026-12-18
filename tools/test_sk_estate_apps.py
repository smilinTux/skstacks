"""`sk-estate app add | list | secret set`, `status`, `reveal sso-admin-password` and `down`.

Same fake host as the doctor tests. No secret may reach argv, the output of a JSON run, or a log.
"""
from __future__ import annotations

import fcntl
import io
import json
import os
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sk_estate_doctor_testkit as dk  # noqa: E402
import sk_estate_testkit as kit  # noqa: E402
from sk_estate import EstateError, apps_cmd, status  # noqa: E402

IMG = "traefik/whoami:v1.12.0@sha256:" + "c" * 64


@pytest.fixture
def env(tmp_path, monkeypatch, capsys):
    return dk.install(tmp_path, monkeypatch, capsys)


def app_file(env, name):
    return yaml.safe_load((env.inst / "apps" / f"{name}.yml").read_text())


# ------------------------------------------------------------------ app add ----

def test_app_add_writes_a_valid_file_and_names_the_next_command(env):
    code, obj, _ = env.main("app", "add", "notes", "--image", IMG, "--port", "3000", "--visibility", "private", "--health", "/healthz",
                            "--hostname", "n")
    assert code == 0, obj
    assert app_file(env, "notes") == {"schema": 1, "name": "notes", "kind": "container", "image": IMG, "port": 3000,
                                      "visibility": "private", "hostname": "n", "health": "/healthz"}
    assert obj["app"]["host"] == "n.example.com" and obj["app"]["effective"] == "private"
    assert "sk-estate up --execute" in obj["next_action"]
    assert (env.inst / "apps" / "notes.yml").stat().st_mode & 0o777 == 0o644
    # the file validates with the framework's own schema, which `up` and `app list` use
    code, obj, _ = env.main("app", "list")
    assert code == 0 and "notes" in [a["name"] for a in obj["apps"]]


def test_app_add_defaults_to_sso_and_warns_about_a_missing_digest(env):
    code, obj, out = env.main("app", "add", "notes", "--image", "ghcr.io/me/notes:1.2.3", "--port", "80", json_out=False)
    assert code == 0 and app_file(env, "notes")["visibility"] == "sso"
    assert "no @sha256 digest" in out.out and "https://notes.example.com/ as sso" in out.out


def test_app_add_host_kind_prints_the_gateway_to_listen_on(env):
    code, obj, out = env.main("app", "add", "dev", "--kind", "host", "--port", "3000", json_out=False)
    assert code == 0 and dk.GATEWAY in out.out and "not on 127.0.0.1" in out.out
    d = app_file(env, "dev")
    assert d["kind"] == "host" and "image" not in d


@pytest.mark.parametrize("argv,needle", [
    (["--port", "80"], "--image is required"),
    (["--image", IMG], "--port is required"),
    (["--image", IMG, "--port", "eighty"], "must be a number"),
    (["--image", IMG, "--port", "80", "--kind", "vm"], "--kind"),
    (["--image", IMG, "--port", "80", "--kind", "host"], "--image is not allowed"),
])
def test_app_add_usage_errors_are_64(env, argv, needle):
    code, obj, _ = env.main("app", "add", "notes", *argv)
    assert code == 64 and needle in obj["error"]
    assert not (env.inst / "apps" / "notes.yml").exists()


@pytest.mark.parametrize("argv,needle", [
    (["--image", "ghcr.io/me/notes:latest", "--port", "80"], "latest"),
    (["--image", "ghcr.io/me/notes:3", "--port", "80"], "major-only"),
    (["--image", IMG, "--port", "70000"], "port"),
    (["--image", IMG, "--port", "80", "--visibility", "everyone"], "visibility"),
    (["--image", IMG, "--port", "80", "--health", "healthz"], "health"),
])
def test_app_add_refuses_what_the_framework_schema_refuses_and_writes_nothing(env, argv, needle):
    code, obj, _ = env.main("app", "add", "notes", *argv)
    assert code == 65 and needle in obj["error"]
    assert not (env.inst / "apps" / "notes.yml").exists()


def test_app_add_refuses_a_reserved_name_and_a_bad_name(env):
    assert env.main("app", "add", "sso", "--image", IMG, "--port", "80")[0] == 65
    assert env.main("app", "add", "Not_A_Name", "--image", IMG, "--port", "80")[0] == 65


def test_app_add_refuses_the_configured_sso_and_dashboard_labels(env):
    est = yaml.safe_load((env.inst / "estate.yml").read_text())
    est["sso"]["label"] = "mylogin"
    est["dashboard"]["label"] = "panel"
    (env.inst / "estate.yml").write_text(yaml.safe_dump(est, sort_keys=False))
    for name in ("mylogin", "panel"):
        assert env.main("app", "add", name, "--image", IMG, "--port", "80")[0] == 65
    assert env.main("app", "add", "other", "--hostname", "mylogin", "--image", IMG, "--port", "80")[0] == 65
    assert env.main("app", "add", "other", "--image", IMG, "--port", "80")[0] == 0


def test_app_add_will_not_overwrite_without_force(env):
    assert env.main("app", "add", "notes", "--image", IMG, "--port", "80")[0] == 0
    code, obj, _ = env.main("app", "add", "notes", "--image", IMG, "--port", "81")
    assert code == 64 and "--force" in obj["next_action"] and app_file(env, "notes")["port"] == 80
    assert env.main("app", "add", "notes", "--image", IMG, "--port", "81", "--force")[0] == 0
    assert app_file(env, "notes")["port"] == 81


def test_app_add_applies_the_estates_visibility_rules(tmp_path, monkeypatch, capsys):
    e = dk.install(tmp_path, monkeypatch, capsys, profile="tailnet")
    code, obj, _ = e.main("app", "add", "blog", "--image", IMG, "--port", "80", "--visibility", "public")
    assert code == 65 and "tailnet" in obj["error"].lower() and not (e.inst / "apps" / "blog.yml").exists()
    code, obj, _ = e.main("app", "add", "blog", "--image", IMG, "--port", "80")
    assert code == 0 and obj["app"]["effective"] == "private-sso"


def _cloudflare_only(tmp_path, monkeypatch, capsys):
    """A new estate made with the default answers (no tailscale block): the Cloudflare door alone."""
    e = dk.install(tmp_path, monkeypatch, capsys, tailscale={})
    p = e.inst / "estate.yml"
    d = yaml.safe_load(p.read_text())
    d.pop("private_client_cidrs", None)  # the testkit sets a stand-in range; a real new estate has none
    p.write_text(yaml.safe_dump(d, sort_keys=False))
    assert d["tailscale"]["enabled"] is False
    return e


@pytest.mark.parametrize("vis", ["private", "private-sso"])
def test_a_private_app_without_a_tailnet_is_refused_with_the_fix_and_nothing_is_written(tmp_path, monkeypatch, capsys, vis):
    e = _cloudflare_only(tmp_path, monkeypatch, capsys)
    code, obj, _ = e.main("app", "add", "vault", "--image", IMG, "--port", "80", "--visibility", vis)
    assert code == 65 and not (e.inst / "apps" / "vault.yml").exists()
    assert "tailscale.enabled: true" in obj["error"] and "visibility sso" in obj["error"]
    # the default visibility still works and stays behind the gate, never public
    code, obj, _ = e.main("app", "add", "blog", "--image", IMG, "--port", "80")
    assert code == 0 and obj["app"]["visibility"] == "sso" == obj["app"]["effective"]


def test_a_hand_written_private_app_without_a_tailnet_stops_list_and_up(tmp_path, monkeypatch, capsys):
    e = _cloudflare_only(tmp_path, monkeypatch, capsys)
    e.app("vault", visibility="private")
    code, obj, _ = e.main("app", "list")
    assert code == 65 and any("tailscale.enabled: true" in p for p in obj["problems"])
    code, obj, _ = e.main("up")
    assert code == 65 and "tailscale.enabled: true" in obj["error"]


def test_app_remove_deletes_only_the_file_and_names_the_next_command(env):
    assert env.main("app", "add", "notes", "--image", IMG, "--port", "80")[0] == 0
    before = {p.name for p in (env.inst / "apps").iterdir()}
    code, obj, _ = env.main("app", "remove", "notes")
    assert code == 0 and obj["app"] == {"name": "notes", "file": "apps/notes.yml", "removed": True,
                                         "secrets_purged": False}
    assert "up --execute" in obj["next_action"]
    assert {p.name for p in (env.inst / "apps").iterdir()} == before - {"notes.yml"}
    code, obj, _ = env.main("app", "list")
    assert code == 0 and "notes" not in [a["name"] for a in obj["apps"]]


@pytest.mark.parametrize("name,code", [("nonesuch", 65), ("Notes", 65), ("../estate", 64), ("a..b", 64), (".hidden", 64),
                                       ("a/b", 64), ("", 64), ("x" * 129, 64)])
def test_app_remove_refuses_an_unknown_or_bad_name_and_touches_nothing(env, name, code):
    tree = lambda: {k: v for k, v in kit.tree(env.inst).items() if k != ".sk-estate/lock"}  # noqa: E731
    before = tree()
    got, obj, _ = env.main("app", "remove", name)
    assert got == code and tree() == before


def test_app_remove_takes_out_an_invalid_file_that_blocks_up(env):
    (env.inst / "apps" / "My_App.yml").write_text("schema: 1\nname: My_App\nport: 80\n")
    assert env.main("app", "list")[0] == 65
    code, obj, _ = env.main("app", "remove", "My_App")
    assert code == 0 and not (env.inst / "apps" / "My_App.yml").exists()
    assert env.main("app", "list")[0] == 0


def test_app_remove_refuses_a_symlinked_app_file(env, tmp_path):
    target = tmp_path / "elsewhere.yml"
    target.write_text("keep me\n")
    (env.inst / "apps" / "link.yml").symlink_to(target)
    assert env.main("app", "remove", "link")[0] == 65
    assert target.read_text() == "keep me\n" and (env.inst / "apps" / "link.yml").is_symlink()


def test_app_remove_unblocks_up_after_a_private_app_without_a_tailnet(tmp_path, monkeypatch, capsys):
    e = _cloudflare_only(tmp_path, monkeypatch, capsys)
    e.app("vault", visibility="private")
    assert e.main("up")[0] == 65
    assert e.main("app", "remove", "vault")[0] == 0
    # the same gate `up` runs before it touches the host (up.run_up: ctx.apps()) now passes
    from sk_estate.steps.base import load_apps
    assert [a.name for a in load_apps(e.context())] == ["hello"]
    assert e.main("app", "list")[0] == 0


def test_app_add_waits_for_a_running_up(env):
    lock = env.inst / ".sk-estate" / "lock"
    lock.parent.mkdir(exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        code, obj, _ = env.main("app", "add", "notes", "--image", IMG, "--port", "80")
        assert code == 75 and not (env.inst / "apps" / "notes.yml").exists()
    finally:
        os.close(fd)


# ----------------------------------------------------------------- app list ----

def test_app_list_shows_every_app_with_its_effective_visibility(env):
    env.app("vault", visibility="private")
    code, obj, out = env.main("app", "list")
    assert code == 0
    rows = {a["name"]: a for a in obj["apps"]}
    assert rows["hello"]["effective"] == "sso" and rows["vault"]["url"] == "https://vault.example.com/"
    code, _, out = env.main("app", "list", json_out=False)
    assert "vault" in out.out and "private" in out.out


def test_app_list_with_no_apps(env):
    env.remove_app("hello")
    code, obj, out = env.main("app", "list", json_out=False)
    assert code == 0 and "no apps" in out.out


def test_app_list_reports_invalid_files_and_exits_65(env):
    (env.inst / "apps" / "bad.yml").write_text("name: bad\nimage: x:latest\nport: 80\n")
    (env.inst / "apps" / "worse.yml").write_text(": : :\n")
    code, obj, _ = env.main("app", "list")
    assert code == 65 and [a["name"] for a in obj["apps"]] == ["hello"] and len(obj["problems"]) >= 2
    assert obj["next_action"]


def test_app_list_accepts_the_flags_after_the_subcommand(env):
    code = dk.cli.main(["app", "list", "--instance", str(env.inst), "--json"])
    obj = json.loads(env.capsys.readouterr().out)
    assert code == 0 and obj["command"] == "app"


# ------------------------------------------------------------- secret set ----

def feed(monkeypatch, text):
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))


def stored(env):
    return kit.decrypt(env.inst / "secrets.vault.yml")


def test_secret_set_reads_stdin_and_stores_it_in_the_vault(env, monkeypatch):
    env.app("notes", secrets=["DB_PASSWORD"])
    feed(monkeypatch, "test-app-secret-not-real\n")
    code, obj, out = env.main("app", "secret", "set", "notes", "DB_PASSWORD")
    assert code == 0 and obj["app"] == {"name": "notes", "secret": "DB_PASSWORD", "changed": True}
    assert stored(env)["skapp"]["notes"]["DB_PASSWORD"] == "test-app-secret-not-real"  # the trailing newline is dropped
    assert "test-app-secret-not-real" not in out.out + out.err
    assert "sk-estate up --execute" in obj["next_action"]
    assert stored(env)["skapp"]["hello"] == {}  # the other secrets are kept


def test_secret_set_keeps_the_vault_header_and_every_other_key(env, monkeypatch):
    before = stored(env)
    env.app("notes", secrets=["A"])
    feed(monkeypatch, "v1-not-real")
    assert env.main("app", "secret", "set", "notes", "A")[0] == 0
    after = stored(env)
    assert {k: v for k, v in after.items() if k != "skapp"} == {k: v for k, v in before.items() if k != "skapp"}
    raw = (env.inst / "secrets.vault.yml").read_bytes()
    head = b"$ANSIBLE_VAULT;1.1;AES256\n"
    import base64
    assert base64.b64decode(raw[len(head):]).decode().startswith("# Source of truth for every secret")
    assert (env.inst / "secrets.vault.yml").stat().st_mode & 0o777 == 0o600


def test_secret_set_unchanged_value_is_reported(env, monkeypatch):
    env.app("notes", secrets=["A"])
    for want in (True, False):
        feed(monkeypatch, "same-not-real\n")
        _, obj, _ = env.main("app", "secret", "set", "notes", "A")
        assert obj["app"]["changed"] is want


def test_secret_set_never_takes_the_value_from_argv(env):
    env.app("notes", secrets=["A"])
    code, obj, out = env.main("app", "secret", "set", "notes", "A", "oops-not-real")
    assert code == 64 and stored(env)["skapp"].get("notes") is None


def test_secret_set_asks_without_echo_on_a_terminal(env, monkeypatch):
    env.app("notes", secrets=["A"])

    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(sys, "stdin", Tty(""))
    monkeypatch.setattr(apps_cmd.getpass, "getpass", lambda prompt: "typed-not-real")
    assert env.main("app", "secret", "set", "notes", "A")[0] == 0
    assert stored(env)["skapp"]["notes"]["A"] == "typed-not-real"


@pytest.mark.parametrize("text,code", [("", 64), ("\n", 64), ("a\0b", 64), ("x" * 70000, 64)])
def test_secret_set_refuses_an_empty_or_odd_value(env, monkeypatch, text, code):
    env.app("notes", secrets=["A"])
    feed(monkeypatch, text)
    assert env.main("app", "secret", "set", "notes", "A")[0] == code
    assert "notes" not in (stored(env).get("skapp") or {})


def test_secret_set_refuses_an_unknown_app_an_undeclared_name_a_host_app_and_a_bad_name(env, monkeypatch):
    feed(monkeypatch, "v-not-real")
    assert env.main("app", "secret", "set", "ghost", "A")[0] == 65
    env.app("notes", secrets=["A"])
    code, obj, _ = env.main("app", "secret", "set", "notes", "B")
    assert code == 65 and "secrets:" in obj["next_action"]
    assert env.main("app", "secret", "set", "notes", "lower")[0] == 64
    (env.inst / "apps" / "dev.yml").write_text(yaml.safe_dump({"schema": 1, "name": "dev", "kind": "host", "port": 3000}))
    assert env.main("app", "secret", "set", "dev", "A")[0] == 65


def test_app_without_a_subcommand_is_64(env):
    assert env.main("app")[0] == 64


# ------------------------------------------------------------------- reveal ----

def tty(monkeypatch, value=True):
    monkeypatch.setattr(status, "stdout_is_tty", lambda: value)


def test_reveal_refuses_unless_stdout_is_a_terminal(env, monkeypatch):
    tty(monkeypatch, False)
    code, obj, out = env.main("reveal", "sso-admin-password", json_out=False)
    assert code == 64 and "terminal" in out.err
    for v in kit.decrypt(env.inst / "secrets.vault.yml").values():
        if isinstance(v, str) and v:
            assert v not in out.out + out.err


def test_reveal_never_prints_in_json_mode_even_on_a_terminal(env, monkeypatch):
    tty(monkeypatch)
    code, obj, out = env.main("reveal", "sso-admin-password")
    pw = stored(env)["sksso_bootstrap_password"]
    assert pw and code == 64 and pw not in out.out + out.err and obj["ok"] is False


def test_reveal_prints_the_password_on_a_terminal_only(env, monkeypatch):
    tty(monkeypatch)
    code, _, out = env.main("reveal", "sso-admin-password", json_out=False)
    pw = stored(env)["sksso_bootstrap_password"]
    assert pw and len(pw) >= 16
    assert code == 0 and f"password: {pw}" in out.out and "akadmin" in out.out and pw not in out.err
    assert not env.world.calls  # nothing was run, and so nothing logged
    assert not (env.inst / ".sk-estate" / "runs").exists()


def test_reveal_only_knows_the_one_name(env):
    assert env.main("reveal", "something-else", json_out=False)[0] == 64


# ------------------------------------------------------------------- status ----

def test_status_reports_what_runs_how_to_sign_in_and_what_is_backed_up(env):
    code, obj, _ = env.main("status")
    assert code == 0 and obj["profile"] == "tunnel"
    hosts = {h["name"]: h for h in obj["hosts"]}
    assert hosts["sso.example.com"]["visibility"] == "public" and hosts["traefik.example.com"]["visibility"] == "private-sso"
    assert hosts["hello.example.com"] == {"name": "hello.example.com", "visibility": "sso", "url": "https://hello.example.com/"}
    assert {"name": "skfence-prod_traefik", "replicas": "1/1"} in obj["services"]
    assert obj["login"]["url"] == "https://sso.example.com/" and obj["login"]["username"] == "akadmin"
    assert "reveal sso-admin-password" in obj["login"]["password_hint"]
    assert obj["backups"]["offsite"] is False and "not_backed_up" in obj["backups"]


def test_status_has_no_secret_and_writes_nothing(env):
    before = kit.tree(env.inst)
    code, obj, out = env.main("status")
    text = out.out + out.err
    assert not [v for v in dk.upkit.all_secret_values(env.inst, Path(env.settings()["vault_password_file"])) if v in text]
    assert {k for k in kit.tree(env.inst) if k not in before} == set()


def test_status_in_the_tailnet_profile_says_sso_is_private(tmp_path, monkeypatch, capsys):
    e = dk.install(tmp_path, monkeypatch, capsys, profile="tailnet")
    _, obj, _ = e.main("status")
    assert {h["name"]: h["visibility"] for h in obj["hosts"]}["sso.example.com"] == "private"
    assert obj["login"]["network"] == "reach it over Tailscale"
    assert {h["name"]: h["visibility"] for h in obj["hosts"]}["hello.example.com"] == "private-sso"


def test_status_human_output(env):
    code, _, out = env.main("status", json_out=False)
    assert code == 0 and "What is running" in out.out and "What is backed up" in out.out and "https://hello.example.com/" in out.out


# --------------------------------------------------------------------- down ----

def test_down_without_execute_is_a_dry_run_that_removes_nothing(env):
    code, obj, _ = env.main("down")
    assert code == 0 and env.world.removed == []
    ids = [s["id"] for s in obj["steps"]]
    assert ids == ["app.hello", "door", "gate", "shield", "edge"]
    assert {s["status"] for s in obj["steps"]} == {"planned"}
    assert "down --execute" in obj["next_action"]


def test_down_execute_stops_the_stacks_in_order_and_keeps_the_data(env):
    data = env.world._path("/var/data/sksso-prod/database-dump/dump.sql")
    code, obj, out = env.main("down", "--execute")
    assert code == 0, obj
    assert env.world.removed == ["skapp-hello-prod", "skdoor-prod", "sksso-prod", "sksec-prod", "skfence-prod"]
    assert [s["status"] for s in obj["steps"]] == ["done"] * 5
    assert data.exists() and not env.world.services  # data kept, services gone
    assert not [c for c in env.world.calls if c[0][:3] == ["docker", "swarm", "leave"] or "nft" in c[0][0]]
    assert "up --execute" in obj["next_action"]
    st = json.loads((env.inst / ".sk-estate" / "state.json").read_text())
    assert "edge" not in st["steps"] and "apps" not in st["steps"] and "verify" not in st["steps"]
    assert "gate" not in st["steps"] and "edge.final" not in st["steps"]


def test_down_twice_finds_nothing_to_do(env):
    assert env.main("down", "--execute")[0] == 0
    code, obj, _ = env.main("down", "--execute")
    assert code == 0 and [s["status"] for s in obj["steps"]] == ["skipped"]
    assert obj["steps"][0]["id"] == "stacks"


def test_down_leaves_cloudflare_alone_without_the_flag_and_says_so(env):
    code, obj, out = env.main("down", "--execute", json_out=False)
    assert code == 0 and "--teardown-cloudflare" in out.out
    assert not env.world.playbook_calls()


def test_down_teardown_cloudflare_runs_the_skdoor_teardown_first(env):
    code, obj, _ = env.main("down", "--execute", "--teardown-cloudflare")
    assert code == 0, obj
    pb = env.world.playbook_calls("skdoor")
    assert len(pb) == 1 and "skdoor_state=absent" in pb[0]
    assert obj["steps"][0]["id"] == "cloudflare"
    assert not [a for a in pb[0] if "test-token-not-real" in a]


def test_down_teardown_dry_run_only_plans_it(env):
    code, obj, _ = env.main("down", "--teardown-cloudflare")
    assert code == 0 and obj["steps"][0]["status"] == "planned" and not env.world.playbook_calls()


def test_a_failing_teardown_stops_before_any_stack_is_removed(env):
    env.world.fail_playbook["skdoor"] = 2
    code, obj, _ = env.main("down", "--execute", "--teardown-cloudflare")
    assert code == 1 and env.world.removed == [] and obj["steps"][-1]["status"] == "failed"
    assert obj["next_action"]


def test_a_failing_stack_removal_is_exit_1_and_leaves_state_alone(env):
    env.world.rm_fails = True
    before = (env.inst / ".sk-estate" / "state.json").read_text()
    code, obj, _ = env.main("down", "--execute")
    assert code == 1 and "docker stack rm" in obj["steps"][-1]["detail"] and obj["next_action"]
    assert json.loads((env.inst / ".sk-estate" / "state.json").read_text()) == json.loads(before)


def test_down_only_removes_the_stacks_that_exist(env):
    env.world.stacks.discard("skdoor-prod")
    del env.world.services["skdoor-prod_cloudflared"]
    code, obj, _ = env.main("down", "--execute")
    assert code == 0 and "skdoor-prod" not in env.world.removed
    assert "door" not in [s["id"] for s in obj["steps"] if s["status"] == "done"]


def test_down_needs_the_lock(env):
    lock = env.inst / ".sk-estate" / "lock"
    lock.parent.mkdir(exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        code, obj, _ = env.main("down", "--execute")
        assert code == 75 and env.world.removed == []
    finally:
        os.close(fd)


def test_down_runs_in_its_own_run_directory_not_an_up_one(env, tmp_path):
    import argparse
    from sk_estate.state import State
    ctx = dk.REAL_MAKE_CONTEXT(argparse.Namespace(instance=str(env.inst)), env.settings(), State.load(env.inst), True, label="down")
    assert ctx.run_dir.name.endswith("-down") and "-up" not in ctx.run_dir.name
    assert dk.REAL_MAKE_CONTEXT(argparse.Namespace(instance=str(env.inst)), env.settings(), State.load(env.inst), True).run_dir.name.endswith("-up")


def test_down_keeps_the_firewall_tailnet_and_swarm_and_says_so(env):
    code, obj, out = env.main("down", "--execute", json_out=False)
    assert "kept: /var/data" in out.out and "host firewall" in out.out and "Swarm" in out.out
    assert "Swarm secrets of the removed stacks go with them" in out.out and "every Swarm secret" not in out.out
    assert env.world.nft_loaded and env.world.swarm == "active"


def test_loading_apps_refuses_an_existing_file_that_takes_the_login_label(env):
    from sk_estate import settings as settings_mod
    from sk_estate.steps.base import load_apps
    est = yaml.safe_load((env.inst / "estate.yml").read_text())
    est["sso"]["label"] = "mylogin"
    (env.inst / "estate.yml").write_text(yaml.safe_dump(est, sort_keys=False))
    (env.inst / "apps" / "mylogin.yml").write_text(yaml.safe_dump(
        {"schema": 1, "name": "mylogin", "kind": "container", "image": IMG, "port": 80, "visibility": "sso"}))
    ctx = env.context()
    with pytest.raises(EstateError) as exc:
        load_apps(ctx)
    assert "mylogin.example.com" in str(exc.value) and "login host" in str(exc.value)
    assert settings_mod.sso_host(ctx.settings) == "mylogin.example.com"


def test_app_remove_keeps_the_secrets_unless_asked(env, monkeypatch):
    env.app("notes", secrets=["DB_PASSWORD"])
    feed(monkeypatch, "test-app-secret-not-real\n")
    assert env.main("app", "secret", "set", "notes", "DB_PASSWORD")[0] == 0
    code, obj, _ = env.main("app", "remove", "notes")
    assert code == 0 and obj["app"]["secrets_purged"] is False
    assert stored(env)["skapp"]["notes"]["DB_PASSWORD"] == "test-app-secret-not-real"


def test_app_remove_purge_secrets_deletes_only_that_apps_slot(env, monkeypatch):
    env.app("notes", secrets=["DB_PASSWORD"])
    feed(monkeypatch, "test-app-secret-not-real\n")
    assert env.main("app", "secret", "set", "notes", "DB_PASSWORD")[0] == 0
    before = stored(env)
    code, obj, out = env.main("app", "remove", "notes", "--purge-secrets")
    assert code == 0 and obj["app"] == {"name": "notes", "file": "apps/notes.yml", "removed": True,
                                         "secrets_purged": True}
    after = stored(env)
    assert "notes" not in after["skapp"]
    before["skapp"].pop("notes")
    assert after == before  # every other key, the other apps' slots included, is kept
    assert "test-app-secret-not-real" not in out.out + out.err


def test_app_remove_purge_secrets_still_works_after_the_file_is_gone(env, monkeypatch):
    env.app("notes", secrets=["DB_PASSWORD"])
    feed(monkeypatch, "test-app-secret-not-real\n")
    assert env.main("app", "secret", "set", "notes", "DB_PASSWORD")[0] == 0
    assert env.main("app", "remove", "notes")[0] == 0
    code, obj, _ = env.main("app", "remove", "notes", "--purge-secrets")
    assert code == 0 and obj["app"]["removed"] is False and obj["app"]["secrets_purged"] is True
    assert "notes" not in stored(env)["skapp"]
    assert env.main("app", "remove", "notes", "--purge-secrets")[0] == 65  # nothing left to remove

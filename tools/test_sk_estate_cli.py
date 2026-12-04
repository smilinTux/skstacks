"""The command line: exit codes, --json shape, the subcommand registry and stubs."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sk_estate_testkit as kit  # noqa: E402
from sk_estate import cli, instance, preflight  # noqa: E402

SHIM = HERE / "sk-estate"
REF = "skstacks-v2.26.39"
SECRETS = ["test-token-not-real", "test-acme-token-not-real", "tskey-auth-not-real"]


@pytest.fixture
def root(monkeypatch, tmp_path):
    """Pretend to be root, fake ansible-vault on PATH, stub git and the venv."""
    kit.install_fake_vault(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("SK_ESTATE_INSTANCE", raising=False)
    monkeypatch.setattr(cli, "geteuid", lambda: 0)
    monkeypatch.setattr(instance, "default_hooks", lambda: kit.hooks())
    return tmp_path


def call(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.fixture
def inst(root, capsys):
    path = root / "estate"
    ans = kit.write_answers(root)
    code, _, err = call(capsys, "init", "--instance", str(path), "--answers", str(ans), "--framework-ref", REF)
    assert code == 0, err
    return path


def test_init_via_cli_human_output_never_shows_a_secret(root, capsys):
    ans = kit.write_answers(root)
    code, out, err = call(capsys, "init", "--instance", str(root / "e"), "--answers", str(ans), "--framework-ref", REF)
    assert code == 0 and "instance ready" in out and "secrets.vault.yml" in out
    sec = kit.decrypt(root / "e" / "secrets.vault.yml")
    for v in SECRETS + [sec["sksso_bootstrap_password"], sec["sksso_secret_key"]]:
        assert v not in out and v not in err


def test_init_json_shape_and_second_run(root, capsys):
    ans = kit.write_answers(root)
    argv = ["init", "--instance", str(root / "e"), "--answers", str(ans), "--framework-ref", REF, "--json"]
    code, out, _ = call(capsys, *argv)
    obj = json.loads(out)
    assert code == 0 and obj["tool"] == "sk-estate" and obj["command"] == "init" and obj["ok"] is True
    assert obj["exit_code"] == 0 and {s["id"] for s in obj["steps"]} >= {"secrets", "vaults", "framework"}
    assert any(s["changed"] for s in obj["steps"])
    code, out, _ = call(capsys, *argv)
    again = json.loads(out)
    assert code == 0 and not any(s["changed"] for s in again["steps"])
    assert all(v not in out for v in SECRETS)


def test_init_bad_answers_is_65_and_inline_secret_is_64(root, capsys):
    path = kit.write_answers(root, profile="mesh")
    assert call(capsys, "init", "--instance", str(root / "e"), "--answers", str(path), "--framework-ref", REF)[0] == 65
    raw = path.read_text() + "cloudflare_api_token: test-token-not-real\n"
    path.write_text(raw)
    code, out, err = call(capsys, "init", "--instance", str(root / "e"), "--answers", str(path), "--framework-ref", REF)
    assert code == 64 and "test-token-not-real" not in out + err


def test_init_without_answers_and_no_terminal_is_64(root, capsys, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    code, _, err = call(capsys, "init", "--instance", str(root / "e"))
    assert code == 64 and "--answers" in err


def test_init_bad_framework_ref_is_64(root, capsys):
    ans = kit.write_answers(root)
    assert call(capsys, "init", "--instance", str(root / "e"), "--answers", str(ans), "--framework-ref", "main")[0] == 64


def test_init_with_the_same_answers_and_a_changed_domain_is_65(root, inst, capsys):
    ans = kit.write_answers(root, domain="other.example.com")
    assert call(capsys, "init", "--instance", str(inst), "--answers", str(ans))[0] == 65
    assert call(capsys, "init", "--instance", str(inst), "--answers", str(ans), "--update")[0] == 0


# -------------------------------------------------------------- preflight ----

@pytest.fixture
def healthy(monkeypatch):
    monkeypatch.setattr(preflight, "HostFacts", kit.FakeHost)

    class CF:
        def __init__(self, token): pass
        def verify_token(self, a=""): return {"status": "active"}
        def find_zones(self, n): return [{"id": "z", "status": "active", "account": {"id": "a"}}]
        def list_dns_records(self, z, name=None, per_page=5): return []
        def list_tunnels(self, a): return []
    monkeypatch.setattr(preflight, "CloudflareRO", CF)
    return CF


def test_preflight_json_all_green(inst, healthy, capsys):
    code, out, _ = call(capsys, "preflight", "--instance", str(inst), "--json")
    obj = json.loads(out)
    assert code == 0 and obj["ok"] is True and obj["exit_code"] == 0 and obj["command"] == "preflight"
    assert obj["instance"] == str(inst) and obj["next_action"] is None and obj["needs_human"] is None
    assert obj["summary"]["fail"] == 0 and obj["summary"]["pass"] >= 18
    assert [c["id"] for c in obj["checks"]] == list(preflight.CHECKS)
    for c in obj["checks"]:
        assert set(c) == {"id", "status", "title", "detail", "next_action", "evidence"}
        assert c["status"] in ("pass", "warn", "fail", "skip")
    assert set(obj) >= {"tool", "version", "command", "instance", "ok", "exit_code", "summary", "checks", "steps",
                        "needs_human", "next_action"}
    assert sum(obj["summary"].values()) == len(obj["checks"])


def test_preflight_stdout_is_exactly_one_json_object(inst, healthy, capsys):
    _, out, _ = call(capsys, "preflight", "--instance", str(inst), "--json")
    assert json.loads(out) and out.strip().startswith("{") and out.strip().endswith("}")


def test_preflight_failure_exits_1_with_next_action(inst, healthy, monkeypatch, capsys):
    class Bad(kit.FakeHost):
        def __init__(self):
            super().__init__()
            self.release = {"ID": "debian", "VERSION_ID": "12"}
    monkeypatch.setattr(preflight, "HostFacts", Bad)
    code, out, _ = call(capsys, "preflight", "--instance", str(inst), "--json")
    obj = json.loads(out)
    assert code == 1 and obj["ok"] is False and obj["exit_code"] == 1 and obj["summary"]["fail"] == 1
    assert "Ubuntu 24.04" in obj["next_action"]


def test_preflight_warnings_alone_exit_0(inst, healthy, monkeypatch, capsys):
    class Low(kit.FakeHost):
        def __init__(self):
            super().__init__()
            self.cpus = 3
    monkeypatch.setattr(preflight, "HostFacts", Low)
    code, out, _ = call(capsys, "preflight", "--instance", str(inst), "--json")
    assert code == 0 and json.loads(out)["summary"]["warn"] == 1


def test_preflight_human_output_and_check_filter(inst, healthy, capsys):
    code, out, _ = call(capsys, "preflight", "--instance", str(inst), "--check", "os.supported", "--check", "cf.zone")
    assert code == 0 and "[pass] os.supported" in out and "cf.zone" in out and "cpu.count" not in out
    assert "summary: pass 2" in out


def test_preflight_unknown_check_is_64(inst, healthy, capsys):
    assert call(capsys, "preflight", "--instance", str(inst), "--check", "bogus")[0] == 64


def test_preflight_reads_the_cloudflare_tokens_from_the_vault(inst, monkeypatch, capsys):
    monkeypatch.setattr(preflight, "HostFacts", kit.FakeHost)
    tokens = []

    class CF:
        def __init__(self, token): tokens.append(token)
        def verify_token(self, a=""): return {"status": "active"}
        def find_zones(self, n): return [{"id": "z", "status": "active", "account": {"id": "a"}}]
        def list_dns_records(self, z, name=None, per_page=5): return []
        def list_tunnels(self, a): return []
    monkeypatch.setattr(preflight, "CloudflareRO", CF)
    code, out, err = call(capsys, "preflight", "--instance", str(inst), "--json")
    assert code == 0 and set(tokens) == {"test-token-not-real", "test-acme-token-not-real"}
    assert not any(t in out + err for t in tokens)


def test_preflight_with_the_wrong_vault_password_fails_the_cloudflare_checks_only(inst, healthy, root, capsys):
    (root / "etc" / "estate.vault-pass").write_text("")
    code, out, _ = call(capsys, "preflight", "--instance", str(inst), "--json")
    obj = json.loads(out)
    failed = {c["id"] for c in obj["checks"] if c["status"] == "fail"}
    assert code == 1 and failed and all(i.startswith(("cf.", "dns.")) for i in failed)


# --------------------------------------------------------- exit codes, stubs --

def test_no_instance_is_78(root, capsys):
    code, _, err = call(capsys, "preflight", "--instance", str(root / "nothing"))
    assert code == 78 and "sk-estate init" in err


def test_not_root_is_77_before_anything_else(root, monkeypatch, capsys):
    monkeypatch.setattr(cli, "geteuid", lambda: 1000)
    for argv in (["preflight"], ["init", "--answers", "x"], ["up"]):
        code, _, err = call(capsys, *argv, "--instance", str(root / "nothing"))
        assert code == 77 and "root" in err
    assert not (root / "nothing").exists()


def test_usage_errors_are_64(root, capsys):
    for argv in (["bogus"], ["preflight", "--nope"], [], ["init", "--update", "--wat"], ["app", "add"]):
        assert call(capsys, *argv)[0] == 64


def test_help_exits_zero(root, capsys):
    assert call(capsys, "--help")[0] == 0 and call(capsys, "preflight", "--help")[0] == 0


def test_instance_defaults_to_the_environment_then_srv_estate(root, monkeypatch):
    assert cli.build_parser().parse_args(["preflight"]).instance == "/srv/estate"
    monkeypatch.setenv("SK_ESTATE_INSTANCE", "/tmp/elsewhere")
    assert cli.build_parser().parse_args(["preflight"]).instance == "/tmp/elsewhere"


STUBS = [
    ["up"], ["up", "--execute", "--only", "edge", "--from", "gate"],
    ["doctor"], ["doctor", "--check", "gate.closed", "--no-outside"],
    ["status"], ["app", "list"], ["app", "add", "notes", "--image", "x", "--port", "80", "--force"],
    ["app", "secret", "set", "notes", "DB_PASSWORD"], ["down", "--execute", "--teardown-cloudflare"],
    ["reveal", "sso-admin-password"],
]


@pytest.mark.parametrize("argv", STUBS, ids=[" ".join(a) for a in STUBS])
def test_unimplemented_subcommands_exit_70_with_a_clear_json_error(inst, capsys, argv):
    code, out, _ = call(capsys, *argv, "--instance", str(inst), "--json")
    obj = json.loads(out)
    assert code == cli.NOT_IMPLEMENTED == 70
    assert obj["ok"] is False and obj["exit_code"] == 70 and obj["command"] == argv[0]
    assert "not implemented" in obj["next_action"]


def test_every_documented_subcommand_is_registered():
    assert list(cli.COMMANDS) == ["init", "preflight", "up", "doctor", "status", "app", "down", "reveal"]


def test_a_stub_needs_an_instance_like_any_other_command(root, capsys):
    assert call(capsys, "up", "--instance", str(root / "nope"))[0] == 78


def test_an_unexpected_exception_is_70_without_a_traceback_or_data(inst, healthy, monkeypatch, capsys):
    monkeypatch.setitem(cli.COMMANDS, "status", cli.Command(cli._no_args, lambda a: 1 / 0))
    code, out, err = call(capsys, "status", "--instance", str(inst))
    assert code == 70 and "ZeroDivisionError" in err and "Traceback" not in err


# ------------------------------------------------------------------ the shim --

@pytest.mark.skipif(os.geteuid() == 0, reason="needs a non-root user to see exit 77")
def test_the_shim_runs_the_package_and_refuses_non_root(tmp_path):
    res = subprocess.run([str(SHIM), "preflight", "--instance", str(tmp_path)], capture_output=True, text=True)
    assert res.returncode == 77 and "root" in res.stderr
    res = subprocess.run([str(SHIM), "--help"], capture_output=True, text=True)
    assert res.returncode == 0 and "preflight" in res.stdout and "reveal" in res.stdout
    res = subprocess.run([str(SHIM), "--bogus"], capture_output=True, text=True)
    assert res.returncode == 64


def test_the_shim_is_executable_and_minimal():
    assert os.access(SHIM, os.X_OK)
    assert "python3 -m sk_estate" in SHIM.read_text()


def test_stubs_exit_70_even_without_an_instance(root, capsys):
    for argv in (["up"], ["doctor"], ["status"], ["app", "list"], ["down"], ["reveal", "sso-admin-password"]):
        code, out, _ = call(capsys, *argv, "--instance", str(root / "none"), "--json")
        assert code == 70 and json.loads(out)["exit_code"] == 70

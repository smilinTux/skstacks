"""`sk-estate up`: step order, verification, resume, dry run, the lock, errors, JSON, and no secret anywhere.

The host is a FakeWorld (tools/sk_estate_up_testkit.py): nothing here touches this machine,
a docker daemon, Cloudflare or a tailnet.
"""
from __future__ import annotations

import fcntl
import json
import os
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sk_estate_testkit as kit  # noqa: E402
import sk_estate_up_testkit as upkit  # noqa: E402
from sk_estate import EstateError, cli, instance, preflight, up  # noqa: E402
from sk_estate.state import State  # noqa: E402
from sk_estate.steps import STEP_IDS, build_steps  # noqa: E402
from sk_estate.steps.base import Context, Redactor  # noqa: E402

REF = "skstacks-v2.26.39"
SECRETS = ["test-token-not-real", "test-acme-token-not-real", "tskey-auth-not-real"]
ORDER = list(STEP_IDS)
EVERY_STEP = ["preflight", "host.packages", "controller", "render", "docker", "swarm", "datadir", "tailnet",
              "firewall", "edge", "shield", "gate", "gate.admin", "edge.final", "door", "apps", "verify"]


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += max(s, 0.001)


class Env:
    def __init__(self, tmp: Path, capsys, monkeypatch):
        self.tmp, self.capsys, self.mp = tmp, capsys, monkeypatch
        self.inst = tmp / "estate"
        self.host = tmp / "host"
        self.fw = upkit.make_framework(tmp / "fw")
        self.clock = Clock()
        self.checks = [preflight.CheckResult("os.supported", "pass", "ok")]
        self.environ: dict = {}
        self.redactor = Redactor()
        self.world: upkit.FakeWorld | None = None

    def init(self, **over):
        ans = kit.write_answers(self.tmp, **over)
        code = cli.main(["init", "--instance", str(self.inst), "--answers", str(ans), "--framework-ref", REF])
        self.capsys.readouterr()
        assert code == 0
        self.edit_estate(private_client_cidrs=["198.51.100.0/24"])  # a documentation range stands for the tailnet
        self.mp.setenv("SK_ESTATE_FRAMEWORK_ROOT", str(self.fw))
        (self.host / "etc").mkdir(parents=True, exist_ok=True)
        (self.host / "etc/os-release").write_text('ID=ubuntu\nVERSION_ID="24.04"\nVERSION_CODENAME=noble\n')
        self.world = upkit.FakeWorld(host_root=self.host, instance=self.inst)
        self.world.redact = self.redactor
        self.mp.setattr(up, "make_context", self._factory)
        return self

    def _factory(self, args, settings, state, execute):
        run_dir = Path(args.instance) / ".sk-estate" / "runs" / f"t{len(list((Path(args.instance) / '.sk-estate').glob('runs/*')))}-{'up' if execute else 'plan'}"
        run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.world.command_log = run_dir / "commands.log"
        return Context(instance=Path(args.instance), settings=settings, state=state, runner=self.world, redact=self.redactor,
                       run_dir=run_dir, execute=execute, host_root=self.host, framework=self.fw, environ=self.environ,
                       clock=self.clock.now, sleep=self.clock.sleep, run_preflight=lambda ctx: self.checks,
                       console=bool(getattr(args, "console", False)), getppid=lambda: 999999, proc_root=self.tmp / "proc",
                       build_venv=lambda inst: False, hostname=lambda: "web-01")

    def up(self, *argv, execute=True):
        args = ["up", "--instance", str(self.inst), "--json"] + (["--execute"] if execute else []) + list(argv)
        code = cli.main(args)
        out = self.capsys.readouterr()
        obj = json.loads(out.out) if out.out.strip().startswith("{") else None
        self.last = [(s["id"], s["status"], s["detail"]) for s in (obj or {}).get("steps", []) if s["status"] in ("failed",)]
        if os.environ.get("UPDBG") and self.last:
            print("UP FAILED", code, self.last, out.err)
        return code, obj, out

    def steps(self, obj) -> dict:
        return {s["id"]: s for s in obj["steps"]}

    def state(self) -> dict:
        return json.loads((self.inst / ".sk-estate" / "state.json").read_text())

    def edit_estate(self, **kv):
        p = self.inst / "estate.yml"
        d = yaml.safe_load(p.read_text())
        d.update(kv)
        p.write_text(yaml.safe_dump(d, sort_keys=False))

    def app(self, name, **fields):
        data = {"name": name, "image": "traefik/whoami:v1.12.0@sha256:" + "a" * 64, "port": 80, "visibility": "sso"}
        data.update(fields)
        (self.inst / "apps" / f"{name}.yml").write_text(yaml.safe_dump(data))


@pytest.fixture
def env(tmp_path, monkeypatch, capsys):
    kit.install_fake_vault(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("SK_ESTATE_INSTANCE", raising=False)
    monkeypatch.setattr(cli, "geteuid", lambda: 0)
    monkeypatch.setattr(instance, "default_hooks", lambda: kit.hooks())
    return Env(tmp_path, capsys, monkeypatch).init()


def mutating(argv):
    exe = Path(argv[0]).name
    if exe == "apt-get" and argv[1] == "install":
        return True
    if exe == "docker" and argv[1:3] == ["swarm", "init"]:
        return True
    return exe == "ansible-playbook" and "--version" not in argv


# ------------------------------------------------------------ the step list --

def test_steps_are_the_design_list_in_order():
    assert [s.id for s in build_steps()] == EVERY_STEP == list(STEP_IDS)


def test_playbooks_run_in_the_design_order_tailnet_and_firewall_before_the_edge(env):
    code, obj, _ = env.up()
    assert code == 0, obj
    order = [Path(next(x for x in a if x.endswith("-prod.yml"))).name for a in env.world.playbook_calls()]
    assert order == ["deploy_sktailnet-prod.yml", "deploy_skhostfw-prod.yml", "deploy_skfence-prod.yml",
                     "deploy_sksec-prod.yml", "deploy_sksso-prod.yml", "deploy_skfence-prod.yml",
                     "deploy_skdoor-prod.yml", "deploy_skapp-prod.yml"]


def test_execute_on_a_blank_host_reaches_a_healthy_estate(env):
    code, obj, out = env.up()
    assert code == 0 and obj["ok"] is True and obj["command"] == "up"
    st = env.steps(obj)
    assert list(st) == EVERY_STEP
    assert all(s["status"] in ("done", "changed") and s["verified"] for s in st.values()), st
    assert st["docker"]["changed"] and st["swarm"]["changed"] and st["gate"]["changed"]
    w = env.world
    assert w.docker_version and w.swarm == "active" and w.nft_loaded
    assert {"skfence-prod_traefik", "sksec-prod_crowdsec", "sksso-prod_server", "skdoor-prod_cloudflared",
            "skapp-hello-prod_app"} <= set(w.services)
    assert (env.host / "var/data/config").is_dir()
    state = env.state()
    assert all(state["steps"][i]["status"] == "done" and state["steps"][i]["fingerprint"].startswith("sha256:")
               for i in EVERY_STEP if i in state["steps"])
    assert state["facts"]["tailnet_ipv4"] == "198.51.100.77" and state["pending_human"] is None
    assert obj["next_action"] and "doctor" in obj["next_action"]


def test_second_run_reports_no_changes_and_runs_nothing(env):
    assert env.up()[0] == 0
    before = len(env.world.calls)
    code, obj, _ = env.up()
    assert code == 0 and obj["changes"] == 0
    assert not any(s["changed"] for s in obj["steps"])
    assert not [a for a in env.world.names()[before:] if mutating(a)]
    st = env.steps(obj)
    assert st["edge"]["status"] == "skipped" and st["gate"]["status"] == "skipped" and st["apps"]["status"] == "skipped"
    assert st["preflight"]["status"] == "done" and st["verify"]["status"] == "done"


def test_a_killed_run_resumes_where_it_stopped(env):
    env.world.kill_on = "sksso"
    with pytest.raises(upkit.Killed):
        env.up()
    env.capsys.readouterr()
    state = env.state()
    assert state["steps"]["edge"]["status"] == "done" and state["steps"]["shield"]["status"] == "done"
    assert state["steps"]["gate"]["attempts"] == 1 and state["steps"]["gate"]["status"] != "done"
    assert "door" not in state["steps"]
    env.world.kill_on = None
    ran_before = len(env.world.playbook_calls())
    code, obj, _ = env.up()
    assert code == 0, obj
    st = env.steps(obj)
    assert st["edge"]["status"] == "skipped" and st["shield"]["status"] == "skipped" and st["tailnet"]["status"] == "skipped"
    assert st["gate"]["status"] == "changed" and st["door"]["status"] in ("changed", "done")
    roles = [Path(next(x for x in a if x.endswith("-prod.yml"))).name for a in env.world.playbook_calls()[ran_before:]]
    assert roles == ["deploy_sksso-prod.yml", "deploy_skfence-prod.yml", "deploy_skdoor-prod.yml", "deploy_skapp-prod.yml"]
    assert env.state()["steps"]["gate"]["attempts"] == 2


def test_state_is_saved_after_every_step_so_a_kill_loses_at_most_one(env):
    env.world.kill_on = "skdoor"
    with pytest.raises(upkit.Killed):
        env.up()
    env.capsys.readouterr()
    done = {i for i, r in env.state()["steps"].items() if r["status"] == "done"}
    assert done == set(EVERY_STEP[:EVERY_STEP.index("door")])


def test_an_unfinished_state_file_is_never_half_written(env):
    env.up()
    leftovers = [p.name for p in (env.inst / ".sk-estate").iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []
    assert oct((env.inst / ".sk-estate" / "state.json").stat().st_mode & 0o777) == "0o600"


# ------------------------------------------------------------------ dry run --

def test_dry_run_is_the_default_and_changes_nothing(env):
    vault_before = kit.tree(env.inst)
    code, obj, out = env.up(execute=False)
    assert code == 0 and obj["execute"] is False
    assert not [a for a in env.world.names() if mutating(a)]
    assert not (env.inst / ".sk-estate" / "state.json").exists()
    assert kit.tree(env.inst / "v1") == {k[3:]: v for k, v in vault_before.items() if k.startswith("v1/")}
    st = env.steps(obj)
    assert st["docker"]["status"] == "planned" and st["gate"]["status"] == "planned" and st["door"]["status"] == "planned"
    assert obj["next_action"] and "--execute" in obj["next_action"]
    assert sorted(str(p.relative_to(env.host)) for p in env.host.rglob("*")) == ["etc", "etc/os-release"]


def test_dry_run_writes_only_redacted_diffs_into_the_run_directory(env):
    code, obj, _ = env.up(execute=False)
    plan = Path(obj["run_dir"]) / "plan"
    diffs = sorted(p.name for p in plan.glob("*.diff"))
    assert "skdoor.diff" in diffs
    text = "".join(p.read_text() for p in plan.glob("*.diff"))
    sec = kit.decrypt(env.inst / "secrets.vault.yml")
    for v in [sec["sksso_postgres_password"], sec["sksso_bootstrap_password"], *SECRETS]:
        assert v not in text
    assert "<redacted>" in text
    assert oct(plan.stat().st_mode & 0o777) == "0o700"


def test_dry_run_after_a_full_run_shows_nothing_to_do(env):
    env.up()
    code, obj, out = env.up(execute=False)
    assert code == 0
    assert not [s for s in obj["steps"] if s["status"] == "planned"]
    assert obj["next_action"] is None


def test_dry_run_human_output_lists_every_step(env, capsys):
    code = cli.main(["up", "--instance", str(env.inst)])
    out = capsys.readouterr().out
    assert code == 0 and "dry run: nothing was changed" in out
    for sid in EVERY_STEP:
        assert f"] {sid}:" in out


def test_dry_run_preflight_failure_stops_the_plan_with_exit_1(env):
    env.checks = [preflight.CheckResult("net.outbound", "fail", "x", "github.com unreachable", "open outbound HTTPS")]
    code, obj, _ = env.up(execute=False)
    st = env.steps(obj)
    assert code == 1 and st["preflight"]["status"] == "failed" and st["host.packages"]["status"] == "pending"
    assert "open outbound HTTPS" in obj["next_action"]


# ------------------------------------------------------ selection (--only/--from) --

def test_only_runs_just_those_steps(env):
    code, obj, _ = env.up("--only", "datadir", "--only", "render")
    st = env.steps(obj)
    assert code == 0
    assert st["datadir"]["status"] in ("changed", "done") and st["render"]["status"] in ("changed", "done")
    assert st["docker"]["status"] == "skipped" and "not selected" in st["docker"]["detail"]
    assert env.world.docker_version is None


def test_from_runs_that_step_and_everything_after_it(env):
    env.up()
    env.world.calls.clear()
    code, obj, _ = env.up("--from", "door")
    st = env.steps(obj)
    assert code == 0
    assert st["gate"]["status"] == "skipped" and "not selected" in st["gate"]["detail"]
    assert st["door"]["status"] == "skipped" and "already done" in st["door"]["detail"]


def test_unknown_step_id_and_only_with_from_are_usage_errors(env):
    for argv in (["--only", "nope"], ["--from", "nope"], ["--only", "edge", "--from", "gate"]):
        code, obj, out = env.up(*argv)
        assert code == 64
        assert obj["ok"] is False and obj["next_action"]


# ------------------------------------------------------------- resumability --

def test_a_verification_failure_names_the_step_and_the_next_action_and_resume_continues(env):
    env.world.curl_override[("sso.example.com", "/-/health/live/")] = (503, "")
    code, obj, out = env.up()
    st = env.steps(obj)
    assert code == 1 and obj["ok"] is False
    assert st["gate"]["status"] == "failed" and "did not verify" in st["gate"]["detail"] and "503" in st["gate"]["detail"]
    assert "--from" in st["gate"]["next_action"] or "gate" in st["gate"]["next_action"]
    assert st["gate.admin"]["status"] == "pending" and st["door"]["status"] == "pending"
    assert obj["next_action"] == st["gate"]["next_action"]
    state = env.state()
    assert state["steps"]["gate"]["status"] == "failed" and "503" in state["steps"]["gate"]["last_error"]
    assert state["steps"]["shield"]["status"] == "done"
    del env.world.curl_override[("sso.example.com", "/-/health/live/")]
    code, obj, _ = env.up()
    st = env.steps(obj)
    assert code == 0 and st["gate"]["status"] in ("changed", "done") and st["shield"]["status"] == "skipped"


def test_a_failed_playbook_names_the_log_and_the_resume_command(env):
    env.world.fail_playbook["skfence"] = 2
    code, obj, _ = env.up()
    edge = env.steps(obj)["edge"]
    assert code == 1 and edge["status"] == "failed"
    assert "the skfence deploy failed" in edge["detail"] and "exit 2" in edge["detail"]
    assert "edge.log" in edge["next_action"] and "--from edge" in edge["next_action"]
    assert (Path(obj["run_dir"]) / "edge.log").exists()


def test_changing_an_app_reruns_apps_and_door_but_not_the_edge(env):
    env.up()
    env.app("hello", visibility="public", health="/")
    env.world.calls.clear()
    code, obj, _ = env.up()
    st = env.steps(obj)
    assert code == 0
    assert st["edge"]["status"] == "skipped" and st["gate"]["status"] == "skipped"
    assert st["door"]["status"] in ("changed", "done") and st["apps"]["status"] in ("changed", "done")
    ran = [Path(next(x for x in a if x.endswith("-prod.yml"))).name for a in env.world.playbook_calls()]
    assert ran == ["deploy_skdoor-prod.yml", "deploy_skapp-prod.yml"]


def test_deleting_the_state_file_redoes_everything_safely(env):
    env.up()
    (env.inst / ".sk-estate" / "state.json").unlink()
    code, obj, _ = env.up()
    assert code == 0 and all(s["status"] in ("done", "changed") for s in obj["steps"])


def test_a_corrupt_state_file_is_65_and_says_how_to_recover(env):
    (env.inst / ".sk-estate").mkdir(exist_ok=True)
    (env.inst / ".sk-estate" / "state.json").write_text("{not json")
    code, obj, out = env.up()
    assert code == 65 and "state file" in obj["error"] and "mv" in obj["next_action"]


def test_the_framework_commit_is_part_of_every_fingerprint(env):
    env.up()
    env.world.calls.clear()
    orig = env.world._dispatch

    def other_commit(a, e, i):
        return upkit.Proc(0, "feedbee\n") if a[0] == "git" else orig(a, e, i)

    env.mp.setattr(env.world, "_dispatch", other_commit)
    code, obj, _ = env.up()
    assert code == 0 and env.steps(obj)["edge"]["status"] in ("done", "changed")


# --------------------------------------------------------------------- lock --

def test_a_second_execute_while_one_runs_exits_75_and_changes_nothing(env):
    lock = env.inst / ".sk-estate" / "lock"
    lock.parent.mkdir(exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    os.write(fd, b"pid 4242")
    try:
        code, obj, out = env.up()
        assert code == 75 and "holds the lock" in out.err + obj["error"] and "pid 4242" in obj["error"]
        assert obj["next_action"]
        code, _, _ = env.up(execute=False)  # a dry run also refuses while an execute holds the lock
        assert code == 75
    finally:
        os.close(fd)
    assert not [a for a in env.world.names() if mutating(a)]
    assert env.up()[0] == 0  # released: the next run goes through


def test_two_dry_runs_may_overlap_but_not_with_an_execute(env):
    lock = env.inst / ".sk-estate" / "lock"
    lock.parent.mkdir(exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_SH)
    try:
        assert env.up(execute=False)[0] == 0
        assert env.up()[0] == 75
    finally:
        os.close(fd)


def test_the_lock_is_released_when_a_run_dies(env):
    env.world.kill_on = "skfence"
    with pytest.raises(upkit.Killed):
        env.up()
    env.capsys.readouterr()
    env.world.kill_on = None
    assert env.up()[0] == 0


# ---------------------------------------------------------------- human steps --

def test_a_pending_tailnet_login_is_exit_75_with_the_url(env):
    env.world.tailnet_login_needed = True
    code, obj, _ = env.up()
    assert code == 75 and obj["ok"] is False
    assert obj["needs_human"] == {"kind": "tailscale_login", "url": "https://login.example.invalid/a/abc"}
    st = env.steps(obj)
    assert st["tailnet"]["status"] == "pending" and "login.example.invalid" in st["tailnet"]["next_action"]
    assert st["firewall"]["status"] == "pending" and st["docker"]["status"] in ("changed", "done")
    assert env.state()["pending_human"]["kind"] == "tailscale_login"
    env.world.tailnet_login_needed = False
    code, obj, _ = env.up()
    assert code == 0 and obj["needs_human"] is None and env.state()["pending_human"] is None


# ---------------------------------------------------------------- the steps --

def test_swarm_init_advertises_the_default_route_address(env):
    env.up()
    init = next(a for a in env.world.names() if a[:3] == ["docker", "swarm", "init"])
    assert init == ["docker", "swarm", "init", "--advertise-addr", "192.0.2.10"]


def test_swarm_init_passes_the_default_addr_pool_when_set(env):
    env.edit_estate(swarm={"default_addr_pool": "198.18.0.0/16"})
    env.up()
    init = next(a for a in env.world.names() if a[:3] == ["docker", "swarm", "init"])
    assert init[-2:] == ["--default-addr-pool", "198.18.0.0/16"]


def test_a_multi_node_swarm_is_refused_with_what_to_do(env):
    env.world.docker_version, env.world.docker_enabled, env.world.swarm = "27.3.1", True, "active"
    env.world.packages |= {"ca-certificates", "curl", "gnupg", "git", "python3-venv", "python3-yaml", "nftables", "logrotate"}
    orig = env.world._dispatch

    def two_nodes(a, e, i):
        if a[:2] == ["docker", "info"] and "json .Swarm" in a[-1]:
            return upkit.Proc(0, json.dumps({"LocalNodeState": "active", "ControlAvailable": True, "Nodes": 3}))
        return orig(a, e, i)

    env.mp.setattr(env.world, "_dispatch", two_nodes)
    code, obj, _ = env.up()
    sw = env.steps(obj)["swarm"]
    assert code == 1 and sw["status"] == "failed" and "multi-node" in sw["detail"] and "single-node" in sw["next_action"]


def test_docker_install_checks_the_published_signing_key_before_trusting_it(env):
    env.world.docker_key_fpr = "0" * 40
    code, obj, _ = env.up()
    d = env.steps(obj)["docker"]
    assert code == 1 and d["status"] == "failed" and "signing key" in d["detail"]
    assert not (env.host / "etc/apt/keyrings/docker.asc").exists()
    assert not (env.host / "etc/apt/sources.list.d/docker.sources").exists()
    assert env.world.docker_version is None


def test_docker_uses_the_vendor_repo_for_this_release(env):
    env.up()
    src = (env.host / "etc/apt/sources.list.d/docker.sources").read_text()
    assert "URIs: https://download.docker.com/linux/ubuntu" in src and "Suites: noble" in src and "Architectures: amd64" in src
    installs = [a for a in env.world.names() if a[:2] == ["apt-get", "install"]]
    assert any("docker-ce" in a for a in installs)


def test_packages_that_are_present_are_not_reinstalled(env):
    env.world.packages |= {"ca-certificates", "curl", "gnupg", "git", "python3-venv", "python3-yaml", "nftables", "logrotate"}
    env.up()
    pkg_installs = [a for a in env.world.names() if a[:2] == ["apt-get", "install"] and "git" in a]
    assert pkg_installs == []


def test_the_gate_is_checked_with_curl_k_and_resolve_to_loopback(env):
    env.up()
    gate = [a for a in env.world.names() if a[0] == "curl" and "--resolve" in a and "sso.example.com/-/health/live/" in a[-1]]
    assert gate and all("-sk" in a and "sso.example.com:443:127.0.0.1" in a for a in gate)


def test_gate_admin_runs_ak_shell_with_the_script_on_stdin_and_no_secret(env):
    env.up()
    calls = [c for c in env.world.calls if c[0][:2] == ["docker", "exec"] and "ak" in c[0]]
    add = next(c for c in calls if '"mode": "add"' in " ".join(c[0]))
    assert add[0][-2:] == ["ak", "shell"] and "-i" in add[0]
    cfg = json.loads(next(x for x in add[0] if x.startswith("SKESTATE_ADMIN=")).split("=", 1)[1])
    assert cfg == {"mode": "add", "group": "skadmin", "user": "akadmin"}
    assert "group.users.add(user)" in add[3]
    sec = kit.decrypt(env.inst / "secrets.vault.yml")
    assert sec["sksso_bootstrap_password"] not in " ".join(add[0]) + add[3]


def test_gate_admin_waits_for_the_blueprint_then_succeeds(env):
    env.world.ak_replies = ["waiting (group 'skadmin' is not in Authentik yet)", "waiting (user 'akadmin' does not exist yet)"]
    code, obj, _ = env.up()
    assert code == 0 and env.steps(obj)["gate.admin"]["status"] in ("changed", "done")


def test_gate_admin_refusal_is_not_retried(env):
    env.world.ak_replies = ["refused (user 'akadmin' is inactive)"]
    code, obj, _ = env.up()
    ga = env.steps(obj)["gate.admin"]
    assert code == 1 and ga["status"] == "failed" and "refused" in ga["detail"] and "gate.admin" in ga["next_action"]


def test_gate_admin_uses_a_configured_admin_group(env):
    env.edit_estate(overrides={"sksso": {"FORWARD_AUTH_ADMIN_GROUP": "owners"}})
    env.up()
    calls = [c for c in env.world.calls if c[0][:2] == ["docker", "exec"] and "ak" in c[0]]
    assert any('"group": "owners"' in " ".join(c[0]) for c in calls)


def fence_deploys(env) -> list[bool]:
    return [bool(v.get("CROWDSEC_ENABLED")) for role, _app, v in env.world.deploy_log if role == "skfence"]


def test_edge_is_first_deployed_without_crowdsec_and_edge_final_turns_it_on(env):
    env.up()
    assert fence_deploys(env) == [False, True]  # the first install is the only time CrowdSec is off
    final = kit.decrypt(env.inst / "v1/ansible/core/group_vars/prod/skfence-prod_vault.yml")["skfence"]
    assert final["CROWDSEC_ENABLED"] is True and final["SKAPP_ROUTES_ENABLED"] is True
    assert env.state()["steps"]["edge"]["status"] == "done"


def test_deleting_the_state_file_never_turns_crowdsec_off_on_a_live_estate(env):
    env.up()
    env.world.deploy_log.clear()
    (env.inst / ".sk-estate" / "state.json").unlink()
    assert env.up()[0] == 0
    deploys = fence_deploys(env)
    assert len(deploys) == 2 and all(deploys)


def test_a_new_framework_commit_never_turns_crowdsec_off(env):
    env.up()
    env.world.deploy_log.clear()
    orig = env.world._dispatch
    env.mp.setattr(env.world, "_dispatch", lambda a, e, i: upkit.Proc(0, "feedbee\n") if a[0] == "git" else orig(a, e, i))
    assert env.up()[0] == 0
    deploys = fence_deploys(env)
    assert len(deploys) == 2 and all(deploys)


def test_an_override_change_redeploys_the_edge_with_crowdsec_still_on(env):
    env.up()
    env.world.deploy_log.clear()
    env.edit_estate(overrides={"skfence": {"GZIP_COMPRESS": True}})
    assert env.up()[0] == 0
    deploys = fence_deploys(env)
    assert deploys and all(deploys)


def test_a_live_edge_that_names_the_bouncer_is_enough_even_with_no_state_and_a_stale_vault(env):
    env.up()
    env.world.deploy_log.clear()
    (env.inst / ".sk-estate" / "state.json").unlink()
    vault = env.inst / "v1/ansible/core/group_vars/prod/skfence-prod_vault.yml"
    data = kit.decrypt(vault)
    data["skfence"]["CROWDSEC_ENABLED"] = False
    vault.write_bytes(b"$ANSIBLE_VAULT;1.1;AES256\n" + __import__("base64").b64encode(yaml.safe_dump(data).encode()))
    assert env.up()[0] == 0
    assert all(fence_deploys(env))


def test_a_failed_edge_final_keeps_the_vault_on_so_a_rerun_of_edge_stays_on(env):
    env.world.bouncer_state = "none"
    assert env.up()[0] == 1
    env.world.deploy_log.clear()
    env.world.bouncer_state = "fresh"
    assert env.up("--from", "edge")[0] == 0
    assert all(fence_deploys(env))


def test_second_run_keeps_crowdsec_on_without_redeploying_the_edge(env):
    env.up()
    env.world.calls.clear()
    code, obj, _ = env.up()
    assert code == 0 and env.world.playbook_calls("skfence") == []
    assert kit.decrypt(env.inst / "v1/ansible/core/group_vars/prod/skfence-prod_vault.yml")["skfence"]["CROWDSEC_ENABLED"] is True


def test_edge_final_fails_until_the_bouncer_has_pulled(env):
    env.world.bouncer_state = "none"
    code, obj, _ = env.up()
    ef = env.steps(obj)["edge.final"]
    assert code == 1 and ef["status"] == "failed" and "no bouncer named traefik" in ef["detail"]
    assert "--from edge.final" in ef["next_action"]


def test_a_stale_bouncer_pull_fails_edge_final(env):
    env.world.bouncer_state = "stale"
    code, obj, _ = env.up()
    assert code == 1 and "more than twice its 60s interval" in env.steps(obj)["edge.final"]["detail"]


def test_a_bouncer_with_another_name_does_not_count(env):
    env.world.bouncer_state = "wrong_name"
    code, obj, _ = env.up()
    assert code == 1 and "found: other" in env.steps(obj)["edge.final"]["detail"]


def test_a_traefik_restart_on_a_new_address_does_not_make_the_bouncer_look_stale(env):
    # CrowdSec keeps the old `traefik` row and registers the new plugin instance as `traefik@<ip>`.
    env.world.bouncer_state = "renamed"
    code, obj, _ = env.up()
    assert code == 0 and env.steps(obj)["edge.final"]["status"] != "failed"


def test_both_traefik_rows_stale_still_fails_edge_final(env):
    env.world.bouncer_state = "renamed_stale"
    code, obj, _ = env.up()
    assert code == 1 and "more than twice its 60s interval" in env.steps(obj)["edge.final"]["detail"]


def test_a_fresh_unrelated_bouncer_does_not_hide_stale_traefik_rows(env):
    env.world.bouncer_state = "other_fresh"
    code, obj, _ = env.up()
    assert code == 1 and "more than twice its 60s interval" in env.steps(obj)["edge.final"]["detail"]


def test_the_bouncer_interval_follows_the_sksec_override(env):
    env.edit_estate(overrides={"sksec": {"BOUNCER_UPDATE_INTERVAL_SECONDS": 7200}})
    env.world.bouncer_state = "stale"
    assert env.up()[0] == 0


def test_edge_fails_when_traefik_never_comes_up(env):
    orig = env.world._dispatch

    def never(a, e, i):
        if a[:3] == ["docker", "service", "ls"]:
            return upkit.Proc(0, "")
        return orig(a, e, i)

    env.mp.setattr(env.world, "_dispatch", never)
    code, obj, _ = env.up()
    e = env.steps(obj)["edge"]
    assert code == 1 and e["status"] == "failed" and "skfence-prod_traefik missing" in e["detail"]


def test_firewall_refuses_a_change_that_would_cut_the_session(env):
    env.edit_estate(ssh={"tailnet_only": True})
    env.environ["SSH_CONNECTION"] = "203.0.113.9 50000 192.0.2.10 22"
    code, obj, _ = env.up()
    fw = env.steps(obj)["firewall"]
    assert code == 1 and fw["status"] == "failed" and "cut it" in fw["detail"] and "tailnet" in fw["next_action"]
    assert env.world.playbook_calls("skhostfw") == []


def test_firewall_allows_a_session_that_reached_the_servers_tailnet_address(env):
    env.edit_estate(ssh={"tailnet_only": True})
    env.environ["SSH_CONNECTION"] = "203.0.113.9 50000 198.51.100.77 22"  # the client address is irrelevant
    assert env.up()[0] == 0


def test_firewall_refuses_when_the_session_port_is_not_the_allowed_one(env):
    env.environ["SSH_CONNECTION"] = "203.0.113.9 50000 192.0.2.10 2222"
    code, obj, _ = env.up()
    assert code == 1 and "2222" in env.steps(obj)["firewall"]["detail"]


def _fake_proc(env, pid, ppid, ssh=None):
    d = env.tmp / "proc" / str(pid)
    d.mkdir(parents=True)
    (d / "status").write_text(f"Name: x\nPPid:\t{ppid}\n")
    (d / "environ").write_bytes(b"A=1\0" + (f"SSH_CONNECTION={ssh}".encode() + b"\0" if ssh else b""))


def test_under_sudo_the_session_is_found_in_an_ancestors_environment(env):
    env.edit_estate(ssh={"tailnet_only": True})
    _fake_proc(env, 999999, 5000)                      # sudo: env_reset dropped it
    _fake_proc(env, 5000, 4000, "203.0.113.9 50000 192.0.2.10 22")   # the login shell kept it
    code, obj, _ = env.up()
    assert code == 1 and "cut it" in env.steps(obj)["firewall"]["detail"]  # found, and it was not on the tailnet
    _fake_proc(env, 4000, 1)
    (env.tmp / "proc" / "5000" / "environ").write_bytes(b"SSH_CONNECTION=203.0.113.9 50000 198.51.100.77 22\0")
    assert env.up()[0] == 0


def test_no_session_at_all_with_tailnet_only_is_refused_unless_console(env):
    env.edit_estate(ssh={"tailnet_only": True})
    code, obj, _ = env.up()
    fw = env.steps(obj)["firewall"]
    assert code == 1 and "no SSH session could be found" in fw["detail"] and "--console" in fw["next_action"]
    assert env.world.playbook_calls("skhostfw") == []
    assert env.up("--console")[0] == 0


def test_no_session_with_ssh_open_to_anyone_is_not_a_reason_to_refuse(env):
    assert env.up()[0] == 0


def test_firewall_verification_compares_the_live_table_to_the_rule_file(env):
    env.world.nft_matches_file = False
    code, obj, _ = env.up()
    fw = env.steps(obj)["firewall"]
    assert code == 1 and "differs" in fw["detail"] and "skhostfw.nft" in fw["detail"]


def test_a_rule_file_that_nft_rejects_fails_the_step(env):
    env.world.unshare_mode = "nft_error"
    code, obj, _ = env.up()
    fw = env.steps(obj)["firewall"]
    assert code == 1 and "nft rejects" in fw["detail"] and "syntax error" in fw["detail"]


@pytest.mark.parametrize("mode,words", [("missing", "unshare is not installed"), ("denied", "does not allow a network namespace")])
def test_a_missing_unshare_or_a_denied_namespace_is_a_visible_warning_not_a_pass(env, mode, words):
    env.world.unshare_mode = mode
    code, obj, _ = env.up()
    fw = env.steps(obj)["firewall"]
    assert code == 0 and fw["status"] in ("changed", "done")
    assert "WARNING" in fw["detail"] and words in fw["detail"] and "not checked" in fw["detail"]
    assert any(words in w for w in obj["warnings"])


def test_firewall_and_tailnet_are_skipped_when_disabled(env):
    env.edit_estate(profile="direct", tailscale={"enabled": False}, firewall={"enabled": False},
                    public_address={"ipv4": "192.0.2.50", "ipv6": ""})
    code, obj, _ = env.up()
    st = env.steps(obj)
    assert code == 0 and st["tailnet"]["status"] == "skipped" and "tailscale.enabled" in st["tailnet"]["detail"]
    assert st["firewall"]["status"] == "skipped"
    assert env.world.playbook_calls("sktailnet") == [] and env.world.playbook_calls("skhostfw") == []


# ---------------------------------------------------------------- door, apps --

def test_door_vault_carries_the_apps_at_their_effective_visibility_and_the_tailnet_address(env):
    env.app("notes", visibility="private")
    env.app("blog", visibility="public")
    code, obj, _ = env.up()
    assert code == 0, obj
    door = kit.decrypt(env.inst / "v1/ansible/optional/group_vars/prod/skdoor-prod_vault.yml")["skdoor"]
    hosts = {h["name"]: h["visibility"] for h in door["HOSTS"]}
    assert hosts["hello.example.com"] == "sso" and hosts["notes.example.com"] == "private" and hosts["blog.example.com"] == "public"
    assert door["PRIVATE_ADDRESS_V4"] == "198.51.100.77"


def test_tailnet_profile_turns_sso_apps_private_sso_through_app_schema(env):
    env.edit_estate(profile="tailnet", hostnames="flat")
    code, obj, _ = env.up()
    assert code == 0, obj
    door = kit.decrypt(env.inst / "v1/ansible/optional/group_vars/prod/skdoor-prod_vault.yml")["skdoor"]
    assert {h["name"]: h["visibility"] for h in door["HOSTS"]}["hello.example.com"] == "private-sso"


def test_visibility_and_hostnames_come_from_app_schema_not_from_a_copy(env):
    seen = []
    mod = env.world and __import__("sk_estate.framework", fromlist=["x"])
    real = mod.load_app_schema

    def spy(root=None):
        m = real(root)
        orig_eff, orig_fq = m.effective_visibility, m.fqdn
        m.effective_visibility = lambda *a: (seen.append(("eff", a)) or ("public", None))
        m.fqdn = lambda *a, **k: (seen.append(("fqdn", a)) or "forced.example.com")
        return m

    env.mp.setattr(mod, "load_app_schema", spy)
    env.up(execute=False)
    assert any(k == "eff" for k, _ in seen) and any(k == "fqdn" for k, _ in seen)
    # and what the spy returned is what the plan used
    plan = (Path(sorted((env.inst / ".sk-estate" / "runs").glob("*"))[-1]) / "plan" / "skdoor.diff").read_text()
    assert "forced.example.com" in plan and "public" in plan


def test_an_invalid_app_file_is_exit_65_naming_the_file(env):
    (env.inst / "apps" / "broken.yml").write_text("name: broken\n")
    code, obj, out = env.up()
    assert code == 65 and "apps/broken.yml" in obj["error"] and "port: required" in obj["error"]
    assert not [a for a in env.world.names() if mutating(a)]


def test_a_visibility_the_estate_cannot_enforce_is_65(env):
    env.edit_estate(profile="direct", tailscale={"enabled": False}, firewall={"enabled": True},
                    public_address={"ipv4": "192.0.2.50", "ipv6": ""}, private_client_cidrs=[])
    env.app("notes", visibility="private")
    code, obj, _ = env.up()
    assert code == 65 and "apps/notes.yml" in obj["error"] and "PRIVATE_CLIENT_CIDRS" in obj["error"]


def test_a_private_app_that_answers_a_non_tailnet_client_fails_the_apps_step(env):
    env.app("notes", visibility="private")
    env.world.curl_override["notes.example.com"] = (200, "")
    code, obj, _ = env.up()
    a = env.steps(obj)["apps"]
    assert code == 1 and a["status"] == "failed" and "reachable from outside the tailnet" in a["detail"]


def test_an_sso_app_must_redirect_to_the_gate(env):
    env.world.curl_override[("hello.example.com", "/")] = (200, "")
    code, obj, _ = env.up()
    a = env.steps(obj)["apps"]
    assert code == 1 and "want a redirect to sso.example.com" in a["detail"]


def test_a_removed_app_file_removes_its_stack(env):
    env.app("old")
    assert env.up()[0] == 0
    (env.inst / "apps" / "old.yml").unlink()
    code, obj, _ = env.up()
    assert code == 0
    removal = [a for a in env.world.playbook_calls("skapp") if "skapp_state=absent" in a]
    assert len(removal) == 1 and "skapp_app=old" in removal[0]
    assert "skapp-old-prod_app" not in env.world.services and "skapp-hello-prod_app" in env.world.services


def test_host_apps_need_a_listening_port(env):
    (env.inst / "apps" / "hello.yml").unlink()
    (env.inst / "apps" / "tool.yml").write_text(yaml.safe_dump({"name": "tool", "kind": "host", "port": 9999, "visibility": "public", "health": "/h"}))
    env.world.curl_override[("tool.example.com", "/h")] = (200, "")
    code, obj, _ = env.up()
    assert code == 1 and "nothing is listening on port 9999" in env.steps(obj)["apps"]["detail"]


def test_door_without_a_tailnet_address_for_a_private_name_says_what_to_run(env):
    assert env.up()[0] == 0
    env.app("notes", visibility="private")
    st = env.state()
    st["facts"].pop("tailnet_ipv4"), st["facts"].pop("tailnet_ipv6")
    (env.inst / ".sk-estate" / "state.json").write_text(json.dumps(st))
    (env.host / "var/lib/sktailnet/facts.json").unlink()
    code, obj, _ = env.up("--only", "door")
    d = env.steps(obj)["door"]
    assert code == 1 and "tailnet address" in d["detail"] and "--from tailnet" in d["next_action"]


def test_door_reports_cloudflare_drift_from_the_plan(env):
    env.world.cf_status = {"errors": [], "status": {"tunnel": {"status": "healthy"}, "ingress_matches": False, "dns": []}}
    code, obj, _ = env.up()
    d = env.steps(obj)["door"]
    assert code == 1 and "ingress differs" in d["detail"]


def test_the_cloudflare_token_reaches_the_status_check_by_environment_only(env):
    env.up()
    cf = [c for c in env.world.calls if "status" in c[0] and any("cf_api.py" in x for x in c[0])]
    assert cf and all(c[2].get("CF_API_TOKEN") == "test-token-not-real" for c in cf)
    assert all("test-token-not-real" not in " ".join(c[0]) for c in cf)


# ------------------------------------------------------- framework and roles --

def test_a_framework_without_a_role_is_69_and_names_it(env):
    (env.fw / "v1/ansible/optional/skdoor/deploy_skdoor-prod.yml").unlink()
    code, obj, _ = env.up()
    assert code == 69 and "skdoor" in obj["error"] and "framework_ref" in obj["next_action"]
    assert not [a for a in env.world.names() if mutating(a)]


def test_selecting_other_steps_does_not_need_every_role(env):
    (env.fw / "v1/ansible/optional/skdoor/deploy_skdoor-prod.yml").unlink()
    assert env.up("--only", "datadir")[0] == 0


def test_the_real_app_schema_validates_the_starter_sample_and_feeds_the_door(env):
    assert upkit.REAL_SCHEMA.is_file()
    code, obj, _ = env.up()
    assert code == 0, obj
    door = kit.decrypt(env.inst / "v1/ansible/optional/group_vars/prod/skdoor-prod_vault.yml")["skdoor"]
    assert {h["name"]: h["visibility"] for h in door["HOSTS"]}["hello.example.com"] == "sso"


# ------------------------------------------------------------------ secrets --

def _every_secret(env) -> list[str]:
    sec = kit.decrypt(env.inst / "secrets.vault.yml")
    return SECRETS + [v for k, v in sec.items() if isinstance(v, str) and len(v) >= 6]


def test_no_secret_reaches_an_argument_vector(env):
    env.app("notes", visibility="private")
    (env.inst / "apps" / "notes.yml").write_text(yaml.safe_dump({"name": "notes", "image": "traefik/whoami:v1.12.0@sha256:" + "a" * 64,
                                                                  "port": 80, "secrets": ["DB_PASSWORD"]}))
    env.up()
    secrets = _every_secret(env)
    for argv, _, _, _ in env.world.calls:
        text = " ".join(argv)
        for s in secrets:
            assert s not in text, argv[:3]


def test_the_vault_password_goes_by_file_and_no_sk_estate_secret_variable_reaches_a_child(env, monkeypatch):
    monkeypatch.setenv("SK_ESTATE_CLOUDFLARE_API_TOKEN", "test-token-not-real")
    monkeypatch.setenv("SK_ESTATE_TAILSCALE_AUTH_KEY", "tskey-auth-not-real")
    env.up()
    pw = str(env.inst.parent / "etc" / "estate.vault-pass")
    for argv, keys, values, _ in env.world.calls:
        if Path(argv[0]).name == "ansible-playbook" and "--version" not in argv:
            assert argv[argv.index("--vault-password-file") + 1] == pw
            assert f"skstacks_vault_dir={env.inst / 'v1/ansible'}" in argv
        assert not [k for k in keys if k.startswith("SK_ESTATE_") and ("TOKEN" in k or "KEY" in k)]
        assert "tskey-auth-not-real" not in values.values()


def test_playbook_output_that_echoes_a_secret_is_masked_everywhere(env):
    sec = kit.decrypt(env.inst / "secrets.vault.yml")
    leaked = sec["sksso_postgres_password"]
    env.world.play_output["skfence"] = f"debug: password={leaked}\n"
    env.world.fail_playbook["skfence"] = 2
    code, obj, out = env.up()
    blob = out.out + out.err + json.dumps(obj)
    assert code == 1 and leaked not in blob
    for p in (env.inst / ".sk-estate").rglob("*"):
        if p.is_file():
            assert leaked not in p.read_text(errors="ignore"), p
    assert "<redacted>" in (Path(obj["run_dir"]) / "edge.log").read_text()


def test_no_secret_in_output_json_state_or_run_files(env):
    env.up()
    out = env.capsys.readouterr()
    env.up(execute=False)
    out2 = env.capsys.readouterr()
    code = cli.main(["up", "--instance", str(env.inst), "--execute"])
    human = env.capsys.readouterr()
    blob = out.out + out.err + out2.out + out2.err + human.out + human.err
    for p in (env.inst / ".sk-estate").rglob("*"):
        if p.is_file() and p.suffix != "" or p.name == "lock":
            pass
    files = "".join(p.read_text(errors="ignore") for p in (env.inst / ".sk-estate").rglob("*") if p.is_file())
    for s in _every_secret(env):
        assert s not in blob and s not in files


def test_run_directory_and_logs_are_private(env):
    code, obj, _ = env.up()
    run = Path(obj["run_dir"])
    assert oct(run.stat().st_mode & 0o777) == "0o700"
    for f in run.glob("*.log"):
        assert oct(f.stat().st_mode & 0o777) == "0o600", f


# ------------------------------------------------------------ cli and output --

def test_up_without_an_instance_is_78(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "geteuid", lambda: 0)
    code = cli.main(["up", "--instance", str(tmp_path / "none")])
    assert code == 78 and "sk-estate init" in capsys.readouterr().err


def test_up_is_no_longer_a_stub():
    assert cli.COMMANDS["up"].run is cli._run_up and cli.COMMANDS["up"].needs_instance is True


def test_json_has_the_documented_shape(env):
    code, obj, out = env.up()
    assert out.out.count("\n") > 3 and out.out.strip().startswith("{") and out.out.strip().endswith("}")
    assert {"tool", "version", "command", "instance", "ok", "exit_code", "summary", "checks", "steps", "needs_human",
            "next_action"} <= set(obj)
    assert obj["tool"] == "sk-estate" and obj["checks"] == [] and obj["needs_human"] is None
    for s in obj["steps"]:
        assert set(s) == {"id", "status", "changed", "verified", "detail", "next_action"}
        assert s["status"] in ("planned", "skipped", "done", "changed", "failed", "pending")
    assert obj["summary"]["fail"] == 0 and obj["summary"]["pass"] >= 10


def test_human_output_for_a_failure_goes_to_stderr_with_the_next_action(env, capsys):
    env.world.fail_playbook["sksec"] = 4
    code = cli.main(["up", "--instance", str(env.inst), "--execute"])
    out = capsys.readouterr()
    assert code == 1 and "[failed ] shield" in out.out and "--from shield" in out.out + out.err


def test_state_unit_roundtrip_and_corruption(tmp_path):
    (tmp_path / ".sk-estate").mkdir()
    s = State.load(tmp_path)
    s.started("edge")
    s.mark_done("edge", "sha256:x", "2026-12-04T00:00:00Z")
    s.facts["tailnet_ipv4"] = "198.51.100.1"
    s.save("2026-12-04T00:00:01Z")
    again = State.load(tmp_path)
    assert again.is_current("edge", "sha256:x") and not again.is_current("edge", "sha256:y")
    assert again.step("edge")["attempts"] == 1 and again.facts["tailnet_ipv4"] == "198.51.100.1"
    (tmp_path / ".sk-estate" / "state.json").write_text(json.dumps({"schema": 99, "steps": {}}))
    with pytest.raises(EstateError) as exc:
        State.load(tmp_path)
    assert exc.value.code == 65


def test_the_ak_shell_script_adds_idempotently_and_reports_each_state(monkeypatch):
    import types
    from sk_estate.authentik import admin_script

    class QS:
        def __init__(self, items): self.items = items
        def first(self): return self.items[0] if self.items else None
        def exists(self): return bool(self.items)

    class User:
        def __init__(self, active=True): self.is_active, self.pk = active, 1

    def run(cfg, group, user):
        added = []
        grp = types.SimpleNamespace(users=types.SimpleNamespace(filter=lambda **k: QS([user] if user in members else []),
                                                                add=lambda u: added.append(u)))
        members = list(group or [])
        models = types.ModuleType("authentik.core.models")
        models.Group = types.SimpleNamespace(objects=types.SimpleNamespace(filter=lambda **k: QS([grp] if group is not None else [])))
        models.User = types.SimpleNamespace(objects=types.SimpleNamespace(filter=lambda **k: QS([user] if user else [])))
        for name in ("authentik", "authentik.core"):
            monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
        monkeypatch.setitem(sys.modules, "authentik.core.models", models)
        monkeypatch.setenv("SKESTATE_ADMIN", json.dumps(cfg))
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), pytest.raises(SystemExit):
            exec(compile(admin_script(), "add_admin.py", "exec"), {})
        return buf.getvalue().strip(), added

    u = User()
    add = {"mode": "add", "group": "skadmin", "user": "akadmin"}
    assert run(add, [], u) == ("admin: ok (added)", [u])
    assert run(add, [u], u) == ("admin: ok (already a member)", [])
    assert run(add, None, u)[0].startswith("admin: waiting (group")
    assert run(add, [], None)[0].startswith("admin: waiting (user")
    assert run(add, [], User(active=False))[0].startswith("admin: refused")
    assert run({**add, "mode": "query"}, [u], u)[0] == "admin: member"
    assert run({**add, "mode": "query"}, [], u)[0] == "admin: absent"


# ------------------------------------------- review round: guards and hardening --

def test_only_and_from_cannot_skip_a_security_step_that_is_not_done(env):
    for argv in (["--only", "gate"], ["--from", "gate"], ["--only", "door"], ["--only", "apps"]):
        code, obj, _ = env.up(*argv)
        assert code == 64 and "has not completed" in obj["error"] and "--from" in obj["next_action"], argv
    assert not [a for a in env.world.names() if mutating(a)]
    assert env.up("--only", "datadir")[0] == 0           # nothing security-related comes before it


def test_selecting_the_security_steps_too_is_allowed_and_done_ones_do_not_block(env):
    assert env.up("--from", "tailnet", "--only", "edge")[0] == 64  # both flags stay exclusive
    env.up()
    assert env.up("--only", "door")[0] == 0
    assert env.up("--from", "apps")[0] == 0


def test_a_disabled_security_step_does_not_block(env):
    env.edit_estate(profile="direct", tailscale={"enabled": False}, firewall={"enabled": False},
                    public_address={"ipv4": "192.0.2.50", "ipv6": ""}, private_client_cidrs=[])
    code, obj, _ = env.up("--only", "edge")
    assert code == 0


def test_the_instance_lock_stays_held_by_a_surviving_child(env, tmp_path):
    import signal
    import subprocess
    lock = up.Lock(env.inst, exclusive=True)
    lock.__enter__()
    from sk_estate.steps.base import Runner
    runner = Runner(lambda t: t, None, lock_fd=lock.fd)
    # a child that outlives its parent, like ansible-playbook after `kill -9` of sk-estate
    res = runner._exec(["sh", "-c", "sleep 30 >/dev/null 2>&1 & echo $!"], None, None, 30, None, None)
    pid = int(res.out.strip())
    try:
        lock.__exit__()                                  # the parent is gone
        with pytest.raises(EstateError) as exc:
            up.Lock(env.inst, exclusive=True).__enter__()
        assert exc.value.code == 75
    finally:
        os.kill(pid, signal.SIGKILL)
        subprocess.run(["sh", "-c", "sleep 0.3"])
    with up.Lock(env.inst, exclusive=True):
        pass


def test_a_child_does_not_hold_the_lock_when_none_was_passed(env):
    import signal
    from sk_estate.steps.base import Runner
    lock = up.Lock(env.inst, exclusive=True)
    lock.__enter__()
    res = Runner(lambda t: t, None)._exec(["sh", "-c", "sleep 30 >/dev/null 2>&1 & echo $!"], None, None, 30, None, None)
    pid = int(res.out.strip())
    try:
        lock.__exit__()
        with up.Lock(env.inst, exclusive=True):
            pass
    finally:
        os.kill(pid, signal.SIGKILL)


def test_run_logs_never_hold_a_secret_even_when_the_step_is_killed_midway(tmp_path):
    from sk_estate.steps.base import Redactor, Runner
    red = Redactor()
    red.add_tree({"k": "super-secret-value-not-real"})
    runner = Runner(red)
    log = tmp_path / "step.log"
    code = ("import sys,time;print('password=super-secret-value-not-real',flush=True);"
            "print('second line',flush=True);time.sleep(30)")
    res = runner.run([sys.executable, "-c", code], timeout=2, log_path=log)   # the timeout kills it mid-step
    text = log.read_text()
    assert res.rc == 124 and "super-secret-value-not-real" not in text and "<redacted>" in text and "second line" in text


def test_run_logs_are_redacted_while_streaming_not_only_at_the_end(tmp_path):
    from sk_estate.steps.base import Redactor, Runner
    import threading
    import time
    red = Redactor()
    red.add_tree(["leaky-token-value-not-real"])
    log = tmp_path / "s.log"
    code = "import time;print('t=leaky-token-value-not-real',flush=True);time.sleep(3)"
    t = threading.Thread(target=lambda: Runner(red).run([sys.executable, "-c", code], timeout=20, log_path=log))
    t.start()
    seen = ""
    for _ in range(40):
        time.sleep(0.2)
        seen = log.read_text() if log.exists() else ""
        if seen:
            break
    assert "leaky-token-value-not-real" not in seen and "<redacted>" in seen   # while the child still runs
    t.join()


def test_ak_shell_traceback_fails_fast_instead_of_waiting(env):
    env.world.ak_traceback = True
    t0 = env.clock.t
    code, obj, _ = env.up()
    ga = env.steps(obj)["gate.admin"]
    assert code == 1 and ga["status"] == "failed" and "ak shell failed" in ga["detail"] and "Traceback" in ga["detail"]
    assert env.clock.t - t0 < 300                                   # simulated time: it did not wait 600 s


def test_an_active_swarm_with_another_address_pool_is_a_warning(env):
    env.edit_estate(swarm={"default_addr_pool": "198.18.0.0/16"})
    env.world.docker_version, env.world.docker_enabled, env.world.swarm = "27.3.1", True, "active"
    env.world.packages |= {"ca-certificates", "curl", "gnupg", "git", "python3-venv", "python3-yaml", "nftables", "logrotate"}
    code, obj, _ = env.up()
    sw = env.steps(obj)["swarm"]
    assert code == 0 and "WARNING" in sw["detail"] and "198.18.0.0/16" in sw["detail"]


def test_a_replicated_job_that_completed_counts_as_healthy(env):
    from sk_estate.steps.base import service_replicas
    env.world.services["jobs_x"] = (0, 1)
    orig = env.world._dispatch
    env.mp.setattr(env.world, "_dispatch", lambda a, e, i: upkit.Proc(0, "jobs_x 0/1 (1/1 completed)\nweb 1/1\n")
                   if a[:3] == ["docker", "service", "ls"] else orig(a, e, i))
    ctx = env._factory(argparse_ns(env), {}, None, False)
    assert service_replicas(ctx) == {"jobs_x": (1, 1), "web": (1, 1)}


def argparse_ns(env):
    import argparse
    return argparse.Namespace(instance=str(env.inst))


def test_docker_from_the_distro_is_refused_rather_than_installed_over(env):
    env.world.packages.add("docker.io")
    code, obj, _ = env.up()
    d = env.steps(obj)["docker"]
    assert code == 1 and "docker.io" in d["detail"] and "apt-get remove" in d["next_action"]
    assert env.world.docker_version is None


def test_init_update_takes_the_instance_lock(env, tmp_path, capsys):
    env.mp.delenv("SK_ESTATE_FRAMEWORK_ROOT")  # init copies the sample app from the real checkout
    ans = kit.write_answers(tmp_path)
    lock = up.Lock(env.inst, exclusive=True)
    lock.__enter__()
    try:
        code = cli.main(["init", "--instance", str(env.inst), "--answers", str(ans), "--framework-ref", REF, "--update"])
        assert code == 75 and "holds the lock" in capsys.readouterr().err
    finally:
        lock.__exit__()
    assert cli.main(["init", "--instance", str(env.inst), "--answers", str(ans), "--framework-ref", REF, "--update"]) == 0


def test_the_state_directory_is_synced_after_the_rename(tmp_path, monkeypatch):
    calls = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (calls.append(os.fstat(fd).st_mode), real(fd)))
    (tmp_path / ".sk-estate").mkdir()
    State.load(tmp_path).save("2026-12-04T00:00:00Z")
    import stat
    assert any(stat.S_ISDIR(m) for m in calls) and any(stat.S_ISREG(m) for m in calls)


def test_route_probes_use_documentation_addresses(env):
    env.up()
    probes = [a for a in env.world.names() if a[:2] == ["ip", "-j"]]
    assert probes and all(a[-1] in ("192.0.2.1", "2001:db8::1") for a in probes)


# --------------------------------- CrowdSec: an unreadable signal stops the run ----

def _lived_in_estate_without_state(env):
    env.up()
    env.world.deploy_log.clear()
    env.world.calls.clear()
    (env.inst / ".sk-estate" / "state.json").unlink()


def test_an_unreadable_middlewares_file_stops_the_run_instead_of_assuming_a_first_install(env):
    _lived_in_estate_without_state(env)
    mw = env.host / "var/data/config/skfence-prod/dynamic/middlewares.yml"
    mw.unlink()
    mw.mkdir()                                            # exists, cannot be read as a file
    code, obj, _ = env.up()
    assert code == 1 and "cannot read" in obj["error"] and "CrowdSec" in obj["error"] and obj["next_action"]
    assert not [a for a in env.world.names() if mutating(a)] and env.world.deploy_log == []


def test_an_undecryptable_skfence_vault_stops_the_run(env):
    _lived_in_estate_without_state(env)
    (env.host / "var/data/config/skfence-prod/dynamic/middlewares.yml").unlink()
    env.world.services.pop("skfence-prod_traefik")        # no live signal left, only the vault could say
    (env.inst / "v1/ansible/core/group_vars/prod/skfence-prod_vault.yml").write_text("not a vault\n")
    code, obj, _ = env.up()
    assert code == 1 and "cannot decrypt" in obj["error"] and "vault password file" in obj["next_action"]
    assert env.world.deploy_log == []


def test_an_existing_traefik_service_keeps_crowdsec_on_when_the_vault_says_off_and_state_is_gone(env):
    _lived_in_estate_without_state(env)                   # as after `init --update`, which rewrites the vault off
    (env.host / "var/data/config/skfence-prod/dynamic/middlewares.yml").unlink()
    vault = env.inst / "v1/ansible/core/group_vars/prod/skfence-prod_vault.yml"
    data = kit.decrypt(vault)
    data["skfence"]["CROWDSEC_ENABLED"] = False
    vault.write_bytes(b"$ANSIBLE_VAULT;1.1;AES256\n" + __import__("base64").b64encode(yaml.safe_dump(data).encode()))
    assert "skfence-prod_traefik" in env.world.services
    assert env.up()[0] == 0
    deploys = fence_deploys(env)
    assert deploys and all(deploys)
    assert any(c[0][:3] == ["docker", "service", "inspect"] for c in env.world.calls)


def test_a_first_install_with_a_readable_off_vault_and_no_edge_is_still_off_first(env):
    env.up()
    assert fence_deploys(env)[0] is False


# ---- gate.admin also points the embedded outpost at the SSO host (B3) ----

def outpost_calls(env, mode):
    return [c for c in env.world.calls if c[0][:2] == ["docker", "exec"]
            and any(x.startswith("SKESTATE_OUTPOST=") and f'"mode": "{mode}"' in x for x in c[0])]


def test_gate_admin_sets_an_empty_outpost_host_and_reports_the_change(env):
    assert env.world.outpost_host == ""
    code, obj, _ = env.up()
    ga = env.steps(obj)["gate.admin"]
    assert code == 0 and ga["status"] == "changed" and "authentik_host" in ga["detail"]
    assert env.world.outpost_host == "https://sso.example.com/"
    call = outpost_calls(env, "set")[0]
    cfg = json.loads(next(x for x in call[0] if x.startswith("SKESTATE_OUTPOST=")).split("=", 1)[1])
    assert cfg == {"mode": "set", "outpost": "authentik Embedded Outpost", "host": "https://sso.example.com/"}
    assert call[0][-2:] == ["ak", "shell"] and "authentik_host" in call[3]
    sec = kit.decrypt(env.inst / "secrets.vault.yml")
    assert not any(v and v in " ".join(call[0]) + call[3] for k, v in sec.items() if isinstance(v, str) and len(v) > 8)


def test_gate_admin_keeps_an_outpost_host_somebody_already_set(env):
    env.world.outpost_host = "https://login.example.org/"
    env.world.ak_replies = ["ok (already a member)"]
    code, obj, _ = env.up()
    ga = env.steps(obj)["gate.admin"]
    assert code == 0 and env.world.outpost_host == "https://login.example.org/"
    assert ga["status"] == "done"   # nothing written, so no change reported


def test_gate_admin_second_run_changes_nothing(env):
    env.up()
    code, obj, _ = env.up()
    assert code == 0 and env.world.outpost_host == "https://sso.example.com/"
    assert env.steps(obj)["gate.admin"]["status"] in ("done", "skipped")


def test_gate_admin_outpost_error_is_a_clear_verdict(env):
    env.world.outpost_traceback = True
    code, obj, _ = env.up()
    ga = env.steps(obj)["gate.admin"]
    assert code == 1 and ga["status"] == "failed"
    assert "outpost" in ga["detail"] and "ak shell failed" in ga["detail"] and "gate.admin" in ga["next_action"]


def test_gate_admin_waits_for_the_outpost_then_fails_clearly_if_it_never_appears(env):
    env.world.outpost_present = False
    code, obj, _ = env.up()
    ga = env.steps(obj)["gate.admin"]
    assert code == 1 and ga["status"] == "failed" and "outpost" in ga["detail"] and "not in Authentik" in ga["detail"]


def test_gate_admin_uses_a_configured_outpost_name(env):
    env.edit_estate(overrides={"sksso": {"FORWARD_AUTH_OUTPOST": "my outpost"}})
    env.up()
    assert '"outpost": "my outpost"' in " ".join(outpost_calls(env, "set")[0][0])


def test_gate_admin_reapplies_when_the_outpost_host_is_lost_after_a_run(env):
    env.up()
    assert env.world.outpost_host == "https://sso.example.com/" and len(outpost_calls(env, "set")) == 1
    env.world.outpost_host = ""                       # someone (or an Authentik reset) emptied it
    code, obj, _ = env.up()
    assert code == 0 and env.world.outpost_host == "https://sso.example.com/"
    assert len(outpost_calls(env, "set")) == 2        # verify saw the empty host, so gate.admin ran again
    assert env.steps(obj)["gate.admin"]["status"] == "changed"


def test_an_outpost_that_is_not_the_embedded_one_stops_gate_admin_clearly(env):
    env.world.outpost_reply = "refused (outpost 'authentik Embedded Outpost' is not the embedded outpost)"
    code, obj, _ = env.up()
    ga = env.steps(obj)["gate.admin"]
    assert code == 1 and ga["status"] == "failed" and "not the embedded outpost" in ga["detail"]
    assert len(outpost_calls(env, "set")) == 1        # refused is final: it is not retried like waiting
    assert "set authentik_host on that outpost in Authentik" in ga["next_action"]
    assert "FORWARD_AUTH_OUTPOST" in ga["next_action"]


# ------------------------------------------------------------ sso.label ----

def _label_env(env, label="mylogin"):
    d = yaml.safe_load((env.inst / "estate.yml").read_text())
    d["sso"]["label"] = label
    env.edit_estate(sso=d["sso"])
    return env


def test_up_with_a_custom_sso_label_uses_it_everywhere(env):
    _label_env(env)
    env.app("hello")
    code, obj, _ = env.up()
    assert code == 0, (obj, env.last)
    sso = env.world._vault("sksso")
    assert sso["SSO_LABEL"] == "mylogin"
    hosts = {h["name"] for h in env.world._vault("skdoor")["HOSTS"]}
    assert "mylogin.example.com" in hosts and "sso.example.com" not in hosts
    assert env.world.outpost_host == "https://mylogin.example.com/"
    gate = [a for a in env.world.names() if a[0] == "curl" and "--resolve" in a and "mylogin.example.com/-/health/live/" in a[-1]]
    assert gate and not [a for a in env.world.names() if "sso.example.com" in " ".join(a)]
    # the fake sksso answers only for its own label: the sso apps redirect there and verify passes
    assert env.steps(obj)["verify"]["status"] in ("done", "changed")


def test_up_refuses_an_existing_app_that_takes_the_sso_label(env):
    _label_env(env)
    env.app("mylogin")
    code, obj, out = env.up()
    assert code != 0
    assert "mylogin.example.com" in (out.out + out.err) and "login host" in (out.out + out.err)


# ----------------------------- SE-19: crowdsec_on, the firewall hash, the log reader -----------------

DAEMON_DOWN = "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?"


DOCKER_ERRORS = [
    DAEMON_DOWN,
    "permission denied while trying to connect to the Docker daemon socket at unix:///var/run/docker.sock",
    "Error response from daemon: rpc error: code = Unavailable desc = connection error",
]


def _live_estate_asking_docker(env):
    """An estate that is up, with no state and no live bouncer file, and a vault that says CrowdSec off
    (as `init --update` leaves it): only Docker can say whether this is a first install."""
    _lived_in_estate_without_state(env)
    (env.host / "var/data/config/skfence-prod/dynamic/middlewares.yml").unlink()
    vault = env.inst / "v1/ansible/core/group_vars/prod/skfence-prod_vault.yml"
    data = kit.decrypt(vault)
    data["skfence"]["CROWDSEC_ENABLED"] = False
    vault.write_bytes(b"$ANSIBLE_VAULT;1.1;AES256\n" + __import__("base64").b64encode(yaml.safe_dump(data).encode()))


@pytest.mark.parametrize("said", DOCKER_ERRORS)
def test_any_docker_error_but_no_such_service_stops_the_run_on_a_host_that_has_an_estate(env, said):
    _live_estate_asking_docker(env)
    env.world.services.pop("skfence-prod_traefik")
    env.world.service_inspect_error = said
    code, obj, _ = env.up()
    assert code == 1 and "cannot ask Docker whether skfence-prod_traefik exists" in obj["error"] and "CrowdSec" in obj["error"]
    assert "docker info" in obj["next_action"]
    assert not [a for a in env.world.names() if mutating(a)] and env.world.deploy_log == []


@pytest.mark.parametrize("said", DOCKER_ERRORS)
def test_a_docker_that_does_not_answer_on_a_blank_host_is_a_first_install(env, said):
    """crowdsec_on runs before every step, the Docker step included: it is the one that starts the daemon."""
    env.world.service_inspect_error, env.world.service_inspect_error_until_swarm = said, True
    code, obj, _ = env.up()
    assert code == 0, obj
    assert fence_deploys(env) == [False, True]
    assert any("docker did not answer" in w and "first install" in w for w in obj["warnings"])


def test_a_dry_run_on_a_blank_host_with_a_stopped_daemon_goes_on(env):
    env.world.service_inspect_error = DAEMON_DOWN
    code, obj, _ = env.up(execute=False)
    assert code == 0 and any(s["status"] == "planned" for s in obj["steps"])
    assert env.world.deploy_log == []


def _ctx_for(env, execute=True):
    from types import SimpleNamespace
    from sk_estate import settings as settings_mod
    ctx = env._factory(SimpleNamespace(instance=str(env.inst), console=False),
                       settings_mod.load(env.inst / instance.SETTINGS_FILE), State.load(env.inst), execute)
    ctx.secrets()
    return ctx


def test_an_estate_whose_vault_says_on_does_not_ask_docker_at_all(env):
    env.up()
    (env.inst / ".sk-estate" / "state.json").unlink()
    (env.host / "var/data/config/skfence-prod/dynamic/middlewares.yml").unlink()
    env.world.services.pop("skfence-prod_traefik")
    env.world.service_inspect_error = DAEMON_DOWN
    ctx = _ctx_for(env)
    env.world.calls.clear()
    assert ctx.crowdsec_on() is True
    assert [c for c in env.world.calls if c[0][0] == "docker"] == []


def test_a_host_with_no_sign_of_an_estate_and_a_silent_docker_reads_as_a_first_install_with_a_warning(env):
    env.world.service_inspect_error = DAEMON_DOWN
    ctx = _ctx_for(env)
    assert ctx.crowdsec_on() is False
    assert any("docker did not answer" in w for w in ctx.warnings)


@pytest.mark.parametrize("said", [
    "Status: Error: no such service: skfence-prod_traefik, Code: 1",
    "Error: No such service: skfence-prod_traefik",
    'Error response from daemon: This node is not a swarm manager. Use "docker swarm init" or "docker swarm join" to connect this node to swarm and try again.',
])
def test_no_such_service_or_no_swarm_yet_is_absent_and_the_first_install_goes_on(env, said):
    env.world.service_inspect_error = said
    assert env.up()[0] == 0
    assert fence_deploys(env) == [False, True]


def test_service_exists_unit_cases():
    from types import SimpleNamespace
    from sk_estate.steps.base import Proc

    def ask(rc, err="", out=""):
        ctx = SimpleNamespace(runner=SimpleNamespace(run=lambda argv, **kw: Proc(rc, out, err)), redact=lambda t: t)
        return Context.service_exists(ctx, "web")

    assert ask(0, out="[]") is True
    assert ask(1, "Status: Error: no such service: web, Code: 1") is False
    assert ask(1, "", "Error: No such service: web") is False          # the message may arrive on stdout
    assert ask(127, "docker: not found") is False                       # a blank host has no Docker yet
    for rc, err in ((1, DAEMON_DOWN), (124, "docker timed out after 60s"), (1, ""), (126, "permission denied")):
        with pytest.raises(EstateError, match="cannot ask Docker whether web exists"):
            ask(rc, err)


def _forget_the_shield_only(env):
    """An install killed after the first edge deploy: the Traefik service exists, the shield never ran."""
    env.up()
    env.world.deploy_log.clear()
    env.world.services.pop("sksec-prod_crowdsec")
    (env.host / "var/data/config/skfence-prod/dynamic/middlewares.yml").unlink()
    (env.inst / ".sk-estate" / "state.json").unlink()
    vault = env.inst / "v1/ansible/core/group_vars/prod/skfence-prod_vault.yml"
    data = kit.decrypt(vault)
    data["skfence"]["CROWDSEC_ENABLED"] = False
    vault.write_bytes(b"$ANSIBLE_VAULT;1.1;AES256\n" + __import__("base64").b64encode(yaml.safe_dump(data).encode()))


def test_the_service_signal_needs_the_edge_and_the_shield_so_an_interrupted_first_install_stays_first(env):
    _forget_the_shield_only(env)
    assert "skfence-prod_traefik" in env.world.services and "sksec-prod_crowdsec" not in env.world.services
    assert env.up()[0] == 0
    assert fence_deploys(env) == [False, True]            # off for the first edge deploy, on after edge.final


def test_the_edge_and_the_shield_together_still_keep_crowdsec_on(env):
    _lived_in_estate_without_state(env)
    (env.host / "var/data/config/skfence-prod/dynamic/middlewares.yml").unlink()
    vault = env.inst / "v1/ansible/core/group_vars/prod/skfence-prod_vault.yml"
    data = kit.decrypt(vault)
    data["skfence"]["CROWDSEC_ENABLED"] = False
    vault.write_bytes(b"$ANSIBLE_VAULT;1.1;AES256\n" + __import__("base64").b64encode(yaml.safe_dump(data).encode()))
    assert {"skfence-prod_traefik", "sksec-prod_crowdsec"} <= set(env.world.services)
    assert env.up()[0] == 0
    assert fence_deploys(env) and all(fence_deploys(env))


def _firewall_fact(env):
    return env.state()["facts"].get("firewall_table")


def test_a_full_firewall_check_records_a_hash_of_the_live_table_and_the_rule_file(env):
    import hashlib
    assert env.up()[0] == 0
    fact = _firewall_fact(env)
    rule = (env.host / "etc/skhostfw/skhostfw.nft").read_text()
    assert fact == {"rule": hashlib.sha256(rule.encode()).hexdigest(),
                    "table": hashlib.sha256(b"table inet skhostfw {}").hexdigest(),
                    "nft": env.world.nft_version}
    assert "table inet skhostfw" not in json.dumps(env.state())   # a hash, not the table text


def test_without_a_network_namespace_the_recorded_hash_passes_an_unchanged_table_quietly(env):
    assert env.up()[0] == 0
    env.world.unshare_mode = "denied"
    code, obj, _ = env.up()
    fw = env.steps(obj)["firewall"]
    assert code == 0 and fw["status"] == "skipped"   # done and verified: nothing to redo
    assert "unchanged since the last full check" in fw["detail"] and "by hash" in fw["detail"]
    assert "WARNING" not in fw["detail"] and not any("firewall" in w for w in obj["warnings"])


def test_without_a_network_namespace_the_recorded_hash_catches_a_changed_table(env):
    """Verified directly: the verdict is a failure that names the way out (a re-run reloads the file)."""
    from sk_estate.steps.stacks import Firewall
    assert env.up()[0] == 0
    env.world.unshare_mode = "denied"
    env.world.nft_live_extra = "chain input { policy accept; }\n"      # somebody edited the live firewall
    verdict = Firewall().verify(_ctx_for(env))
    assert verdict.ok is False
    assert "changed since it was last checked" in verdict.detail and "by hash" in verdict.detail
    assert "--from firewall" in verdict.next_action and "records a new baseline" in verdict.next_action


def test_a_changed_table_on_a_host_without_namespaces_is_repaired_and_a_new_baseline_is_recorded(env):
    """The skip check fails on the hash, the role reloads the rule file, and the table it loaded is the baseline."""
    assert env.up()[0] == 0
    env.world.unshare_mode = "denied"
    env.world.nft_live_extra = "chain input { policy accept; }\n"
    code, obj, _ = env.up()
    fw = env.steps(obj)["firewall"]
    assert code == 0 and fw["status"] == "done"
    assert env.world.nft_live_extra == ""                      # the reload put the rule file back
    assert _firewall_fact(env)["table"] == __import__("hashlib").sha256(b"table inet skhostfw {}").hexdigest()


def test_a_dry_run_on_a_host_without_namespaces_shows_the_changed_firewall_as_planned(env):
    assert env.up()[0] == 0
    env.world.unshare_mode = "denied"
    env.world.nft_live_extra = "chain input { policy accept; }\n"
    code, obj, _ = env.up(execute=False)
    assert code == 0 and env.steps(obj)["firewall"]["status"] == "planned"
    assert env.world.nft_live_extra != ""                      # nothing was touched


def test_a_host_that_cannot_make_a_namespace_gets_drift_detection_from_its_own_apply(env):
    """The LXC case end to end: first run records a baseline, the second skips by hash, a hand edit is undone."""
    env.world.unshare_mode = "denied"
    code, obj, _ = env.up()
    assert code == 0 and _firewall_fact(env)
    assert any("baseline" in w for w in obj["warnings"])
    code, obj, _ = env.up()
    fw = env.steps(obj)["firewall"]
    assert code == 0 and fw["status"] == "skipped" and "by hash" in fw["detail"]
    env.world.nft_live_extra = "chain input { policy accept; }\n"
    code, obj, _ = env.up()
    assert code == 0 and env.steps(obj)["firewall"]["status"] == "done" and env.world.nft_live_extra == ""


def test_a_changed_nft_version_reapplies_the_firewall_and_records_a_new_baseline(env):
    """Low 3: a version change must not leave drift detection off for good."""
    assert env.up()[0] == 0
    env.world.unshare_mode = "denied"
    env.world.nft_version = "nftables v9.9.9 (Test)"
    code, obj, _ = env.up()
    fw = env.steps(obj)["firewall"]
    assert code == 0 and fw["status"] == "done"
    assert any("firewall:" in w and "nft changed from" in w and "v9.9.9" in w for w in obj["warnings"])
    assert _firewall_fact(env)["nft"] == "nftables v9.9.9 (Test)"              # a new baseline, from this run's apply
    code, obj, _ = env.up()                                                     # and the next run is quiet again
    assert code == 0 and env.steps(obj)["firewall"]["status"] == "skipped"
    assert not any("nft changed" in w for w in obj["warnings"])


def test_the_verdict_for_a_changed_nft_version_is_stale_not_wrong(env):
    from sk_estate.steps.stacks import Firewall
    assert env.up()[0] == 0
    env.world.unshare_mode = "denied"
    env.world.nft_version = "nftables v9.9.9 (Test)"
    verdict = Firewall().verify(_ctx_for(env))
    assert verdict.ok is False and verdict.stale is True
    assert "up --execute" in verdict.next_action and "records a new baseline" in verdict.next_action


def test_a_repaired_hand_edit_leaves_a_warning_with_the_reason_and_a_dry_run_shows_it_too(env):
    """Low 2: the skip check failed, the step reapplied, and the operator must be told tampering was undone."""
    assert env.up()[0] == 0
    env.world.unshare_mode = "denied"
    env.world.nft_live_extra = "chain input { policy accept; }\n"
    code, obj, _ = env.up(execute=False)
    assert code == 0 and env.steps(obj)["firewall"]["status"] == "planned"
    assert any("firewall:" in w and "changed since it was last checked" in w and "an --execute run applies it again" in w
               for w in obj["warnings"])
    code, obj, _ = env.up()
    assert code == 0 and env.steps(obj)["firewall"]["status"] == "done"
    assert any("firewall:" in w and "changed since it was last checked" in w and "it is applied again" in w
               for w in obj["warnings"])


def test_a_host_that_never_had_a_full_check_records_a_baseline_from_its_own_apply_and_says_so(env):
    env.world.unshare_mode = "denied"
    code, obj, _ = env.up()
    fw = env.steps(obj)["firewall"]
    assert code == 0 and _firewall_fact(env)
    assert "not checked" in " ".join(obj["warnings"]) and "baseline" in fw["detail"]


def test_a_failed_full_check_drops_the_baseline(env):
    assert env.up()[0] == 0 and _firewall_fact(env)
    env.world.nft_matches_file = False
    code, _obj, _ = env.up()
    assert code == 1 and _firewall_fact(env) is None


@pytest.mark.parametrize("how", ["killed", "exited"])
def test_a_grandchild_that_keeps_the_pipe_open_past_the_join_prints_no_traceback(tmp_path, monkeypatch, how):
    import textwrap
    import threading
    import time
    from sk_estate.steps.base import Redactor, Runner

    seen = []
    monkeypatch.setattr(threading, "excepthook", lambda args: seen.append(args))   # what would reach stderr
    monkeypatch.setattr(Runner, "JOIN_AFTER_KILL", 0.2)
    monkeypatch.setattr(Runner, "JOIN_AFTER_EXIT", 0.2)
    late = "import time;time.sleep(2.5);print('late line from the grandchild',flush=True)"
    code = textwrap.dedent(f"""
        import subprocess, sys, time
        subprocess.Popen([sys.executable, "-c", {late!r}])        # inherits stdout: holds the pipe open
        print("first line", flush=True)
        {"time.sleep(60)" if how == "killed" else ""}
    """)
    log = tmp_path / "step.log"
    res = Runner(Redactor()).run([sys.executable, "-c", code], timeout=1 if how == "killed" else 20, log_path=log)
    assert res.rc == (124 if how == "killed" else 0)
    assert "first line" in log.read_text()
    time.sleep(3.2)                                  # the grandchild writes now, long after the reader was given up on
    assert seen == []                                # no traceback from the reader thread
    assert "late line" not in log.read_text()        # and nothing reached the file after it was masked and closed


def test_private_client_networks_are_checked_against_the_swarm_pool_the_estate_plans(env):
    env.edit_estate(private_client_cidrs=["10.20.30.0/24"])
    env.app("notes", visibility="private")
    code, obj, _ = env.up(execute=False)
    assert code == 65 and "10.0.0.0/8" in obj["error"] and "apps/notes.yml" in obj["error"]   # Swarm's default pool is all of 10/8
    env.edit_estate(swarm={"default_addr_pool": "172.30.0.0/16"})                              # moved: a 10.x LAN is fine now
    assert env.up(execute=False)[0] == 0
    env.edit_estate(private_client_cidrs=["172.30.4.0/24"])                                    # ... and the moved pool is refused
    code, obj, _ = env.up(execute=False)
    assert code == 65 and "172.30.0.0/16" in obj["error"]

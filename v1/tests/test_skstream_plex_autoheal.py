"""skstream-plex-autoheal: restart host-level Plex when it hangs.

2026-12-19: Plex hung with the process alive. Docker marked it unhealthy, nothing
restarted it (Restart=always only sees an exit), and every client saw no
libraries until a human noticed. These tests hold the watchdog's contract:
  * it restarts only a running, unhealthy container past the grace period whose
    own /identity probe also fails
  * it keeps the Plex log of the hang (newest 5) before restarting
  * the unit and timer are env-scoped and every playbook installs them the same
    way, on the media node, only in host mode, with an off switch
"""
import os
import pathlib
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from test_skstream_app import APP, SRC, _env, _vars, tasks

SCRIPT = APP / "src/skstream/skstream-plex-autoheal"
SERVICE = SRC / "skstream-plex-autoheal.service.j2"
TIMER = SRC / "skstream-plex-autoheal.timer.j2"

FAKE_DOCKER = """#!/bin/sh
echo "docker $*" >> "$CALLS"
case "$1" in
  inspect) [ -n "$STATE" ] || exit 1; echo "$STATE" ;;
  exec) exit "$PROBE_RC" ;;
  cp) echo hang-log > "$3" ;;
esac
"""
FAKE_SYSTEMCTL = """#!/bin/sh
echo "systemctl $*" >> "$CALLS"
"""


def run(tmp_path, state, probe_rc=1, grace=600):
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    for name, body in (("docker", FAKE_DOCKER), ("systemctl", FAKE_SYSTEMCTL)):
        f = bin_ / name
        f.write_text(body)
        f.chmod(0o755)
    calls = tmp_path / "calls"
    calls.write_text("")
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "CALLS": str(calls),
           "STATE": state, "PROBE_RC": str(probe_rc)}
    logdir = tmp_path / "hang-logs"
    r = subprocess.run(["bash", str(SCRIPT), "skstream-plex", "skstream-plex.service", str(grace), str(logdir)],
                       env=env, capture_output=True, text=True, timeout=30)
    return r, calls.read_text(), logdir


def started(seconds_ago):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def restarted(calls):
    return "systemctl restart skstream-plex.service" in calls


# ---- script ---------------------------------------------------------------------

def test_hung_plex_is_restarted_and_its_log_kept(tmp_path):
    r, calls, logdir = run(tmp_path, f"true {started(3600)} unhealthy")
    assert r.returncode == 0, r.stderr
    assert restarted(calls)
    assert "docker exec skstream-plex curl" in calls and "/identity" in calls
    (log,) = logdir.glob("pms-hang-*.log")
    assert log.read_text() == "hang-log\n"


@pytest.mark.parametrize("health", ["healthy", "starting", ""])
def test_a_plex_that_is_not_unhealthy_is_left_alone(tmp_path, health):
    _, calls, _ = run(tmp_path, f"true {started(3600)} {health}")
    assert not restarted(calls) and "docker exec" not in calls


def test_a_stopped_container_is_left_to_restart_always(tmp_path):
    _, calls, _ = run(tmp_path, f"false {started(3600)} unhealthy")
    assert not restarted(calls)


def test_a_missing_container_is_left_alone(tmp_path):
    r, calls, _ = run(tmp_path, "")
    assert r.returncode == 0 and not restarted(calls)


def test_no_restart_inside_the_grace_period(tmp_path):
    r, calls, _ = run(tmp_path, f"true {started(120)} unhealthy", grace=600)
    assert not restarted(calls) and "grace" in r.stdout


def test_unhealthy_but_answering_plex_is_left_alone(tmp_path):
    r, calls, _ = run(tmp_path, f"true {started(3600)} unhealthy", probe_rc=0)
    assert not restarted(calls) and "answers /identity" in r.stdout


def test_only_the_newest_five_hang_logs_are_kept(tmp_path):
    logdir = tmp_path / "hang-logs"
    logdir.mkdir()
    for n in range(7):
        f = logdir / f"pms-hang-2026010{n}T000000Z.log"
        f.write_text("old")
        os.utime(f, (1_000_000 + n, 1_000_000 + n))
    run(tmp_path, f"true {started(3600)} unhealthy")
    logs = sorted(p.name for p in logdir.glob("pms-hang-*.log"))
    assert len(logs) == 5
    assert "pms-hang-20260100T000000Z.log" not in logs and "pms-hang-20260101T000000Z.log" not in logs
    assert "pms-hang-20260102T000000Z.log" not in logs


def test_script_is_executable():
    assert os.access(SCRIPT, os.X_OK)


# ---- units ----------------------------------------------------------------------

def render(path, env="prod", **over):
    v = _vars(env, **over)
    v["skstream_sfx"] = "" if env == "prod" else "-" + env
    v["ansible_managed"] = "managed"
    return _env().from_string(path.read_text()).render(**v)


def exec_start(text):
    return next(l for l in text.splitlines() if l.startswith("ExecStart=")).split("=", 1)[1].split()


def test_service_watches_the_plex_unit_with_the_default_grace():
    argv = exec_start(render(SERVICE))
    assert argv == ["/usr/local/sbin/skstream-plex-autoheal", "skstream-plex", "skstream-plex.service", "600",
                    "/var/data/skstream-prod/plex/hang-logs"]


def test_service_is_env_scoped_and_grace_is_a_knob():
    argv = exec_start(render(SERVICE, "staging", PLEX_AUTOHEAL_GRACE=900))
    assert argv[1:] == ["skstream-plex-staging", "skstream-plex-staging.service", "900",
                        "/var/data/skstream-staging/plex/hang-logs"]


def test_timer_runs_every_minute():
    t = render(TIMER)
    assert "OnUnitInactiveSec=1min" in t and "WantedBy=timers.target" in t


# ---- playbooks ------------------------------------------------------------------

def _autoheal(env):
    return [t for t in tasks(env) if "autoheal" in t.get("name", "") or "hang watchdog" in t.get("name", "")]


@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_play_installs_the_watchdog_on_the_media_node_in_host_mode_only(env):
    ts = _autoheal(env)
    assert len(ts) == 3
    for t in ts:
        assert t.get("delegate_to") == "{{ skstream.MEDIA_NODE }}", t["name"]
        assert "autoheal" in t.get("tags", [])
    install, units, timer = ts
    for t in (install, units):
        assert "skstream_plex_host" in t["when"] and "PLEX_AUTOHEAL" in t["when"]
    s = timer["systemd"]
    assert s["name"] == "skstream-plex-autoheal{{ skstream_sfx }}.timer"
    assert "skstream_plex_host" in s["enabled"] and "PLEX_AUTOHEAL" in s["enabled"]
    assert "'stopped'" in s["state"]


@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_watchdog_is_enabled_after_plex_starts(env):
    names = [t.get("name", "") for t in tasks(env)]
    start = next(i for i, n in enumerate(names) if n.startswith("Enable and start skstream-plex.service"))
    timer = next(i for i, n in enumerate(names) if n.startswith("Enable the skstream-plex-autoheal timer"))
    assert start < timer


def test_playbooks_agree_on_the_watchdog():
    assert _autoheal("dev") == _autoheal("staging") == _autoheal("prod")

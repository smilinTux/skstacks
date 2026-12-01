"""skhub Talk HPB self-heal: a talk-hpb stuck with empty Nextcloud capabilities.

The HPB's signaling server caches /ocs/v2.php/cloud/capabilities and
revalidates it with an ETag. Started while Nextcloud was not ready, it can
keep an EMPTY map forever ("Capabilities map[] from ... have not changed"),
never learn "signaling-v3", call the removed /api/v1/signaling/backend (404,
"Could not decode OCS response body") and every Talk call fails. Seen on a
production instance after a routine redeploy; a plain restart fixed it.

Two layers, both tested here with stub tools:
* tasks/talk_hpb_refresh.yml: at deploy time, restart talk-hpb only when its
  log does not show loaded capabilities, verify, retry up to three times;
* src/talk-hpb-watchdog: a 3-minute timer on the manager that restarts a
  stuck task between deploys (Nextcloud-not-ready and cooldown guards).
"""
import os
import pathlib
import stat
import subprocess

import pytest
import yaml

SKHUB = pathlib.Path(__file__).resolve().parents[1] / "ansible/optional/skhub"
SRC = SKHUB / "src/talk-hpb-watchdog"
SCRIPT = SRC / "skhub-talk-hpb-watchdog.sh"
REFRESH = SKHUB / "tasks/talk_hpb_refresh.yml"
WATCHDOG_TASKS = SKHUB / "tasks/talk_hpb_watchdog.yml"
URL = "https://hub.example.org/ocs/v2.php/cloud/capabilities"

GOOD = f"capabilities.go:184: Capabilities map[config:map[call:map[enabled:true]]] from {URL} have not changed\n"
BAD = f"capabilities.go:184: Capabilities map[] from {URL} have not changed\n"
DECODE = ("backend_client.go:266: Could not decode OCS response body [] from "
          "https://hub.example.org/ocs/v2.php/apps/spreed/api/v1/signaling/backend\n")
STUCK = (BAD + DECODE) * 3


def _stub(bin_dir, name, body):
    p = bin_dir / name
    p.write_text("#!/bin/bash\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)


def _tools(tmp_path, *, manager="true", curl_code="200", curl_body='{"spreed":{"features":["signaling-v3"]}}'):
    """Stub docker/curl/logger/sleep/timeout; logs come from $T/log.<restarts>."""
    b = tmp_path / "bin"
    b.mkdir(parents=True, exist_ok=True)
    _stub(b, "docker", f"""
T={tmp_path}
case "$1 $2" in
  "info "*) echo {manager} ;;
  "service ls") echo hub-prod_talk-hpb ;;
  "service ps") echo task$(cat $T/restarts 2>/dev/null | wc -l) ;;
  "service inspect") exit 0 ;;
  "service logs")
    n=$(cat $T/restarts 2>/dev/null | wc -l)
    f=$T/log.$n; [ -f "$f" ] || f=$T/log.last
    cat "$f" 2>/dev/null ;;
  "service update") echo "$@" >> $T/restarts ;;
  *) echo "unexpected docker $*" >&2; exit 9 ;;
esac
""")
    _stub(b, "curl", f"""
out=""
while [ $# -gt 0 ]; do [ "$1" = -o ] && {{ out=$2; shift; }}; shift; done
[ -n "$out" ] && printf '%s' '{curl_body}' > "$out"
printf '%s' '{curl_code}'
""")
    _stub(b, "logger", "exit 0\n")
    _stub(b, "sleep", "exit 0\n")
    _stub(b, "timeout", 'shift; exec "$@"\n')
    _stub(b, "alert", f'echo "$1" >> {tmp_path}/alerts\n')
    return b


def _restarts(tmp_path):
    f = tmp_path / "restarts"
    return f.read_text().splitlines() if f.exists() else []


def _watchdog(tmp_path, log, runs=1, **kw):
    b = _tools(tmp_path, **kw)
    (tmp_path / "log.last").write_text(log)
    env = dict(os.environ, PATH=f"{b}:{os.environ['PATH']}",
               STATE_DIR=str(tmp_path / "state"), ALERT_CMD=str(b / "alert"))
    outs = [subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=True).stdout
            for _ in range(runs)]
    return outs, _restarts(tmp_path)


def test_script_syntax():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
    assert os.access(SCRIPT, os.X_OK)


def test_healthy_hpb_is_left_alone(tmp_path):
    _, restarts = _watchdog(tmp_path, GOOD * 5)
    assert restarts == []


def test_stuck_hpb_is_restarted_and_alerted(tmp_path):
    out, restarts = _watchdog(tmp_path, STUCK)
    assert len(restarts) == 1 and "--force" in restarts[0] and "hub-prod_talk-hpb" in restarts[0]
    assert "empty Nextcloud capabilities" in out[0]
    assert "restarting" in (tmp_path / "alerts").read_text()


def test_recovered_hpb_is_left_alone(tmp_path):
    # Old bad lines in the window, but the newest capabilities line is good.
    _, restarts = _watchdog(tmp_path, STUCK + GOOD)
    assert restarts == []


def test_a_few_decode_errors_alone_do_not_restart(tmp_path):
    _, restarts = _watchdog(tmp_path, BAD + DECODE)
    assert restarts == []


@pytest.mark.parametrize("code,body", [("503", "maintenance"), ("200", '{"core":{}}')])
def test_waits_while_nextcloud_is_not_ready(tmp_path, code, body):
    out, restarts = _watchdog(tmp_path, STUCK, curl_code=code, curl_body=body)
    assert restarts == []
    assert "waiting" in out[0]


def test_unreachable_nextcloud_still_restarts(tmp_path):
    # Cannot tell from this host: fail forward, the cooldown bounds it.
    _, restarts = _watchdog(tmp_path, STUCK, curl_code="000", curl_body="")
    assert len(restarts) == 1


def test_cooldown_limits_restarts(tmp_path):
    out, restarts = _watchdog(tmp_path, STUCK, runs=3)
    assert len(restarts) == 1
    assert "cooldown" in out[1] and "cooldown" in out[2]


def test_not_a_manager_does_nothing(tmp_path):
    out, restarts = _watchdog(tmp_path, STUCK, manager="false")
    assert restarts == [] and "not a swarm manager" in out[0]


def test_no_credentials_or_secrets_needed():
    text = SCRIPT.read_text()
    for word in ("secret", "password", "token", "occ "):
        assert word not in text.lower().replace("token-key", "")


# --- deploy-time refresh (tasks/talk_hpb_refresh.yml) ---------------------

def _refresh_shell():
    tasks = yaml.safe_load(REFRESH.read_text())
    (task,) = [t for t in tasks if t["name"].startswith("Refresh talk-hpb")]
    return task["shell"].replace("{{ app }}-{{ env }}", "hub-prod")


def _refresh(tmp_path, logs):
    """logs[i] is the task log after i restarts (the last one repeats)."""
    b = _tools(tmp_path)
    for i, text in enumerate(logs):
        (tmp_path / f"log.{i}").write_text(text)
    (tmp_path / "log.last").write_text(logs[-1])
    env = dict(os.environ, PATH=f"{b}:{os.environ['PATH']}")
    r = subprocess.run(["bash", "-c", _refresh_shell()], env=env, capture_output=True, text=True)
    return r, _restarts(tmp_path)


def test_refresh_skips_a_hpb_with_loaded_capabilities(tmp_path):
    r, restarts = _refresh(tmp_path, [GOOD])
    assert r.returncode == 0 and restarts == []
    assert "no restart" in r.stdout


def test_refresh_restarts_a_stuck_hpb_once(tmp_path):
    r, restarts = _refresh(tmp_path, [STUCK, GOOD])
    assert r.returncode == 0 and len(restarts) == 1
    assert "loaded the Talk capabilities" in r.stdout


def test_refresh_restarts_a_fresh_hpb_with_no_fetch_yet(tmp_path):
    # Started by this deploy, nobody connected yet: a restart costs nothing.
    r, restarts = _refresh(tmp_path, ["janus.go:516: Connected to Janus\n", ""])
    assert r.returncode == 0 and len(restarts) == 1


def test_refresh_retries_then_gives_up_loudly(tmp_path):
    r, restarts = _refresh(tmp_path, [STUCK])
    assert r.returncode == 1 and len(restarts) == 3
    assert "watchdog keeps trying" in r.stderr


# --- wiring -----------------------------------------------------------------

@pytest.mark.parametrize("env", ["prod", "staging", "dev"])
def test_playbooks_run_both_layers_after_talk_config(env):
    plays = yaml.safe_load((SKHUB / f"deploy_skhub-{env}.yml").read_text())
    tasks = [t for p in plays for t in p.get("tasks", [])]
    names = [t.get("import_tasks") for t in tasks]
    rec = names.index("tasks/recording_config.yml")
    assert names.index("tasks/talk_hpb_refresh.yml") > rec
    assert names.index("tasks/talk_hpb_watchdog.yml") > rec
    for t in tasks:
        if t.get("import_tasks", "").startswith("tasks/talk_hpb_"):
            assert "enable_talk_hpb" in str(t["vars"])


def test_refresh_never_fails_the_deploy():
    tasks = yaml.safe_load(REFRESH.read_text())
    for t in tasks:
        if "shell" in t:
            assert t.get("ignore_errors") or t.get("failed_when") is False


def test_watchdog_install_and_guarded_removal():
    tasks = yaml.safe_load(WATCHDOG_TASKS.read_text())
    srcs = " ".join(str(t.get("copy", {}).get("src", "")) + str(t.get("loop", "")) for t in tasks)
    for f in ("skhub-talk-hpb-watchdog.sh", "skhub-talk-hpb-watchdog.service", "skhub-talk-hpb-watchdog.timer"):
        assert f in srcs
        assert (SRC / f).exists()
    # Removal only on an instance that has the HPB, so a second instance
    # without one on the same cluster cannot delete the first one's watchdog.
    for t in tasks:
        if t.get("file", {}).get("state") == "absent" or t.get("systemd", {}).get("state") == "stopped":
            assert "_talk_hpb_on" in t["when"]
    timer = (SRC / "skhub-talk-hpb-watchdog.timer").read_text()
    assert "OnUnitActiveSec=3min" in timer

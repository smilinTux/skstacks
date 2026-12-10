"""sknet's deploy script must force-roll inlet, outlet and console when the
Akvorado configuration changes.

They fetch akvorado.yaml from the orchestrator once, at startup. A changed
config rolls the orchestrator (the Swarm config is named after its content)
but not them, so on one estate (v2.26.35, 2026-11-27) new classifiers stayed
unapplied until a manual `docker service update --force`.

The rendered script runs against a fake `docker` (and a no-op `sleep`) on PATH
that records every call. The orchestrator's config name before and after
`docker stack deploy`, and how many polls its new task takes to come up, are
set per test.
"""
import os
import pathlib
import stat
import subprocess

import jinja2
import pytest

V1_DIR = pathlib.Path(__file__).resolve().parents[1]
DEPLOY_J2 = V1_DIR / "ansible/optional/sknet/src/sknet/deploy.j2"
OLD, NEW = "sknet_prod_akvorado-yaml_aaaaaaaaaaaa", "sknet_prod_akvorado-yaml_bbbbbbbbbbbb"

FAKE_DOCKER = r"""#!/bin/bash
echo "$*" >> "$CALLS"
case "$*" in
  "stack deploy"*) touch "$STATE/deployed" ;;
  "service inspect"*)
    if [ -f "$STATE/deployed" ]; then cfg=$AFTER_CFG; else cfg=$BEFORE_CFG; fi
    [ -n "$cfg" ] && echo "$cfg " ;;
  "service ls"*) echo "1/1" ;;
  "service ps"*) echo "task1" ;;
  "inspect task1"*)
    n=$(cat "$STATE/polls" 2>/dev/null || echo 0); echo $((n+1)) > "$STATE/polls"
    if [ "$n" -ge "$SERVE_AFTER" ]; then echo "running $AFTER_CFG "; else echo "running $BEFORE_CFG "; fi ;;
  *) : ;;
esac
"""


def _script(tmp: pathlib.Path) -> pathlib.Path:
    text = jinja2.Environment(undefined=jinja2.ChainableUndefined).from_string(DEPLOY_J2.read_text()).render(
        env="prod", app="sknet", sknet_host="sknet.example.test", sknet_data_node="node1",
        sknet_netflow_port=2055, sknet_ipfix_port=4739)
    compose_dir = tmp / "var/data/config/sknet-prod"
    compose_dir.mkdir(parents=True)
    (compose_dir / "sknet.yml").write_text("services: {}\n")
    text = text.replace('CONFIG_DIR="/var/data/config/', f'CONFIG_DIR="{tmp}/var/data/config/')
    path = tmp / "deploy"
    path.write_text(text)
    return path


def _run(tmp, before, after, serve_after=0, wait=60):
    bin_dir, state = tmp / "bin", tmp / "state"
    bin_dir.mkdir()
    state.mkdir()
    for name, body in (("docker", FAKE_DOCKER), ("sleep", "#!/bin/bash\n:\n")):
        f = bin_dir / name
        f.write_text(body)
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    calls = tmp / "calls"
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", CALLS=str(calls), STATE=str(state),
               BEFORE_CFG=before, AFTER_CFG=after, SERVE_AFTER=str(serve_after), HEALTH_WAIT_SECONDS=str(wait))
    p = subprocess.run(["bash", str(_script(tmp))], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return p, calls.read_text().splitlines() if calls.exists() else []


def _rolls(calls):
    return [c for c in calls if c.startswith("service update --force")]


def test_changed_config_rolls_the_three_clients_after_the_orchestrator_serves_it(tmp_path):
    p, calls = _run(tmp_path, OLD, NEW, serve_after=3)
    assert p.returncode == 0, p.stdout
    assert [c.split()[-1] for c in _rolls(calls)] == ["sknet-prod_inlet", "sknet-prod_outlet", "sknet-prod_console"]
    # Every roll comes after the orchestrator's task reported the new config.
    first_roll = calls.index(_rolls(calls)[0])
    task_polls = [i for i, c in enumerate(calls) if c.startswith("inspect task1")]
    # Three polls see the old task, the fourth the new one; the closing
    # `if converged` re-checks once more before any roll.
    assert len(task_polls) == 5 and task_polls[-1] < first_roll


def test_unchanged_config_rolls_nothing(tmp_path):
    p, calls = _run(tmp_path, OLD, OLD)
    assert p.returncode == 0, p.stdout
    assert _rolls(calls) == []


def test_first_deploy_rolls_nothing(tmp_path):
    p, calls = _run(tmp_path, "", NEW)
    assert p.returncode == 0, p.stdout
    assert _rolls(calls) == []


def test_orchestrator_never_serving_the_new_config_fails_without_rolling(tmp_path):
    p, calls = _run(tmp_path, OLD, NEW, serve_after=10_000, wait=20)
    assert p.returncode == 1
    assert "not serving the new configuration" in p.stdout
    assert _rolls(calls) == []

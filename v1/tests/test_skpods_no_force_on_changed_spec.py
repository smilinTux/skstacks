"""skpods: no forced restart on top of a rollout the stack deploy started.

`docker stack deploy` with a new engine image changes the nextcloud service
spec, so swarm replaces the task. The engine's before-starting hook then runs
`occ upgrade` when the image brings a new app version. The deploy script used
to `docker service update --force` the service 5 s later anyway, which replaced
the new task in the middle of that upgrade and left Nextcloud in maintenance
mode (pods-dev 2026-12-10, engine 009090f, killed 14 s in).

The script now hashes each service spec before the stack deploy and forces an
update only when the deploy left the spec unchanged (the case the forced update
is for: changed bind-mounted config files). The real deploy.j2 runs here under
bash against a fake `docker` whose `stack deploy` changes the specs it is told to.
"""
import os
import pathlib
import re
import stat
import subprocess

import jinja2

V1_DIR = pathlib.Path(__file__).resolve().parents[1]
DEPLOY = V1_DIR / "ansible" / "optional" / "skpods" / "src" / "skpods" / "deploy.j2"
SERVICES = ["postgres", "redis", "nextcloud", "cron"]

FAKE_DOCKER = r"""#!/bin/bash
svc="${@: -1}"
case "$*" in
  "stack deploy"*)
    for s in $CHANGE; do echo changed >> "$SPECS/skpods-dev_$s"; done ;;
  "service inspect"*)
    [ -e "$SPECS/$svc" ] || { echo "Error: no such service" >&2; exit 1; }
    cat "$SPECS/$svc" ;;
  "service update"*)
    echo "$*" >> "$UPDATELOG" ;;
  "service ls"*)
    echo "1/1" ;;
  *) : ;;
esac
"""


def run(tmp_path, change):
    script = jinja2.Environment(undefined=jinja2.ChainableUndefined).from_string(DEPLOY.read_text()).render(
        env="dev", skp_engine="nextcloud"
    )
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "skpods.yml").write_text("services: {}\n")
    script, n = re.subn(r"^CONFIG_DIR=.*$", f'CONFIG_DIR="{config_dir}"', script, count=1, flags=re.M)
    assert n == 1
    (tmp_path / "deploy.sh").write_text(script)

    specs = tmp_path / "specs"
    specs.mkdir()
    for s in SERVICES:
        (specs / f"skpods-dev_{s}").write_text(f'{{"Name": "skpods-dev_{s}"}}\n')

    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("docker", FAKE_DOCKER), ("sleep", "#!/bin/sh\nexit 0\n")):
        f = bindir / name
        f.write_text(body)
        f.chmod(f.stat().st_mode | stat.S_IEXEC)

    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", SPECS=str(specs),
               CHANGE=" ".join(change), UPDATELOG=str(tmp_path / "updates"))
    r = subprocess.run(["bash", str(tmp_path / "deploy.sh")], env=env, capture_output=True, text=True, timeout=60)
    log = (tmp_path / "updates").read_text() if (tmp_path / "updates").exists() else ""
    forced = [line.split()[-1] for line in log.splitlines() if "--force" in line]
    return r, forced


def test_new_image_is_not_force_restarted_on_top_of_its_rollout(tmp_path):
    r, forced = run(tmp_path, change=["nextcloud", "cron"])

    assert r.returncode == 0, r.stdout + r.stderr
    assert forced == []
    assert "skpods-dev_nextcloud: the stack deploy changed its spec" in r.stdout


def test_unchanged_spec_is_still_force_restarted(tmp_path):
    r, forced = run(tmp_path, change=[])

    assert r.returncode == 0, r.stdout + r.stderr
    assert forced == ["skpods-dev_nextcloud", "skpods-dev_cron"]


def test_only_the_changed_service_skips_the_forced_restart(tmp_path):
    r, forced = run(tmp_path, change=["nextcloud"])

    assert r.returncode == 0, r.stdout + r.stderr
    assert forced == ["skpods-dev_cron"]

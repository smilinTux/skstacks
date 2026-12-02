"""skhub DB tuning knobs and the external storage rescan timer.

A large hub (8 GB DB, 7.5 GB of it oc_filecache) ran at 1 CPU with a 1G buffer
pool: 7 h of 45 h CPU throttled, half its temp tables on disk, and gateway
timeouts under PROPFIND load. These pin the knobs and their safe defaults."""
import pathlib
import shlex

import jinja2
import yaml

SKHUB_DIR = pathlib.Path(__file__).resolve().parents[1] / "ansible/optional/skhub"
SKHUB = SKHUB_DIR / "src/config/skhub"
TEMPLATES = SKHUB_DIR / "templates"


def _env():
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True, keep_trailing_newline=True)
    env.filters.setdefault("bool", lambda v: str(v).lower() in ("1", "true", "yes"))
    env.filters.setdefault("quote", lambda v: shlex.quote(str(v)))
    return env


def _db(**skhub):
    base = {"CLUSTERNAME": "c", "DOMAIN": "e.com"}
    out = _env().from_string((SKHUB / "skhub.yml.j2").read_text()).render(
        app="skhub", env="prod", skhub=dict(base, **skhub), fence_service_name="x")
    return yaml.safe_load(out)["services"]["db"]


def test_defaults_are_safe_for_small_hubs():
    db = _db()
    cmd = db["command"]
    assert "--max_connections=500" in cmd
    assert "--transaction-isolation=READ-COMMITTED" in cmd
    assert "--tmp_table_size=64M" in cmd and "--max_heap_table_size=64M" in cmd
    assert not any(a.startswith("--slow_query_log") for a in cmd)
    assert not any(a.startswith("--innodb_log_file_size") for a in cmd)
    assert db["deploy"]["resources"]["limits"]["cpus"] == "1.0"


def test_empty_values_fall_back_to_defaults():
    db = _db(DB_CPU_LIMIT="", DB_MAX_CONNECTIONS="", DB_TMP_TABLE_SIZE="", DB_TRANSACTION_ISOLATION="")
    assert db["deploy"]["resources"]["limits"]["cpus"] == "1.0"
    assert "--max_connections=500" in db["command"]
    assert "--tmp_table_size=64M" in db["command"]
    assert "--transaction-isolation=READ-COMMITTED" in db["command"]


def test_large_hub_profile():
    db = _db(DB_CPU_LIMIT="4", DB_MEMORY_LIMIT="8G", DB_INNODB_BUFFER_POOL_SIZE="6G", DB_MAX_CONNECTIONS=200,
             DB_TMP_TABLE_SIZE="128M", DB_INNODB_LOG_FILE_SIZE="512M", DB_SLOW_QUERY_LOG=True, DB_LONG_QUERY_TIME=2)
    cmd = db["command"]
    assert db["deploy"]["resources"]["limits"] == {"memory": "8G", "cpus": "4"}
    for a in ("--innodb_buffer_pool_size=6G", "--max_connections=200", "--tmp_table_size=128M",
              "--max_heap_table_size=128M", "--innodb_log_file_size=512M", "--slow_query_log=1", "--long_query_time=2"):
        assert a in cmd, a


def _render(name, **skhub):
    return _env().from_string((TEMPLATES / name).read_text()).render(app="skhub", env="prod", skhub=skhub)


def test_scan_script_quotes_paths_and_skips_off_node():
    out = _render("skhub-external-scan.sh.j2", EXTERNAL_SCAN_PATHS=["/u1/files/cloud", "/u2/files/My Stuff"])
    assert "PATHS=( /u1/files/cloud '/u2/files/My Stuff' )" in out
    assert "name=^skhub-prod_nextcloud\\." in out
    assert "exit 0" in out  # no app task on this node is not a failure
    assert "files:scan --path=\"$p\"" in out


def test_scan_timer_default_and_knob():
    assert "OnCalendar=*-*-* 02:30:00 UTC" in _render("skhub-external-scan.timer.j2")
    assert "OnCalendar=Sun 04:00" in _render("skhub-external-scan.timer.j2", EXTERNAL_SCAN_ON_CALENDAR="Sun 04:00")


def test_all_envs_install_scan_and_activity_tasks():
    for e in ("dev", "staging", "prod"):
        play = (SKHUB_DIR / f"deploy_skhub-{e}.yml").read_text()
        assert play.count("skhub-external-scan.") >= 2, e
        assert "activity_expire_days" in play and "ACTIVITY_EXPIRE_DAYS" in play, e

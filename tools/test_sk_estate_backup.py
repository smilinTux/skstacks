"""SE-11: `sk-estate backup` (settings, setup, backup, restore check, restore, timer, doctor row, status).

restic itself is real when it is on PATH (a local repository under tmp), and the tests that need it skip
otherwise. Docker, systemctl and the database dump are fakes; no network, no real Docker, no cloud bucket.
Every secret value is an obvious fake.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import sk_estate_testkit as kit  # noqa: E402
from sk_estate import EstateError, backup, backup_settings, cli, doctor, settings as settings_mod, status  # noqa: E402
from sk_estate.steps.base import Proc, Redactor, Runner  # noqa: E402

HAVE_RESTIC = shutil.which("restic") is not None
needs_restic = pytest.mark.skipif(not HAVE_RESTIC, reason="restic is not installed")

RESTIC_PW = "test-restic-password-not-real"
S3_ID = "test-s3-key-id-not-real"
S3_SECRET = "test-s3-secret-not-real"
NOW = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
FAKE_DUMP = b"PGDMP\x01fake custom format dump body " * 40


def raw_settings(**backup_over) -> dict:
    b = {"enabled": True, "target": "local", "path": "/tmp/placeholder-repo"}
    b.update(backup_over)
    return {"schema": 1, "domain": "example.com", "cluster_name": "estate", "profile": "tunnel", "hostnames": "flat",
            "acme_email": "admin@example.com", "sso": {"admin_email": "admin@example.com"},
            "tailscale": {"enabled": False}, "backup": b}


class World:
    """An instance directory, a data directory, a vault password file and a recorded set of commands."""

    def __init__(self, tmp: Path, **backup_over):
        self.tmp = tmp
        self.inst = tmp / "estate"
        self.data = tmp / "data"
        self.repo = tmp / "repo"
        self.pw = tmp / "etc" / "estate.vault-pass"
        self.units = tmp / "units"
        for d in (self.inst / "apps", self.data / "myapp", self.data / "sksso-prod" / "media", self.pw.parent, self.units):
            d.mkdir(parents=True, exist_ok=True)
        kit.install_fake_vault(self.inst / ".sk-estate" / "venv" / "bin")
        self.pw.write_text("test-vault-pass-not-real\n")
        os.chmod(self.pw, 0o600)
        (self.inst / "estate.yml").write_text("# fake\n")
        (self.inst / "secrets.vault.yml").write_text("$ANSIBLE_VAULT;1.1;AES256\nfake\n")
        (self.data / "myapp" / "notes.txt").write_text("customer list, do not lose\n")
        (self.data / "myapp" / "big.bin").write_bytes(os.urandom(200_000))
        over = {"path": str(self.repo), "allow_same_disk": True}  # the tmp dirs are on the disk of /
        over.update(backup_over)
        raw = raw_settings(**over)
        raw["vault_password_file"] = str(self.pw)
        self.settings = settings_mod.parse(raw)
        self.argv: list[list[str]] = []
        self.sso_present = True
        self.clock = NOW
        self.stale = ""  # container ids a sweep for leftover throwaway databases finds
        self.dump_fail = False
        self.systemctl_fail = False

    # the fake docker and systemctl; restic is real
    def handler(self, argv: list[str]) -> Proc:
        if argv[0] == "docker":
            if argv[1] == "ps" and "-aq" in argv:
                return Proc(0, self.stale)
            if argv[1] == "ps":
                return Proc(0, "abc123def456\n" if self.sso_present else "")
            if argv[1] == "service":
                return Proc(0 if self.sso_present else 1, "id\n" if self.sso_present else "", "" if self.sso_present else "no such service")
            if argv[1] == "inspect":
                return Proc(0, "registry.example/postgres:16@sha256:" + "a" * 64 + "\n")
            return Proc(0, "")
        if argv[0] == "systemctl":
            return Proc(1 if self.systemctl_fail and argv[1] == "enable" else 0, "")
        return Proc(127, "", "no such command")

    def dump(self, argv: list[str], dest: Path, timeout: int) -> tuple[int, str]:
        self.argv.append(argv)
        if self.dump_fail:
            return 1, f"pg_dump: error: could not connect, password {RESTIC_PW}"
        dest.write_bytes(FAKE_DUMP)
        return 0, ""

    def engine(self) -> backup.Engine:
        redact = Redactor()
        real = Runner(redact, None)
        world = self

        class Hybrid:
            def run(self, argv, **kw):
                world.argv.append(list(argv))
                if argv[0] == "restic":
                    return real.run(argv, **kw)
                return world.handler(argv)

        return backup.Engine(self.inst, self.settings, runner=Hybrid(), redact=redact, dump_fn=self.dump, now=lambda: world.clock,
                             sleep=lambda s: None, data_dir=str(self.data), unit_dir=str(self.units))

    def engine_with(self, data_dir: str) -> backup.Engine:
        self.settings["backup"]["databases"] = [dict(DB_SHOP, data_dir=data_dir)]
        return self.engine()

    def setup(self, creds_text: str | None = None, **kw):
        eng = self.engine()
        src = None
        if creds_text is not None:
            f = self.tmp / "creds.yml"
            f.write_text(creds_text)
            os.chmod(f, 0o600)
            src = str(f)
        return eng, eng.run_setup(src)

    def restic(self, *args: str) -> Proc:
        eng = self.engine()
        eng.load_creds()
        return eng.restic(list(args))

    def all_args(self) -> str:
        return "\n".join(" ".join(a) for a in self.argv)


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


# ---------------------------------------------------------------- settings --

def test_no_backup_section_means_no_backup_key_and_the_same_dump():
    raw = raw_settings()
    del raw["backup"]
    s = settings_mod.parse(raw)
    assert "backup" not in s
    assert "backup" not in settings_mod.dump(s)


def test_defaults_are_filled_and_documented_values():
    s = settings_mod.parse(raw_settings())
    b = s["backup"]
    assert b["keep"] == {"daily": 7, "weekly": 4, "monthly": 6}
    assert b["max_age_hours"] == 36
    assert b["allow_same_disk"] is False and b["deep_tmpfs_mb"] == 1024
    assert b["timer"] == {"enabled": False, "on_calendar": "*-*-* 03:30:00"}
    assert b["databases"] == [] and b["exclude"] == []
    assert yaml.safe_load(settings_mod.dump(s))["backup"]["target"] == "local"


@pytest.mark.parametrize("over,needle", [
    ({"path": "/var/data/backups"}, "not under /var/data"),
    ({"path": "relative/dir"}, "an absolute path"),
    ({"path": "/srv/../etc"}, "real directory"),
    ({"target": "ftp"}, "local | s3"),
    ({"target": "s3", "path": ""}, "bucket: required"),
    ({"keep": {"daily": 0, "weekly": 0, "monthly": 0}}, "all zero would delete every backup"),
    ({"keep": {"hourly": 3}}, "unknown key"),
    ({"max_age_hours": 0}, "max_age_hours"),
    ({"timer": {"on_calendar": "daily; rm -rf /"}}, "on_calendar"),
    ({"surprise": 1}, "unknown key"),
    ({"databases": [{"name": "sso", "kind": "postgres", "service": "x"}]}, "reserved"),
    ({"databases": [{"name": "a", "kind": "mysql", "service": "x"}]}, "postgres"),
    ({"databases": [{"name": "a", "kind": "postgres", "service": "x y"}]}, "service"),
    ({"databases": [{"name": "a", "kind": "postgres", "service": "x"}, {"name": "a", "kind": "postgres", "service": "y"}]}, "used twice"),
    ({"s3": {"bucket": "Bad_Bucket"}}, "bucket"),
    ({"allow_same_disk": "yes"}, "allow_same_disk"),
    ({"deep_tmpfs_mb": 8}, "deep_tmpfs_mb"),
    ({"deep_tmpfs_mb": True}, "deep_tmpfs_mb"),
    ({"databases": [{"name": "a", "kind": "postgres", "service": "x", "data_dir": "var/data/a"}]}, "data_dir"),
    ({"databases": [{"name": "a", "kind": "postgres", "service": "x", "data_dir": "/var/data/../etc"}]}, "data_dir"),
    ({"databases": [{"name": "a", "kind": "postgres", "service": "x", "data_dir": "/"}]}, "data_dir"),
    ({"databases": [{"name": "a", "kind": "postgres", "service": "x", "data_dir": "/var/data"}]}, "never /var/data itself"),
    ({"databases": [{"name": "a", "kind": "postgres", "service": "x", "data_dir": "/var/data/*"}]}, "wildcard"),
    ({"databases": [{"name": "a", "kind": "postgres", "service": "x", "data_dir": "/var/data/shop/pg*"}]}, "wildcard"),
    ({"databases": [{"name": "a", "kind": "postgres", "service": "x", "data_dir": "/var/data/shop/{a,b}"}]}, "wildcard"),
    ({"databases": [{"name": "a", "kind": "postgres", "service": "x", "data_dir": "/var/data//shop/pg"}]}, "no .., ., // or wildcard"),
    ({"databases": [{"name": "a", "kind": "postgres", "service": "x", "data_dir": "/srv/shop/postgres/data"}]}, "below /var/data"),
    ({"databases": [{"name": "a", "kind": "postgres", "service": "x", "data_dir": "/var/data/shop/./pg"}]}, "no .., ., // or wildcard"),
    ({"mountpoint": "/mnt/other", "path": "/srv/backups"}, "at or under it"),
    ({"mountpoint": "relative"}, "mountpoint"),
])

def test_invalid_backup_sections_are_refused(over, needle):
    errs = settings_mod.validate(raw_settings(**over))
    assert any(needle in e for e in errs), errs


def test_a_databases_own_data_dir_is_accepted():
    for ok in ("/var/data/shop/postgres", "/var/data/shop/postgres/", "/var/data/shop/db/pgdata"):
        assert settings_mod.validate(raw_settings(databases=[{"name": "a", "kind": "postgres", "service": "x", "data_dir": ok}])) == []
    assert settings_mod.validate(raw_settings(mountpoint="/mnt/disk", path="/mnt/disk/estate")) == []


def test_repository_strings():
    s3 = settings_mod.parse(raw_settings(target="s3", s3={"endpoint": "https://s3.example.com", "bucket": "example-bucket", "prefix": "estate"}))
    assert backup_settings.repository(s3["backup"]) == "s3:https://s3.example.com/example-bucket/estate"
    aws = settings_mod.parse(raw_settings(target="s3", s3={"bucket": "example-bucket"}))
    assert backup_settings.repository(aws["backup"]) == "s3:s3.amazonaws.com/example-bucket"


def test_engine_refuses_when_not_configured(tmp_path):
    raw = raw_settings()
    del raw["backup"]
    with pytest.raises(EstateError) as e:
        backup.Engine(tmp_path, settings_mod.parse(raw))
    assert e.value.code == 64


# ------------------------------------------------------------------- setup --

@needs_restic
def test_setup_creates_vault_and_repository_and_generates_a_password(world):
    eng, res = world.setup()
    assert res.extra["generated_password"] is True
    creds = kit.decrypt(world.inst / backup.VAULT_FILE)
    assert len(creds["restic_password"]) >= 32 and creds["s3_access_key_id"] == ""
    assert (world.repo / "config").exists()
    assert oct((world.inst / backup.VAULT_FILE).stat().st_mode & 0o777) == "0o600"
    assert not (world.units / "sk-estate-backup.timer").exists()  # the timer is opt-in
    assert "reveal-key" in res.next_action
    out = "\n".join(res.lines)
    assert creds["restic_password"] not in out


@needs_restic
def test_setup_is_idempotent_and_keeps_the_password(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    first = kit.decrypt(world.inst / backup.VAULT_FILE)
    _, res = world.setup()
    assert not any(s["changed"] for s in res.steps)
    assert kit.decrypt(world.inst / backup.VAULT_FILE) == first and first["restic_password"] == RESTIC_PW


@needs_restic
def test_setup_refuses_to_swap_the_repository_password(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    with pytest.raises(EstateError) as e:
        world.setup("restic_password: test-other-password-not-real\n")
    assert e.value.code == 65 and "test-other" not in str(e.value) and RESTIC_PW not in str(e.value)


def test_credentials_file_must_be_root_only_and_known_keys(tmp_path):
    f = tmp_path / "c.yml"
    f.write_text("restic_password: test-credential-not-real\n")
    os.chmod(f, 0o644)
    with pytest.raises(EstateError, match="readable by others"):
        backup.read_credentials(str(f))
    os.chmod(f, 0o600)
    assert backup.read_credentials(str(f)) == {"restic_password": "test-credential-not-real"}
    f.write_text("restic_pasword: test-typo-secret-not-real\n")
    with pytest.raises(EstateError) as e:
        backup.read_credentials(str(f))
    assert "test-typo-secret-not-real" not in str(e.value)


def test_s3_setup_names_the_missing_keys_not_the_values(tmp_path, monkeypatch):
    monkeypatch.setattr(backup.shutil, "which", lambda name: "/usr/bin/restic")  # fails before restic runs; no binary needed
    w = World(tmp_path, target="s3", path="", s3={"endpoint": "https://s3.example.com", "bucket": "example-bucket"})
    with pytest.raises(EstateError) as e:
        w.setup(f"restic_password: {RESTIC_PW}\n")
    assert "s3_access_key_id" in str(e.value) and RESTIC_PW not in str(e.value)


def test_local_path_inside_the_backed_up_tree_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(backup.shutil, "which", lambda name: "/usr/bin/restic")  # fails before restic runs; no binary needed
    w = World(tmp_path)
    w.settings["backup"]["path"] = str(w.data / "repo")
    with pytest.raises(EstateError, match="is inside"):
        w.setup()


@needs_restic
def test_s3_credentials_reach_restic_by_environment_only(tmp_path):
    w = World(tmp_path, target="s3", path="", s3={"endpoint": "https://s3.example.com", "bucket": "example-bucket", "region": "us-east-1"})
    eng = w.engine()
    eng.setup_called = False
    # no network: only look at how restic would be called
    creds = {"restic_password": RESTIC_PW, "s3_access_key_id": S3_ID, "s3_secret_access_key": S3_SECRET}
    w.inst.joinpath(backup.VAULT_FILE).write_text("")
    eng.creds = creds
    env = eng.env()
    assert env["RESTIC_REPOSITORY"] == "s3:https://s3.example.com/example-bucket"
    assert env["RESTIC_PASSWORD"] == RESTIC_PW and env["AWS_ACCESS_KEY_ID"] == S3_ID
    assert env["AWS_SECRET_ACCESS_KEY"] == S3_SECRET and env["AWS_DEFAULT_REGION"] == "us-east-1"


def test_operator_environment_does_not_leak_into_restic(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-operator-key-not-real")
    monkeypatch.setenv("RESTIC_REPOSITORY", "/somewhere/else")
    monkeypatch.setenv("SK_ESTATE_CLOUDFLARE_API_TOKEN", "test-token-not-real")
    w = World(tmp_path)
    eng = w.engine()
    eng.creds = {"restic_password": RESTIC_PW}
    env = eng.env()
    assert env["RESTIC_REPOSITORY"] == str(w.repo)
    assert "AWS_ACCESS_KEY_ID" not in env and "SK_ESTATE_CLOUDFLARE_API_TOKEN" not in env


# ------------------------------------------------------------------- timer --

def _timer_world(tmp, **over):
    return World(tmp, timer={"enabled": True, "on_calendar": "*-*-* 02:15:00"}, **over)


@needs_restic
def test_timer_is_installed_only_when_opted_in_and_holds_no_secret(tmp_path):
    w = _timer_world(tmp_path)
    eng, res = w.setup(f"restic_password: {RESTIC_PW}\n")
    svc = (w.units / "sk-estate-backup.service").read_text()
    tim = (w.units / "sk-estate-backup.timer").read_text()
    assert f"backup --instance {w.inst}" in svc and "OnCalendar=*-*-* 02:15:00" in tim and "Persistent=true" in tim
    assert RESTIC_PW not in svc + tim and "restic_password" not in svc + tim
    assert ["systemctl", "enable", "--now", "sk-estate-backup.timer"] in w.argv
    assert any(s["id"] == "timer" and s["changed"] for s in res.steps)
    _, again = w.setup()
    assert not any(s["changed"] for s in again.steps)


@needs_restic
def test_turning_the_timer_off_removes_our_units(tmp_path):
    w = _timer_world(tmp_path)
    w.setup(f"restic_password: {RESTIC_PW}\n")
    w.settings["backup"]["timer"]["enabled"] = False
    _, res = w.setup()
    assert not (w.units / "sk-estate-backup.timer").exists() and not (w.units / "sk-estate-backup.service").exists()
    assert ["systemctl", "disable", "--now", "sk-estate-backup.timer"] in w.argv
    assert "removed" in [s for s in res.steps if s["id"] == "timer"][0]["detail"]


def test_unit_refuses_a_path_systemd_would_misread(tmp_path):
    w = World(tmp_path / "with space", timer={"enabled": True})
    with pytest.raises(EstateError, match="systemd unit"):
        w.engine().unit_texts()


# ------------------------------------------------------------------ backup --

@needs_restic
def test_backup_snapshots_dump_instance_and_data_and_cleans_up(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    eng = world.engine()
    res = eng.run_backup()
    snap = res.extra["snapshot"]
    assert len(snap) == 8
    assert not (world.inst / backup.STAGING_REL).exists()  # the plaintext dump does not stay on disk
    rec = backup.read_record(world.inst)
    assert rec["last_success"]["snapshot"] == snap and rec["last_success"]["dumps"] == ["sso"]
    assert rec["last_attempt"]["ok"] is True
    listing = world.restic("ls", "latest", "--tag", "sk-estate").out
    assert str(world.data / "myapp" / "notes.txt") in listing
    assert str(world.inst / "estate.yml") in listing and str(world.pw) in listing
    assert "dumps/sso.pgdump" in listing and "manifest.json" in listing
    assert "/framework" not in listing and "/venv/" not in listing  # rebuilt from the pin


@needs_restic
def test_no_secret_is_ever_on_a_command_line_or_in_the_output(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    res = world.engine().run_backup()
    world.engine().run_check()
    blob = world.all_args() + "\n".join(res.lines) + json.dumps(res.extra)
    assert RESTIC_PW not in blob and "test-vault-pass-not-real" not in blob
    assert RESTIC_PW not in (world.inst / backup.RECORD_REL).read_text()


@needs_restic
def test_a_failed_dump_stops_the_run_before_any_snapshot(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.dump_fail = True
    with pytest.raises(EstateError) as e:
        world.engine().run_backup()
    assert "dump of sso failed" in str(e.value) and RESTIC_PW not in str(e.value)  # the fake dump's stderr quotes it
    assert not (world.inst / backup.STAGING_REL).exists()
    rec = backup.read_record(world.inst)
    assert rec["last_attempt"]["ok"] is False and "last_success" not in rec
    assert world.restic("snapshots", "--json").out.strip() in ("null", "[]")


@needs_restic
def test_an_estate_without_sso_yet_skips_the_builtin_dump(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.sso_present = False
    res = world.engine().run_backup()
    assert "skipped dump of sso" in "\n".join(res.lines)
    assert backup.read_record(world.inst)["last_success"]["dumps"] == []


@needs_restic
def test_a_listed_database_whose_container_is_gone_fails_the_run(world):
    world.settings["backup"]["databases"] = [{"name": "shop", "kind": "postgres", "service": "shop_db", "database": "shop", "user": "shop"}]
    world.setup(f"restic_password: {RESTIC_PW}\n")
    eng = world.engine()
    orig = eng.container_of
    eng.container_of = lambda svc: None if svc == "shop_db" else orig(svc)
    with pytest.raises(EstateError, match="no running container for service shop_db"):
        eng.run_backup()


@needs_restic
def test_listed_database_is_dumped_with_the_users_database_and_no_password_argument(world):
    world.settings["backup"]["databases"] = [{"name": "shop", "kind": "postgres", "service": "shop_db", "database": "shop", "user": "shopuser"}]
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    shop = [a for a in world.argv if a[:2] == ["docker", "exec"] and "shopuser" in a][0]
    assert shop[-2:] == ["shopuser", "shop"] and shop[4] == "sh" or "pg_dump" in " ".join(shop)
    assert set(backup.read_record(world.inst)["last_success"]["dumps"]) == {"sso", "shop"}


@needs_restic
def test_retention_flags_follow_the_settings(world):
    world.settings["backup"]["keep"] = {"daily": 3, "weekly": 0, "monthly": 2}
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    forget = [a for a in world.argv if a[:2] == ["restic", "forget"]][0]
    assert "--keep-daily" in forget and forget[forget.index("--keep-daily") + 1] == "3"
    assert "--keep-monthly" in forget and "--keep-weekly" not in forget and "--prune" in forget


@needs_restic
def test_backup_without_setup_says_what_to_run(world):
    with pytest.raises(EstateError) as e:
        world.engine().run_backup()
    assert e.value.code == 64 and "--setup" in (e.value.next_action or "")


# ----------------------------------------------------------- restore check --

@needs_restic
def test_restore_check_passes_on_a_good_backup_and_cleans_its_scratch(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    res = world.engine().run_check()
    assert res.ok, res.lines
    ids = {c["id"]: c["status"] for c in res.checks}
    assert ids["backup.restore"] == "pass" and ids["backup.dumps"] == "pass" and ids["backup.vault_password"] == "pass"
    assert not any(p.name.startswith(backup.SCRATCH_PREFIX) for p in (world.inst / backup.DIR_REL).iterdir())
    assert backup.read_record(world.inst)["last_check"]["ok"] is True


@needs_restic
def test_full_check_detects_a_damaged_repository(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    packs = [p for p in (world.repo / "data").rglob("*") if p.is_file()]
    victim = max(packs, key=lambda p: p.stat().st_size)
    victim.chmod(0o600)  # restic writes its files read-only
    raw = bytearray(victim.read_bytes())
    for i in range(0, len(raw), 997):
        raw[i] ^= 0xFF
    victim.write_bytes(bytes(raw))
    res = world.engine().run_check(full=True)
    assert not res.ok and res.exit_code == 1
    assert backup.read_record(world.inst)["last_check"]["ok"] is False


@needs_restic
def test_check_with_no_snapshot_is_a_clear_failure(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    with pytest.raises(EstateError, match="no sk-estate snapshot"):
        world.engine().run_check()


@needs_restic
def test_deep_check_loads_the_dump_into_a_throwaway_database(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    base_handler = world.handler

    def handler(argv):
        if argv[:2] == ["docker", "exec"] and "psql" in argv:
            return Proc(0, "42\n")
        if argv[:2] == ["docker", "run"]:
            assert "--network" in argv and argv[argv.index("--network") + 1] == "none"
            tmpfs = argv[argv.index("--tmpfs") + 1]
            assert tmpfs == "/var/lib/postgresql:rw,size=1024m"  # the 18+ images refuse a mount at .../data; RAM is capped
            pgdata = [a for a in argv if a.startswith("PGDATA=")][0].split("=", 1)[1]
            mount = tmpfs.split(":")[0]
            # PGDATA is in the tmpfs, and not at or below .../data (the VOLUME of the 17-and-older images, which Docker
            # would back with an anonymous disk volume) nor at the legacy mount point the 18+ images refuse
            assert pgdata.startswith(mount + "/") and pgdata != mount + "/data" and not pgdata.startswith(mount + "/data/")
            return Proc(0, "cid\n")
        return base_handler(argv)

    world.handler = handler
    res = world.engine().run_check(deep=True)
    assert res.ok, res.lines
    deep = [c for c in res.checks if c["id"] == "backup.deep.sso"][0]
    assert deep["status"] == "pass" and "42 tables" in deep["detail"]
    assert any(a[:4] == ["docker", "rm", "-f", "-v"] for a in world.argv)  # always removed, with its anonymous volumes


@needs_restic
def test_deep_check_never_leaves_the_restored_database_on_disk_for_any_postgres_layout(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    base_handler = world.handler

    def handler(argv):
        if argv[:2] == ["docker", "exec"] and "psql" in argv:
            return Proc(0, "3\n")
        if argv[:2] == ["docker", "run"]:
            return Proc(0, "cid\n")
        return base_handler(argv)

    world.handler = handler
    world.argv.clear()
    assert world.engine().run_check(deep=True).ok
    runs = [a for a in world.argv if a[:2] == ["docker", "run"]]
    assert len(runs) == 1 and "-v" not in runs[0] and "--volume" not in runs[0] and "--mount" not in runs[0]
    rms = [a for a in world.argv if a[:2] == ["docker", "rm"]]
    assert rms and all("-v" in a for a in rms)  # `rm -f` alone keeps an anonymous volume


@needs_restic
def test_deep_check_is_skipped_when_the_memory_for_it_is_not_there(world, monkeypatch):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    monkeypatch.setattr(backup, "mem_available_mb", lambda: 1500)  # 1024 MB tmpfs would take two thirds of it
    world.argv.clear()
    res = world.engine().run_check(deep=True)
    deep = [c for c in res.checks if c["id"] == "backup.deep"][0]
    assert res.ok and deep["status"] == "skip" and "memory" in deep["title"] and "deep_tmpfs_mb" in deep["next_action"]
    assert not [a for a in world.argv if a[:2] == ["docker", "run"]]


@needs_restic
def test_deep_check_names_the_size_limit_when_the_database_does_not_fit(world, monkeypatch):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    monkeypatch.setattr(backup, "mem_available_mb", lambda: 64000)
    base_handler = world.handler

    def handler(argv):
        if argv[:2] == ["docker", "run"]:
            return Proc(0, "cid\n")
        if argv[:2] == ["docker", "exec"] and "pg_restore" in argv:
            return Proc(1, "", "pg_restore: error: could not write: No space left on device")
        return base_handler(argv)

    world.handler = handler
    res = world.engine().run_check(deep=True)
    deep = [c for c in res.checks if c["id"] == "backup.deep.sso"][0]
    assert deep["status"] == "fail" and "backup.deep_tmpfs_mb" in deep["next_action"]


# ----------------------------------------------------------------- restore --

@needs_restic
def test_wipe_a_volume_restore_it_and_the_data_is_back(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    want = (world.data / "myapp" / "notes.txt").read_bytes()
    big = (world.data / "myapp" / "big.bin").read_bytes()
    shutil.rmtree(world.data / "myapp")  # the volume is gone
    out = world.tmp / "restored"
    res = world.engine().run_restore(str(out), None, [])
    got = out / str(world.data).lstrip("/") / "myapp"
    assert (got / "notes.txt").read_bytes() == want and (got / "big.bin").read_bytes() == big
    assert not (world.data / "myapp").exists()  # nothing live was touched
    assert (out / str(world.inst).lstrip("/") / backup.STAGING_REL / "dumps" / "sso.pgdump").read_bytes() == FAKE_DUMP
    assert "Nothing live was touched" in "\n".join(res.lines)


@needs_restic
def test_restore_only_one_path(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    out = world.tmp / "restored"
    world.engine().run_restore(str(out), None, [str(world.data / "myapp" / "notes.txt")])
    files = [p for p in out.rglob("*") if p.is_file()]
    assert [p.name for p in files] == ["notes.txt"]


@needs_restic
@pytest.mark.parametrize("where", ["live_data", "instance", "root", "not_empty"])
def test_restore_never_lands_on_live_data_or_a_full_directory(world, where):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    target = {"live_data": str(world.data / "myapp"), "instance": str(world.inst / "x"), "root": "/",
              "not_empty": str(world.repo)}[where]
    with pytest.raises(EstateError) as e:
        world.engine().run_restore(target, None, [])
    assert e.value.code == 64


@needs_restic
def test_restore_refuses_a_symlink_into_live_data(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    empty = world.data / "myapp" / "empty-dir"
    empty.mkdir()
    link = world.tmp / "innocent-looking"
    link.symlink_to(empty)
    before = sorted(p.name for p in (world.data / "myapp").rglob("*"))
    with pytest.raises(EstateError) as e:
        world.engine().run_restore(str(link), None, [])
    assert e.value.code == 64
    assert sorted(p.name for p in (world.data / "myapp").rglob("*")) == before  # nothing was written into live data


@needs_restic
def test_restore_refuses_a_path_through_a_symlink_to_the_instance(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    link = world.tmp / "elsewhere"
    link.symlink_to(world.inst)
    before = sorted(p.name for p in world.inst.rglob("*"))
    with pytest.raises(EstateError) as e:
        world.engine().run_restore(str(link / "newdir"), None, [])
    assert e.value.code == 64
    assert sorted(p.name for p in world.inst.rglob("*")) == before and not (world.inst / "newdir").exists()


@needs_restic
def test_restore_refuses_a_symlink_even_to_a_harmless_directory(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    harmless = world.tmp / "scratch"
    harmless.mkdir()
    link = world.tmp / "link-to-scratch"
    link.symlink_to(harmless)
    with pytest.raises(EstateError) as e:
        world.engine().run_restore(str(link), None, [])
    assert e.value.code == 64 and "symbolic link" in str(e.value)


@needs_restic
def test_restore_into_a_normal_directory_under_a_symlinked_parent_still_works(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    real = world.tmp / "mnt-real"
    real.mkdir()
    (world.tmp / "mnt").symlink_to(real)  # like /srv/work on a host with a separate NVMe
    world.engine().run_restore(str(world.tmp / "mnt" / "out"), None, [])
    assert (real / "out" / str(world.inst).lstrip("/") / "estate.yml").is_file()


@needs_restic
def test_a_link_planted_after_the_guards_is_not_followed_or_chmoded(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    live = world.data / "empty-volume"  # an empty live directory passes the "is it empty" test, so only the link check protects it
    live.mkdir()
    os.chmod(live, 0o755)
    out = world.tmp / "restored"
    eng = world.engine()
    real = eng.latest_snapshot

    def plant(*a, **k):  # an attacker swaps the target for a link once the guards have passed
        out.symlink_to(live)
        return real(*a, **k)

    eng.latest_snapshot = plant
    with pytest.raises(EstateError) as e:
        eng.run_restore(str(out), None, [])
    assert e.value.code == 64
    assert (os.stat(live).st_mode & 0o777) == 0o755  # not chmod-ed through the link
    assert list(live.iterdir()) == []  # and nothing was restored into it


@needs_restic
def test_a_second_mount_of_the_live_data_is_refused_by_identity(world, monkeypatch):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    other = world.tmp / "second-mount"  # stands for a bind mount: another path, the same device and inode
    other.mkdir()
    (other / "inside").mkdir()
    real_stat = Path.stat
    live = real_stat(world.data)

    def stat(self, *a, **k):
        return live if str(self) == str(other) else real_stat(self, *a, **k)

    monkeypatch.setattr(Path, "stat", stat)
    with pytest.raises(EstateError) as e:
        world.engine().run_restore(str(other / "inside"), None, [])
    assert e.value.code == 64 and "second mount" in str(e.value)
    assert list((other / "inside").iterdir()) == []


@needs_restic
def test_a_deep_check_sweeps_throwaway_databases_a_killed_run_left_behind(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    world.stale = "dead1111\ndead2222\n"
    world.argv.clear()
    world.engine().run_check()  # not deep: docker is not touched for the sweep
    assert not [a for a in world.argv if a[:2] == ["docker", "rm"]]
    world.engine().run_check(deep=True)
    sweep = [a for a in world.argv if a[:2] == ["docker", "ps"] and "-aq" in a][0]
    assert any(x.startswith("name=^sk-estate-restorecheck-") for x in sweep)
    assert ["docker", "rm", "-f", "-v", "dead1111", "dead2222"] in world.argv


def test_restic_times_are_compared_as_instants_not_strings():
    assert backup.parse_rtime("2026-12-18T23:00:00.123456789-05:00") > backup.parse_rtime("2026-12-19T01:00:00.5Z")  # 04:00Z the next day
    assert "2026-12-18T23:00:00-05:00" < "2026-12-19T01:00:00+00:00"  # which is what comparing the strings got wrong
    assert backup.parse_rtime("nonsense") is None and backup.parse_rtime(None) is None
    older, newer = {"time": "2026-12-19T01:00:00Z"}, {"time": "2026-12-18T23:00:00-05:00"}
    assert backup.snap_time(newer) > backup.snap_time(older)


def test_the_newest_snapshot_is_chosen_by_instant(tmp_path):
    w = World(tmp_path)
    w.clock = NOW + timedelta(days=3)  # both are in the past
    eng = w.engine()
    snaps = [{"id": "1" * 64, "time": "2026-12-19T01:00:00Z"}, {"id": "2" * 64, "time": "2026-12-18T23:00:00-05:00"}]
    eng.restic = lambda args, timeout=0: Proc(0, json.dumps(snaps))
    assert eng.latest_snapshot()["id"] == "2" * 64


@needs_restic
def test_a_snapshot_from_a_clock_that_ran_ahead_does_not_make_the_next_partial_stale(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.clock = NOW + timedelta(days=5)  # the clock ran ahead for one complete run
    world.engine().run_backup()
    world.clock = NOW  # and was corrected
    locked = world.data / "myapp" / "locked.bin"
    locked.write_text("x")
    if os.geteuid() != 0:
        os.chmod(locked, 0)
    try:
        res = world.engine().run_backup()
    finally:
        os.chmod(locked, 0o600)
    rec = backup.read_record(world.inst)["last_success"]
    snaps = _snaps(world)
    assert rec["snapshot_full"] in [x["id"] for x in snaps]  # the id recorded is a snapshot that exists
    assert len(snaps) == 2
    if os.geteuid() != 0:
        assert rec["partial"] and "sk-estate-partial" in [t for x in snaps if x["id"] == rec["snapshot_full"] for t in x["tags"]]
    assert not [w for w in res.extra["warnings"] if "removed the snapshot" in w]


def _retention_calls(world, monkeypatch, snaps, own):
    eng = world.engine()
    seq = iter([snaps, [x for x in snaps]])  # listed before and after the (fake) forget
    monkeypatch.setattr(eng, "_snapshots", lambda: next(seq, snaps))
    calls = []
    eng.restic = lambda args, timeout=0: (calls.append(args), Proc(0, ""))[1]
    warnings: list[str] = []
    reason = eng._retention(warnings, own * 64)
    return calls, reason, warnings


def test_a_superseded_partial_goes_and_a_newer_one_stays(world, monkeypatch):
    snaps = [
        {"id": "a" * 64, "time": "2026-12-18T11:00:00Z", "tags": ["sk-estate", "sk-estate-partial"]},   # older than b: superseded
        {"id": "b" * 64, "time": "2026-12-18T11:30:00+00:00", "tags": ["sk-estate"]},
        {"id": "c" * 64, "time": "2026-12-18T11:45:00.123456789+00:00", "tags": ["sk-estate", "sk-estate-partial"]},  # this run's
    ]
    calls, reason, warnings = _retention_calls(world, monkeypatch, snaps, "c")
    assert reason == "" and [c for c in calls if c[0] == "forget" and "--tag" not in c] == [["forget", "a" * 64]]
    assert any("--prune" in c for c in calls)


def test_a_wrong_clock_stops_every_forget(world, monkeypatch):
    base = [{"id": "a" * 64, "time": "2026-12-18T11:00:00Z", "tags": ["sk-estate", "sk-estate-partial"]},
            {"id": "b" * 64, "time": "2026-12-18T11:30:00Z", "tags": ["sk-estate"]}]
    own = {"id": "c" * 64, "time": "2026-12-18T11:45:00Z", "tags": ["sk-estate", "sk-estate-partial"]}
    # a snapshot dated a week ahead
    calls, reason, warnings = _retention_calls(world, monkeypatch, base + [own, {"id": "d" * 64, "time": "2026-12-25T00:00:00Z", "tags": ["sk-estate"]}], "c")
    assert "after now" in reason and not [c for c in calls if c[0] == "forget"] and warnings
    # one dated 4 minutes ahead is inside the tolerance, 6 minutes is not
    near = {"id": "d" * 64, "time": "2026-12-18T12:04:00Z", "tags": ["sk-estate"]}
    calls, reason, _ = _retention_calls(world, monkeypatch, base + [own, near], "c")
    assert "not the newest" in reason  # inside the tolerance, but newer than this run's snapshot
    far = dict(near, time="2026-12-18T12:06:00Z")
    calls, reason, _ = _retention_calls(world, monkeypatch, base + [own, far], "c")
    assert "after now" in reason
    # this run's own snapshot is older than another one: the clock went backwards
    older_own = dict(own, time="2026-12-18T11:10:00Z")
    calls, reason, _ = _retention_calls(world, monkeypatch, [base[0], base[1], older_own], "c")
    assert "not the newest" in reason and not [c for c in calls if c[0] == "forget"]


def test_a_run_whose_own_snapshot_is_gone_after_retention_fails(world, monkeypatch):
    own = {"id": "c" * 64, "time": "2026-12-18T11:45:00Z", "tags": ["sk-estate"]}
    eng = world.engine()
    lists = iter([[own], []])  # present before pruning, gone after
    monkeypatch.setattr(eng, "_snapshots", lambda: next(lists))
    eng.restic = lambda args, timeout=0: Proc(0, "")
    with pytest.raises(EstateError) as e:
        eng._retention([], "c" * 64)
    assert e.value.code == 1 and "removed the snapshot this run wrote" in str(e.value)


def test_a_run_that_cannot_find_its_own_snapshot_fails(world, monkeypatch):
    eng = world.engine()
    monkeypatch.setattr(eng, "_snapshots", lambda: [])
    eng.restic = lambda args, timeout=0: Proc(0, "")
    with pytest.raises(EstateError):
        eng._retention([], "c" * 64)


@needs_restic
def test_a_clock_a_year_behind_neither_loses_the_new_snapshot_nor_looks_healthy(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    for k in range(6):  # six monthly snapshots (the default keeps six)
        world.clock = NOW - timedelta(days=400) + timedelta(days=30 * k)
        world.engine().run_backup()
    assert len(_snaps(world)) == 6
    for night in range(2):  # and it repeats every night until the clock is fixed
        world.clock = NOW - timedelta(days=800) + timedelta(days=night)
        res = world.engine().run_backup()
        snaps = _snaps(world)
        rec = backup.read_record(world.inst)["last_success"]
        assert rec["snapshot_full"] in [x["id"] for x in snaps]  # the recorded snapshot exists
        assert len(snaps) == 7 + night  # nothing was forgotten, old or new
        assert "after now" in rec["retention_skipped"] and any("not pruned" in w for w in res.extra["warnings"])
        row = backup.doctor_row(world.settings, world.inst, world.clock)
        assert row.status == "warn" and "clock looks wrong" in row.title and "after now" in row.detail


@needs_restic
def test_the_clock_corrected_prunes_again(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.clock = NOW + timedelta(days=200)
    world.engine().run_backup()
    world.clock = NOW
    world.engine().run_backup()
    assert "retention_skipped" in backup.read_record(world.inst)["last_success"]
    world.clock = NOW + timedelta(days=201)  # once the clock has caught up, nothing is dated after now
    world.engine().run_backup()
    assert "retention_skipped" not in backup.read_record(world.inst)["last_success"]


@needs_restic
@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a mode 000 file")
def test_the_snapshot_this_run_wrote_survives_retention_in_a_real_repository(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.clock = NOW
    world.engine().run_backup()  # a complete snapshot at NOW
    locked = world.data / "myapp" / "locked.bin"
    locked.write_text("x")
    os.chmod(locked, 0)
    try:
        world.clock = NOW - timedelta(hours=2)  # a partial snapshot dated before it
        world.engine().run_backup()
    finally:
        os.chmod(locked, 0o600)
    own = backup.read_record(world.inst)["last_success"]["snapshot_full"]
    world.clock = NOW + timedelta(hours=1)
    eng = world.engine()
    eng.load_creds()
    reason = eng._retention([], own)  # the stale-partial rule would remove `own`: it is older than the complete one
    assert reason and own in [x["id"] for x in _snaps(world)] and len(_snaps(world)) == 2


@needs_restic
def test_check_and_restore_default_to_the_last_successful_backup_not_a_future_dated_one(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.clock = NOW + timedelta(days=200)  # the clock ran ahead for one run
    world.engine().run_backup()
    world.clock = NOW  # and was corrected
    (world.data / "myapp" / "after-the-fix.txt").write_text("written after the clock was fixed\n")
    world.engine().run_backup()
    want = backup.read_record(world.inst)["last_success"]["snapshot_full"]
    res = world.engine().run_check()
    snap_row = [c for c in res.checks if c["id"] == "backup.snapshot"][0]
    assert want[:8] in snap_row["detail"] and "the last successful backup" in snap_row["detail"]
    out = world.tmp / "restored"
    r = world.engine().run_restore(str(out), None, [])
    assert (out / str(world.data).lstrip("/") / "myapp" / "after-the-fix.txt").is_file()
    assert want[:8] in r.lines[0] and "the last successful backup" in r.lines[0]


@needs_restic
def test_without_a_record_the_newest_snapshot_not_dated_in_the_future_is_chosen(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.clock = NOW + timedelta(days=200)
    world.engine().run_backup()
    world.clock = NOW
    (world.data / "myapp" / "after-the-fix.txt").write_text("x\n")
    world.engine().run_backup()
    want = backup.read_record(world.inst)["last_success"]["snapshot_full"]
    (world.inst / backup.RECORD_REL).unlink()  # e.g. the offline record was lost
    eng = world.engine()
    eng.load_creds()
    snap = eng.latest_snapshot()
    assert snap["id"] == want and "dated in the future were ignored" in snap["_why"]
    world.clock = NOW - timedelta(days=400)  # every snapshot is dated after now
    eng = world.engine()
    eng.load_creds()
    assert "all are dated in the future" in eng.latest_snapshot()["_why"]


@needs_restic
def test_a_mountpoint_that_is_a_symlink_to_a_mount_is_resolved(tmp_path, monkeypatch):
    real = tmp_path / "real-mount"
    real.mkdir()
    link = tmp_path / "mnt-link"
    link.symlink_to(real)
    w = World(tmp_path, allow_same_disk=True, mountpoint=str(link), path=str(link / "repo"))
    seen = []
    monkeypatch.setattr(backup, "is_mount", lambda p: (seen.append(p), p == str(real))[1])  # only the real directory is a mount
    w.setup(f"restic_password: {RESTIC_PW}\n")
    assert str(real) in seen and w.engine().run_backup().extra["snapshot"]


@needs_restic
def test_a_restore_may_go_beside_the_vault_password_file(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    out = world.pw.parent / "restored"  # in the directory of the vault password file: the file itself is what is guarded
    world.engine().run_restore(str(out), None, [])
    assert (out / str(world.inst).lstrip("/") / "estate.yml").is_file()
    with pytest.raises(EstateError):  # but never onto the file's path
        world.engine().run_restore(str(world.pw), None, [])


# ------------------------------------------------- what a listed database is --

DB_SHOP = {"name": "shop", "kind": "postgres", "service": "shop_db", "database": "shop", "user": "shopuser"}


APP = "skapp-prod"  # the starter's app volumes: /var/data/skapp-<env>/<name>/<subdir>


def _shop_pg(world, layout=".", uploads=True):
    """The shop app's Postgres volume at /var/data/skapp-prod/shop/postgres; `layout` is where the data directory sits in it
    ('.' for 17 and older mounts, 'pgdata', or '18/docker' for the 18+ images)."""
    live = world.data / APP / "shop" / "postgres"
    pgroot = live / layout
    (pgroot / "base").mkdir(parents=True)
    (pgroot / "base" / "16384").write_bytes(os.urandom(5000))
    (pgroot / "PG_VERSION").write_text("16\n")
    if uploads:
        (world.data / APP / "shop" / "uploads").mkdir()
        (world.data / APP / "shop" / "uploads" / "invoice.pdf").write_bytes(b"pdf")
    return live


@needs_restic
@pytest.mark.parametrize("layout", [".", "pgdata", "18/docker"])
def test_a_listed_databases_live_data_dir_is_not_in_the_snapshot(world, layout):
    live = _shop_pg(world, layout)
    world.settings["backup"]["databases"] = [dict(DB_SHOP, data_dir=str(live))]
    world.setup(f"restic_password: {RESTIC_PW}\n")
    res = world.engine().run_backup()
    listing = world.restic("ls", "latest", "--tag", "sk-estate").out
    assert "shop/postgres" not in listing and "dumps/shop.pgdump" in listing and str(world.data / "myapp" / "notes.txt") in listing
    assert str(world.data / APP / "shop" / "uploads" / "invoice.pdf") in listing  # the app's own files stay
    assert not [w for w in res.extra["warnings"] if "data_dir" in w]


@needs_restic
def test_a_volume_that_holds_only_the_database_may_be_named_whole(world):
    live = _shop_pg(world, "pgdata", uploads=False)  # /var/data/skapp-prod/shop holds only postgres/
    world.settings["backup"]["databases"] = [dict(DB_SHOP, data_dir=str(live.parent))]
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    assert "shop/postgres" not in world.restic("ls", "latest", "--tag", "sk-estate").out


def _refused_data_dir(world, data_dir, needle):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.settings["backup"]["databases"] = [dict(DB_SHOP, data_dir=data_dir)]  # settings changed after setup (or never validated)
    with pytest.raises(EstateError) as e:
        world.engine().run_backup()
    assert e.value.code == 65 and needle in str(e.value), str(e.value)
    assert backup.read_record(world.inst)["last_attempt"]["ok"] is False
    assert "last_success" not in backup.read_record(world.inst)  # nothing was snapshotted with data left out
    assert world.restic("snapshots", "--json").out.strip() in ("[]", "null", "")


@needs_restic
@pytest.mark.parametrize("what", ["root", "instance", "sso_parent", "outside", "above_root"])
def test_a_data_dir_that_would_drop_more_than_the_database_is_refused(world, what):
    _shop_pg(world)
    (world.data / "runtime" / "sksso-prod" / "postgres").mkdir(parents=True)
    bad = {"root": str(world.data), "instance": str(world.inst),
           "sso_parent": str(world.data / "runtime" / "sksso-prod"), "outside": str(world.tmp / "elsewhere" / "a" / "b"),
           "above_root": str(world.tmp)}[what]
    _refused_data_dir(world, bad, "data_dir")


@needs_restic
def test_the_starters_whole_app_volume_is_refused_and_names_the_postgres_directory(world):
    """/var/data/skapp-<env>/<name>: postgres/ next to uploads/. The depth is right, the directory is not."""
    live = _shop_pg(world, "pgdata")
    _refused_data_dir(world, str(live.parent), f"the Postgres data is in {live / 'pgdata'}")


@needs_restic
def test_the_env_directory_and_the_runtime_layout_are_refused_too(world):
    live = _shop_pg(world)
    _refused_data_dir(world, str(world.data / APP), "Postgres data is in")
    rt = world.data / "runtime" / "shop-prod"  # postgres/ and redis/ side by side, as the framework's own roles lay them out
    (rt / "postgres" / "base").mkdir(parents=True)
    (rt / "postgres" / "PG_VERSION").write_text("16\n")
    (rt / "redis").mkdir()
    (rt / "redis" / "dump.rdb").write_bytes(b"redis")
    with pytest.raises(EstateError) as e:
        world.engine_with(data_dir=str(rt)).run_backup()
    assert e.value.code == 65 and f"the Postgres data is in {rt / 'postgres'}" in str(e.value)
    assert f"data_dir: {rt / 'postgres'}" in e.value.next_action  # the path to copy


@needs_restic
def test_a_data_dir_with_no_postgres_in_it_is_refused(world):
    d = world.data / APP / "shop" / "cache"
    d.mkdir(parents=True)
    (d / "thumbnails.bin").write_bytes(b"x")
    _refused_data_dir(world, str(d), "no PG_VERSION")


@needs_restic
def test_a_data_dir_that_does_not_exist_is_refused(world):
    _refused_data_dir(world, str(world.data / APP / "shop" / "postgres"), "no PG_VERSION")


@needs_restic
def test_a_postgres_directory_far_below_is_refused_and_named(world):
    d = world.data / APP / "shop" / "postgres"
    deep = d / "a" / "b" / "c" / "d"
    (deep / "base").mkdir(parents=True)
    (deep / "PG_VERSION").write_text("16\n")
    _refused_data_dir(world, str(d), "the Postgres data is in")


@needs_restic
def test_a_data_dir_that_is_a_symbolic_link_is_refused(world):
    live = _shop_pg(world)
    link = world.data / APP / "shop" / "pg-link"
    link.symlink_to(live)  # excluded by its link name, the files behind it would still be copied
    _refused_data_dir(world, str(link), "symbolic link")
    mid = world.tmp / "elsewhere"
    mid.mkdir()
    (world.data / "via").symlink_to(mid)
    (mid / "x").mkdir()
    (mid / "x" / "PG_VERSION").write_text("16\n")
    world.settings["backup"]["databases"] = [dict(DB_SHOP, data_dir=str(world.data / "via" / "x"))]
    with pytest.raises(EstateError) as e:
        world.engine().run_backup()
    assert "symbolic link" in str(e.value)


@needs_restic
@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a mode 000 directory")
def test_a_data_dir_this_user_cannot_read_says_so(world):
    live = _shop_pg(world)
    os.chmod(live, 0)
    try:
        _refused_data_dir(world, str(live), "cannot be read")
    finally:
        os.chmod(live, 0o700)


@needs_restic
def test_a_data_dir_that_is_not_where_the_service_keeps_its_data_is_refused(world):
    live = _shop_pg(world)
    other = world.data / APP / "shop" / "uploads"
    base_handler = world.handler

    def handler(argv):
        if argv[:3] == ["docker", "service", "inspect"] and "--format" in argv and "Mounts" in " ".join(argv):
            return Proc(0, json.dumps([{"Type": "bind", "Source": str(other), "Target": "/var/lib/postgresql/data"}]))
        return base_handler(argv)

    world.handler = handler
    _refused_data_dir(world, str(live), "is not where service shop_db keeps its data")
    # the matching mount is accepted
    world.handler = lambda argv: (Proc(0, json.dumps([{"Type": "bind", "Source": str(live), "Target": "/var/lib/postgresql/data"}]))
                                  if argv[:3] == ["docker", "service", "inspect"] and "Mounts" in " ".join(argv) else base_handler(argv))
    world.settings["backup"]["databases"] = [dict(DB_SHOP, data_dir=str(live))]
    assert world.engine().run_backup().extra["snapshot"]


@needs_restic
def test_a_stray_pg_version_file_does_not_make_a_directory_a_database(world):
    _shop_pg(world)
    uploads = world.data / APP / "shop" / "uploads"
    (uploads / "PG_VERSION").write_text("an upload that happens to be called this\n")
    _refused_data_dir(world, str(uploads), "no PG_VERSION")


@needs_restic
def test_a_data_dir_inside_any_of_the_services_postgres_mounts_is_accepted(world):
    live = _shop_pg(world)
    other = world.data / APP / "shop" / "uploads"
    base_handler = world.handler
    mounts = [{"Type": "bind", "Source": str(other), "Target": "/var/lib/postgresql"},  # first match is not the database
              {"Type": "bind", "Source": str(live), "Target": "/var/lib/postgresql/data"}]
    world.handler = lambda argv: (Proc(0, json.dumps(mounts)) if argv[:3] == ["docker", "service", "inspect"] and "Mounts" in " ".join(argv)
                                  else base_handler(argv))
    world.settings["backup"]["databases"] = [dict(DB_SHOP, data_dir=str(live))]
    world.setup(f"restic_password: {RESTIC_PW}\n")
    assert world.engine().run_backup().extra["snapshot"]


@needs_restic
def test_the_data_dir_is_checked_again_after_the_dumps(world):
    live = _shop_pg(world, "pgdata", uploads=False)
    world.settings["backup"]["databases"] = [dict(DB_SHOP, data_dir=str(live))]
    world.setup(f"restic_password: {RESTIC_PW}\n")
    real = world.dump

    def dump_then_a_sibling_appears(argv, dest, timeout):
        rc = real(argv, dest, timeout)
        if "shopuser" in argv:  # during the long dump of the listed database
            (live / "late-uploads").mkdir()
        return rc

    world.dump = dump_then_a_sibling_appears
    with pytest.raises(EstateError) as e:
        world.engine().run_backup()
    assert e.value.code == 65 and backup.read_record(world.inst)["last_attempt"]["ok"] is False
    assert "last_success" not in backup.read_record(world.inst)


@needs_restic
def test_setup_refuses_a_misplaced_data_dir_before_anything_is_created(world):
    world.settings["backup"]["databases"] = [dict(DB_SHOP, data_dir=str(world.tmp / "elsewhere" / "a" / "b"))]
    with pytest.raises(EstateError) as e:
        world.setup(f"restic_password: {RESTIC_PW}\n")
    assert e.value.code == 65 and not world.repo.exists()


@needs_restic
def test_a_listed_database_without_data_dir_is_warned_about(world):
    world.settings["backup"]["databases"] = [dict(DB_SHOP)]
    world.setup(f"restic_password: {RESTIC_PW}\n")
    res = world.engine().run_backup()
    assert any("shop has no data_dir" in w for w in res.extra["warnings"])


# --------------------------------------------------- partial snapshots, disks --

def _snaps(world) -> list[dict]:
    return json.loads(world.restic("snapshots", "--json", "--tag", "sk-estate").out or "[]")


@needs_restic
@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a mode 000 file")
def test_nightly_partial_snapshots_neither_push_out_complete_ones_nor_stop_pruning(world):
    """2 complete, 27 partial, 1 complete, with the default retention (the review's reproduction)."""
    world.setup(f"restic_password: {RESTIC_PW}\n")
    locked = world.data / "myapp" / "locked.bin"
    locked.write_text("x")

    def night(day: int, partial: bool):
        world.clock = NOW + timedelta(days=day)
        os.chmod(locked, 0 if partial else 0o600)
        try:
            return world.engine().run_backup()
        finally:
            os.chmod(locked, 0o600)

    for d in (1, 2):
        assert not night(d, False).extra.get("partial")
    for d in range(3, 30):
        night(d, True)
        snaps = _snaps(world)
        assert len([x for x in snaps if "sk-estate-partial" not in x["tags"]]) == 2  # the complete ones stay
        assert len(snaps) <= 2 + 17  # partials are pruned by the keep rules too (7 + 4 + 6 at most): the disk does not fill
    rec = backup.read_record(world.inst)["last_success"]
    assert rec["partial"] is True and rec["partial_streak"] == 27
    row = backup.doctor_row(world.settings, world.inst, world.clock)
    assert row.status == "warn" and "27 backups in a row" in row.title
    night(30, False)  # a complete run supersedes the partials before it
    snaps = _snaps(world)
    assert [x["tags"] for x in snaps] == [["sk-estate"]] * 3
    assert sorted(x["time"][:10] for x in snaps) == sorted((NOW + timedelta(days=d)).astimezone().strftime("%Y-%m-%d") for d in (1, 2, 30))
    assert backup.read_record(world.inst)["last_success"]["partial_streak"] == 0


@needs_restic
@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a mode 000 file")
def test_a_partial_snapshot_is_recorded_under_its_new_id_and_can_be_checked(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    locked = world.data / "myapp" / "locked.bin"
    locked.write_text("x")
    os.chmod(locked, 0)
    try:
        res = world.engine().run_backup()
    finally:
        os.chmod(locked, 0o600)
    snaps = _snaps(world)
    assert len(snaps) == 1 and snaps[0]["id"].startswith(res.extra["snapshot"]) and "sk-estate-partial" in snaps[0]["tags"]
    assert any("could not read" in w or "some files" in w for w in res.extra["warnings"])
    assert world.engine().run_check().ok  # the newest snapshot is still restorable and checked


def test_a_local_target_on_the_filesystem_of_root_is_refused_unless_allowed(tmp_path, monkeypatch):
    w = World(tmp_path, allow_same_disk=False)
    monkeypatch.setattr(backup.shutil, "which", lambda n: "/usr/bin/restic")  # the guard runs before restic does
    monkeypatch.setattr(backup, "device_of", lambda p: 7)  # the same filesystem everywhere
    for call in (lambda e: e.run_setup(None), lambda e: e.run_backup()):
        with pytest.raises(EstateError) as e:
            call(w.engine())
        assert e.value.code == 65 and "same filesystem as /" in str(e.value) and "allow_same_disk" in e.value.next_action
    assert not w.repo.exists()  # nothing was created on the root disk
    assert not (w.inst / backup.VAULT_FILE).exists()


@pytest.mark.parametrize("same_as", ["data", "instance"])
def test_a_filesystem_shared_with_the_data_or_the_instance_is_refused_even_when_not_root(tmp_path, monkeypatch, same_as):
    w = World(tmp_path, allow_same_disk=False)
    monkeypatch.setattr(backup.shutil, "which", lambda n: "/usr/bin/restic")
    target = {"data": str(w.data), "instance": str(w.inst)}[same_as]
    # / is a different filesystem (a separate /srv or /home, a btrfs subvolume, a ZFS dataset): the data or the instance is not
    monkeypatch.setattr(backup, "device_of", lambda p: 5 if p in (target, str(tmp_path), str(w.repo)) else 1 if p == "/" else 3)
    with pytest.raises(EstateError) as e:
        w.engine().run_backup()
    assert e.value.code == 65 and "same filesystem as" in str(e.value)


def test_a_failed_disk_guard_is_a_recorded_failed_attempt(tmp_path, monkeypatch):
    w = World(tmp_path, allow_same_disk=False)
    monkeypatch.setattr(backup.shutil, "which", lambda n: "/usr/bin/restic")
    monkeypatch.setattr(backup, "device_of", lambda p: 7)
    with pytest.raises(EstateError):
        w.engine().run_backup()
    assert backup.read_record(w.inst)["last_attempt"]["ok"] is False


def _own_fs(w, monkeypatch):
    """The backup disk is a filesystem of its own (its mount point is the repo directory)."""
    w.repo.mkdir(exist_ok=True)
    monkeypatch.setattr(backup, "device_of", lambda p: 99 if str(p).startswith(str(w.repo)) else 1)


@needs_restic
def test_a_separate_filesystem_passes_the_guard_and_so_does_the_explicit_override(tmp_path, monkeypatch):
    w = World(tmp_path, allow_same_disk=False)
    _own_fs(w, monkeypatch)
    w.setup(f"restic_password: {RESTIC_PW}\n")
    assert w.engine().run_backup().extra["snapshot"]
    w2 = World(tmp_path / "second", allow_same_disk=True)
    monkeypatch.setattr(backup, "device_of", lambda p: 7)
    w2.setup(f"restic_password: {RESTIC_PW}\n")


@needs_restic
def test_an_unmounted_backup_disk_is_noticed_on_the_next_run(tmp_path, monkeypatch):
    w = World(tmp_path, allow_same_disk=False)
    _own_fs(w, monkeypatch)
    w.setup(f"restic_password: {RESTIC_PW}\n")
    monkeypatch.setattr(backup, "device_of", lambda p: 1)  # unmounted: the empty mountpoint is on the data's filesystem
    with pytest.raises(EstateError) as e:
        w.engine().run_backup()
    assert "same filesystem as" in str(e.value)


@needs_restic
def test_a_configured_mountpoint_must_be_mounted_for_setup_and_for_every_run(tmp_path, monkeypatch):
    w = World(tmp_path, allow_same_disk=True, mountpoint=str(tmp_path))
    w.settings["backup"]["path"] = str(w.repo)
    monkeypatch.setattr(backup, "is_mount", lambda p: False)
    with pytest.raises(EstateError) as e:
        w.setup(f"restic_password: {RESTIC_PW}\n")
    assert e.value.code == 65 and "not mounted" in str(e.value) and not w.repo.exists()
    monkeypatch.setattr(backup, "is_mount", lambda p: True)
    w.setup(f"restic_password: {RESTIC_PW}\n")
    assert w.engine().run_backup().extra["snapshot"]
    monkeypatch.setattr(backup, "is_mount", lambda p: False)  # the disk went away
    with pytest.raises(EstateError) as e:
        w.engine().run_backup()
    assert "not mounted" in str(e.value)
    assert backup.read_record(w.inst)["last_attempt"]["ok"] is False


# -------------------------------------------------------- doctor and status --

def _rec(tmp: Path, **kw):
    rec = {}
    if "age_h" in kw:
        rec["last_success"] = {"finished_at": backup.stamp(NOW - timedelta(hours=kw["age_h"])), "snapshot": "abcd1234"}
    if "partial" in kw:
        rec["last_success"]["partial"] = True
    if "check" in kw:
        rec["last_check"] = {"finished_at": backup.stamp(NOW - timedelta(days=2)), "ok": kw["check"]}
    if "failed_after" in kw:
        rec["last_attempt"] = {"at": backup.stamp(NOW - timedelta(hours=kw["failed_after"])), "ok": False}
    backup.write_record(tmp, rec)


def test_doctor_has_no_row_when_backups_are_not_configured(tmp_path):
    raw = raw_settings()
    del raw["backup"]
    assert backup.doctor_row(settings_mod.parse(raw), tmp_path, NOW) is None


def test_doctor_row_ages(tmp_path):
    s = settings_mod.parse(raw_settings(path=str(tmp_path / "repo")))
    row = lambda: backup.doctor_row(s, tmp_path, NOW)
    assert row().status == "warn" and "none has finished" in row().title
    _rec(tmp_path, age_h=5, check=True)
    r = row()
    assert r.status == "pass" and "5 h old" in r.detail and "restore check passed 2 day" in r.detail
    _rec(tmp_path, age_h=5)
    assert "restore check has never run" in row().detail
    _rec(tmp_path, age_h=40)
    assert row().status == "warn"
    _rec(tmp_path, age_h=200)
    assert row().status == "fail" and row().next_action
    _rec(tmp_path, age_h=5, failed_after=1)
    assert row().status == "warn" and "attempt failed" in row().title
    _rec(tmp_path, age_h=5, partial=True)
    assert row().status == "warn" and "could not read" in row().title
    _rec(tmp_path, age_h=5, check=False)
    assert row().status == "warn" and "restore check failed" in row().title


def test_run_checks_skips_a_check_with_no_row(monkeypatch):
    monkeypatch.setattr(doctor, "CHECKS", {"backups.last": lambda ctx, o: None})
    ctx = SimpleNamespace(redact=lambda t: t)
    assert doctor.run_checks(ctx) == []


def test_the_new_doctor_check_is_registered_after_backups_status():
    ids = list(__import__("sk_estate.doctor", fromlist=["CHECKS"]).CHECKS)
    assert ids.index("backups.last") == ids.index("backups.status") + 1


def test_status_for_a_configured_estate_names_the_target(tmp_path):
    w = World(tmp_path)
    backup.write_record(w.inst, {"last_success": {"finished_at": "2026-12-18T01:00:00Z", "snapshot": "abcd1234"}})
    ctx = SimpleNamespace(settings=w.settings, instance=w.inst, apps=lambda: [])
    import sk_estate.status as st
    st.service_replicas = lambda c: {}
    d = st.collect(ctx)
    assert d["backups"]["configured"] is True and d["backups"]["last_success"] == "2026-12-18T01:00:00Z"
    assert str(w.repo) in d["backups"]["target"]
    assert "to local directory" in "\n".join(st.summary_lines(ctx))


def test_status_for_an_unconfigured_estate_is_unchanged(tmp_path):
    raw = raw_settings()
    del raw["backup"]
    ctx = SimpleNamespace(settings=settings_mod.parse(raw), instance=tmp_path, apps=lambda: [])
    import sk_estate.status as st
    st.service_replicas = lambda c: {}
    d = st.collect(ctx)
    assert d["backups"] == {"offsite": False, "local": [f"SSO's nightly database dump in {st.DUMP_DIR}"], "not_backed_up": st.NOT_BACKED_UP}
    assert "nothing leaves this machine" in "\n".join(st.summary_lines(ctx))


# --------------------------------------------------------------------- cli --

def test_backup_is_a_registered_command_with_exclusive_modes():
    assert "backup" in cli.COMMANDS
    p = cli.build_parser()
    assert p.parse_args(["backup", "--check", "--deep"]).deep is True
    with pytest.raises(SystemExit) as e:
        p.parse_args(["backup", "--setup", "--check"])
    assert e.value.code == 64


def test_flags_that_do_not_fit_the_mode_are_refused(tmp_path):
    w = World(tmp_path)
    (w.inst / "estate.yml").write_text(settings_mod.dump(w.settings))
    args = cli.build_parser().parse_args(["backup", "--full", "--instance", str(w.inst)])
    with pytest.raises(EstateError) as e:
        backup.run_backup(args)
    assert e.value.code == 64 and "--full" in str(e.value)


def test_reveal_key_only_on_a_terminal_and_never_in_json(tmp_path, monkeypatch):
    w = World(tmp_path)
    w.vault_file = w.inst / backup.VAULT_FILE
    w.engine().vault().encrypt_text(yaml.safe_dump({"restic_password": RESTIC_PW}), w.inst / backup.VAULT_FILE)
    eng = w.engine()
    with pytest.raises(EstateError, match="--json"):
        eng.run_reveal_key(True)
    monkeypatch.setattr(backup, "stdout_is_tty", lambda: False)
    with pytest.raises(EstateError, match="not one"):
        eng.run_reveal_key(False)
    monkeypatch.setattr(backup, "stdout_is_tty", lambda: True)
    assert RESTIC_PW in "\n".join(eng.run_reveal_key(False).lines)


def test_main_refuses_an_unconfigured_estate_with_exit_64(tmp_path, monkeypatch, capsys):
    raw = raw_settings()
    del raw["backup"]
    raw["vault_password_file"] = str(tmp_path / "pw")
    inst = tmp_path / "estate"
    inst.mkdir()
    (inst / "estate.yml").write_text(settings_mod.dump(settings_mod.parse(raw)))
    monkeypatch.setattr(cli, "geteuid", lambda: 0)
    assert cli.main(["backup", "--status", "--instance", str(inst)]) == 64
    assert "not configured" in capsys.readouterr().err


@needs_restic
def test_an_unreachable_repository_is_a_recorded_failed_attempt(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    shutil.rmtree(world.repo)  # the target went away
    with pytest.raises(EstateError):
        world.engine().run_backup()
    rec = backup.read_record(world.inst)
    assert rec["last_attempt"]["ok"] is False and rec["last_success"]["snapshot"]


@needs_restic
def test_deep_check_says_why_when_the_throwaway_database_exits(world):
    world.setup(f"restic_password: {RESTIC_PW}\n")
    world.engine().run_backup()
    base_handler = world.handler

    def handler(argv):
        if argv[:2] == ["docker", "run"]:
            return Proc(0, "cid\n")
        if argv[:2] == ["docker", "exec"] and "pg_isready" in argv:
            return Proc(1, "", "container is not running")
        if argv[:2] == ["docker", "ps"] and any(a.startswith("name=sk-estate-restorecheck") for a in argv):
            return Proc(0, "")  # it already exited
        if argv[:2] == ["docker", "logs"]:
            return Proc(0, "", "Error: in 18+, these Docker images are configured to store database data in a subdirectory")
        return base_handler(argv)

    world.handler = handler
    res = world.engine().run_check(deep=True)
    deep = [c for c in res.checks if c["id"] == "backup.deep.sso"][0]
    assert not res.ok and deep["status"] == "fail" and "exited at start" in deep["title"] and "18+" in deep["detail"]
    assert any(a[:3] == ["docker", "rm", "-f"] for a in world.argv)

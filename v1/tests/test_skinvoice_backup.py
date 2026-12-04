"""The skinvoice backup script (src/skinvoice/skinvoice-backup), run for real with a
fake mariadb-dump on PATH: a good run writes a complete dump and a storage archive,
a failed or cut-short dump never replaces or prunes the previous copies, and
retention only runs after a fully good run."""
import gzip
import io
import os
import pathlib
import subprocess
import tarfile
import time

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "ansible/optional/skinvoice/src/skinvoice/skinvoice-backup"
FOOTER = "-- Dump completed on 2026-12-03  2:30:00"
GOOD_DUMP = f'#!/bin/sh\necho "$@" > "$ARGS_FILE"\necho "CREATE TABLE invoices (id int);"\necho "{FOOTER}"\n'
SECRET = "not-a-real-db-password-0123"


def _fake_dump(tmp_path, body):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    f = bindir / "mariadb-dump"
    f.write_text(body)
    f.chmod(0o755)
    return bindir


def _storage(tmp_path):
    st = tmp_path / "storage"
    (st / "app/public").mkdir(parents=True)
    (st / "app/public/logo.png").write_bytes(b"png")
    (st / "framework/cache").mkdir(parents=True)
    (st / "framework/cache/x").write_text("cache")
    (st / "logs").mkdir()
    (st / "logs/laravel.log").write_text("log")
    return st


def _run(tmp_path, dump_body=GOOD_DUMP, mode="once", **env):
    out = tmp_path / "backup"
    out.mkdir(exist_ok=True)
    st = tmp_path / "storage"
    if not st.exists():
        _storage(tmp_path)
    bindir = _fake_dump(tmp_path, dump_body)
    e = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", SKINVOICE_BACKUP_STORAGE=str(st),
             SKINVOICE_BACKUP_OUT=str(out), ARGS_FILE=str(tmp_path / "args"), MYSQL_PWD=SECRET,
             DB_HOST="db", DB_NAME="ninja", DB_USER="ninja")
    e.update(env)
    r = subprocess.run(["/bin/bash", str(SCRIPT), mode], env=e, capture_output=True, text=True, timeout=60)
    return r, out


def _old(path, days):
    path.write_bytes(b"old")
    t = time.time() - days * 86400
    os.utime(path, (t, t))
    return path


def test_a_good_run_writes_a_complete_dump_and_a_storage_archive(tmp_path):
    r, out = _run(tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    dbs = list(out.glob("skinvoice-db-*.sql.gz"))
    tars = list(out.glob("skinvoice-storage-*.tar.gz"))
    assert len(dbs) == 1 and len(tars) == 1
    assert gzip.decompress(dbs[0].read_bytes()).decode().rstrip().endswith(FOOTER)
    with tarfile.open(tars[0]) as t:
        names = t.getnames()
    assert "./app/public/logo.png" in names
    assert not [n for n in names if n.startswith(("./framework", "./logs"))]
    assert not list(out.glob(".*partial"))


def test_backups_are_root_only_and_the_password_never_reaches_argv(tmp_path):
    r, out = _run(tmp_path)
    assert r.returncode == 0
    for f in out.iterdir():
        assert f.stat().st_mode & 0o077 == 0, f
    args = (tmp_path / "args").read_text()
    assert SECRET not in args and SECRET not in r.stdout + r.stderr
    for flag in ("--single-transaction", "--quick", "--routines", "--events", "-h db", "-u ninja", "ninja"):
        assert flag in args


@pytest.mark.parametrize("body,why", [
    ("#!/bin/sh\necho 'CREATE TABLE x (id int);'\nexit 2\n", "mariadb-dump exits non-zero"),
    ("#!/bin/sh\necho 'CREATE TABLE x (id int);'\necho 'INSERT INTO x VALUES (1'\n", "no completion footer"),
])
def test_a_failed_dump_keeps_the_previous_copies_and_prunes_nothing(tmp_path, body, why):
    out = tmp_path / "backup"
    out.mkdir()
    old_db = _old(out / "skinvoice-db-20261101T023000Z.sql.gz", 40)
    old_tar = _old(out / "skinvoice-storage-20261101T023000Z.tar.gz", 40)
    r, out = _run(tmp_path, dump_body=body, BACKUP_KEEP_DAYS="14")
    assert r.returncode == 1, why
    assert "database dump failed" in r.stdout
    assert old_db.exists() and old_tar.exists(), "a failed run must not age out the last good copy"
    assert [p.name for p in out.glob("skinvoice-db-*")] == [old_db.name]
    assert not list(out.glob(".*partial"))


def test_retention_prunes_only_old_backup_files_after_a_good_run(tmp_path):
    out = tmp_path / "backup"
    out.mkdir()
    old_db = _old(out / "skinvoice-db-20261001T023000Z.sql.gz", 30)
    old_tar = _old(out / "skinvoice-storage-20261001T023000Z.tar.gz", 30)
    recent = _old(out / "skinvoice-db-20261130T023000Z.sql.gz", 3)
    other = _old(out / "notes.txt", 60)
    r, out = _run(tmp_path, BACKUP_KEEP_DAYS="14")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not old_db.exists() and not old_tar.exists()
    assert recent.exists() and other.exists()
    assert len(list(out.glob("skinvoice-db-*.sql.gz"))) == 2


def test_a_failed_storage_archive_fails_the_run_and_keeps_old_files(tmp_path):
    out = tmp_path / "backup"
    out.mkdir()
    old_tar = _old(out / "skinvoice-storage-20261001T023000Z.tar.gz", 30)
    r, out = _run(tmp_path, SKINVOICE_BACKUP_STORAGE=str(tmp_path / "missing"), BACKUP_KEEP_DAYS="14")
    assert r.returncode == 1
    assert "storage archive failed" in r.stdout
    assert old_tar.exists()


def test_an_unknown_mode_is_refused(tmp_path):
    r, _ = _run(tmp_path, mode="now")
    assert r.returncode == 2
    assert "usage" in r.stderr


def test_loop_mode_announces_its_schedule_and_stops_cleanly_on_term(tmp_path):
    out = tmp_path / "backup"
    out.mkdir()
    _storage(tmp_path)
    bindir = _fake_dump(tmp_path, GOOD_DUMP)
    e = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", SKINVOICE_BACKUP_STORAGE=str(tmp_path / "storage"),
             SKINVOICE_BACKUP_OUT=str(out), ARGS_FILE=str(tmp_path / "args"), BACKUP_TIME="04:15",
             BACKUP_TZ="Europe/Zurich", BACKUP_KEEP_DAYS="30")
    p = subprocess.Popen(["/bin/bash", str(SCRIPT), "loop"], env=e, stdout=subprocess.PIPE, text=True)
    line = p.stdout.readline()
    p.terminate()
    assert p.wait(timeout=10) == 0
    assert "daily at 04:15 Europe/Zurich, keeping 30 days" in line
    assert not list(out.iterdir()), "loop mode waits for BACKUP_TIME, it does not back up at start"

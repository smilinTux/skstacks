"""skpass's backup script, run for real under /bin/sh against a temp data dir.

The script is what the `backup` sidecar runs inside the vaultwarden/server
image. There the database copy comes from `/vaultwarden backup` (SQLite
VACUUM INTO on a read-only connection, written next to the database as
db_<timestamp>.sqlite3, path printed as "Backup to '<path>' was successful").
Here a stand-in does exactly that with Python's sqlite3, so the archive holds
a real SQLite copy. The script must never lose a good archive: every run
writes its own file through a verified temp file, a failed run leaves the
previous archives alone and no partial file or stray database copy behind,
and retention prunes only after a good archive was written.
"""
import os
import pathlib
import sqlite3
import subprocess
import sys
import tarfile
import textwrap
import time

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "ansible/optional/skpass/src/skpass/skpass-backup"
DAY = 86400

# Behaves like `vaultwarden backup` (src/db/mod.rs backup_sqlite in 1.37.5).
FAKE_VW = textwrap.dedent(f"""\
    #!{sys.executable}
    import datetime, os, sqlite3, sys
    assert sys.argv[1:] == ["backup"], sys.argv
    mode = os.environ.get("FAKE_VW_MODE", "ok")
    data = os.environ["DATA_FOLDER"]
    db = os.path.join(data, "db.sqlite3")
    if mode == "fail" or not os.path.exists(db):
        print("Backup failed. VACUUM INTO failed")
        sys.exit(1)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    out = os.path.join(data, f"db_{{stamp}}.sqlite3")
    if mode == "outside":
        out = "/tmp/elsewhere.sqlite3"
    elif mode == "garbage":
        open(out, "wb").write(b"not a database at all")
    else:
        conn = sqlite3.connect(f"file:{{db}}?mode=ro", uri=True)
        conn.execute("VACUUM INTO ?", (out,))
        conn.close()
    print("[INFO] some log line first")
    print(f"Backup to '{{out}}' was successful")
""")


def run(tmp, *args, data=None, keep_days=7, mode="ok"):
    env = dict(os.environ,
               SKPASS_BACKUP_DATA=str(data if data is not None else tmp / "data"),
               SKPASS_BACKUP_OUT=str(tmp / "backup"),
               SKPASS_VW_BIN=str(tmp / "fake-vaultwarden"),
               BACKUP_KEEP_DAYS=str(keep_days),
               FAKE_VW_MODE=mode)
    return subprocess.run(["sh", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60)


@pytest.fixture
def tmp(tmp_path):
    data = tmp_path / "data"
    (data / "attachments" / "cipher1").mkdir(parents=True)
    (data / "sends" / "send1").mkdir(parents=True)
    (data / "icon_cache").mkdir()
    (data / "tmp").mkdir()
    conn = sqlite3.connect(data / "db.sqlite3")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE users (uuid TEXT PRIMARY KEY, email TEXT)")
    conn.execute("INSERT INTO users VALUES ('u1', 'alice@example.test')")
    conn.commit()
    conn.close()
    (data / "rsa_key.pem").write_text("stand-in for the token signing key, not a key\n")
    (data / "config.json").write_text('{"signups_allowed": false}')
    (data / "attachments" / "cipher1" / "file1").write_bytes(b"encrypted" * 10)
    (data / "sends" / "send1" / "file1").write_bytes(b"send" * 10)
    (data / "icon_cache" / "example.com.png").write_bytes(b"png")
    (tmp_path / "backup").mkdir()
    fake = tmp_path / "fake-vaultwarden"
    fake.write_text(FAKE_VW)
    fake.chmod(0o755)
    return tmp_path


def archives(tmp):
    return sorted((tmp / "backup").glob("skpass-*.tar.gz"))


def stray_copies(tmp):
    return sorted((tmp / "data").glob("db_*.sqlite3"))


def test_once_writes_one_verified_archive_with_a_consistent_database(tmp):
    r = run(tmp, "once")
    assert r.returncode == 0, r.stdout + r.stderr
    (archive,) = archives(tmp)
    assert oct(archive.stat().st_mode & 0o777) == "0o600"
    with tarfile.open(archive) as t:
        names = set(t.getnames())
        db = t.extractfile("./db.sqlite3").read()
    assert {"./db.sqlite3", "./rsa_key.pem", "./config.json", "./attachments/cipher1/file1",
            "./sends/send1/file1"} <= names
    assert not any(n.startswith(("./icon_cache", "./tmp", "./db.sqlite3-")) for n in names), names
    copy = tmp / "restored.sqlite3"
    copy.write_bytes(db)
    assert sqlite3.connect(copy).execute("SELECT email FROM users").fetchall() == [("alice@example.test",)]
    # the copy was moved out of the live data dir, nothing temporary is left
    assert stray_copies(tmp) == []
    assert [p.name for p in (tmp / "backup").iterdir() if p.name.startswith(".")] == []


def test_optional_members_may_be_missing(tmp):
    for p in ("config.json",):
        (tmp / "data" / p).unlink()
    for d in ("attachments", "sends"):
        subprocess.run(["rm", "-rf", str(tmp / "data" / d)], check=True)
    assert run(tmp, "once").returncode == 0
    with tarfile.open(archives(tmp)[0]) as t:
        assert set(t.getnames()) == {"./db.sqlite3", "./rsa_key.pem"}


def test_each_run_gets_its_own_archive(tmp):
    assert run(tmp, "once").returncode == 0
    time.sleep(1.1)
    assert run(tmp, "once").returncode == 0
    assert len(archives(tmp)) == 2


@pytest.mark.parametrize("mode", ["fail", "outside", "garbage"])
def test_failed_database_copy_keeps_the_previous_archives_and_leaves_nothing_behind(tmp, mode):
    assert run(tmp, "once").returncode == 0
    before = archives(tmp)
    os.utime(before[0], (time.time() - 30 * DAY,) * 2)   # old enough to prune, if pruning ran
    time.sleep(1.1)
    r = run(tmp, "once", mode=mode)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "backup failed" in r.stdout
    assert archives(tmp) == before
    assert list((tmp / "backup").glob(".*")) == []
    assert stray_copies(tmp) == []


def test_missing_database_is_a_failure(tmp):
    (tmp / "data" / "db.sqlite3").unlink()
    r = run(tmp, "once")
    assert r.returncode == 1 and archives(tmp) == []


def test_retention_prunes_only_archives_older_than_keep_days_after_a_good_run(tmp):
    old = tmp / "backup" / "skpass-20200101T000000Z.tar.gz"
    recent = tmp / "backup" / "skpass-20200102T000000Z.tar.gz"
    other = tmp / "backup" / "not-ours.tar.gz"
    for p, age in ((old, 10), (recent, 2), (other, 30)):
        p.write_bytes(b"x")
        os.utime(p, (time.time() - age * DAY,) * 2)
    assert run(tmp, "once", keep_days=7).returncode == 0
    names = {p.name for p in (tmp / "backup").iterdir()}
    assert old.name not in names and recent.name in names and other.name in names
    assert len(archives(tmp)) == 2


def test_unknown_mode_is_a_usage_error(tmp):
    r = run(tmp, "bogus")
    assert r.returncode == 2 and "usage" in r.stderr

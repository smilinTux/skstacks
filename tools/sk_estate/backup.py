"""`sk-estate backup` (SE-11): starter backups without ZFS.

What it backs up, to a restic repository on a target the operator chooses (a local path or an
S3-compatible bucket, `backup:` in estate.yml, see backup_settings.py):

- a fresh dump of the SSO database (Postgres, taken inside its container) and of every database listed in
  `backup.databases`,
- the instance directory (`estate.yml`, the encrypted vaults, `apps/`, the state), minus `framework/` and the
  controller venv (both are rebuilt from the pinned tag),
- `/var/data`, minus the live database data directories the dumps replace,
- the vault password file (the repository is encrypted, so keeping it inside is no weaker; without it the
  vaults cannot be opened after a total loss).

Opt-in: nothing here runs, installs or changes until `sk-estate backup --setup` is run on an estate whose
estate.yml has `backup.enabled: true`. The restic password and the S3 keys live in `backup.vault.yml` in the
instance directory, encrypted with the instance's vault password file. They are handed to restic through its
environment, never on a command line, and every output is masked.

Modes (exactly one; no flag runs a backup):

    sk-estate backup                    take a backup now (dumps, snapshot, prune old snapshots)
    sk-estate backup --setup [--credentials-file FILE|-]
                                        store credentials, create the repository, install or remove the timer
    sk-estate backup --check [--full] [--deep]
                                        the restore check: verify the repository, restore the newest snapshot
                                        into a scratch directory and prove the data came back
    sk-estate backup --restore-to DIR [--snapshot ID] [--only PATH]...
                                        restore a snapshot into an empty directory (never over the live data)
    sk-estate backup --status           what the last backup and the last check did (offline)
    sk-estate backup --snapshots        list the snapshots in the repository
    sk-estate backup --reveal-key       print the repository password on a terminal
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets as _secrets
import shutil
import stat
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from . import (EXIT_DATA, EXIT_FAILED, EXIT_TRY_LATER, EXIT_UNSUPPORTED, EXIT_USAGE, EstateError,
               scrubbed_env)
from . import backup_settings as bs
from . import instance as instance_mod
from . import settings as settings_mod
from . import vault as vault_mod
from .cli import Result
from .preflight import FAIL, PASS, SKIP, WARN, CheckResult
from .steps.base import Redactor, Runner

VAULT_FILE = "backup.vault.yml"
CRED_KEYS = (  # the keys of backup.vault.yml
    "restic_password",
    "s3_access_key_id",
    "s3_secret_access_key",
)
DIR_REL = Path(".sk-estate") / "backup"
RECORD_REL = DIR_REL / "last.json"
LOCK_REL = DIR_REL / "lock"
STAGING_REL = DIR_REL / "staging"
CACHE_REL = DIR_REL / "cache"
SCRATCH_PREFIX = "restore-"
TAG = "sk-estate"
PARTIAL_TAG = "sk-estate-partial"  # added to a snapshot restic wrote with exit 3 (some files unreadable)
RESTORECHECK_PREFIX = "sk-estate-restorecheck-"
DATA_DIR = "/var/data"
SSO_POSTGRES = "sksso-prod_postgres"
SSO_DATA_DIRS = ("runtime/sksso-prod/postgres", "runtime/sksso-prod/redis")  # live DB files: restored from the dump
CLOCK_TOLERANCE = timedelta(minutes=5)  # how far ahead of now a snapshot may be dated before the clock is distrusted
UNIT_NAME = "sk-estate-backup"
UNIT_DIR = "/etc/systemd/system"
DUMP_TIMEOUT = 3600
RESTIC_TIMEOUT = 6 * 3600
WAIT_PG_SECONDS = 120
DEEP_PGDATA = "/var/lib/postgresql/pgdata"  # inside the tmpfs for every image layout (see _load_dump)
HEADER = "# Backup credentials, encrypted. Written by `sk-estate backup --setup`; keep a copy of the repository key off this machine.\n"


def now_utc() -> datetime:  # a seam for tests
    return datetime.now(timezone.utc)


def stamp(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_stamp(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat((text or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def stdout_is_tty() -> bool:  # a seam for tests
    return sys.stdout.isatty()


def device_of(path: str) -> int | None:  # a seam for tests: the filesystem a path is on
    try:
        return os.stat(path).st_dev
    except OSError:
        return None


def parse_rtime(text: str | None) -> datetime | None:
    """An RFC 3339 time from restic (nanoseconds, an offset or Z) as an aware datetime, or None."""
    t = re.sub(r"(\.\d{6})\d+", r"\1", (text or "").strip()).replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(t)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def snap_time(snap: dict) -> datetime:
    return parse_rtime(snap.get("time")) or _EPOCH


def _is_pgdata(d: Path) -> bool:
    """PG_VERSION beside the directories a real data directory has (a stray PG_VERSION file is not enough)."""
    return (d / "PG_VERSION").is_file() and ((d / "base").is_dir() or (d / "global").is_dir())


def postgres_dir_in(path: Path) -> Path | None:
    """The Postgres data directory that `path` IS: PG_VERSION directly in it, or reached through directories that each hold
    exactly one entry (`pgdata/`, or the 18+ images' `<major>/docker/`). Anything else (an app volume with several
    directories, a data root) is not a database's own directory. Raises PermissionError when it cannot be read."""
    cur = path
    for _ in range(4):
        if _is_pgdata(cur):
            return cur
        entries = list(cur.iterdir())
        if len(entries) != 1 or entries[0].is_symlink() or not entries[0].is_dir():
            return None
        cur = entries[0]
    return None


def find_postgres_below(path: Path, depth: int = 4) -> Path | None:
    """Any Postgres data directory below `path` (to name it in a refusal)."""
    try:
        for pat in ("*/" * d + "PG_VERSION" for d in range(1, depth + 1)):
            for hit in sorted(path.glob(pat)):
                if _is_pgdata(hit.parent):
                    return hit.parent
    except OSError:
        pass
    return None


def is_mount(path: str) -> bool:  # a seam for tests
    return os.path.ismount(path)


def mem_available_mb() -> int | None:  # a seam for tests
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def dump_to_file(argv: list[str], dest: Path, timeout: int) -> tuple[int, str]:
    """Run argv with its stdout going to `dest` (0600). Returns (rc, last of stderr). The one place a dump runs."""
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            p = subprocess.run(argv, stdout=fh, stderr=subprocess.PIPE, timeout=timeout, env=scrubbed_env())
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    except OSError as exc:
        return 127, type(exc).__name__
    return p.returncode, p.stderr.decode(errors="replace")[-300:]


# ---------------------------------------------------------------- records ----

def record_path(instance: Path) -> Path:
    return Path(instance) / RECORD_REL


def read_record(instance: Path) -> dict:
    """The offline record of the last attempt, success and check. Never holds a secret."""
    try:
        d = json.loads(record_path(instance).read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def write_record(instance: Path, rec: dict) -> None:
    path = record_path(instance)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(rec, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def target_label(b: dict) -> str:
    return f"local directory {b['path']}" if b["target"] == "local" else (
        f"S3 bucket {b['s3']['bucket']}" + (f" at {b['s3']['endpoint']}" if b["s3"]["endpoint"] else ""))


def configured(s: dict) -> dict | None:
    b = s.get("backup")
    return b if isinstance(b, dict) and b.get("enabled") else None


def _hours(a: datetime, b: datetime) -> float:
    return (a - b).total_seconds() / 3600


def doctor_row(s: dict, instance: Path, now: datetime) -> CheckResult | None:
    """The `backups.last` row, or None when backups are not configured (existing estates get no row)."""
    b = configured(s)
    if b is None:
        return None
    rec = read_record(instance)
    ok = rec.get("last_success") or {}
    done = parse_stamp(ok.get("finished_at"))
    where = target_label(b)
    if done is None:
        return CheckResult("backups.last", WARN, "Backups are set up but none has finished yet", f"target: {where}",
                           "run `sk-estate backup`, then `sk-estate backup --check`")
    age = _hours(now, done)
    limit = b["max_age_hours"]
    detail = f"newest backup {int(age)} h old, to {where}"
    chk = rec.get("last_check") or {}
    cdone = parse_stamp(chk.get("finished_at"))
    if cdone is None:
        detail += "; the restore check has never run"
    elif chk.get("ok"):
        detail += f"; the restore check passed {int(_hours(now, cdone) / 24)} day(s) ago"
    else:
        detail += "; the last restore check FAILED"
    att = rec.get("last_attempt") or {}
    adone = parse_stamp(att.get("at"))
    failed_since = bool(adone and adone > done and att.get("ok") is False)
    ev = {"age_hours": round(age, 1), "snapshot": ok.get("snapshot", ""), "target": b["target"]}
    if age > limit * 3:
        return CheckResult("backups.last", FAIL, "The newest backup is far too old", detail,
                           "run `sk-estate backup` and read why the timer does not (systemctl status sk-estate-backup.service)", ev)
    if age > limit or failed_since:
        why = "The last backup attempt failed" if failed_since else "The newest backup is older than it should be"
        return CheckResult("backups.last", WARN, why, detail, "run `sk-estate backup` and read its error", ev)
    if ok.get("retention_skipped"):
        return CheckResult("backups.last", WARN, "Old backups are not being pruned: the clock looks wrong",
                           detail + f" ({ok['retention_skipped']})", "set the clock right (`timedatectl`), then run `sk-estate backup`", ev)
    if ok.get("partial"):
        streak = int(ok.get("partial_streak") or 1)
        title = ("The last %d backups in a row skipped files they could not read" % streak) if streak >= 3 else \
            "The newest backup skipped files it could not read"
        return CheckResult("backups.last", WARN, title, detail + f" ({ok.get('warnings', 'some')} warning(s))",
                           "run `sk-estate backup` and read the warnings; fix or exclude the file that cannot be read", ev)
    if cdone is not None and not chk.get("ok"):
        return CheckResult("backups.last", WARN, "The newest backup is fresh but the last restore check failed", detail,
                           "run `sk-estate backup --check` and read why", ev)
    if b["target"] == "local":
        try:
            if os.stat(b["path"]).st_dev == os.stat(DATA_DIR).st_dev:
                detail += " (the same disk as /var/data: this protects against mistakes, not against losing the disk)"
        except OSError:
            pass
    return CheckResult("backups.last", PASS, "A recent backup exists", detail, None, ev)


# ----------------------------------------------------------------- engine ----

class Engine:
    """One backup configuration bound to an instance. Every side effect goes through `runner` (restic, docker,
    systemctl), `dump_fn` (a dump to a file) or the plain filesystem, so tests replace them."""

    def __init__(self, instance: Path, settings: dict, *, runner: Runner | None = None, redact: Redactor | None = None,
                 dump_fn=dump_to_file, now=now_utc, sleep=time.sleep, data_dir: str = DATA_DIR, unit_dir: str = UNIT_DIR):
        self.instance = Path(instance)
        self.s = settings
        b = configured(settings)
        if b is None:
            raise EstateError("backups are not configured in estate.yml", EXIT_USAGE,
                              "add a `backup:` section with `enabled: true` (see tools/README.md, ## sk-estate, backup), "
                              "then run `sk-estate backup --setup`")
        self.b = b
        self.redact = redact or Redactor()
        self.runner = runner or Runner(self.redact, None)
        self.dump_fn = dump_fn
        self.now = now
        self.sleep = sleep
        self.data_dir = data_dir
        self.unit_dir = Path(unit_dir)
        self.creds: dict = {}
        self.host = settings["cluster_name"]

    # -- paths
    @property
    def dir(self) -> Path:
        return self.instance / DIR_REL

    @property
    def staging(self) -> Path:
        return self.instance / STAGING_REL

    @property
    def vault_file(self) -> Path:
        return self.instance / VAULT_FILE

    def vault(self) -> vault_mod.Vault:
        return vault_mod.Vault(Path(self.s["vault_password_file"]), vault_mod.find_binary(self.instance))

    # -- credentials
    def load_creds(self) -> dict:
        if not self.vault_file.exists():
            raise EstateError(f"{VAULT_FILE} does not exist: backups are not set up", EXIT_USAGE,
                              "run `sk-estate backup --setup`")
        creds = self.vault().load_yaml(self.vault_file)
        if not creds.get("restic_password"):
            raise EstateError(f"{VAULT_FILE} holds no restic_password", EXIT_DATA, "run `sk-estate backup --setup`")
        if self.b["target"] == "s3" and not (creds.get("s3_access_key_id") and creds.get("s3_secret_access_key")):
            raise EstateError(f"{VAULT_FILE} lacks s3_access_key_id or s3_secret_access_key", EXIT_DATA,
                              "supply them with `sk-estate backup --setup --credentials-file FILE`")
        self.creds = creds
        self.redact.add_tree(creds)
        return creds

    def env(self) -> dict:
        env = {k: v for k, v in scrubbed_env().items() if not k.startswith(("AWS_", "RESTIC_"))}
        env["RESTIC_REPOSITORY"] = bs.repository(self.b)
        env["RESTIC_PASSWORD"] = self.creds["restic_password"]
        env["RESTIC_CACHE_DIR"] = str(self.instance / CACHE_REL)
        if self.b["target"] == "s3":
            env["AWS_ACCESS_KEY_ID"] = self.creds["s3_access_key_id"]
            env["AWS_SECRET_ACCESS_KEY"] = self.creds["s3_secret_access_key"]
            if self.b["s3"]["region"]:
                env["AWS_DEFAULT_REGION"] = self.b["s3"]["region"]
        return env

    def restic(self, args: list[str], timeout: int = RESTIC_TIMEOUT):
        return self.runner.run(["restic", *args], env=self.env(), timeout=timeout)

    def need_restic(self) -> None:
        if not shutil.which("restic"):
            raise EstateError("restic is not installed", EXIT_UNSUPPORTED, "apt-get install -y restic")

    def repo_error(self, p, what: str) -> EstateError:
        tail = self._tail(p)
        if p.rc == 12:
            return EstateError(f"{what}: the repository password in {VAULT_FILE} is wrong for this repository", EXIT_DATA,
                               "restore the right password; a repository cannot be opened without it")
        if p.rc == 10:
            return EstateError(f"{what}: there is no repository at the target yet", EXIT_USAGE, "run `sk-estate backup --setup`")
        return EstateError(f"{what}: restic exit {p.rc}{tail}", EXIT_FAILED,
                           "check the target is reachable and the keys are right; `sk-estate backup --setup` re-tests them")

    def open_repo(self) -> None:
        p = self.restic(["cat", "config"], timeout=300)
        if not p.ok:
            raise self.repo_error(p, "cannot open the repository")

    # -- locking
    def lock(self):
        return _Lock(self.instance / LOCK_REL)

    # -- the databases
    def databases(self) -> list[dict]:
        return [{"name": "sso", "kind": "postgres", "service": SSO_POSTGRES, "database": "", "user": "", "builtin": True}] + [
            dict(d, builtin=False) for d in self.b["databases"]]

    def container_of(self, service: str) -> str | None:
        p = self.runner.run(["docker", "ps", "--filter", f"label=com.docker.swarm.service.name={service}",
                             "--filter", "status=running", "--format", "{{.ID}}"], timeout=60)
        ids = [x.strip() for x in p.out.splitlines() if x.strip()] if p.ok else []
        return ids[0] if ids else None

    def service_exists(self, service: str) -> bool:
        return self.runner.run(["docker", "service", "inspect", service, "--format", "{{.ID}}"], timeout=60).ok

    def dump_one(self, db: dict, dumps_dir: Path) -> dict | None:
        """Dump one database. None = the built-in SSO database when the estate has no SSO yet. Raises on any failure."""
        cid = self.container_of(db["service"])
        if cid is None:
            if db["builtin"] and not self.service_exists(db["service"]):
                return None
            raise EstateError(f"cannot dump {db['name']}: no running container for service {db['service']}", EXIT_FAILED,
                              f"start it (`docker service ps {db['service']}`), then run the backup again")
        dest = dumps_dir / f"{db['name']}.pgdump"
        script = 'exec pg_dump -Fc -U "${1:-$POSTGRES_USER}" -d "${2:-$POSTGRES_DB}"'
        rc, err = self.dump_fn(["docker", "exec", cid, "sh", "-c", script, "sh", db["user"], db["database"]], dest, DUMP_TIMEOUT)
        size = dest.stat().st_size if dest.exists() else 0
        if rc != 0 or size == 0:
            dest.unlink(missing_ok=True)
            raise EstateError(f"dump of {db['name']} failed (exit {rc}" + (f": {self.redact(err.strip())[:160]}" if err.strip() else "") + ")",
                              EXIT_FAILED, "nothing was backed up this run; fix the database and run the backup again")
        head = dest.read_bytes()[:5]
        if head != b"PGDMP":
            dest.unlink(missing_ok=True)
            raise EstateError(f"dump of {db['name']} is not a Postgres custom-format dump", EXIT_FAILED,
                              "check `service`, `database` and `user` for this entry in backup.databases")
        return {"name": db["name"], "kind": "postgres", "file": dest.name, "service": db["service"],
                "sha256": sha256_file(dest), "bytes": size}

    # -- listed databases' data directories
    def mount_sources(self, service: str) -> list[Path]:
        """Every host directory bind-mounted at a Postgres data path of a Swarm service, from `docker service inspect`
        (empty when unknown: the service is gone, or the data is a named volume)."""
        p = self.runner.run(["docker", "service", "inspect", service, "--format", "{{json .Spec.TaskTemplate.ContainerSpec.Mounts}}"],
                            timeout=60)
        try:
            mounts = json.loads(p.out) if p.ok else None
        except ValueError:
            return []
        return [Path(str(m["Source"])) for m in mounts or []
                if isinstance(m, dict) and m.get("Type") == "bind" and m.get("Source")
                and m.get("Target") in ("/var/lib/postgresql/data", "/var/lib/postgresql")]

    def data_dir_guard(self, require_postgres: bool) -> None:
        """A listed database's `data_dir` is left out of the snapshot, so a wrong value silently drops data. Accepted only when
        it IS the Postgres data directory: PG_VERSION directly in it, or below directories that each hold one entry. A whole
        app volume, a data root or a directory with several entries is refused, naming the Postgres directory found in it."""
        base = Path(os.path.abspath(self.data_dir))
        root = base.resolve()
        vault_file = Path(self.s["vault_password_file"]).resolve()
        guards = [self.instance.resolve()]
        for d in self.b["databases"]:
            dd = d.get("data_dir")
            if not dd:
                continue
            where = f"backup.databases {d['name']!r} data_dir {dd}"
            norm = Path(os.path.abspath(dd))
            if base not in norm.parents:
                raise EstateError(f"{where} is not below {self.data_dir}", EXIT_DATA,
                                  f"use the database's own directory under {self.data_dir}, such as {self.data_dir}/skapp-prod/shop/postgres")
            cur = base  # a link below the data root would be excluded by its name, and the files behind it still copied
            for part in norm.relative_to(base).parts:
                cur = cur / part
                if cur.is_symlink():
                    raise EstateError(f"{where} goes through the symbolic link {cur}", EXIT_DATA,
                                      f"use the real path ({cur.resolve()})")
            p = norm.resolve()
            hit = [g for g in guards + [root / x for x in SSO_DATA_DIRS] if p == g or p in g.parents]
            hit += [g for g in guards + [vault_file] if g in p.parents]
            if vault_file == p:
                hit.append(vault_file)
            if hit:
                raise EstateError(f"{where} would leave {hit[0]} out of the backup", EXIT_DATA,
                                  "point data_dir at the database's own data directory only")
            if not require_postgres:
                continue
            try:
                pg = postgres_dir_in(p) if p.is_dir() else None
                found = None if pg else find_postgres_below(p)
            except PermissionError:
                raise EstateError(f"{where} cannot be read by this user", EXIT_DATA, "run `sk-estate backup` with sudo") from None
            if pg is None:
                if found is not None:
                    raise EstateError(f"{where} is not the Postgres directory: it holds more than the database (the Postgres data is in {found})",
                                      EXIT_DATA, f"use data_dir: {found}; anything else in {dd} would be left out of the backup")
                raise EstateError(f"{where} holds no Postgres data directory (no PG_VERSION)", EXIT_DATA,
                                  "set data_dir to the host directory of the database's data volume, "
                                  "or remove it (the dump is taken either way, but the live files are then copied too)")
            srcs = self.mount_sources(d["service"])
            if srcs and not any(p == q.resolve() or q.resolve() in p.parents for q in srcs):  # inside ANY Postgres bind mount
                raise EstateError(f"{where} is not where service {d['service']} keeps its data ({srcs[0]})", EXIT_DATA,
                                  f"use data_dir: {srcs[0]}")

    # -- sources
    def sources(self) -> tuple[list[str], list[str]]:
        inst = str(self.instance)
        paths = [inst, self.data_dir]
        pw = self.s["vault_password_file"]
        if os.path.exists(pw):
            paths.append(pw)
        excl = [f"{inst}/framework", f"{inst}/.sk-estate/venv", f"{inst}/{CACHE_REL}", f"{inst}/{DIR_REL}/{SCRATCH_PREFIX}*"]
        excl += [f"{self.data_dir}/{d}" for d in SSO_DATA_DIRS]
        excl += [d["data_dir"] for d in self.b["databases"] if d.get("data_dir")]  # a listed database comes back from its dump
        excl += self.b["exclude"]
        if self.b["target"] == "local":
            repo = self.b["path"]
            if any(repo == p or repo.startswith(p.rstrip("/") + "/") for p in paths):
                raise EstateError(f"backup.path {repo} is inside what is backed up", EXIT_DATA,
                                  "choose a directory outside the instance directory and /var/data")
        return paths, excl

    # ----------------------------------------------------------------- run ----
    def run_backup(self) -> Result:
        started = self.now()
        rec = read_record(self.instance)
        lines: list[str] = []
        warnings: list[str] = []
        try:
            self.need_restic()
            self.disk_guard()
            self.load_creds()
            self.open_repo()  # an unreachable target is a failed attempt too: doctor must see it
            res = self._backup(started, lines, warnings)
        except EstateError as exc:
            rec["last_attempt"] = {"at": stamp(started), "ok": False, "error": self.redact(str(exc))[:300]}
            write_record(self.instance, rec)
            raise
        finally:
            shutil.rmtree(self.staging, ignore_errors=True)
        rec["last_attempt"] = {"at": stamp(started), "ok": True}
        before = rec.get("last_success") or {}
        res["partial_streak"] = (int(before.get("partial_streak", 1 if before.get("partial") else 0)) + 1) if res["partial"] else 0
        rec["last_success"] = res
        write_record(self.instance, rec)
        lines.append(f"backup done: snapshot {res['snapshot']} to {target_label(self.b)}")
        return Result("backup", lines=lines + [f"warning: {w}" for w in warnings], extra={"snapshot": res["snapshot"], "warnings": warnings},
                      next_action="run `sk-estate backup --check` now and then to prove the backup can be restored")

    def _backup(self, started: datetime, lines: list[str], warnings: list[str]) -> dict:
        self.data_dir_guard(require_postgres=True)
        shutil.rmtree(self.staging, ignore_errors=True)
        dumps_dir = self.staging / "dumps"
        dumps_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.staging, 0o700)
        (self.instance / CACHE_REL).mkdir(parents=True, exist_ok=True, mode=0o700)
        dumps = []
        for db in self.databases():
            d = self.dump_one(db, dumps_dir)
            if d is None:
                lines.append(f"skipped dump of {db['name']}: the estate has no SSO database yet")
                continue
            dumps.append(d)
            lines.append(f"dumped {d['name']}: {d['bytes']} bytes")
        self.data_dir_guard(require_postgres=True)  # again: a sibling that appeared during a long dump must not be excluded unseen
        paths, excl = self.sources()
        for d in self.b["databases"]:
            if not d.get("data_dir"):
                warnings.append(f"database {d['name']} has no data_dir: its live data files under {self.data_dir} are copied while the "
                                "database writes (a torn, useless copy, and double the size). Set backup.databases[].data_dir to "
                                "its host directory so only the dump is kept")
        manifest = {"schema": 1, "tool": "sk-estate backup", "created_at": stamp(started), "cluster_name": self.host,
                    "dumps": dumps, "paths": paths, "excluded": excl,
                    "vault_password_file": self.s["vault_password_file"], "instance": str(self.instance)}
        (self.staging / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        os.chmod(self.staging / "manifest.json", 0o600)
        args = ["backup", "--json", "--quiet", "--tag", TAG, "--host", self.host, "--exclude-caches",
                "--time", started.astimezone().strftime("%Y-%m-%d %H:%M:%S")]
        for e in excl:
            args += ["--exclude", e]
        p = self.restic(args + paths)
        if p.rc not in (0, 3):
            raise EstateError(f"restic backup failed (exit {p.rc})" + self._tail(p), EXIT_FAILED,
                              "nothing was added to the repository; fix the cause and run the backup again")
        summary = _summary(p.out)
        snap = summary.get("snapshot_id", "")
        if not snap:
            raise EstateError("restic backup printed no snapshot id", EXIT_FAILED, "run the backup again and read `restic` errors")
        partial = p.rc == 3
        if partial:
            warnings.append("some files could not be read; they are not in this snapshot (restic exit 3)")
            snap = self._mark_partial(snap, warnings)
        skipped = self._retention(warnings, snap)
        return {"finished_at": stamp(self.now()), "started_at": stamp(started), "snapshot": snap[:8],
                "snapshot_full": snap, "partial": partial, "warnings": len(warnings),
                "dumps": [d["name"] for d in dumps], "files_new": summary.get("files_new"),
                "bytes_added": summary.get("data_added"), "target": self.b["target"],
                **({"retention_skipped": skipped} if skipped else {})}

    def _mark_partial(self, snap: str, warnings: list[str]) -> str:
        """Tag a partial snapshot so retention counts it apart from the complete ones. `restic tag` rewrites the snapshot
        under a new id (the old one's id is in its `original` field); returns the id to record."""
        t = self.restic(["tag", "--add", PARTIAL_TAG, snap])
        if not t.ok:
            warnings.append(f"the partial snapshot could not be tagged (restic exit {t.rc}); retention counts it with the complete ones")
            return snap
        for s_ in self._snapshots():
            if s_.get("original") == snap and PARTIAL_TAG in (s_.get("tags") or []):
                return str(s_["id"])
        return snap

    def _snapshots(self) -> list[dict]:
        p = self.restic(["snapshots", "--json", "--tag", TAG, "--host", self.host], timeout=600)
        try:
            out = json.loads(p.out or "[]") if p.ok else []
        except ValueError:
            out = []
        return out if isinstance(out, list) else []

    def _retention(self, warnings: list[str], new_id: str) -> str:
        """Prune by the keep rules and return "" , or the reason nothing was pruned. Complete and partial snapshots are
        separate groups (`--group-by host,paths,tags`), so partial runs, which are routine on live data, never push complete
        snapshots out and pruning never stops. A partial snapshot older than the newest complete one is redundant and goes.

        A wrong clock makes every date untrustworthy: when any snapshot is dated after now (beyond a few minutes) or this
        run's own snapshot is not the newest, NOTHING is forgotten (the keep rules would drop the new snapshot, or the good
        old ones) and the run says so. After pruning, the run's own snapshot must still exist, or the run fails."""
        snaps = self._snapshots()
        now = self.now()
        own = next((x for x in snaps if str(x.get("id")) == new_id), None)
        if own is None:
            raise EstateError("restic lists no snapshot with the id of the one this run wrote", EXIT_FAILED,
                              "check the repository with `sk-estate backup --snapshots`")
        ahead = [x for x in snaps if snap_time(x) > now + CLOCK_TOLERANCE]
        behind = [x for x in snaps if snap_time(x) > snap_time(own)]
        reason = ""
        if ahead:
            reason = (f"a snapshot is dated {snap_time(ahead[0]).strftime('%Y-%m-%d %H:%M')}Z, after now: the clock is wrong "
                      "or was wrong")
        elif behind:
            reason = "this run's snapshot is not the newest one: the clock went backwards"
        if reason:
            warnings.append(f"old snapshots were not pruned: {reason}; set the clock right, then run the backup again")
            return reason
        complete = [x for x in snaps if PARTIAL_TAG not in (x.get("tags") or [])]
        past = [snap_time(x) for x in complete if snap_time(x) <= now]
        newest = max(past, default=None)
        stale = [str(x["id"]) for x in snaps if PARTIAL_TAG in (x.get("tags") or []) and newest is not None
                 and snap_time(x) < newest and str(x["id"]) != new_id]  # never the snapshot this run just wrote
        if stale:
            r = self.restic(["forget", *stale])
            if not r.ok:
                warnings.append(f"superseded partial snapshots were not removed (restic exit {r.rc})")
        keep = self.b["keep"]
        fargs = ["forget", "--tag", TAG, "--host", self.host, "--group-by", "host,paths,tags", "--prune"]
        for k in bs.KEEP_KEYS:
            if keep[k] > 0:
                fargs += [f"--keep-{k}", str(keep[k])]
        f = self.restic(fargs)
        if not f.ok:
            warnings.append(f"old snapshots were not pruned (restic exit {f.rc}); the new snapshot is safe")
        elif new_id not in {str(x.get("id")) for x in self._snapshots()}:
            raise EstateError("retention removed the snapshot this run wrote", EXIT_FAILED,
                              "check the clock and `sk-estate backup --snapshots`; the run is recorded as failed")
        return ""

    def _tail(self, p) -> str:
        t = self.redact((p.err or p.out or "")).strip().splitlines()
        return (": " + t[-1][:200]) if t else ""

    # --------------------------------------------------------------- check ----
    def latest_snapshot(self, snapshot: str | None = None) -> dict:
        """The snapshot to check or restore, with `_why` saying how it was chosen: the one given, else the last successful
        backup this tool recorded (if the repository still has it), else the newest dated no later than now. A snapshot
        dated in the future (a clock that ran ahead) is never picked just for being the newest."""
        p = self.restic(["snapshots", "--json", "--tag", TAG, "--host", self.host], timeout=600)
        if not p.ok:
            raise self.repo_error(p, "cannot list snapshots")
        try:
            snaps = json.loads(p.out or "[]")
        except ValueError:
            raise EstateError("restic printed unreadable snapshot data", EXIT_FAILED, "run `sk-estate backup --snapshots`") from None
        if snapshot:
            hit = [s for s in snaps if str(s.get("id", "")).startswith(snapshot)]
            if len(hit) != 1:
                raise EstateError(f"snapshot {snapshot!r} " + ("matches several" if hit else "is not in the repository"), EXIT_USAGE,
                                  "list them with `sk-estate backup --snapshots`")
            return dict(hit[0], _why="the snapshot you named")
        if not snaps:
            raise EstateError("the repository holds no sk-estate snapshot", EXIT_FAILED, "run `sk-estate backup` first")
        want = (read_record(self.instance).get("last_success") or {}).get("snapshot_full")
        for s_ in snaps:
            if want and str(s_.get("id")) == want:
                return dict(s_, _why="the last successful backup")
        now = self.now()
        past = [s_ for s_ in snaps if snap_time(s_) <= now + CLOCK_TOLERANCE]
        if past:
            ahead = len(snaps) - len(past)
            return dict(max(past, key=snap_time), _why="the newest snapshot dated no later than now"
                        + (f" ({ahead} dated in the future were ignored: the clock is or was wrong)" if ahead else ""))
        return dict(max(snaps, key=snap_time), _why="the newest snapshot (all are dated in the future: the clock is wrong)")

    def run_check(self, full: bool = False, deep: bool = False) -> Result:
        self.need_restic()
        self.load_creds()
        self.open_repo()
        started = self.now()
        rows: list[CheckResult] = []
        if deep:
            self._sweep_throwaways()
        scratch = self.dir / f"{SCRATCH_PREFIX}{_secrets.token_hex(4)}"
        snap_id = ""
        try:
            rows.append(self._check_repo(full))
            snap = self.latest_snapshot()
            snap_id = str(snap["id"])
            rows.append(CheckResult("backup.snapshot", PASS, "A snapshot exists",
                                    f"{snap_id[:8]} from {snap.get('time', '?')[:19]}Z, chosen as {snap.get('_why', 'the newest')}"))
            if rows[0].status != FAIL:
                scratch.mkdir(parents=True, exist_ok=True, mode=0o700)
                rows += self._check_restore(snap_id, scratch, full, deep)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        failed = [r for r in rows if r.status == FAIL]
        rec = read_record(self.instance)
        rec["last_check"] = {"finished_at": stamp(self.now()), "started_at": stamp(started), "ok": not failed,
                             "snapshot": snap_id[:8], "full": full, "deep": deep}
        write_record(self.instance, rec)
        lines = [f"[{r.status:4}] {r.id}: {r.title}" + (f" ({r.detail})" if r.detail else "") for r in rows]
        lines.append("restore check " + ("FAILED" if failed else "passed") + f" for snapshot {snap_id[:8]}")
        return Result("backup", EXIT_FAILED if failed else 0, checks=[r.as_dict() for r in rows],
                      summary=_count(rows), lines=lines,
                      next_action=failed[0].next_action if failed else None)

    def _check_repo(self, full: bool) -> CheckResult:
        arg = ["check", "--read-data"] if full else ["check", "--read-data-subset=5%"]
        p = self.restic(arg)
        if p.ok:
            return CheckResult("backup.repository", PASS, "The repository is consistent",
                               "every data file read" if full else "structure verified, 5% of the data files read")
        return CheckResult("backup.repository", FAIL, "restic check found a problem", self._tail(p).lstrip(": "),
                           "do not prune; run `restic check` by hand, and keep a second copy of the target")

    def _restore_includes(self, full: bool) -> list[str]:
        if full:
            return []
        inst = str(self.instance)
        inc = [f"{inst}/{STAGING_REL}", f"{inst}/estate.yml", f"{inst}/{instance_mod.SECRETS_FILE}", f"{inst}/apps",
               f"{inst}/{VAULT_FILE}", self.s["vault_password_file"]]
        out: list[str] = []
        for i in inc:
            out += ["--include", i]
        return out

    def _check_restore(self, snap_id: str, scratch: Path, full: bool, deep: bool) -> list[CheckResult]:
        rows: list[CheckResult] = []
        p = self.restic(["restore", snap_id, "--target", str(scratch), "--verify", *self._restore_includes(full)])
        if not p.ok:
            return [CheckResult("backup.restore", FAIL, "The snapshot could not be restored", self._tail(p).lstrip(": "),
                                "run `sk-estate backup`, then check again; if it persists the repository is damaged")]
        rows.append(CheckResult("backup.restore", PASS, "The snapshot restored and every restored file verified",
                                "all files" if full else "dumps, manifest, settings, vaults, apps and the vault password file"))
        base = scratch / str(self.instance).lstrip("/") / STAGING_REL
        try:
            manifest = json.loads((base / "manifest.json").read_text())
        except (OSError, ValueError):
            return rows + [CheckResult("backup.manifest", FAIL, "The snapshot has no readable manifest", "",
                                       "this snapshot is not an sk-estate backup; check the others with --snapshots")]
        rows.append(CheckResult("backup.manifest", PASS, "The manifest was restored", f"made {manifest.get('created_at', '?')}"))
        bad, good = [], []
        for d in manifest.get("dumps", []):
            f = base / "dumps" / d["file"]
            if not f.is_file() or sha256_file(f) != d["sha256"] or f.stat().st_size != d["bytes"]:
                bad.append(d["name"])
            else:
                good.append(d["name"])
        if bad:
            rows.append(CheckResult("backup.dumps", FAIL, "A database dump does not match the manifest", ", ".join(bad),
                                    "take a new backup; this one cannot restore those databases"))
        else:
            rows.append(CheckResult("backup.dumps", PASS if good else WARN,
                                    "Every database dump matches its checksum" if good else "The snapshot holds no database dump",
                                    ", ".join(good)))
        pw = scratch / self.s["vault_password_file"].lstrip("/")
        rows.append(CheckResult("backup.vault_password", PASS if pw.is_file() and pw.stat().st_size else FAIL,
                                "The vault password file is in the snapshot" if pw.is_file() else "The vault password file is NOT in the snapshot",
                                "" if pw.is_file() else "the vaults could not be opened after a total loss",
                                None if pw.is_file() else "make sure vault_password_file exists, then run `sk-estate backup`"))
        est = scratch / str(self.instance).lstrip("/") / "estate.yml"
        rows.append(CheckResult("backup.instance", PASS if est.is_file() else FAIL,
                                "estate.yml is in the snapshot" if est.is_file() else "estate.yml is NOT in the snapshot"))
        if deep:
            rows += self._deep(good, base)
        return rows

    def _sweep_throwaways(self) -> None:
        """A killed `--deep` run leaves its throwaway database (restored data in RAM) running: remove any such container."""
        old = self.runner.run(["docker", "ps", "-aq", "--filter", f"name=^{RESTORECHECK_PREFIX}"], timeout=60)
        ids = [x for x in (old.out.split() if old.ok else []) if x]
        if ids:
            self.runner.run(["docker", "rm", "-f", "-v", *ids], timeout=120)

    def _deep(self, names: list[str], base: Path) -> list[CheckResult]:
        """Load each Postgres dump into a throwaway container of the same image (no network; its data lives in a RAM-only,
        size-limited tmpfs; the container is removed with `-v`, so no volume of any image layout outlives it)."""
        rows = []
        mb, free = self.b["deep_tmpfs_mb"], mem_available_mb()
        if free is not None and mb * 2 > free and any(d["name"] in names for d in self.databases()):
            return [CheckResult("backup.deep", SKIP, "the deep check was not run: not enough free memory for the throwaway database",
                                f"it needs up to {mb} MB of RAM (backup.deep_tmpfs_mb) and {free} MB are available",
                                "stop something else, or lower backup.deep_tmpfs_mb, then run `sk-estate backup --check --deep` again")]
        for db in self.databases():
            if db["name"] not in names:
                continue
            cid = self.container_of(db["service"])
            if cid is None:
                rows.append(CheckResult(f"backup.deep.{db['name']}", SKIP, f"{db['name']}: its service is not running here",
                                        "the dump was checksummed but not loaded"))
                continue
            img = self.runner.run(["docker", "inspect", "--format", "{{.Config.Image}}", cid], timeout=60)
            image = img.out.strip() if img.ok else ""
            if not image:
                rows.append(CheckResult(f"backup.deep.{db['name']}", SKIP, f"{db['name']}: image unknown"))
                continue
            rows.append(self._load_dump(db["name"], image, base / "dumps" / f"{db['name']}.pgdump"))
        return rows

    def _load_dump(self, name: str, image: str, dump: Path) -> CheckResult:
        cname = f"{RESTORECHECK_PREFIX}{_secrets.token_hex(4)}"
        rid = f"backup.deep.{name}"
        try:
            # One tmpfs at /var/lib/postgresql with PGDATA inside it. The 18+ images refuse a mount at .../data; the 17 and
            # older images declare VOLUME .../data, which Docker would back with an anonymous disk volume that holds the
            # restored database. PGDATA below the tmpfs keeps the data in RAM for both layouts, and `rm -fv` drops the
            # (then empty) anonymous volume.
            run = self.runner.run(["docker", "run", "-d", "--name", cname, "--network", "none", "--tmpfs",
                                   f"/var/lib/postgresql:rw,size={self.b['deep_tmpfs_mb']}m", "-e", f"PGDATA={DEEP_PGDATA}",
                                   "-e", "POSTGRES_HOST_AUTH_METHOD=trust", image], timeout=300)
            if not run.ok:
                return CheckResult(rid, FAIL, f"{name}: the throwaway database did not start", self._tail(run).lstrip(": "))
            deadline = self.now().timestamp() + WAIT_PG_SECONDS
            ready = False
            while True:  # TCP on 127.0.0.1 only answers after the image's init server has stopped
                if self.runner.run(["docker", "exec", cname, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"], timeout=30).ok:
                    ready = True
                    break
                if not self.runner.run(["docker", "ps", "-q", "--filter", f"name={cname}"], timeout=30).out.strip():
                    logs = self.runner.run(["docker", "logs", "--tail", "3", cname], timeout=30)  # it exited: say why now
                    return CheckResult(rid, FAIL, f"{name}: the throwaway database exited at start", self._tail(logs).lstrip(": "))
                if self.now().timestamp() >= deadline:
                    break
                self.sleep(2)
            if not ready:
                return CheckResult(rid, FAIL, f"{name}: the throwaway database never became ready")
            cp = self.runner.run(["docker", "cp", str(dump), f"{cname}:/tmp/restore.pgdump"], timeout=600)
            rs = self.runner.run(["docker", "exec", cname, "pg_restore", "-U", "postgres", "-d", "postgres", "--no-owner",
                                  "--no-privileges", "--exit-on-error", "/tmp/restore.pgdump"], timeout=1800) if cp.ok else cp
            if not rs.ok:
                full = "No space left" in (rs.err or "") + (rs.out or "")
                return CheckResult(rid, FAIL, f"{name}: pg_restore failed", self._tail(rs).lstrip(": "),
                                   f"the database is larger than backup.deep_tmpfs_mb ({self.b['deep_tmpfs_mb']} MB): raise it if the machine has the memory"
                                   if full else "take a new backup; this dump cannot be loaded")
            q = self.runner.run(["docker", "exec", cname, "psql", "-U", "postgres", "-d", "postgres", "-Atc",
                                 "select count(*) from information_schema.tables where table_schema not in "
                                 "('pg_catalog','information_schema')"], timeout=60)
            n = int(q.out.strip()) if q.ok and q.out.strip().isdigit() else 0
            if n == 0:
                return CheckResult(rid, FAIL, f"{name}: the dump loaded but holds no tables")
            return CheckResult(rid, PASS, f"{name}: the dump loads into a fresh database", f"{n} tables")
        finally:
            self.runner.run(["docker", "rm", "-f", "-v", cname], timeout=60)

    # ------------------------------------------------------------- restore ----
    def run_restore(self, target: str, snapshot: str | None, only: list[str]) -> Result:
        self.need_restic()
        self.load_creds()
        self.open_repo()
        raw = Path(os.path.abspath(target))
        if raw.is_symlink():
            raise EstateError(f"--restore-to {target} is a symbolic link", EXIT_USAGE, "give a real directory, not a link to one")
        tgt = raw.resolve()  # follow links in the parents too: a link into the live data must not get past the guards
        self._restore_guards(target, tgt)
        if tgt.exists() and (not tgt.is_dir() or any(tgt.iterdir())):
            raise EstateError(f"{target} exists and is not an empty directory", EXIT_USAGE, "give a new or empty directory")
        for o in only:
            if not o.startswith("/") or ".." in o.split("/"):
                raise EstateError(f"--only {o!r} must be an absolute path without ..", EXIT_USAGE)
        snap = self.latest_snapshot(snapshot)
        ident = self._make_restore_dir(tgt)
        self._restore_guards(target, tgt, ident)  # again, right before restic: nothing may have been swapped in meanwhile
        args = ["restore", str(snap["id"]), "--target", str(tgt), "--verify"]
        for o in only:
            args += ["--include", o]
        p = self.restic(args)
        if not p.ok:
            raise EstateError(f"restore failed (restic exit {p.rc})" + self._tail(p), EXIT_FAILED,
                              "the target directory was left as it is; remove it before trying again")
        inst = tgt / str(self.instance).lstrip("/")
        lines = [f"using snapshot {str(snap['id'])[:8]} from {str(snap.get('time', '?'))[:19]}Z: {snap.get('_why', '')}",
                 f"restored snapshot {str(snap['id'])[:8]} into {tgt} and verified every file",
                 f"  instance directory: {inst}",
                 f"  /var/data:          {tgt / self.data_dir.lstrip('/')}",
                 f"  database dumps:     {inst / STAGING_REL / 'dumps'}",
                 "Nothing live was touched. To put data back: stop the services that use it, copy it into place (rsync -a), start them.",
                 "To load a database dump: docker exec -i <container> pg_restore -U <user> -d <database> --clean --if-exists < file.pgdump"]
        return Result("backup", lines=lines, extra={"snapshot": str(snap["id"])[:8], "target": str(tgt)})

    def _restore_guards(self, shown: str, tgt: Path, ident: tuple[int, int] | None = None) -> None:
        """Refuse a restore target that is, or is inside, live data. Compares paths (links resolved) and the identity
        (device, inode) of every existing ancestor, so a bind mount or a second mount of the live data is caught too."""
        guards = [Path(self.data_dir), self.instance]
        ids = set()
        for g in guards:
            try:
                st = g.stat()
                ids.add((st.st_dev, st.st_ino))
            except OSError:
                pass
        for g in [Path("/")] + guards:
            g = g.resolve()
            if tgt == g or (g != Path("/") and g in tgt.parents):
                raise EstateError(f"--restore-to {shown} is inside the live data ({g})", EXIT_USAGE,
                                  "restore into an empty scratch directory, then copy back what you need (see the docs)")
        for a in [tgt, *tgt.parents]:
            try:
                st = a.stat()
            except OSError:
                continue
            if a != Path("/") and (st.st_dev, st.st_ino) in ids:
                raise EstateError(f"--restore-to {shown} is inside the live data (it is, or lies under, a second mount of it)", EXIT_USAGE,
                                  "restore into an empty scratch directory, then copy back what you need (see the docs)")
        if ident is not None:
            try:
                now = os.lstat(tgt)
            except OSError:
                now = None
            if now is None or not stat.S_ISDIR(now.st_mode) or (now.st_dev, now.st_ino) != ident:
                raise EstateError(f"{shown} changed while it was being prepared", EXIT_FAILED, "nothing was restored; run it again")

    def _make_restore_dir(self, tgt: Path) -> tuple[int, int]:
        """Create (or take over, when empty) the restore directory without following a link: `mkdir` fails on anything that
        is already there, the directory is opened O_NOFOLLOW, must be ours and empty, and is chmod-ed through the open fd."""
        tgt.parent.mkdir(parents=True, exist_ok=True)
        created = True
        try:
            os.mkdir(tgt, 0o700)
        except FileExistsError:
            created = False
        try:
            fd = os.open(tgt, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            raise EstateError(f"{tgt} is not a plain directory", EXIT_USAGE, "give a new or empty directory") from None
        try:
            st = os.fstat(fd)
            if st.st_uid != os.geteuid():
                raise EstateError(f"{tgt} is owned by someone else", EXIT_USAGE, "give a new directory")
            if not created and os.listdir(fd):
                raise EstateError(f"{tgt} exists and is not an empty directory", EXIT_USAGE, "give a new or empty directory")
            os.fchmod(fd, 0o700)
            return (st.st_dev, st.st_ino)
        finally:
            os.close(fd)

    # ----------------------------------------------------------- the rest ----
    def run_snapshots(self) -> Result:
        self.need_restic()
        self.load_creds()
        p = self.restic(["snapshots", "--tag", TAG, "--host", self.host, "--compact"], timeout=600)
        if not p.ok:
            raise self.repo_error(p, "cannot list snapshots")
        return Result("backup", lines=p.out.rstrip().splitlines())

    def run_reveal_key(self, as_json: bool) -> Result:
        if as_json:
            raise EstateError("--reveal-key never prints a secret in --json mode", EXIT_USAGE, "run it on a terminal without --json")
        if not stdout_is_tty():
            raise EstateError("--reveal-key prints only to a terminal, and stdout is not one", EXIT_USAGE,
                              "run it in an interactive shell on this machine, not in a pipe, a log or an agent's tool call")
        creds = self.load_creds()
        return Result("backup", lines=[
            f"repository: {bs.repository(self.b)}", f"password:   {creds['restic_password']}",
            "Store the password (and, for S3, the access keys) somewhere that is not this machine. Without the password the",
            "backup cannot be opened. Clear your terminal's scrollback when you are done."])

    def run_status(self) -> Result:
        rec = read_record(self.instance)
        ok, att, chk = rec.get("last_success") or {}, rec.get("last_attempt") or {}, rec.get("last_check") or {}
        lines = [f"target:       {target_label(self.b)}",
                 f"timer:        {'installed' if (self.unit_dir / (UNIT_NAME + '.timer')).exists() else 'not installed'}",
                 f"last success: {ok.get('finished_at', 'never')} (snapshot {ok.get('snapshot', '-')})",
                 f"last attempt: {att.get('at', 'never')}" + ("" if att.get("ok", True) else f" FAILED: {att.get('error', '')}"),
                 f"last check:   {chk.get('finished_at', 'never')}" + ("" if not chk else (" passed" if chk.get("ok") else " FAILED"))]
        return Result("backup", lines=lines, extra={"record": rec, "target": self.b["target"]})

    # --------------------------------------------------------------- setup ----
    def run_setup(self, cred_source: str | None) -> Result:
        self.need_restic()
        pw_file = Path(self.s["vault_password_file"])
        if not pw_file.is_file():
            raise EstateError(f"the vault password file {pw_file} is missing", EXIT_DATA, "restore it from your own copy")
        supplied = read_credentials(cred_source) if cred_source else {}
        have: dict = {}
        if self.vault_file.exists():
            have = self.vault().load_yaml(self.vault_file)
        generated = False
        new = {k: have.get(k, "") or "" for k in CRED_KEYS}
        for k, v in supplied.items():
            if k == "restic_password" and new[k] and v != new[k]:
                raise EstateError("restic_password differs from the stored one", EXIT_DATA,
                                  "a repository's password cannot be swapped here; change it with `restic key passwd` and edit the vault")
            new[k] = v
        if not new["restic_password"]:
            new["restic_password"] = _secrets.token_urlsafe(32)
            generated = True
        if self.b["target"] == "s3":
            missing = [k for k in ("s3_access_key_id", "s3_secret_access_key") if not new[k]]
            if missing:
                raise EstateError("missing S3 credential(s): " + ", ".join(missing), EXIT_DATA,
                                  "put them in a root-only file and run `sk-estate backup --setup --credentials-file FILE` "
                                  "(or `-` to read them from stdin)")
        self.paths_guard()
        self.disk_guard()
        self.data_dir_guard(require_postgres=False)
        if self.b["target"] == "local" and not Path(self.b["path"]).exists():
            Path(self.b["path"]).mkdir(parents=True, mode=0o700)
        steps = []
        changed = self.vault().write_if_changed(self.vault_file, HEADER + yaml.safe_dump({k: new[k] for k in CRED_KEYS}, sort_keys=False))
        steps.append({"id": "credentials", "status": "changed" if changed else "done", "changed": changed,
                      "detail": f"{VAULT_FILE} (encrypted)", "verified": True, "next_action": None})
        self.load_creds()
        (self.instance / CACHE_REL).mkdir(parents=True, exist_ok=True, mode=0o700)
        p = self.restic(["cat", "config"], timeout=300)
        created = False
        if p.rc == 10 or (not p.ok and ("does not exist" in p.err or "Is there a repository" in p.err)):
            i = self.restic(["init"], timeout=600)
            if not i.ok:
                raise EstateError(f"restic init failed (exit {i.rc})" + self._tail(i), EXIT_FAILED,
                                  "check the target path or bucket, the endpoint and the keys")
            created = True
        elif not p.ok:
            raise self.repo_error(p, "cannot open the repository")
        steps.append({"id": "repository", "status": "changed" if created else "done", "changed": created,
                      "detail": ("created at " if created else "found at ") + target_label(self.b), "verified": True, "next_action": None})
        t_changed, t_detail = self.sync_timer()
        steps.append({"id": "timer", "status": "changed" if t_changed else "done", "changed": t_changed, "detail": t_detail,
                      "verified": True, "next_action": None})
        lines = [f"{'changed' if s['changed'] else 'ok     '} {s['id']}: {s['detail']}" for s in steps]
        nxt = "run `sk-estate backup`, then `sk-estate backup --check`"
        if generated:
            lines.append("A repository password was generated. Run `sk-estate backup --reveal-key` in a terminal and store it "
                         "OFF this machine: without it the backup cannot be opened.")
            nxt = "run `sk-estate backup --reveal-key` and store the password off this machine, then `sk-estate backup`"
        return Result("backup", steps=steps, lines=lines, next_action=nxt, extra={"generated_password": generated})

    def disk_guard(self) -> None:
        """A local target must not silently sit on the filesystem of `/`, of /var/data or of the instance: a backup disk that
        is not mounted leaves an empty directory there, and the next run would fill the machine it protects.
        `backup.mountpoint` names the mount the path must be under (refused while it is not mounted);
        `backup.allow_same_disk: true` accepts a path on the same filesystem as the data."""
        if self.b["target"] != "local":
            return
        mp = os.path.realpath(self.b["mountpoint"]) if self.b["mountpoint"] else ""  # a link to a mount is not itself one
        if mp and not is_mount(mp):
            raise EstateError(f"{mp} (backup.mountpoint) is not mounted, so {self.b['path']} would be a plain directory on another filesystem",
                              EXIT_DATA, "mount the backup disk, then run again")
        if self.b["allow_same_disk"]:
            return
        p = Path(self.b["path"])
        while not p.exists() and p != p.parent:
            p = p.parent
        here = device_of(str(p))
        if here is None:
            return
        for label, other in (("/", "/"), (self.data_dir, self.data_dir), (str(self.instance), str(self.instance))):
            if device_of(other) == here:
                raise EstateError(f"backup.path {self.b['path']} is on the same filesystem as {label} (a backup disk that is not mounted looks like this)",
                                  EXIT_DATA, "mount the backup disk (and set `backup.mountpoint` to it); or, if a copy on this "
                                  "filesystem is what you want, set `backup.allow_same_disk: true` (it protects against mistakes, not "
                                  "against losing the disk)")

    def paths_guard(self) -> None:
        if self.b["target"] == "local":
            p = Path(self.b["path"]).resolve()
            for g in (self.instance.resolve(), Path(self.data_dir).resolve()):
                if p == g or g in p.parents:
                    raise EstateError(f"backup.path {self.b['path']} is inside {g}, which is backed up", EXIT_DATA,
                                      "choose a directory outside the instance directory and /var/data")

    # ----------------------------------------------------------------- timer ----
    def tool_path(self) -> str:
        fw = self.instance / "framework" / "tools" / "sk-estate"
        path = fw if fw.exists() else Path(__file__).resolve().parent.parent / "sk-estate"
        return str(path)

    def unit_texts(self) -> tuple[str, str]:
        tool, inst = self.tool_path(), str(self.instance)
        for v in (tool, inst):
            if any(c.isspace() or c in '"\'%$\\' for c in v):
                raise EstateError(f"cannot write a systemd unit for the path {v!r}", EXIT_DATA, "use a path without spaces or quotes")
        service = ("[Unit]\nDescription=sk-estate backup (restic)\nAfter=docker.service network-online.target\nWants=network-online.target\n"
                   f"ConditionPathExists={inst}/estate.yml\n\n[Service]\nType=oneshot\nExecStart={tool} backup --instance {inst}\n"
                   "Nice=10\nIOSchedulingClass=idle\nTimeoutStartSec=6h\n")
        timer = ("[Unit]\nDescription=sk-estate backup, scheduled\n\n[Timer]\n"
                 f"OnCalendar={self.b['timer']['on_calendar']}\nRandomizedDelaySec=30min\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n")
        return service, timer

    def sync_timer(self) -> tuple[bool, str]:
        """The timer is declarative: installed when backup.timer.enabled, removed when it is not (and ours is there)."""
        svc_p, tim_p = self.unit_dir / f"{UNIT_NAME}.service", self.unit_dir / f"{UNIT_NAME}.timer"
        if self.b["timer"]["enabled"]:
            service, timer = self.unit_texts()
            changed = False
            for path, text in ((svc_p, service), (tim_p, timer)):
                if not path.exists() or path.read_text() != text:
                    path.write_text(text)
                    os.chmod(path, 0o644)
                    changed = True
            if changed:
                self.runner.run(["systemctl", "daemon-reload"], timeout=60)
            en = self.runner.run(["systemctl", "enable", "--now", f"{UNIT_NAME}.timer"], timeout=60)
            if not en.ok:
                raise EstateError(f"systemctl enable failed (exit {en.rc})", EXIT_FAILED, "run `systemctl status sk-estate-backup.timer`")
            return changed, f"{UNIT_NAME}.timer installed ({self.b['timer']['on_calendar']})"
        if tim_p.exists() or svc_p.exists():
            self.runner.run(["systemctl", "disable", "--now", f"{UNIT_NAME}.timer"], timeout=60)
            tim_p.unlink(missing_ok=True)
            svc_p.unlink(missing_ok=True)
            self.runner.run(["systemctl", "daemon-reload"], timeout=60)
            return True, f"{UNIT_NAME}.timer removed (backup.timer.enabled is false)"
        return False, "no timer (backup.timer.enabled is false)"


# ---------------------------------------------------------------- helpers ----

class _Lock:
    """flock on `.sk-estate/backup/lock`: one backup, check or restore at a time on an instance."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.fd: int | None = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise EstateError("another sk-estate backup run is in progress", EXIT_TRY_LATER, "wait for it to finish") from None
        self.fd = fd
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _summary(out: str) -> dict:
    last: dict = {}
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("{") and '"summary"' in line:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("message_type") == "summary":
                last = d
    return last


def _count(rows: list[CheckResult]) -> dict:
    out = {"pass": 0, "warn": 0, "fail": 0, "skip": 0}
    for r in rows:
        out[r.status.lower()] = out.get(r.status.lower(), 0) + 1
    return out


def read_credentials(source: str) -> dict:
    """Credentials from a root-only file or `-` (stdin): a YAML mapping of restic_password, s3_access_key_id and
    s3_secret_access_key. Errors name keys, never values."""
    if source == "-":
        text = sys.stdin.read()
    else:
        p = Path(source)
        try:
            st = p.stat()
        except OSError:
            raise EstateError(f"cannot read {source}", EXIT_DATA) from None
        if st.st_mode & 0o077:
            raise EstateError(f"{source} is readable by others (mode {st.st_mode & 0o777:04o})", EXIT_DATA, f"chmod 600 {source}")
        text = p.read_text()
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        raise EstateError("the credentials are not valid YAML", EXIT_DATA, "write `key: value` lines") from None
    if not isinstance(data, dict):
        raise EstateError("the credentials must be `key: value` lines", EXIT_DATA)
    unknown = [k for k in data if k not in CRED_KEYS]
    if unknown:
        raise EstateError("unknown credential key(s): " + ", ".join(str(k) for k in unknown), EXIT_DATA,
                          "allowed: " + ", ".join(CRED_KEYS))
    out = {}
    for k, v in data.items():
        if not (isinstance(v, str) and v.strip() and "\n" not in v.strip()):
            raise EstateError(f"{k} must be one non-empty line", EXIT_DATA)
        out[k] = v.strip()
    return out


# -------------------------------------------------------------------- cli ----

def add_args(p: argparse.ArgumentParser) -> None:
    g = p.add_mutually_exclusive_group()
    g.add_argument("--setup", action="store_true", help="store credentials, create the repository, install or remove the timer")
    g.add_argument("--check", action="store_true", help="the restore check: verify, restore the newest snapshot to a scratch directory")
    g.add_argument("--restore-to", metavar="DIR", help="restore a snapshot into an empty directory (never over live data)")
    g.add_argument("--status", action="store_true", help="what the last backup and check did (offline)")
    g.add_argument("--snapshots", action="store_true", help="list the snapshots in the repository")
    g.add_argument("--reveal-key", action="store_true", help="print the repository password on a terminal")
    p.add_argument("--credentials-file", metavar="FILE", help="with --setup: a root-only file (or `-` for stdin) with restic_password and the S3 keys")
    p.add_argument("--full", action="store_true", help="with --check: read every data file and restore everything (needs disk space)")
    p.add_argument("--deep", action="store_true", help="with --check: load each database dump into a throwaway database container")
    p.add_argument("--snapshot", metavar="ID", help="with --restore-to: a snapshot id (default: the newest)")
    p.add_argument("--only", action="append", default=[], metavar="PATH", help="with --restore-to: restore only this absolute path (repeatable)")


def run_backup(args: argparse.Namespace) -> Result:
    from .up import Lock  # late: up imports cli

    stray = [f for f, on in (("--credentials-file", args.credentials_file and not args.setup), ("--full", args.full and not args.check),
                             ("--deep", args.deep and not args.check), ("--snapshot", args.snapshot and not args.restore_to),
                             ("--only", args.only and not args.restore_to)) if on]
    if stray:
        raise EstateError(f"{', '.join(stray)} does not go with this mode", EXIT_USAGE, "see `sk-estate backup --help`")
    inst = Path(args.instance)
    s = settings_mod.load(inst / instance_mod.SETTINGS_FILE)
    eng = Engine(inst, s)
    if args.status:
        return eng.run_status()
    if args.reveal_key:
        return eng.run_reveal_key(bool(getattr(args, "json", False)))
    with Lock(inst, exclusive=False):  # not while `up`, `down` or a full doctor runs
        with eng.lock():
            if args.setup:
                return eng.run_setup(args.credentials_file)
            if args.check:
                return eng.run_check(args.full, args.deep)
            if args.restore_to:
                return eng.run_restore(args.restore_to, args.snapshot, args.only)
            if args.snapshots:
                return eng.run_snapshots()
            return eng.run_backup()

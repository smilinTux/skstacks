"""The `backup:` section of estate.yml (SE-11): validate and normalize.

Pure functions of the settings dict, with no imports from the rest of sk-estate, so settings.py can call
them without a cycle. The section is opt-in: an estate.yml without it gets no `backup` key at all in the
normalized settings (existing estates see no change), and `dump` writes it back only when it was there.

    backup:
      enabled: true
      target: local            # local | s3
      path: /srv/estate-backups     # target local: an absolute directory (not under /var/data)
      s3:                      # target s3
        endpoint: ""           # host[:port] or http(s)://host[:port]; empty = AWS
        bucket: example-estate-backups
        prefix: estate
        region: ""
      keep: {daily: 7, weekly: 4, monthly: 6}
      max_age_hours: 36        # doctor warns when the newest backup is older
      mountpoint: ""           # target local: a mount point (e.g. /mnt/backup-disk) that backup.path is under; refuses when it is not mounted
      allow_same_disk: false   # target local: true accepts a path on the same filesystem as / (survives mistakes, not a dead disk)
      deep_tmpfs_mb: 1024      # RAM the `--check --deep` throwaway database may use
      timer: {enabled: false, on_calendar: "*-*-* 03:30:00"}
      databases: []            # extra: [{name, kind: postgres, service, database, user, data_dir}]; data_dir: its host data directory,
                               #   at least two levels under /var/data (/var/data/shop/postgres), kept out of the snapshot
      exclude: []              # extra restic exclude patterns (absolute paths or globs)

Credentials are NOT here: the restic repository password and the S3 keys live in `backup.vault.yml`
in the instance directory (encrypted with the instance's vault password file).
"""
from __future__ import annotations

import re
from typing import Any

TARGETS = ("local", "s3")
KINDS = ("postgres",)
KEYS = {"enabled", "target", "path", "s3", "keep", "max_age_hours", "mountpoint", "allow_same_disk", "deep_tmpfs_mb", "timer", "databases", "exclude"}
S3_KEYS = {"endpoint", "bucket", "prefix", "region"}
KEEP_KEYS = ("daily", "weekly", "monthly")
TIMER_KEYS = {"enabled", "on_calendar"}
DB_KEYS = {"name", "kind", "service", "database", "user", "data_dir"}

DEFAULT_KEEP = {"daily": 7, "weekly": 4, "monthly": 6}
DEFAULT_MAX_AGE_H = 36
DEFAULT_DEEP_TMPFS_MB = 1024
DEFAULT_CALENDAR = "*-*-* 03:30:00"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
IDENT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,63}$")
SERVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
ENDPOINT_RE = re.compile(r"^(https?://)?[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:\d{1,5})?$")
PREFIX_RE = re.compile(r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$")
REGION_RE = re.compile(r"^[a-z0-9-]{2,32}$")
CALENDAR_RE = re.compile(r"^[A-Za-z0-9 *:,./-]{1,64}$")
GLOB_RE = re.compile(r"[*?\[\]{}\\]")
PATH_RE = re.compile(r"^/[^\x00-\x1f\x7f]*$")
RESERVED_NAMES = ("sso", "manifest")  # `sso` is the built-in dump; extra databases need their own name


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def validate(b: Any) -> list[str]:
    """Problems with the `backup:` section (empty list = valid). `b` is the raw value."""
    if not isinstance(b, dict):
        return ["backup: must be a mapping"]
    errs: list[str] = []
    for k in b:
        if k not in KEYS:
            errs.append(f"backup.{k}: unknown key")
    if not isinstance(b.get("enabled", False), bool):
        errs.append("backup.enabled: bool")
    target = b.get("target", "local")
    if target not in TARGETS:
        errs.append("backup.target: local | s3")
    path = b.get("path", "")
    if not (isinstance(path, str) and (path == "" or PATH_RE.fullmatch(path))):
        errs.append("backup.path: an absolute path")
    elif isinstance(path, str) and path:
        parts = path.split("/")
        if ".." in parts or path == "/":
            errs.append("backup.path: a real directory, not / or a path with ..")
        elif _under(path, "/var/data") or _under(path, "/proc") or _under(path, "/sys") or _under(path, "/dev"):
            errs.append("backup.path: not under /var/data (it would back itself up) or a system directory")
    s3 = b.get("s3", {})
    if not isinstance(s3, dict):
        errs.append("backup.s3: must be a mapping")
        s3 = {}
    for k in s3:
        if k not in S3_KEYS:
            errs.append(f"backup.s3.{k}: unknown key")
    for key, rx in (("endpoint", ENDPOINT_RE), ("prefix", PREFIX_RE), ("region", REGION_RE)):
        v = s3.get(key, "")
        if not (isinstance(v, str) and (v == "" or rx.fullmatch(v))):
            errs.append(f"backup.s3.{key}: not a valid value")
    bucket = s3.get("bucket", "")
    if not (isinstance(bucket, str) and (bucket == "" or BUCKET_RE.fullmatch(bucket))):
        errs.append("backup.s3.bucket: a bucket name (3 to 63 lowercase letters, digits, dots, hyphens)")
    if b.get("enabled") is True:
        if target == "local" and not path:
            errs.append("backup.path: required when target is local")
        if target == "s3" and not bucket:
            errs.append("backup.s3.bucket: required when target is s3")
    keep = b.get("keep", {})
    if not isinstance(keep, dict):
        errs.append("backup.keep: must be a mapping")
        keep = {}
    for k, v in keep.items():
        if k not in KEEP_KEYS:
            errs.append(f"backup.keep.{k}: unknown key (daily, weekly, monthly)")
        elif not (_is_int(v) and 0 <= v <= 3650):
            errs.append(f"backup.keep.{k}: a whole number from 0 to 3650")
    if keep and all(_is_int(keep.get(k, DEFAULT_KEEP[k])) and keep.get(k, DEFAULT_KEEP[k]) == 0 for k in KEEP_KEYS):
        errs.append("backup.keep: at least one of daily, weekly, monthly must be above 0 (all zero would delete every backup)")
    age = b.get("max_age_hours", DEFAULT_MAX_AGE_H)
    if not (_is_int(age) and 1 <= age <= 24 * 365):
        errs.append("backup.max_age_hours: a whole number of hours, 1 or more")
    mp = b.get("mountpoint", "")
    if not (isinstance(mp, str) and (mp == "" or (PATH_RE.fullmatch(mp) and mp != "/" and ".." not in mp.split("/")))):
        errs.append("backup.mountpoint: an absolute path to a mount point, or empty")
    elif mp and isinstance(path, str) and path and not _under(path, mp):
        errs.append("backup.mountpoint: backup.path must be at or under it")
    if not isinstance(b.get("allow_same_disk", False), bool):
        errs.append("backup.allow_same_disk: bool")
    mb = b.get("deep_tmpfs_mb", DEFAULT_DEEP_TMPFS_MB)
    if not (_is_int(mb) and 64 <= mb <= 65536):
        errs.append("backup.deep_tmpfs_mb: a whole number of megabytes from 64 to 65536")
    timer = b.get("timer", {})
    if not isinstance(timer, dict):
        errs.append("backup.timer: must be a mapping")
        timer = {}
    for k in timer:
        if k not in TIMER_KEYS:
            errs.append(f"backup.timer.{k}: unknown key")
    if not isinstance(timer.get("enabled", False), bool):
        errs.append("backup.timer.enabled: bool")
    cal = timer.get("on_calendar", DEFAULT_CALENDAR)
    if not (isinstance(cal, str) and CALENDAR_RE.fullmatch(cal)):
        errs.append("backup.timer.on_calendar: a systemd calendar expression such as '*-*-* 03:30:00'")
    dbs = b.get("databases", [])
    if not isinstance(dbs, list):
        errs.append("backup.databases: must be a list")
        dbs = []
    seen: set[str] = set()
    for i, d in enumerate(dbs):
        where = f"backup.databases[{i}]"
        if not isinstance(d, dict):
            errs.append(f"{where}: must be a mapping")
            continue
        for k in d:
            if k not in DB_KEYS:
                errs.append(f"{where}.{k}: unknown key")
        name = d.get("name")
        if not (isinstance(name, str) and NAME_RE.fullmatch(name)):
            errs.append(f"{where}.name: required, lowercase letters, digits, - and _")
        elif name in RESERVED_NAMES:
            errs.append(f"{where}.name: {name!r} is reserved")
        elif name in seen:
            errs.append(f"{where}.name: {name!r} is used twice")
        else:
            seen.add(name)
        if d.get("kind") not in KINDS:
            errs.append(f"{where}.kind: postgres (the only kind with a built-in dump)")
        svc = d.get("service")
        if not (isinstance(svc, str) and SERVICE_RE.fullmatch(svc)):
            errs.append(f"{where}.service: required, the Swarm service name (docker service ls)")
        for k in ("database", "user"):
            v = d.get(k, "")
            if not (isinstance(v, str) and (v == "" or IDENT_RE.fullmatch(v))):
                errs.append(f"{where}.{k}: letters, digits, _ . -")
        dd = d.get("data_dir", "")
        if not isinstance(dd, str):
            errs.append(f"{where}.data_dir: a path")
        elif dd:
            parts = dd.rstrip("/").split("/")
            if not PATH_RE.fullmatch(dd) or GLOB_RE.search(dd) or "" in parts[1:] or "." in parts or ".." in parts:
                errs.append(f"{where}.data_dir: an absolute path with no .., ., // or wildcard characters")
            elif not (_under(dd.rstrip("/"), "/var/data") and len(parts) >= 5):  # ['', 'var', 'data', '<app>', '<dir>', ...]
                errs.append(f"{where}.data_dir: the database's own directory at least two levels under /var/data "
                            "(for example /var/data/shop/postgres), never /var/data or a whole app volume")
    ex = b.get("exclude", [])
    if not (isinstance(ex, list) and all(isinstance(x, str) and PATH_RE.fullmatch(x) for x in ex)):
        errs.append("backup.exclude: a list of absolute paths or globs")
    return errs


def normalize(b: dict) -> dict:
    """The full section with every default filled in. Call only on validated data."""
    s3 = b.get("s3", {}) or {}
    keep = b.get("keep", {}) or {}
    timer = b.get("timer", {}) or {}
    return {
        "enabled": b.get("enabled", False),
        "target": b.get("target", "local"),
        "path": b.get("path", ""),
        "s3": {"endpoint": s3.get("endpoint", ""), "bucket": s3.get("bucket", ""),
               "prefix": s3.get("prefix", ""), "region": s3.get("region", "")},
        "keep": {k: keep.get(k, DEFAULT_KEEP[k]) for k in KEEP_KEYS},
        "max_age_hours": b.get("max_age_hours", DEFAULT_MAX_AGE_H),
        "mountpoint": (b.get("mountpoint", "") or "").rstrip("/"),
        "allow_same_disk": b.get("allow_same_disk", False),
        "deep_tmpfs_mb": b.get("deep_tmpfs_mb", DEFAULT_DEEP_TMPFS_MB),
        "timer": {"enabled": timer.get("enabled", False), "on_calendar": timer.get("on_calendar", DEFAULT_CALENDAR)},
        "databases": [{"name": d["name"], "kind": d["kind"], "service": d["service"],
                       "database": d.get("database", ""), "user": d.get("user", ""),
                       "data_dir": d.get("data_dir", "").rstrip("/") if d.get("data_dir") else ""} for d in b.get("databases", []) or []],
        "exclude": list(b.get("exclude", []) or []),
    }


def repository(b: dict) -> str:
    """The restic repository string for a normalized section. Carries no secret."""
    if b["target"] == "local":
        return b["path"]
    s3 = b["s3"]
    ep = s3["endpoint"] or "s3.amazonaws.com"
    parts = [ep.rstrip("/"), s3["bucket"]] + ([s3["prefix"]] if s3["prefix"] else [])
    return "s3:" + "/".join(parts)

"""`.sk-estate/state.json`: what `up` has done, so a killed run resumes (DESIGN 4.7).

The file is progress only, never the source of truth: deleting it makes the next
`up --execute` redo every step (each one is idempotent). It holds no secret, only
fingerprints (hashes), timestamps and a few host facts, and is written root 0600
through a temp file and a rename so a kill never leaves half a file.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from . import EXIT_DATA, EstateError

SCHEMA = 1
STATE_REL = Path(".sk-estate") / "state.json"
LOCK_REL = Path(".sk-estate") / "lock"

DONE, FAILED, PENDING = "done", "failed", "pending"


def fingerprint(payload: object) -> str:
    """sha256 of canonical JSON. Secrets may be inside the payload: only the hash is kept."""
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    return "sha256:" + hashlib.sha256(blob).hexdigest()


class State:
    def __init__(self, path: Path, data: dict | None = None):
        self.path = Path(path)
        self.data = data or {"schema": SCHEMA, "framework_commit": "", "updated_at": "",
                             "steps": {}, "facts": {}, "pending_human": None}

    # ---------------------------------------------------------------- io ----
    @classmethod
    def load(cls, instance: Path) -> "State":
        path = Path(instance) / STATE_REL
        if not path.exists():
            return cls(path)
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("steps"), dict):
            raise EstateError(
                f"{path} is not a readable state file (schema {SCHEMA})", EXIT_DATA,
                f"move it aside (mv {path} {path}.bad): it is only progress, and `up --execute` redoes every step")
        data.setdefault("facts", {})
        data.setdefault("pending_human", None)
        return cls(path, data)

    def save(self, now: str) -> None:
        self.data["updated_at"] = now
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(self.data, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)
        dfd = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)  # the rename itself must survive a power cut
        finally:
            os.close(dfd)

    # ------------------------------------------------------------- steps ----
    def step(self, sid: str) -> dict:
        return self.data["steps"].get(sid) or {}

    def is_done(self, sid: str) -> bool:
        return self.step(sid).get("status") == DONE

    def is_current(self, sid: str, fp: str) -> bool:
        rec = self.step(sid)
        return rec.get("status") == DONE and rec.get("fingerprint") == fp

    def _rec(self, sid: str) -> dict:
        return self.data["steps"].setdefault(
            sid, {"status": PENDING, "fingerprint": "", "finished_at": None, "attempts": 0, "last_error": None})

    def started(self, sid: str) -> None:
        rec = self._rec(sid)
        rec["attempts"] = int(rec.get("attempts") or 0) + 1

    def mark_done(self, sid: str, fp: str, now: str) -> None:
        rec = self._rec(sid)
        rec.update(status=DONE, fingerprint=fp, finished_at=now, last_error=None)

    def mark_failed(self, sid: str, error: str) -> None:
        rec = self._rec(sid)
        rec.update(status=FAILED, last_error=error[:500])

    # ------------------------------------------------------ facts / human ----
    @property
    def facts(self) -> dict:
        return self.data["facts"]

    @property
    def pending_human(self) -> dict | None:
        return self.data.get("pending_human")

    @pending_human.setter
    def pending_human(self, value: dict | None) -> None:
        self.data["pending_human"] = value

    def set_framework_commit(self, commit: str) -> None:
        self.data["framework_commit"] = commit

"""optional/skpatch-hosts/src/skpatch-hosts/register_systems.js, run with the
real node against a fake linux-update-dashboard.

The fake enforces what the pinned app (2026.10.9) enforces on these routes:
an HS256 `ludash_session` JWT signed with the instance's session key, whose
userId exists and whose sessionVersion matches the users row
(server/auth/session.ts); the `ludash_csrf` double-submit cookie echoed as
`x-csrf-token` on every unsafe method (server/middleware/csrf.ts); and a 403
for any bearer token on POST /api/systems (server/routes/systems.ts). The
users table is a real SQLite file with the app's column names, read by the
script through node:sqlite.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import urllib.parse
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = (Path(__file__).resolve().parents[1] / "ansible" / "optional" / "skpatch-hosts"
          / "src" / "skpatch-hosts" / "register_systems.js")
# Built at import, never literals: a committed key-shaped string trips the
# repo's own secret scan (gitleaks reads history, so it would stay red).
SECRET = secrets.token_hex(32)
_PEM = " ".join(("OPENSSH", "PRIVATE", "KEY"))
KEY = f"-----BEGIN {_PEM}-----\n{secrets.token_hex(16)}\n-----END {_PEM}-----\n"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Dashboard:
    def __init__(self, db: Path):
        self.db = db
        self.credentials: list[dict] = []
        self.systems: list[dict] = []
        self.calls: list[tuple[str, str]] = []
        self.notifications: list[dict] = []
        self.schedules: list[dict] = []
        self.modes: dict[int, str] = {}
        self.scripts: list[dict] = [{"id": "builtin:apt:detect", "readonly": True, "name": "Detect APT"}]
        self.settings: dict[str, str] = {"cmd_timeout_seconds": "120", "cache_duration_hours": "12"}
        self.rules: dict[str, dict] = {"cmd_timeout_seconds": {"min": 10, "max": 1800, "fallback": 120},
                                       "ssh_timeout_seconds": {"min": 5, "max": 120, "fallback": 30}}

    def session_user(self, headers) -> dict | None:
        if headers.get("Authorization", "").startswith("Bearer "):
            return None
        cookies = dict(p.strip().split("=", 1) for p in headers.get("Cookie", "").split(";") if "=" in p)
        tok = cookies.get("ludash_session", "")
        try:
            h, p, sig = tok.split(".")
        except ValueError:
            return None
        want = hmac.new(SECRET.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(want, _b64d(sig)) or json.loads(_b64d(h)) != {"alg": "HS256"}:
            return None
        claims = json.loads(_b64d(p))
        if claims["exp"] < time.time() or claims["exp"] - claims["iat"] > 600:
            return None
        row = sqlite3.connect(self.db).execute(
            "SELECT id, username, role, session_version, auth_provider FROM users WHERE id = ?",
            (claims["userId"],)).fetchone()
        if not row or row[3] != claims["sessionVersion"]:
            return None
        if claims["authMethod"] == "oidc" and row[4] != "oidc":
            return None
        return {"userId": row[0], "username": row[1], "role": row[2]}

    def csrf_ok(self, headers) -> bool:
        cookies = dict(p.strip().split("=", 1) for p in headers.get("Cookie", "").split(";") if "=" in p)
        return bool(cookies.get("ludash_csrf")) and headers.get("x-csrf-token") == cookies.get("ludash_csrf")


def _handler(dash: Dashboard):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _route(self, method):
            dash.calls.append((method, self.path))
            if method == "POST" and self.path == "/api/systems" and self.headers.get("Authorization", "").startswith("Bearer "):
                return self._send(403, {"error": "API tokens cannot configure SSH connections"})
            user = dash.session_user(self.headers)
            if user is None:
                return self._send(401, {"error": "Unauthorized"})
            if method != "GET" and not dash.csrf_ok(self.headers):
                return self._send(403, {"error": "CSRF token missing or invalid"})
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
            if method == "GET" and self.path == "/api/auth/me":
                return self._send(200, {"user": user})
            if method == "GET" and self.path.startswith("/api/credentials"):
                return self._send(200, {"credentials": [{"id": c["id"], "name": c["name"], "kind": "sshKey"} for c in dash.credentials]})
            if method == "POST" and self.path == "/api/credentials":
                assert body["kind"] == "sshKey" and body["payload"]["privateKey"] == KEY
                c = {"id": len(dash.credentials) + 1, **body}
                dash.credentials.append(c)
                return self._send(201, {"id": c["id"]})
            if method == "GET" and self.path == "/api/systems":
                return self._send(200, {"systems": dash.systems})
            if method == "POST" and self.path == "/api/systems":
                s = {"id": len(dash.systems) + 1, **body}
                dash.systems.append(s)
                return self._send(201, {"id": s["id"]})
            if method == "PUT" and self.path.startswith("/api/credentials/"):
                cid = int(self.path.rsplit("/", 1)[1])
                c = next(c for c in dash.credentials if c["id"] == cid)
                assert body["name"] == c["name"] and body["payload"]["privateKey"]
                c["payload"] = body["payload"]
                return self._send(200, {"ok": True})
            if method == "PUT" and self.path.endswith("/update-priority"):
                sid = int(self.path.split("/")[3])
                assert type(body["updatePriority"]) is int and 0 <= body["updatePriority"] <= 99
                next(s for s in dash.systems if s["id"] == sid)["updatePriority"] = body["updatePriority"]
                return self._send(200, {"status": "ok"})
            if method == "PUT" and self.path.endswith("/upgrade-mode"):
                sid = int(self.path.split("/")[3])
                s = next(s for s in dash.systems if s["id"] == sid)
                s["pkgManagerConfigs"] = {"apt": {"defaultUpgradeMode": "full-upgrade" if body["fullUpgrade"] else "upgrade"}}
                return self._send(200, {"status": "ok"})
            if method == "GET" and self.path == "/api/settings":
                return self._send(200, {"settings": dict(dash.settings), "numericSettingRules": dash.rules})
            if method == "PUT" and self.path == "/api/settings":
                assert all(isinstance(v, str) for v in body.values())
                dash.settings.update(body)
                return self._send(200, {"ok": True})
            if method == "GET" and self.path == "/api/scripts":
                return self._send(200, {"scripts": dash.scripts, "packageManagers": []})
            if method == "POST" and self.path == "/api/scripts":
                s = {"id": f"custom:{len(dash.scripts)}", "readonly": False, **body}
                dash.scripts.append(s)
                return self._send(201, {"script": s})
            if method == "PUT" and self.path.startswith("/api/scripts/"):
                sid = urllib.parse.unquote(self.path.rsplit("/", 1)[1])
                next(s for s in dash.scripts if s["id"] == sid).update(body)
                return self._send(200, {"script": {"id": sid}})
            for coll, key in (("notifications", "notifications"), ("schedules", "schedules")):
                items = getattr(dash, coll)
                if method == "GET" and self.path == f"/api/{coll}":
                    # secrets come back masked, as the app does
                    masked = [{**i, "config": {k: ("(stored)" if "assword" in k else v) for k, v in i.get("config", {}).items()}} for i in items]
                    return self._send(200, {key: masked})
                if method == "POST" and self.path == f"/api/{coll}":
                    i = {"id": len(items) + 1, **body}
                    items.append(i)
                    return self._send(201, {"id": i["id"]})
                if method == "PUT" and self.path.startswith(f"/api/{coll}/"):
                    iid = int(self.path.rsplit("/", 1)[1])
                    next(i for i in items if i["id"] == iid).update(body)
                    return self._send(200, {"ok": True})
            return self._send(404, {"error": "not found"})

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def do_PUT(self):
            self._route("PUT")

    return H


@pytest.fixture
def dash(tmp_path):
    db = tmp_path / "data" / "dashboard.db"
    db.parent.mkdir()
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE, password_hash TEXT, "
                "session_version INTEGER NOT NULL DEFAULT 0, auth_provider TEXT NOT NULL DEFAULT 'password', "
                "role TEXT NOT NULL DEFAULT 'admin')")
    con.execute("INSERT INTO users (id, username, session_version, auth_provider, role) VALUES "
                "(1, 'admin', 3, 'password', 'admin'), (2, 'chef', 0, 'oidc', 'admin'), (3, 'viewer', 0, 'password', 'read-only')")
    con.commit()
    con.close()
    (db.parent / ".secret_key").write_text(SECRET + "\n")
    d = Dashboard(db)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _handler(d))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    d.port = srv.server_address[1]
    yield d
    srv.shutdown()


def _run(dash, cfg):
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "LUDASH_DB_PATH": str(dash.db), "LUDASH_PORT": str(dash.port)}
    return subprocess.run(["node", "--no-warnings", "-e", SCRIPT.read_text()], input=json.dumps(cfg),
                          capture_output=True, text=True, timeout=60, env=env)


def _cfg(**kw):
    cfg = {"register_as": "admin", "credential_id": 0,
           "credential": {"name": "skpatch-hosts skpatch-ro", "username": "skpatch-ro", "private_key": KEY},
           "systems": [{"name": "wkr-1", "hostname": "10.0.0.21", "port": 22},
                       {"name": "mgr-1", "hostname": "10.0.0.11", "port": 22}]}
    cfg.update(kw)
    return cfg


def test_creates_the_credential_and_systems_then_is_idempotent(dash):
    first = _run(dash, _cfg())
    assert first.returncode == 0, first.stderr
    assert "credential skpatch-hosts skpatch-ro: created (id 1)" in first.stdout
    assert "wkr-1: created" in first.stdout and "mgr-1: created" in first.stdout
    assert first.stdout.rstrip().endswith("registration: ok")
    assert [s["hostname"] for s in dash.systems] == ["10.0.0.21", "10.0.0.11"]
    assert all(s["credentialId"] == 1 and s["hostKeyVerificationEnabled"] is False for s in dash.systems)
    second = _run(dash, _cfg())
    assert second.returncode == 0, second.stderr
    assert "created" not in second.stdout and "credential skpatch-hosts skpatch-ro: unchanged (id 1)" in second.stdout
    assert len(dash.systems) == 2 and len(dash.credentials) == 1
    assert KEY not in first.stdout + first.stderr + second.stdout + second.stderr


def test_never_edits_an_existing_system_and_only_reports_orphans(dash):
    dash.credentials.append({"id": 1, "name": "skpatch-hosts skpatch-ro"})
    dash.systems.append({"id": 1, "name": "renamed-by-hand", "hostname": "10.0.0.21", "port": 22, "credentialId": 1})
    dash.systems.append({"id": 2, "name": "retired", "hostname": "10.0.0.99", "port": 22, "credentialId": 1})
    out = _run(dash, _cfg(credential_id=1))
    assert out.returncode == 0, out.stderr
    assert "wkr-1: unchanged (already registered as renamed-by-hand, id 1)" in out.stdout
    assert "retired (10.0.0.99:22)" in out.stdout
    assert not any(m == "PUT" for m, _ in dash.calls)
    assert [s["name"] for s in dash.systems] == ["renamed-by-hand", "retired", "mgr-1"]


def test_same_name_at_another_address_is_not_registered_twice(dash):
    # A run without the estate's targets inventory sees hosts under their ssh
    # alias instead of ansible_host; that must not add a second system that
    # schedules naming the host would then resolve to.
    dash.credentials.append({"id": 1, "name": "skpatch-hosts skpatch-ro"})
    dash.systems.append({"id": 1, "name": "wkr-1", "hostname": "10.0.0.21", "port": 22, "credentialId": 1})
    out = _run(dash, _cfg(credential_id=1, systems=[{"name": "wkr-1", "hostname": "wkr-1", "port": 22}]))
    assert out.returncode == 0, out.stderr
    assert ("WARN wkr-1: already registered at 10.0.0.21:22 (id 1), this run has it at wkr-1:22; "
            "not creating a duplicate.") in out.stdout
    assert [s["name"] for s in dash.systems] == ["wkr-1"] and len(dash.systems) == 1
    assert "not in this run's target list" not in out.stdout  # the existing one is not an orphan
    assert not any(m in ("PUT", "DELETE") for m, _ in dash.calls)


def test_oidc_account_gets_an_oidc_session(dash):
    out = _run(dash, _cfg(register_as="chef"))
    assert out.returncode == 0, out.stderr
    assert "signed in as chef (oidc" in out.stdout


@pytest.mark.parametrize("who,msg", [("viewer", "is read-only"), ("nobody", "no dashboard user named")])
def test_refuses_a_read_only_or_missing_account(dash, who, msg):
    out = _run(dash, _cfg(register_as=who))
    assert out.returncode != 0 and msg in out.stderr
    assert not dash.calls


def test_a_revoked_session_version_is_not_accepted(dash):
    """If the key or session_version were wrong, the app would 401: the
    script must fail, not report success."""
    (dash.db.parent / ".secret_key").write_text("wrong-key")
    out = _run(dash, _cfg())
    assert out.returncode != 0 and "HTTP 401" in out.stderr
    assert not dash.systems


def test_needs_a_credential(dash):
    out = _run(dash, _cfg(credential={}))
    assert out.returncode != 0 and "set credential_id" in out.stderr


def test_unknown_credential_id_fails(dash):
    out = _run(dash, _cfg(credential_id=7))
    assert out.returncode != 0 and "no sshKey credential with id 7" in out.stderr


def _detected(dash):
    for s in dash.systems:
        s.setdefault("pkgManager", "apt")


def test_sync_credential_rewrites_the_key_of_an_existing_credential(dash):
    dash.credentials.append({"id": 1, "name": "skpatch-ro (estate)", "payload": {"privateKey": "old"}})
    out = _run(dash, _cfg(credential_id=1, sync_credential=True))
    assert out.returncode == 0, out.stderr
    assert "credential skpatch-ro (estate): key synced from this run (id 1)" in out.stdout
    assert dash.credentials[0]["payload"]["privateKey"] == KEY
    assert KEY not in out.stdout + out.stderr
    # off by default: a plain run never touches the key
    dash.credentials[0]["payload"]["privateKey"] = "changed-by-hand"
    assert _run(dash, _cfg(credential_id=1)).returncode == 0
    assert dash.credentials[0]["payload"]["privateKey"] == "changed-by-hand"


def test_upgrade_mode_waits_for_detection_then_converges(dash):
    first = _run(dash, _cfg(upgrade_mode="full-upgrade"))
    assert first.returncode == 0, first.stderr
    assert "wkr-1: upgrade mode pending" in first.stdout
    assert not any(p.endswith("/upgrade-mode") for _, p in dash.calls)
    _detected(dash)
    second = _run(dash, _cfg(upgrade_mode="full-upgrade",
                             systems=[{"name": "wkr-1", "hostname": "10.0.0.21", "port": 22},
                                      {"name": "mgr-1", "hostname": "10.0.0.11", "port": 22, "upgrade_mode": "upgrade"}]))
    assert second.returncode == 0, second.stderr
    assert "wkr-1: upgrade mode set to full-upgrade" in second.stdout
    # the app's implicit default is written explicitly, so the check sees it
    assert "mgr-1: upgrade mode set to upgrade" in second.stdout
    third = _run(dash, _cfg(upgrade_mode="full-upgrade",
                            systems=[{"name": "wkr-1", "hostname": "10.0.0.21", "port": 22},
                                     {"name": "mgr-1", "hostname": "10.0.0.11", "port": 22, "upgrade_mode": "upgrade"}]))
    assert "wkr-1: upgrade mode full-upgrade unchanged" in third.stdout
    assert "mgr-1: upgrade mode upgrade unchanged" in third.stdout



def test_upgrade_mode_reaches_systems_outside_this_run_and_reports_gaps(dash):
    assert _run(dash, _cfg()).returncode == 0
    # added by hand in the dashboard, never in a run
    dash.systems.append({"id": 3, "name": "hand-1", "hostname": "10.0.0.31", "port": 22})
    dash.systems.append({"id": 4, "name": "keep-1", "hostname": "10.0.0.32", "port": 22})
    dash.systems.append({"id": 5, "name": "arch-1", "hostname": "10.0.0.33", "port": 22, "pkgManager": "pacman"})
    _detected(dash)
    dash.systems[4]["pkgManager"] = "pacman"
    out = _run(dash, _cfg(upgrade_mode="full-upgrade", upgrade_mode_overrides={"keep-1": "upgrade"},
                          systems=[{"name": "wkr-1", "hostname": "10.0.0.21", "port": 22}]))
    assert out.returncode == 0, out.stderr
    assert "wkr-1: upgrade mode set to full-upgrade" in out.stdout
    assert "mgr-1: upgrade mode set to full-upgrade" in out.stdout
    assert "hand-1: upgrade mode set to full-upgrade" in out.stdout
    assert "keep-1: upgrade mode set to upgrade" in out.stdout
    assert "arch-1: upgrade mode n/a (pacman has none)" in out.stdout
    assert "upgrade mode check: every apt/dnf system has a set mode" in out.stdout
    modes = {s["name"]: s.get("pkgManagerConfigs") for s in dash.systems}
    assert modes["keep-1"] == {"apt": {"defaultUpgradeMode": "upgrade"}}
    again = _run(dash, _cfg(upgrade_mode="full-upgrade", upgrade_mode_overrides={"keep-1": "upgrade"}))
    assert "set to" not in again.stdout and "keep-1: upgrade mode upgrade unchanged" in again.stdout


def test_upgrade_mode_scope_run_and_the_gap_report(dash):
    assert _run(dash, _cfg()).returncode == 0
    dash.systems.append({"id": 3, "name": "hand-1", "hostname": "10.0.0.31", "port": 22})
    _detected(dash)
    out = _run(dash, _cfg(upgrade_mode="full-upgrade", upgrade_mode_scope="run"))
    assert out.returncode == 0, out.stderr
    assert "hand-1" not in out.stdout.split("upgrade mode check:")[0]
    assert "upgrade mode check: 1 apt/dnf system(s) without a set mode: hand-1" in out.stdout


def test_upgrade_mode_matches_a_run_system_by_name_when_the_address_differs(dash):
    assert _run(dash, _cfg()).returncode == 0
    _detected(dash)
    # the run reaches wkr-1 through an alias, the dashboard dials an address
    out = _run(dash, _cfg(upgrade_mode="full-upgrade", upgrade_mode_scope="run",
                          systems=[{"name": "wkr-1", "hostname": "wkr-1", "port": 1713, "upgrade_mode": "upgrade"}]))
    assert out.returncode == 0, out.stderr
    assert "wkr-1: upgrade mode set to upgrade" in out.stdout

SCHEDULES = [
    {"name": "Default refresh", "type": "refresh", "cron": "0 */6 * * *", "cache_hours": 6},
    {"name": "Nightly workers", "type": "update", "cron": "0 2 * * *", "systems": ["wkr-1", "gone-host"]},
    {"name": "Reboot mgr-1", "type": "reboot", "cron": "0 4 * * 2", "systems": ["mgr-1"]},
    {"name": "Never matches", "type": "reboot", "cron": "0 5 * * 2", "systems": ["gone-host"]},
    {"name": "Daily digest", "type": "notification_digest", "cron": "0 7 * * *", "notifications": ["Digest mail"]},
]
NOTIFS = [{"name": "Digest mail", "type": "email", "notify_on": ["updates"],
           "config": {"smtpHost": "smtp.example.test", "smtpPassword": KEY, "emailTo": "ops@example.test"}}]


def test_schedules_and_notifications_converge_by_name_and_never_delete(dash):
    dash.schedules.append({"id": 1, "name": "Default refresh", "type": "refresh", "enabled": True, "systemIds": None,
                           "config": {"cron": "*/15 * * * *", "cacheDurationHours": 12}})
    dash.schedules.append({"id": 2, "name": "Made by hand", "type": "update", "enabled": False, "systemIds": [9],
                           "config": {"cron": "0 1 * * *"}})
    first = _run(dash, _cfg(schedules=SCHEDULES, notifications=NOTIFS))
    assert first.returncode == 0, first.stderr
    out = first.stdout
    assert "notification Digest mail: created (id 1)" in out
    assert 'schedule Default refresh: updated (id 1, refresh "0 */6 * * *")' in out
    assert "schedule Nightly workers: not in the dashboard, left out: gone-host" in out
    assert "schedule Nightly workers: created" in out
    assert "schedule Never matches: skipped" in out
    assert "schedule Made by hand: not declared here, left as is (disabled)" in out
    by = {x["name"]: x for x in dash.schedules}
    assert by["Default refresh"]["config"] == {"cron": "0 */6 * * *", "cacheDurationHours": 6}
    assert by["Nightly workers"]["systemIds"] == [1]
    assert by["Reboot mgr-1"]["systemIds"] == [2] and by["Reboot mgr-1"]["config"]["onlyIfRequired"] is True
    assert by["Daily digest"]["config"]["notificationIds"] == [1]
    assert "Never matches" not in by and len(dash.schedules) == 5
    assert KEY not in out + first.stderr
    second = _run(dash, _cfg(schedules=SCHEDULES, notifications=NOTIFS))
    assert second.returncode == 0, second.stderr
    assert "created" not in second.stdout and "updated" not in second.stdout
    assert "schedule Nightly workers: unchanged" in second.stdout
    assert "notification Digest mail: synced (id 1)" in second.stdout
    assert len(dash.notifications) == 1 and not any(m == "DELETE" for m, _ in dash.calls)


def _chain(name, systems, **kw):
    return {"name": name, "type": "update", "cron": "50 2 * * *", "systems": systems, **kw}


def test_an_update_schedule_sets_priorities_in_its_order(dash):
    """The app upgrades equal priorities (default 1) in PARALLEL, whatever the
    order of the schedule's systems: the declared chain has to become priorities."""
    systems = [{"name": f"mgr-{i}", "hostname": f"10.0.0.1{i}", "port": 22} for i in (1, 2, 3)]
    systems.append({"name": "wkr-1", "hostname": "10.0.0.21", "port": 22})
    cfg = _cfg(systems=systems, schedules=[_chain("Managers", ["mgr-3", "mgr-1", "mgr-2"]), _chain("Worker", ["wkr-1"])])
    first = _run(dash, cfg)
    assert first.returncode == 0, first.stderr
    prio = {s["name"]: s.get("updatePriority", 1) for s in dash.systems}
    assert prio == {"mgr-3": 1, "mgr-1": 2, "mgr-2": 3, "wkr-1": 1}
    assert "mgr-1: upgrade priority 1 -> 2 (schedule Managers)" in first.stdout
    # drift made in the dashboard is converged back; an unchanged run writes nothing
    dash.systems[0]["updatePriority"] = 1
    dash.calls.clear()
    assert "mgr-1: upgrade priority 1 -> 2" in _run(dash, cfg).stdout
    dash.calls.clear()
    assert "upgrade priority" not in _run(dash, cfg).stdout
    assert not any(p.endswith("/update-priority") for _, p in dash.calls)


def test_priorities_ignore_parallel_and_disabled_schedules(dash):
    cfg = _cfg(schedules=[_chain("Guests", ["wkr-1", "mgr-1"], parallel=True),
                          _chain("Off", ["wkr-1", "mgr-1"], enabled=False)])
    assert _run(dash, cfg).returncode == 0
    assert all(s.get("updatePriority", 1) == 1 for s in dash.systems)


def test_two_chains_that_disagree_on_a_system_fail_before_any_write(dash):
    cfg = _cfg(schedules=[_chain("A", ["wkr-1", "mgr-1"]), _chain("B", ["mgr-1", "wkr-1"])])
    out = _run(dash, cfg)
    assert out.returncode != 0 and "contradict" in out.stderr
    assert not dash.schedules


def test_a_chain_split_over_dashboard_groups_fails(dash):
    """Priorities only order systems within one dashboard group."""
    assert _run(dash, _cfg()).returncode == 0
    dash.systems[0]["dashboardGroupId"] = 7
    out = _run(dash, _cfg(schedules=[_chain("A", ["wkr-1", "mgr-1"])]))
    assert out.returncode != 0 and "dashboard group" in out.stderr


def test_a_digest_naming_an_unknown_channel_fails(dash):
    out = _run(dash, _cfg(schedules=[{"name": "d", "type": "notification_digest", "cron": "0 7 * * *",
                                      "notifications": ["nope"]}]))
    assert out.returncode != 0 and "no notification channel named nope" in out.stderr


def test_upgrade_mode_skips_a_package_manager_without_one(dash):
    assert _run(dash, _cfg()).returncode == 0
    dash.systems[0]["pkgManager"] = "pacman"
    out = _run(dash, _cfg(upgrade_mode="full-upgrade"))
    assert out.returncode == 0, out.stderr
    assert "wkr-1: upgrade mode n/a (pacman has none)" in out.stdout
    assert not any(p.endswith("/upgrade-mode") for _, p in dash.calls)


DASH_SCRIPTS = json.loads((SCRIPT.parent / "dashboard-scripts.json").read_text())["scripts"]


def test_wrapper_scripts_and_settings_converge_by_name_and_value(dash):
    first = _run(dash, _cfg(scripts=DASH_SCRIPTS, settings={"cmd_timeout_seconds": 600}))
    assert first.returncode == 0, first.stderr
    assert "settings: set cmd_timeout_seconds" in first.stdout
    assert dash.settings == {"cmd_timeout_seconds": "600", "cache_duration_hours": "12"}
    for s in DASH_SCRIPTS:
        assert f"script {s['name']}: created" in first.stdout
    custom = [s for s in dash.scripts if not s["readonly"]]
    assert sorted(s["pkgManager"] for s in custom) == ["apt", "flatpak", "pacman", "snap"]
    assert all(s["isDefault"] and s["operation"] == "upgrade_selected" for s in custom)

    second = _run(dash, _cfg(scripts=DASH_SCRIPTS, settings={"cmd_timeout_seconds": 600}))
    assert second.returncode == 0, second.stderr
    assert "settings: unchanged" in second.stdout
    assert "created" not in second.stdout and "updated" not in second.stdout

    # someone edits one by hand: the next run puts it back, keeping its id
    apt = next(s for s in dash.scripts if s.get("pkgManager") == "apt" and not s["readonly"])
    apt["steps"] = [{"label": "x", "command": "sudo apt-get install -y {{packages}}"}]
    third = _run(dash, _cfg(scripts=DASH_SCRIPTS))
    assert f"script {apt['name']}: updated ({apt['id']})" in third.stdout
    assert apt["steps"][0]["command"] == DASH_SCRIPTS[0]["steps"][0]["command"]
    assert len([s for s in dash.scripts if not s["readonly"]]) == 4
    assert not any(m == "DELETE" for m, _ in dash.calls)


def test_a_setting_above_the_dashboards_maximum_is_clamped_once_not_rewritten_every_run(dash):
    # a dashboard deployed without LUDASH_MAX_CMD_TIMEOUT caps the timeout at 600
    dash.rules["cmd_timeout_seconds"]["max"] = 600
    want = {"cmd_timeout_seconds": 1800, "ssh_timeout_seconds": 60}
    first = _run(dash, _cfg(settings=want))
    assert first.returncode == 0, first.stderr
    assert "cmd_timeout_seconds 1800 is above the dashboard's maximum 600, using 600" in first.stdout
    assert dash.settings["cmd_timeout_seconds"] == "600" and dash.settings["ssh_timeout_seconds"] == "60"
    second = _run(dash, _cfg(settings=want))
    assert "settings: unchanged" in second.stdout
    # with the ceiling raised (redeploy), the next run converges to 1800
    dash.rules["cmd_timeout_seconds"]["max"] = 1800
    third = _run(dash, _cfg(settings=want))
    assert "settings: set cmd_timeout_seconds" in third.stdout and dash.settings["cmd_timeout_seconds"] == "1800"


def test_the_default_settings_are_the_long_upgrade_timeouts():
    text = (SCRIPT.parent.parent.parent / "tasks" / "register_systems.yml").read_text()
    assert "default({'cmd_timeout_seconds': 1800, 'ssh_timeout_seconds': 60}, true)" in text


TALK = {"URL": "https://cloud.example.test/", "ROOM_TOKEN": "abc123xy", "USER": "agent",
        "APP_PASSWORD": "talk-app-pw-secret", "MENTION": "ops.lead"}


def test_talk_adds_one_immediate_webhook_channel_that_posts_to_the_room(dash):
    first = _run(dash, _cfg(talk=TALK, notifications=NOTIFS))
    assert first.returncode == 0, first.stderr
    assert "notification SK Patching (immediate): created" in first.stdout
    ch = next(n for n in dash.notifications if n["name"] == "SK Patching (immediate)")
    assert ch["type"] == "webhook" and ch["notifyOn"] == ["unreachable"] and ch["systemIds"] is None
    c = ch["config"]
    assert c["url"] == "https://cloud.example.test/ocs/v2.php/apps/spreed/api/v1/chat/abc123xy"
    assert c["method"] == "POST" and c["auth"] == {"mode": "basic", "username": "agent", "password": "talk-app-pw-secret"}
    assert {"name": "OCS-APIRequest", "value": "true", "sensitive": False} in c["headers"]
    field = c["body"]["fields"][0]
    assert c["body"]["mode"] == "form" and field["name"] == "message"
    assert field["value"].startswith("{{event.decoratedTitle}}") and field["value"].endswith('@"ops.lead"')
    assert "talk-app-pw-secret" not in first.stdout + first.stderr
    second = _run(dash, _cfg(talk=TALK, notifications=NOTIFS))
    assert "notification SK Patching (immediate): synced" in second.stdout
    assert len(dash.notifications) == 2


def test_a_declared_notification_of_the_same_name_wins_over_talk(dash):
    mine = [{"name": "SK Patching (immediate)", "type": "email", "notify_on": ["unreachable"], "config": {"x": 1}}]
    out = _run(dash, _cfg(talk=TALK, notifications=mine))
    assert out.returncode == 0, out.stderr
    assert [n["type"] for n in dash.notifications] == ["email"]


@pytest.mark.parametrize("bad, msg", [({"USER": ""}, "USER is required"),
                                      ({"URL": "http://cloud.example.test"}, "URL must be https"),
                                      ({"ROOM_TOKEN": "../x"}, "not a Talk room token")])
def test_talk_refuses_an_incomplete_or_unsafe_config(dash, bad, msg):
    out = _run(dash, _cfg(talk={**TALK, **bad}))
    assert out.returncode != 0 and msg in out.stderr

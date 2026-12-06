"""Tests for scripts/pqc-tls-check.sh, the TLS key-exchange self-report.

The script asks OpenSSL (3.5 or newer) which TLS 1.3 group each endpoint
negotiates and fails unless it is a post-quantum hybrid. A fake `openssl` on
$OPENSSL stands in for real handshakes, so these tests need no network.

Run with: python -m pytest -q scripts/tests/test_pqc_tls_check.py
"""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "pqc-tls-check.sh"


def _fake_openssl(tmp_path: Path, version: str, groups: dict[str, str]) -> Path:
    """An `openssl` that reports `version` and, per host, a negotiated group.

    A host mapped to "" prints no group line (handshake failed).
    """
    cases = "\n".join(
        f'    *"-connect {host}:"*) {"echo \"Negotiated TLS1.3 group: " + g + "\"" if g else "exit 1"} ;;'
        for host, g in groups.items()
    )
    body = f"""#!/usr/bin/env bash
if [ "$1" = version ]; then echo "{version}"; exit 0; fi
args="$*"
case "$args" in
{cases}
    *) exit 1 ;;
esac
"""
    p = tmp_path / "openssl"
    p.write_text(body)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return p


def _run(tmp_path, version, groups, *args):
    env = dict(os.environ, OPENSSL=str(_fake_openssl(tmp_path, version, groups)))
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=30)


def test_hybrid_endpoint_passes(tmp_path):
    r = _run(tmp_path, "OpenSSL 3.5.4 30 Sep 2026", {"a.example.org": "X25519MLKEM768"}, "a.example.org")
    assert r.returncode == 0, r.stderr
    assert "a.example.org:443  X25519MLKEM768  hybrid-pq" in r.stdout


def test_any_mlkem_hybrid_counts(tmp_path):
    r = _run(tmp_path, "OpenSSL 3.5.0 8 Apr 2025", {"a.example.org": "SecP256r1MLKEM768"}, "a.example.org:8443")
    assert r.returncode == 0, r.stderr
    assert "a.example.org:8443  SecP256r1MLKEM768  hybrid-pq" in r.stdout


def test_classical_endpoint_fails_and_others_still_report(tmp_path):
    groups = {"old.example.org": "X25519", "new.example.org": "X25519MLKEM768"}
    r = _run(tmp_path, "OpenSSL 3.5.4 30 Sep 2026", groups, "old.example.org", "new.example.org")
    assert r.returncode == 1
    assert "old.example.org:443  X25519  classical" in r.stdout
    assert "new.example.org:443  X25519MLKEM768  hybrid-pq" in r.stdout


def test_failed_handshake_is_reported_not_skipped(tmp_path):
    r = _run(tmp_path, "OpenSSL 3.5.4 30 Sep 2026", {"down.example.org": ""}, "down.example.org")
    assert r.returncode == 1
    assert "down.example.org:443  -  no-handshake" in r.stdout


def test_openssl_older_than_3_5_is_refused(tmp_path):
    # OpenSSL 3.0 cannot offer ML-KEM, so every endpoint would look classical.
    r = _run(tmp_path, "OpenSSL 3.0.13 30 Jan 2024", {"a.example.org": "X25519"}, "a.example.org")
    assert r.returncode == 2
    assert "3.5" in r.stderr


def test_no_hosts_is_a_usage_error(tmp_path):
    r = _run(tmp_path, "OpenSSL 3.5.4 30 Sep 2026", {})
    assert r.returncode == 2
    assert "usage" in r.stderr.lower()


def test_sni_override(tmp_path):
    # host:port=sni probes an origin by address while presenting the public name.
    r = _run(tmp_path, "OpenSSL 3.5.4 30 Sep 2026", {"192.0.2.10": "X25519MLKEM768"}, "192.0.2.10:443=www.example.org")
    assert r.returncode == 0, r.stderr
    assert "192.0.2.10:443 (sni www.example.org)  X25519MLKEM768  hybrid-pq" in r.stdout

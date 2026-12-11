"""Every version the v1 service catalog names is one its role actually deploys.

The catalog's "Version" column is hand-written, and by 2026-12-03 thirteen rows
had drifted from the role defaults (Nextcloud 31 while the role deployed 35,
MariaDB 10.11 against 12.3, Postgres 17 against 18, CrowdSec 1.6.11 against
1.8.2, and so on). This test reads each row's backticked versions and requires
each one to appear in that role's own templates, playbooks or vars (not its
docs), so a version bump that forgets the catalog fails here.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "docs" / "v1-service-catalog.md"
ANSIBLE = ROOT / "v1" / "ansible"
ROW = re.compile(r"^\| \[([^\]]+)\]\([^)]*\) \| (\w+) \|")
# A version a role deploys through a shared task file: the file that pins it counts as
# that role's own (sksec's Traefik bouncer plugin is vendored and pinned in a shared task
# that skfence and skfenceha run).
SHARED = {"sksec": [ANSIBLE / "shared" / "tasks" / "traefik_crowdsec_plugin.yml"]}


def rows():
    out = []
    for line in CATALOG.read_text().splitlines():
        m = ROW.match(line)
        if m:
            cols = [c.strip() for c in line.strip().strip("|").split("|")]
            out.append((m.group(1), m.group(2), cols[3]))
    return out


def role_text(name, tier):
    role = ANSIBLE / tier / name
    if not role.is_dir():
        found = [p for p in ANSIBLE.glob(f"*/{name}") if p.is_dir()]
        role = found[0] if found else None
    assert role is not None, f"catalog names {name}, but there is no v1/ansible/*/{name}"
    files = [p for p in sorted(role.rglob("*")) if p.is_file() and p.suffix in (".j2", ".yml", ".yaml")]
    return "\n".join(p.read_text(errors="replace") for p in files + SHARED.get(name, []))


def test_shared_version_files_exist():
    for name, paths in SHARED.items():
        for p in paths:
            assert p.is_file(), f"{name}: shared version file {p} is gone; update SHARED"


def test_catalog_has_rows():
    assert len(rows()) >= 40


@pytest.mark.parametrize("name,tier,version_col", rows(), ids=[r[0] for r in rows()])
def test_catalog_versions_are_deployed(name, tier, version_col):
    text = role_text(name, tier)
    for ver in re.findall(r"`v?([0-9][0-9A-Za-z.+-]*)`", version_col):
        assert re.search(r"(?<![0-9.])v?" + re.escape(ver) + r"(?![0-9])", text), (
            f"docs/v1-service-catalog.md says {name} runs {ver}, but no template, playbook "
            f"or vars file of the role names it. Update the catalog row to the role's default.")

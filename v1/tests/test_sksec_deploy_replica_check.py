"""sksec deploy script: the health check must accept any converged replica
count (one estate runs the bouncer at 2/2 "max 1 per node") and a failing log dump
must not abort the script under `set -e`. v2.26.38 on one estate exited 1 after a
fully converged deploy because the check compared against a literal "1/1".
"""
import re
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "ansible/core/sksec/src/sksec/deploy.j2"


def _helper() -> str:
    m = re.search(r"^replicas_converged\(\) \{\n.*?^\}\n", DEPLOY.read_text(), re.M | re.S)
    assert m, "replicas_converged helper missing from deploy.j2"
    return m.group(0)


@pytest.mark.parametrize(
    "value, ok",
    [
        ("1/1", True),
        ("2/2", True),
        ("2/2 (max 1 per node)", True),
        ("3/3 (max 1 per node)", True),
        ("1/2 (max 1 per node)", False),
        ("0/1", False),
        ("0/0", False),
        ("", False),
        ("garbage", False),
    ],
)
def test_replicas_converged(value, ok):
    rc = subprocess.run(
        ["bash", "-c", _helper() + 'replicas_converged "$1"', "_", value]
    ).returncode
    assert (rc == 0) is ok


def test_no_literal_one_of_one_check():
    assert '== "1/1"' not in DEPLOY.read_text()


def test_log_dumps_cannot_fail_the_script():
    for line in DEPLOY.read_text().splitlines():
        if "docker service logs" in line and not line.lstrip().startswith("echo"):
            assert line.rstrip().endswith("|| true"), line


ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"


def test_no_deploy_template_lets_a_log_dump_fail_the_script():
    bad = []
    for f in ANSIBLE.rglob("deploy.j2"):
        for i, line in enumerate(f.read_text().splitlines(), 1):
            s = line.strip()
            if s.startswith("docker service logs") and "||" not in s:
                bad.append(f"{f.relative_to(ANSIBLE)}:{i}")
    assert not bad, bad


def test_skorch_postgres_check_is_exact_name():
    s = (ANSIBLE / "optional/skorch/src/skorch/deploy.j2").read_text()
    line = next(l for l in s.splitlines() if "POSTGRES_REPLICAS=$(" in l)
    assert "awk" in line and '$1==n' in line

"""sksec refuses a CROWDSEC_IMAGE override older than CrowdSec 1.7.8.

1.7.8 fixes CVE-2026-44981 (LAPI: unbounded gzip decompression, DoS) and
CVE-2026-44982 (AppSec silently drops chunked and HTTP/2 request bodies). A
production instance still pinned v1.6.11 through its vault on 2026-12-10, so the
framework default alone did not protect it. The guard runs through REAL Ansible:
it needs the `version` test and `regex_findall`, which plain Jinja lacks.
"""
import json
import pathlib
import shutil
import subprocess

import pytest
import yaml

APP = pathlib.Path(__file__).resolve().parents[1] / "ansible/core/sksec"
ENVS = ("dev", "staging", "prod")
needs_ansible = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="needs ansible-playbook")


def guard(env):
    """The guard and the set_fact tasks that feed it, in playbook order."""
    hits = []
    for play in yaml.safe_load((APP / f"deploy_sksec-{env}.yml").read_text()):
        for sec in ("pre_tasks", "tasks"):
            hits += [t for t in (play.get(sec) or []) if "_sksec_cs_" in json.dumps(t)]
    assert [("assert" in t) for t in hits] == [False, False, True], env
    assert "CROWDSEC_ALLOW_VULNERABLE_IMAGE" in json.dumps(hits[-1]), env
    return hits


def test_guard_is_identical_in_every_env():
    assert guard("dev") == guard("staging") == guard("prod")


CASES = [
    ({}, True),
    ({"CROWDSEC_IMAGE": ""}, True),
    ({"CROWDSEC_IMAGE": "crowdsecurity/crowdsec:v1.6.11@sha256:" + "0" * 64}, False),
    ({"CROWDSEC_IMAGE": "crowdsecurity/crowdsec:v1.6.11"}, False),
    ({"CROWDSEC_IMAGE": "crowdsecurity/crowdsec:v1.7.7"}, False),
    ({"CROWDSEC_IMAGE": "registry.example.test:5000/crowdsecurity/crowdsec:1.6.8"}, False),
    ({"CROWDSEC_IMAGE": "ghcr.io/smilintux/skpatched:crowdsecurity.crowdsec-v1.6.11-skp5af2c0038ff4@sha256:" + "0" * 64}, False),
    ({"CROWDSEC_IMAGE": "crowdsecurity/crowdsec:v1.7.8"}, True),
    ({"CROWDSEC_IMAGE": "crowdsecurity/crowdsec:v1.8.3@sha256:" + "0" * 64}, True),
    ({"CROWDSEC_IMAGE": "crowdsecurity/crowdsec:v1.10.0"}, True),
    ({"CROWDSEC_IMAGE": "registry.example.test:5000/crowdsecurity/crowdsec:v1.8.3"}, True),
    ({"CROWDSEC_IMAGE": "ghcr.io/smilintux/skpatched:crowdsecurity.crowdsec-v1.8.2-skp5af2c0038ff4@sha256:" + "0" * 64}, True),
    ({"CROWDSEC_IMAGE": "crowdsecurity/crowdsec@sha256:" + "0" * 64}, True),
    ({"CROWDSEC_IMAGE": "crowdsecurity/crowdsec:latest"}, True),
    ({"CROWDSEC_IMAGE": "crowdsecurity/crowdsec:v1.6.11", "CROWDSEC_ALLOW_VULNERABLE_IMAGE": True}, True),
    ({"CROWDSEC_IMAGE": "crowdsecurity/crowdsec:v1.6.11", "CROWDSEC_ALLOW_VULNERABLE_IMAGE": "maybe"}, False),
    ({"CROWDSEC_IMAGE": "crowdsecurity/crowdsec:v1.8.3", "CROWDSEC_ALLOW_VULNERABLE_IMAGE": "maybe"}, False),
]


@needs_ansible
def test_guard_through_ansible(tmp_path):
    """One play per case, all in one ansible-playbook run (fast enough per PR)."""
    *facts, task = guard("prod")
    plays = []
    for i, (sksec, _) in enumerate(CASES):
        t = dict(task, ignore_errors=True, register=f"r{i}")
        plays.append({"hosts": "localhost", "gather_facts": False, "connection": "local",
                      "vars": {"sksec": sksec}, "tasks": [
                          *facts, t, {"copy": {"content": f"{{{{ r{i}.failed | default(false) }}}}\n",
                                       "dest": str(tmp_path / f"case{i}")}}]})
    pb = tmp_path / "guard.yml"
    pb.write_text(yaml.safe_dump(plays, sort_keys=False))
    proc = subprocess.run(["ansible-playbook", "-i", "localhost,", str(pb)],
                          capture_output=True, text=True,
                          env={"PATH": "/usr/bin:/bin:" + str(pathlib.Path(shutil.which("ansible-playbook")).parent),
                               "ANSIBLE_LOCALHOST_WARNING": "false", "ANSIBLE_NOCOLOR": "1",
                               "HOME": str(tmp_path)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    got = [(tmp_path / f"case{i}").read_text().strip() == "False" for i in range(len(CASES))]
    assert got == [ok for _, ok in CASES], list(zip([c for c, _ in CASES], got))
    assert "CVE-2026-44981" in proc.stdout


def test_default_image_is_not_below_the_floor():
    text = (APP / "src/config/sksec/sksec.yml.j2").read_text()
    default = text.split("sksec.CROWDSEC_IMAGE | default('", 1)[1].split("'", 1)[0]
    ver = default.split(":v", 1)[1].split("@", 1)[0]
    assert tuple(int(x) for x in ver.split(".")) >= (1, 7, 8), default
    assert "@sha256:" in default

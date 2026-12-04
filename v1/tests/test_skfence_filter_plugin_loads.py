"""The skfence deploy finds its own filter plugin, with no help from the
environment (rule 8 safety).

The SSO gate validation tasks call skfence_cidr_overlaps and
skfence_cidr_invalid from v1/ansible/core/skfence/filter_plugins/. Ansible
loads a filter_plugins/ dir that sits next to the playbook; if it did not,
every skfence deploy, legacy instances included, would fail at those tasks.
The play tests set ANSIBLE_FILTER_PLUGINS, so they do not prove it.

This test runs deploy_skfence-<env>.yml through the render gate
(render_playbooks.py: a copy of the whole v1/ansible tree, the playbook
rewritten in place beside the original so playbook_dir and the adjacent
filter_plugins/ are the deploy's own, every assert kept, nothing that
touches a host), with ANSIBLE_FILTER_PLUGINS removed from the environment:

* legacy vault (TRUSTED_PROXIES and a dashboard hash, no new knob): passes;
* a new knob whose check needs the plugin (a client range covering the
  tunnel network): fails with the plugin's own message, so the filter really
  ran rather than being skipped.
"""
import shutil
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "render"))
import render_playbooks as rp  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="needs ansible-playbook")


@pytest.fixture(scope="module")
def work(tmp_path_factory):
    work = tmp_path_factory.mktemp("render")
    shutil.copytree(rp.ANSIBLE, work / "ansible")
    for task_file in (work / "ansible").glob("**/tasks/*.yml"):
        if task_file.name != "select_vault_file.yml":
            rp.rewrite_task_file(task_file)
    return work


def _run(work, tmp_path, monkeypatch, env, skfence, name):
    monkeypatch.delenv("ANSIBLE_FILTER_PLUGINS", raising=False)
    vars_dir = tmp_path / "vars"
    vars_dir.mkdir()
    (vars_dir / "skfence.example.yml").write_text(yaml.safe_dump({"skfence": skfence}))
    monkeypatch.setattr(rp, "VARS", vars_dir)
    pb = work / "ansible/core/skfence" / f"deploy_skfence-{env}.yml"
    assert (pb.parent / "filter_plugins/skfence_net.py").is_file()
    res = rp.run_one(work, "core", "skfence", env, pb, name)
    log = (work / f"skfence-{env}-{name}" / "ansible.log").read_text()
    return res, log


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_legacy_deploy_passes_the_gate_checks_without_ansible_filter_plugins(work, tmp_path, monkeypatch, env):
    res, log = _run(work, tmp_path, monkeypatch, env, {
        "TRUSTED_PROXIES": ["172.16.196.0/24"],
        "DASHBOARD_AUTH_HASH": "admin:fake-hash-not-real",
    }, "legacy")
    assert res["status"] == "PASS", (res["findings"], log[-3000:])
    assert "Refuse client address ranges that cover the proxy or tunnel network" in log
    assert "No filter named" not in log


def test_the_plugin_really_runs_from_beside_the_playbook(work, tmp_path, monkeypatch):
    res, log = _run(work, tmp_path, monkeypatch, "prod", {
        "TRUSTED_PROXIES": ["172.16.196.0/24"],
        "PRIVATE_CLIENT_CIDRS": ["172.16.0.0/12"],
    }, "overlap")
    assert res["status"] == "FAIL"
    assert "172.16.0.0/12 overlaps 172.16.196.0/24" in log, log[-3000:]
    assert "No filter named" not in log

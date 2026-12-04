"""skapp through REAL Ansible (the render gate's machinery): the canned validator answer must
follow the vault, so a private app renders its ClientIP rule and allow-list middleware."""
import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "render"))
import render_playbooks as rp  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="needs ansible-core")


@pytest.fixture(scope="module")
def work(tmp_path_factory):
    work = tmp_path_factory.mktemp("skapp-gate")
    shutil.copytree(rp.ANSIBLE, work / "ansible")
    for task_file in (work / "ansible").glob("**/tasks/*.yml"):
        if task_file.name != "select_vault_file.yml":
            rp.rewrite_task_file(task_file)
    return work


def render(work, pass_name):
    pb = work / "ansible" / "optional" / "skapp" / "deploy_skapp-prod.yml"
    res = rp.run_one(work, "optional", "skapp", "prod", pb, pass_name)
    assert res["status"] == "PASS", (res["findings"], (work / f"skapp-prod-{pass_name}" / "ansible.log").read_text()[-3000:])
    return work / f"skapp-prod-{pass_name}" / "out"


def test_the_set_pass_renders_a_private_host_route_with_the_client_rule_and_allow_list(work):
    out = render(work, "set")
    doc = yaml.safe_load((out / "var/data/config/skfence-prod/dynamic/skapp-hostapp.yml").read_text())
    router = doc["http"]["routers"]["skapp-hostapp"]
    assert router["rule"] == "Host(`hostapp.example.test`) && (ClientIP(`198.51.100.0/24`))"
    assert router["middlewares"] == ["private-allowlist@file", "default@file"]
    assert doc["http"]["services"]["skapp-hostapp"]["loadBalancer"]["servers"] == [{"url": "http://192.0.2.1:8080"}]


def test_the_base_pass_renders_an_sso_container_without_a_client_rule(work):
    out = render(work, "base")
    text = (out / "var/data/config/skapp-prod/hello/skapp-hello.yml").read_text()
    doc = yaml.safe_load(text)
    labels = doc["services"]["app"]["deploy"]["labels"]
    assert "traefik.http.routers.skapp-hello.rule=Host(`hello.render.example.test`)" in labels
    assert "traefik.http.routers.skapp-hello.middlewares=default@file,authentik@file" in labels
    assert "ClientIP" not in text and "test-token-not-real" not in text

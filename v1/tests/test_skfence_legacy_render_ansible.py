"""Rule 8 again, through real Ansible: with no SSO gate knob set, the current
skfence templates render byte-identical to the frozen pre-change copies in
v1/tests/fixtures/skfence-legacy/ when Ansible's own Templar renders them
(Ansible filters, its trim_blocks and newline handling), not only plain
jinja2 as in test_skfence_legacy_render.py.

One ansible-playbook task renders every template from both trees for a few
variable sets through the template lookup and writes the results to disk.

The one intended change since the frozen copy (v2.26.40: no dashboard hash
means a LAN-only dashboard, not an open one) is applied to the frozen render
by skfence_legacy_support.intended_render before comparing, exactly as in
test_skfence_legacy_render.py; the frozen templates are not edited.
"""
import json
import os
import pathlib
import shutil
import subprocess

import pytest
import yaml

from skfence_legacy_support import ERROR_PAGES_SRC_TAG, intended_render

V1 = pathlib.Path(__file__).resolve().parents[1]
CFG = V1 / "ansible/core/skfence/src/config/skfence"
LEGACY = V1 / "tests/fixtures/skfence-legacy"
TEMPLATES = ["dynamic-middlewares.yml.j2", "routers.yml.j2", "traefik.yml.j2", "skfence.yml.j2"]
CASES = {
    "unset": {},
    "existing-set": {"ACME_ENABLED": True, "CLOUDFLARE_EMAIL": "acme@example.test",
                     "DASHBOARD_AUTH_HASH": "admin:fake-hash-not-real", "CROWDSEC_ENABLED": True,
                     "TRUSTED_PROXIES": ["198.51.100.0/24"], "DASHBOARD_HOST": "traefik.example.test",
                     "RESPONDING_TIMEOUTS": {"readTimeout": "600s"},
                     "FORWARDING_TIMEOUTS": {"responseHeaderTimeout": "600s"}},
    "new-at-default": {"SSO_MIDDLEWARE_ENABLED": False, "SHARED_CHAINS_ENABLED": False,
                       "DASHBOARD_AUTH_MODE": "legacy", "DASHBOARD_CLIENT_CIDRS": [],
                       "PRIVATE_CLIENT_CIDRS": [], "DROP_FORWARDED_HEADERS": [],
                       "EXTRA_NETWORKS": [], "SECURITY_HEADERS": None},
}

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="needs ansible-playbook")


def test_ansible_render_of_unset_knobs_matches_the_frozen_templates(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    # One task: every render goes through the template lookup with its own
    # template_vars, collected into one JSON file (a task per file is slow).
    keys = {}
    for case in CASES:
        for env in ("dev", "prod"):
            for name in TEMPLATES:
                for tree, base in (("old", LEGACY), ("new", CFG)):
                    keys[f"{case}.{env}.{tree}.{name}"] = (
                        "lookup('template', '%s', template_vars={'env': '%s', 'skfence': _cases['%s']})"
                        % (base / name, env, case))
    # Control: a set knob must change the render, so template_vars really apply.
    keys["control"] = ("lookup('template', '%s', template_vars={'env': 'prod', "
                       "'skfence': {'SSO_MIDDLEWARE_ENABLED': true}})" % (CFG / TEMPLATES[0]))
    expr = "{" + ", ".join(f"'{k}': {v}" for k, v in keys.items()) + "}"
    tasks = [{"name": "render old and new", "vars": {"_cases": CASES},
              "copy": {"dest": str(out / "renders.json"), "content": "{{ %s | to_json }}" % expr}}]
    pb = tmp_path / "pb.yml"
    pb.write_text(yaml.safe_dump([{
        "hosts": "localhost", "gather_facts": False, "connection": "local",
        "vars": {"app": "skfence", "domain": "example.test", "cluster_name": "demo",
                 "NODE_HOSTNAME": "web-01", "skfence_build_node": {"stdout": "abc123nodeid"},
                 "error_pages_src_tag": ERROR_PAGES_SRC_TAG,
                 "traefik_crowdsec_plugin_bundle": "crowdsec-bouncer-traefik-plugin-v0.0.0"},
        "tasks": tasks}]))
    env = {**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_RETRY_FILES_ENABLED": "False",
           "ANSIBLE_LOCALHOST_WARNING": "False", "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False"}
    proc = subprocess.run(["ansible-playbook", "-i", "localhost,", str(pb)], env=env,
                          capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]
    renders = json.loads((out / "renders.json").read_text())
    compared = 0
    for key, old in renders.items():
        if ".old." not in key:  # the new ones and the control
            continue
        case, _env, _tree, name = key.split(".", 3)
        assert renders[key.replace(".old.", ".new.")] == intended_render(name, old, CASES[case]), key
        assert old.strip(), key
        compared += 1
    assert compared == len(CASES) * 2 * len(TEMPLATES)
    assert "authentik:" in renders["control"]
    assert "authentik:" not in renders[f"unset.prod.new.{TEMPLATES[0]}"]

"""skfence SSO gate checks in the deploy plays, under real ansible-playbook.

The validation tasks and the EXTRA_NETWORKS fact are lifted out of
deploy_skfence-<env>.yml as they are and run on localhost:

* DASHBOARD_AUTH_MODE: sso with the default authentik@file but without
  SSO_MIDDLEWARE_ENABLED is refused before anything is written (Traefik would
  disable the dashboard router whose middleware does not exist).
* Bad values for the new knobs are refused; their defaults pass.
* EXTRA_NETWORKS is appended to app_networks as attachable overlays.
* SKAPP_ROUTES_ENABLED reserves the skapp- prefix in EXTRA_DYNAMIC_FILES
  through the shared render task's extra_dynamic_reserved_prefixes input;
  off (and on skfenceha, which never passes it) nothing changes.
"""
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess

import pytest
import yaml

V1 = pathlib.Path(__file__).resolve().parents[1]
SKFENCE = V1 / "ansible/core/skfence"
SHARED = V1 / "ansible/shared/tasks/render_extra_dynamic_files.yml"
ENVS = ["dev", "staging", "prod"]

pytestmark = pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="needs ansible-playbook")


def _plays(env):
    return yaml.safe_load((SKFENCE / f"deploy_skfence-{env}.yml").read_text())


def _gate_pre_tasks(env):
    play = next(p for p in _plays(env) if isinstance(p, dict) and p.get("pre_tasks"))
    pre = play["pre_tasks"]
    keep = [t for t in pre if "assert" in t]
    nets = [t for t in pre if "set_fact" in t and "app_networks" in t["set_fact"]]
    # 8 SSO gate checks plus the ALIAS_HEADERS_STRATEGY one (v2.26.40), ERROR_PAGES_DEBUG
    # and the two BACKEND_TRANSPORTS checks.
    assert len(keep) == 12 and len(nets) == 2
    return keep + nets


def _run(tmp, tasks, vars_):
    pb = tmp / "pb.yml"
    out = tmp / "facts.json"
    tasks = tasks + [{"name": "dump", "copy": {
        "dest": str(out), "content": "{{ {'app_networks': app_networks | default([])} | to_json }}"}}]
    pb.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False,
                                   "connection": "local", "vars": vars_, "tasks": tasks}]))
    env = {**os.environ, "ANSIBLE_FILTER_PLUGINS": str(SKFENCE / "filter_plugins"), "ANSIBLE_NOCOLOR": "1", "ANSIBLE_RETRY_FILES_ENABLED": "False",
           "ANSIBLE_LOCALHOST_WARNING": "False", "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False"}
    proc = subprocess.run(["ansible-playbook", "-i", "localhost,", str(pb)], env=env,
                          capture_output=True, text=True, timeout=180)
    facts = json.loads(out.read_text()) if out.exists() else None
    return proc, facts


def _gate(tmp, env, skfence):
    return _run(tmp, _gate_pre_tasks(env), {"env": env, "skfence": skfence})


TAILNET = ["198.51.100.0/24", "2001:db8:100::/48"]
STARTER = {
    "SSO_MIDDLEWARE_ENABLED": True, "DASHBOARD_AUTH_MODE": "sso", "SHARED_CHAINS_ENABLED": True,
    "DASHBOARD_CLIENT_CIDRS": TAILNET,
    "PRIVATE_CLIENT_CIDRS": TAILNET,
    "DROP_FORWARDED_HEADERS": ["X-Forwarded-Host", "X-Forwarded-Uri", "X-Forwarded-Method",
                               "X-Forwarded-Prefix", "X-Forwarded-Port", "X-Forwarded-Server", "X-Real-Ip"],
    "SECURITY_HEADERS": {"contentTypeNosniff": True},
    "SKAPP_ROUTES_ENABLED": True,
}


@pytest.mark.parametrize("env", ENVS)
def test_defaults_pass_and_keep_the_three_networks(tmp_path, env):
    proc, facts = _gate(tmp_path, env, {})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert [n["name"] for n in facts["app_networks"]] == [
        f"cloud-edge-{env}", f"cloud-public-{env}", f"cloud-socket-proxy-{env}"]


@pytest.mark.parametrize("env", ENVS)
def test_starter_settings_pass_and_extra_network_is_appended(tmp_path, env):
    door = {"name": f"cloud-door-{env}", "subnet": "172.16.196.0/24"}
    proc, facts = _gate(tmp_path, env, {**STARTER, "EXTRA_NETWORKS": [door]})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert facts["app_networks"][-1] == {**door, "driver": "overlay", "attachable": True}
    assert len(facts["app_networks"]) == 4


@pytest.mark.parametrize("env", ENVS)
def test_sso_mode_without_the_middleware_fails_the_play(tmp_path, env):
    proc, _ = _gate(tmp_path, env, {"DASHBOARD_AUTH_MODE": "sso"})
    assert proc.returncode != 0
    assert "SSO_MIDDLEWARE_ENABLED is not" in proc.stdout


def test_sso_mode_with_a_custom_middleware_is_allowed(tmp_path):
    proc, _ = _gate(tmp_path, "prod", {"DASHBOARD_AUTH_MODE": "sso",
                                      "DASHBOARD_SSO_MIDDLEWARE": "authentik-admin@file"})
    assert proc.returncode == 0, proc.stdout


@pytest.mark.parametrize("skfence,needle", [
    ({"DASHBOARD_AUTH_MODE": "open"}, "DASHBOARD_AUTH_MODE must be"),
    ({"DROP_FORWARDED_HEADERS": "X-Forwarded-Host"}, "DROP_FORWARDED_HEADERS must be"),
    ({"DROP_FORWARDED_HEADERS": ["X-Forwarded-Host: x"]}, "DROP_FORWARDED_HEADERS must be"),
    ({"PRIVATE_CLIENT_CIDRS": TAILNET[0]}, "PRIVATE_CLIENT_CIDRS must be"),
    ({"DASHBOARD_CLIENT_CIDRS": ["not a cidr"]}, "DASHBOARD_CLIENT_CIDRS must be"),
    ({"DASHBOARD_FALLBACK_ALLOW_CIDRS": [{"a": 1}]}, "DASHBOARD_FALLBACK_ALLOW_CIDRS must be"),
    ({"SECURITY_HEADERS": ["x"]}, "SECURITY_HEADERS must be"),
    ({"SECURITY_HEADERS": {}}, "SECURITY_HEADERS must be"),
    ({"SECURITY_HEADERS": "bogus"}, "SECURITY_HEADERS must be"),
    ({"EXTRA_NETWORKS": [{"name": "cloud-door-prod"}]}, "EXTRA_NETWORKS must be"),
    ({"EXTRA_NETWORKS": [{"name": "bad name", "subnet": "172.16.196.0/24"}]}, "EXTRA_NETWORKS must be"),
    ({"EXTRA_NETWORKS": [{"name": "cloud-public-prod", "subnet": "172.16.196.0/24"}]}, "EXTRA_NETWORKS must be"),
    ({"EXTRA_NETWORKS": [{"name": "a", "subnet": "172.16.196.0/24"},
                         {"name": "a", "subnet": "172.16.197.0/24"}]}, "EXTRA_NETWORKS must be"),
    ({"EXTRA_NETWORKS": {"name": "a", "subnet": "172.16.196.0/24"}}, "EXTRA_NETWORKS must be"),
])
def test_bad_values_fail_the_play(tmp_path, skfence, needle):
    proc, _ = _gate(tmp_path, "prod", skfence)
    assert proc.returncode != 0
    assert needle in proc.stdout, proc.stdout


# --- SKAPP_ROUTES_ENABLED and extra_dynamic_reserved_prefixes ---------------

def _extra_include(env):
    play = next(p for p in _plays(env) if isinstance(p, dict) and p.get("pre_tasks"))
    return next(t for t in play["tasks"]
                if "render_extra_dynamic_files.yml" in str(t.get("include_tasks", "")))


def _validate_tasks():
    return [t for t in yaml.safe_load(SHARED.read_text()) if "assert" in t]


def _extra(tmp, env, skfence, dest):
    inc = _extra_include(env)
    vars_ = {k: v for k, v in inc["vars"].items()}
    vars_.update(env=env, app="skfence",
                 skfence={**skfence, "EXTRA_DYNAMIC_FILES": [{"src": "x.yml.j2", "dest": dest}]})
    return _run(tmp, _validate_tasks(), vars_)


@pytest.mark.parametrize("env", ENVS)
def test_skapp_routes_on_refuses_a_skapp_dest(tmp_path, env):
    proc, _ = _extra(tmp_path, env, {"SKAPP_ROUTES_ENABLED": True}, "skapp-hello.yml")
    assert proc.returncode != 0
    assert "does not start with skapp-" in proc.stdout, proc.stdout


@pytest.mark.parametrize("env", ENVS)
def test_skapp_routes_on_allows_other_dests(tmp_path, env):
    proc, _ = _extra(tmp_path, env, {"SKAPP_ROUTES_ENABLED": True}, "pve.yml")
    assert proc.returncode == 0, proc.stdout


@pytest.mark.parametrize("value", [None, False])
def test_skapp_routes_off_allows_a_skapp_dest_as_today(tmp_path, value):
    k = {} if value is None else {"SKAPP_ROUTES_ENABLED": value}
    proc, _ = _extra(tmp_path, "prod", k, "skapp-hello.yml")
    assert proc.returncode == 0, proc.stdout


def test_shared_task_without_the_input_behaves_as_before(tmp_path):
    """skfenceha never passes extra_dynamic_reserved_prefixes."""
    vars_ = {"extra_dynamic_files": [{"src": "x.yml.j2", "dest": "skapp-hello.yml"}],
             "extra_dynamic_config_dir": "/nonexistent", "extra_dynamic_acme_supported": True,
             "extra_dynamic_reserved": ["routers.yml"]}
    proc, _ = _run(tmp_path, _validate_tasks(), vars_)
    assert proc.returncode == 0, proc.stdout
    vars_["extra_dynamic_files"] = [{"src": "x.yml.j2", "dest": "routers.yml"}]
    proc, _ = _run(tmp_path, _validate_tasks(), vars_)
    assert proc.returncode != 0 and "does not start with" not in proc.stdout


def test_skfence_passes_the_prefix_only_from_the_knob():
    for env in ENVS:
        v = _extra_include(env)["vars"]["extra_dynamic_reserved_prefixes"]
        assert "SKAPP_ROUTES_ENABLED" in v and "skapp-" in v


# --- review fixes: proxy and tunnel ranges, one truthiness rule, SECURITY_HEADERS null

DOOR = {"name": "cloud-door-prod", "subnet": "172.16.196.0/24"}


def _filter():
    spec = importlib.util.spec_from_file_location("skfence_net", SKFENCE / "filter_plugins/skfence_net.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.skfence_cidr_overlaps


@pytest.mark.parametrize("clients,proxies,hit", [
    (["172.16.0.0/12"], ["172.16.196.0/24"], True),      # contains
    (["172.16.196.0/24"], ["172.16.196.0/24"], True),    # equals
    (["172.16.196.0/28"], ["172.16.196.0/24"], True),    # inside
    (["198.51.100.0/24"], ["172.16.196.0/24"], False),
    (["198.51.100.7"], ["198.51.100.0/24"], True),       # bare address
    (["2001:db8:100::/48"], ["172.16.196.0/24"], False),  # other family
    (["not-a-cidr"], ["172.16.196.0/24"], True),         # unparseable: reported
    (["999.1.1.1"], ["172.16.196.0/24"], True),
    (["198.51.100.0/24"], ["999.1.1.1"], True),          # a bad proxy hides overlaps
    ([], ["172.16.196.0/24"], False),
    ([], ["999.1.1.1"], False),                          # no client range: legacy, nothing checked
    (["198.51.100.0/24"], [], False),
])
def test_overlap_filter(clients, proxies, hit):
    assert bool(_filter()(clients, proxies)) is hit


@pytest.mark.parametrize("values,bad", [
    (["198.51.100.0/24", "2001:db8::/32", "192.0.2.1", "::1/128"], []),
    (["999.1.1.1", "10.0.0.0/40", "198.51.100.0/24", "x"], ["999.1.1.1", "10.0.0.0/40", "x"]),
    ([], []),
    (None, []),
])
def test_invalid_filter(values, bad):
    spec = importlib.util.spec_from_file_location("skfence_net", SKFENCE / "filter_plugins/skfence_net.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.skfence_cidr_invalid(values) == [f"{v} is not an IP address or CIDR" for v in bad]


@pytest.mark.parametrize("skfence,needle", [
    # lan, or basic without a hash, admits the default fallback (RFC 1918),
    # which covers the tunnel connector's network.
    ({"DASHBOARD_AUTH_MODE": "lan", "EXTRA_NETWORKS": [DOOR]}, "admits"),
    ({"DASHBOARD_AUTH_MODE": "basic", "TRUSTED_PROXIES": ["172.16.196.0/24"]}, "admits"),
    ({"DASHBOARD_AUTH_MODE": "lan", "TRUSTED_PROXIES": ["198.51.100.0/24"],
      "DASHBOARD_FALLBACK_ALLOW_CIDRS": ["198.51.100.0/25"]}, "admits"),
    # client ranges that cover a proxy or tunnel range
    ({"DASHBOARD_CLIENT_CIDRS": ["172.16.0.0/12"], "EXTRA_NETWORKS": [DOOR]}, "overlaps 172.16.196.0/24"),
    ({"PRIVATE_CLIENT_CIDRS": ["198.51.100.0/24"], "TRUSTED_PROXIES": ["198.51.100.0/24"]}, "overlaps 198.51.100.0/24"),
    ({"PRIVATE_CLIENT_CIDRS": ["172.16.196.0/28"], "EXTRA_NETWORKS": [DOOR]}, "overlaps 172.16.196.0/24"),
    # unparseable entries: the regex alone accepted 999.1.1.1
    ({"DASHBOARD_CLIENT_CIDRS": ["999.1.1.1"]}, "DASHBOARD_CLIENT_CIDRS must be"),
    ({"PRIVATE_CLIENT_CIDRS": ["198.51.100.0/33"]}, "PRIVATE_CLIENT_CIDRS must be"),
    ({"DASHBOARD_FALLBACK_ALLOW_CIDRS": ["999.0.0.0/8"]}, "DASHBOARD_FALLBACK_ALLOW_CIDRS must be"),
    ({"EXTRA_NETWORKS": [{"name": "cloud-door-prod", "subnet": "999.16.196.0/24"}]}, "EXTRA_NETWORKS must be"),
    # a client range is set, so TRUSTED_PROXIES must parse for the overlap check
    ({"PRIVATE_CLIENT_CIDRS": TAILNET, "TRUSTED_PROXIES": ["999.1.1.1"]}, "999.1.1.1 is not an IP address"),
    ({"DASHBOARD_AUTH_MODE": "lan", "TRUSTED_PROXIES": ["999.1.1.1"]}, "999.1.1.1 is not an IP address"),
    # one truthiness rule: "y" renders no middleware, so sso mode is refused
    ({"DASHBOARD_AUTH_MODE": "sso", "SSO_MIDDLEWARE_ENABLED": "y"}, "SSO_MIDDLEWARE_ENABLED is not"),
])
def test_proxy_and_tunnel_refusals(tmp_path, skfence, needle):
    proc, _ = _gate(tmp_path, "prod", skfence)
    assert proc.returncode != 0
    assert needle in proc.stdout, proc.stdout


@pytest.mark.parametrize("skfence", [
    # Rule 8: an existing instance behind a proxy, no new knob (legacy mode,
    # with and without a dashboard hash).
    {"TRUSTED_PROXIES": ["172.16.196.0/24"]},
    {"TRUSTED_PROXIES": ["172.16.0.0/12"], "DASHBOARD_AUTH_HASH": "admin:fake-hash-not-real"},
    # a legacy instance's TRUSTED_PROXIES is not format-checked: no new knob set
    {"TRUSTED_PROXIES": ["999.1.1.1", "not-an-address"]},
    # the safe shapes of the same settings
    {"DASHBOARD_AUTH_MODE": "basic", "DASHBOARD_AUTH_HASH": "admin:fake-hash-not-real", "EXTRA_NETWORKS": [DOOR]},
    {"DASHBOARD_AUTH_MODE": "lan", "EXTRA_NETWORKS": [DOOR], "DASHBOARD_CLIENT_CIDRS": TAILNET},
    {"DASHBOARD_AUTH_MODE": "lan", "TRUSTED_PROXIES": ["198.51.100.0/24"]},
    {"DASHBOARD_AUTH_MODE": "sso", "SSO_MIDDLEWARE_ENABLED": "yes", "EXTRA_NETWORKS": [DOOR],
     "TRUSTED_PROXIES": ["172.16.196.0/24"], "PRIVATE_CLIENT_CIDRS": TAILNET},
    {"SECURITY_HEADERS": None},
])
def test_safe_and_legacy_settings_pass(tmp_path, skfence):
    proc, _ = _gate(tmp_path, "prod", skfence)
    assert proc.returncode == 0, proc.stdout


def test_play_and_template_share_one_truthiness_rule():
    tokens = "['true', 'yes', '1', 'on']"
    for env in ENVS:
        text = (SKFENCE / f"deploy_skfence-{env}.yml").read_text()
        for line in text.splitlines():
            if "SSO_MIDDLEWARE_ENABLED |" in line or "SKAPP_ROUTES_ENABLED |" in line:
                assert "| bool" not in line, line
        assert text.count(f"| string | lower) in {tokens}") == 2
    mw = (SKFENCE / "src/config/skfence/dynamic-middlewares.yml.j2").read_text()
    assert mw.count(f"| string | lower) in {tokens.replace(chr(39), chr(34))}") == 2


# --- legacy default without a hash: LAN only since v2.26.40 ------------------
# Not refused (an existing estate keeps deploying), but warned about when the
# allow list also admits a proxy or tunnel network.

WARN = "Warn when the legacy LAN-only dashboard admits the proxy or tunnel network"


def _warn_tasks(env):
    play = next(p for p in _plays(env) if isinstance(p, dict) and p.get("pre_tasks"))
    tasks = [t for t in play["pre_tasks"] if t.get("name") == WARN]
    assert len(tasks) == 1
    return tasks


def _warn(tmp, env, skfence):
    return _run(tmp, _gate_pre_tasks(env) + _warn_tasks(env), {"env": env, "skfence": skfence})


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("skfence", [
    {"TRUSTED_PROXIES": ["172.16.196.0/24"]},
    {"EXTRA_NETWORKS": [DOOR]},
    {"DASHBOARD_AUTH_MODE": "legacy", "DASHBOARD_AUTH_HASH": "", "TRUSTED_PROXIES": ["10.0.9.0/24"]},
])
def test_legacy_without_a_hash_behind_a_private_proxy_warns_but_deploys(tmp_path, env, skfence):
    proc, _ = _warn(tmp_path, env, skfence)
    assert proc.returncode == 0, proc.stdout
    assert "WARNING: the dashboard has no DASHBOARD_AUTH_HASH" in proc.stdout
    assert " overlaps " in proc.stdout


@pytest.mark.parametrize("skfence", [
    {},                                                                   # no proxy at all
    {"TRUSTED_PROXIES": ["198.51.100.0/24"]},                             # public CDN range
    {"TRUSTED_PROXIES": ["172.16.196.0/24"], "DASHBOARD_AUTH_HASH": "admin:fake-hash-not-real"},
    {"TRUSTED_PROXIES": ["172.16.196.0/24"], "DASHBOARD_CLIENT_CIDRS": TAILNET},
    {"TRUSTED_PROXIES": ["172.16.196.0/24"], "DASHBOARD_FALLBACK_ALLOW_CIDRS": ["192.168.0.0/16"]},
    {"TRUSTED_PROXIES": ["999.1.1.1", "not-an-address"]},                 # unparseable: not an overlap
    {"DASHBOARD_AUTH_MODE": "sso", "SSO_MIDDLEWARE_ENABLED": True, "TRUSTED_PROXIES": ["172.16.196.0/24"]},
])
def test_legacy_warning_stays_quiet_when_nothing_is_admitted(tmp_path, skfence):
    proc, _ = _warn(tmp_path, "prod", skfence)
    assert proc.returncode == 0, proc.stdout
    assert "WARNING: the dashboard has no DASHBOARD_AUTH_HASH" not in proc.stdout


@pytest.mark.parametrize("bad", [["999.0.0.0/8"], ["10.0.0.0/40"], "10.0.0.0/8"])
def test_legacy_mode_still_refuses_a_bad_fallback_list(tmp_path, bad):
    """The fallback list is now read by the default mode too; a bad one is
    refused before anything is written, as in lan mode."""
    proc, _ = _gate(tmp_path, "prod", {"DASHBOARD_FALLBACK_ALLOW_CIDRS": bad})
    assert proc.returncode != 0
    assert "DASHBOARD_FALLBACK_ALLOW_CIDRS must be" in proc.stdout, proc.stdout

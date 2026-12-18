"""skapp: the app file schema (app_schema.validate, warnings, effective_visibility) and its
command line. The validator is the one file both the deploy play and sk-estate use."""
import json
import stat
import subprocess
import sys

from pathlib import Path

import jinja2
import pytest
import yaml

from skapp_support import FIXTURES, SCHEMA_PATH, container, default_cidrs, host, load_schema, run_check, tasks_named

S = load_schema()


def errs(data, stem=None):
    return S.validate(data, stem if stem is not None else data.get("name", "x"))


def has(errors, text):
    return any(text in e for e in errors)


def test_the_sample_app_is_valid_and_pinned_by_digest():
    data = yaml.safe_load((FIXTURES / "whoami.yml").read_text())
    assert S.validate(data, "whoami") == []
    assert S.warnings(data) == []
    assert data["image"] == ("traefik/whoami:v1.12.0@sha256:"
                             "c4717a8d1f0134a7444e24f881160e033991f23027c6c5a9a3f8fd22e70d1d44")


def test_minimal_container_and_host_are_valid():
    assert errs({"name": "notes", "image": "ghcr.io/example/notes:1.4.2", "port": 80}) == []
    assert errs({"name": "grafana", "kind": "host", "port": 3000}) == []


@pytest.mark.parametrize("name", ["Notes", "a", "1notes", "notes-", "no_tes", "n" * 33, "no tes", "-notes", ""])
def test_bad_names_are_refused(name):
    assert has(errs(container(name=name), stem=name or "x"), "name:")


def test_name_must_equal_the_file_stem():
    assert has(errs(container(name="notes"), stem="other"), "must equal the file name")


@pytest.mark.parametrize("name", ["sso", "traefik", "www", "capauth", "skfence", "sksso", "skapp", "skwhoami"])
def test_reserved_names_are_refused(name):
    assert has(errs(container(name=name), stem=name), "reserved")


def test_every_framework_role_name_is_reserved():
    roles = S.framework_role_names()
    assert {"skfence", "sksso", "skapp"} <= roles


@pytest.mark.parametrize("port", ["80", 0, 65536, -1, True, 80.5, None])
def test_bad_ports_are_refused(port):
    assert has(errs(container(port=port)), "port:")


def test_port_is_required_and_bounds_are_inclusive():
    data = container()
    del data["port"]
    assert has(errs(data), "port: required")
    assert errs(container(port=1)) == [] and errs(container(port=65535)) == []


def test_kind_visibility_and_schema_are_enumerated():
    assert has(errs(container(kind="vm")), "kind:")
    assert has(errs(container(visibility="open")), "visibility:")
    assert has(errs(container(schema=2)), "schema:")
    assert has(errs(container(schema=True)), "schema:")
    for vis in ("sso", "public", "private", "private-sso"):
        assert errs(container(visibility=vis)) == []


def test_unknown_keys_and_ports_are_refused():
    assert has(errs(container(color="red")), "color: unknown field")
    assert has(errs(container(ports=["80:80"])), "ports: never accepted")


def test_a_non_mapping_file_is_refused():
    assert S.validate(["a"], "x") == ["the app file must be a mapping of fields"]
    assert S.validate(None, "x")


@pytest.mark.parametrize("image,fragment", [
    ("nginx:latest", "'latest' is refused"),
    ("nginx", "no tag and no digest"),
    ("nginx:1", "not an exact version"),
    ("nginx:stable", "not an exact version"),
    ("postgres:16-alpine", "not an exact version"),
    ("nginx:latest@sha256:" + "b" * 64, "'latest' is refused"),
    ("Nginx:1.27.0", "not a valid image reference"),
    ("nginx:1.27.0 --privileged", "not a valid image reference"),
    ("nginx:1.27.0@sha256:abc", "not a valid image reference"),
    ("", "image:"),
    (5, "image:"),
])
def test_floating_or_malformed_images_are_refused(image, fragment):
    assert has(errs(container(image=image)), fragment)


@pytest.mark.parametrize("image", [
    "nginx:1.27.0",
    "ghcr.io/example/notes:v1.4.2",
    "nginx@sha256:" + "c" * 64,
    "registry.example.com:5000/team/notes:2.0.1",
    "nginx:1.27.0@sha256:" + "d" * 64,
])
def test_pinned_images_are_accepted(image):
    assert errs(container(image=image)) == []


def test_a_missing_digest_is_a_warning_not_an_error():
    data = container(image="nginx:1.27.0")
    assert errs(data) == []
    assert has(S.warnings(data), "no @sha256 digest")
    assert S.warnings(container()) == []


def test_image_is_required_for_a_container_and_forbidden_for_a_host():
    data = container()
    del data["image"]
    assert has(errs(data), "image: required for kind container")
    assert has(errs(host(image="nginx:1.27.0")), "image: not allowed for kind host")


def test_hostname_is_one_dns_label():
    assert errs(container(hostname="notes")) == []
    for bad in ("a.b", "Notes", "-a", "a-", "a b", ""):
        assert has(errs(container(hostname=bad)), "hostname:"), bad


def test_health_is_a_path():
    assert errs(container(health="/healthz?x=1")) == []
    for bad in ("healthz", "/a b", "/a`b", "/a\"b", 5, ""):
        assert has(errs(container(health=bad)), "health:"), bad


def test_env_rules():
    assert errs(container(env={"LOG_LEVEL": "info", "_X": "1"})) == []
    assert has(errs(container(env={"log": "x"})), "env: key")
    assert has(errs(container(env={"PORT": 8080})), "must be a string")
    assert has(errs(container(env=["A=b"])), "env: must be a mapping")
    for key in ("DB_PASSWORD", "API_SECRET", "AUTH_TOKEN", "SIGNING_KEY", "Db_Password".upper()):
        assert has(errs(container(env={key: "x"})), "looks like a secret"), key


def test_secrets_rules():
    assert errs(container(secrets=["DB_PASSWORD", "API_KEY"])) == []
    assert has(errs(container(secrets="DB_PASSWORD")), "secrets: must be a list")
    assert has(errs(container(secrets=["db_password"])), "must match")
    assert has(errs(container(secrets=["A_B", "A_B"])), "listed twice")
    assert has(errs(container(secrets=["DB_PASSWORD"], env={"DB_PASSWORD_FILE": "/x"})), "also set in env")


def test_a_swarm_secret_name_must_fit_dockers_64_character_cap():
    name = "n" * 31
    assert has(errs(container(name=name, secrets=["V" * 12])), "too long")
    assert errs(container(name=name, secrets=["V" * 5])) == []


def test_secret_env_is_a_bool():
    assert errs(container(secrets=["A"], secret_env=True)) == []
    assert has(errs(container(secret_env="yes")), "secret_env: must be true or false")


@pytest.mark.parametrize("vol", ["data:/data", "data:/data:ro", "a.b-c_d:/var/lib/x", "d1:/x/y"])
def test_good_volumes(vol):
    assert errs(container(volumes=[vol])) == []


@pytest.mark.parametrize("vol", ["data", "/abs:/data", "Data:/data", "../x:/data", "data:data", "data:/a/../b",
                                 "data:/data:rw", "data:/data:ro:x", "..:/data", "data:/"])
def test_bad_volumes(vol):
    assert has(errs(container(volumes=[vol])), "volumes:"), vol


def test_a_container_path_cannot_be_mounted_twice():
    assert has(errs(container(volumes=["a:/data", "b:/data"])), "mounted twice")


def test_command_replicas_and_resources():
    assert errs(container(command=["serve", "--port", "3000"])) == []
    assert has(errs(container(command="serve")), "command:")
    assert errs(container(replicas=0)) == [] and errs(container(replicas=3)) == []
    for bad in (4, -1, "1", True):
        assert has(errs(container(replicas=bad)), "replicas:"), bad
    assert errs(container(resources={"cpus": "1.5", "memory": "1G"})) == []
    assert errs(container(resources={"cpus": 0.25})) == []
    assert has(errs(container(resources={"cpus": "0"})), "resources.cpus")
    assert has(errs(container(resources={"memory": "lots"})), "resources.memory")
    assert has(errs(container(resources={"gpus": 1})), "unknown key")
    assert has(errs(container(resources="big")), "resources:")


def test_container_only_keys_are_refused_for_a_host():
    for key, value in (("secrets", ["A"]), ("secret_env", True), ("volumes", ["d:/d"]),
                       ("command", ["x"]), ("replicas", 1)):
        assert has(errs(host(**{key: value})), f"{key}: only for kind container"), key


def test_host_keys_that_do_nothing_are_warnings():
    data = host(env={"A": "b"}, resources={"cpus": "1"})
    assert errs(data) == []
    out = S.warnings(data)
    assert has(out, "env: has no effect") and has(out, "resources: has no effect")


# ---------------------------------------------------------------- effective_visibility
CIDRS = ["198.51.100.0/24", "2001:db8:100::/48"]


@pytest.mark.parametrize("vis,tailnet,cidrs,want", [
    ("public", False, CIDRS, ("public", None)),
    ("sso", False, CIDRS, ("sso", None)),
    ("private", False, CIDRS, ("private", None)),
    ("private-sso", False, CIDRS, ("private-sso", None)),
    ("public", False, [], ("public", None)),
    ("sso", False, [], ("sso", None)),
    ("sso", True, CIDRS, ("private-sso", None)),
    ("private", True, CIDRS, ("private", None)),
    ("private-sso", True, CIDRS, ("private-sso", None)),
])
def test_effective_visibility_table(vis, tailnet, cidrs, want):
    assert S.effective_visibility(vis, tailnet, cidrs) == want


@pytest.mark.parametrize("vis,tailnet,cidrs,fragment", [
    ("public", True, CIDRS, "refused on a tailnet-only estate"),
    ("public", True, [], "refused on a tailnet-only estate"),
    ("private", False, [], "PRIVATE_CLIENT_CIDRS, which is empty"),
    ("private-sso", False, [], "PRIVATE_CLIENT_CIDRS, which is empty"),
    ("private", False, None, "PRIVATE_CLIENT_CIDRS, which is empty"),
    ("sso", True, [], "PRIVATE_CLIENT_CIDRS, which is empty"),
    ("private", False, ["not-a-network"], "is not a network"),
    ("private", False, ["198.51.100.0/24`) || Host(`x"], "is not a network"),
    ("open", False, CIDRS, "visibility: must be one of"),
])
def test_effective_visibility_refusals(vis, tailnet, cidrs, fragment):
    effective, error = S.effective_visibility(vis, tailnet, cidrs)
    assert effective is None and fragment in error


def test_exactly_one_of_the_two_results_is_set():
    for vis in ("public", "sso", "private", "private-sso", "x"):
        for tailnet in (True, False):
            for cidrs in (CIDRS, []):
                effective, error = S.effective_visibility(vis, tailnet, cidrs)
                assert (effective is None) != (error is None)


# ---------------------------------------------------------------- command line and import
def run(args, **kw):
    return subprocess.run([sys.executable, str(SCHEMA_PATH), *args], capture_output=True, text=True, **kw)


def test_cli_accepts_the_sample_and_reports_the_effective_visibility():
    proc = run([str(FIXTURES / "whoami.yml")])
    out = json.loads(proc.stdout)
    assert proc.returncode == 0 and out == {"ok": True, "errors": [], "warnings": [], "effective": "sso", "fqdn": None}


def test_cli_applies_the_tailnet_rule(tmp_path):
    proc = run([str(FIXTURES / "whoami.yml"), "--tailnet-only", "true", "--private-cidrs", json.dumps(CIDRS)])
    assert json.loads(proc.stdout)["effective"] == "private-sso"
    pub = tmp_path / "whoami.yml"
    pub.write_text((FIXTURES / "whoami.yml").read_text().replace("sso", "public"))
    proc = run([str(pub), "--tailnet-only", "true"])
    out = json.loads(proc.stdout)
    assert proc.returncode == 1 and not out["ok"] and "tailnet-only" in out["errors"][0]


def test_cli_refuses_private_without_cidrs(tmp_path):
    f = tmp_path / "whoami.yml"
    f.write_text((FIXTURES / "whoami.yml").read_text().replace("visibility: sso", "visibility: private"))
    proc = run([str(f), "--private-cidrs", "[]"])
    assert proc.returncode == 1 and "empty" in json.loads(proc.stdout)["errors"][0]


def test_cli_reports_validation_errors_and_unreadable_files(tmp_path):
    bad = tmp_path / "bad.yml"
    bad.write_text("name: bad\nimage: nginx:latest\nport: 80\n")
    proc = run([str(bad)])
    assert proc.returncode == 1 and "'latest' is refused" in json.loads(proc.stdout)["errors"][0]
    proc = run([str(tmp_path / "missing.yml")])
    assert proc.returncode == 1 and not json.loads(proc.stdout)["ok"]
    broken = tmp_path / "broken.yml"
    broken.write_text("name: [unclosed\n")
    assert run([str(broken)]).returncode == 1


def test_cli_misuse_exits_2():
    assert run([str(FIXTURES / "whoami.yml"), "--private-cidrs", "nope"]).returncode == 2
    assert run([str(FIXTURES / "whoami.yml"), "--private-cidrs", '"x"']).returncode == 2


def test_the_module_imports_without_ansible_or_pyyaml_and_has_no_side_effects():
    code = (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('skstacks_app_schema', {str(SCHEMA_PATH)!r})\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        "assert not any(n.split('.')[0] in ('ansible', 'yaml') for n in sys.modules), sorted(sys.modules)\n"
        "assert m.validate({'name': 'a'}, 'a')\n"
        "assert m.effective_visibility('sso', False, [])[0] == 'sso'\n"
        "print('ok')\n"
    )
    proc = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert proc.stdout.strip() == "ok", proc.stderr


# ------------------------------------------------------------ review round
@pytest.mark.parametrize("host_label", ["sso", "traefik", "www", "capauth", "skfence", "sksso"])
def test_a_reserved_hostname_is_refused_even_when_the_name_is_free(host_label):
    assert has(errs(container(hostname=host_label)), "hostname:") and has(errs(container(hostname=host_label)), "reserved")


def test_hostname_is_capped_so_the_longest_env_suffix_still_fits_a_label():
    assert errs(container(hostname="h" * 55)) == []
    assert has(errs(container(hostname="h" * 56)), "hostname:")


@pytest.mark.parametrize("field,value", [("name", "notes\n"), ("hostname", "wiki\n"), ("health", "/up\n"),
                                         ("env", {"A\n": "x"}), ("secrets", ["A\n"])])
def test_a_trailing_newline_never_passes_a_pattern(field, value):
    data = container(**{field: value})
    stem = "notes\n" if field == "name" else "notes"
    assert S.validate(data, stem)


def test_volume_subdir_and_resources_reject_a_trailing_newline():
    assert S.validate(container(volumes=["data\n:/data"]), "notes")
    assert S.validate(container(resources={"memory": "512M\n"}), "notes")
    assert S.validate(container(resources={"cpus": "1\n"}), "notes")


def test_cpus_has_a_floor():
    assert errs(container(resources={"cpus": "0.01"})) == []
    assert has(errs(container(resources={"cpus": "0.001"})), "resources.cpus")


@pytest.mark.parametrize("port", [2375, 2376, 2377, 4789, 7946, 8082, 9100])
def test_a_host_app_may_not_take_a_framework_port(port):
    assert has(errs(host(port=port)), "framework or Docker port")
    assert errs(container(port=port)) == []


@pytest.mark.parametrize("cidr", ["0.0.0.0/0", "::/0", "10.0.0.0/8", "10.1.2.0/24", "172.16.0.0/12", "172.20.0.0/16",
                                  "172.16.0.0/10", "0.0.0.0/1", "127.0.0.1/32", "169.254.0.0/16", "::1/128", "fe80::/10"])
def test_private_client_ranges_that_would_admit_the_tunnel_or_the_node_are_refused(cidr):
    effective, error = S.effective_visibility("private", False, [CIDRS[0], cidr])
    assert effective is None and "PRIVATE_CLIENT_CIDRS" in error
    effective, error = S.effective_visibility("sso", True, [cidr])
    assert effective is None


@pytest.mark.parametrize("cidr", ["198.51.100.0/24", "203.0.113.7/32", "2001:db8:100::/48", "8.8.8.0/24"])
def test_ordinary_client_ranges_are_accepted(cidr):
    assert S.effective_visibility("private", False, [cidr]) == ("private", None)


def test_a_public_estate_without_private_apps_ignores_the_ranges():
    assert S.effective_visibility("sso", False, ["0.0.0.0/0"]) == ("sso", None)


def test_fqdn_follows_the_hostname_scheme():
    assert S.fqdn("wiki", "prod", True, "example.com") == "wiki.example.com"
    assert S.fqdn("wiki", "staging", True, "example.com") == "wiki-staging.example.com"
    assert S.fqdn("wiki", "prod", False, "example.com", "web-01") == "wiki.web-01.example.com"
    assert S.fqdn("wiki", "dev", False, "example.com", "web-01") == "wiki-dev.web-01.example.com"


def test_cli_prints_the_fqdn(tmp_path):
    proc = run([str(FIXTURES / "whoami.yml"), "--env", "dev", "--cloudflared", "true", "--domain", "example.com"])
    assert json.loads(proc.stdout)["fqdn"] == "whoami-dev.example.com"
    assert json.loads(run([str(FIXTURES / "whoami.yml")]).stdout)["fqdn"] is None


# ------------------------------------------------ SE-18: the live Docker ranges, not a fixed 10/8 list
def probe(swarm_state="active", swarm_pool="null", daemon_pools="null", ingress="null", gwbridge="null", bridge="null",
          others=(), listed=None, unreadable=0):
    """What the play's probe task prints (key=JSON lines): the three named networks and every network."""
    every = [ingress, gwbridge, bridge, *others]
    out = (f"swarm_state={swarm_state}\nswarm_pool={swarm_pool}\ndaemon_pools={daemon_pools}\n"
           f"network.ingress={ingress}\nnetwork.docker_gwbridge={gwbridge}\nnetwork.bridge={bridge}\n"
           f"networks_listed={len(every) if listed is None else listed}\n")
    out += "".join(f"network_all={cfg}\n" for cfg in every)
    return out + "network_all=unreadable\n" * unreadable


MOVED = probe(swarm_pool='["172.30.0.0/16"]',
              ingress='[{"Subnet":"172.30.0.0/24","Gateway":"172.30.0.1"}]',
              gwbridge='[{"Subnet":"172.18.0.0/16","Gateway":"172.18.0.1"}]',
              bridge='[{"Subnet":"172.17.0.0/16","Gateway":"172.17.0.1"}]')
DEFAULT = probe(swarm_pool='["10.0.0.0/8"]',
                ingress='[{"Subnet":"10.0.0.0/24","Gateway":"10.0.0.1"}]',
                gwbridge='[{"Subnet":"172.18.0.0/16","Gateway":"172.18.0.1"}]',
                bridge='[{"Subnet":"172.17.0.0/16","Gateway":"172.17.0.1"}]')


def nets(text):
    out = S.docker_nets_from_probe(text)
    assert out is not None, text
    return out


def private(cidr, docker_nets):
    return S.effective_visibility("private", False, [cidr], docker_nets)


def test_an_operator_on_a_10_lan_who_moved_the_swarm_pool_is_not_refused():
    assert private("10.20.30.0/24", nets(MOVED)) == ("private", None)
    assert private("10.0.0.0/8", nets(MOVED)) == ("private", None)  # still public-space-safe, no Docker range is there


def test_the_moved_swarm_pool_itself_is_refused():
    for cidr in ("172.30.0.0/16", "172.30.9.0/24", "172.30.0.0/12"):
        effective, error = private(cidr, nets(MOVED))
        assert effective is None and "172.30.0.0/16" in error and "Docker or the framework" in error, cidr


def test_with_the_default_pool_10_8_is_still_refused_as_before():
    for cidr in ("10.20.30.0/24", "10.0.0.0/24", "10.0.0.0/8"):
        effective, error = private(cidr, nets(DEFAULT))
        assert effective is None and "10.0.0.0/8" in error, cidr
    assert S.effective_visibility("private", False, ["10.20.30.0/24"])[0] is None   # unknown ranges: the fixed list


def test_the_ingress_gwbridge_and_bridge_subnets_are_refused_by_name():
    custom = probe(swarm_pool='["198.18.0.0/16"]', daemon_pools='[{"Base":"198.19.0.0/16","Size":24}]',
                   ingress='[{"Subnet":"203.0.113.0/24"}]', gwbridge='[{"Subnet":"192.0.2.0/24"}]',
                   bridge='[{"Subnet":"198.51.100.0/24"}]')
    for cidr, hit in (("203.0.113.64/26", "203.0.113.0/24"), ("192.0.2.0/25", "192.0.2.0/24"),
                      ("198.51.100.0/24", "198.51.100.0/24"), ("198.18.4.0/24", "198.18.0.0/16"),
                      ("198.19.4.0/24", "198.19.0.0/16")):
        effective, error = private(cidr, nets(custom))
        assert effective is None and hit in error, cidr
    assert private(default_cidrs()[0], nets(custom)) == ("private", None)   # the tailnet range is no Docker range


def test_the_framework_overlay_block_is_refused_whatever_docker_says():
    for cidr in ("172.16.0.0/16", "172.16.200.0/24", "172.16.0.0/12"):
        assert private(cidr, nets(MOVED))[0] is None, cidr
    assert private("172.20.1.0/24", ["198.18.0.0/16"])[0] == "private"  # outside the block and outside Docker's pools


def test_a_configured_daemon_pool_replaces_the_built_in_bridge_pools():
    configured = probe(swarm_pool='["172.30.0.0/16"]', daemon_pools='[{"Base":"172.28.0.0/14","Size":24}]')
    assert "172.20.0.0/16" not in nets(configured) and "172.28.0.0/14" in nets(configured)
    assert private("172.20.5.0/24", nets(configured)) == ("private", None)
    assert private("172.29.1.0/24", nets(configured))[0] is None
    # without a daemon pool of its own, Docker draws bridge networks from 172.17-31 (always refused, as before)
    assert private("172.20.5.0/24", nets(MOVED))[0] is None


def test_loopback_and_link_local_are_refused_even_with_live_ranges():
    for cidr in ("127.0.0.1/32", "169.254.0.0/16", "::1/128", "fe80::/10"):
        assert private(cidr, nets(MOVED))[0] is None, cidr


def _without(text, prefix):
    return "".join(ln + "\n" for ln in text.splitlines() if not ln.startswith(prefix))


@pytest.mark.parametrize("text", ["", "garbage", "swarm_state=active", "swarm_state=active\nswarm_pool=not json\ndaemon_pools=null",
                                  "swarm_state=\nswarm_pool=null\ndaemon_pools=null",
                                  probe(swarm_pool='["not-a-network"]'), probe(swarm_pool='"10.0.0.0/8"'),
                                  probe(ingress='[{"Subnet":"zzz"}]'), probe(daemon_pools='[{"Size":24}]'),
                                  probe(others=['[{"Subnet":"zzz"}]']),
                                  # L3: every one of the three named networks must be in the output
                                  _without(MOVED, "network.ingress="), _without(MOVED, "network.docker_gwbridge="),
                                  _without(MOVED, "network.bridge="),
                                  # H2: the full network read must be complete and readable
                                  _without(MOVED, "networks_listed="), _without(MOVED, "network_all="),
                                  probe(listed=0), probe(listed=9), probe(listed=2), probe(unreadable=1),
                                  probe(listed="x")])
def test_an_unreadable_probe_is_unknown_not_empty(text):
    assert S.docker_nets_from_probe(text) is None


def test_unknown_ranges_keep_the_fixed_list_and_a_bad_list_counts_as_unknown():
    assert S.effective_visibility("private", False, ["10.20.30.0/24"], None)[0] is None
    assert S.effective_visibility("private", False, ["10.20.30.0/24"], ["not-a-network"])[0] is None
    assert S.effective_visibility("private", False, ["10.20.30.0/24"], "10.0.0.0/8")[0] is None
    assert S.effective_visibility("private", False, ["172.20.1.0/24"])[0] is None
    # an empty but valid list means "known, and nothing is in use" apart from the framework block
    assert S.effective_visibility("private", False, ["10.20.30.0/24"], [])[0] == "private"


def test_a_swarm_that_is_not_initialised_yet_counts_its_default_pool():
    assert "10.0.0.0/8" in nets(probe(swarm_state="inactive"))


def test_planned_ranges_follow_swarm_default_addr_pool():
    assert "10.0.0.0/8" in S.planned_docker_nets("") and "10.0.0.0/8" not in S.planned_docker_nets("172.30.0.0/16")
    assert private("10.20.30.0/24", S.planned_docker_nets("172.30.0.0/16")) == ("private", None)
    assert private("172.30.4.0/24", S.planned_docker_nets("172.30.0.0/16"))[0] is None
    assert private("10.20.30.0/24", S.planned_docker_nets(""))[0] is None


@pytest.mark.parametrize("cidr", ["8.0.0.0/8", "1.0.0.0/7", "100.0.0.0/8", "203.0.0.0/15", "2001:db8::/32"])
@pytest.mark.parametrize("ranges", [None, "moved"])
def test_very_broad_public_prefixes_are_refused(cidr, ranges):
    effective, error = private(cidr, nets(MOVED) if ranges else None)
    assert effective is None and "broader than" in error, cidr


@pytest.mark.parametrize("cidr", ["203.0.113.0/24", "198.51.100.7/32", "203.0.0.0/16",
                                  "2001:db8:100::/48", "2001:db8:100:5::/64", "fc00::/7", *default_cidrs()])
def test_narrow_public_and_tailnet_prefixes_are_still_accepted(cidr):
    assert private(cidr, nets(MOVED)) == ("private", None)
    assert private(cidr, None) == ("private", None)


def test_the_check_only_applies_to_private_visibilities():
    assert S.effective_visibility("sso", False, ["8.0.0.0/8"], nets(MOVED)) == ("sso", None)
    assert S.effective_visibility("public", False, ["10.0.0.0/8"], nets(DEFAULT)) == ("public", None)


def write_app(tmp_path, **over):
    f = tmp_path / "notes.yml"
    f.write_text(yaml.safe_dump(container(visibility="private", **over)))
    return f


def test_cli_checks_the_cidrs_against_the_probe(tmp_path):
    app = write_app(tmp_path)
    ok = json.loads(run_check(app, cidrs=["10.20.30.0/24"], docker_probe=MOVED)["stdout"])
    assert ok["ok"] and ok["effective"] == "private" and ok["warnings"] == []
    moved = json.loads(run_check(app, cidrs=["172.30.8.0/24"], docker_probe=MOVED)["stdout"])
    assert not moved["ok"] and "172.30.0.0/16" in moved["errors"][0]
    default = json.loads(run_check(app, cidrs=["10.20.30.0/24"], docker_probe=DEFAULT)["stdout"])
    assert not default["ok"] and "10.0.0.0/8" in default["errors"][0]


def test_cli_with_an_unreadable_probe_keeps_the_fixed_list_and_says_so(tmp_path):
    app = write_app(tmp_path)
    bad = json.loads(run_check(app, cidrs=["10.20.30.0/24"], docker_probe="swarm_state=\n")["stdout"])
    assert not bad["ok"] and "10.0.0.0/8" in bad["errors"][0]
    fine = json.loads(run_check(app, cidrs=["198.51.100.0/24"], docker_probe="swarm_state=\n")["stdout"])
    assert fine["ok"] and any("could not read Docker's address ranges" in w for w in fine["warnings"])
    sso = write_app(tmp_path)
    sso.write_text(yaml.safe_dump(container(visibility="sso")))
    quiet = json.loads(run_check(sso, cidrs=["198.51.100.0/24"], docker_probe="swarm_state=\n")["stdout"])
    assert quiet["ok"] and quiet["warnings"] == []   # a public app has no private rule, so nothing to warn about


@pytest.mark.parametrize("env", ["prod", "staging", "dev"])
def test_every_env_play_reads_docker_read_only_and_hands_the_probe_to_the_validator(env):
    tasks = tasks_named(env)
    read = tasks["Read the address ranges Docker really uses on every manager (read-only, nothing is changed)"]
    script = read["shell"]
    assert read["register"] == "skapp_docker_probe" and read["changed_when"] is False and read["failed_when"] is False
    docker_calls = [ln.strip() for ln in script.splitlines() if "docker " in ln]
    assert docker_calls and all(("docker info" in ln or "docker network inspect" in ln or "docker network ls" in ln or "docker node ls" in ln) for ln in docker_calls)
    assert not any(w in script for w in (" create", " rm ", " update", " init", " leave", "prune"))
    argv = tasks["Validate the app file and decide its effective visibility"]["command"]["argv"]
    assert argv[argv.index("--docker-probe") + 1] == "{{ skapp_probe_text | default('') }}"
    assert read["tags"] == ["always"]   # the validator always runs, so its input does too
    assert read["check_mode"] is False  # read-only, so a --check run reads the same live ranges
    names = list(tasks)
    join = tasks["Join the managers' probes into the one text the validator reads"]
    assert join["tags"] == ["always"] and "skapp_probe_text" in join["set_fact"]
    assert names.index("Read the address ranges Docker really uses on every manager (read-only, nothing is changed)") < \
        names.index("Join the managers' probes into the one text the validator reads") < \
        names.index("Validate the app file and decide its effective visibility")


def fake_docker(tmp_path, swarm_pool='["172.30.0.0/16"]', daemon_pools="null", extra=None, managers=1):
    """A `docker` that answers only what the probe task asks, from fixed data. No live Docker.
    ``extra`` maps a network id to the IPAM.Config JSON of another network on the manager."""
    named = {"ingress": '[{"Subnet":"172.30.0.0/24","Gateway":"172.30.0.1"}]',
             "docker_gwbridge": '[{"Subnet":"172.18.0.0/16","Gateway":"172.18.0.1"}]',
             "bridge": '[{"Subnet":"172.17.0.0/16","Gateway":"172.17.0.1"}]'}
    every = {f"id-{n}": cfg for n, cfg in named.items()} | dict(extra or {})
    cases = "".join(f"      {i}) echo '{cfg}' ;;\n" for i, cfg in every.items())
    cases += "".join(f"      {n}) echo '{cfg}' ;;\n" for n, cfg in named.items())
    d = tmp_path / "bin"
    d.mkdir()
    exe = d / "docker"
    exe.write_text(f"""#!/bin/bash
case "$1 $2" in
  "info --format")
    case "$3" in
      *LocalNodeState*) echo active ;;
      *Swarm.Cluster*) echo '{swarm_pool}' ;;
      *DefaultAddressPools*) echo '{daemon_pools}' ;;
      *) echo "unexpected info format $3" >&2; exit 2 ;;
    esac ;;
  "node ls")
    printf '%s\\n' {" ".join(f"node{i}" for i in range(managers))} ;;
  "network ls")
    printf '%s\\n' {" ".join(every)} ;;
  "network inspect")
    case "$3" in
{cases}      *) echo "Error: no such network: $3" >&2; exit 1 ;;
    esac ;;
  *) echo "unexpected docker $*" >&2; exit 2 ;;
esac
""")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return d


def test_the_play_probe_script_produces_what_the_validator_reads(tmp_path):
    """Render the play's own shell task (Jinja unescapes the Go templates) and run it against a fake docker."""
    script = tasks_named("prod")["Read the address ranges Docker really uses on every manager (read-only, nothing is changed)"]["shell"]
    text = jinja2.Environment().from_string(script).render()
    assert "{{.Swarm.LocalNodeState}}" in text and "{{json .IPAM.Config}}" in text   # the Go templates survive Jinja
    other = '[{"Subnet":"10.20.5.0/24","Gateway":"10.20.5.1"}]'      # an overlay another stack made
    env = {"PATH": f"{fake_docker(tmp_path, extra={'id-other': other})}:/usr/bin:/bin"}
    out = subprocess.run(["/bin/bash", "-c", text], capture_output=True, text=True, env=env, check=True).stdout
    assert "networks_listed=4" in out and out.count("network_all=") == 4
    got = nets(out)
    assert "172.30.0.0/16" in got and "172.30.0.0/24" in got and "172.18.0.0/16" in got and "172.17.0.0/16" in got
    assert "10.20.5.0/24" in got                                       # H2: a network the probe was not told the name of
    assert private("10.30.30.0/24", got) == ("private", None) and private("172.30.5.0/24", got)[0] is None
    assert private("10.20.0.0/16", got)[0] is None                    # contains that network


def test_the_play_probe_script_with_docker_unavailable_is_unknown_not_empty(tmp_path):
    script = tasks_named("prod")["Read the address ranges Docker really uses on every manager (read-only, nothing is changed)"]["shell"]
    text = jinja2.Environment().from_string(script).render()
    empty = tmp_path / "empty"
    empty.mkdir()
    out = subprocess.run(["/bin/bash", "-c", text], capture_output=True, text=True, env={"PATH": str(empty)}, check=False).stdout
    assert S.docker_nets_from_probe(out) is None


# ---------------------------------------- review round 1: H1 IPv4-embedding ranges, H2 every network, M1
def go_contains(cidr: str, client: str) -> bool:
    """Go's net.ParseCIDR then IPNet.Contains, which is what Traefik's ClientIP rule does (v3.7.19 uses
    them as they are). A model of the standard library code, so the tests state WHY an entry is unsafe."""
    import ipaddress as ia
    addr, _, bits = cidr.partition("/")
    a = ia.ip_address(addr)
    if a.version == 4:
        ip, mask = bytes(10) + b"\xff\xff" + a.packed, (0xFFFFFFFF << (32 - int(bits)) & 0xFFFFFFFF).to_bytes(4, "big")
    else:
        ip, mask = a.packed, (((1 << 128) - 1) << (128 - int(bits)) & ((1 << 128) - 1)).to_bytes(16, "big")

    def to4(x):  # net.IP.To4
        return x[12:] if len(x) == 16 and x[:12] == bytes(10) + b"\xff\xff" else (x if len(x) == 4 else None)

    def apply_mask(x, m):  # net.IP.Mask
        if len(m) == 16 and len(x) == 4 and m[:12] == b"\xff" * 12:
            m = m[12:]
        if len(m) == 4 and len(x) == 16 and x[:12] == bytes(10) + b"\xff\xff":
            x = x[12:]
        return bytes(i & j for i, j in zip(x, m)) if len(x) == len(m) else None

    net_ip, net_mask = apply_mask(ip, mask), mask
    cl = ia.ip_address(client).packed
    cl = bytes(10) + b"\xff\xff" + cl if len(cl) == 4 else cl
    cl = to4(cl) or cl
    nn = to4(net_ip) or net_ip
    if len(net_mask) == 4 and len(nn) != 4:
        return False
    if len(net_mask) == 16 and len(nn) == 4:
        net_mask = net_mask[12:]
    return len(nn) == len(cl) and all(nn[i] & net_mask[i] == cl[i] & net_mask[i] for i in range(len(cl)))


def test_the_go_model_matches_what_the_reviewer_proved_on_traefik():
    assert go_contains("::ffff:0:0/96", "192.0.2.1") and go_contains("::ffff:0:0/96", "8.8.8.8")   # every IPv4 client
    assert go_contains("::ffff:10.0.0.0/104", "10.1.2.3") and not go_contains("::ffff:10.0.0.0/104", "192.0.2.1")
    assert go_contains("198.51.100.0/24", "198.51.100.9") and not go_contains("198.51.100.0/24", "198.51.101.9")
    assert not go_contains("2001:db8:100::/48", "192.0.2.1") and go_contains("2001:db8:100::/48", "2001:db8:100::5")


EMBEDDING = ["::ffff:0:0/96", "::ffff:10.0.0.0/104", "::ffff:a00:0/104", "::ffff:198.51.100.0/120", "::ffff:0.0.0.0/96",
             "::ffff:0:0:0/96", "::/96", "::a00:0/104", "64:ff9b::/96", "64:ff9b::a00:0/104", "64:ff9b:1::/48", "64:ff9b:1::/64",
             "2002::/16", "2002:c000:200::/48", "2001::/32", "2001:0:abcd::/48", "::/1", "::ffff:0:0/80", "2000::/3"]


@pytest.mark.parametrize("cidr", EMBEDDING)
@pytest.mark.parametrize("ranges", [None, "moved"])
def test_an_ipv6_range_that_embeds_ipv4_is_refused(cidr, ranges):
    effective, error = private(cidr, nets(MOVED) if ranges else None)
    assert effective is None and "PRIVATE_CLIENT_CIDRS" in error, cidr
    assert S.effective_visibility("sso", True, [cidr], nets(MOVED) if ranges else None)[0] is None


@pytest.mark.parametrize("cidr", ["::ffff:0:0/96", "::ffff:10.0.0.0/104", "::ffff:a00:0/104", "64:ff9b::/96", "2002::/16", "2001::/32", "::/96"])
def test_the_refusal_names_the_ipv4_embedding_and_the_way_out(cidr):
    error = private(cidr, None)[1]
    assert "embeds IPv4" in error and "List the IPv4 network itself" in error
    # honest about which one is the real bypass (Go matches only ::ffff:0:0/96 as IPv4) and which are precautions
    assert "::ffff:0:0/96 is matched by the edge as IPv4" in error and "refused as a precaution" in error
    assert "far more than intended" not in error


def test_every_entry_traefik_would_match_as_ipv4_is_refused():
    """The property behind H1: whatever the spelling, if Go's ClientIP matching admits an IPv4 client
    the validator must not accept the entry (an IPv4 client range is judged by the IPv4 rules instead)."""
    clients = ["192.0.2.1", "198.51.100.9", "8.8.8.8", "10.1.2.3", "172.30.4.4"]
    spellings = EMBEDDING + ["::ffff:192.0.2.0/120", "::ffff:c000:200/120", "::ffff:8.8.0.0/112", "::ffff:0:0/0".replace("/0", "/96")]
    checked = 0
    for cidr in spellings:
        if any(go_contains(cidr, c) for c in clients):
            checked += 1
            assert private(cidr, None)[0] is None and private(cidr, nets(MOVED))[0] is None, cidr
    assert checked >= 6   # the model really did flag the mapped spellings


@pytest.mark.parametrize("cidr", ["2001:db8::/48", "2001:db8:100::/48", "2001:db8:100:5::/64", "2606:4700::/48", "fc00::/7", "fd12:3456::/48"])
def test_ordinary_ipv6_client_ranges_are_still_accepted(cidr):
    assert private(cidr, None) == ("private", None) and private(cidr, nets(MOVED)) == ("private", None)


def test_cli_refuses_a_mapped_entry_that_would_make_a_private_app_public(tmp_path):
    app = write_app(tmp_path)
    for cidr in ("::ffff:0:0/96", "::ffff:10.0.0.0/104"):
        for probe_text in (MOVED, None):
            out = json.loads(run_check(app, cidrs=[cidr], docker_probe=probe_text)["stdout"])
            assert not out["ok"] and "embeds IPv4" in out["errors"][0], (cidr, probe_text is None)


def test_a_per_app_network_another_app_declared_is_refused_even_after_the_pool_moved(tmp_path):
    """The reviewer's case: pool moved to 172.30/16, CIDRS 10.20.0.0/16, another app with APP_SUBNETS 10.20.5.0/24."""
    app = write_app(tmp_path)
    ok = json.loads(run_check(app, cidrs=["10.20.0.0/16"], docker_probe=MOVED)["stdout"])
    assert ok["ok"]                                                         # nothing there yet: accepted
    declared = {"wiki": "10.20.5.0/24"}
    bad = json.loads(run_check(app, cidrs=["10.20.0.0/16"], docker_probe=MOVED, app_subnets=declared)["stdout"])
    assert not bad["ok"] and "10.20.5.0/24" in bad["errors"][0]
    far = json.loads(run_check(app, cidrs=["10.30.0.0/16"], docker_probe=MOVED, app_subnets=declared)["stdout"])
    assert far["ok"]


def test_a_network_that_exists_on_the_manager_is_refused_whatever_made_it():
    live = nets(probe(swarm_pool='["172.30.0.0/16"]', others=['[{"Subnet":"10.20.5.0/24","Gateway":"10.20.5.1"}]',
                                                          '[{"Subnet":"192.168.64.0/20"}]', "null", "[]"]))
    assert "10.20.5.0/24" in live and "192.168.64.0/20" in live
    assert private("10.20.0.0/16", live)[0] is None and private("10.20.5.128/25", live)[0] is None
    assert private("192.168.64.0/24", live)[0] is None
    assert private("10.20.6.0/24", live) == ("private", None)


def test_declared_registry_subnets_count_as_networks_too(tmp_path):
    reg = tmp_path / "networks"
    reg.write_text("SUBNET NETWORK DEFINED IN\n10.99.1.0/24  demo-prod  optional/demo\n")
    app = write_app(tmp_path)
    proc = run([str(app), "--private-cidrs", json.dumps(["10.99.0.0/16"]), "--docker-probe", MOVED, "--registry", str(reg)])
    assert not json.loads(proc.stdout)["ok"] and "10.99.1.0/24" in json.loads(proc.stdout)["errors"][0]
    proc = run([str(app), "--private-cidrs", json.dumps(["10.98.0.0/16"]), "--docker-probe", MOVED, "--registry", str(reg)])
    assert json.loads(proc.stdout)["ok"]


def test_a_home_lan_on_192_168_is_not_refused():
    """Docker reaches 192.168 only after the fifteen 172 blocks and never hands out a range that overlaps a route
    on the host, so the built-in pools do not include it (it was never refused before either)."""
    assert private("192.168.1.0/24", nets(MOVED)) == ("private", None)
    assert private("192.168.0.0/16", nets(MOVED)) == ("private", None)
    assert private("192.168.1.0/24", S.planned_docker_nets("")) == ("private", None)
    assert private("192.168.1.0/24", None) == ("private", None)           # unknown ranges: as on main
    assert "192.168.0.0/16" not in S.DOCKER_LOCAL_DEFAULT_POOLS and "192.168.0.0/16" not in S.planned_docker_nets("")
    assert private("172.20.1.0/24", S.planned_docker_nets(""))[0] is None  # the 172 pools stay refused, as before


def test_the_fixed_fallback_list_is_the_one_main_had():
    assert [str(n) for n in S.UNSAFE_CLIENT_NETS[:2]] == ["10.0.0.0/8", "172.16.0.0/12"]
    for cidr in ("10.0.0.1/32", "172.31.0.0/16", "127.0.0.1/32", "169.254.1.1/32", "::1/128", "fe80::1/128"):
        assert private(cidr, None)[0] is None, cidr
    assert private("192.168.1.0/24", None)[0] == "private" and private("198.51.100.0/24", None)[0] == "private"


# ------------------------------------- review round 2, Medium 1: Traefik can run on ANY manager
MANAGER_B = probe(swarm_pool='["172.30.0.0/16"]', daemon_pools='[{"Base":"10.10.240.0/20","Size":24}]',
                  ingress='[{"Subnet":"172.30.0.0/24","Gateway":"172.30.0.1"}]',
                  gwbridge='[{"Subnet":"172.18.0.0/16","Gateway":"172.18.0.1"}]',
                  bridge='[{"Subnet":"172.17.0.0/16","Gateway":"172.17.0.1"}]',
                  others=['[{"Subnet":"10.10.250.0/24","Gateway":"10.10.250.1"}]'])   # a compose bridge on that node


def managers(*texts, expected=None, actual=None):
    """What the play's join task builds: a header and one section per manager."""
    n = len(texts) if expected is None else expected
    actual = len(texts) if actual is None else actual
    tail = f"\nmanagers_actual={actual}" if actual != "absent" else ""
    return f"managers_expected={n}\n" + "\n=== manager ===\n".join(t.rstrip("\n") + tail if t else t for t in texts)


@pytest.mark.parametrize("cidr", ["10.10.0.0/16", "10.10.250.0/25", "10.10.241.0/24"])
def test_a_range_that_is_free_on_the_probed_manager_but_used_on_another_is_refused(cidr):
    """Traefik may be scheduled on manager B while A was the one probed: B's local bridge and daemon pool count."""
    assert private(cidr, nets(MOVED)) == ("private", None)                            # only A: the loosening
    assert private(cidr, nets(managers(MOVED, MANAGER_B)))[0] is None                 # A and B: refused
    assert private(cidr, nets(managers(MANAGER_B, MOVED)))[0] is None                 # order does not matter
    assert private("10.20.30.0/24", nets(managers(MOVED, MANAGER_B))) == ("private", None)   # a free LAN stays accepted


def test_the_managers_ranges_are_a_union_with_no_duplicates():
    got = nets(managers(MOVED, MANAGER_B, MOVED))
    assert "10.10.250.0/24" in got and "10.10.240.0/20" in got and "172.30.0.0/16" in got
    assert len(got) == len(set(got))
    assert set(nets(MOVED)) <= set(got)


@pytest.mark.parametrize("text", [
    managers(MOVED, "", expected=2),                          # a manager that was unreachable or exited non-zero
    managers(MOVED, "swarm_state=\n"),                         # one that printed nothing usable
    managers(MOVED, MANAGER_B + "network_all=unreadable\n"),   # one with a network it could not read
    managers(MOVED, MANAGER_B, expected=3),                   # fewer sections than managers
    managers(MOVED, expected=2),                              # a manager missing altogether
    "managers_expected=0\n",                                  # no manager at all
    "managers_expected=x\n" + MOVED,
])
def test_any_manager_that_fails_makes_the_whole_probe_unknown(text):
    assert S.docker_nets_from_probe(text) is None


def test_a_single_unmarked_probe_is_still_one_manager():
    assert nets(MOVED) == nets(managers(MOVED))


def test_cli_any_failed_manager_keeps_the_fixed_list_and_says_so(tmp_path):
    app = write_app(tmp_path)
    good = json.loads(run_check(app, cidrs=["10.20.30.0/24"], docker_probe=managers(MOVED, MANAGER_B))["stdout"])
    assert good["ok"] and good["warnings"] == []
    bad = json.loads(run_check(app, cidrs=["10.20.30.0/24"], docker_probe=managers(MOVED, "", expected=2))["stdout"])
    assert not bad["ok"] and "10.0.0.0/8" in bad["errors"][0]                       # the fixed list, as on main
    both = json.loads(run_check(app, cidrs=["10.10.0.0/16"], docker_probe=managers(MOVED, MANAGER_B))["stdout"])
    assert not both["ok"] and "10.10." in both["errors"][0]


def _join_template(env):
    task = tasks_named(env)["Join the managers' probes into the one text the validator reads"]
    return task["set_fact"]["skapp_probe_text"]


def _ansible_join(env, results, tmp_path):
    """Run the play's real join task with real ansible-playbook on mocked probe results (Ansible renders
    with trim_blocks, which a plain jinja2 render does not, and that once glued the sections together)."""
    import shutil
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook is not installed")
    task = dict(tasks_named(env)["Join the managers' probes into the one text the validator reads"])
    out = tmp_path / "joined.json"
    book = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": [
        task, {"name": "write", "copy": {"content": "{{ skapp_probe_text | to_json }}", "dest": str(out)}}]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(book))
    (tmp_path / "vars.json").write_text(json.dumps({"skapp_docker_probe": results}))
    proc = subprocess.run(["ansible-playbook", "-i", "localhost,", str(tmp_path / "play.yml"), "-e", f"@{tmp_path / 'vars.json'}"],
                          capture_output=True, text=True, cwd=tmp_path,
                          env={"PATH": "/usr/bin:/bin:" + str(Path(sys.executable).parent), "HOME": str(tmp_path), "ANSIBLE_LOCAL_TEMP": str(tmp_path / "t"),
                               "ANSIBLE_NOCOLOR": "1", "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False", "ANSIBLE_LOCALHOST_WARNING": "False"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(out.read_text())


def _result(text, rc=0):
    return {"rc": rc, "stdout": text.rstrip("\n")}


@pytest.mark.parametrize("env", ["prod", "staging", "dev"])
def test_every_env_play_reads_every_manager_and_joins_them(env, tmp_path):
    read = tasks_named(env)["Read the address ranges Docker really uses on every manager (read-only, nothing is changed)"]
    assert read["delegate_to"] == "{{ item }}" and read["ignore_unreachable"] is True
    assert "groups[target_manager_group | default('swarm_managers')]" in read["loop"]
    a, b = MOVED + "managers_actual=2\n", MANAGER_B + "managers_actual=2\n"
    tpl = _join_template(env)
    # the fast check: jinja2 the way Ansible configures it (trim_blocks), and the real thing below
    fast = jinja2.Environment(trim_blocks=True).from_string(tpl).render(skapp_docker_probe={"results": [_result(a), _result(b)]})
    assert fast.count("=== manager ===") == 1 and "\n=== manager ===\n" in fast
    text = _ansible_join(env, {"results": [_result(a), _result(b)]}, tmp_path)
    assert text == fast
    assert nets(text) == nets(managers(MOVED, MANAGER_B))
    assert private("10.10.250.0/24", nets(text))[0] is None and private("10.20.30.0/24", nets(text)) == ("private", None)
    three = _ansible_join(env, {"results": [_result(MOVED + "managers_actual=3\n"), _result(b.replace("=2", "=3")),
                                            _result(MOVED + "managers_actual=3\n")]}, tmp_path)
    assert three.count("=== manager ===") == 2 and nets(three)


@pytest.mark.parametrize("bad", [
    {"unreachable": True, "msg": "no route"},          # an unreachable manager has no rc and no stdout
    {"rc": 1, "stdout": "managers_actual=2"},          # a failed one has a non-zero rc
    {"rc": 0},                                          # one that printed nothing
])
def test_the_real_join_of_a_failed_manager_is_unknown(bad, tmp_path):
    good = _result(MOVED + "managers_actual=2\n")
    text = _ansible_join("prod", {"results": [good, bad]}, tmp_path)
    assert text.startswith("managers_expected=2\n") and S.docker_nets_from_probe(text) is None


@pytest.mark.parametrize("empty", [{"results": []}, {}])
def test_the_real_join_of_no_manager_is_unknown_never_an_empty_list(empty, tmp_path):
    assert S.docker_nets_from_probe(_ansible_join("prod", empty, tmp_path)) is None


# review round 3, Low 1: the group the play looped over may miss a manager Docker knows about
@pytest.mark.parametrize("text", [
    managers(MOVED, MANAGER_B, actual=3),          # Docker lists 3 managers, the play read 2
    managers(MOVED, actual=2),                     # the fallback to one host on a 2-manager swarm
    managers(MOVED, MANAGER_B, actual=1),
    managers(MOVED, MANAGER_B, actual="absent"),   # a play that did not print it
    managers(MOVED, MANAGER_B, actual=0),          # docker node ls failed
])
def test_a_manager_missing_from_the_group_makes_the_probe_unknown(text):
    assert S.docker_nets_from_probe(text) is None


def test_managers_that_docker_and_the_group_agree_on_are_merged():
    assert nets(managers(MOVED, MANAGER_B, actual=2)) and nets(managers(MOVED, actual=1))


def test_the_probe_script_prints_how_many_managers_docker_lists(tmp_path):
    script = tasks_named("prod")["Read the address ranges Docker really uses on every manager (read-only, nothing is changed)"]["shell"]
    text = jinja2.Environment().from_string(script).render()
    for n in (1, 3):
        (tmp_path / f"m{n}").mkdir()
        env = {"PATH": f"{fake_docker(tmp_path / f'm{n}', managers=n)}:/usr/bin:/bin"}
        out = subprocess.run(["/bin/bash", "-c", text], capture_output=True, text=True, env=env, check=True).stdout
        assert f"managers_actual={n}" in out
        assert nets(managers(*[out] * n, actual="absent"))      # the script's own line is what the validator checks
        assert S.docker_nets_from_probe(managers(*[out] * (n + 1), actual="absent")) is None


def test_a_planned_range_is_not_described_as_something_already_on_the_host():
    nets_ = S.planned_docker_nets("172.30.0.0/16")
    error = private("172.30.8.0/24", nets_)[1]
    assert "before Docker is installed, will use" in error

"""skapp: the app file schema (app_schema.validate, warnings, effective_visibility) and its
command line. The validator is the one file both the deploy play and sk-estate use."""
import json
import subprocess
import sys

import pytest
import yaml

from skapp_support import FIXTURES, SCHEMA_PATH, container, host, load_schema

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

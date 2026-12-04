"""skapp: what the deploy play renders for an app file, for both kinds and every visibility,
and the secret handling. Facts come from the play's own set_fact tasks (see skapp_support)."""
import json
import re

import pytest
import yaml

from test_compose_templates_schema import VALIDATOR, check_swarm
from skapp_support import ROLE, Deployment, container, host, load_schema, play, tasks_named

CIDRS = ["198.51.100.0/24", "2001:db8:100::/48"]
CHECK = "Refuse an invalid app file"
CMD = "Refuse a command that carries a secret value"
MISSING = "Refuse a missing or empty secret (names only are shown)"
PRIVATE_RULE = "Host(`notes.example.com`) && (ClientIP(`198.51.100.0/24`) || ClientIP(`2001:db8:100::/48`))"
PUBLIC_RULE = "Host(`notes.example.com`)"
VAULT = {"CLOUDFLARED": True, "PRIVATE_CLIENT_CIDRS": CIDRS}

# DESIGN 4.5 visibility mapping: (router rule, middlewares in order)
MAPPING = {
    "public": (PUBLIC_RULE, ["default@file"]),
    "sso": (PUBLIC_RULE, ["default@file", "authentik@file"]),
    "private": (PRIVATE_RULE, ["private-allowlist@file", "default@file"]),
    "private-sso": (PRIVATE_RULE, ["private-allowlist@file", "default@file", "authentik@file"]),
}


def label(dep, key):
    return dep.labels()[f"traefik.http.routers.skapp-notes.{key}"]


# ------------------------------------------------------------ container, all visibilities
@pytest.mark.parametrize("vis", list(MAPPING))
def test_container_router_rule_and_middlewares_follow_the_mapping(tmp_path, vis):
    rule, mws = MAPPING[vis]
    dep = Deployment(tmp_path, container(visibility=vis), VAULT).run()
    assert dep.effective == vis
    assert label(dep, "rule") == rule
    assert label(dep, "middlewares") == ",".join(mws)
    assert label(dep, "entrypoints") == "websecure"
    assert label(dep, "tls") == "true"
    assert label(dep, "tls.certresolver") == "main"


@pytest.mark.parametrize("vis", ["private", "private-sso"])
def test_private_never_yields_a_public_rule(tmp_path, vis):
    for kind_app in (container(visibility=vis), host(name="notes", visibility=vis)):
        dep = Deployment(tmp_path, kind_app, VAULT).run()
        rule = dep.ctx["skapp_rule"]
        # a Host() alone, or any ClientIP-less rule, would be reachable from the internet
        assert "ClientIP(`198.51.100.0/24`)" in rule and "ClientIP(`2001:db8:100::/48`)" in rule
        assert rule.startswith("Host(`notes.example.com`) && (") and rule.endswith("`))")
        assert dep.ctx["skapp_middlewares"][0] == "private-allowlist@file"


def test_private_with_no_cidrs_is_refused_before_anything_renders(tmp_path):
    dep = Deployment(tmp_path, container(visibility="private"), {"CLOUDFLARED": True, "PRIVATE_CLIENT_CIDRS": []})
    assert not dep.check_ok
    with pytest.raises(ValueError, match="PRIVATE_CLIENT_CIDRS"):
        dep.run()


def test_the_private_rule_uses_the_estates_own_cidrs(tmp_path):
    dep = Deployment(tmp_path, container(visibility="private"), {"CLOUDFLARED": True, "PRIVATE_CLIENT_CIDRS": ["203.0.113.0/24"]}).run()
    assert dep.ctx["skapp_rule"] == "Host(`notes.example.com`) && (ClientIP(`203.0.113.0/24`))"


@pytest.mark.parametrize("vis,effective", [("sso", "private-sso"), ("private", "private"), ("private-sso", "private-sso")])
def test_tailnet_only_turns_sso_private_and_never_leaves_a_public_router(tmp_path, vis, effective):
    dep = Deployment(tmp_path, container(visibility=vis), dict(VAULT, TAILNET_ONLY=True)).run()
    assert dep.effective == effective
    assert "ClientIP(" in dep.ctx["skapp_rule"]


def test_tailnet_only_refuses_public(tmp_path):
    dep = Deployment(tmp_path, container(visibility="public"), dict(VAULT, TAILNET_ONLY=True))
    with pytest.raises(ValueError, match="tailnet-only"):
        dep.run()


def test_the_play_refuses_an_invalid_file_with_the_validators_words(tmp_path):
    dep = Deployment(tmp_path, container(image="nginx:latest"), VAULT)
    assert not dep.check_ok
    assert "'latest' is refused" in dep.fail_for(CHECK)


def test_custom_middleware_names_come_from_the_vault(tmp_path):
    vault = dict(VAULT, DEFAULT_MIDDLEWARE="d@file", SSO_MIDDLEWARE="s@file", PRIVATE_MIDDLEWARE="p@file")
    dep = Deployment(tmp_path, container(visibility="private-sso"), vault).run()
    assert label(dep, "middlewares") == "p@file,d@file,s@file"
    assert dep.ctx["skapp_file_middlewares"] == ["p", "d", "s"]


def test_a_middleware_name_that_is_not_a_plain_name_is_refused(tmp_path):
    dep = Deployment(tmp_path, container(), dict(VAULT, SSO_MIDDLEWARE="x@file; rm -rf /")).run()
    assert dep.fail_for("Refuse a middleware name that is not a plain name")


# ------------------------------------------------------------ container wiring
def test_container_wiring(tmp_path):
    dep = Deployment(tmp_path, container(health="/healthz", env={"LOG_LEVEL": "info"}, volumes=["data:/data", "conf:/etc/x:ro"]),
                     VAULT).run()
    doc = dep.compose()
    svc = doc["services"]["app"]
    assert list(doc["services"]) == ["app"]
    assert svc["image"] == container()["image"]
    assert svc["networks"] == ["cloud-public-prod"] and list(doc["networks"]) == ["cloud-public-prod"]
    assert doc["networks"]["cloud-public-prod"] == {"external": True}
    assert svc["environment"] == {"LOG_LEVEL": "info"}
    assert svc["volumes"] == ["/var/data/skapp-prod/notes/data:/data", "/var/data/skapp-prod/notes/conf:/etc/x:ro"]
    assert "ports" not in svc
    deploy = svc["deploy"]
    assert deploy["replicas"] == 1 and deploy["restart_policy"]["condition"] == "any"
    assert "max_attempts" not in deploy["restart_policy"]
    assert deploy["resources"]["limits"] == {"cpus": "0.50", "memory": "512M"}
    labels = dep.labels()
    assert labels["traefik.enable"] == "true"
    assert labels["traefik.swarm.network"] == "cloud-public-prod"
    assert not [k for k in labels if k.startswith("traefik.docker.")]
    assert labels["traefik.http.services.skapp-notes.loadbalancer.server.port"] == "3000"
    assert labels["traefik.http.services.skapp-notes.loadbalancer.healthcheck.path"] == "/healthz"


def test_defaults_overrides_and_no_health_labels_without_health(tmp_path):
    dep = Deployment(tmp_path, container(replicas=0, resources={"cpus": 2, "memory": "2G"}), VAULT).run()
    svc = dep.compose()["services"]["app"]
    assert svc["deploy"]["replicas"] == 0
    assert svc["deploy"]["resources"]["limits"] == {"cpus": "2", "memory": "2G"}
    assert not [k for k in dep.labels() if "healthcheck" in k]
    assert "environment" not in svc and "secrets" not in svc and "volumes" not in svc and "command" not in svc


def test_hostnames_follow_the_flat_or_cluster_scheme(tmp_path):
    flat = Deployment(tmp_path, container(hostname="wiki"), {"CLOUDFLARED": True}).run()
    assert flat.ctx["skapp_fqdn"] == "wiki.example.com"
    nested = Deployment(tmp_path, container(hostname="wiki"), {}).run()
    assert nested.ctx["skapp_fqdn"] == "wiki.web-01.example.com"
    own = Deployment(tmp_path, container(hostname="wiki"), {"CLUSTERNAME": "c2", "DOMAIN": "example.org"}).run()
    assert own.ctx["skapp_fqdn"] == "wiki.c2.example.org"
    dev = Deployment(tmp_path, container(), {"CLOUDFLARED": True}, env="dev").run()
    assert dev.ctx["skapp_fqdn"] == "notes-dev.example.com"
    assert dev.ctx["skapp_router"] == "skapp-notes-dev"


def test_dollar_signs_in_env_and_command_are_escaped_for_compose(tmp_path):
    dep = Deployment(tmp_path, container(env={"PRICE": "a$b"}, command=["sh", "-c", "echo $HOME"]), VAULT).run()
    svc = dep.compose()["services"]["app"]
    assert svc["environment"]["PRICE"] == "a$$b" and svc["command"] == ["sh", "-c", "echo $$HOME"]


def test_odd_characters_in_values_stay_inside_their_yaml_string(tmp_path):
    nasty = 'x"\n  - injected: true\n#'
    dep = Deployment(tmp_path, container(env={"MOTD": nasty}), VAULT).run()
    assert dep.compose()["services"]["app"]["environment"] == {"MOTD": nasty}


def test_the_rendered_image_is_the_app_files_pinned_image(tmp_path):
    for image in ("nginx:1.27.0", "nginx@sha256:" + "e" * 64, container()["image"]):
        dep = Deployment(tmp_path, container(image=image), VAULT).run()
        assert dep.compose()["services"]["app"]["image"] == image
    assert re.search(r'^\s+image: \{\{ a\.image \| to_json \}\}$',
                     (ROLE / "src/stack/skapp.yml.j2").read_text(), re.M)


def test_latest_is_never_rendered(tmp_path):
    for image in ("nginx:latest", "nginx", "nginx:1"):
        dep = Deployment(tmp_path, container(image=image), VAULT)
        assert not dep.check_ok, image
        with pytest.raises(ValueError):
            dep.run()


@pytest.mark.parametrize("vis", list(MAPPING))
@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_the_stack_file_passes_the_framework_compose_and_swarm_checks(tmp_path, vis, env):
    """The generic compose gate (test_compose_templates_schema.py) cannot render this template
    without an app file, so the same two checks run here on real renders."""
    app = container(visibility=vis, health="/up", env={"A": "b"}, volumes=["d:/d"], command=["serve"],
                    secrets=["DB_PASSWORD"], secret_env=True)
    dep = Deployment(tmp_path, app, APP_VAULT, env=env).run()
    doc = dep.compose()
    errors = list(VALIDATOR.iter_errors(doc))
    assert not errors, [e.message for e in errors]
    swarm = []
    check_swarm(doc, swarm)
    assert swarm == []
    assert "max_attempts" not in dep.compose_text()
    assert list(doc["networks"]) == [f"cloud-public-{env}"]


# ------------------------------------------------------------ host kind
@pytest.mark.parametrize("vis", list(MAPPING))
def test_host_route_follows_the_mapping(tmp_path, vis):
    rule, mws = MAPPING[vis]
    dep = Deployment(tmp_path, host(name="notes", port=8080, visibility=vis), VAULT).run()
    doc = dep.route()
    router = doc["http"]["routers"]["skapp-notes"]
    assert router["rule"] == rule and router["middlewares"] == mws
    assert router["entryPoints"] == ["websecure"] and router["tls"] == {"certResolver": "main"}
    assert router["service"] == "skapp-notes"
    assert doc["http"]["services"]["skapp-notes"]["loadBalancer"]["servers"] == [{"url": "http://198.51.100.1:8080"}]


def test_host_route_uses_the_gateway_setting_when_given_and_health(tmp_path):
    dep = Deployment(tmp_path, host(name="notes", health="/up"), dict(VAULT, HOST_GATEWAY="192.0.2.9")).run()
    doc = dep.route()
    svc = doc["http"]["services"]["skapp-notes"]["loadBalancer"]
    assert svc["servers"] == [{"url": "http://192.0.2.9:3000"}]
    assert svc["healthCheck"]["path"] == "/up"


def test_host_route_without_health_has_no_health_check(tmp_path):
    dep = Deployment(tmp_path, host(name="notes"), VAULT).run()
    assert "healthCheck" not in dep.route()["http"]["services"]["skapp-notes"]["loadBalancer"]


def test_the_route_file_is_named_after_the_app_in_skfences_dynamic_dir():
    text = (ROLE / "deploy_skapp-prod.yml").read_text()
    assert "/var/data/config/skfence-{{ env }}/dynamic/skapp-{{ skapp_app }}.yml" in text


# ------------------------------------------------------------ secrets
APP_VAULT = {"CLOUDFLARED": True, "PRIVATE_CLIENT_CIDRS": CIDRS, "apps": {"notes": {"secrets": {"DB_PASSWORD": "test-token-not-real-1", "API_KEY": "test-token-not-real-2"}}}}


def test_secrets_become_versioned_swarm_secrets_read_through_a_file(tmp_path):
    dep = Deployment(tmp_path, container(secrets=["DB_PASSWORD", "API_KEY"]), APP_VAULT).run()
    text, doc = dep.compose_text(), dep.compose()
    assert "test-token-not-real" not in text
    svc = doc["services"]["app"]
    assert svc["environment"] == {"API_KEY_FILE": "/run/secrets/API_KEY", "DB_PASSWORD_FILE": "/run/secrets/DB_PASSWORD"}
    assert svc["secrets"] == [{"source": "DB_PASSWORD", "target": "DB_PASSWORD"}, {"source": "API_KEY", "target": "API_KEY"}]
    for var, sec in doc["secrets"].items():
        assert re.fullmatch(rf"skapp-notes-prod-{var}-[0-9a-f]{{10}}", sec["name"])
        assert sec["file"] == f"/var/data/config/skapp-prod/notes/secrets/{var}"
        assert sec["labels"] == {"skapp.app": "notes", "skapp.env": "prod"}


def test_a_secret_name_changes_with_its_value_and_not_otherwise(tmp_path):
    def name(value):
        vault = {"apps": {"notes": {"secrets": {"DB_PASSWORD": value}}}}
        dep = Deployment(tmp_path, container(secrets=["DB_PASSWORD"]), vault).run()
        return dep.compose()["secrets"]["DB_PASSWORD"]["name"]
    assert name("test-token-not-real-1") == name("test-token-not-real-1")
    assert name("test-token-not-real-1") != name("test-token-not-real-2")
    assert "test-token-not-real" not in name("test-token-not-real-1")


ENV_FILE = "Write the secret_env env file (root only, never logged; the stack file only names it)"


def test_secret_env_is_an_opt_in_that_uses_a_root_only_env_file_not_the_stack_file(tmp_path):
    off = Deployment(tmp_path, container(secrets=["DB_PASSWORD"]), APP_VAULT).run()
    assert "env_file" not in off.compose()["services"]["app"]
    assert "DB_PASSWORD" not in off.compose()["services"]["app"]["environment"]
    on = Deployment(tmp_path, container(secrets=["DB_PASSWORD", "API_KEY"], secret_env=True), APP_VAULT).run()
    svc = on.compose()["services"]["app"]
    assert svc["env_file"] == ["/var/data/config/skapp-prod/notes/secrets.env"]
    assert svc["environment"]["DB_PASSWORD_FILE"] == "/run/secrets/DB_PASSWORD"
    assert "DB_PASSWORD" not in svc["environment"]
    # the pre-pull and skpatch steps read the stack file: it must never hold a value
    assert "test-token-not-real" not in on.compose_text()
    body = on.secret_env_file()
    assert "DB_PASSWORD=test-token-not-real-1\n" in body and "API_KEY=test-token-not-real-2\n" in body
    task = on.tasks[ENV_FILE]
    assert task["no_log"] is True and task["copy"]["mode"] == "0600" and task["copy"]["owner"] == "root"


def test_a_multi_line_secret_is_refused_for_secret_env(tmp_path):
    vault = {"apps": {"notes": {"secrets": {"DB_PASSWORD": "a\nb"}}}}
    dep = Deployment(tmp_path, container(secrets=["DB_PASSWORD"], secret_env=True), vault).run()
    assert dep.fail_for("Refuse a secret value an env file cannot carry (secret_env only)")


def test_no_secret_value_is_in_the_command_or_any_label_by_default(tmp_path):
    dep = Deployment(tmp_path, container(secrets=["DB_PASSWORD"], command=["serve"]), APP_VAULT).run()
    svc = dep.compose()["services"]["app"]
    blob = repr(svc["command"]) + repr(svc["deploy"]) + repr(svc.get("entrypoint"))
    assert "test-token-not-real" not in blob


def test_a_command_that_carries_a_secret_value_is_refused(tmp_path):
    dep = Deployment(tmp_path, container(secrets=["DB_PASSWORD"], command=["serve", "--password", "test-token-not-real-1"]), APP_VAULT).run()
    assert "carries the value of a secret" in dep.fail_for(CMD)
    ok = Deployment(tmp_path, container(secrets=["DB_PASSWORD"], command=["serve"]), APP_VAULT).run()
    assert ok.fail_for(CMD) is None


def test_a_missing_or_empty_secret_is_refused_by_name_only(tmp_path):
    missing = Deployment(tmp_path, container(secrets=["DB_PASSWORD", "OTHER"]), APP_VAULT).run()
    msg = missing.fail_for(MISSING)
    assert msg and "OTHER" in msg and "test-token-not-real" not in msg
    empty = Deployment(tmp_path, container(secrets=["DB_PASSWORD"]),
                       {"apps": {"notes": {"secrets": {"DB_PASSWORD": ""}}}}).run()
    assert empty.fail_for(MISSING)
    assert Deployment(tmp_path, container(secrets=["DB_PASSWORD", "API_KEY"]), APP_VAULT).run().fail_for(MISSING) is None


def test_no_secret_value_reaches_a_shell_command_or_a_logged_task():
    """Values only ever flow into the 0600 secret files (no_log) and, with secret_env, the
    0600 stack file. No shell body, loop label, debug or fail message may mention them."""
    tasks = tasks_named()
    holders = {n for n, t in tasks.items() if "block" not in t and "skapp_secret_values" in yaml.safe_dump(t)}
    assert holders == {
        "Resolve this app's secret values",
        "Refuse a missing or empty secret (names only are shown)",
        "Refuse a command that carries a secret value",
        "Write the app's secret files (root only, never logged)",
        "Refuse a secret value an env file cannot carry (secret_env only)",
        ENV_FILE,
    }
    for name in ("Resolve this app's secret values", "Refuse a command that carries a secret value",
                 "Write the app's secret files (root only, never logged)", ENV_FILE,
                 "Refuse a secret value an env file cannot carry (secret_env only)"):
        assert tasks[name]["no_log"] is True, name
    for name, task in tasks.items():
        body = task.get("shell")
        text = body if isinstance(body, str) else (body or {}).get("cmd", "") if isinstance(body, dict) else ""
        assert "secret_values" not in text and ".apps" not in text, name
    stack = tasks["Render the stack file (it holds no secret value, the pre-pull and skpatch steps read it)"]
    assert stack["ansible.builtin.template"]["mode"] == "0600"
    copy = tasks["Write the app's secret files (root only, never logged)"]["copy"]
    assert copy["mode"] == "0600" and copy["owner"] == "root"


def test_the_secrets_directory_is_root_only():
    task = tasks_named()["Ensure the app's secrets directory exists (root only)"]
    assert task["file"]["mode"] == "0700"


def test_unused_secret_versions_are_removed_after_a_rotation():
    task = tasks_named()["Remove secret versions no service uses any more (a rotation leaves the old one behind)"]
    body = task["shell"]
    assert 'label=skapp.app={{ skapp_def.name }}' in body and 'label=skapp.env={{ env }}' in body
    assert "docker secret rm" in body and "ContainerSpec.Secrets" in body
    # it runs after the deploy, and only on the labels this role sets: never another app's secret
    names = [t["name"] for t in _flat_tasks()]
    assert names.index(task["name"]) > names.index("Deploy the app stack and wait for it to converge")


def _flat_tasks():
    from skapp_support import _walk
    return list(_walk(play()))


# ------------------------------------------------------------ the play itself
def test_absent_removes_the_stack_route_and_secrets_but_not_the_data():
    tasks = tasks_named()
    block = next(t for t in _flat_tasks() if t.get("name", "").startswith("Remove the app"))
    assert "skapp_state | default('present')) == 'absent'" in block["when"]
    text = yaml.safe_dump(block)
    assert "docker stack rm" in text and "docker secret rm" in text
    paths = next(t for t in block["block"] if t["name"].startswith("Remove the app's route file"))["loop"]
    assert paths == ["{{ skapp_route_file }}", "{{ skapp_config_dir }}"]
    assert "/var/data/skapp-" not in yaml.safe_dump(paths)
    assert "Deploy the app" in tasks


def test_the_play_deploys_only_to_the_shared_edge_network_and_never_publishes_a_port():
    text = (ROLE / "deploy_skapp-prod.yml").read_text()
    assert "'name': 'cloud-public-prod'" in text and text.count("'name':") == 1
    assert "ports:" not in (ROLE / "src/stack/skapp.yml.j2").read_text()


def test_env_playbooks_differ_only_in_env_and_network():
    prod = (ROLE / "deploy_skapp-prod.yml").read_text()
    for env, subnet in (("dev", "172.16.202.0/24"), ("staging", "172.16.201.0/24")):
        text = (ROLE / f"deploy_skapp-{env}.yml").read_text()
        norm = text.replace(f"skapp-{env}", "skapp-prod").replace(f"skapp_{env}_networks", "skapp_prod_networks") \
                   .replace(f"cloud-public-{env}", "cloud-public-prod").replace(subnet, "172.16.200.0/24") \
                   .replace(f"env: {env}", "env: prod")
        assert norm == prod, env


def test_inputs_are_validated_before_anything_runs():
    assert_task = tasks_named()["Validate the inputs of this run"]["assert"]
    joined = " ".join(assert_task["that"])
    assert "skapp_app is defined" in joined and "skapp_apps_dir is defined" in joined and "'absent'" in joined


def test_the_play_runs_the_validator_from_its_own_directory():
    cmd = tasks_named()["Validate the app file and decide its effective visibility"]["command"]["argv"]
    assert "{{ playbook_dir }}/app_schema.py" in cmd
    assert (ROLE / "app_schema.py").is_file()
    assert load_schema().validate  # importable without Ansible


def test_no_other_role_is_touched_or_references_skapp():
    """Only skfence may name skapp, and only for its reserved route prefix (SE-01)."""
    ansible = ROLE.parents[1]
    for path in ansible.glob("*/*/deploy_*.yml"):
        if path.parent.name == "skapp":
            continue
        lines = [ln for ln in path.read_text().splitlines() if "skapp" in ln.lower()]
        if path.parent.name == "skfence":
            # the reserved-prefix input (and the comment above it), nothing else
            lines = [ln for ln in lines
                     if not (ln.strip().startswith("#") or ln.strip().startswith("extra_dynamic_reserved_prefixes:"))]
        assert not lines, (path, lines)


def test_only_skapp_uses_the_render_gates_extra_args_files():
    vars_dir = ROLE.parents[2] / "tests" / "render" / "vars"
    assert {p.name.split(".")[0] for p in vars_dir.glob("*.args.yml")} == {"skapp"}


def test_the_default_private_networks_live_only_in_the_roles_defaults_file():
    from skapp_support import default_cidrs
    assert default_cidrs() and all("/" in c for c in default_cidrs())
    text = (ROLE / "deploy_skapp-prod.yml").read_text()
    assert "default(skapp_default_private_cidrs)" in text and "vars/defaults.yml" in text
    assert not hasattr(load_schema(), "DEFAULT_PRIVATE_CIDRS")


# ------------------------------------------------------------ review round: hostnames, defence in depth
DEPTH = "Refuse a visibility the estate's settings would weaken (defence in depth)"


@pytest.mark.parametrize("vis", list(MAPPING))
def test_defence_in_depth_accepts_every_consistent_deployment(tmp_path, vis):
    assert Deployment(tmp_path, container(visibility=vis), VAULT).run().fail_for(DEPTH) is None
    assert Deployment(tmp_path, container(visibility="sso"), dict(VAULT, TAILNET_ONLY=True)).run().fail_for(DEPTH) is None


def test_defence_in_depth_refuses_a_weakened_effective_visibility(tmp_path):
    dep = Deployment(tmp_path, container(visibility="private"), VAULT).run()
    dep.ctx["skapp_effective"] = "sso"
    assert dep.fail_for(DEPTH)
    dep = Deployment(tmp_path, container(visibility="sso"), dict(VAULT, TAILNET_ONLY=True)).run()
    dep.ctx["skapp_effective"] = "sso"
    assert dep.fail_for(DEPTH)
    dep = Deployment(tmp_path, container(visibility="private"), VAULT).run()
    dep.ctx["skapp_rule"] = "Host(`notes.example.com`)"
    assert dep.fail_for(DEPTH)


def test_the_fqdn_comes_from_the_validator(tmp_path):
    assert load_schema().fqdn("wiki", "dev", True, "example.com") == "wiki-dev.example.com"
    assert load_schema().fqdn("wiki", "prod", False, "example.com", "web-01") == "wiki.web-01.example.com"
    text = (ROLE / "deploy_skapp-prod.yml").read_text()
    assert "skapp_fqdn: \"{{ (skapp_check.stdout | from_json).fqdn }}\"" in text


def test_the_middleware_check_reads_only_middlewares_yml():
    body = tasks_named()["Check skfence defines every middleware this app's router names"]["shell"]
    assert '"$dir/middlewares.yml"' in body and '"$dir"/*.yml' not in body


def test_a_gateway_that_is_loopback_or_link_local_is_refused():
    task = tasks_named()["Refuse a gateway that is not an IPv4 address"]["assert"]
    env = __import__("skapp_support")._env(True)
    def ok(addr):
        return all(env.from_string("{{ " + c + " }}").render(skapp_gateway=addr) for c in task["that"])
    assert ok("198.51.100.1") and ok("172.18.0.1")
    for bad in ("127.0.0.1", "169.254.1.1", "0.0.0.0", "::1", "fe80::1", "198.51.100.1\n", "256.1.1.1", "224.0.0.1", "x"):
        assert not ok(bad), bad


def test_skapp_app_must_match_to_the_end_of_the_string():
    cond = tasks_named()["Validate the inputs of this run"]["assert"]["that"][1]
    env = __import__("skapp_support")._env(True)
    assert env.from_string("{{ " + cond + " }}").render(skapp_app="notes")
    assert not env.from_string("{{ " + cond + " }}").render(skapp_app="notes\n")


# ------------------------------------------------------------ review round 2
NOHOST = "Refuse an app that has no usable hostname (no domain, or no cluster name for a nested name)"


def _argv(dep):
    import skapp_support as sup
    env = sup._env(False)
    dep._facts("Resolve the estate's settings")
    task = dep.tasks["Validate the app file and decide its effective visibility"]
    return [env.from_string(a).render(**dep.ctx) for a in task["command"]["argv"]]


def test_a_flat_estate_needs_neither_cluster_name_nor_clustername(tmp_path):
    """CLOUDFLARED true, no cluster_name in the inventory, no skapp.CLUSTERNAME: still valid."""
    dep = Deployment(tmp_path, container(), {"CLOUDFLARED": True}, cluster="")
    dep.ctx.pop("cluster_name")
    argv = _argv(dep)  # StrictUndefined: raises if the play reads an undefined variable
    assert argv[argv.index("--cluster") + 1] == ""


def test_the_check_runs_for_a_flat_estate_without_a_cluster_name(tmp_path):
    import subprocess, sys
    dep = Deployment(tmp_path, container(), {"CLOUDFLARED": True}, cluster="")
    dep.ctx.pop("cluster_name")
    argv = _argv(dep)
    proc = subprocess.run([sys.executable] + argv[1:], capture_output=True, text=True)
    out = json.loads(proc.stdout)
    assert proc.returncode == 0 and out["fqdn"] == "notes.example.com"


def test_a_nested_hostname_without_a_cluster_name_is_refused_not_none(tmp_path):
    dep = Deployment(tmp_path, container(), {}, cluster="").run()
    assert dep.ctx["skapp_fqdn"] is None
    assert dep.fail_for(NOHOST)


def test_an_empty_domain_is_refused_before_a_rule_is_built(tmp_path):
    dep = Deployment(tmp_path, container(), {"CLOUDFLARED": True}, domain="").run()
    assert dep.fail_for(NOHOST)
    ok = Deployment(tmp_path, container(), {"CLOUDFLARED": True}).run()
    assert ok.fail_for(NOHOST) is None


def test_every_volume_source_is_created_before_the_stack_deploys(tmp_path):
    """Stands in for test_bind_mount_sources_created, which only reads src/config."""
    import skapp_support as sup
    app = container(volumes=["data:/data", "conf:/etc/x:ro", "cache.d:/var/cache/x"])
    dep = Deployment(tmp_path, app, VAULT).run()
    sources = {v.split(":")[0] for v in dep.compose()["services"]["app"]["volumes"]}
    task = dep.tasks["Ensure the app's volume directories exist"]
    created = sup._env(True).from_string(task["loop"]).render(**dep.ctx)
    paths = {task["file"]["path"].replace("{{ env }}", "prod").replace("{{ skapp_def.name }}", "notes").replace("{{ item }}", i)
             for i in created}
    assert sources == paths and len(sources) == 3
    assert task["file"]["state"] == "directory"
    names = [t["name"] for t in _flat_tasks()]
    assert names.index(task["name"]) < names.index("Deploy the app stack and wait for it to converge")

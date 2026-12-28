"""sksso `SSO_LABEL`: the one DNS label of the login host (default `sso`).

Unset renders byte-identical to before. Set, every template that names the login host
(router rules, CSRF origins, CapAuth issuer default, deploy script messages) uses it.
"""
import hashlib
import json
import pathlib
import re

import jinja2
import pytest

APP = pathlib.Path(__file__).resolve().parents[1] / "ansible/optional/sksso"
CFG = APP / "src/config/sksso"
FILES = {
    "yml": CFG / "sksso.yml.j2",
    "env": CFG / "sksso.env.j2",
    "capauth": CFG / "capauth-oidc-clients.json.j2",
    "deploy": APP / "src/sksso/deploy.j2",
}


def render(name, env="prod", **over):
    sk = {"CLUSTERNAME": "demo", "DOMAIN": "example.test", "CLOUDFLARED": True, "postgres_user": "u",
          "postgres_password": "p", "authentik_secret_key": "k", "CAPAUTH_CLIENT_SECRET": "s", **over}
    e = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True)
    e.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("yes", "true", "1", "on")
    e.filters["to_json"] = json.dumps
    return e.from_string(FILES[name].read_text()).render(app="sksso", env=env, sksso=sk)


# sha256 of each template rendered with no SSO_LABEL, taken from the templates on origin/main BEFORE
# SSO_LABEL existed (same context as render() above). The unset render must still hash the same.
# The yml digests were re-taken when the default Redis image moved to 8.12.1, and again when Postgres moved
# to 18.7, the dump sidecar digest changed and Redis moved to 8.12.2 (the only lines that changed).
GOLDEN_MAIN = {
    ("yml", "dev"): "ddfd69aa8a0442b837db161fb6d79993137ba66c584f364dee90d538b27c526d",
    ("yml", "staging"): "7b5828e8ef00f1e7d5b5cfa1ad78ab6e8bd7955f09a248daf901289983198a96",
    ("yml", "prod"): "da38edb3377ea3ad6f29d2ee42cb344c26175b3da40be0afd978f2ab4f406b20",
    ("env", "dev"): "63552531a3a0ef0ce755b7f0180c0e2c55c9dde3e4ac59d70f25861334194b9d",
    ("env", "staging"): "29222b1d7a53d0d1fecac34ba982000a9d909de9bf5d9254c4fe4ea7980f556d",
    ("env", "prod"): "e522c0b49ffb066d1752eaf45015cb5092a224b5a728d041c77c0d3ece65220e",
    ("capauth", "dev"): "8066452364855a72513951b1307936eb0f657e7030397ab01a16bb647cf2ed28",
    ("capauth", "staging"): "6279fe54ce3959049d87f8c4f96fe2a9ba968dccfd599bc01a411f4164837c54",
    ("capauth", "prod"): "2ca49c5d661834973911f3ca7af23da1f4af4f0835e58ea58a1dcc7b8e57a424",
    ("deploy", "dev"): "4fa0e87101c0abe48caf0590e9ae8b610faf0256f3f7a730ff97939630552e6f",
    ("deploy", "staging"): "fd6448e99159576e7be335be451f4985d19842e620e8190e1390054a5dab40a8",
    ("deploy", "prod"): "e731bf2b8ad3bec159b3cca8b00be7867a5ee77d75f37af812c7e9c25971db37",
}


@pytest.mark.parametrize("name,env", sorted(GOLDEN_MAIN))
@pytest.mark.parametrize("label", [None, "", "sso"])
def test_unset_empty_or_default_matches_what_main_rendered(name, env, label):
    over = {} if label is None else {"SSO_LABEL": label}
    assert hashlib.sha256(render(name, env, **over).encode()).hexdigest() == GOLDEN_MAIN[(name, env)]


@pytest.mark.parametrize("name", sorted(FILES))
def test_an_empty_label_falls_back_to_sso(name):
    assert render(name, SSO_LABEL="") == render(name)


def test_every_playbook_refuses_a_bad_label():
    rx = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\Z")
    assert rx.match("mylogin") and not rx.match("a.b") and not rx.match("login\n")
    for env in ("dev", "staging", "prod"):
        text = (APP / f"deploy_sksso-{env}.yml").read_text()
        assert "Fail closed on an invalid sksso.SSO_LABEL" in text and "is match('^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\Z')" in text


def test_no_task_or_template_builds_the_login_host_from_a_bare_sso_literal():
    bad = []
    for f in list((APP / "tasks").glob("*.yml")) + list((APP / "src").rglob("*.j2")):
        for n, line in enumerate(f.read_text().splitlines(), 1):
            if re.search(r"""default\('sso' ~|Host\(`sso|https://sso\{|\.\.\.https://sso""", line):
                bad.append(f"{f.name}:{n}")
    assert not bad, bad

@pytest.mark.parametrize("name", sorted(FILES))
@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_unset_or_default_renders_byte_identical(name, env):
    assert render(name, env) == render(name, env, SSO_LABEL="sso")
    assert "sso" in render(name, env)


@pytest.mark.parametrize("name", sorted(FILES))
@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_a_label_replaces_the_login_host_everywhere(name, env):
    out = render(name, env, SSO_LABEL="mylogin")
    suffix = "" if env == "prod" else f"-{env}"
    assert f"mylogin{suffix}." in out
    assert f"`sso{suffix}." not in out and f"//sso{suffix}." not in out and f'"sso{suffix}.' not in out
    assert f"sso{suffix}.example.test" not in out


def test_the_router_rules_carry_the_label():
    out = render("yml", SSO_LABEL="mylogin")
    assert "Host(`mylogin.${BASE_DOMAIN}`)" in out and "Host(`sso." not in out


def test_documented():
    assert "SSO_LABEL" in (APP / "README.md").read_text()


# --- the playbook assert, run through real Ansible (a trailing newline must not slip past `$`) ---

def _label_assert_task(env):
    import yaml

    def walk(tasks):
        for task in tasks or []:
            if task.get("name") == "Fail closed on an invalid sksso.SSO_LABEL":
                return task
            for key in ("block", "rescue", "always"):
                found = walk(task.get(key))
                if found:
                    return found

    for play in yaml.safe_load((APP / f"deploy_sksso-{env}.yml").read_text()):
        found = walk(play.get("tasks")) or walk(play.get("pre_tasks"))
        if found:
            return found
    raise AssertionError("label assert task not found")


def _run_label_assert(tmp_path, env, sksso):
    import os
    import subprocess
    import yaml
    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False,
                                     "tasks": [_label_assert_task(env)]}]))
    extra = tmp_path / "extra.json"
    extra.write_text(json.dumps({"sksso": sksso}))
    return subprocess.run(
        ["ansible-playbook", "-i", "localhost,", "-c", "local", "-e", f"@{extra}", str(play)],
        capture_output=True, text=True, timeout=180,
        env={**os.environ, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_RETRY_FILES_ENABLED": "0"},
    )


needs_ansible = pytest.mark.skipif(__import__("shutil").which("ansible-playbook") is None,
                                   reason="ansible-playbook not installed")


@needs_ansible
@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
@pytest.mark.parametrize("sksso", [{"SSO_LABEL": "login"}, {}, {"SSO_LABEL": ""}, {"SSO_LABEL": None}],
                         ids=["label", "unset", "empty", "null"])
def test_label_assert_passes_for_a_label_and_for_unset_empty_null(tmp_path, env, sksso):
    proc = _run_label_assert(tmp_path, env, sksso)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@needs_ansible
@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
@pytest.mark.parametrize("label", ["login\n", "login\n\n", "a.b", "Login"])
def test_label_assert_refuses_a_trailing_newline_and_bad_labels(tmp_path, env, label):
    proc = _run_label_assert(tmp_path, env, {"SSO_LABEL": label})
    assert proc.returncode != 0, proc.stdout
    assert "must be one lowercase DNS label" in proc.stdout + proc.stderr

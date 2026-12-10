"""An unset cluster name must fail the deploy loudly, never become a literal.

test_hostname_fails_closed.py covers the router Host rules. This file covers
the other places that used to turn "no CLUSTERNAME and no inventory
cluster_name" into a made-up value:

- the URL banner in a few deploy.j2 scripts (`${CLUSTERNAME:-<literal>}`),
- the public URL defaults in the skorch and skseek playbooks
  (`default('<literal>')`), and
- the skhealth alert label (`cluster_name | default('<literal>')`).

The inventory host var fallback (`<svc>.CLUSTERNAME | default(cluster_name)`)
is legitimate and must keep working: an instance that sets cluster_name in its
inventory is explicit. Only the literal is gone.
"""
import pathlib
import re
import shutil
import sys

import jinja2
import pytest
import yaml

V1 = pathlib.Path(__file__).resolve().parents[1]
ANSIBLE = V1 / "ansible"

sys.path.insert(0, str(V1 / "tests" / "render"))
import render_playbooks as rp  # noqa: E402

ENVS = ("dev", "staging", "prod")

# --- repo-wide: no literal cluster name or domain fallback anywhere -------

# The bare variable names only. A lookbehind keeps longer keys out
# (TURN_DOMAIN, COOKIE_DOMAIN, mail_domain and other *_DOMAIN / *_domain
# keys may legitimately default to a literal); a `svc.` prefix still matches.
_NAME = r"(?<![\w-])(?:CLUSTERNAME|CLUSTER_NAME|cluster_name|DOMAIN|domain)"
_LITERAL = r"(['\"])(?!\1)[^'\"]+\1"  # a non-empty quoted string

# ${CLUSTERNAME:-x} / ${DOMAIN-x}; a fallback that renders a Jinja var is fine.
_SHELL_LITERAL = re.compile(r"\$\{(?:CLUSTERNAME|CLUSTER_NAME|DOMAIN)(?::-|-)(?!\{\{)")
# x.CLUSTERNAME | default('x'), domain | d("x"), (x.DOMAIN) | default('x', true)
_JINJA_LITERAL = re.compile(_NAME + r"\s*\)*\s*\|\s*(?:default|d)\(\s*" + _LITERAL)
# x.CLUSTERNAME or 'x'
_OR_LITERAL = re.compile(_NAME + r"\s*\)*\s+or\s+" + _LITERAL)

LITERAL_PATTERNS = {"shell": _SHELL_LITERAL, "jinja": _JINJA_LITERAL, "or": _OR_LITERAL}


def _ansible_files():
    for path in sorted(ANSIBLE.rglob("*")):
        if path.is_file() and path.suffix in (".j2", ".yml", ".yaml", ".sh"):
            yield path


def _scan(pattern, skip_comments):
    bad = []
    for path in _ansible_files():
        for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            if skip_comments and line.strip().startswith("#"):
                continue
            if pattern.search(line):
                bad.append(f"{path.relative_to(ANSIBLE)}:{n}: {line.strip()}")
    return bad


def test_no_shell_fallback_to_a_literal_cluster_name_or_domain():
    bad = _scan(_SHELL_LITERAL, skip_comments=False)
    assert not bad, "shell fallback to a literal cluster name or domain:\n" + "\n".join(bad)


def test_no_jinja_default_to_a_literal_cluster_name_or_domain():
    bad = _scan(_JINJA_LITERAL, skip_comments=True)
    assert not bad, "Jinja default to a literal cluster name or domain:\n" + "\n".join(bad)


def test_no_or_fallback_to_a_literal_cluster_name_or_domain():
    bad = _scan(_OR_LITERAL, skip_comments=True)
    assert not bad, "`or` fallback to a literal cluster name or domain:\n" + "\n".join(bad)


# Each line below is a literal fallback the scan must catch if it came back.
CAUGHT = [
    ("shell", 'echo "https://x.${CLUSTERNAME:-cluster1}.${DOMAIN:-{{ x.DOMAIN }}}"'),
    ("shell", 'echo "https://x.${CLUSTER_NAME-cluster1}"'),
    ("shell", 'echo "https://x.${CLUSTERNAME:-{{ x.CLUSTERNAME }}}.${DOMAIN:-example.com}"'),
    ("shell", 'echo "https://x.${DOMAIN-example.com}"'),
    ("jinja", "host: \"{{ x.CLUSTERNAME | default('cluster1') }}\""),
    ("jinja", "host: \"{{ cluster_name | default(\"cluster1\") }}\""),
    ("jinja", "host: \"{{ cluster_name|d('cluster1') }}\""),
    ("jinja", "host: \"{{ (x.CLUSTERNAME) | default('cluster1', true) }}\""),
    ("jinja", "host: \"{{ x.DOMAIN | default('example.com') }}\""),
    ("jinja", "host: \"{{ domain | default(\"example.com\") }}\""),
    ("jinja", "host: \"{{ domain | d('example.com') }}\""),
    ("or", "host: \"{{ x.CLUSTERNAME or 'cluster1' }}\""),
    ("or", "host: \"{{ cluster_name or \"cluster1\" }}\""),
    ("or", "host: \"{{ (x.DOMAIN | default(domain)) or 'example.com' }}\""),
]

# And these must not trip it: inventory fallbacks, empty defaults and
# unrelated *_DOMAIN keys that legitimately default to a literal.
ALLOWED = [
    'echo "https://x.${CLUSTERNAME:-{{ x.CLUSTERNAME | default(cluster_name) }}}"',
    'echo "https://x.${DOMAIN:-{{ x.DOMAIN | default(domain) }}}"',
    'echo "${TURN_DOMAIN:-turn.example.com}"',
    "host: \"{{ x.CLUSTERNAME | default(cluster_name) }}\"",
    "host: \"{{ x.DOMAIN | default(domain, true) }}\"",
    "host: \"{{ x.CLUSTERNAME | default('') }}\"",
    "host: \"{{ x.TURN_DOMAIN | default('turn.example.com') }}\"",
    "host: \"{{ x.COOKIE_DOMAIN | d('example.com') }}\"",
    "host: \"{{ x.mail_domain | default('example.com') }}\"",
    "host: \"{{ x.SSO_DOMAIN or 'example.com' }}\"",
    "host: \"{{ x.CLUSTERNAME or cluster_name }}\"",
]


@pytest.mark.parametrize("kind,line", CAUGHT, ids=[f"{k}-{i}" for i, (k, _) in enumerate(CAUGHT)])
def test_scan_catches_a_reintroduced_literal(kind, line):
    assert LITERAL_PATTERNS[kind].search(line), line


@pytest.mark.parametrize("line", ALLOWED, ids=[str(i) for i in range(len(ALLOWED))])
def test_scan_allows_inventory_fallbacks_and_other_domain_keys(line):
    hits = [k for k, pat in LITERAL_PATTERNS.items() if pat.search(line)]
    assert not hits, (hits, line)


# --- deploy.j2 URL banners render from the validated var -------------------

BANNERS = ["skport", "skwhoami", "skpulse", "sksync"]


def _banner_line(svc):
    path = ANSIBLE / "optional" / svc / "src" / svc / "deploy.j2"
    lines = [l for l in path.read_text().splitlines() if "${CLUSTERNAME:-" in l]
    assert len(lines) == 1, f"{svc}: expected one URL banner line, got {lines}"
    return lines[0]


def _strict():
    return jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True)


@pytest.mark.parametrize("svc", BANNERS)
def test_banner_fails_with_no_override_and_no_inventory_var(svc):
    with pytest.raises(jinja2.exceptions.UndefinedError):
        _strict().from_string(_banner_line(svc)).render(env="prod", **{svc: {}})


@pytest.mark.parametrize("svc", BANNERS)
def test_banner_renders_from_inventory_vars(svc):
    out = _strict().from_string(_banner_line(svc)).render(
        env="prod", cluster_name="cluster1", domain="example.com", **{svc: {}})
    assert "${CLUSTERNAME:-cluster1}" in out and "${DOMAIN:-example.com}" in out


@pytest.mark.parametrize("svc", BANNERS)
def test_banner_prefers_the_service_override(svc):
    out = _strict().from_string(_banner_line(svc)).render(
        env="prod", cluster_name="cluster1", domain="example.com",
        **{svc: {"CLUSTERNAME": "cluster2", "DOMAIN": "example.org"}})
    assert "${CLUSTERNAME:-cluster2}" in out and "${DOMAIN:-example.org}" in out


# --- skorch / skseek / skhealth assert tasks --------------------------------

ASSERT_NAMES = {
    "skorch": "Fail loudly when the cluster name or domain is not set",
    "skseek": "Fail loudly when the cluster name or domain is not set",
    "skhealth": "Fail loudly when there is no cluster name for the alerts",
}


def _assert_task(svc, env):
    pb = ANSIBLE / "optional" / svc / f"deploy_{svc}-{env}.yml"
    for play in yaml.safe_load(pb.read_text()):
        for task in (play.get("pre_tasks") or []) + (play.get("tasks") or []):
            if task.get("name") == ASSERT_NAMES[svc]:
                return task
    pytest.fail(f"{pb.relative_to(ANSIBLE)} has no task named {ASSERT_NAMES[svc]!r}")


def _holds(task, **ctx):
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined)
    return all(env.compile_expression(cond)(**ctx) for cond in task["assert"]["that"])


@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("svc", ["skorch", "skseek"])
def test_url_defaults_assert_cluster_and_domain(svc, env):
    task = _assert_task(svc, env)
    msg = task["assert"]["fail_msg"]
    assert f"{svc}.CLUSTERNAME" in msg and "cluster_name" in msg
    assert not _holds(task)
    assert not _holds(task, **{svc: {}})
    assert _holds(task, cluster_name="cluster1", domain="example.com")
    assert _holds(task, **{svc: {"CLUSTERNAME": "cluster1", "DOMAIN": "example.com"}})
    assert not _holds(task, cluster_name="cluster1")  # a domain is required too


@pytest.mark.parametrize("env", ENVS)
def test_skhealth_label_asserts_a_cluster_name(env):
    task = _assert_task("skhealth", env)
    assert "cluster_name" in task["assert"]["fail_msg"]
    assert not _holds(task, skh={})
    assert _holds(task, skh={}, cluster_name="cluster1")
    assert _holds(task, skh={"cluster_label": "site-a"})


# --- the same through real Ansible (the render gate's harness) -------------

needs_ansible = pytest.mark.skipif(shutil.which("ansible-playbook") is None,
                                   reason="ansible-playbook not installed")


@pytest.fixture(scope="module")
def work(tmp_path_factory):
    w = tmp_path_factory.mktemp("clustername") / "work"
    shutil.copytree(rp.ANSIBLE, w / "ansible")
    for task_file in (w / "ansible").glob("**/tasks/*.yml"):
        if task_file.name != "select_vault_file.yml":
            rp.rewrite_task_file(task_file)
    return w


def _render(work, tmp_path, monkeypatch, svc, vault_extra=None, inventory=False):
    vars_dir = tmp_path / "vars"
    vars_dir.mkdir()
    for f in rp.VARS.glob(f"{svc}.*"):
        shutil.copy(f, vars_dir / f.name)
    base = vars_dir / f"{svc}.example.yml"
    data = yaml.safe_load(base.read_text())
    data.setdefault(svc, {}).update(vault_extra or {})
    base.write_text(yaml.safe_dump(data))

    real_write_inventory = rp.write_inventory

    def write_inventory(path, target_group):
        real_write_inventory(path, target_group)
        if not inventory:
            inv = yaml.safe_load(path.read_text())
            for host in inv["all"]["hosts"].values():
                host.pop("cluster_name", None)
                host.pop("domain", None)
            path.write_text(yaml.safe_dump(inv))

    monkeypatch.setattr(rp, "write_inventory", write_inventory)
    monkeypatch.setattr(rp, "VARS", vars_dir)
    run = work / f"{svc}-prod-base"
    if run.exists():
        shutil.rmtree(run)
    pb = work / "ansible" / "optional" / svc / f"deploy_{svc}-prod.yml"
    res = rp.run_one(work, "optional", svc, "prod", pb, "base")
    log = (run / "ansible.log").read_text() if (run / "ansible.log").exists() else ""
    return res, log


@needs_ansible
@pytest.mark.parametrize("svc,needle", [
    ("skorch", "skorch needs a cluster name and a domain"),
    ("skseek", "skseek needs a cluster name and a domain"),
    ("skhealth", "skhealth needs a cluster name for its alerts"),
])
def test_real_deploy_fails_loudly_with_no_cluster_name(work, tmp_path, monkeypatch, svc, needle):
    res, log = _render(work, tmp_path, monkeypatch, svc)
    assert res["status"] == "FAIL", res
    assert needle in " ".join(log.split()), log[-3000:]


@needs_ansible
def test_real_skorch_assert_accepts_the_vault_keys_alone(work, tmp_path, monkeypatch):
    """The override path passes the new assert. (The rest of skorch's deploy
    still reads the inventory domain elsewhere, e.g. the portal tile, so the
    run itself is not expected to finish here.)"""
    _, log = _render(work, tmp_path, monkeypatch, "skorch",
                     vault_extra={"CLUSTERNAME": "cluster2", "DOMAIN": "example.org"})
    flat = " ".join(log.split())
    assert "skorch needs a cluster name" not in flat, log[-3000:]
    block = log.split("TASK [Fail loudly when the cluster name or domain is not set]", 1)
    assert len(block) == 2, log[-3000:]
    result = block[1].split("TASK [", 1)[0].lstrip(" *\n")
    assert result.startswith("ok:"), block[1][:500]

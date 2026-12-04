"""skmesh management.json: ReverseProxy trust limited to the Traefik overlay.

NetBird management reads the client address from X-Forwarded-For / X-Real-Ip
only for connections from ReverseProxy.TrustedPeers, and walks
X-Forwarded-For from the right past TrustedHTTPProxies. An empty TrustedPeers
means 0.0.0.0/0 and ::/0 (NetBird v0.79+), and the framework rendered
`TrustedPeers: ["0.0.0.0/0"]`, so any client could claim any address. NetBird's
upgrade notes say to set both lists to the reverse proxy's network. Default:
the cloud-public-<env> subnet from app_networks (the network the Traefik
routers reach management on); skmesh.TRUSTED_PROXIES (list of CIDRs) replaces
it, and the playbooks refuse an empty result or a /0."""
import json
import pathlib
import shutil
import subprocess

import jinja2
import pytest
import yaml

SKMESH = pathlib.Path(__file__).resolve().parents[1] / "ansible/optional/skmesh"
TPL = SKMESH / "src/config/skmesh/management.json.j2"
COMPOSE = SKMESH / "src/config/skmesh/skmesh.yml.j2"
PLAYBOOKS = {e: SKMESH / f"deploy_skmesh-{e}.yml" for e in ("dev", "prod")}
BASE = {"CLUSTERNAME": "demo", "DOMAIN": "example.test", "NETBIRD_DATASTORE_ENC_KEY": "enc", "NETBIRD_RELAY_AUTH_SECRET": "r"}


def _default_networks(env):
    """app_networks exactly as the playbook's default set_fact builds it."""
    for play in yaml.safe_load(PLAYBOOKS[env].read_text()):
        for t in play.get("pre_tasks") or []:
            if "app_networks" in (t.get("set_fact") or {}):
                expr = t["set_fact"]["app_networks"]
                default = expr[expr.index("default(") + len("default("):expr.rindex(")")]
                return yaml.safe_load(default.replace("'", '"'))
    raise AssertionError("no app_networks default")


def _rp(env="prod", app_networks=None, **knobs):
    j = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True)
    nets = _default_networks(env) if app_networks is None else app_networks
    text = j.from_string(TPL.read_text()).render(env=env, app_networks=nets, inventory_hostname="n1", skmesh={**BASE, **knobs})
    return json.loads(text)["ReverseProxy"]


@pytest.mark.parametrize("env,subnet", [("prod", "172.16.200.0/24"), ("dev", "172.16.202.0/24")])
def test_default_trusts_only_the_cloud_public_subnet(env, subnet):
    rp = _rp(env)
    assert rp["TrustedPeers"] == [subnet]
    assert rp["TrustedHTTPProxies"] == [subnet]
    assert rp["TrustedHTTPProxiesCount"] == 0
    assert "0.0.0.0/0" not in rp["TrustedPeers"]


def test_default_matches_the_network_registry():
    registry = (pathlib.Path(__file__).resolve().parents[1] / "ansible/shared/networks").read_text()
    for env in PLAYBOOKS:
        (subnet,) = _rp(env)["TrustedPeers"]
        assert any(line.split()[:2] == [subnet, f"cloud-public-{env}"] for line in registry.splitlines())


def test_traefik_reaches_management_on_cloud_public():
    compose = COMPOSE.read_text()
    assert '"traefik.swarm.network=cloud-public-{{ env }}"' in compose


def test_follows_an_overridden_network_list():
    nets = [{"name": "skmesh-prod", "subnet": "10.20.0.0/24"}, {"name": "cloud-public-prod", "subnet": "10.30.0.0/24"}]
    assert _rp(app_networks=nets)["TrustedPeers"] == ["10.30.0.0/24"]


@pytest.mark.parametrize("value", [["10.9.0.0/16"], ["10.9.0.0/16", "fd00:1::/64"]])
def test_override_replaces_the_default(value):
    rp = _rp(TRUSTED_PROXIES=value)
    assert rp["TrustedPeers"] == value
    assert rp["TrustedHTTPProxies"] == value


@pytest.mark.parametrize("value", [[], None, ""])
def test_empty_override_means_default(value):
    assert _rp(TRUSTED_PROXIES=value)["TrustedPeers"] == ["172.16.200.0/24"]


@pytest.mark.parametrize("env", sorted(PLAYBOOKS))
def test_playbook_validates_before_rendering(env):
    for play in yaml.safe_load(PLAYBOOKS[env].read_text()):
        names = [t.get("name", "") for t in play.get("pre_tasks") or []]
        if "Load selected vault file" in names:
            check = next(i for i, n in enumerate(names) if "TRUSTED_PROXIES" in n)
            nets = next(i for i, n in enumerate(names) if "network variables" in n)
            assert check > nets > names.index("Load selected vault file")
            return
    raise AssertionError("no deploy play")


def _check_task(env="prod"):
    for play in yaml.safe_load(PLAYBOOKS[env].read_text()):
        for t in play.get("pre_tasks") or []:
            if "TRUSTED_PROXIES" in t.get("name", ""):
                return t
    raise AssertionError("no TRUSTED_PROXIES check")


@pytest.mark.skipif(shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed")
@pytest.mark.parametrize("value,nets,ok", [
    (None, "default", True),
    ([], "default", True),
    (["10.9.0.0/16"], "default", True),
    (["10.9.0.1/32", "fd00:1::/64"], "default", True),
    (["10.9.0.0/16"], "no-cloud-public", True),
    (None, "no-cloud-public", False),
    (["0.0.0.0/0"], "default", False),
    (["::/0"], "default", False),
    (["10.9.0.1"], "default", False),
    (["not-a-cidr"], "default", False),
    ("10.9.0.0/16", "default", False),
])
def test_validation_runs_in_ansible(tmp_path, value, nets, ok):
    an = _default_networks("prod")
    if nets == "no-cloud-public":
        an = [n for n in an if not n["name"].startswith("cloud-public")]
    knobs = {} if value is None else {"TRUSTED_PROXIES": value}
    play = [{"hosts": "localhost", "gather_facts": False, "connection": "local",
             "vars": {"env": "prod", "app_networks": an, "skmesh": knobs}, "tasks": [_check_task()]}]
    (tmp_path / "pb.yml").write_text(yaml.safe_dump(play))
    r = subprocess.run(["ansible-playbook", "-i", "localhost,", str(tmp_path / "pb.yml")], capture_output=True, text=True)
    assert (r.returncode == 0) is ok, r.stdout[-2000:]


def test_readme_documents_trust_and_bouncer_failure_modes():
    readme = (SKMESH / "README.md").read_text()
    assert "TRUSTED_PROXIES" in readme and "TrustedPeers" in readme
    assert "The bouncer fails closed: if it is down" not in readme
    assert "BOUNCER_UPDATE_MAX_FAILURE: -1" in readme and "fails open" in readme
    assert "sksec.ALLOWLIST_CIDRS" in readme

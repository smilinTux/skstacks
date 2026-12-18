"""The starter profile examples under templates/config-repo/starter/ parse and
satisfy the DESIGN 4.6 settings schema and the DESIGN 4.5 app field table.

NOTE: `validate_estate` below is a LOCAL COPY of the 4.6 rules, not the code
`sk-estate` runs (that is SE-06a's settings.py). It guards the examples against
the design, not against the tool; point it at the tool's validator once that
lands. The app check is a direct copy of the 4.5 table for the fields the sample uses.
Follow-up: once v1/ansible/optional/skapp/app_schema.py (SE-05) is on main,
switch `validate_app` to `app_schema.validate`.

Run with: python -m pytest -q scripts/tests/test_starter_template.py
"""
from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = REPO_ROOT / "templates" / "config-repo"
STARTER = TEMPLATE / "starter"

CLUSTER_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
APP_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}[a-z0-9]$")
RESERVED_APP_NAMES = {"sso", "traefik", "www", "capauth"}
FRAMEWORK_REF_RE = re.compile(r"^skstacks-v\d+\.\d+\.\d+$")
AUTHENTIK_RE = re.compile(r"^ghcr\.io/goauthentik/server:\d{4}\.\d+\.\d+@sha256:[0-9a-f]{64}$")
IMAGE_DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")
LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")

ESTATE_KEYS = {
    "schema", "domain", "cluster_name", "env", "profile", "hostnames",
    "framework_ref", "vault_password_file", "acme_email", "sso", "cloudflare",
    "tailscale", "ssh", "firewall", "public_address", "private_client_cidrs",
    "swarm", "dashboard", "overrides",
}


def load(path: Path):
    return yaml.safe_load(path.read_text())


def _need(d, key, typ, errs, where):
    if key not in d:
        errs.append(f"{where}{key}: missing")
        return None
    if not isinstance(d[key], typ) or (typ is int and isinstance(d[key], bool)):
        errs.append(f"{where}{key}: expected {typ.__name__}")
        return None
    return d[key]


def validate_estate(d) -> list[str]:
    """DESIGN 4.6 settings schema 1. Empty list means valid."""
    errs: list[str] = []
    if not isinstance(d, dict):
        return ["not a mapping"]
    for k in d:
        if k not in ESTATE_KEYS:
            errs.append(f"{k}: unknown key")
    if d.get("schema") != 1 or isinstance(d.get("schema"), bool):
        errs.append("schema: must be 1")
    domain = _need(d, "domain", str, errs, "")
    if domain is not None and not (domain == domain.lower() and domain.count(".") >= 1
                                   and all(LABEL_RE.match(x) for x in domain.split("."))):
        errs.append("domain: lowercase, at least two labels")
    cn = _need(d, "cluster_name", str, errs, "")
    if cn is not None and not CLUSTER_RE.match(cn):
        errs.append("cluster_name: bad format")
    if d.get("env", "prod") != "prod":
        errs.append("env: only prod")
    profile = d.get("profile", "tunnel")
    if profile not in ("tunnel", "tailnet", "direct"):
        errs.append("profile: tunnel|tailnet|direct")
    hostnames = d.get("hostnames", "flat")
    if hostnames not in ("flat", "cluster"):
        errs.append("hostnames: flat|cluster")
    if profile == "tunnel" and hostnames != "flat":
        errs.append("hostnames: tunnel requires flat")
    ref = d.get("framework_ref")
    if ref is not None and not (isinstance(ref, str) and FRAMEWORK_REF_RE.match(ref)):
        errs.append("framework_ref: a released skstacks-v* tag")
    if "vault_password_file" in d and not (isinstance(d["vault_password_file"], str)
                                           and d["vault_password_file"].startswith("/")):
        errs.append("vault_password_file: absolute path")
    _need(d, "acme_email", str, errs, "")

    sso = d.get("sso")
    if not isinstance(sso, dict):
        errs.append("sso: missing")
    else:
        _need(sso, "admin_email", str, errs, "sso.")
        if "image" in sso and not (isinstance(sso["image"], str) and AUTHENTIK_RE.match(sso["image"])):
            errs.append("sso.image: ghcr.io/goauthentik/server:<ver>@sha256:<digest>")

    cf = d.get("cloudflare", {})
    if cf.get("tunnel_source", "api") not in ("api", "token"):
        errs.append("cloudflare.tunnel_source: api|token")
    if not isinstance(cf.get("account_id", ""), str):
        errs.append("cloudflare.account_id: string")
    if not isinstance(cf.get("dns_proxied", False), bool):
        errs.append("cloudflare.dns_proxied: bool")

    ts = d.get("tailscale", {})
    ts_enabled = ts.get("enabled", profile in ("tunnel", "tailnet"))
    if not isinstance(ts_enabled, bool):
        errs.append("tailscale.enabled: bool")
    if profile == "tailnet" and ts_enabled is not True:
        errs.append("tailscale.enabled: must be true for tailnet")
    if ts.get("login", "authkey") not in ("authkey", "url"):
        errs.append("tailscale.login: authkey|url")
    for k in ("login_server", "hostname"):
        if not isinstance(ts.get(k, ""), str):
            errs.append(f"tailscale.{k}: string")
    if not isinstance(ts.get("accept_dns", False), bool):
        errs.append("tailscale.accept_dns: bool")

    ssh = d.get("ssh", {})
    if not isinstance(ssh.get("tailnet_only", False), bool):
        errs.append("ssh.tailnet_only: bool")
    if ssh.get("tailnet_only") and ts_enabled is not True:
        errs.append("ssh.tailnet_only: requires tailscale.enabled")

    fw = d.get("firewall", {})
    fw_enabled = fw.get("enabled", True)
    if not isinstance(fw_enabled, bool):
        errs.append("firewall.enabled: bool")
    if profile == "tailnet" and fw_enabled is not True:
        errs.append("firewall.enabled: mandatory in tailnet")

    pa = d.get("public_address", {})
    for k in ("ipv4", "ipv6"):
        if not isinstance(pa.get(k, ""), str):
            errs.append(f"public_address.{k}: string")
    if profile == "direct" and not (pa.get("ipv4") or pa.get("ipv6")):
        errs.append("public_address: direct requires an address or auto")

    cidrs = d.get("private_client_cidrs", [])
    if not (isinstance(cidrs, list) and all(isinstance(c, str) for c in cidrs)):
        errs.append("private_client_cidrs: list of string")

    pool = d.get("swarm", {}).get("default_addr_pool", "")
    if not isinstance(pool, str) or (pool and not re.match(r"^[0-9.]+/\d{1,2}$", pool)):
        errs.append("swarm.default_addr_pool: CIDR or empty")

    label = d.get("dashboard", {}).get("label", "traefik")
    if not (isinstance(label, str) and LABEL_RE.match(label)):
        errs.append("dashboard.label: one DNS label")
    if not isinstance(d.get("overrides", {}), dict):
        errs.append("overrides: map")
    return errs


APP_KEYS = {"schema", "name", "kind", "image", "port", "visibility", "hostname", "health",
            "env", "secrets", "secret_env", "volumes", "command", "replicas", "resources"}


def validate_app(d, stem) -> list[str]:
    """DESIGN 4.5 app field table, the fields the sample uses. Empty means valid."""
    errs: list[str] = []
    for k in d:
        if k not in APP_KEYS:
            errs.append(f"{k}: unknown key")
    if d.get("schema", 1) != 1:
        errs.append("schema: must be 1")
    name = d.get("name")
    if not (isinstance(name, str) and APP_NAME_RE.match(name)) or name in RESERVED_APP_NAMES:
        errs.append("name: bad or reserved")
    elif name != stem:
        errs.append("name: must equal the file stem")
    kind = d.get("kind", "container")
    if kind not in ("container", "host"):
        errs.append("kind: container|host")
    image = d.get("image")
    if kind == "container":
        if not isinstance(image, str):
            errs.append("image: required for container")
        else:
            tag = image.split("@")[0].rsplit(":", 1)
            if len(tag) != 2 or "/" in tag[1] or tag[1] == "latest" or re.fullmatch(r"v?\d+", tag[1]):
                errs.append("image: pinned tag required (no latest, no major-only)")
            if not IMAGE_DIGEST_RE.search(image):
                errs.append("image: digest missing")
    elif image is not None:
        errs.append("image: forbidden for host")
    port = d.get("port")
    if not (isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535):
        errs.append("port: 1 to 65535")
    if d.get("visibility", "sso") not in ("sso", "public", "private", "private-sso"):
        errs.append("visibility: bad value")
    host = d.get("hostname", name)
    if not (isinstance(host, str) and LABEL_RE.match(host)):
        errs.append("hostname: one DNS label")
    if "ports" in d:
        errs.append("ports: never accepted")
    return errs


@pytest.fixture
def estate():
    return load(STARTER / "estate.yml.example")


def test_estate_example_is_valid_and_complete(estate):
    assert validate_estate(estate) == []
    assert set(estate) == ESTATE_KEYS - {"private_client_cidrs"}


def test_estate_example_defaults(estate):
    assert estate["schema"] == 1
    assert estate["profile"] == "tunnel" and estate["hostnames"] == "flat"
    assert estate["firewall"]["enabled"] is True
    assert estate["tailscale"]["enabled"] is False  # the Cloudflare door is the default (DESIGN D13)
    assert estate["swarm"]["default_addr_pool"] == ""
    assert "private_client_cidrs" not in estate   # the tool's default applies


@pytest.mark.parametrize("profile", ["tunnel", "tailnet", "direct"])
def test_each_profile_validates(estate, profile):
    e = copy.deepcopy(estate)
    e["profile"] = profile
    if profile == "direct":
        e["tailscale"]["enabled"] = False
        e["public_address"]["ipv4"] = "192.0.2.10"
    if profile == "tailnet":
        e["tailscale"]["enabled"] = True  # required there; the example shows the tunnel default (off)
    assert validate_estate(e) == []


def test_tailnet_requires_firewall(estate):
    e = copy.deepcopy(estate)
    e["profile"] = "tailnet"
    e["firewall"]["enabled"] = False
    assert any("firewall.enabled" in x for x in validate_estate(e))


def test_tailnet_requires_tailscale(estate):
    e = copy.deepcopy(estate)
    e["profile"] = "tailnet"
    e["tailscale"]["enabled"] = False
    assert any("tailscale.enabled" in x for x in validate_estate(e))


def test_tunnel_requires_flat_hostnames(estate):
    e = copy.deepcopy(estate)
    e["hostnames"] = "cluster"
    assert any("tunnel requires flat" in x for x in validate_estate(e))
    e["profile"] = "tailnet"
    e["tailscale"]["enabled"] = True
    assert validate_estate(e) == []


@pytest.mark.parametrize("mutate,needle", [
    (lambda e: e.update(profile="mesh"), "profile"),
    (lambda e: e.update(schema=2), "schema"),
    (lambda e: e.update(env="dev"), "env"),
    (lambda e: e.update(domain="Example"), "domain"),
    (lambda e: e.update(cluster_name="A"), "cluster_name"),
    (lambda e: e.update(framework_ref="main"), "framework_ref"),
    (lambda e: e["sso"].update(image="ghcr.io/goauthentik/server:2026.8.7"), "sso.image"),
    (lambda e: e.pop("acme_email"), "acme_email"),
    (lambda e: e.update(bogus=1), "bogus"),
    (lambda e: e["ssh"].update(tailnet_only=True) or e["tailscale"].update(enabled=False), "ssh.tailnet_only"),
    (lambda e: e["swarm"].update(default_addr_pool="notacidr"), "default_addr_pool"),
])
def test_invalid_estate_is_refused(estate, mutate, needle):
    e = copy.deepcopy(estate)
    mutate(e)
    assert any(needle in x for x in validate_estate(e))


def test_direct_requires_public_address(estate):
    e = copy.deepcopy(estate)
    e["profile"] = "direct"
    e["tailscale"]["enabled"] = False
    assert any("public_address" in x for x in validate_estate(e))


def test_hello_app_is_valid_and_pinned_with_digest():
    app = load(STARTER / "apps" / "hello.yml.example")
    assert validate_app(app, "hello") == []
    assert app["image"] == ("traefik/whoami:v1.12.0@sha256:"
                            "c4717a8d1f0134a7444e24f881160e033991f23027c6c5a9a3f8fd22e70d1d44")
    assert app["port"] == 80 and app["visibility"] == "sso" and app["kind"] == "container"


@pytest.mark.parametrize("image", [
    "traefik/whoami:latest", "traefik/whoami", "traefik/whoami:1",
    "traefik/whoami:v1.12.0",
])
def test_unpinned_app_image_is_refused(image):
    app = load(STARTER / "apps" / "hello.yml.example")
    app["image"] = image
    assert validate_app(app, "hello") != []


def test_app_unknown_key_and_name_stem():
    app = load(STARTER / "apps" / "hello.yml.example")
    assert validate_app({**app, "ports": ["80:80"]}, "hello") != []
    assert validate_app(app, "other") != []


ANSWERS_SHAPE = {
    "domain": None, "cluster_name": None, "profile": None, "hostnames": None,
    "acme_email": None,
    "sso": {"admin_email", "admin_password_file"},
    "cloudflare": {"api_token_file", "acme_token_file", "tunnel_source", "tunnel_token_file"},
    "ssh": {"tailnet_only"},
    "public_address": {"ipv4", "ipv6"},
    "sample_app": None,
}


# The Tailscale add-on block ships commented out (DESIGN D13); uncommented it has exactly these keys.
ANSWERS_TAILSCALE_ADDON = {"enabled", "login", "auth_key_file"}


def test_answers_example_tailscale_block_is_a_commented_add_on():
    text = (STARTER / "answers.yml.example").read_text()
    assert "tailscale" not in load(STARTER / "answers.yml.example")
    block = "\n".join(line[2:] for line in text.splitlines() if line.startswith(("# tailscale:", "#   ")))
    ts = yaml.safe_load(block)["tailscale"]
    assert set(ts) == ANSWERS_TAILSCALE_ADDON and ts["enabled"] is True and ts["login"] == "authkey"


def test_answers_example_shape():
    """Exact key set of the DESIGN 4.7 answers block, nested keys included."""
    a = load(STARTER / "answers.yml.example")
    assert set(a) == set(ANSWERS_SHAPE)
    for k, sub in ANSWERS_SHAPE.items():
        if sub is not None:
            assert set(a[k]) == sub, k
    assert a["profile"] in ("tunnel", "tailnet", "direct")
    assert a["sample_app"] is True
    assert a["cloudflare"]["api_token_file"] != a["cloudflare"]["acme_token_file"]
    flat = yaml.safe_dump(a)
    assert not re.search(r"(?im)^\s*(api_token|acme_token|auth_key|tunnel_token|admin_password):", flat)
    assert validate_estate({
        "schema": 1, "domain": a["domain"], "cluster_name": a["cluster_name"],
        "profile": a["profile"], "hostnames": a["hostnames"],
        "acme_email": a["acme_email"], "sso": {"admin_email": a["sso"]["admin_email"]},
    }) == []


def test_secrets_example_keeps_cloudflare_tokens_separate():
    s = load(STARTER / "secrets.vault-example.yml")
    assert s["cloudflare_api_token"] != s["cloudflare_acme_token"]
    for k in ("cloudflare_api_token", "cloudflare_acme_token", "tailscale_auth_key"):
        assert "not-real" in s[k]
    for k in ("sksso_postgres_password", "sksso_secret_key", "sksso_bootstrap_password",
              "sksso_bootstrap_token"):
        assert "not-a-secret" in s[k]
    assert isinstance(s["skapp"], dict)


def test_inventory_is_single_host_local():
    text = (STARTER / "hosts.example").read_text()
    host_lines = [l for l in text.splitlines() if "ansible_connection" in l]
    assert len(host_lines) == 1 and "ansible_connection=local" in host_lines[0]
    assert "[swarm_managers:children]" in text and "[swarm_workers]" in text


def test_vault_examples_parse_and_separate_tokens():
    got = {}
    for p in sorted((STARTER / "vault-examples").glob("*.vault-example.yml")):
        d = load(p)
        role = p.name.split("-prod")[0]
        assert list(d) == [role], p.name
        got[role] = d[role]
    assert set(got) == {"skfence", "sksec", "sksso", "skdoor", "sktailnet", "skhostfw", "skapp"}
    secrets = load(STARTER / "secrets.vault-example.yml")
    assert got["skfence"]["CLOUDFLARE_DNS_API_TOKEN"] == secrets["cloudflare_acme_token"]
    assert got["skdoor"]["CLOUDFLARE_API_TOKEN"] == secrets["cloudflare_api_token"]
    assert len(got["skfence"]["DROP_FORWARDED_HEADERS"]) == 7
    assert got["skfence"]["SKAPP_ROUTES_ENABLED"] is True
    assert got["sksso"]["placement_use_worker_constraint"] is False
    assert got["sksso"]["IMAGE"] == load(STARTER / "estate.yml.example")["sso"]["image"]


def test_no_vault_yml_example_names_and_no_ciphertext():
    assert not list(STARTER.rglob("*_vault.yml.example"))
    for p in STARTER.rglob("*"):
        if p.is_file():
            assert not p.read_text().startswith("$ANSIBLE_VAULT"), p


def test_multinode_layout_files_present_and_schema_still_one():
    """Presence only; the byte-for-byte check against main is the next test."""
    assert (TEMPLATE / "CONFIG_SCHEMA").read_text().strip() == "1"
    assert (TEMPLATE / "v1" / "ansible" / "shared" / "hosts").is_file()
    assert (TEMPLATE / "v1" / "ansible" / "optional" / "group_vars" / "prod"
            / "skbook-prod_vault.yml.example").is_file()


def test_multinode_layout_matches_origin_main():
    import subprocess
    ref = subprocess.run(["git", "rev-parse", "--verify", "-q", "origin/main"],
                         cwd=REPO_ROOT, capture_output=True)
    if ref.returncode != 0:
        pytest.skip("origin/main not available")
    r = subprocess.run(["git", "diff", "--quiet", "origin/main", "--",
                        "templates/config-repo/v1", "templates/config-repo/CONFIG_SCHEMA"],
                       cwd=REPO_ROOT)
    assert r.returncode == 0, "multi-node template files differ from origin/main"


# One case per 4.6 rule row not exercised above.
@pytest.mark.parametrize("mutate,needle", [
    (lambda e: e.update(hostnames="mesh"), "hostnames"),
    (lambda e: e.update(domain="example"), "domain"),
    (lambda e: e.update(domain=5), "domain"),
    (lambda e: e.update(cluster_name="a"), "cluster_name"),
    (lambda e: e.update(vault_password_file="relative.pass"), "vault_password_file"),
    (lambda e: e["sso"].pop("admin_email"), "sso.admin_email"),
    (lambda e: e["cloudflare"].update(tunnel_source="file"), "tunnel_source"),
    (lambda e: e["cloudflare"].update(account_id=7), "account_id"),
    (lambda e: e["cloudflare"].update(dns_proxied="yes"), "dns_proxied"),
    (lambda e: e["tailscale"].update(enabled="yes"), "tailscale.enabled"),
    (lambda e: e["tailscale"].update(login="qr"), "tailscale.login"),
    (lambda e: e["tailscale"].update(login_server=3), "login_server"),
    (lambda e: e["tailscale"].update(hostname=3), "tailscale.hostname"),
    (lambda e: e["tailscale"].update(accept_dns=1), "accept_dns"),
    (lambda e: e["ssh"].update(tailnet_only="yes"), "tailnet_only"),
    (lambda e: e["firewall"].update(enabled="yes"), "firewall.enabled"),
    (lambda e: e["public_address"].update(ipv4=4), "public_address.ipv4"),
    (lambda e: e.update(private_client_cidrs="x"), "private_client_cidrs"),
    (lambda e: e["dashboard"].update(label="a.b"), "dashboard.label"),
    (lambda e: e.update(overrides=[]), "overrides"),
])
def test_each_46_rule_row_is_enforced(estate, mutate, needle):
    e = copy.deepcopy(estate)
    mutate(e)
    assert any(needle in x for x in validate_estate(e)), validate_estate(e)


def test_direct_accepts_auto_public_address(estate):
    e = copy.deepcopy(estate)
    e.update(profile="direct")
    e["tailscale"]["enabled"] = False
    e["public_address"]["ipv4"] = "auto"
    assert validate_estate(e) == []


def test_optional_keys_may_be_omitted(estate):
    e = {k: estate[k] for k in ("schema", "domain", "cluster_name", "acme_email", "sso")}
    e["sso"] = {"admin_email": estate["sso"]["admin_email"]}
    assert validate_estate(e) == []


def test_template_carries_no_tailnet_literals():
    """No carrier-grade NAT (the IPv4 tailnet block) or IPv6 unique-local address
    anywhere in the starter. Judged by the ipaddress module, not by a literal."""
    import ipaddress
    token = re.compile(r"[0-9a-fA-F:.]{3,}(?:/\d{1,3})?")
    for p in STARTER.rglob("*"):
        if not p.is_file():
            continue
        for m in token.findall(p.read_text()):
            try:
                net = ipaddress.ip_network(m, strict=False)
            except ValueError:
                continue
            if net.version == 4:
                shared = not net.is_private and not net.is_global and not net.is_multicast
                assert not shared, (p, m)
            else:
                assert not net.is_private or net.is_loopback or net.is_link_local, (p, m)

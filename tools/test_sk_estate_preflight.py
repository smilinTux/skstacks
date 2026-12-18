"""preflight checks: one pass test and one fail test for every check id.

The host is a FakeHost (never this machine), Cloudflare is a FakeCF (no
network), documentation address ranges only.
"""
from __future__ import annotations

import ipaddress
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sk_estate_testkit as kit  # noqa: E402
from sk_estate import EstateError, preflight, settings  # noqa: E402
from sk_estate.cloudflare_ro import CloudflareError  # noqa: E402

STARTER = HERE.parent / "templates" / "config-repo" / "starter"
ZONE = {"id": "zone-1", "name": "example.com", "status": "active", "account": {"id": "acct-1"}}


class FakeCF:
    """Records every call; behaviour per token via the shared `plan` dict."""

    plan: dict = {}
    calls: list = []

    def __init__(self, token):
        self.token = token

    def _go(self, op, *a, default=None, **kw):
        FakeCF.calls.append((op, self.token, a, kw))
        v = FakeCF.plan.get((op, self.token), FakeCF.plan.get(op, default))
        if isinstance(v, Exception):
            raise v
        return v

    def verify_token(self, account_id=""):
        if FakeCF.plan.get("account_token") and not account_id:  # an account-owned token fails the user endpoint
            raise CloudflareError("Invalid API Token", 401, (1000,))
        return self._go("verify", account_id, default={"status": "active"})
    def find_zones(self, name): return self._go("zones", name, default=[ZONE])
    def list_dns_records(self, zone_id, name=None, per_page=5): return self._go("dns", zone_id, name=name, default=[])
    def list_tunnels(self, account_id): return self._go("tunnels", account_id, default=[])


@pytest.fixture(autouse=True)
def _reset_cf():
    FakeCF.plan, FakeCF.calls = {}, []


def base_settings(**over):
    raw = yaml.safe_load((STARTER / "estate.yml.example").read_text())
    raw.update(over)
    return settings.normalize(raw)


def make_ctx(s=None, host=None, secrets=None, apps=None):
    # Most checks are exercised with Tailscale on, so its rows run too. The shipped example has it off since
    # SE-27 (the Cloudflare door is the default); test_the_default_example_is_the_cloudflare_door_... covers that.
    s = s or base_settings(tailscale={"enabled": True})
    sec = {"cloudflare_api_token": "test-token-not-real", "cloudflare_acme_token": "test-acme-token-not-real"}
    sec.update(secrets or {})
    return preflight.Context(settings=s, host=host or kit.FakeHost(), load_secrets=lambda: sec,
                             cf_factory=FakeCF, load_apps=lambda: apps or [])


def run(cid, ctx=None):
    ctx = ctx or make_ctx()
    (res,) = preflight.run_checks(ctx, [cid])
    assert res.id == cid
    return res


def test_a_healthy_default_host_passes_everything():
    results = preflight.run_checks(make_ctx())
    assert [r.id for r in results] == list(preflight.CHECKS)
    assert {r.status for r in results} <= {"pass", "skip"}, [(r.id, r.status, r.detail) for r in results if r.status == "fail"]


def test_every_check_id_in_the_design_exists():
    expected = {"os.supported", "arch.supported", "python.version", "host.root", "cpu.count", "ram.total",
                "disk.free", "ports.free", "time.sync", "net.outbound", "net.subnets", "net.tun",
                "docker.existing", "firewall.ufw", "cf.api_token", "cf.acme_token", "cf.zone",
                "cf.tunnel_access", "cf.dns_access", "dns.conflicts", "tailscale.control",
                "apps.private_network"}
    assert set(preflight.CHECKS) == expected


def host(**kw):
    h = kit.FakeHost()
    for k, v in kw.items():
        setattr(h, k, v)
    return h


# (check id, host attribute changes that make it fail, expected status)
HOST_FAILS = [
    ("os.supported", {"release": {"ID": "debian", "VERSION_ID": "12"}}, "fail"),
    ("os.supported", {"release": {"ID": "fedora", "VERSION_ID": "41"}}, "fail"),
    ("arch.supported", {"arch": "armv7l"}, "fail"),
    ("python.version", {"py": (3, 11)}, "fail"),
    ("host.root", {"uid": 1000}, "fail"),
    ("cpu.count", {"cpus": 3}, "warn"),
    ("cpu.count", {"cpus": 1}, "fail"),
    ("ram.total", {"mem_gib": 3.2}, "warn"),
    ("ram.total", {"mem_gib": 2.0}, "fail"),
    ("disk.free", {"disk_gib": 15}, "warn"),
    ("disk.free", {"disk_gib": 5}, "fail"),
    ("ports.free", {"busy_ports": {443}}, "fail"),
    ("time.sync", {"ntp": False}, "fail"),
    ("time.sync", {"ntp": None}, "warn"),
    ("net.outbound", {"unreachable": {"https://ghcr.io/v2/"}}, "fail"),
    ("net.tun", {"tun": False}, "fail"),
    ("docker.existing", {"docker": {"ServerVersion": "24.0.7", "Swarm": {}}}, "fail"),
    ("docker.existing", {"docker": {"ServerVersion": "27.1.0", "Swarm": {"Nodes": 3}}}, "fail"),
    ("docker.existing", {"docker": {"error": "daemon down"}}, "warn"),
    ("firewall.ufw", {"ufw": True}, "warn"),
    ("net.subnets", {"nets_error": True}, "warn"),
    ("tailscale.control", {"unreachable": {"https://controlplane.tailscale.com/"}}, "fail"),
]


@pytest.mark.parametrize("cid,attrs,status", HOST_FAILS, ids=[f"{c}-{s}-{i}" for i, (c, _, s) in enumerate(HOST_FAILS)])
def test_host_check_fails_or_warns(cid, attrs, status):
    res = run(cid, make_ctx(host=host(**attrs)))
    assert res.status == status
    assert res.title and (res.next_action or status == "warn" and cid == "time.sync")


HOST_PASSES = [
    ("os.supported", {"release": {"ID": "ubuntu", "VERSION_ID": "24.04"}}),
    ("os.supported", {"release": {"ID": "debian", "VERSION_ID": "13"}}),
    ("arch.supported", {"arch": "aarch64"}),
    ("python.version", {"py": (3, 13)}),
    ("host.root", {"uid": 0}),
    ("cpu.count", {"cpus": 4}),
    ("ram.total", {"mem_gib": 4.0}),
    ("ram.total", {"mem_gib": 3.6}),
    ("disk.free", {"disk_gib": 20}),
    ("ports.free", {}),
    ("ports.free", {"busy_ports": {80, 443, 8082}, "edge": True}),
    ("time.sync", {"ntp": True}),
    ("net.outbound", {}),
    ("net.subnets", {}),
    ("net.tun", {}),
    ("docker.existing", {"docker": None}),
    ("docker.existing", {"docker": {"ServerVersion": "27.1.0", "Swarm": {"Nodes": 1}}}),
    ("firewall.ufw", {}),
    ("tailscale.control", {}),
]


@pytest.mark.parametrize("cid,attrs", HOST_PASSES, ids=[f"{c}-{i}" for i, (c, _) in enumerate(HOST_PASSES)])
def test_host_check_passes(cid, attrs):
    assert run(cid, make_ctx(host=host(**attrs))).status == "pass"


def test_thresholds_are_the_documented_ones():
    assert preflight.RAM_GIB == (3.5, 3) and preflight.CPUS == (4, 2) and preflight.DISK_GIB == (20, 10)
    assert preflight.PORTS == (80, 443, 8082)


def test_ports_busy_is_named_in_the_evidence():
    res = run("ports.free", make_ctx(host=host(busy_ports={80, 8082})))
    assert res.evidence["ports"] == [80, 8082]


# ---------------------------------------------------------------- outbound --

def test_outbound_probes_the_listed_services_and_tailscale_when_enabled():
    h = kit.FakeHost()
    run("net.outbound", make_ctx(host=h))
    for must in ("registry-1.docker.io", "ghcr.io", "download.docker.com", "github.com", "api.cloudflare.com",
                 "acme-v02.api.letsencrypt.org", "pkgs.tailscale.com", "controlplane.tailscale.com"):
        assert any(must in u for u in h.probed), must


def test_outbound_skips_tailscale_hosts_when_tailscale_is_off_and_names_the_failures():
    s = base_settings(profile="direct", tailscale={"enabled": False}, public_address={"ipv4": "192.0.2.10"})
    h = host(unreachable={"https://api.cloudflare.com/client/v4/"})
    res = run("net.outbound", make_ctx(s, h))
    assert not any("tailscale" in u for u in h.probed)
    assert res.status == "fail" and res.evidence["unreachable"] == ["Cloudflare API"]


def test_a_headscale_login_server_is_probed_instead_of_tailscale_control():
    s = base_settings(tailscale={"enabled": True, "login_server": "https://hs.example.com"})
    h = kit.FakeHost()
    assert run("tailscale.control", make_ctx(s, h)).status == "pass" and h.probed == ["https://hs.example.com"]
    h2 = host(unreachable={"https://hs.example.com"})
    assert run("tailscale.control", make_ctx(s, h2)).status == "fail"


def test_the_default_example_is_the_cloudflare_door_and_probes_no_tailscale_host():
    s = base_settings()  # the shipped estate.yml.example: tunnel, tailscale.enabled false (SE-27)
    assert s["profile"] == "tunnel" and s["tailscale"]["enabled"] is False
    h = host(tun=False)
    ctx = make_ctx(s, h)
    assert run("net.tun", ctx).status == "skip" and run("tailscale.control", ctx).status == "skip"
    assert run("net.outbound", make_ctx(s, h)).status == "pass"
    assert not any("tailscale" in u for u in h.probed)


@pytest.mark.parametrize("vis", ["private", "private-sso"])
def test_a_private_app_without_a_private_network_fails_preflight_with_the_fix(vis):
    s = base_settings()  # Tailscale off, no private_client_cidrs
    res = run("apps.private_network", make_ctx(s, apps=[{"name": "vault", "visibility": vis}, {"name": "blog"}]))
    assert res.status == "fail" and "apps/vault.yml" in res.detail and "blog" not in res.detail
    assert "tailscale.enabled: true" in res.detail and "visibility sso" in res.detail
    assert "app remove" in res.next_action and res.evidence["apps"] == ["vault"]


def test_private_apps_pass_preflight_with_tailscale_or_an_explicit_list():
    apps = [{"name": "vault", "visibility": "private"}]
    assert run("apps.private_network", make_ctx(base_settings(tailscale={"enabled": True}), apps=apps)).status == "pass"
    s = base_settings(private_client_cidrs=["203.0.113.0/24"])
    assert run("apps.private_network", make_ctx(s, apps=apps)).status == "pass"
    assert run("apps.private_network", make_ctx(base_settings(), apps=[{"name": "blog", "visibility": "sso"}])).status == "pass"
    assert run("apps.private_network", make_ctx(base_settings(), apps=[])).status == "pass"


# Every estate shape here passes settings.validate. Preflight must say what `up` says (steps.base.load_apps:
# app_schema.effective_visibility with effective_private_client_cidrs), never a rule of its own.
PRIVATE_CASES = {
    "off, no list": ({}, False),
    "off, explicit empty list": ({"private_client_cidrs": []}, False),
    "on, explicit empty list": ({"tailscale": {"enabled": True}, "private_client_cidrs": []}, False),
    "off, list overlapping the unsafe nets": ({"private_client_cidrs": ["10.0.0.0/8"]}, False),
    "off, list matching every address": ({"private_client_cidrs": ["0.0.0.0/0"]}, False),
    "on, default ranges": ({"tailscale": {"enabled": True}}, True),
    "off, a documentation range": ({"private_client_cidrs": ["203.0.113.0/24"]}, True),
    # SE-18: the Swarm pool the estate plans, not a fixed 10/8, decides what a private rule may list
    "off, a 10.x LAN, default Swarm pool": ({"private_client_cidrs": ["10.20.0.0/16"]}, False),
    "off, a 10.x LAN, Swarm pool moved": ({"private_client_cidrs": ["10.20.0.0/16"], "swarm": {"default_addr_pool": "172.30.0.0/16"}}, True),
    "off, the moved Swarm pool itself": ({"private_client_cidrs": ["172.30.8.0/24"], "swarm": {"default_addr_pool": "172.30.0.0/16"}}, False),
    "off, an IPv4-mapped IPv6 range": ({"private_client_cidrs": ["::ffff:0:0/96"]}, False),
}


@pytest.mark.parametrize("case", sorted(PRIVATE_CASES))
@pytest.mark.parametrize("vis", ["private", "private-sso"])
def test_preflight_and_up_agree_on_every_private_app(case, vis, tmp_path):
    from sk_estate import framework

    over, ok = PRIVATE_CASES[case]
    s = base_settings(**over)
    assert settings.validate({**yaml.safe_load((STARTER / "estate.yml.example").read_text()), **over}) == []
    res = run("apps.private_network", make_ctx(s, apps=[{"name": "vault", "visibility": vis}]))
    _, up_err = framework.effective_visibility(framework.load_app_schema(), vis, False,
                                               settings.effective_private_client_cidrs(s), s["swarm"]["default_addr_pool"])
    assert (up_err is None) is ok
    assert res.status == ("pass" if ok else "fail"), (case, res.detail)
    if not ok:
        assert up_err in res.detail and res.evidence["apps"] == ["vault"] and "app remove" in res.next_action


def test_preflight_reports_a_framework_without_app_rules_instead_of_crashing():
    def broken():
        raise EstateError("app_schema.py is missing", 69, "use a release with the skapp role")
    ctx = make_ctx(apps=[{"name": "vault", "visibility": "private"}])
    ctx.load_schema = broken
    res = run("apps.private_network", ctx)
    assert res.status == "fail" and "missing" in res.detail


def test_tailscale_checks_skip_when_it_is_off():
    s = base_settings(profile="direct", tailscale={"enabled": False}, public_address={"ipv4": "192.0.2.10"})
    ctx = make_ctx(s, host(tun=False))
    assert run("net.tun", ctx).status == "skip" and run("tailscale.control", ctx).status == "skip"


# ----------------------------------------------------------------- subnets --

def subnets(nets, **over):
    over.setdefault("tailscale", {"enabled": True})  # as make_ctx: the private range rule needs a tailnet
    s = base_settings(**over)
    return run("net.subnets", make_ctx(s, host(nets=nets)))


@pytest.mark.parametrize("nets,why", [
    ([("eth0", "172.16.5.0/24")], "172.16.0.0/16"),
    ([("eth0", "10.1.2.0/24")], "10.0.0.0/8"),
    ([("eth1", "172.16.4.0/24"), ("eth0", "198.51.100.0/24")], "172.16.0.0/16"),
])
def test_subnet_clashes_fail(nets, why):
    res = subnets(nets)
    assert res.status == "fail" and why in res.detail and res.evidence["conflicts"]


@pytest.mark.parametrize("net", ["172.17.4.0/24", "172.18.0.0/24"])
def test_overlap_with_docker_bridge_ranges_is_only_a_warning(net):
    res = subnets([("eth0", net), ("eth0", "198.51.100.0/24")])
    assert res.status == "warn" and "Docker" in res.detail


def test_a_hard_clash_beats_a_docker_warning():
    assert subnets([("eth0", "172.17.4.0/24"), ("eth1", "172.16.9.0/24")]).status == "fail"


def test_subnet_in_the_private_client_range_fails_unless_it_is_the_tailnet_interface():
    cidr = settings.TAILNET_CIDRS[0]  # the default range; a carrier-grade NAT address sits inside it
    inside = str(ipaddress.ip_network(cidr).network_address) + "/24"
    assert subnets([("eth0", inside)]).status == "fail"
    assert "private_client_cidrs" in subnets([("eth0", inside)]).detail
    assert subnets([("tailscale0", inside)]).status == "pass"
    # without Tailscale nobody counts as private, so a carrier-grade NAT uplink is no conflict (SE-27 default)
    assert subnets([("eth0", inside)], tailscale={"enabled": False}).status == "pass"


def test_subnet_check_uses_an_explicit_private_client_range():
    s = base_settings(private_client_cidrs=["203.0.113.0/24"])
    bad = run("net.subnets", make_ctx(s, host(nets=[("eth0", "203.0.113.0/24")])))
    ok = run("net.subnets", make_ctx(s, host(nets=[("eth0", "198.51.100.0/24")])))
    assert bad.status == "fail" and ok.status == "pass"


def test_ten_slash_eight_is_fine_when_a_pool_avoids_the_host_range_and_not_when_it_overlaps():
    s = base_settings(swarm={"default_addr_pool": "10.200.0.0/16"})
    assert run("net.subnets", make_ctx(s, host(nets=[("eth0", "10.1.2.0/24")]))).status == "pass"
    res = run("net.subnets", make_ctx(s, host(nets=[("eth0", "10.200.5.0/24")])))
    assert res.status == "fail" and "swarm.default_addr_pool" in res.detail


def test_own_interfaces_default_routes_and_loopback_are_ignored():
    nets = [("lo", "127.0.0.0/8"), ("docker0", "172.17.0.0/16"), ("docker_gwbridge", "172.18.0.0/16"),
            ("br-abc", "172.16.9.0/24"), ("eth0", "0.0.0.0/0"), ("eth0", "198.51.100.0/24"), ("eth0", "fe80::/64"),
            ("eth0", "2001:db8::/64")]
    assert subnets(nets).status == "pass"


def test_ipv6_ranges_do_not_crash_the_overlap_logic():
    assert subnets([("eth0", "2001:db8::/32")]).status == "pass"


def test_direct_without_tailscale_has_no_private_range_to_clash_with():
    s = base_settings(profile="direct", tailscale={"enabled": False}, public_address={"ipv4": "192.0.2.10"})
    cidr = settings.TAILNET_CIDRS[0]
    inside = str(ipaddress.ip_network(cidr).network_address) + "/24"
    assert run("net.subnets", make_ctx(s, host(nets=[("eth0", inside)]))).status == "pass"


# -------------------------------------------------------------- cloudflare --

CF_CHECKS = ["cf.api_token", "cf.acme_token", "cf.zone", "cf.tunnel_access", "cf.dns_access", "dns.conflicts"]


@pytest.mark.parametrize("cid", CF_CHECKS)
def test_cloudflare_checks_pass_on_a_healthy_zone(cid):
    assert run(cid).status == "pass"


def test_api_token_inactive_or_rejected_fails():
    FakeCF.plan[("verify", "test-token-not-real")] = {"status": "disabled"}
    assert run("cf.api_token").status == "fail"
    FakeCF.plan[("verify", "test-token-not-real")] = CloudflareError("Invalid API Token", 401, (1000,))
    res = run("cf.api_token")
    assert res.status == "fail" and "Invalid API Token" in res.detail and "test-token" not in res.detail


def test_api_token_without_zone_read_fails():
    FakeCF.plan[("zones", "test-token-not-real")] = CloudflareError("Authentication error", 403)
    assert run("cf.api_token").status == "fail"


def test_api_token_empty_fails():
    assert run("cf.api_token", make_ctx(secrets={"cloudflare_api_token": ""})).status == "fail"


def test_acme_token_must_differ_from_the_api_token():
    res = run("cf.acme_token", make_ctx(secrets={"cloudflare_acme_token": "test-token-not-real"}))
    assert res.status == "fail" and "differ" in res.title


def test_acme_token_checks_dns_listing_with_its_own_token():
    run("cf.acme_token")
    dns_calls = [c for c in FakeCF.calls if c[0] == "dns"]
    assert dns_calls and dns_calls[0][1] == "test-acme-token-not-real"
    zone_calls = [c for c in FakeCF.calls if c[0] == "zones"]
    assert zone_calls and all(c[1] == "test-token-not-real" for c in zone_calls)  # the ACME token never reads zones


def test_acme_token_that_cannot_list_dns_or_is_inactive_fails():
    FakeCF.plan[("dns", "test-acme-token-not-real")] = CloudflareError("Forbidden", 403)
    assert run("cf.acme_token").status == "fail"
    FakeCF.plan.clear()
    FakeCF.plan[("verify", "test-acme-token-not-real")] = {"status": "expired"}
    assert run("cf.acme_token").status == "fail"


def test_zone_missing_duplicate_or_wrong_account_fails():
    FakeCF.plan["zones"] = []
    assert run("cf.zone").status == "fail"
    FakeCF.plan["zones"] = [ZONE, {**ZONE, "id": "zone-2"}]
    assert run("cf.zone").status == "fail"
    FakeCF.plan["zones"] = [{**ZONE, "status": "pending"}]
    assert run("cf.zone").status == "fail"
    FakeCF.plan["zones"] = [ZONE]
    s = base_settings(cloudflare={"account_id": "b" * 32, "tunnel_source": "api"})
    assert run("cf.zone", make_ctx(s)).status == "fail"


def test_tunnel_access_fails_without_permission_and_is_skipped_for_other_profiles():
    FakeCF.plan["tunnels"] = CloudflareError("Forbidden", 403)
    assert run("cf.tunnel_access").status == "fail"
    for over in ({"profile": "tailnet"}, {"cloudflare": {"tunnel_source": "token"}}):
        assert run("cf.tunnel_access", make_ctx(base_settings(**over))).status == "skip"


def test_tunnel_access_uses_the_configured_account_id():
    s = base_settings(cloudflare={"account_id": "9" * 32, "tunnel_source": "api"})
    run("cf.tunnel_access", make_ctx(s))
    assert [c[2] for c in FakeCF.calls if c[0] == "tunnels"] == [("9" * 32,)]


def test_dns_access_fails_when_records_cannot_be_listed():
    FakeCF.plan[("dns", "test-token-not-real")] = CloudflareError("Forbidden", 403)
    assert run("cf.dns_access").status == "fail"


def test_dns_conflicts_ignore_records_the_kit_owns_and_name_foreign_ones():
    apps = [{"name": "hello", "hostname": "hello"}]
    FakeCF.plan["dns"] = [{"type": "A", "comment": "managed by skdoor skdoor-estate-prod"}]
    assert run("dns.conflicts", make_ctx(apps=apps)).status == "pass"
    FakeCF.plan["dns"] = [{"type": "A", "comment": "managed by skdoor skdoor-other-prod"}]
    assert run("dns.conflicts", make_ctx(apps=apps)).status == "fail"  # another tunnel's record is not ours
    s = base_settings(overrides={"skdoor": {"TUNNEL_NAME": "my-tunnel"}})
    FakeCF.plan["dns"] = [{"type": "A", "comment": "managed by skdoor my-tunnel"}]
    assert run("dns.conflicts", make_ctx(s, apps=apps)).status == "pass"
    FakeCF.plan["dns"] = [{"type": "A", "comment": ""}]
    res = run("dns.conflicts", make_ctx(apps=apps))
    assert res.status == "fail" and "hello.example.com" in res.detail and "sso.example.com" in res.detail
    queried = {c[3]["name"] for c in FakeCF.calls if c[0] == "dns"}
    assert queried == {"sso.example.com", "traefik.example.com", "hello.example.com"}


def test_dns_conflicts_with_adopt_dns_is_only_a_warning():
    FakeCF.plan["dns"] = [{"type": "CNAME"}]
    s = base_settings(overrides={"skdoor": {"ADOPT_DNS": True}})
    assert run("dns.conflicts", make_ctx(s)).status == "warn"


def test_dns_conflicts_use_the_hostname_scheme():
    s = base_settings(profile="tailnet", hostnames="cluster")
    assert "sso.estate.example.com" in preflight.planned_names(make_ctx(s))


def test_planned_names_use_the_sso_label():
    s = base_settings()
    s["sso"]["label"] = "mylogin"
    names = preflight.planned_names(make_ctx(s))
    assert "mylogin.example.com" in names and "sso.example.com" not in names


def test_dns_conflicts_fail_when_an_app_takes_the_login_or_dashboard_host():
    s = base_settings()
    s["sso"]["label"] = "mylogin"
    for label in ("mylogin", "traefik"):
        res = run("dns.conflicts", make_ctx(s, apps=[{"name": "x", "hostname": label}]))
        assert res.status == "fail" and f"{label}.example.com" in res.detail
    assert FakeCF.calls == [] or all(c[0] != "dns" for c in FakeCF.calls)


@pytest.mark.parametrize("cid", CF_CHECKS[:3] + CF_CHECKS[4:])
def test_unreadable_secrets_fail_cleanly(cid):
    def boom():
        raise EstateError("cannot decrypt", 1, "restore the vault password file")
    ctx = make_ctx()
    ctx.load_secrets = boom
    res = run(cid, ctx)
    assert res.status == "fail" and "cannot read the stored secrets" in res.detail


def test_cloudflare_network_failure_is_a_fail_not_a_crash():
    FakeCF.plan["zones"] = CloudflareError("request failed: URLError")
    res = run("cf.zone")
    assert res.status == "fail" and "URLError" in res.detail


def test_no_secret_value_appears_in_any_result():
    FakeCF.plan[("verify", "test-token-not-real")] = CloudflareError("Invalid API Token", 401)
    blob = repr([r.as_dict() for r in preflight.run_checks(make_ctx())])
    assert "test-token-not-real" not in blob and "test-acme-token-not-real" not in blob


# --------------------------------------------------------------- the runner --

def test_only_runs_the_named_checks_in_order_and_unknown_ids_are_64():
    res = preflight.run_checks(make_ctx(), ["os.supported", "arch.supported"])
    assert [r.id for r in res] == ["os.supported", "arch.supported"]
    with pytest.raises(EstateError) as exc:
        preflight.run_checks(make_ctx(), ["nope"])
    assert exc.value.code == 64


def test_a_crashing_check_is_reported_and_does_not_stop_the_others(monkeypatch):
    def bad(ctx):
        raise RuntimeError("boom")
    monkeypatch.setitem(preflight.CHECKS, "os.supported", bad)
    res = preflight.run_checks(make_ctx(), ["os.supported", "arch.supported"])
    assert res[0].status == "fail" and res[1].status == "pass"


def test_summary_counts():
    res = [preflight.CheckResult("a", "pass", "t"), preflight.CheckResult("b", "fail", "t"),
           preflight.CheckResult("c", "skip", "t"), preflight.CheckResult("d", "warn", "t")]
    assert preflight.summarize(res) == {"pass": 1, "warn": 1, "fail": 1, "skip": 1}


def test_load_apps_dir_reads_app_files_and_ignores_bad_ones(tmp_path):
    (tmp_path / "apps").mkdir()
    (tmp_path / "apps" / "hello.yml").write_text("port: 80\nhostname: hi\n")
    (tmp_path / "apps" / "bad.yml").write_text("a: [")
    apps = preflight.load_apps_dir(tmp_path)
    assert apps == [{"port": 80, "hostname": "hi", "name": "hello"}]


# ----------------------------------------------------- real-host parsers ----

def test_parse_os_release_and_meminfo():
    assert preflight.parse_os_release('ID=ubuntu\nVERSION_ID="24.04"\n# c\n') == {"ID": "ubuntu", "VERSION_ID": "24.04"}
    assert preflight.parse_meminfo("MemFree: 1 kB\nMemTotal:       16384000 kB\n") == 16384000 * 1024
    with pytest.raises(ValueError):
        preflight.parse_meminfo("nothing")


def test_parse_ip_json_from_fixtures():
    addr = ('[{"ifname":"eth0","addr_info":[{"local":"198.51.100.7","prefixlen":24},'
            '{"local":"2001:db8::7","prefixlen":64}]},{"ifname":"lo","addr_info":[{"local":"127.0.0.1","prefixlen":8}]}]')
    got = preflight.parse_ip_addr_json(addr)
    assert ("eth0", ipaddress.ip_network("198.51.100.0/24")) in got and ("eth0", ipaddress.ip_network("2001:db8::/64")) in got
    route = '[{"dst":"default","dev":"eth0"},{"dst":"198.51.100.0/24","dev":"eth0"},{"dst":"203.0.113.9","dev":"wg0"}]'
    got = preflight.parse_ip_route_json(route)
    assert got == [("eth0", ipaddress.ip_network("198.51.100.0/24")), ("wg0", ipaddress.ip_network("203.0.113.9/32"))]


def test_account_owned_token_is_verified_with_the_account_id_from_the_zone_lookup():
    FakeCF.plan["account_token"] = True
    assert run("cf.api_token").status == "pass"
    assert ("verify", "test-token-not-real", ("acct-1",), {}) in FakeCF.calls
    assert run("cf.acme_token").status == "pass"


def test_a_malformed_vault_never_leaks_a_secret_into_a_result():
    from sk_estate import vault
    secret = "test-token-not-real-LEAK"
    class V:  # a Vault whose decrypted text is broken YAML with a secret on the bad line
        def view_text(self, path): return f"a: [\ncloudflare_api_token: {secret}: : :\n"
    v = vault.Vault.__new__(vault.Vault)
    v.view_text = V().view_text
    def load():
        return v.load_yaml(Path("secrets.vault.yml"))
    ctx = make_ctx()
    ctx.load_secrets = load
    blob = repr([r.as_dict() for r in preflight.run_checks(ctx)])
    assert secret not in blob and "not valid YAML" in blob


def test_a_crashing_check_reports_only_the_exception_type(monkeypatch):
    def bad(ctx):
        raise RuntimeError("line with test-token-not-real-LEAK")
    monkeypatch.setitem(preflight.CHECKS, "os.supported", bad)
    (res,) = preflight.run_checks(make_ctx(), ["os.supported"])
    assert res.detail == "RuntimeError" and "LEAK" not in repr(res.as_dict())

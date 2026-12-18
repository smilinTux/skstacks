"""`sk-estate doctor`: one pass and one fail per check id, the three headline failures, `--json`, exit codes,
no secret anywhere, and the changes it makes to the host (none that outlive it).

The host is a DoctorWorld (tools/sk_estate_doctor_testkit.py): nothing here touches this machine, Docker,
Cloudflare or a tailnet.
"""
from __future__ import annotations

import fcntl
import ipaddress
import json
import os
import socket
import ssl
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import sk_estate_doctor_testkit as dk  # noqa: E402
import sk_estate_testkit as kit  # noqa: E402
from sk_estate import EstateError, cli, doctor  # noqa: E402
from sk_estate import settings as settings_mod  # noqa: E402
from sk_estate.steps.final import Verify  # noqa: E402

PASS, WARN, FAIL, SKIP = "pass", "warn", "fail", "skip"
ALL_IDS = ["swarm.single_node", "services.replicas", "images.pinned", "pins.framework", "tls.certs", "edge.dashboard_private",
           "gate.sso_up", "gate.closed", "gate.admin_group", "sso.bootstrap_retired", "public.listed", "private.refused_from_tunnel", "private.ingress_clean",
           "private.reachable_tailnet", "tunnel.healthy", "dns.records", "shield.bouncer_live", "shield.ban_enforced",
           "shield.real_ip", "ports.listening", "firewall.active", "ssh.exposure", "host_apps.bind", "secrets.files",
           "time.sync", "disk.free", "backups.status", "backups.last"]


@pytest.fixture
def env(tmp_path, monkeypatch, capsys):
    return dk.install(tmp_path, monkeypatch, capsys)


def test_every_design_check_id_is_registered_once_in_order():
    assert list(doctor.CHECKS) == ALL_IDS


def test_a_healthy_estate_has_no_failure_and_only_the_backup_warning(env):
    res = doctor.run_checks(env.context(), None, env.opts())
    by = {r.id: r.status for r in res}
    assert [k for k, v in by.items() if v == FAIL] == []
    assert [k for k, v in by.items() if v == WARN] == ["backups.status"]
    assert by["public.listed"] == PASS and by["host_apps.bind"] == SKIP


def test_a_healthy_cloudflare_only_estate_passes_or_skips_every_tailnet_row(tmp_path, monkeypatch, capsys):
    """SE-27: the default new estate (tunnel, no tailscale block in the answers) has no tailnet at all."""
    e = dk.install(tmp_path, monkeypatch, capsys, tailscale={})
    p = e.inst / "estate.yml"
    d = yaml.safe_load(p.read_text())
    d.pop("private_client_cidrs", None)
    p.write_text(yaml.safe_dump(d, sort_keys=False))
    assert e.settings()["tailscale"]["enabled"] is False
    res = doctor.run_checks(e.context(), None, e.opts())
    by = {r.id: r for r in res}
    assert [k for k, r in by.items() if r.status == FAIL] == []
    assert [k for k, r in by.items() if r.status == WARN] == ["backups.status"]
    assert by["private.reachable_tailnet"].status == SKIP and "Tailscale is off" in by["private.reachable_tailnet"].title
    assert by["private.refused_from_tunnel"].status == SKIP  # the dashboard is behind the gate, not private
    assert by["edge.dashboard_private"].status == PASS and by["ssh.exposure"].status == PASS
    assert by["private.ingress_clean"].status == PASS
    e.world.curl_override["traefik.example.com"] = (200, "")  # an open dashboard is still caught
    assert e.run("edge.dashboard_private").status == FAIL


def test_the_dashboard_check_probes_the_dashboard_path_not_the_root(tmp_path, monkeypatch, capsys):
    """SE-27 F5: the dashboard routers match only /api and /dashboard/, so `/` is a 404 even when gated."""
    e = dk.install(tmp_path, monkeypatch, capsys, tailscale={})
    e.world.curl_override[("traefik.example.com", "/")] = (404, "")
    e.world.curl_override[("traefik.example.com", "/dashboard/")] = (302, "https://sso.example.com/application/o/authorize/")
    r = e.run("edge.dashboard_private")
    assert r.status == PASS
    e.world.curl_override[("traefik.example.com", "/dashboard/")] = (302, "https://elsewhere.example.net/")
    assert e.run("edge.dashboard_private").status == FAIL
    e.world.curl_override[("traefik.example.com", "/dashboard/")] = (200, "")
    assert e.run("edge.dashboard_private").status == FAIL


# ------------------------------------------------- SSO bootstrap settings --

def test_sso_bootstrap_retired_passes_when_the_specs_carry_none(env):
    r = env.run("sso.bootstrap_retired")
    assert r.status == PASS


def test_sso_bootstrap_retired_warns_by_name_and_never_prints_a_value(env):
    env.world.service_env["sksso-prod_worker"] = ["TZ=UTC", "AUTHENTIK_BOOTSTRAP_TOKEN=live-token-value-not-real",
                                                  "AUTHENTIK_BOOTSTRAP_PASSWORD=live-password-value-not-real"]
    env.world.service_env["sksso-prod_server"] = ["AUTHENTIK_BOOTSTRAP_TOKEN=live-token-value-not-real"]
    r = env.run("sso.bootstrap_retired")
    assert r.status == WARN
    assert "sksso-prod_worker has AUTHENTIK_BOOTSTRAP_PASSWORD, AUTHENTIK_BOOTSTRAP_TOKEN" in r.detail
    assert "sksso-prod_server has AUTHENTIK_BOOTSTRAP_TOKEN" in r.detail
    assert "BOOTSTRAP_RETIRED" in (r.next_action or "")
    assert "value-not-real" not in json.dumps(r.__dict__, default=str)


def test_sso_bootstrap_retired_keeps_warning_while_the_token_object_exists(env):
    env.world.bootstrap_token_rows = 1
    r = env.run("sso.bootstrap_retired")
    assert r.status == WARN and "token still exists" in r.title and "retire-bootstrap-token" in (r.next_action or "")
    argv, stdin = env.world.token_queries[-1]
    assert "Bearer" in stdin and "@-" in argv
    assert stdin.split("Bearer ")[1].strip() not in " ".join(argv)       # the token is on stdin, not in argv
    env.world.bootstrap_token_rows = 0
    assert env.run("sso.bootstrap_retired").status == PASS


def test_sso_bootstrap_retired_degrades_when_the_api_does_not_answer(env):
    env.world.token_api_up = False
    r = env.run("sso.bootstrap_retired")
    assert r.status == SKIP and "not checked" in r.title
    env.world.service_env["sksso-prod_worker"] = ["AUTHENTIK_BOOTSTRAP_TOKEN=x-not-real"]
    assert env.run("sso.bootstrap_retired").status == WARN


def _with_bundle(env, path="/etc/sk-estate/ca.pem", create=True):
    if create:
        f = env.host / path.lstrip("/")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("-----BEGIN CERTIFICATE-----\n")
    ctx = env.context()
    ctx.secrets()
    ctx.settings["tls"] = {"ca_bundle": path}
    return ctx


def _bootstrap(ctx, env):
    return doctor.CHECKS["sso.bootstrap_retired"](ctx, env.opts())


def test_sso_api_query_uses_cacert_with_the_configured_bundle_and_never_k(env):
    ctx = _with_bundle(env)
    assert _bootstrap(ctx, env).status == PASS
    argv, stdin = env.world.token_queries[-1]
    assert argv[argv.index("--cacert") + 1] == "/etc/sk-estate/ca.pem"
    assert "-k" not in argv and "--insecure" not in argv
    assert "--resolve" in argv and argv[argv.index("--resolve") + 1].endswith(":443:127.0.0.1")
    assert "@-" in argv and stdin.split("Bearer ")[1].strip() not in " ".join(argv)


def test_sso_api_query_without_a_bundle_uses_the_system_store_and_keeps_the_skip(env):
    env.world.bootstrap_token_rows = 0
    assert env.run("sso.bootstrap_retired").status == PASS
    argv, _ = env.world.token_queries[-1]
    assert "--cacert" not in argv and "-k" not in argv and "--insecure" not in argv
    env.world.token_api_rc = 60
    r = env.run("sso.bootstrap_retired")
    assert r.status == SKIP and "tls.ca_bundle" in r.detail


def test_sso_bootstrap_retired_fails_naming_the_setting_when_the_bundle_file_is_missing(env):
    ctx = _with_bundle(env, "/etc/sk-estate/absent.pem", create=False)
    before = len(getattr(env.world, "token_queries", []))
    r = _bootstrap(ctx, env)
    assert r.status == FAIL and "tls.ca_bundle" in r.detail and "/etc/sk-estate/absent.pem" in r.detail
    assert len(getattr(env.world, "token_queries", [])) == before          # no request, so no token left the host


def test_sso_bootstrap_retired_fails_when_the_bundle_does_not_verify_the_edge(env):
    ctx = _with_bundle(env)
    env.world.token_api_rc = 60
    r = _bootstrap(ctx, env)
    assert r.status == FAIL and "verification" in r.detail and "tls.ca_bundle" in r.detail


def test_broken_bundle_does_not_hide_a_bootstrap_secret_still_deployed(env):
    env.world.service_env["sksso-prod_worker"] = ["AUTHENTIK_BOOTSTRAP_TOKEN=x-not-real"]
    ctx = _with_bundle(env, "/etc/sk-estate/absent.pem", create=False)
    r = _bootstrap(ctx, env)
    assert r.status == FAIL and "sksso-prod_worker has AUTHENTIK_BOOTSTRAP_TOKEN" in r.detail
    assert "x-not-real" not in r.detail


def test_curl_exit_60_names_the_bundle_path(env):
    ctx = _with_bundle(env)
    env.world.token_api_rc = 60
    assert "did not verify against /etc/sk-estate/ca.pem" in _bootstrap(ctx, env).detail


def test_other_curl_failure_with_a_bundle_does_not_blame_the_system_store(env):
    ctx = _with_bundle(env)
    env.world.token_api_up = False
    r = _bootstrap(ctx, env)
    assert r.status == SKIP and "system trust store" not in r.detail and "set tls.ca_bundle" not in r.detail
    assert "tls.ca_bundle" in r.detail


def test_sso_bootstrap_retired_fails_when_curl_cannot_read_the_bundle(env):
    ctx = _with_bundle(env)
    env.world.token_api_rc = 77
    r = _bootstrap(ctx, env)
    assert r.status == FAIL and "tls.ca_bundle" in r.detail


def test_doctor_never_asks_curl_to_skip_verification_for_the_sso_api():
    import re
    src = Path(doctor.__file__).read_text()
    start = src.index("def bootstrap_token_exists")
    body = src[start:src.index("def check_bootstrap_retired")]
    argv_lines = [l for l in body.splitlines() if "argv" in l or '"curl"' in l or "--cacert" in l]
    assert argv_lines and not any(re.search(r'"(-k|--insecure)"', l) for l in argv_lines)
    assert '"--cacert"' in body


def test_sso_bootstrap_retired_is_skipped_when_sso_is_not_running(env):
    for n in [n for n in env.world.services if n.startswith("sksso-prod_")]:
        del env.world.services[n]
    assert env.run("sso.bootstrap_retired").status == SKIP


# ---------------------------------------------------------- swarm, services --

def test_swarm_single_node(env):
    assert env.run("swarm.single_node").status == PASS
    env.world.swarm = "inactive"
    assert env.run("swarm.single_node").status == FAIL


def test_services_replicas(env):
    assert env.run("services.replicas").status == PASS
    env.world.services["sksso-prod_server"] = (0, 1)
    r = env.run("services.replicas")
    assert r.status == FAIL and "sksso-prod_server 0/1" in r.detail
    env.world.services["sksso-prod_server"] = (1, 1)
    del env.world.services["sksec-prod_crowdsec"]
    r = env.run("services.replicas")
    assert r.status == FAIL and "missing: sksec-prod_crowdsec" in r.detail
    env.world.services.clear()
    assert env.run("services.replicas").status == FAIL


def test_a_missing_app_service_fails_services_replicas(env):
    del env.world.services["skapp-hello-prod_app"]
    assert env.run("services.replicas").status == FAIL


# ------------------------------------------------------------- image pins --

def test_images_pinned_passes_on_pins_and_exempts_local_error_pages_images(env):
    assert env.run("images.pinned").status == PASS
    env.world.images["skfence-prod_traefik"] = "traefik:v3.1.2"  # an exact version without a digest is the framework rule
    env.world.images["skfence-prod_error-pages"] = "skfence-prod-error-pages:latest"
    env.world.services["skfence-prod_error-pages"] = (1, 1)
    assert env.run("images.pinned").status == PASS


@pytest.mark.parametrize("image", ["traefik:latest", "traefik", "traefik:v3", "postgres:16", "redis:alpine", "traefik:stable"])
def test_images_pinned_fails_on_a_floating_tag(env, image):
    env.world.images["skfence-prod_traefik"] = image
    r = env.run("images.pinned")
    assert r.status == FAIL and "skfence-prod_traefik" in r.detail


def test_images_pinned_fails_when_the_images_cannot_be_read(env):
    env.world.images.clear()
    orig = env.world._docker

    def broken(a, e, i):
        return dk.Proc(1, "", "no") if a[1:3] == ["service", "inspect"] else orig(a, e, i)

    env.mp.setattr(env.world, "_docker", broken)
    assert env.run("images.pinned").status == FAIL


DIGEST = "@sha256:" + "c" * 64


@pytest.mark.parametrize("image", ["traefik:latest" + DIGEST, "postgres:16" + DIGEST, "redis:alpine" + DIGEST])
def test_a_floating_tag_with_a_digest_is_still_floating(env, image):
    """`docker service update --image traefik:latest` makes Swarm store traefik:latest@sha256:..."""
    assert doctor.image_is_pinned(image) is False
    env.world.images["skfence-prod_traefik"] = image
    r = env.run("images.pinned")
    assert r.status == FAIL and "skfence-prod_traefik" in r.detail


@pytest.mark.parametrize("image", ["traefik" + DIGEST, "traefik:v3.1.2" + DIGEST, "ghcr.io/o/i:2026.8.7" + DIGEST])
def test_a_digest_with_an_exact_tag_or_no_tag_is_pinned(env, image):
    assert doctor.image_is_pinned(image) is True
    env.world.images["skfence-prod_traefik"] = image
    assert env.run("images.pinned").status == PASS


def test_only_the_frameworks_own_error_pages_images_are_exempt():
    assert doctor.image_is_pinned("skfence-prod-error-pages:latest") is True
    for image in ("evil/skfence-prod-error-pages:latest", "ghcr.io/x/y-error-pages:latest", "registry.example/error-pages-thing:latest",
                  "x-error-pages-y:latest"):
        assert doctor.image_is_pinned(image) is False, image


def test_the_pin_predicate_matches_the_frameworks_own_test_over_every_real_image():
    """Every image the framework deploys, as it is and with a digest added. The one intended difference from
    test_no_latest_images.py: there a digest makes any tag pinned; here a floating tag stays floating."""
    sys.path.insert(0, str(HERE.parent / "v1" / "tests"))
    import test_no_latest_images as fw  # noqa: PLC0415
    import subprocess
    res = subprocess.run([sys.executable, str(fw.SCRIPT), str(fw.REPO_ROOT)], capture_output=True, text=True)
    assert res.returncode == 0, f"list_images.py exited {res.returncode}: {res.stderr[-1500:]}"  # e.g. jinja2 missing in CI
    rows = {}
    for line in res.stdout.splitlines():
        services, image = line.split("\t")
        rows[image] = services
    assert len(rows) > 50

    def expected(im):
        if "@" in im:
            base = im.split("@")[0]
            return True if ":" not in base.rsplit("/", 1)[-1] else fw._is_pinned(base)
        return fw._is_pinned(im) or fw._is_locally_built(im)

    bad = []
    for im in rows:
        if "<" in im or "{" in im:
            continue  # an unresolved template, never a live service image
        for v in (im, im if "@" in im else im + DIGEST):
            if doctor.image_is_pinned(v) != expected(v):
                bad.append(v)
    assert bad == []


def test_images_pinned_warns_when_no_service_runs(env):
    env.world.services.clear()
    assert env.run("images.pinned").status == WARN


# ---------------------------------------------------------- framework pin --

def test_framework_pin(env):
    assert env.run("pins.framework").status == PASS
    env.world.git_head = "bbbb2222"
    r = env.run("pins.framework")
    assert r.status == FAIL and dk.REF in r.title
    env.world.git_head = "aaaa1111"
    import shutil
    shutil.rmtree(env.inst / "framework")
    assert env.run("pins.framework").status == FAIL


# --------------------------------------------------------------------- tls --

def test_tls_certs(env):
    assert env.run("tls.certs").status == PASS
    r = env.run("tls.certs", tls=lambda h: {"ok": False, "reason": "self-signed certificate", "days_left": None})
    assert r.status == FAIL and "self-signed" in r.detail and "sso.example.com" in r.detail
    r = env.run("tls.certs", tls=lambda h: {"ok": True, "reason": "", "days_left": 14.0})
    assert r.status == FAIL and "14 day" in r.detail
    r = env.run("tls.certs", tls=lambda h: {"ok": True, "reason": "", "days_left": 14.5})
    assert r.status == PASS


def test_tls_probe_reports_a_refusal_and_a_verification_failure_without_a_network(monkeypatch):
    def refuse(*a, **k):
        raise ConnectionRefusedError()

    monkeypatch.setattr(socket, "create_connection", refuse)
    res = doctor.tls_probe("sso.example.com")
    assert res["ok"] is False and res["reason"] == "ConnectionRefusedError"

    class FakeSock:
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def bad_wrap(self, sock, server_hostname=None, **k):
        exc = ssl.SSLCertVerificationError(1, "x")
        exc.verify_message = "self-signed certificate"
        raise exc

    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: FakeSock())
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", bad_wrap)
    res = doctor.tls_probe("sso.example.com")
    assert res["ok"] is False and res["reason"] == "self-signed certificate"


# ------------------------------------------------------------- the gate ----

def test_dashboard_is_private(env):
    assert env.run("edge.dashboard_private").status == PASS
    env.world.curl_override["traefik.example.com"] = (200, "")
    r = env.run("edge.dashboard_private")
    assert r.status == FAIL and "200" in r.detail


def test_dashboard_without_tailscale_must_redirect_to_the_gate(tmp_path, monkeypatch, capsys):
    e = dk.install(tmp_path, monkeypatch, capsys, profile="direct", tailscale={"enabled": False},
                   public_address={"ipv4": "198.51.100.10", "ipv6": ""})
    assert e.run("edge.dashboard_private").status == PASS
    e.world.curl_override["traefik.example.com"] = (200, "")
    assert e.run("edge.dashboard_private").status == FAIL


def test_gate_sso_up(env):
    assert env.run("gate.sso_up").status == PASS
    env.world.curl_override[("sso.example.com", "/-/health/live/")] = (503, "")
    r = env.run("gate.sso_up")
    assert r.status == FAIL and "503" in r.detail
    env.world.services["sksso-prod_worker"] = (0, 1)
    assert env.run("gate.sso_up").status == FAIL


def test_sso_services_follow_the_authentik_release():
    from sk_estate import settings as settings_mod
    img = "ghcr.io/goauthentik/server:{}@sha256:" + "a" * 64
    base = ["sksso-prod_server", "sksso-prod_worker", "sksso-prod_postgres"]
    for ver, want in (("2024.4.2", base + ["sksso-prod_redis"]), ("2025.8.4", base + ["sksso-prod_redis"]),
                      ("2025.10.0", base), ("2026.8.7", base), ("2026.11.0", base)):
        assert settings_mod.sso_services({"sso": {"image": img.format(ver)}}) == want, ver
    assert settings_mod.sso_services({"sso": {"image": settings_mod.DEFAULT_SSO_IMAGE}}) == base


def test_gate_closed_passes_with_a_redirect_and_fails_when_the_gate_is_opened(env):
    assert env.run("gate.closed").status == PASS
    env.world.curl_override[("hello.example.com", "/")] = (200, "")  # the gate deliberately opened
    r = env.run("gate.closed")
    assert r.status == FAIL and "hello.example.com" in r.detail


def test_gate_closed_compares_the_redirect_host_not_a_substring(env):
    env.world.curl_override[("hello.example.com", "/")] = (302, "https://evil.example/?next=https://sso.example.com/")
    r = env.run("gate.closed")
    assert r.status == FAIL and "hello.example.com" in r.detail


def test_gate_closed_checks_the_public_name_unless_no_outside(env):
    env.world.outside["hello.example.com"] = (200, "")  # open from the internet, closed from inside
    r = env.run("gate.closed")
    assert r.status == FAIL and "from outside" in r.detail
    assert env.run("gate.closed", no_outside=True).status == PASS


def test_gate_closed_with_no_login_app_passes(env):
    env.remove_app("hello")
    assert env.run("gate.closed").status == PASS


def test_gate_admin_group(env):
    assert env.run("gate.admin_group").status == PASS
    env.world.ak_replies = ["absent"]
    assert env.run("gate.admin_group").status == FAIL


def test_public_listed(env):
    r = env.run("public.listed")
    assert r.status == PASS and "No app is public" in r.title
    env.app("blog", visibility="public", health="/up")
    env.heal()
    r = env.run("public.listed")
    assert r.status == PASS and "blog.example.com" in r.title and r.evidence["public"] == ["blog.example.com"]
    env.world.curl_override[("blog.example.com", "/up")] = (503, "")
    assert env.run("public.listed").status == FAIL


# -------------------------------------------------------------- private ----

def test_private_refused_passes_and_fails_when_a_private_app_is_exposed(env):
    env.app("vault", visibility="private")
    env.heal()
    r = env.run("private.refused_from_tunnel")
    assert r.status == PASS and "vault.example.com" in r.evidence["names"]
    assert ("vault.example.com", None) in env.world.probes  # a forged Host from the connector's network
    env.world.curl_override[("vault.example.com", "/")] = (200, "")  # exposed to a client off the tailnet
    r = env.run("private.refused_from_tunnel")
    assert r.status == FAIL and "vault.example.com answered 200" in r.detail


def test_private_refused_fails_when_the_forged_host_gets_through_the_connector(env):
    env.app("vault", visibility="private")
    env.heal()
    env.world.probe_override["vault.example.com"] = 200
    r = env.run("private.refused_from_tunnel")
    assert r.status == FAIL and "forged Host" in r.detail


def test_private_refused_without_a_private_name_is_skipped(tmp_path, monkeypatch, capsys):
    e = dk.install(tmp_path, monkeypatch, capsys, profile="direct", tailscale={"enabled": False},
                   public_address={"ipv4": "198.51.100.10", "ipv6": ""})
    assert e.run("private.refused_from_tunnel").status == SKIP


def test_private_refused_off_the_tunnel_uses_the_local_request(tmp_path, monkeypatch, capsys):
    e = dk.install(tmp_path, monkeypatch, capsys, profile="tailnet")
    e.app("vault", visibility="private")
    e.heal()
    r = e.run("private.refused_from_tunnel")
    assert r.status == PASS and not e.world.probes
    e.world.curl_override[("vault.example.com", "/")] = (200, "")
    assert e.run("private.refused_from_tunnel").status == FAIL


def test_ingress_clean(env):
    env.app("vault", visibility="private")
    env.heal()
    env.rewrite_spec()
    assert env.run("private.ingress_clean").status == PASS
    # a private name that the door's spec lists as public would go on the tunnel
    spec = json.loads(env.world._path("/var/data/config/skdoor-prod/cloudflare-spec.json").read_text())
    for h in spec["hosts"]:
        if h["name"] == "vault.example.com":
            h["visibility"] = "public"
    env.world._write("/var/data/config/skdoor-prod/cloudflare-spec.json", json.dumps(spec))
    r = env.run("private.ingress_clean")
    assert r.status == FAIL and "vault.example.com" in r.detail


def test_ingress_clean_fails_when_the_live_ingress_differs_and_trims_with_no_outside(env):
    env.world.cf_status = {"errors": [], "status": {"tunnel": {"status": "healthy", "connections": 4}, "ingress_matches": False, "dns": []}}
    r = env.run("private.ingress_clean")
    assert r.status == FAIL and "differs" in r.title
    r = env.run("private.ingress_clean", no_outside=True)
    assert r.status == PASS and "--no-outside" in r.title
    env.world.cf_status = {"errors": ["boom"], "status": {}}
    assert env.run("private.ingress_clean").status == FAIL


def test_ingress_clean_is_skipped_without_a_tunnel(tmp_path, monkeypatch, capsys):
    e = dk.install(tmp_path, monkeypatch, capsys, profile="tailnet")
    assert e.run("private.ingress_clean").status == SKIP


def test_reachable_on_the_tailnet(env):
    env.app("vault", visibility="private")
    env.heal()
    r = env.run("private.reachable_tailnet")
    assert r.status == PASS
    env.world.tailnet_codes["vault.example.com"] = (404, "")
    r = env.run("private.reachable_tailnet")
    assert r.status == FAIL and "vault.example.com answered 404" in r.detail


def test_tailnet_check_fails_with_a_hint_when_tailscale_still_masquerades(env):
    env.heal()
    env.world.tailscale_nosnat = False
    r = env.run("private.reachable_tailnet")
    assert r.status == FAIL
    assert "masquerade" in r.title.lower()
    assert "NoSNAT" in r.detail
    assert "sudo tailscale set --snat-subnet-routes=false" in r.next_action and "--from tailnet" in r.next_action


def test_tailnet_check_passes_when_tailscale_does_not_masquerade(env):
    env.heal()
    env.world.tailscale_nosnat = True
    assert env.run("private.reachable_tailnet").status == PASS


def test_tailnet_check_does_not_guess_when_the_prefs_cannot_be_read(env):
    env.heal()
    env.world.tailscale_prefs_ok = False
    r = env.run("private.reachable_tailnet")
    assert r.status == PASS  # the request probe is the signal then
    assert "NoSNAT pref unreadable, not checked" in r.detail


def test_tailnet_check_reports_both_a_masquerade_and_a_failing_name(env):
    env.app("vault", visibility="private")
    env.heal()
    env.world.tailscale_nosnat = False
    env.world.tailnet_codes["vault.example.com"] = (404, "")
    r = env.run("private.reachable_tailnet")
    assert r.status == FAIL and "NoSNAT" in r.detail and "vault.example.com answered 404" in r.detail
    for advice in ("tailscale status", "PRIVATE_CLIENT_CIDRS", "TAILNET_TCP_PORTS", "sudo tailscale set --snat-subnet-routes=false"):
        assert advice in r.next_action


def tailnet_probes(env, host):
    return [a[-1] for a in env.world.names() if "--resolve" in a and a[a.index("--resolve") + 1].startswith(f"{host}:443:")
            and not a[a.index("--resolve") + 1].endswith(":127.0.0.1")]


def test_tailnet_check_probes_the_dashboard_on_a_path_its_routers_match(env):
    env.heal()
    assert env.run("private.reachable_tailnet").status == PASS
    urls = tailnet_probes(env, "traefik.example.com")
    assert urls and all(u == "https://traefik.example.com/dashboard/" for u in urls)


def test_tailnet_dashboard_redirect_to_sso_passes_and_a_404_fails(env):
    env.heal()
    assert env.world.tailnet_codes["traefik.example.com"][0] == 302
    assert env.run("private.reachable_tailnet").status == PASS
    env.world.tailnet_codes["traefik.example.com"] = (404, "")
    r = env.run("private.reachable_tailnet")
    assert r.status == FAIL and "traefik.example.com answered 404" in r.detail


def test_reachable_on_the_tailnet_fails_without_an_address(env):
    env.world._path("/var/lib/sktailnet/facts.json").unlink()
    st = dk.State.load(env.inst)
    st.facts["tailnet_ipv4"] = ""
    st.save("2026-12-04T11:00:00Z")
    assert env.run("private.reachable_tailnet").status == FAIL


def test_reachable_on_the_tailnet_is_skipped_without_tailscale(tmp_path, monkeypatch, capsys):
    e = dk.install(tmp_path, monkeypatch, capsys, profile="direct", tailscale={"enabled": False},
                   public_address={"ipv4": "198.51.100.10", "ipv6": ""})
    assert e.run("private.reachable_tailnet").status == SKIP


# --------------------------------------------------------- tunnel and dns ----

def test_tunnel_healthy(env):
    assert env.run("tunnel.healthy").status == PASS
    env.world.cf_status = {"errors": [], "status": {"tunnel": {"status": "degraded", "connections": 1}, "ingress_matches": True, "dns": []}}
    r = env.run("tunnel.healthy")
    assert r.status == FAIL and "degraded" in r.detail
    assert env.run("tunnel.healthy", no_outside=True).status == PASS  # the connector itself is fine
    env.world.services["skdoor-prod_cloudflared"] = (0, 1)
    assert env.run("tunnel.healthy", no_outside=True).status == FAIL


def test_tunnel_healthy_is_skipped_without_a_tunnel(tmp_path, monkeypatch, capsys):
    e = dk.install(tmp_path, monkeypatch, capsys, profile="tailnet")
    assert e.run("tunnel.healthy").status == SKIP


def test_dns_records(env):
    assert env.run("dns.records").status == PASS
    env.world.cf_status = {"errors": [], "status": {"tunnel": {"status": "healthy"}, "ingress_matches": True,
                                                    "dns": [{"name": "hello.example.com", "ok": False}, {"name": "x", "ok": True}]}}
    r = env.run("dns.records")
    assert r.status == FAIL and "hello.example.com" in r.detail
    assert env.run("dns.records", no_outside=True).status == SKIP


def test_the_cloudflare_token_goes_by_environment_never_argv(env):
    env.run("dns.records")
    calls = [c for c in env.world.calls if Path(c[0][0]).name == "python"]
    assert calls and all("test-token-not-real" not in " ".join(c[0]) for c in calls)
    assert all(c[2].get("CF_API_TOKEN") == "test-token-not-real" for c in calls)


# ------------------------------------------------------------------ shield ----

def test_bouncer_live(env):
    assert env.run("shield.bouncer_live").status == PASS
    env.world.bouncer_state = "stale"
    assert env.run("shield.bouncer_live").status == FAIL
    env.world.bouncer_state = "future"
    r = env.run("shield.bouncer_live")
    assert r.status == FAIL and "in the future" in r.detail and "clock" in r.detail
    env.world.bouncer_state = "none"
    assert env.run("shield.bouncer_live").status == FAIL
    env.world.bouncer_state = "fresh"
    del env.world.services["sksec-prod_crowdsec"]
    assert env.run("shield.bouncer_live").status == FAIL


def test_bouncer_live_follows_a_traefik_restart_on_a_new_address(env):
    env.world.bouncer_state = "renamed"
    assert env.run("shield.bouncer_live").status == PASS
    env.world.bouncer_state = "renamed_stale"
    assert env.run("shield.bouncer_live").status == FAIL
    env.world.bouncer_state = "other_fresh"
    assert env.run("shield.bouncer_live").status == FAIL


def test_a_fresh_lookalike_bouncer_does_not_hide_stale_traefik_rows(env):
    env.world.bouncer_state = "lookalike_fresh"
    assert env.run("shield.bouncer_live").status == FAIL


@pytest.mark.parametrize("name, ok", [
    ("traefik", True), ("TRAEFIK", True), ("traefik@192.0.2.1", True), ("traefik-1", True),
    ("traefikx", False), ("mytraefik", False), ("crowdsec-firewall-bouncer", False),
    ("traefik\n", False), ("", False),
])
def test_bouncer_name_pins_against_lookalikes(name, ok):
    from sk_estate.steps.stacks import BOUNCER_NAME
    assert bool(BOUNCER_NAME.fullmatch(name)) is ok


def test_a_non_ascii_digit_port_is_not_a_listener():
    assert doctor.parse_local_address("0.0.0.0:\u0662\u0662") is None
    assert doctor.listeners(_FakeSs("0.0.0.0:\u0662\u0662")) == []


def test_ban_is_enforced_and_lifted_and_leaves_no_decision(env):
    r = env.run("shield.ban_enforced")
    assert r.status == PASS
    assert env.world.decisions == set()
    adds = [c[0] for c in env.world.calls if "cscli" in c[0] and "add" in c[0]]
    assert adds and "192.0.2.123" in adds[0] and "--duration" in adds[0]


def test_ban_not_enforced_fails_and_still_deletes_the_decision(env):
    env.world.enforce_ban = False
    r = env.run("shield.ban_enforced")
    assert r.status == FAIL and "still gets through" in r.title
    assert env.world.decisions == set()


def test_a_ban_that_is_not_lifted_fails(env):
    env.world.sticky_ban = True
    r = env.run("shield.ban_enforced")
    assert r.status == FAIL and "lifted" in r.title


def test_ban_removes_the_decision_even_when_a_probe_raises(env):
    calls = {"n": 0}
    orig = env.world._probe

    def probe(a):
        calls["n"] += 1
        if calls["n"] == 2:  # the first answer is the baseline; the second is inside the wait
            raise KeyboardInterrupt()
        return orig(a)

    env.mp.setattr(env.world, "_probe", probe)
    with pytest.raises(KeyboardInterrupt):
        env.run("shield.ban_enforced")
    assert env.world.decisions == set()


def test_ban_needs_a_normal_answer_first(env):
    env.world.probe_override["sso.example.com"] = 403
    r = env.run("shield.ban_enforced")
    assert r.status == FAIL and "normal answer" in r.title
    assert env.world.decisions == set()  # nothing was added


def test_ban_in_the_direct_profile_uses_the_public_address(tmp_path, monkeypatch, capsys):
    e = dk.install(tmp_path, monkeypatch, capsys, profile="direct", tailscale={"enabled": False},
                   public_address={"ipv4": "198.51.100.10", "ipv6": ""})
    r = e.run("shield.ban_enforced")
    assert r.status == WARN and "--ban-public-address" in r.title and "--ban-public-address" in r.next_action
    assert not [c for c in e.world.calls if "decisions" in c[0]]  # nothing was touched without the flag
    assert e.run("shield.ban_enforced", ban_public=True).status == PASS
    assert e.world.decisions == set() and not e.world.probes
    e.world.enforce_ban = False
    assert e.run("shield.ban_enforced", ban_public=True).status == FAIL


def test_a_decision_that_is_not_ours_is_never_touched(env):
    env.world.preexisting.add("192.0.2.123")
    r = env.run("shield.ban_enforced")
    assert r.status == SKIP and "already exists" in r.title
    assert not [c for c in env.world.calls if "decisions" in c[0] and ("add" in c[0] or "delete" in c[0])]


def test_direct_ban_says_when_the_address_is_on_the_allow_list(tmp_path, monkeypatch, capsys):
    e = dk.install(tmp_path, monkeypatch, capsys, profile="direct", tailscale={"enabled": False},
                   public_address={"ipv4": "198.51.100.10", "ipv6": ""})
    e.edit_estate(overrides={"sksec": {"ALLOWLIST_CIDRS": ["198.51.100.0/24"]}})
    r = e.run("shield.ban_enforced", ban_public=True)
    assert r.status == WARN and "allow list" in r.title and "never banned" in r.detail and "public address" in r.next_action
    assert not [c for c in e.world.calls if "decisions" in c[0]]


def test_the_probe_is_a_200_route_with_the_nonce_in_the_query(env):
    env.run("shield.real_ip", nonce="abc123abc123abcd")
    assert any("sk-estate-probe=abc123abc123abcd" in " ".join(c[0]) for c in env.world.calls)


def test_ban_and_real_ip_are_skipped_in_the_tailnet_profile(tmp_path, monkeypatch, capsys):
    e = dk.install(tmp_path, monkeypatch, capsys, profile="tailnet")
    assert e.run("shield.ban_enforced").status == SKIP and e.run("shield.real_ip").status == SKIP


def test_real_ip(env):
    assert env.run("shield.real_ip").status == PASS
    f = env.world._path("/var/data/logs/skfence-prod/traefik/web-01/access.log")
    f.unlink()
    env.world.log_real_ip = False
    # an old line for the same address, from an earlier run, must not count (the log is not deleted)
    env.world._log_client("192.0.2.124", "/sk-estate-probe-oldoldoldold")
    r = env.run("shield.real_ip", nonce="freshfreshfresh1")
    assert r.status == FAIL and f.exists() and "no line for this probe" in r.detail
    env.world.log_real_ip = True
    assert env.run("shield.real_ip", nonce="freshfreshfresh2").status == PASS


# ------------------------------------------------------------ host and ports ----

def test_ports_listening(env):
    assert env.run("ports.listening").status == PASS
    env.world.listeners.append("198.51.100.77:41000")  # bound to the tailnet address only: fine
    env.world.listeners.append("127.0.0.1:5432")
    assert env.run("ports.listening").status == PASS
    env.world.listeners.append("0.0.0.0:5432")
    r = env.run("ports.listening")
    assert r.status == WARN and "0.0.0.0:5432" in r.detail and "firewall refuses" in r.detail
    env.world.nft_loaded = False
    r = env.run("ports.listening")
    assert r.status == FAIL and "no host firewall" in r.detail


class _FakeSs:
    def __init__(self, local):
        self.local = local
        self.runner = self

    def run(self, argv, **kw):
        class P:
            out = f"LISTEN 0 4096 {self.local} 0.0.0.0:*\n"
        return P()


_V6_TAIL = ipaddress.ip_network(settings_mod.TAILNET_CIDRS[1]).network_address + 5
_V4_TAIL = ipaddress.ip_network(settings_mod.TAILNET_CIDRS[0]).network_address + 5


@pytest.mark.parametrize("local, want", [
    ("0.0.0.0:22", ("0.0.0.0", 22)),
    ("127.0.0.1:53", ("127.0.0.1", 53)),
    ("*:80", ("*", 80)),
    ("[::]:443", ("::", 443)),
    ("[::1]:631", ("::1", 631)),
    ("[2001:db8::2]%eth0:47166", ("2001:db8::2", 47166)),
    ("2001:db8::2%eth0:47166", ("2001:db8::2", 47166)),
    ("192.0.2.5%eth0:53", ("192.0.2.5", 53)),
    (f"[{_V6_TAIL}]%tailscale0:443", (str(_V6_TAIL), 443)),
    (f"{_V4_TAIL}%tailscale0:443", (str(_V4_TAIL), 443)),
])
def test_listeners_parses_every_form_ss_prints(local, want):
    assert doctor.listeners(_FakeSs(local)) == [want]


def test_a_scoped_tailnet_ipv6_listener_is_exempt_and_a_scoped_other_one_still_warns(env):
    env.edit_estate(private_client_cidrs=list(settings_mod.TAILNET_CIDRS))
    env.world.listeners.append(f"[{_V6_TAIL}]%tailscale0:47166")
    assert env.run("ports.listening").status == PASS
    env.world.listeners.append("[2001:db8::2]%eth0:47166")
    r = env.run("ports.listening")
    assert r.status == WARN and "2001:db8::2:47166" in r.detail and str(_V6_TAIL) not in r.detail


def test_ports_listening_does_not_expect_the_swarm_ports_open_without_a_firewall(env):
    env.world.listeners += ["0.0.0.0:2377", "0.0.0.0:7946"]
    assert env.run("ports.listening").status == PASS      # the firewall table is loaded: it closes them
    env.world.nft_loaded = False
    r = env.run("ports.listening")
    assert r.status == FAIL and "0.0.0.0:2377" in r.detail and "0.0.0.0:7946" in r.detail and "0.0.0.0:8082" in r.detail


def test_ports_listening_allows_what_the_estate_declares(env):
    env.edit_estate(overrides={"skhostfw": {"PUBLIC_TCP_PORTS": [8443], "SSH_PORT": 2222, "EXTRA_ALLOW": [{"proto": "tcp", "port": 9000, "from": "any"}]}})
    env.world.listeners = ["127.0.0.53:53", "0.0.0.0:80", "0.0.0.0:443", "0.0.0.0:8443", "[::]:2222", "0.0.0.0:9000"]
    assert env.run("ports.listening").status == PASS
    env.world.listeners.append("0.0.0.0:22")  # the old SSH port is now unexpected
    assert env.run("ports.listening").status == WARN
    env.world.listeners.pop()
    assert env.run("ports.listening").status == PASS


def test_firewall_active(env):
    assert env.run("firewall.active").status == PASS
    env.world.nft_loaded = False
    assert env.run("firewall.active").status == FAIL
    env.world.nft_loaded = True
    env.world.nft_matches_file = False
    assert env.run("firewall.active").status == FAIL
    env.edit_estate(firewall={"enabled": False})
    assert env.run("firewall.active").status == WARN


def test_firewall_active_warns_not_fails_when_only_the_recorded_baseline_is_out_of_date(env, monkeypatch):
    """After an nft upgrade on a host with no network namespace the table is loaded; only the hash is stale."""
    from sk_estate.steps import stacks
    from sk_estate.steps.base import Verdict
    monkeypatch.setattr(stacks.Firewall, "verify", lambda self, ctx: Verdict(False, "nft changed from v1 to v2", "run up", stale=True))
    r = env.run("firewall.active")
    assert r.status == WARN and "baseline is out of date" in r.title
    monkeypatch.setattr(stacks.Firewall, "verify", lambda self, ctx: Verdict(False, "table missing", "run up"))
    assert env.run("firewall.active").status == FAIL


def test_ssh_exposure(env):
    assert env.run("ssh.exposure").status == PASS
    env.edit_estate(ssh={"tailnet_only": True})
    env.world._write("/etc/skhostfw/skhostfw.nft", 'iifname "tailscale0" tcp dport 22 accept\n')
    assert env.run("ssh.exposure").status == PASS
    env.world._write("/etc/skhostfw/skhostfw.nft", 'iifname "tailscale0" tcp dport 22 accept\n    tcp dport 22 accept\n')
    assert env.run("ssh.exposure").status == FAIL
    env.world._write("/etc/skhostfw/skhostfw.nft", "table inet skhostfw\n")
    assert env.run("ssh.exposure").status == FAIL


def test_ssh_exposure_warns_when_the_direct_profile_publishes_ssh(tmp_path, monkeypatch, capsys):
    e = dk.install(tmp_path, monkeypatch, capsys, profile="direct", tailscale={"enabled": False},
                   public_address={"ipv4": "198.51.100.10", "ipv6": ""})
    assert e.run("ssh.exposure").status == WARN


def test_host_apps_bind(env):
    assert env.run("host_apps.bind").status == SKIP
    (env.inst / "apps" / "dev.yml").write_text(yaml.safe_dump({"schema": 1, "name": "dev", "kind": "host", "port": 3000, "visibility": "sso"}))
    env.heal()
    env.world.listeners.append(f"{dk.GATEWAY}:3000")
    assert env.run("host_apps.bind").status == PASS
    env.world.listeners[-1] = "0.0.0.0:3000"
    r = env.run("host_apps.bind")
    assert r.status == WARN and "every address" in r.detail
    env.world.listeners[-1] = "127.0.0.1:3000"
    r = env.run("host_apps.bind")
    assert r.status == FAIL and "loopback" in r.detail and dk.GATEWAY in r.next_action
    env.world.listeners[-1] = "[::1]:3000"
    assert env.run("host_apps.bind").status == FAIL
    env.world.listeners.pop()
    r = env.run("host_apps.bind")
    assert r.status == FAIL and "nothing listens" in r.detail


def test_host_apps_bind_warns_when_there_is_no_firewall(env):
    (env.inst / "apps" / "dev.yml").write_text(yaml.safe_dump({"schema": 1, "name": "dev", "kind": "host", "port": 3000, "visibility": "sso"}))
    env.edit_estate(firewall={"enabled": False})
    env.world.listeners.append(f"{dk.GATEWAY}:3000")
    r = env.run("host_apps.bind")
    assert r.status == WARN and "firewall.enabled is false" in r.detail
    env.edit_estate(firewall={"enabled": True})
    env.world.listeners[-1] = "0.0.0.0:3000"
    env.world.nft_loaded = False
    assert "bypass the gate" in env.run("host_apps.bind").detail


def test_host_apps_bind_warns_when_restricted_bridges_lack_the_app_port(env):
    (env.inst / "apps" / "dev.yml").write_text(yaml.safe_dump({"schema": 1, "name": "dev", "kind": "host", "port": 3000, "visibility": "sso"}))
    env.heal()
    env.world.listeners.append(f"{dk.GATEWAY}:3000")
    assert env.run("host_apps.bind").status == PASS  # open policy: nothing to add
    env.edit_estate(overrides={"skhostfw": {"BRIDGE_POLICY": "restricted"}})
    r = env.run("host_apps.bind")
    assert r.status == WARN and "{proto: tcp, port: 3000, iface: docker_gwbridge}" in r.detail
    env.edit_estate(overrides={"skhostfw": {"BRIDGE_POLICY": "restricted", "BRIDGE_ALLOW": [{"proto": "tcp", "port": 3000, "iface": "docker0"}]}})
    assert env.run("host_apps.bind").status == WARN
    env.edit_estate(overrides={"skhostfw": {"BRIDGE_POLICY": "restricted", "BRIDGE_ALLOW": [{"proto": "tcp", "port": 3000, "iface": "docker_gwbridge"}]}})
    assert env.run("host_apps.bind").status == PASS
    env.edit_estate(overrides={"skhostfw": {"BRIDGE_POLICY": "restricted", "BRIDGE_ALLOW": [{"proto": "tcp", "port": 3000}]}})
    assert env.run("host_apps.bind").status == PASS


# ----------------------------------------------------------------- secrets ----

def test_secrets_files(env):
    assert env.run("secrets.files").status == PASS


def test_secrets_files_fails_on_each_exposure(env):
    pw = Path(env.settings()["vault_password_file"])
    os.chmod(pw, 0o644)
    r = env.run("secrets.files")
    assert r.status == FAIL and "0644" in r.detail
    os.chmod(pw, 0o600)
    os.chmod(env.inst, 0o755)
    assert "0700" in env.run("secrets.files").detail
    os.chmod(env.inst, 0o700)
    vault = env.inst / "v1" / "ansible" / "optional" / "group_vars" / "prod" / "sksso-prod_vault.yml"
    vault.write_text("sksso: {postgres_password: plain}\n")
    r = env.run("secrets.files")
    assert r.status == FAIL and "sksso-prod_vault.yml is not encrypted" in r.detail
    assert "plain" not in r.detail


def test_secrets_files_fails_on_a_world_readable_rendered_secret(env):
    f = env.world._path("/var/data/config/skdoor-prod/secrets/tunnel_token")
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("x")
    os.chmod(f, 0o644)
    r = env.run("secrets.files")
    assert r.status == FAIL and "tunnel_token is world readable" in r.detail
    os.chmod(f, 0o600)
    assert env.run("secrets.files").status == PASS


def test_secrets_files_lists_apps_that_keep_secrets_in_the_service_spec(env):
    env.app("legacy", secrets=["DB_PASSWORD"], secret_env=True)
    r = env.run("secrets.files")
    assert r.status == WARN and "legacy" in r.detail and r.evidence["apps"] == ["legacy"]


def test_secrets_files_reports_a_vault_that_cannot_be_read(env):
    ctx = env.context()
    ctx.cache["secrets_error"] = "ansible-vault view failed"
    r = doctor.check_secrets(ctx, env.opts())
    assert r.status == FAIL and "cannot be decrypted" in r.detail


# --------------------------------------------------------- time, disk, backups ----

def test_time_sync(env):
    assert env.run("time.sync").status == PASS
    env.world.ntp = "no"
    assert env.run("time.sync").status == FAIL
    env.world.ntp = ""
    assert env.run("time.sync").status == WARN


@pytest.mark.parametrize("gib,status", [(100, PASS), (15, WARN), (5, FAIL)])
def test_disk_free(env, gib, status):
    env.world.df_gib = gib
    assert env.run("disk.free").status == status


def test_backups_status_warns_with_what_is_not_backed_up(env):
    r = env.run("backups.status")
    assert r.status == WARN and "not backed up" in r.detail and "Nothing leaves this machine" in r.title


def test_backups_status_fails_when_the_dump_is_stale_or_missing(env):
    dump = env.world._path("/var/data/sksso-prod/database-dump/dump.sql")
    old = 1796385600 - 5 * 86400
    os.utime(dump, (old, old))
    r = env.run("backups.status")
    assert r.status == FAIL and "not running" in r.title
    dump.unlink()
    assert env.run("backups.status").status == FAIL


def test_an_empty_dump_is_not_a_backup(env):
    dump = env.world._path("/var/data/sksso-prod/database-dump/dump.sql")
    dump.write_text("")
    r = env.run("backups.status")
    assert r.status == FAIL and "not running" in r.title


def test_backups_status_says_so_when_state_has_no_gate_step(env):
    env.world._path("/var/data/sksso-prod/database-dump/dump.sql").unlink()
    st = dk.State.load(env.inst)
    del st.data["steps"]["gate"]
    st.save("2026-12-04T11:00:00Z")
    r = env.run("backups.status")
    assert r.status == WARN and "no completed gate step" in r.detail and "sk-estate up --execute" in r.next_action


def test_backups_status_gives_the_first_night_a_chance(env):
    env.world._path("/var/data/sksso-prod/database-dump/dump.sql").unlink()
    st = dk.State.load(env.inst)
    st.data["steps"]["gate"]["finished_at"] = "2026-12-04T08:00:00Z"
    st.save("2026-12-04T11:00:00Z")
    r = env.run("backups.status")
    assert r.status == WARN and "first nightly dump" in r.detail


# ----------------------------------------------- the headline failures, end to end --

def test_doctor_exits_0_on_a_healthy_estate_and_prints_how_to_sign_in(env):
    code, obj, out = env.main("doctor", json_out=False)
    assert code == 0, out.out
    assert "How to sign in" in out.out and "What is not" in out.out and "akadmin" in out.out


def failing(obj):
    return sorted(c["id"] for c in obj["checks"] if c["status"] == "fail")


def test_doctor_fails_when_the_gate_is_deliberately_opened(env):
    env.world.curl_override[("hello.example.com", "/")] = (200, "")
    code, obj, _ = env.main("doctor")
    assert code == 1 and obj["ok"] is False and obj["exit_code"] == 1
    assert "gate.closed" in failing(obj) and obj["next_action"]


def test_doctor_fails_when_a_private_app_is_exposed(env):
    env.app("vault", visibility="private")
    env.heal()
    env.world.curl_override[("vault.example.com", "/")] = (200, "")
    code, obj, _ = env.main("doctor")
    assert code == 1 and "private.refused_from_tunnel" in failing(obj)


def test_doctor_fails_when_a_pinned_image_is_replaced_by_a_floating_tag(env):
    env.world.images["sksso-prod_server"] = "ghcr.io/goauthentik/server:latest"
    code, obj, _ = env.main("doctor")
    assert code == 1 and failing(obj) == ["images.pinned"]


def test_json_shape_and_summary(env):
    code, obj, out = env.main("doctor")
    assert code == 0 and obj["ok"] is True
    assert {"tool", "version", "command", "instance", "ok", "exit_code", "summary", "checks", "steps", "needs_human", "next_action"} <= set(obj)
    assert obj["command"] == "doctor" and obj["steps"] == []
    # backups.last has no row on an estate that never configured backups (SE-11: no change for existing estates)
    assert sum(obj["summary"].values()) == len(obj["checks"]) == len(ALL_IDS) - 1
    assert "backups.last" not in [c["id"] for c in obj["checks"]]
    assert out.out.strip().startswith("{") and out.out.count("\n{") == 0
    for c in obj["checks"]:
        assert set(c) == {"id", "status", "title", "detail", "next_action", "evidence"}
        assert c["status"] in (PASS, WARN, FAIL, SKIP)


def test_check_selects_and_an_unknown_id_is_64(env):
    code, obj, _ = env.main("doctor", "--check", "time.sync", "--check", "disk.free")
    assert code == 0 and [c["id"] for c in obj["checks"]] == ["time.sync", "disk.free"]
    code, obj, out = env.main("doctor", "--check", "nope.nope", json_out=False)
    assert code == 64 and "valid ids" in out.err


def test_check_backups_last_on_an_unconfigured_estate_says_so(env):
    code, obj, out = env.main("doctor", "--check", "backups.last", json_out=False)
    assert code == 0 and "backups.last: not configured" in out.out
    code, obj, _ = env.main("doctor", "--check", "backups.last")
    assert code == 0 and obj["checks"] == []


def test_no_outside_asks_nobody_outside(env):
    code, obj, _ = env.main("doctor", "--no-outside")
    assert code == 0
    assert not [c for c in env.world.calls if Path(c[0][0]).name == "python"]  # no Cloudflare status call
    assert not [c for c in env.world.calls if c[0][0] == "curl" and "--resolve" not in c[0] and "ping" not in c[0][-1]]
    st = {c["id"]: c["status"] for c in obj["checks"]}
    assert st["dns.records"] == SKIP


def test_an_invalid_app_file_is_65_not_a_failed_check(env):
    (env.inst / "apps" / "bad.yml").write_text("name: bad\nkind: container\nimage: x:latest\nport: 80\n")
    code, obj, _ = env.main("doctor")
    assert code == 65 and "bad.yml" in obj["error"]


def test_a_check_that_crashes_is_a_failed_check_with_the_type_only(env):
    env.mp.setitem(doctor.CHECKS, "time.sync", lambda ctx, o: (_ for _ in ()).throw(ValueError("secret test-token-not-real")))
    code, obj, out = env.main("doctor", "--check", "time.sync")
    c = obj["checks"][0]
    assert code == 1 and c["status"] == FAIL and c["detail"] == "ValueError" and "test-token-not-real" not in out.out


def test_doctor_holds_the_instance_lock_and_exits_75_while_up_runs(env):
    lock = env.inst / ".sk-estate" / "lock"
    lock.parent.mkdir(exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        code, obj, out = env.main("doctor")
        assert code == 75 and "lock" in obj["error"]
        assert not env.world.calls or all(c[0][0] != "docker" for c in env.world.calls)
    finally:
        os.close(fd)


def test_doctor_takes_a_shared_lock_unless_the_ban_probe_may_run(env):
    lock = env.inst / ".sk-estate" / "lock"
    lock.parent.mkdir(exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_SH)
    try:
        assert env.main("doctor", "--check", "time.sync")[0] == 0
        assert env.main("doctor")[0] == 75                                   # the full run includes the ban probe
        assert env.main("doctor", "--check", "shield.ban_enforced")[0] == 75
    finally:
        os.close(fd)


def test_check_details_are_masked(env):
    secret = dk.upkit.all_secret_values(env.inst, Path(env.settings()["vault_password_file"]))[0]
    env.mp.setitem(doctor.CHECKS, "time.sync", lambda ctx, o: doctor._r("time.sync", FAIL, "t", f"leak {secret}", f"fix {secret}"))
    code, obj, out = env.main("doctor", "--check", "time.sync")
    assert secret not in out.out and "<redacted>" in out.out


def test_doctor_writes_nothing_to_the_instance(env):
    before = kit.tree(env.inst)
    state_before = (env.inst / ".sk-estate" / "state.json").read_bytes()
    code, _, _ = env.main("doctor")
    after = kit.tree(env.inst)
    assert code == 0
    assert {k for k in after if k not in before} <= {".sk-estate/lock"}
    assert {k for k, v in before.items() if after.get(k) != v} == set()
    assert (env.inst / ".sk-estate" / "state.json").read_bytes() == state_before


def test_no_secret_environment_variable_reaches_a_child(env):
    names = ["SK_ESTATE_CLOUDFLARE_API_TOKEN", "SK_ESTATE_CLOUDFLARE_ACME_TOKEN", "SK_ESTATE_CLOUDFLARE_TUNNEL_TOKEN", "SK_ESTATE_TAILSCALE_AUTH_KEY"]
    for n in names:
        env.mp.setenv(n, f"known-value-of-{n.lower()}")
    code, obj, out = env.main("doctor")
    seen = [v for c in env.world.calls for v in c[2].values()]
    assert env.world.calls and not [v for v in seen if str(v).startswith("known-value-of-")]
    assert not [k for c in env.world.calls for k in c[1] if k in names]
    assert "known-value-of-" not in out.out + out.err


def test_the_real_runner_scrubs_secret_variables_when_no_env_is_given(monkeypatch):
    from sk_estate.steps.base import Runner
    monkeypatch.setenv("SK_ESTATE_CLOUDFLARE_API_TOKEN", "known-value-not-real")
    monkeypatch.setenv("SK_ESTATE_FRAMEWORK_ROOT", "/x")
    out = Runner(lambda t: t).run([sys.executable, "-c", "import os,sys;sys.stdout.write(' '.join(sorted(k for k in os.environ if k.startswith('SK_ESTATE')))+'|'+os.environ.get('PATH','')[:1])"])
    assert out.ok and out.out.split("|")[0] == "SK_ESTATE_FRAMEWORK_ROOT" and out.out.split("|")[1]


def test_no_secret_reaches_output_argv_or_the_command_log(env):
    env.world.curl_override[("hello.example.com", "/")] = (200, "")
    code, obj, out = env.main("doctor")
    blob = out.out + out.err
    vals = dk.upkit.all_secret_values(env.inst, Path(env.settings()["vault_password_file"])) + dk.SECRET_VALUES
    assert vals and not [v for v in vals if v in blob]
    argv = " ".join(" ".join(c[0]) for c in env.world.calls)
    assert not [v for v in vals if v in argv]
    envs = [k for c in env.world.calls for k in c[1]]
    assert not [k for k in envs if k.startswith("SK_ESTATE_") and any(w in k for w in ("TOKEN", "KEY", "PASSWORD", "SECRET"))]
    # the same, as text, for every check's own output
    ctx = env.context()
    ctx.secrets()
    text = json.dumps([r.as_dict() for r in doctor.run_checks(ctx, None, env.opts())])
    assert not [v for v in vals if v in text]


# ------------------------------------------------------------- verify step ----

def test_up_verify_runs_doctors_fast_subset(env):
    ctx = env.context(execute=True)
    ctx.secrets()
    v = Verify().verify(ctx)
    assert v.ok and "doctor's fast checks pass" in v.detail
    env.world.images["skfence-prod_traefik"] = "traefik:latest"
    v = Verify().verify(env.context(execute=True))
    assert not v.ok and "images.pinned" in v.detail and "skfence-prod_traefik" in v.detail
    env.world.images.clear()
    env.world.curl_override[("hello.example.com", "/")] = (200, "")
    v = Verify().verify(env.context(execute=True))
    assert not v.ok and "gate.closed" in v.detail


def test_up_verify_still_checks_apps_that_are_not_behind_the_gate(env):
    env.app("vault", visibility="private")
    env.heal()
    assert Verify().verify(env.context(execute=True)).ok
    env.world.curl_override[("vault.example.com", "/")] = (200, "")
    v = Verify().verify(env.context(execute=True))
    assert not v.ok and "vault" in v.detail


def test_fast_is_a_subset_of_the_checks_and_has_no_probe_container(env):
    assert set(doctor.FAST) <= set(doctor.CHECKS)
    ctx = env.context()
    doctor.run_checks(ctx, doctor.FAST, env.opts(no_outside=True))
    assert not [c for c in env.world.calls if c[0][:2] == ["docker", "run"]]
    assert not env.world.decisions


def test_refused_check_probes_the_dashboard_at_a_path_its_routers_match_and_fails_when_exposed(env):
    env.heal()
    assert env.run("private.refused_from_tunnel").status == PASS
    dash = "traefik.example.com"
    assert (dash, None) in env.world.probes
    # exposed through the tunnel side: the dashboard answers a redirect to SSO on /dashboard/ (and 404 on /)
    env.world.probe_override[dash] = 302
    r = env.run("private.refused_from_tunnel")
    assert r.status == FAIL and f"{dash} answered 302 to a forged Host" in r.detail


def test_refused_check_fails_when_the_dashboard_is_exposed_to_a_local_client(env):
    env.heal()
    env.world.curl_override[("traefik.example.com", "/dashboard/")] = (302, "https://sso.example.com/outpost.goauthentik.io/start")
    r = env.run("private.refused_from_tunnel")
    assert r.status == FAIL and "traefik.example.com answered 302 to a client off the tailnet" in r.detail


# ------------------------------------------------------------ sso.label ----

def test_doctor_follows_a_custom_sso_label_and_refuses_an_app_that_takes_it(env):
    d = yaml.safe_load((env.inst / "estate.yml").read_text())
    d["sso"]["label"] = "mylogin"
    env.edit_estate(sso=d["sso"])
    env.heal()
    r = env.run("gate.sso_up")
    assert r.status == PASS and "answers" in r.title
    env.app("mylogin")
    with pytest.raises(EstateError) as exc:
        env.run("public.listed")
    assert "mylogin.example.com" in str(exc.value) and "login host" in str(exc.value)

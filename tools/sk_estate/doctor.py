"""`sk-estate doctor`: prove the estate is closed and healthy (DESIGN 4.7).

Every check is a function `(ctx, opts) -> CheckResult` over the same `Context` that `up` uses, so
every side effect goes through `ctx.runner` (a fake in tests) and `ctx.path` (host files). Nothing
is changed on the host except one reversible probe: `shield.ban_enforced` adds a CrowdSec decision
for a documentation address (192.0.2.x, `tunnel` only), checks that the edge answers 403 for it, and
deletes that one decision again (it also expires by itself after five minutes). It refuses to run
when a decision for that address already exists. In `direct` it would have to ban this machine's own
public address, so it only runs with `--ban-public-address`.

`FAST` is the cheap, side-effect free subset that `up`'s final `verify` step runs.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import socket
import ssl
import stat
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import yaml

from . import EXIT_DATA, EXIT_FAILED, EXIT_OK, EXIT_USAGE, EstateError
from . import instance as instance_mod
from . import settings as settings_mod
from . import vault as vault_mod
from .cli import Result
from .preflight import DISK_GIB, FAIL, GIB, PASS, SKIP, WARN, CheckResult, summarize
from .state import State
from .status import DUMP_DIR, NOT_BACKED_UP, summary_lines
from .steps.base import (AppInfo, Context, Redactor, Runner, Verdict, curl_status, render_roles, service_replicas,
                         services_up, wait_until)
from .steps.host import swarm_info, swarm_nodes
from .steps.stacks import (ADMIN_USER, Door, Firewall, _ak, _container, admin_group, bouncer_pull_problem, cf_status,
                           edge_answers)

BAN_IP = "192.0.2.123"      # documentation range: never a real visitor
REALIP_IP = "192.0.2.124"
BAN_REASON = "sk-estate doctor probe"
DOOR_NET = "cloud-door-prod"
EDGE_SERVICE = "skfence-prod_traefik"
ORIGIN = "https://skfence-prod_traefik:443"
CERT_MIN_DAYS = 14
SSO_PATH = "/-/health/live/"
DUMP_MAX_AGE_H = 48
SECRET_FILE_RE = re.compile(r"(secret|token|password|passwd|\.env$|\.key$|\.pem$|acme\.json$)", re.I)


@dataclass
class Opts:
    no_outside: bool = False
    ban_public: bool = False
    nonce: str | None = None
    tls: Callable[[str], dict] | None = None  # tests replace the TLS probe


def _r(cid: str, status: str, title: str, detail: str = "", next_action: str | None = None, **evidence) -> CheckResult:
    return CheckResult(cid, status, title, detail, next_action, evidence)


# ----------------------------------------------------------------- facts ----

def _s(ctx: Context) -> dict:
    return ctx.settings


def is_tunnel(ctx: Context) -> bool:
    return _s(ctx)["profile"] == "tunnel"


def ts_on(ctx: Context) -> bool:
    return bool(_s(ctx)["tailscale"]["enabled"])


def sso_host(ctx: Context) -> str:
    return settings_mod.sso_host(_s(ctx))


DASHBOARD_PATH = "/dashboard/"  # skfence's dashboard routers match only /api and /dashboard/: `/` is always a 404


def dashboard_app(ctx: Context) -> AppInfo:
    vis = "private-sso" if ts_on(ctx) else "sso"
    return AppInfo("dashboard", "container", settings_mod.dashboard_host(_s(ctx)), vis, vis, 0, DASHBOARD_PATH, "")


def private_names(ctx: Context) -> list[str]:
    """Every name that must refuse a client that is not on the tailnet."""
    names = [a.host for a in ctx.apps() if a.effective in ("private", "private-sso")]
    if ts_on(ctx):
        names.append(dashboard_app(ctx).host)
    if _s(ctx)["profile"] == "tailnet":
        names.append(sso_host(ctx))
    return sorted(set(names))


ERROR_PAGES_RE = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*-error-pages:[A-Za-z0-9_.-]+")


def image_is_pinned(image: str) -> bool:
    """The framework rule (v1/tests/test_no_latest_images.py), applied the way Swarm stores a reference.

    Swarm keeps `name:tag@sha256:...` after `docker service update --image name:tag`, so a digest never
    makes a floating tag pinned: the digest is stripped and the tag judged. A digest with no tag is pinned.
    Images the framework builds itself (`<stack>-error-pages:<tag>`, no registry) are exempt."""
    if ERROR_PAGES_RE.fullmatch(image):
        return True
    ref, _, digest = image.partition("@")
    last = ref.rsplit("/", 1)[-1]
    if ":" not in last:
        return bool(digest)  # no tag means latest unless only a digest names it
    tag = last.rsplit(":", 1)[-1]
    if tag.lower() in ("latest", "lts", "stable", "release", "edge", "main", "master", "nightly"):
        return False
    if not any(ch.isdigit() for ch in tag):
        return False
    return re.fullmatch(r"\D*\d+(-\w+)?", tag) is None


def service_images(ctx: Context, names: list[str]) -> dict[str, str]:
    """{service: image reference as the service spec has it (digest included)}."""
    if not names:
        return {}
    p = ctx.runner.run(["docker", "service", "inspect", "--format",
                        "{{.Spec.Name}} {{.Spec.TaskTemplate.ContainerSpec.Image}}", *names], timeout=60)
    out = {}
    for line in p.out.splitlines():
        parts = line.split()
        if len(parts) == 2:
            out[parts[0]] = parts[1]
    return out


def traefik_image(ctx: Context) -> str:
    return service_images(ctx, [EDGE_SERVICE]).get(EDGE_SERVICE, "")


def http_status(ctx: Context, host: str, path: str = "/", ip: str | None = None, verify: bool = False) -> tuple[int, str]:
    """One GET without following redirects. `ip` pins the name to that address; without it the
    system resolver is used (an outside check). `verify` keeps certificate checking on."""
    argv = ["curl", "-s"] + ([] if verify else ["-k"]) + ["-o", "/dev/null", "-w", "%{http_code} %{redirect_url}", "--max-time", "15"]
    if ip:
        argv += ["--resolve", f"{host}:443:{ip}"]
    p = ctx.runner.run(argv + [f"https://{host}{path}"], timeout=30)
    m = re.match(r"^(\d{3})\s*(\S*)", p.out.strip())
    return (int(m.group(1)), m.group(2)) if m else (0, "")


def probe_from_door(ctx: Context, host: str, path: str = "/", xff: str | None = None) -> int:
    """A request from a throwaway container on the connector's network, as the tunnel would send it:
    the Host header is `host` (forged when it names a private app). The image is the running Traefik
    image (it has wget); 0 means the probe could not run."""
    image = traefik_image(ctx)
    if not image:
        return 0
    argv = ["docker", "run", "--rm", "--pull", "never", "--network", DOOR_NET, "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--memory", "64m", "--entrypoint", "wget", image,
            "-S", "-q", "-T", "10", "-O", "/dev/null", "--no-check-certificate", "--header", f"Host: {host}"]
    if xff:
        argv += ["--header", f"X-Forwarded-For: {xff}"]
    p = ctx.runner.run(argv + [f"{ORIGIN}{path}"], timeout=60)
    codes = re.findall(r"HTTP/\d(?:\.\d)?\s+(\d{3})", p.err + "\n" + p.out)
    return int(codes[-1]) if codes else 0


def tls_probe(host: str, address: str = "127.0.0.1") -> dict:
    """Connect to the edge on this machine with `host` as SNI and verify the certificate against the system
    trust store and the name. {ok, reason, days_left, issuer}."""
    out: dict = {"ok": False, "reason": "no answer", "days_left": None, "issuer": ""}
    try:
        sslctx = ssl.create_default_context()
        with socket.create_connection((address, 443), timeout=10) as sock:
            with sslctx.wrap_socket(sock, server_hostname=host) as tls:
                cert = tls.getpeercert() or {}
    except ssl.SSLCertVerificationError as exc:
        out["reason"] = (exc.verify_message or "certificate verification failed")[:100]
        return out
    except (OSError, ssl.SSLError) as exc:
        out["reason"] = type(exc).__name__
        return out
    issuer = dict(x[0] for x in cert.get("issuer", ()) if x)
    out["issuer"] = issuer.get("organizationName") or issuer.get("commonName") or ""
    try:
        end = datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notAfter"]), timezone.utc)
        out["days_left"] = (end - datetime.now(timezone.utc)).total_seconds() / 86400
        out.update(ok=True, reason="")
    except (KeyError, ValueError):
        out["reason"] = "the certificate has no readable end date"
    return out


def gwbridge_gateway(runner: Runner) -> str:
    p = runner.run(["docker", "network", "inspect", "docker_gwbridge", "--format",
                    "{{range .IPAM.Config}}{{.Gateway}} {{end}}"], timeout=30)
    for tok in p.out.split():
        try:
            if ipaddress.ip_address(tok).version == 4:
                return tok
        except ValueError:
            continue
    return ""


def listeners(ctx: Context) -> list[tuple[str, int]]:
    """TCP listeners as (address, port), from `ss -H -ltn`."""
    p = ctx.runner.run(["ss", "-H", "-ltn"], timeout=15)
    out = []
    for line in p.out.splitlines():
        cols = line.split()
        if len(cols) < 4 or ":" not in cols[3]:
            continue
        parsed = parse_local_address(cols[3])
        if parsed:
            out.append((parsed[0], parsed[2]))
    return out


def parse_local_address(local: str) -> tuple[str, str, int] | None:
    """(address, scope, port) from an `ss` local address column, or None when it has no numeric port.

    ss prints `0.0.0.0:22`, `*:80`, `[::]:443`, `[::1]:631`, and for a socket bound to one interface
    `192.0.2.5%eth0:53` and `[2001:db8::2]%eth0:47166` (the scope sits after the closing bracket).
    An unbracketed `2001:db8::2%eth0:47166` is accepted too. The scope is "" when absent; callers may use it
    (`listeners()` drops it). A non-ASCII digit in the port returns None."""
    host, _, port = local.rpartition(":")
    if not (port.isascii() and port.isdigit()):
        return None
    scope = ""
    if host.startswith("["):
        addr, _, rest = host[1:].partition("]")
        scope = rest.lstrip("%")
    else:
        addr, _, scope = host.partition("%")
    return addr, scope, int(port)


def is_loopback(addr: str) -> bool:
    try:
        return ipaddress.ip_address(addr).is_loopback
    except ValueError:
        return addr == "localhost"


def firewall_loaded(ctx: Context) -> bool:
    return ctx.runner.run(["nft", "list", "table", "inet", "skhostfw"], timeout=30).ok


def tailnet_v4(ctx: Context) -> str:
    v = ctx.state.facts.get("tailnet_ipv4") or ""
    if v:
        return v
    try:
        return str(json.loads(ctx.path("/var/lib/sktailnet/facts.json").read_text()).get("ipv4") or "")
    except (OSError, ValueError):
        return ""


def public_ip(ctx: Context) -> str:
    v = _s(ctx)["public_address"]["ipv4"]
    if v == "auto" or not v:
        v = ctx.state.facts.get("public_ipv4") or ""
    try:
        return str(ipaddress.ip_address(v)) if v else ""
    except ValueError:
        return ""


def decision_wait(ctx: Context) -> float:
    interval = int(((_s(ctx)["overrides"].get("sksec") or {}).get("BOUNCER_UPDATE_INTERVAL_SECONDS")) or 60)
    return 2 * interval + 30


# ---------------------------------------------------------------- checks ----

def check_swarm(ctx: Context, o: Opts) -> CheckResult:
    info, nodes = swarm_info(ctx), swarm_nodes(ctx)
    ok = (str(info.get("LocalNodeState", "")).lower() == "active" and bool(info.get("ControlAvailable"))
          and len(nodes) == 1 and nodes[0].get("Status") == "Ready" and nodes[0].get("Availability") == "Active")
    if ok:
        return _r("swarm.single_node", PASS, "One Swarm node, a manager, active")
    return _r("swarm.single_node", FAIL, "Swarm is not a single active manager node",
              f"{len(nodes)} node(s), state {info.get('LocalNodeState') or 'unknown'}",
              "run `docker node ls`; the starter estate is one node", nodes=len(nodes))


def expected_services(ctx: Context) -> list[str]:
    names = [EDGE_SERVICE, "sksec-prod_crowdsec"] + settings_mod.sso_services(ctx.settings)
    if is_tunnel(ctx):
        names.append("skdoor-prod_cloudflared")
    names += [f"skapp-{a.name}-prod_app" for a in ctx.apps() if a.kind == "container"]
    return names


def check_replicas(ctx: Context, o: Opts) -> CheckResult:
    have = service_replicas(ctx)
    if not have:
        return _r("services.replicas", FAIL, "No Swarm services are running", "", "run `sk-estate up --execute`")
    missing = [n for n in expected_services(ctx) if n not in have]
    short = [f"{n} {r}/{w}" for n, (r, w) in sorted(have.items()) if r < w]
    if missing or short:
        detail = "; ".join(x for x in (("missing: " + ", ".join(missing)) if missing else "",
                                        ("below replicas: " + ", ".join(short)) if short else "") if x)
        return _r("services.replicas", FAIL, "A service is missing or below its replicas", detail,
                  "read `docker service ps --no-trunc <service>`, then `sk-estate up --execute`",
                  services={n: f"{r}/{w}" for n, (r, w) in sorted(have.items())})
    return _r("services.replicas", PASS, f"{len(have)} services at full replicas")


def check_images(ctx: Context, o: Opts) -> CheckResult:
    names = sorted(service_replicas(ctx))
    if not names:
        return _r("images.pinned", WARN, "No service is running, so no image was checked", "", "run `sk-estate up --execute`")
    images = service_images(ctx, names)
    if names and not images:
        return _r("images.pinned", FAIL, "Cannot read the service images", "docker service inspect gave nothing",
                  "check that Docker answers (`docker info`)")
    floating = {n: i for n, i in images.items() if not image_is_pinned(i)}
    if floating:
        return _r("images.pinned", FAIL, "A running image has a floating tag",
                  ", ".join(f"{n} ({i.split('@')[0]})" for n, i in sorted(floating.items())),
                  "pin it to an exact version, ideally with an @sha256 digest, then `sk-estate up --execute`",
                  floating=sorted(floating))
    return _r("images.pinned", PASS, f"{len(images)} service image(s), all pinned")


def check_framework_pin(ctx: Context, o: Opts) -> CheckResult:
    ref = _s(ctx).get("framework_ref")
    fw = ctx.instance / "framework"
    if not ref:
        return _r("pins.framework", WARN, "estate.yml has no framework_ref", "", "set framework_ref to a released skstacks-vX.Y.Z tag")
    if not fw.is_dir():
        return _r("pins.framework", FAIL, "The framework/ checkout is missing", str(fw), "run `sk-estate init --update`")
    head = ctx.runner.run(["git", "-C", str(fw), "rev-parse", "HEAD"], timeout=20)
    want = ctx.runner.run(["git", "-C", str(fw), "rev-parse", f"{ref}^{{commit}}"], timeout=20)
    if not head.ok or not want.ok or not head.out.strip() or not want.out.strip():
        return _r("pins.framework", FAIL, f"Cannot compare framework/ with {ref}", "", f"check that the tag {ref} exists in framework/")
    if head.out.strip() != want.out.strip():
        return _r("pins.framework", FAIL, f"framework/ is not at {ref}", f"HEAD {head.out.strip()[:12]}, {ref} is {want.out.strip()[:12]}",
                  f"git -C {fw} checkout {ref}, then `sk-estate up --execute`")
    return _r("pins.framework", PASS, f"framework/ is at {ref}")


def check_tls(ctx: Context, o: Opts) -> CheckResult:
    probe = o.tls or tls_probe
    hosts = sorted({sso_host(ctx), dashboard_app(ctx).host, *[a.host for a in ctx.apps()]})
    bad, rows = [], {}
    for h in hosts:
        res = probe(h)
        rows[h] = res.get("days_left")
        if not res.get("ok"):
            bad.append(f"{h}: {res.get('reason') or 'not valid'}")
        elif (res.get("days_left") or 0) <= CERT_MIN_DAYS:
            bad.append(f"{h}: {int(res.get('days_left') or 0)} day(s) left")
    if bad:
        return _r("tls.certs", FAIL, "A certificate is missing, self-signed, wrong or about to end", "; ".join(bad),
                  "a new name needs a few minutes for Let's Encrypt; read `docker service logs skfence-prod_traefik`, then run doctor again",
                  days_left=rows)
    return _r("tls.certs", PASS, f"{len(hosts)} host(s) serve a valid certificate for more than {CERT_MIN_DAYS} days")


def check_dashboard(ctx: Context, o: Opts) -> CheckResult:
    d = dashboard_app(ctx)
    v = edge_answers(ctx, d)
    if v.ok:
        return _r("edge.dashboard_private", PASS, "The Traefik dashboard is not open", v.detail)
    return _r("edge.dashboard_private", FAIL, "The Traefik dashboard is reachable without the gate", v.detail,
              "set skfence DASHBOARD_AUTH_MODE: sso (the starter default) and run `sk-estate up --execute --from edge.final`")


def check_sso_up(ctx: Context, o: Opts) -> CheckResult:
    up = services_up(ctx, settings_mod.sso_services(ctx.settings))
    if not up.ok:
        return _r("gate.sso_up", FAIL, "The SSO gate is not running", up.detail, "run `sk-estate up --execute --from gate`")
    code, _ = curl_status(ctx, sso_host(ctx), SSO_PATH)
    if code != 200:
        return _r("gate.sso_up", FAIL, "The SSO gate does not answer", f"{sso_host(ctx)}{SSO_PATH} gave {code}, want 200",
                  "read `docker service logs sksso-prod_server`, then `sk-estate up --execute --from gate`")
    return _r("gate.sso_up", PASS, "The SSO gate answers")


def check_gate_closed(ctx: Context, o: Opts) -> CheckResult:
    apps = [a for a in ctx.apps() if a.effective == "sso"]
    bad = []
    for a in apps:
        v = edge_answers(ctx, a)
        if not v.ok:
            bad.append(v.detail)
    if not bad and apps and not o.no_outside and _s(ctx)["profile"] != "tailnet":
        sso = sso_host(ctx)
        for a in apps:
            code, redirect = http_status(ctx, a.host, a.health or "/", verify=True)
            if not (code in (301, 302, 303, 307, 308) and urlsplit(redirect).hostname == sso):
                bad.append(f"from outside, {a.host} (sso) answered {code or 'nothing'}, want a redirect to {sso}")
    if bad:
        return _r("gate.closed", FAIL, "An app that needs a login answers without one", "; ".join(bad),
                  "check the app's middlewares in `docker service inspect` and skfence DROP_FORWARDED_HEADERS, then `sk-estate up --execute --from edge.final`")
    return _r("gate.closed", PASS, f"{len(apps)} app(s) behind the gate send a visitor to the login" if apps else "No app asks for a login")


def check_admin_group(ctx: Context, o: Opts) -> CheckResult:
    state, detail = _ak(ctx, "query")
    if state == "member":
        return _r("gate.admin_group", PASS, f"{ADMIN_USER} is in {admin_group(ctx)}")
    return _r("gate.admin_group", FAIL, "Nobody can pass the gate", f"{ADMIN_USER} is not in {admin_group(ctx)} ({detail})",
              "run `sk-estate up --execute --from gate.admin`")


BOOTSTRAP_VARS = ("AUTHENTIK_BOOTSTRAP_PASSWORD", "AUTHENTIK_BOOTSTRAP_TOKEN")
SSO_BOOTSTRAP_SERVICES = ("sksso-prod_server", "sksso-prod_worker")


def bootstrap_in_spec(ctx: Context) -> dict[str, list[str]] | None:
    """{service: bootstrap variable NAMES in its spec}; None when the specs cannot be read. Values are never kept."""
    p = ctx.runner.run(["docker", "service", "inspect", "--format",
                        "{{.Spec.Name}} {{json .Spec.TaskTemplate.ContainerSpec.Env}}", *SSO_BOOTSTRAP_SERVICES], timeout=60)
    if not p.ok:
        return None
    found: dict[str, list[str]] = {}
    for line in p.out.splitlines():
        name, _, raw = line.partition(" ")
        try:
            env = json.loads(raw) or []
        except ValueError:
            continue
        names = sorted({e.split("=", 1)[0] for e in env if isinstance(e, str)} & set(BOOTSTRAP_VARS))
        if names:
            found[name] = names
    return found


BOOTSTRAP_TOKEN_PATH = "/api/v3/core/tokens/?identifier=authentik-bootstrap-token"


CURL_BAD_CA_FILE = 77       # curl: the CA bundle file could not be read
CURL_PEER_VERIFY = 60       # curl: the server certificate did not verify against the trust store in use


class BundleProblem(Exception):
    """tls.ca_bundle is set but cannot be used: the message names the setting and says why."""


def bootstrap_token_exists(ctx: Context) -> bool | None:
    """Does Authentik still hold the bootstrap token object? None when that cannot be told (no API token,
    the API unreachable or refusing, or, with no tls.ca_bundle, a certificate the system trust store does not
    know). Raises BundleProblem when tls.ca_bundle is set and the file is missing, unreadable or does not
    verify the edge certificate. The token goes to curl on stdin, never in an argument."""
    # This relies on `api_token` (the sksso vault's API token, rendered by instance.py) being the SAME value as the
    # bootstrap token: the bootstrap token is the only credential this tool holds that Authentik accepts here.
    token = (ctx.secrets() or {}).get("sksso_bootstrap_token")
    if not token:
        return None
    host = settings_mod.sso_host(ctx.settings)
    # No -k, ever: the admin token only goes to an edge whose certificate verifies for the name. By default that is
    # the system trust store (what tls.certs uses), so an internal or staging CA reads as "cannot tell"; set
    # tls.ca_bundle in estate.yml to verify against that CA's bundle with --cacert instead.
    bundle = ((ctx.settings.get("tls") or {}).get("ca_bundle") or "")
    argv = ["curl", "-s", "--max-time", "15", "--resolve", f"{host}:443:127.0.0.1"]
    if bundle:
        path = ctx.path(bundle)
        if not path.is_file() or not os.access(path, os.R_OK):
            raise BundleProblem(f"tls.ca_bundle is {bundle}, which is missing or not readable on this host")
        argv += ["--cacert", bundle]
    p = ctx.runner.run(argv + ["-H", "@-", f"https://{host}{BOOTSTRAP_TOKEN_PATH}"],
                       input=f"Authorization: Bearer {token}\n", timeout=30)
    if bundle and p.rc == CURL_BAD_CA_FILE:
        raise BundleProblem(f"tls.ca_bundle is {bundle}, which curl could not read as a CA bundle")
    if bundle and p.rc == CURL_PEER_VERIFY:
        raise BundleProblem(f"TLS verification of {host} did not verify against {bundle} (tls.ca_bundle): the "
                            "edge certificate is not signed by a CA in that file, or its name or dates are wrong")
    if not p.ok:
        return None
    try:
        data = json.loads(p.out)
    except ValueError:
        return None
    results = data.get("results") if isinstance(data, dict) else None
    return bool(results) if isinstance(results, list) else None


def check_bootstrap_retired(ctx: Context, o: Opts) -> CheckResult:
    """The first admin's password and a non-expiring admin API token are created at Authentik's first start;
    the token object stays in the database after the variable is gone."""
    if not any(n in service_replicas(ctx) for n in SSO_BOOTSTRAP_SERVICES):
        return _r("sso.bootstrap_retired", SKIP, "SSO is not running, so its bootstrap settings were not checked")
    found = bootstrap_in_spec(ctx)
    if found is None:
        return _r("sso.bootstrap_retired", SKIP, "The SSO service specs could not be read")
    try:
        token = bootstrap_token_exists(ctx)
    except BundleProblem as e:
        # FAIL, not SKIP or WARN: the operator named a bundle and this check cannot do its job with it, and
        # tls.certs fails the same way for a certificate that does not verify. Nothing was sent to the edge.
        still = ("; still deployed: " + "; ".join(f"{svc} has {', '.join(v)}" for svc, v in sorted(found.items()))
                 if found else "")
        return _r("sso.bootstrap_retired", FAIL, "The SSO API could not be verified with the configured CA bundle",
                  f"{e}. The bootstrap token object was not checked{still}", "fix the file, or set tls.ca_bundle in estate.yml "
                  "to the bundle that signed the edge certificate (or remove it to use the system trust store)")
    nxt = ("after you have signed in as the admin: set overrides.sksso.BOOTSTRAP_RETIRED: true in estate.yml, run "
           "`sk-estate up --execute --from gate`, then retire the token (v1/ansible/optional/sksso/README.md, "
           "\"Retiring the bootstrap token\")")
    if found:
        detail = "; ".join(f"{svc} has {', '.join(v)}" for svc, v in sorted(found.items()))
        return _r("sso.bootstrap_retired", WARN, "The SSO bootstrap password or token is still deployed",
                  detail + " (anyone with Docker access can read them with `docker service inspect`, and the token "
                  "never expires)", nxt, services=sorted(found), token_object=token)
    if token:
        return _r("sso.bootstrap_retired", WARN, "The SSO bootstrap token still exists in Authentik",
                  "no service spec carries it any more, but the non-expiring admin token object "
                  "`authentik-bootstrap-token` is still in the database", "run retire-bootstrap-token.sh (sksso README, "
                  "\"Retiring the bootstrap token\")", token_object=True)
    if token is None:
        why = ("the Authentik API did not answer or it refused the API token (the configured tls.ca_bundle was "
               "not rejected)" if (ctx.settings.get("tls") or {}).get("ca_bundle") else
               "the Authentik API did not answer, its certificate did not verify against the system trust store "
               "(if the edge uses an internal or staging CA, set tls.ca_bundle in estate.yml to its bundle), or it "
               "refused the API token")
        return _r("sso.bootstrap_retired", SKIP, "The SSO bootstrap token object was not checked",
                  "no bootstrap password or token is in the SSO service specs, but " + why)
    return _r("sso.bootstrap_retired", PASS, "No bootstrap password or token in the SSO service specs or in Authentik")


def check_public_listed(ctx: Context, o: Opts) -> CheckResult:
    pub = [a for a in ctx.apps() if a.effective == "public"]
    if not pub:
        return _r("public.listed", PASS, "No app is public: every app is behind the gate or the tailnet")
    bad = []
    for a in pub:
        v = edge_answers(ctx, a)
        if not v.ok:
            bad.append(v.detail)
    names = ", ".join(a.host for a in pub)
    if bad:
        return _r("public.listed", FAIL, "A public app does not answer", "; ".join(bad), "read the app's logs, then `sk-estate up --execute --from apps`")
    return _r("public.listed", PASS, f"{len(pub)} public app(s), open to anyone by your choice: {names}", public=[a.host for a in pub])


def check_private_refused(ctx: Context, o: Opts) -> CheckResult:
    names = private_names(ctx)
    if not names:
        return _r("private.refused_from_tunnel", SKIP, "No private name to test")
    bad = []
    dash = dashboard_app(ctx).host
    for h in names:
        path = DASHBOARD_PATH if h == dash else "/"
        code, _ = curl_status(ctx, h, path)
        if code != 404:
            bad.append(f"{h} answered {code} to a client off the tailnet, want 404")
        if is_tunnel(ctx):
            seen = probe_from_door(ctx, h, path)
            if seen != 404:
                bad.append(f"{h} answered {seen or 'nothing'} to a forged Host through the connector's network, want 404")
    if bad:
        return _r("private.refused_from_tunnel", FAIL, "A private name is reachable from outside the tailnet", "; ".join(bad),
                  "run `sk-estate up --execute --from edge`; check skfence PRIVATE_CLIENT_CIDRS and the app's visibility",
                  names=names)
    return _r("private.refused_from_tunnel", PASS, f"{len(names)} private name(s) answer 404 off the tailnet", names=names)


def _spec(ctx: Context) -> dict:
    try:
        data = json.loads(ctx.path("/var/data/config/skdoor-prod/cloudflare-spec.json").read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def door_status(ctx: Context):
    if "door_status" not in ctx.cache:
        ctx.cache["door_status"] = cf_status(ctx, Door().content(ctx))
    return ctx.cache["door_status"]


def check_ingress_clean(ctx: Context, o: Opts) -> CheckResult:
    if not is_tunnel(ctx):
        return _r("private.ingress_clean", SKIP, "No tunnel in this profile")
    spec = _spec(ctx)
    if not spec:
        return _r("private.ingress_clean", FAIL, "The door's spec file is missing", "", "run `sk-estate up --execute --from door`")
    vis = {h.get("name"): h.get("visibility") for h in spec.get("hosts") or []}
    leaks = [n for n in private_names(ctx) if vis.get(n) in ("public", "sso")]
    if leaks:
        return _r("private.ingress_clean", FAIL, "A private name is on the tunnel's ingress list", ", ".join(leaks),
                  "run `sk-estate up --execute --from door`", names=leaks)
    if o.no_outside:
        return _r("private.ingress_clean", PASS, "No private name is planned for the ingress (live ingress not read: --no-outside)")
    body, bad = door_status(ctx)
    if bad is not None:
        return _r("private.ingress_clean", FAIL, "Cannot read the live ingress", bad.detail, "run `sk-estate up --execute --from door`")
    if not ((body.get("status") or {}).get("ingress_matches")):
        return _r("private.ingress_clean", FAIL, "The live ingress differs from the plan (which has no private name and ends with the 404 rule)", "",
                  "run `sk-estate up --execute --from door`")
    return _r("private.ingress_clean", PASS, "The live ingress lists no private name and ends with the 404 rule")


def tailscale_masquerades(ctx: Context) -> bool | None:
    """True when this node's Tailscale still masquerades tailnet traffic (`tailscale debug prefs`, field NoSNAT).

    Tailscale's default rewrites the source of every packet that arrives on tailscale0 once Docker has
    forwarded it to Traefik, so a client-IP rule sees the bridge gateway and a tailnet peer gets a 404.
    The probe below runs on this machine and never crosses tailscale0, so only the pref shows it.
    None when the prefs cannot be read (command fails, bad JSON, no NoSNAT field): that proves nothing, so it is not a finding.
    """
    p = ctx.runner.run(["tailscale", "debug", "prefs"], timeout=20)
    if not p.ok:
        return None
    try:
        prefs = json.loads(p.out)
    except ValueError:
        return None
    if not isinstance(prefs, dict) or "NoSNAT" not in prefs:
        return None
    return prefs["NoSNAT"] is not True


def check_private_tailnet(ctx: Context, o: Opts) -> CheckResult:
    if not ts_on(ctx):
        return _r("private.reachable_tailnet", SKIP, "Tailscale is off")
    ip = tailnet_v4(ctx)
    if not ip:
        return _r("private.reachable_tailnet", FAIL, "This machine has no tailnet address", "", "run `sk-estate up --execute --from tailnet`")
    apps = [a for a in ctx.apps() if a.effective in ("private", "private-sso")]
    targets = [(a.host, a.health or "/", a.effective) for a in apps] + [(dashboard_app(ctx).host, "/dashboard/", "private-sso")]  # skfence's dashboard routers match only /api, /dashboard, /dashboard/
    bad = []
    for host, path, eff in targets:
        code, redirect = http_status(ctx, host, path, ip=ip)
        ok = (code in (301, 302, 303, 307, 308) and urlsplit(redirect).hostname == sso_host(ctx)) if eff == "private-sso" else (200 <= code < 400 or code == 401)
        if not ok:
            bad.append(f"{host} answered {code or 'nothing'} on the tailnet address")
    masq = tailscale_masquerades(ctx)
    if masq:
        bad.insert(0, "tailscale debug prefs: NoSNAT is false, so tailnet traffic is masqueraded and the edge sees the Docker gateway, not the peer")
    if bad:
        if masq:
            return _r("private.reachable_tailnet", FAIL, "Tailscale masquerades tailnet traffic, so private names refuse tailnet peers", "; ".join(bad),
                      "run `sk-estate up --execute --from tailnet` (the sktailnet step sets it), or `sudo tailscale set --snat-subnet-routes=false`, "
                      "then re-run doctor; if a name still fails, check `tailscale status`, skfence PRIVATE_CLIENT_CIDRS and skhostfw TAILNET_TCP_PORTS")
        return _r("private.reachable_tailnet", FAIL, "A private name does not answer on the tailnet", "; ".join(bad),
                  "check `tailscale status`, skfence PRIVATE_CLIENT_CIDRS and skhostfw TAILNET_TCP_PORTS")
    return _r("private.reachable_tailnet", PASS, f"{len(targets)} private name(s) answer on the tailnet address",
              "NoSNAT pref unreadable, not checked" if masq is None else "")


def check_tunnel(ctx: Context, o: Opts) -> CheckResult:
    if not is_tunnel(ctx):
        return _r("tunnel.healthy", SKIP, "No tunnel in this profile")
    up = services_up(ctx, ["skdoor-prod_cloudflared"])
    if not up.ok:
        return _r("tunnel.healthy", FAIL, "The tunnel connector is not running", up.detail, "run `sk-estate up --execute --from door`")
    cid = _container(ctx, "skdoor-prod_cloudflared")
    ready = ctx.runner.run(["docker", "exec", cid, "cloudflared", "tunnel", "--metrics", "127.0.0.1:20241", "ready"], timeout=30) if cid else None
    if ready is None or not ready.ok:
        return _r("tunnel.healthy", FAIL, "The connector is not ready", "", "read `docker service logs skdoor-prod_cloudflared`")
    if o.no_outside:
        return _r("tunnel.healthy", PASS, "The connector is running and ready (Cloudflare not asked: --no-outside)")
    body, bad = door_status(ctx)
    if bad is not None:
        return _r("tunnel.healthy", FAIL, "Cloudflare does not report the tunnel", bad.detail, "run `sk-estate up --execute --from door`")
    t = (body.get("status") or {}).get("tunnel") or {}
    if t.get("status") != "healthy":
        return _r("tunnel.healthy", FAIL, "Cloudflare says the tunnel is not healthy", f"status {t.get('status', 'unknown')}",
                  "read `docker service logs skdoor-prod_cloudflared`, then `sk-estate up --execute --from door`")
    return _r("tunnel.healthy", PASS, "The connector is ready and Cloudflare reports the tunnel healthy")


def check_dns(ctx: Context, o: Opts) -> CheckResult:
    if o.no_outside:
        return _r("dns.records", SKIP, "Cloudflare not asked: --no-outside")
    body, bad = door_status(ctx)
    if bad is not None:
        return _r("dns.records", FAIL, "Cannot read the DNS records", bad.detail, "run `sk-estate up --execute --from door`")
    rows = (body.get("status") or {}).get("dns") or []
    wrong = [d.get("name", "?") for d in rows if not d.get("ok")]
    if wrong:
        return _r("dns.records", FAIL, "A DNS record differs from the plan", ", ".join(wrong), "run `sk-estate up --execute --from door`", names=wrong)
    return _r("dns.records", PASS, f"{len(rows)} DNS record(s) as planned")


def crowdsec_rows(ctx: Context) -> list | None:
    cid = _container(ctx, "sksec-prod_crowdsec")
    if not cid:
        return None
    p = ctx.runner.run(["docker", "exec", cid, "cscli", "bouncers", "list", "-o", "json"], timeout=60)
    try:
        rows = json.loads(p.out) if p.ok else None
    except ValueError:
        return None
    return rows if isinstance(rows, list) else None


def check_bouncer(ctx: Context, o: Opts) -> CheckResult:
    if not ctx.crowdsec_on():
        return _r("shield.bouncer_live", FAIL, "CrowdSec is off at the edge", "", "run `sk-estate up --execute --from edge.final`")
    rows = crowdsec_rows(ctx)
    if rows is None:
        return _r("shield.bouncer_live", FAIL, "CrowdSec does not answer", "no crowdsec container, or `cscli` failed",
                  "run `sk-estate up --execute --from shield`")
    problem = bouncer_pull_problem(ctx, rows)
    if problem:
        return _r("shield.bouncer_live", FAIL, "The edge bouncer is not live", problem, "read `docker service logs sksec-prod_crowdsec`")
    return _r("shield.bouncer_live", PASS, "The Traefik bouncer is registered and pulling decisions")


def _client_probe(ctx: Context, addr: str, path: str = SSO_PATH) -> Callable[[], int]:
    """A request to a default@file route that CrowdSec sees as coming from `addr`, and its status."""
    host = sso_host(ctx)
    if is_tunnel(ctx):
        return lambda: probe_from_door(ctx, host, path, xff=addr)
    return lambda: http_status(ctx, host, path, ip=addr)[0]


def _ban_address(ctx: Context, o: Opts) -> str | None:
    """tunnel: a documentation address sent in X-Forwarded-For; direct: this machine's own public address,
    only when the operator asks (it is a real address: the estate's own requests to its names come from it)."""
    if is_tunnel(ctx):
        return BAN_IP
    return public_ip(ctx) if _s(ctx)["profile"] == "direct" and o.ban_public else None


def existing_decisions(ctx: Context, cid: str, addr: str) -> list | None:
    """CrowdSec decisions already on `addr` ([] none; None when they cannot be read)."""
    p = ctx.runner.run(["docker", "exec", cid, "cscli", "decisions", "list", "--ip", addr, "-o", "json"], timeout=60)
    if not p.ok:
        return None
    try:
        rows = json.loads(p.out.strip() or "null")
    except ValueError:
        return None
    return rows if isinstance(rows, list) else []


def check_ban(ctx: Context, o: Opts) -> CheckResult:
    if _s(ctx)["profile"] == "tailnet":
        return _r("shield.ban_enforced", SKIP, "Nothing is public in the tailnet profile")
    if _s(ctx)["profile"] == "direct" and not o.ban_public:
        return _r("shield.ban_enforced", WARN, "Needs --ban-public-address in the direct profile",
                  "the test bans this machine's own public address for a few minutes, so requests the estate makes to its own names "
                  "(sign-in callbacks, webhooks) and LAN clients behind hairpin NAT fail meanwhile",
                  "run `sk-estate doctor --check shield.ban_enforced --ban-public-address` in a quiet moment")
    addr = _ban_address(ctx, o)
    if not addr:
        return _r("shield.ban_enforced", SKIP, "This machine's public address is not known", "", "set public_address.ipv4 in estate.yml")
    allow = [ipaddress.ip_network(c, strict=False) for c in render_roles(ctx)["sksec"]["sksec"].get("ALLOWLIST_CIDRS") or []]
    if _s(ctx)["profile"] == "direct" and any(ipaddress.ip_address(addr) in n for n in allow if n.version == ipaddress.ip_address(addr).version):
        return _r("shield.ban_enforced", WARN, f"{addr} is on sksec's allow list, so CrowdSec would refuse to ban it",
                  "an address in ALLOWLIST_CIDRS (private ranges, such as a machine behind NAT, and the tailnet) is never banned, so the ban cannot be proven from it",
                  "run this check from a machine with a public address (public_address.ipv4 must be that address), or accept that the ban is not proven here")
    cid = _container(ctx, "sksec-prod_crowdsec")
    if not cid:
        return _r("shield.ban_enforced", FAIL, "CrowdSec is not running", "", "run `sk-estate up --execute --from shield`")
    have = existing_decisions(ctx, cid, addr)
    if have is None:
        return _r("shield.ban_enforced", FAIL, "Cannot list CrowdSec's decisions", "", "read `docker service logs sksec-prod_crowdsec`")
    if have:
        return _r("shield.ban_enforced", SKIP, f"A decision for {addr} already exists; doctor will not touch it", "",
                  "remove it yourself (`cscli decisions delete --ip ...`) or wait for it to expire, then run this check again")
    ask = _client_probe(ctx, addr)
    wait = decision_wait(ctx)
    before = ask()
    if before in (0, 403):
        return _r("shield.ban_enforced", FAIL, "The test request does not get a normal answer first", f"answered {before or 'nothing'}",
                  "run `sk-estate doctor --check gate.sso_up`")
    added = ctx.runner.run(["docker", "exec", cid, "cscli", "decisions", "add", "--ip", addr, "--duration", "5m",
                            "--type", "ban", "--reason", BAN_REASON], timeout=60)
    if not added.ok:
        return _r("shield.ban_enforced", FAIL, "Cannot add a test decision to CrowdSec", "", "read `docker service logs sksec-prod_crowdsec`")
    banned = lifted = False
    try:
        banned = wait_until(ctx, lambda: Verdict(ask() == 403), wait, 5).ok
    finally:  # always take our decision away again (nothing else existed on this address; it also expires after five minutes)
        ctx.runner.run(["docker", "exec", cid, "cscli", "decisions", "delete", "--ip", addr], timeout=60)
    if banned:
        lifted = wait_until(ctx, lambda: Verdict(ask() not in (0, 403)), wait, 5).ok
    if not banned:
        return _r("shield.ban_enforced", FAIL, "A banned address still gets through", f"{addr} was not refused within {int(wait)}s",
                  "check the bouncer (`shield.bouncer_live`) and that the edge default chain names crowdsec-bouncer@file")
    if not lifted:
        return _r("shield.ban_enforced", FAIL, "A lifted ban is still enforced", f"{addr} still gets 403; the test decision expires by itself in five minutes",
                  "wait five minutes and run doctor again")
    return _r("shield.ban_enforced", PASS, f"{addr} was banned, refused with 403, and let back in")


def access_log_has(ctx: Context, addr: str, nonce: str) -> bool:
    """A line of the current access log that this run's probe wrote: the nonce is in its request (path, query or request line), ClientHost is `addr`."""
    base = ctx.path("/var/data/logs/skfence-prod/traefik")
    for f in sorted(base.glob("*/access.log")) if base.is_dir() else []:
        try:
            with open(f, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - 262144))
                lines = fh.read().decode(errors="replace").splitlines()
        except OSError:
            continue
        for ln in reversed(lines):
            try:
                row = json.loads(ln)
                if row.get("ClientHost") == addr and any(nonce in str(v) for v in row.values()):
                    return True
            except (ValueError, AttributeError):
                continue
    return False


def check_real_ip(ctx: Context, o: Opts) -> CheckResult:
    if _s(ctx)["profile"] == "tailnet":
        return _r("shield.real_ip", SKIP, "Nothing is public in the tailnet profile")
    addr = REALIP_IP if is_tunnel(ctx) else public_ip(ctx)
    if not addr:
        return _r("shield.real_ip", SKIP, "This machine's public address is not known", "", "set public_address.ipv4 in estate.yml")
    nonce = o.nonce or uuid.uuid4().hex[:16]
    _client_probe(ctx, addr, f"{SSO_PATH}?sk-estate-probe={nonce}")()  # a 200 route: the access log records it
    if wait_until(ctx, lambda: Verdict(access_log_has(ctx, addr, nonce)), 30, 3).ok:
        return _r("shield.real_ip", PASS, "The access log records the visitor's address")
    return _r("shield.real_ip", FAIL, "The access log does not show the visitor's address", f"no line for this probe with ClientHost {addr}",
              "check skfence TRUSTED_PROXIES (the tunnel's subnet) and run `sk-estate up --execute --from edge`")


def expected_ports(ctx: Context, guarded: bool) -> set[int]:
    """80 and 443 are the edge. 8082 and the Swarm ports are open to the world unless the host firewall closes them."""
    fw = (_s(ctx)["overrides"].get("skhostfw") or {})
    ports = {80, 443} | ({8082, 2377, 7946} if guarded else set()) | {int(fw.get("SSH_PORT", 22))}
    ports |= {int(p) for p in fw.get("PUBLIC_TCP_PORTS") or [] if str(p).isdigit()}
    ports |= {int(r["port"]) for r in fw.get("EXTRA_ALLOW") or [] if isinstance(r, dict) and str(r.get("port", "")).isdigit()}
    ports |= {a.port for a in ctx.apps() if a.kind == "host"}
    return ports


def check_ports(ctx: Context, o: Opts) -> CheckResult:
    guarded = firewall_loaded(ctx)
    want = expected_ports(ctx, guarded)
    tail = [ipaddress.ip_network(c, strict=False) for c in settings_mod.effective_private_client_cidrs(_s(ctx))]
    odd = []
    for addr, port in listeners(ctx):
        if is_loopback(addr) or port in want:
            continue
        try:
            if any(ipaddress.ip_address(addr) in n for n in tail):
                continue  # bound to the tailnet address only
        except ValueError:
            pass
        odd.append(f"{addr}:{port}")
    if not odd:
        return _r("ports.listening", PASS, "Nothing unexpected listens off loopback")
    odd = sorted(set(odd))
    return _r("ports.listening", WARN if guarded else FAIL, "Something unexpected listens off loopback",
              ", ".join(odd) + ("; the host firewall refuses it from outside" if guarded else "; no host firewall protects it"),
              "stop it, bind it to 127.0.0.1, or add the port to overrides.skhostfw.EXTRA_ALLOW", listeners=odd)


def check_firewall(ctx: Context, o: Opts) -> CheckResult:
    if not _s(ctx)["firewall"]["enabled"]:
        return _r("firewall.active", WARN, "The host firewall is switched off in estate.yml", "",
                  "set firewall.enabled: true, then `sk-estate up --execute --from firewall`")
    v = Firewall().verify(ctx)
    if v.ok:
        return _r("firewall.active", PASS, "The host firewall table is loaded", v.detail)
    if v.stale:  # the table is loaded; only the recorded baseline is out of date
        return _r("firewall.active", WARN, "The host firewall table is loaded, its baseline is out of date", v.detail, v.next_action)
    return _r("firewall.active", FAIL, "The host firewall is not active", v.detail, v.next_action)


def check_ssh(ctx: Context, o: Opts) -> CheckResult:
    port = int(((_s(ctx)["overrides"].get("skhostfw") or {}).get("SSH_PORT")) or 22)
    if _s(ctx)["ssh"]["tailnet_only"]:
        if not _s(ctx)["firewall"]["enabled"]:
            return _r("ssh.exposure", FAIL, "ssh.tailnet_only is set but the firewall is off", "", "set firewall.enabled: true")
        try:
            rules = ctx.path("/etc/skhostfw/skhostfw.nft").read_text()
        except OSError:
            return _r("ssh.exposure", FAIL, "Cannot read the firewall rule file", "", "run `sk-estate up --execute --from firewall`")
        open_all = re.search(rf"^\s*tcp dport {port} accept\s*$", rules, re.M) is not None
        on_tailnet = re.search(rf'iifname "[^"]+" tcp dport {port} accept', rules) is not None
        if open_all or not on_tailnet:
            return _r("ssh.exposure", FAIL, "SSH is open beyond the tailnet", "the firewall has an SSH rule for every interface" if open_all else "no tailnet SSH rule",
                      "run `sk-estate up --execute --from firewall --console` at the machine")
        return _r("ssh.exposure", PASS, "SSH is limited to the tailnet")
    if _s(ctx)["profile"] == "direct":
        return _r("ssh.exposure", WARN, "SSH is reachable from the internet", f"port {port} is open to everyone",
                  "set ssh.tailnet_only: true (needs Tailscale) or use keys only and fail2ban-style limits")
    return _r("ssh.exposure", PASS, "SSH is not published to the internet by this estate")


def bridge_allow_missing(ctx: Context, hosts) -> list[str]:
    """With skhostfw BRIDGE_POLICY restricted, the host apps whose port no BRIDGE_ALLOW entry opens on
    docker_gwbridge (the edge reaches them there), each with the exact line to add."""
    fw = _s(ctx)["overrides"].get("skhostfw") or {}
    if fw.get("BRIDGE_POLICY") != "restricted" or not _s(ctx)["firewall"]["enabled"]:
        return []
    allow = fw.get("BRIDGE_ALLOW")
    allow = [] if allow is None else allow  # the role default (DNS only) opens no host app
    out = []
    for a in hosts:
        if not any(isinstance(r, dict) and r.get("proto") == "tcp" and r.get("port") == a.port
                   and (r.get("iface") or "docker_gwbridge") == "docker_gwbridge" for r in allow if isinstance(allow, list)):
            out.append(f"{a.name}: skhostfw BRIDGE_POLICY is restricted and BRIDGE_ALLOW has no entry for port {a.port}, so the edge "
                       f"answers 503/504 (add `{{proto: tcp, port: {a.port}, iface: docker_gwbridge}}` to overrides.skhostfw.BRIDGE_ALLOW)")
    return out


def check_host_apps(ctx: Context, o: Opts) -> CheckResult:
    hosts = [a for a in ctx.apps() if a.kind == "host"]
    if not hosts:
        return _r("host_apps.bind", SKIP, "No host app")
    gw = gwbridge_gateway(ctx.runner)
    live = listeners(ctx)
    bad, warn = [], bridge_allow_missing(ctx, hosts)
    for a in hosts:
        addrs = [ad for ad, p in live if p == a.port]
        if not addrs:
            bad.append(f"{a.name}: nothing listens on port {a.port}")
        elif all(is_loopback(x) for x in addrs):
            bad.append(f"{a.name}: listens on loopback only, so the edge cannot reach it (bind it to {gw or 'the docker_gwbridge gateway'})")
        elif any(x in ("0.0.0.0", "::", "*") for x in addrs):
            warn.append(f"{a.name}: listens on every address" + ("" if _s(ctx)["firewall"]["enabled"] and firewall_loaded(ctx)
                                                                  else ", and no host firewall closes it: it can bypass the gate"))
        elif gw and gw not in addrs:
            bad.append(f"{a.name}: listens on {', '.join(addrs)}, not the gateway {gw}")
    if bad:
        return _r("host_apps.bind", FAIL, "A host app cannot be reached by the edge", "; ".join(bad),
                  f"make the process listen on {gw or 'the docker_gwbridge gateway address'} (see `sk-estate app add --kind host`)")
    if not _s(ctx)["firewall"]["enabled"]:
        warn.append("firewall.enabled is false: nothing keeps outside clients off the host app's port")
    if warn:
        return _r("host_apps.bind", WARN, "A host app listens more widely than it needs to", "; ".join(warn),
                  f"bind it to {gw or 'the docker_gwbridge gateway address'} instead")
    return _r("host_apps.bind", PASS, f"{len(hosts)} host app(s) listen on the gateway only")


def _world_readable_secrets(root: Path, cap: int = 10) -> list[str]:
    found: list[str] = []
    base_depth = len(root.parts)
    for dirpath, dirs, files in os.walk(root):
        if len(Path(dirpath).parts) - base_depth > 4:
            dirs[:] = []
        for f in files:
            if not SECRET_FILE_RE.search(f) and "secrets" not in Path(dirpath).parts[base_depth:]:
                continue
            p = Path(dirpath) / f
            try:
                st = p.lstat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_mode & 0o004:
                found.append(str(p))
                if len(found) >= cap:
                    return found
    return found


def check_secrets(ctx: Context, o: Opts) -> CheckResult:
    bad: list[str] = []
    if ctx.cache.get("secrets_error"):
        bad.append("the secrets vault cannot be decrypted: " + ctx.cache["secrets_error"])
    pw = Path(_s(ctx)["vault_password_file"])
    try:
        st = pw.stat()
        if st.st_mode & 0o077:
            bad.append(f"{pw} is mode {stat.S_IMODE(st.st_mode):04o}, want 0600")
    except OSError:
        bad.append(f"{pw} is missing")
    try:
        if ctx.instance.stat().st_mode & 0o077:
            bad.append(f"{ctx.instance} is open to group or others, want 0700")
    except OSError:
        pass
    vaults = [ctx.instance / instance_mod.SECRETS_FILE] + [ctx.instance / instance_mod.role_vault_rel(r) for r in settings_mod.ROLES]
    for v in vaults:
        if v.exists() and not vault_mod.is_encrypted(v):
            bad.append(f"{v.name} is not encrypted")
        elif v.exists() and v.stat().st_mode & 0o004:
            bad.append(f"{v.name} is world readable")
    cfg = ctx.path("/var/data/config")
    if cfg.is_dir():
        bad += [f"{p} is world readable" for p in _world_readable_secrets(cfg)]
    if bad:
        return _r("secrets.files", FAIL, "A secret file is exposed or unprotected", "; ".join(bad[:6]),
                  "chmod 600 the file (vault password file, vaults), or re-run `sk-estate init` for a missing vault", problems=bad)
    plain = []
    for f in sorted((ctx.instance / "apps").glob("*.yml")):
        try:
            d = yaml.safe_load(f.read_text())
        except (OSError, yaml.YAMLError):
            continue
        if isinstance(d, dict) and d.get("secret_env") is True:
            plain.append(str(d.get("name") or f.stem))
    if plain:
        return _r("secrets.files", WARN, "An app's secrets are in its service spec", "secret_env: true on " + ", ".join(plain)
                  + " (anyone with Docker access can read them with `docker service inspect`)",
                  "use an image that reads <VAR>_FILE and drop secret_env", apps=plain)
    return _r("secrets.files", PASS, "Vault password file 0600, vaults encrypted, no world readable secret file")


def check_time(ctx: Context, o: Opts) -> CheckResult:
    p = ctx.runner.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], timeout=15)
    v = p.out.strip() if p.ok else ""
    if v == "yes":
        return _r("time.sync", PASS, "The clock is synchronised")
    if v == "no":
        return _r("time.sync", FAIL, "The clock is not synchronised", "", "timedatectl set-ntp true (certificates and Tailscale need a correct clock)")
    return _r("time.sync", WARN, "Cannot tell whether the clock is synchronised", "timedatectl gave no answer",
              "make sure systemd-timesyncd or chrony runs")


def check_disk(ctx: Context, o: Opts) -> CheckResult:
    p = ctx.runner.run(["df", "-B1", "--output=avail", "/var/data"], timeout=15)
    rows = [x.strip() for x in p.out.splitlines() if x.strip().isdigit()]
    if not p.ok or not rows:
        return _r("disk.free", WARN, "Cannot read the free disk space", "", "run `df -h /var/data`")
    gib = int(rows[0]) / GIB
    warn_at, fail_at = DISK_GIB
    detail = f"{gib:.1f} GiB free on /var/data"
    if gib < fail_at:
        return _r("disk.free", FAIL, "The disk is nearly full", detail, "free space or use a bigger disk", gib=round(gib, 1))
    if gib < warn_at:
        return _r("disk.free", WARN, "The disk is getting full", detail, "free space soon", gib=round(gib, 1))
    return _r("disk.free", PASS, detail)




def _parse_time(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def check_backup_last(ctx: Context, o: Opts) -> CheckResult | None:
    """SE-11: how old the newest `sk-estate backup` is. No row at all unless backups are configured."""
    from . import backup as backup_mod

    return backup_mod.doctor_row(ctx.settings, ctx.instance, _parse_time(ctx.now()) or datetime.now(timezone.utc))


def check_backups(ctx: Context, o: Opts) -> CheckResult:
    now = _parse_time(ctx.now()) or datetime.now(timezone.utc)
    b = ctx.settings.get("backup")
    if isinstance(b, dict) and b.get("enabled"):  # configured: backups.last says how recent; this says what is covered
        from . import backup as backup_mod
        return _r("backups.status", PASS, "Backups go to " + backup_mod.target_label(b),
                  "covers the SSO database, the databases in backup.databases, the instance directory and /var/data; "
                  "not covered: anything outside those, and any database you did not list")
    d = ctx.path(DUMP_DIR)
    newest = 0.0
    if d.is_dir():
        for f in d.iterdir():
            try:
                st = f.stat()
                if st.st_size > 0:  # an empty dump is not a backup
                    newest = max(newest, st.st_mtime)
            except OSError:
                pass
    age_h = (now.timestamp() - newest) / 3600 if newest else None
    since = _parse_time((ctx.state.step("gate") or {}).get("finished_at") or "")
    gate_age_h = (now - since).total_seconds() / 3600 if since else 0
    if age_h is not None and age_h <= DUMP_MAX_AGE_H:
        return _r("backups.status", WARN, "Nothing leaves this machine", f"only SSO's database dump here ({int(age_h)} h old); not backed up: {NOT_BACKED_UP}",
                  "keep your own copy of the instance directory and /var/data until `sk-estate backup` exists")
    if age_h is None and since is None:
        return _r("backups.status", WARN, "Nothing leaves this machine", "there is no dump and no completed gate step in state (after `down`, "
                  f"or a new state file), so doctor cannot tell whether the nightly dump is due; not backed up: {NOT_BACKED_UP}",
                  "run `sk-estate up --execute`, then run doctor again tomorrow")
    if age_h is None and gate_age_h <= DUMP_MAX_AGE_H:
        return _r("backups.status", WARN, "Nothing leaves this machine", f"SSO's first nightly dump has not run yet; not backed up: {NOT_BACKED_UP}",
                  "run doctor again tomorrow")
    return _r("backups.status", FAIL, "SSO's nightly database dump is not running",
              "no dump in " + DUMP_DIR if age_h is None else f"the newest dump is {int(age_h)} h old",
              "read `docker service logs sksso-prod_postgres-db-backup`; nothing else is backed up either: " + NOT_BACKED_UP)


CHECKS: dict[str, Callable[[Context, Opts], CheckResult]] = {
    "swarm.single_node": check_swarm,
    "services.replicas": check_replicas,
    "images.pinned": check_images,
    "pins.framework": check_framework_pin,
    "tls.certs": check_tls,
    "edge.dashboard_private": check_dashboard,
    "gate.sso_up": check_sso_up,
    "gate.closed": check_gate_closed,
    "gate.admin_group": check_admin_group,
    "sso.bootstrap_retired": check_bootstrap_retired,
    "public.listed": check_public_listed,
    "private.refused_from_tunnel": check_private_refused,
    "private.ingress_clean": check_ingress_clean,
    "private.reachable_tailnet": check_private_tailnet,
    "tunnel.healthy": check_tunnel,
    "dns.records": check_dns,
    "shield.bouncer_live": check_bouncer,
    "shield.ban_enforced": check_ban,
    "shield.real_ip": check_real_ip,
    "ports.listening": check_ports,
    "firewall.active": check_firewall,
    "ssh.exposure": check_ssh,
    "host_apps.bind": check_host_apps,
    "secrets.files": check_secrets,
    "time.sync": check_time,
    "disk.free": check_disk,
    "backups.status": check_backups,
    "backups.last": check_backup_last,
}
# What `up`'s final `verify` step runs: cheap, nothing is changed, no probe container, nothing outside.
FAST = ("swarm.single_node", "services.replicas", "images.pinned", "gate.sso_up", "gate.closed")
# Checks that ask the internet (Cloudflare's API, or this estate's public name); --no-outside skips or trims them.
OUTSIDE = ("tunnel.healthy", "dns.records", "private.ingress_clean", "gate.closed")


def _masked(ctx: Context, r: CheckResult) -> CheckResult:
    """Every known secret value is masked in what a check reports."""
    r.title, r.detail = ctx.redact(r.title), ctx.redact(r.detail)
    if r.next_action:
        r.next_action = ctx.redact(r.next_action)
    return r


def run_checks(ctx: Context, ids: list[str] | tuple[str, ...] | None = None, opts: Opts | None = None) -> list[CheckResult]:
    opts = opts or Opts()
    if ids:
        unknown = [i for i in ids if i not in CHECKS]
        if unknown:
            raise EstateError("unknown check id(s): " + ", ".join(unknown), EXIT_USAGE, "valid ids: " + ", ".join(CHECKS))
    out = []
    for cid in CHECKS:
        if ids and cid not in ids:
            continue
        try:
            res = CHECKS[cid](ctx, opts)
            if res is not None:  # a check may have nothing to say (backups.last when backups are not configured)
                out.append(_masked(ctx, res))
        except EstateError as exc:
            if exc.code == EXIT_DATA:
                raise  # a bad app file or settings is exit 65, not a failed check
            out.append(_r(cid, FAIL, "Check could not run", str(exc)[:200], exc.next_action))
        except Exception as exc:  # a check bug must not hide the others; type only, a message can quote a secret
            out.append(_r(cid, FAIL, "Check crashed", type(exc).__name__, "report this as a sk-estate bug"))
    return out


# ------------------------------------------------------------------- cli ----

def make_context(args: argparse.Namespace, settings: dict, state: State) -> Context:
    """The real context: real subprocess runner, real host. No run directory is created (doctor writes nothing)."""
    inst = Path(args.instance)
    redact = Redactor()
    return Context(instance=inst, settings=settings, state=state, runner=Runner(redact, None), redact=redact,
                   run_dir=inst / instance_mod.STATE_DIR / "runs" / "doctor-unused", execute=False)


def arm_secrets(ctx: Context) -> None:
    """Decrypt the vault so every secret value is masked in anything shown. A vault that cannot be read is
    reported by `secrets.files`, not fatal here: doctor must still say what else is wrong."""
    try:
        ctx.secrets()
    except EstateError as exc:
        ctx.cache["secrets"] = {}
        ctx.cache["secrets_error"] = str(exc)


def run_doctor(args: argparse.Namespace) -> Result:
    from .up import Lock  # imported late: up imports cli

    inst = Path(args.instance)
    ids = getattr(args, "check", None) or None
    if ids:
        unknown = [i for i in ids if i not in CHECKS]
        if unknown:
            raise EstateError("unknown check id(s): " + ", ".join(unknown), EXIT_USAGE, "valid ids: " + ", ".join(CHECKS))
    settings = settings_mod.load(inst / instance_mod.SETTINGS_FILE)
    opts = Opts(no_outside=bool(getattr(args, "no_outside", False)), ban_public=bool(getattr(args, "ban_public_address", False)))
    # Exclusive only when the ban probe may run (nothing may change the estate or run a second probe meanwhile).
    with Lock(inst, exclusive=ids is None or "shield.ban_enforced" in ids):
        ctx = make_context(args, settings, State.load(inst))
        arm_secrets(ctx)
        ctx.apps()  # a bad app file is exit 65 before anything is probed
        results = run_checks(ctx, ids, opts)
    summary = summarize(results)
    failed = [r for r in results if r.status == FAIL]
    lines = [f"[{r.status:4}] {r.id}: {r.title}" + (f" ({r.detail})" if r.detail else "") for r in results]
    lines.append("summary: " + ", ".join(f"{k} {v}" for k, v in summary.items()))
    for r in failed:
        if r.next_action:
            lines.append(f"fix {r.id}: {r.next_action}")
    if ids and "backups.last" in ids and not any(r.id == "backups.last" for r in results):
        lines.insert(0, "backups.last: not configured (no `backup:` section with `enabled: true` in estate.yml), so there is no row")
    if not failed:
        lines += summary_lines(ctx)
    return Result("doctor", EXIT_FAILED if failed else EXIT_OK, checks=[r.as_dict() for r in results], summary=summary,
                  next_action=failed[0].next_action if failed else None, lines=lines)

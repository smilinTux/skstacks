"""sksso.CAPAUTH_ENABLED: a CapAuth OIDC identity provider next to Authentik,
registered in Authentik as an OAuth source, with its own login flow that an
application opts into (skmesh.AUTHENTIK_AUTHENTICATION_FLOW).

Render side: off by default (nothing changes for an existing instance); when
on, the capauth service, its env file and its client registry agree with the
Authentik side on the issuer, the callback URL and the client. Provisioner
side: runs against a fake Authentik API that behaves like 2025.12's source
serializer (a PATCH without provider type and URLs is refused, the client
secret is never read back)."""
import http.server
import json
import pathlib
import subprocess
import sys

import jinja2
import pytest
import yaml

import http_test_server
from authentik_api_fixtures import VERSION_TAGS, admin_version

SKSSO = pathlib.Path(__file__).resolve().parents[1] / "ansible/optional/sksso"
PROVISIONER = SKSSO / "src/sksso/capauth_provision.py"
SECRET = "capauth-client-secret-0123456789abcdef0123"
ADMIN = "capauth-admin-token-0123456789abcdef012345"
ENABLED = {"CAPAUTH_ENABLED": True, "CAPAUTH_IMAGE": "registry.example.test/capauth:1.2.3@sha256:" + "a" * 64,
           "CAPAUTH_CLIENT_SECRET": SECRET, "CAPAUTH_ADMIN_TOKEN": ADMIN}


def _render(name, env="dev", **sksso):
    base = {"CLUSTERNAME": "cluster1", "DOMAIN": "example.com"}
    base.update(sksso)
    jenv = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True)
    jenv.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
    jenv.filters["to_json"] = json.dumps
    return jenv.from_string((SKSSO / "src/config/sksso" / name).read_text()).render(env=env, app="sksso", sksso=base)


def _compose(env="dev", **sksso):
    # the compose template also reads optional keys through default(); the
    # strict renderer above is for the files this feature adds
    jenv = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True)
    jenv.filters["bool"] = lambda v: v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
    base = {"CLUSTERNAME": "cluster1", "DOMAIN": "example.com"}
    base.update(sksso)
    out = jenv.from_string((SKSSO / "src/config/sksso/sksso.yml.j2").read_text()).render(env=env, app="sksso", sksso=base)
    return yaml.safe_load(out)["services"]


def _envfile(env="dev", **sksso):
    out = _render("capauth.env.j2", env=env, **sksso)
    pairs = [line.split("=", 1) for line in out.splitlines() if line and not line.startswith("#")]
    return dict(pairs)


def test_off_by_default_nothing_changes():
    assert "capauth" not in _compose()
    assert "capauth" not in _compose(CAPAUTH_ENABLED=False)


def test_capauth_service_when_enabled():
    svc = _compose(**ENABLED)["capauth"]
    assert svc["image"] == ENABLED["CAPAUTH_IMAGE"]
    assert svc["env_file"] == "/var/data/config/sksso-dev/capauth.env"
    assert svc["deploy"]["replicas"] == 1  # SQLite state: exactly one writer
    assert svc["deploy"]["restart_policy"]["condition"] == "any"
    assert set(svc["networks"]) == {"cloud-public-dev", "sksso-dev"}
    assert "/var/data/sksso-dev/capauth:/data" in svc["volumes"]
    assert "/var/data/config/sksso-dev/capauth-oidc-clients.json:/config/oidc-clients.json:ro" in svc["volumes"]
    labels = svc["deploy"]["labels"]
    # only what the login page and enrollment use; the admin API (keys,
    # approve, revoke), bunker, authz and legacy endpoints stay cluster-internal
    assert ("traefik.http.routers.sksso-dev-capauth.rule=Host(`capauth-dev.${BASE_DOMAIN}`) && "
            "(PathPrefix(`/oidc/`) || Path(`/capauth/v1/challenge`) || Path(`/capauth/v1/verify`))") in labels
    assert "traefik.http.services.sksso-dev-capauth.loadbalancer.server.port=8420" in labels
    assert "traefik.swarm.network=cloud-public-dev" in labels
    assert "8420" in " ".join(svc["healthcheck"]["test"])


def test_capauth_prod_host_has_no_env_suffix_and_placement_follows_server():
    svcs = _compose(env="prod", placement_exclude_nodes=["n2"], **ENABLED)
    labels = svcs["capauth"]["deploy"]["labels"]
    assert any(lb.startswith("traefik.http.routers.sksso-capauth.rule=Host(`capauth.${BASE_DOMAIN}`) && ")
               for lb in labels), labels
    assert svcs["capauth"]["deploy"]["placement"] == svcs["server"]["deploy"]["placement"]


def test_capauth_env_names_the_public_https_issuer_and_keeps_state_in_data():
    e = _envfile(**ENABLED)
    assert e["CAPAUTH_OIDC_ISSUER"] == "https://capauth-dev.cluster1.example.com"
    assert e["CAPAUTH_BASE_URL"] == e["CAPAUTH_OIDC_ISSUER"]
    assert e["CAPAUTH_SERVICE_ID"] == "capauth-dev.cluster1.example.com"
    assert e["CAPAUTH_REQUIRE_APPROVAL"] == "true"
    assert e["CAPAUTH_ADMIN_TOKEN"] == ADMIN
    assert e["CAPAUTH_OIDC_CLIENTS_FILE"] == "/config/oidc-clients.json"
    for k in ("CAPAUTH_DB_PATH", "CAPAUTH_OIDC_STATE_DB", "CAPAUTH_OIDC_SIGNING_KEY_PATH"):
        assert e[k].startswith("/data/"), k
    assert e["CAPAUTH_HOME"] == e["CAPAUTH_DATA_DIR"] == "/data"


def test_capauth_env_knobs():
    e = _envfile(env="prod", CLOUDFLARED=True, CAPAUTH_HOST="id.example.org", CAPAUTH_REQUIRE_APPROVAL=False,
                 **ENABLED)
    assert e["CAPAUTH_OIDC_ISSUER"] == "https://id.example.org"
    assert e["CAPAUTH_REQUIRE_APPROVAL"] == "false"


def test_client_registry_matches_the_authentik_source_callback():
    clients = json.loads(_render("capauth-oidc-clients.json.j2", **ENABLED))
    assert clients == [{
        "client_id": "authentik",
        "client_secret": SECRET,
        "name": "Authentik (sksso)",
        "redirect_uris": ["https://sso-dev.cluster1.example.com/source/oauth/callback/capauth/"],
        "scopes": ["openid", "profile", "email"],
        "require_nonce": False,
    }]
    prod = json.loads(_render("capauth-oidc-clients.json.j2", env="prod", CLOUDFLARED=True,
                              CAPAUTH_SOURCE_SLUG="pgp", **ENABLED))
    assert prod[0]["redirect_uris"] == ["https://sso.example.com/source/oauth/callback/pgp/"]


def _plays(env):
    return yaml.safe_load((SKSSO / f"deploy_sksso-{env}.yml").read_text())


@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_playbooks_wire_config_before_the_stack_and_provisioning_after(env):
    tasks = [t for p in _plays(env) for t in (p.get("tasks") or [])]
    names = [t.get("name", "") for t in tasks]

    def included(t):
        inc = t.get("include_tasks")
        return inc.get("file") if isinstance(inc, dict) else inc

    cfg = next(i for i, t in enumerate(tasks) if included(t) == "tasks/capauth_config.yml")
    prov = next(i for i, t in enumerate(tasks) if included(t) == "tasks/capauth_provision.yml")
    compose = names.index("Process {{ app }} Docker Compose template")
    deploy = names.index("Deploy {{ app }} stack")
    assert cfg < compose < deploy < prov
    for i in (cfg, prov):
        assert tasks[i]["when"] == "sksso.CAPAUTH_ENABLED | default(false) | bool"


def _tasks(name):
    return yaml.safe_load((SKSSO / "tasks" / name).read_text())


def _eval_assert(sksso):
    task = next(t for t in _tasks("capauth_config.yml") if "assert" in t)
    jenv = jinja2.Environment(undefined=jinja2.ChainableUndefined)
    return all(jenv.from_string("{{ " + c + " }}").render(sksso=sksso) == "True" for c in task["assert"]["that"])


def test_config_refuses_missing_or_weak_keys():
    good = dict(ENABLED, api_token="t" * 40)
    assert _eval_assert(good)
    for key in ("CAPAUTH_CLIENT_SECRET", "CAPAUTH_ADMIN_TOKEN", "api_token"):
        assert not _eval_assert({k: v for k, v in good.items() if k != key}), key
    assert _eval_assert({k: v for k, v in good.items() if k != "CAPAUTH_IMAGE"})  # the pinned default
    assert not _eval_assert(dict(good, CAPAUTH_CLIENT_SECRET="short"))
    assert not _eval_assert(dict(good, CAPAUTH_IMAGE="capauth:latest"))  # must be pinned by digest
    assert not _eval_assert(dict(good, CAPAUTH_IMAGE=""))


# the public release with per-client require_nonce (capauth #99), built from
# tag v0.3.13 and published on ghcr.io; anonymous pull verified by digest
DEFAULT_IMAGE = ("ghcr.io/smilintux/capauth:0.3.13"
                 "@sha256:f2de737815f30a47706336250cfb257673c4861c0a790f28d09cd7403fb80ac7")


def test_default_image_is_the_public_release_pinned_by_digest():
    enabled = {k: v for k, v in ENABLED.items() if k != "CAPAUTH_IMAGE"}
    assert _compose(**enabled)["capauth"]["image"] == DEFAULT_IMAGE
    assert _compose(**ENABLED)["capauth"]["image"] == ENABLED["CAPAUTH_IMAGE"]  # the vault still wins


def test_secret_files_are_owner_only_and_mounted_read_only():
    tpl = {t.get("name"): t for t in _tasks("capauth_config.yml")}
    loop = tpl["Render the CapAuth env file and OIDC client registry"]["loop"]
    assert {i["mode"] for i in loop} == {"0600"}
    assert tpl["Render the CapAuth env file and OIDC client registry"].get("no_log") is True


def test_provision_task_keeps_secrets_off_argv_and_logs():
    tasks = {t["name"]: t for t in _tasks("capauth_provision.yml")}
    run = tasks["Create or update the CapAuth source, login flow and user links in Authentik"]
    assert run.get("no_log") is True
    assert run["command"]["stdin"] == "{{ sksso_capauth_input | to_json }}"
    argv = " ".join(run["command"]["argv"])
    assert "token" not in argv and "secret" not in argv
    assert "@sha256:" in argv
    assert tasks["Build the CapAuth provisioner input"].get("no_log") is True


def test_provisioner_input_matches_the_rendered_service():
    tasks = {t["name"]: t for t in _tasks("capauth_provision.yml")}
    facts = tasks["Build the CapAuth provisioner input"]["set_fact"]["sksso_capauth_input"]
    assert facts["token_url"] == "http://{{ app }}-{{ env }}_capauth:8420/oidc/token"
    assert facts["userinfo_url"] == "http://{{ app }}-{{ env }}_capauth:8420/oidc/userinfo"
    assert facts["authorization_url"] == "https://{{ sksso_capauth_host }}/oidc/authorize"
    assert facts["client_secret"] == "{{ sksso.CAPAUTH_CLIENT_SECRET }}"


def test_deploy_script_restarts_capauth_on_redeploy_only_when_enabled():
    jenv = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True)
    src = (SKSSO / "src/sksso/deploy.j2").read_text()
    on = jenv.from_string(src).render(env="dev", app="sksso", sksso=ENABLED)
    off = jenv.from_string(src).render(env="dev", app="sksso", sksso={})
    assert "preexisted ${STACK_NAME}_capauth &&" in on and '"${STACK_NAME}_capauth"' in on
    assert 'docker service rm "${STACK_NAME}_capauth"' not in on
    # docker stack deploy never removes a service dropped from the compose
    # file: turning CapAuth off must remove it explicitly (rollback)
    assert "preexisted ${STACK_NAME}_capauth" not in off
    assert 'docker service rm "${STACK_NAME}_capauth"' in off


# --- the provisioner, against a fake Authentik API ------------------------------

class FakeAuthentik:
    FLOWS = {"default-source-authentication": "f-src-auth"}

    def __init__(self, version="2025.12.3"):
        self.version = version
        self.version_body = None  # a recorded /admin/version/ answer, when a test sets one
        self.flows = [{"pk": pk, "slug": s} for s, pk in self.FLOWS.items()]
        self.sources, self.ident, self.login, self.bindings, self.conns = [], [], [], [], []
        self.users = [{"pk": 7, "username": "alice"}]
        # stages from Authentik's default blueprints (default-authentication-flow)
        self.pw_stages = [{"pk": "pw-default", "name": "default-authentication-password"}]
        self.mfa_stages = [{"pk": "mfa-default", "name": "default-authentication-mfa-validation"}]
        self.secret = None
        self.log = []
        self.n = 100

    def _pk(self):
        self.n += 1
        return f"pk{self.n}"

    def handle(self, method, path, query, body, headers):
        self.log.append((method, path, headers.get("Host"), body))
        if headers.get("Authorization") != "Bearer admin-token":
            return 403, {"detail": "no"}
        q = {k: v[0] for k, v in query.items()}
        p = path[len("/api/v3"):]
        if p == "/admin/version/":
            return 200, self.version_body if self.version_body is not None else {"version_current": self.version}
        if p.startswith("/sources/oauth/"):
            rest = p[len("/sources/oauth/"):].strip("/")
            if method in ("POST", "PATCH"):
                for k in ("provider_type", "authorization_url", "access_token_url", "profile_url"):
                    if k not in body:  # 2025.12 OAuthSourceSerializer.validate()
                        return 400, {"non_field_errors": [f"{k} is required"]}
                if "consumer_secret" in body:
                    self.secret = body["consumer_secret"]
            if method == "POST":
                obj = {k: v for k, v in body.items() if k != "consumer_secret"}
                obj["pk"] = self._pk()
                self.sources.append(obj)
                return 201, obj
            hit = [s for s in self.sources if s["slug"] == rest]
            if not hit:
                return 404, {"detail": "Not found."}
            if method == "PATCH":
                hit[0].update({k: v for k, v in body.items() if k != "consumer_secret"})
            return 200, hit[0]
        if p == "/core/users/":
            return 200, {"results": [u for u in self.users if u["username"] == q.get("username")]}
        if p.startswith("/flows/instances/"):
            rest = p[len("/flows/instances/"):].strip("/")
            if method == "GET" and not rest:
                return 200, {"results": [f for f in self.flows if f["slug"] == q.get("slug")]}
            if method == "GET":
                hit = [f for f in self.flows if f["slug"] == rest]
                return (200, hit[0]) if hit else (404, {"detail": "Not found."})
            if method == "POST":
                obj = dict(body, pk=self._pk())
                self.flows.append(obj)
                return 201, obj
            obj = next(f for f in self.flows if f["slug"] == rest)
            obj.update(body)
            return 200, obj
        stores = {"/stages/identification/": self.ident, "/stages/user_login/": self.login,
                  "/stages/password/": self.pw_stages, "/stages/authenticator/validate/": self.mfa_stages,
                  "/flows/bindings/": self.bindings, "/sources/user_connections/oauth/": self.conns}
        for prefix, store in stores.items():
            if not p.startswith(prefix):
                continue
            rest = p[len(prefix):].strip("/")
            if method == "GET":
                if prefix == "/sources/user_connections/oauth/":
                    return 200, {"results": list(store)}
                keys = {k: v for k, v in q.items() if k in ("name", "target", "stage")}
                return 200, {"results": [o for o in store if all(str(o.get(k)) == v for k, v in keys.items())]}
            if method == "POST":
                if prefix == "/sources/user_connections/oauth/" and any(
                        c["user"] == body["user"] and c["source"] == body["source"] for c in store):
                    return 400, {"non_field_errors": ["The fields user, source must make a unique set."]}
                obj = dict(body, pk=self._pk())
                store.append(obj)
                return 201, obj
            if method == "DELETE":
                store[:] = [o for o in store if str(o["pk"]) != rest]
                return 204, None
            obj = next(o for o in store if str(o["pk"]) == rest)
            obj.update(body)
            return 200, obj
        return 404, {"detail": f"unhandled {method} {p}"}


@pytest.fixture
def fake_authentik():
    servers = []

    def start(version="2025.12.3"):
        fake = FakeAuthentik(version)

        class Handler(http.server.BaseHTTPRequestHandler):
            def _do(self):
                from urllib.parse import parse_qs, urlsplit
                u = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                status, payload = fake.handle(self.command, u.path, parse_qs(u.query), body, self.headers)
                raw = b"" if payload is None else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PATCH = do_DELETE = _do

            def log_message(self, *a):
                pass

        srv = http_test_server.start(http_test_server.ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        servers.append(srv)
        fake.url = f"http://127.0.0.1:{srv.server_address[1]}"
        return fake

    yield start
    for srv in servers:
        http_test_server.stop(srv)


FP = "0123456789ABCDEF0123456789ABCDEF01234567"


def _cfg(fake, **over):
    cfg = {
        "url": fake.url, "host": "sso.demo.example.test", "token": "admin-token",
        "source_name": "CapAuth", "source_slug": "capauth", "client_id": "authentik", "client_secret": SECRET,
        "authorization_url": "https://capauth.demo.example.test/oidc/authorize",
        "token_url": "http://sksso-prod_capauth:8420/oidc/token",
        "userinfo_url": "http://sksso-prod_capauth:8420/oidc/userinfo",
        "source_authentication_flow": "default-source-authentication",
        "identification_stage": "capauth-identification", "login_stage": "capauth-authentication-login",
        "flow_name": "CapAuth login", "flow_slug": "capauth-authentication", "flow_title": "Sign in with CapAuth",
        "users": [],
    }
    cfg.update(over)
    return cfg


def _provision(cfg):
    return subprocess.run([sys.executable, str(PROVISIONER)], input=json.dumps(cfg),
                          capture_output=True, text=True, timeout=60)


def test_provisioner_creates_everything_then_is_idempotent(fake_authentik):
    """CapAuth only (password_login off): the form offers the source alone."""
    fake = fake_authentik()
    first = _provision(_cfg(fake, password_login=False))
    assert first.returncode == 0, first.stderr
    for line in ("source: created", "source client secret: set", "identification stage: created",
                 "user login stage: created", "flow: created", "flow binding identification: created",
                 "flow binding user login: created"):
        assert line in first.stdout, line
    src = fake.sources[0]
    assert src["provider_type"] == "openidconnect" and src["pkce"] == "S256"
    assert src["user_matching_mode"] == "identifier" and src["enrollment_flow"] is None
    assert src["authentication_flow"] == "f-src-auth"
    assert src["authorization_code_auth_method"] == "basic_auth"
    assert src["consumer_key"] == "authentik" and fake.secret == SECRET
    assert "consumer_secret" not in src
    ident = fake.ident[0]
    assert ident["user_fields"] == [] and ident["sources"] == [src["pk"]] and ident["password_stage"] is None
    flow = next(f for f in fake.flows if f["slug"] == "capauth-authentication")
    assert flow["designation"] == "authentication"
    assert sorted((b["stage"], b["order"]) for b in fake.bindings) == sorted(
        [(ident["pk"], 10), (fake.login[0]["pk"], 100)])
    assert all(b["target"] == flow["pk"] for b in fake.bindings)
    assert {h for _, _, h, _ in fake.log} == {"sso.demo.example.test"}

    second = _provision(_cfg(fake, password_login=False))
    assert second.returncode == 0, second.stderr
    assert "created" not in second.stdout and "updated (" not in second.stdout
    assert "source client secret: set" in second.stdout  # write-only: set every run
    assert len(fake.sources) == len(fake.ident) == len(fake.login) == 1 and len(fake.bindings) == 2


def test_provisioner_repairs_drift_with_a_full_source_body(fake_authentik):
    fake = fake_authentik()
    assert _provision(_cfg(fake)).returncode == 0
    fake.sources[0]["pkce"] = "none"
    fake.sources[0]["enrollment_flow"] = "someone-added-enrollment"
    out = _provision(_cfg(fake))
    assert out.returncode == 0, out.stderr
    assert "source: updated (enrollment_flow, pkce)" in out.stdout
    assert fake.sources[0]["pkce"] == "S256" and fake.sources[0]["enrollment_flow"] is None


def test_provisioner_rotates_the_client_secret(fake_authentik):
    fake = fake_authentik()
    assert _provision(_cfg(fake)).returncode == 0
    assert _provision(_cfg(fake, client_secret="rotated-" + SECRET)).returncode == 0
    assert fake.secret == "rotated-" + SECRET


def test_provisioner_links_users_by_fingerprint_only(fake_authentik):
    fake = fake_authentik()
    out = _provision(_cfg(fake, users=[{"username": "alice", "fingerprint": FP.lower()}]))
    assert out.returncode == 0, out.stderr
    assert fake.conns == [{"user": 7, "source": fake.sources[0]["pk"], "identifier": FP, "pk": fake.conns[0]["pk"]}]
    again = _provision(_cfg(fake, users=[{"username": "alice", "fingerprint": FP}]))
    assert "created" not in again.stdout and len(fake.conns) == 1


def test_provisioner_refuses_unknown_user_and_bad_fingerprint(fake_authentik):
    fake = fake_authentik()
    nouser = _provision(_cfg(fake, users=[{"username": "mallory", "fingerprint": FP}]))
    assert nouser.returncode == 1 and "'mallory' does not exist" in nouser.stderr
    badfp = _provision(_cfg(fake, users=[{"username": "alice", "fingerprint": "not-a-fingerprint"}]))
    assert badfp.returncode == 1 and "fingerprint" in badfp.stderr
    assert fake.users == [{"pk": 7, "username": "alice"}] and fake.conns == []


def test_provisioner_refuses_authentik_without_source_pkce(fake_authentik):
    fake = fake_authentik("2024.4.2")
    out = _provision(_cfg(fake))
    assert out.returncode == 1 and "2025.2" in out.stderr
    assert fake.sources == []


def test_provisioner_never_prints_a_secret(fake_authentik):
    fake = fake_authentik()
    for cfg in (_cfg(fake), _cfg(fake, token="wrong-admin-token")):
        out = _provision(cfg)
        for secret in ("admin-token", "wrong-admin-token", SECRET):
            assert secret not in out.stdout + out.stderr


def test_provisioner_fails_loudly(fake_authentik):
    fake = fake_authentik()
    bad = _provision(_cfg(fake, token="wrong-admin-token"))
    assert bad.returncode == 1 and "HTTP 403" in bad.stderr
    flow = _provision(_cfg(fake, source_authentication_flow="no-such-flow"))
    assert flow.returncode == 1 and "no-such-flow" in flow.stderr
    missing = _provision(_cfg(fake, client_secret=""))
    assert missing.returncode == 2 and "client_secret" in missing.stderr


@pytest.mark.parametrize("sksso", [ENABLED, {}])
def test_deploy_script_still_runs_the_stack_deploy(sksso):
    """An inline {% if %} whose {% endif %} ends a line swallows that newline
    under trim_blocks (Ansible's default) and glued `docker stack deploy`
    onto the record_preexisting line: valid bash, no stack deployed
    (skstack06 lane 2). Every command must start its own line."""
    import re
    jenv = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True)
    out = jenv.from_string((SKSSO / "src/sksso/deploy.j2").read_text()).render(env="dev", app="sksso", sksso=sksso)
    assert re.search(r'^docker stack deploy -c "\$\{COMPOSE_FILE\}" "\$\{STACK_NAME\}"$', out, re.M), out
    for line in out.splitlines():
        if line.startswith("record_preexisting "):
            assert re.fullmatch(r'record_preexisting( "\$\{STACK_NAME\}_[a-z]+")+', line), line


FP2 = "89ABCDEF0123456789ABCDEF0123456789ABCDEF"


def test_provisioner_rotates_a_users_key_in_place(fake_authentik):
    """Authentik allows one connection per (user, source): a new fingerprint
    for a linked user (key rotation) must update that link, not add one."""
    fake = fake_authentik()
    assert _provision(_cfg(fake, users=[{"username": "alice", "fingerprint": FP}])).returncode == 0
    out = _provision(_cfg(fake, users=[{"username": "alice", "fingerprint": FP2}]))
    assert out.returncode == 0, out.stderr
    assert f"link alice <- {FP2[-16:]}: updated (identifier)" in out.stdout
    assert [(c["user"], c["identifier"]) for c in fake.conns] == [(7, FP2)]


def test_provisioner_refuses_to_move_a_key_to_another_user(fake_authentik):
    fake = fake_authentik()
    fake.users.append({"pk": 8, "username": "bob"})
    assert _provision(_cfg(fake, users=[{"username": "alice", "fingerprint": FP}])).returncode == 0
    out = _provision(_cfg(fake, users=[{"username": "bob", "fingerprint": FP}]))
    assert out.returncode == 1 and "already linked to another Authentik user" in out.stderr
    assert [(c["user"], c["identifier"]) for c in fake.conns] == [(7, FP)]


# --- password fallback: CapAuth AND the normal password login on one form -------

def _bound(fake, flow_slug="capauth-authentication"):
    flow = next(f for f in fake.flows if f["slug"] == flow_slug)
    return sorted((b["stage"], b["order"]) for b in fake.bindings if b["target"] == flow["pk"])


def test_password_login_is_the_default_and_sits_next_to_the_capauth_button(fake_authentik):
    """The standard Authentik pattern: one identification stage with the
    username field, the password field inline (password_stage) and the
    source button; then MFA validation (as the default login flow does, so
    the fallback is not weaker than the password login everywhere else)
    and user login."""
    fake = fake_authentik()
    out = _provision(_cfg(fake))  # no password_login key: default on
    assert out.returncode == 0, out.stderr
    ident = fake.ident[0]
    assert ident["user_fields"] == ["username", "email"]
    assert ident["password_stage"] == "pw-default"
    assert ident["sources"] == [fake.sources[0]["pk"]] and ident["show_source_labels"] is True
    assert _bound(fake) == sorted([(ident["pk"], 10), ("mfa-default", 30), (fake.login[0]["pk"], 100)])
    assert "password login: on (default-authentication-password)" in out.stdout
    assert "flow binding mfa validation: created" in out.stdout
    again = _provision(_cfg(fake, password_login=True))
    assert again.returncode == 0, again.stderr
    assert "created" not in again.stdout and "updated (" not in again.stdout and "removed" not in again.stdout


def test_password_login_can_be_switched_off_and_back_on(fake_authentik):
    fake = fake_authentik()
    assert _provision(_cfg(fake)).returncode == 0
    off = _provision(_cfg(fake, password_login=False))
    assert off.returncode == 0, off.stderr
    assert "identification stage: updated (password_stage, user_fields)" in off.stdout
    assert "flow binding mfa validation: removed" in off.stdout
    assert fake.ident[0]["user_fields"] == [] and fake.ident[0]["password_stage"] is None
    assert _bound(fake) == sorted([(fake.ident[0]["pk"], 10), (fake.login[0]["pk"], 100)])
    assert "password login: off" in off.stdout
    on = _provision(_cfg(fake, password_login=True))
    assert on.returncode == 0, on.stderr
    assert "identification stage: updated (password_stage, user_fields)" in on.stdout
    assert fake.ident[0]["password_stage"] == "pw-default"
    assert ("mfa-default", 30) in _bound(fake)


def test_password_login_uses_the_named_stages_and_fails_loudly_without_them(fake_authentik):
    fake = fake_authentik()
    fake.pw_stages.append({"pk": "pw-custom", "name": "my-password"})
    ok = _provision(_cfg(fake, password_stage="my-password", mfa_stage=""))  # "" = no MFA stage
    assert ok.returncode == 0, ok.stderr
    assert fake.ident[0]["password_stage"] == "pw-custom"
    assert not any(stage == "mfa-default" for stage, _ in _bound(fake))
    nopw = _provision(_cfg(fake, password_stage="no-such-password-stage"))
    assert nopw.returncode == 1 and "no-such-password-stage" in nopw.stderr
    nomfa = _provision(_cfg(fake, mfa_stage="no-such-mfa-stage"))
    assert nomfa.returncode == 1 and "no-such-mfa-stage" in nomfa.stderr


def test_provision_task_passes_the_password_login_knobs():
    tasks = {t["name"]: t for t in _tasks("capauth_provision.yml")}
    facts = tasks["Build the CapAuth provisioner input"]["set_fact"]["sksso_capauth_input"]
    assert facts["password_login"] == "{{ sksso.CAPAUTH_PASSWORD_LOGIN | default(true) | bool }}"
    assert facts["password_stage"] == "{{ sksso.CAPAUTH_PASSWORD_STAGE | default('') }}"
    assert facts["mfa_stage"] == "{{ sksso.CAPAUTH_MFA_STAGE | default('default-authentication-mfa-validation') }}"


def test_password_login_off_as_a_string_is_off(fake_authentik):
    fake = fake_authentik()
    out = _provision(_cfg(fake, password_login="False"))
    assert out.returncode == 0, out.stderr
    assert fake.ident[0]["password_stage"] is None and "password login: off" in out.stdout


# Authentik 2026.8 made UserSourceConnection.user read-only in the API, so
# POST /sources/user_connections/oauth/ answers HTTP 500 (NULL user_id) and
# the v2.26.17 gate's CapAuth stage failed. On 2026.2+ the provisioner hands
# the links to capauth_link_users.py, which the role runs under `ak shell`.
def test_provisioner_defers_user_links_to_ak_shell_on_2026(fake_authentik):
    fake = fake_authentik("2026.8.5")
    out = _provision(_cfg(fake, users=[{"username": "alice", "fingerprint": FP}]))
    assert out.returncode == 0, out.stderr
    assert "user links: via ak shell" in out.stdout
    assert fake.conns == []


def test_linker_runs_on_the_worker_node_and_must_report_ok():
    tasks = {t["name"]: t for t in _tasks("capauth_provision.yml")}
    link = tasks["Link the CapAuth users to their PGP fingerprints (ak shell)"]
    assert "sksso_capauth_worker_node.stdout_lines | first" in link["delegate_to"]
    assert "'links: ok' not in" in link["failed_when"]
    assert "user links: via ak shell" in link["when"]
    assert "ak shell" in link["shell"] and "SKSSO_CAPAUTH_LINKS" in link["environment"]


class _Q(list):
    def first(self):
        return self[0] if self else None

    def exclude(self, user):
        return _Q(c for c in self if c.user is not user)


class _Conn:
    def __init__(self, source, user, identifier):
        self.source, self.user, self.identifier = source, user, identifier
        self.user_id = user.pk

    def save(self):
        pass


def _run_linker(users, conns, monkeypatch, existing_users=("alice", "bob")):
    """Exec capauth_link_users.py against a tiny in-memory stand-in for the
    three Authentik models it touches."""
    import types
    known = {c.user.username: c.user for c in conns}  # same user objects across calls
    people = {n: known.get(n) or types.SimpleNamespace(pk=i, username=n) for i, n in enumerate(existing_users, 1)}
    source = types.SimpleNamespace(slug="capauth")

    class Users:
        @staticmethod
        def filter(username):
            return _Q([people[username]] if username in people else [])

    class Sources:
        @staticmethod
        def get(slug):
            assert slug == "capauth"
            return source

    class Conns:
        @staticmethod
        def filter(source, user=None, identifier=None):
            return _Q(c for c in conns if (user is None or c.user is user)
                      and (identifier is None or c.identifier == identifier))

        @staticmethod
        def create(source, user, identifier):
            conns.append(_Conn(source, user, identifier))

    core = types.ModuleType("authentik.core.models")
    core.User = types.SimpleNamespace(objects=Users)
    oauth = types.ModuleType("authentik.sources.oauth.models")
    oauth.OAuthSource = types.SimpleNamespace(objects=Sources)
    oauth.UserOAuthSourceConnection = types.SimpleNamespace(objects=Conns)
    for name in ("authentik", "authentik.core", "authentik.sources", "authentik.sources.oauth"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "authentik.core.models", core)
    monkeypatch.setitem(sys.modules, "authentik.sources.oauth.models", oauth)
    monkeypatch.setenv("SKSSO_CAPAUTH_LINKS", json.dumps({"source_slug": "capauth", "users": users}))
    code = (SKSSO / "src/sksso/capauth_link_users.py").read_text()
    exec(compile(code, "capauth_link_users.py", "exec"), {"__name__": "__main__"})
    return people, source


def test_linker_creates_then_is_idempotent_then_rotates(monkeypatch, capsys):
    conns = []
    _run_linker([{"username": "alice", "fingerprint": FP.lower()}], conns, monkeypatch)
    assert [c.identifier for c in conns] == [FP]
    _run_linker([{"username": "alice", "fingerprint": FP}], conns, monkeypatch)
    rotated = "B" * 40
    _run_linker([{"username": "alice", "fingerprint": rotated}], conns, monkeypatch)
    out = capsys.readouterr().out
    assert out.count(": created") == 1 and ": unchanged" in out and ": updated (identifier)" in out
    assert [c.identifier for c in conns] == [rotated]
    assert out.strip().endswith("links: ok")


def test_linker_refuses_moving_a_key_and_unknown_users(monkeypatch):
    conns = []
    people, source = _run_linker([{"username": "alice", "fingerprint": FP}], conns, monkeypatch)
    with pytest.raises(SystemExit, match="already linked to another"):
        _run_linker([{"username": "bob", "fingerprint": FP}], conns, monkeypatch)
    with pytest.raises(SystemExit, match="'mallory' does not exist"):
        _run_linker([{"username": "mallory", "fingerprint": FP}], conns, monkeypatch)
    with pytest.raises(SystemExit, match="fingerprint"):
        _run_linker([{"username": "alice", "fingerprint": "nope"}], conns, monkeypatch)
    assert len(conns) == 1


@pytest.mark.parametrize("tag", VERSION_TAGS)
def test_provisioner_reads_the_version_from_each_releases_answer(fake_authentik, tag):
    """2026.11 turned version_latest into an object and dropped version_latest_valid;
    version_current, the only field read, is a string on every release. 2024.4 is
    still refused for its missing source PKCE, as before."""
    body = admin_version(tag)
    fake = fake_authentik(body["version_current"])
    fake.version_body = body
    out = _provision(_cfg(fake))
    assert f"authentik: {body['version_current']}" in out.stdout
    if body["version_current"] == "2024.4.4":
        assert out.returncode == 1 and "2025.2" in out.stderr
        assert fake.sources == []
        return
    assert out.returncode == 0, out.stderr
    assert len(fake.sources) == 1
    again = _provision(_cfg(fake))
    assert again.returncode == 0 and "created" not in again.stdout


@pytest.mark.parametrize("body", [{}, {"version_current": {"version": "2026.11.0"}}])
def test_provisioner_fails_clearly_without_a_version_string(fake_authentik, body):
    fake = fake_authentik()
    fake.version_body = body
    out = _provision(_cfg(fake))
    assert out.returncode != 0
    assert "no version_current string" in out.stderr
    assert fake.sources == []


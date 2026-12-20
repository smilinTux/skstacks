"""Error pages carry no debug panel and no Docker API access unless the role turns it on.

The error-pages service answers every 4xx and 5xx the default chains catch, for
anonymous visitors. Its debug panel (hidden by CSS only) used to be rendered on every
error response and listed swarm inventory: every node, every service with its image,
networks, volumes, the cluster ID and join token prefixes, read through a Docker API
proxy that also had SWARM (full join tokens) and CONTAINERS (env, logs and files).

`skfence.ERROR_PAGES_DEBUG` / `skfenceha.ERROR_PAGES_DEBUG` (default off):

* off: the stack has no error-pages Docker API proxy and no network for it; the
  server makes no Docker API call and the page is status, title and message only;
* on: the panel is back, and on skfenceha the proxy allows GET on NODES and NETWORKS
  only. Join tokens, the cluster ID, volumes and services never reach the page
  (SERVICES is a path prefix that also serves full service specs and service logs).

The server fills its template in one pass, so a request field that looks like a
placeholder is never expanded, and its Server header names no Python version.
"""
import http.client
import importlib.util
import io
import json
import pathlib
import shutil
import threading
import urllib.error

import jinja2
import pytest
import yaml

V1 = pathlib.Path(__file__).resolve().parents[1]
CORE = V1 / "ansible/core"
ROLES = ("skfence", "skfenceha")
ENVS = ("dev", "staging", "prod")
# YAML 1.1 reads a bare off/on as a boolean, so both spellings must work.
OFF = [None, "off", False, "false", ""]
ON = ["on", True, "true"]
PANEL_ON_PROXY = {"NODES", "NETWORKS"}
NOT_SECTIONS = {"API_VERSION", "POST", "LOG_LEVEL"}


# ---------------------------------------------------------------- stack render

def _render(role, env, debug=None):
    knobs = {"ACME_ENABLED": False}
    if debug is not None:
        knobs["ERROR_PAGES_DEBUG"] = debug
    path = CORE / role / f"src/config/{role}/{role}.yml.j2"
    e = jinja2.Environment(undefined=jinja2.ChainableUndefined, trim_blocks=True)
    out = e.from_string(path.read_text()).render(
        app=role, env=env, domain="example.test", cluster_name="render",
        error_pages_src_tag="src-0123456789ab", **{role: knobs})
    return yaml.safe_load(out)


def _env(service):
    e = service.get("environment") or {}
    if isinstance(e, list):
        e = dict(x.split("=", 1) for x in e)
    return {k: str(v) for k, v in e.items()}


def _docker_api_consumers(doc):
    """Services other than Traefik's own socket-proxy that mount the Docker socket."""
    return sorted(n for n, s in doc["services"].items()
                  if n != "socket-proxy" and any("docker.sock" in str(v) for v in s.get("volumes") or []))


@pytest.mark.parametrize("debug", OFF)
@pytest.mark.parametrize("env", ENVS)
@pytest.mark.parametrize("role", ROLES)
def test_off_by_default_no_proxy_no_panel(role, env, debug):
    doc = _render(role, env, debug)
    svcs = doc["services"]
    assert "error-pages-docker-proxy" not in svcs
    assert _docker_api_consumers(doc) == []
    assert "error-pages-docker" not in doc["networks"]
    ep = svcs["error-pages"]
    e = _env(ep)
    assert "ERROR_PAGES_DEBUG" not in e and "SOCKET_PROXY_URL" not in e and "NODE_ID" not in e, e
    assert ep["networks"] == [f"cloud-public-{env}"]


@pytest.mark.parametrize("debug", ON)
@pytest.mark.parametrize("env", ENVS)
def test_skfenceha_on_runs_a_narrow_read_only_proxy(env, debug):
    doc = _render("skfenceha", env, debug)
    svcs = doc["services"]
    ep = svcs["error-pages"]
    e = _env(ep)
    assert e["ERROR_PAGES_DEBUG"] == "on"
    assert e["NODE_ID"] == "{{.Node.ID}}"
    assert e["SOCKET_PROXY_URL"] == "http://tasks.error-pages-docker-proxy:2375"
    proxy = _env(svcs["error-pages-docker-proxy"])
    assert proxy["POST"] == "0"
    assert {k for k, v in proxy.items() if k not in NOT_SECTIONS and v == "1"} == PANEL_ON_PROXY, proxy
    # on by default in the proxy image, and error-pages never calls them
    assert proxy["EVENTS"] == proxy["VERSION"] == proxy["PING"] == "0"
    for never in ("SWARM", "CONTAINERS", "VOLUMES", "SERVICES", "TASKS", "SECRETS", "CONFIGS", "EXEC", "IMAGES",
                  "INFO"):
        assert proxy.get(never, "0") == "0", never
    net = doc["networks"]["error-pages-docker"]
    assert net["internal"] is True and not net.get("attachable")
    assert sorted(n for n, s in svcs.items() if "error-pages-docker" in (s.get("networks") or [])) == [
        "error-pages", "error-pages-docker-proxy"]


@pytest.mark.parametrize("debug", ON)
@pytest.mark.parametrize("env", ENVS)
def test_skfence_on_turns_the_panel_on_without_a_proxy(env, debug):
    doc = _render("skfence", env, debug)
    e = _env(doc["services"]["error-pages"])
    assert e["ERROR_PAGES_DEBUG"] == "on"
    assert "SOCKET_PROXY_URL" not in e
    assert _docker_api_consumers(doc) == []


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("env", ENVS)
def test_every_playbook_refuses_an_unknown_value(role, env):
    def walk(node):
        if isinstance(node, dict):
            yield node
            node = list(node.values())
        if isinstance(node, list):
            for x in node:
                yield from walk(x)
    plays = yaml.safe_load((CORE / role / f"deploy_{role}-{env}.yml").read_text())
    (task,) = [t for t in walk(plays) if str(t.get("name", "")).startswith(f"Validate {role}.ERROR_PAGES_DEBUG")]
    assert "['off', 'on', 'false', 'true']" in task["assert"]["that"][0]
    assert f"{role}.ERROR_PAGES_DEBUG | default('off', true)" in task["vars"]["_error_pages_debug"]


# ---------------------------------------------------------------- server.py

def test_both_roles_ship_the_same_server_and_template():
    for name in ("server.py", "error.html.j2"):
        assert (CORE / "skfence/src/error-pages" / name).read_text() == (
            CORE / "skfenceha/src/error-pages" / name).read_text(), name


@pytest.fixture(params=ROLES)
def server(request, tmp_path, monkeypatch):
    """Load the role's server.py next to its template, as the image lays them out."""
    src = CORE / request.param / "src/error-pages"
    shutil.copy(src / "server.py", tmp_path / "server.py")
    shutil.copy(src / "error.html.j2", tmp_path / "error.html")
    spec = importlib.util.spec_from_file_location(f"error_pages_{request.param}", tmp_path / "server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for k in ("ERROR_PAGES_DEBUG", "SOCKET_PROXY_URL", "NODE_ID"):
        monkeypatch.delenv(k, raising=False)

    calls = []

    def fake_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        calls.append(url)
        path = url.split(":2375", 1)[-1]
        body = FAKE_API.get(path)
        if body is None:
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    httpd = mod.HTTPServer(("127.0.0.1", 0), mod.ErrorPageHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def get(path, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
        c.request("GET", path, headers=headers or {})
        r = c.getresponse()
        return r.status, r.read().decode()

    yield mod, get, calls
    httpd.shutdown()
    httpd.server_close()


# What the Docker API would answer. Values a page must never carry are marked SECRET-*.
FAKE_API = {
    "/swarm": {"ID": "SECRET-CLUSTER-ID-0000", "JoinTokens": {"Worker": "SECRET-WORKER-TOKEN-0000000000",
                                                             "Manager": "SECRET-MANAGER-TOKEN-000000000"}},
    "/volumes": {"Volumes": [{"Name": "SECRET-VOLUME", "Driver": "local", "Mountpoint": "/SECRET/MOUNT"}]},
    "/nodes": [{"ID": "nodeid0000001", "Description": {"Hostname": "web-01", "Platform": {"Architecture": "x86_64"}},
                "Spec": {"Labels": {"node": "node01"}, "Availability": "active"}, "Status": {"State": "ready"},
                "ManagerStatus": {}}],
    "/nodes/nodeid0000001": {"ID": "nodeid0000001", "Description": {"Hostname": "web-01"},
                             "Spec": {"Labels": {"node": "node01"}}, "ManagerStatus": {}},
    "/services": [{"ID": "svc000000001", "Spec": {"Name": "app_web", "Mode": {"Replicated": {"Replicas": 1}},
                                                  "TaskTemplate": {"ContainerSpec": {"Image": "example/web:1.0"}}}}],
    "/networks": [{"Id": "net000000001", "Name": "app_default", "Driver": "overlay", "Scope": "swarm"}],
}


@pytest.mark.parametrize("value", OFF)
def test_off_renders_status_title_message_only_and_calls_no_docker_api(server, monkeypatch, value):
    mod, get, calls = server
    # Even with a proxy URL and node ID present, off means no Docker API call.
    monkeypatch.setenv("SOCKET_PROXY_URL", "http://tasks.error-pages-docker-proxy:2375")
    monkeypatch.setenv("NODE_ID", "nodeid0000001")
    if value is not None:
        monkeypatch.setenv("ERROR_PAGES_DEBUG", str(value))

    def boom(*a, **k):
        raise AssertionError("Docker API called with the debug panel off")
    monkeypatch.setattr(mod, "docker_api_request", boom)

    for path, code, title in (("/error/503", 503, "Service Unavailable"), ("/", 404, "Page Not Found"),
                              ("/?status=403", 403, "Access Forbidden")):
        status, body = get(path, {"User-Agent": "probe-agent", "X-Real-Ip": "198.51.100.7"})
        assert status == code
        assert f'<div class="error-code">{code}</div>' in body and title in body
        low = body.lower()
        assert "debug" not in low, "debug markup in an off page"
        for leak in ("web-01", "node01", "example/web", "app_", "secret", "probe-agent", "198.51.100.7",
                     "uptime", "memory", "container_", "hostname", "{{", "<script", "<button"):
            assert leak not in low, leak
    assert calls == []


def test_off_echoes_no_bad_status(server):
    _, get, _ = server
    status, body = get("/?status=<script>alert(1)</script>")
    assert status == 404 and "<script" not in body and "alert(" not in body
    status, _ = get("/error/200")
    assert status == 404


@pytest.mark.parametrize("value", ON)
def test_on_reads_only_what_the_narrow_proxy_allows_and_never_shows_tokens(server, monkeypatch, value):
    mod, get, calls = server
    monkeypatch.setenv("ERROR_PAGES_DEBUG", str(value))
    monkeypatch.setenv("SOCKET_PROXY_URL", "http://tasks.error-pages-docker-proxy:2375")
    monkeypatch.setenv("NODE_ID", "nodeid0000001")
    status, body = get("/error/404", {"User-Agent": "<script>alert(1)</script>"})
    assert status == 404
    assert 'class="debug-info"' in body and "web-01" in body and "app_default" in body
    paths = {c.split(":2375", 1)[-1] for c in calls}
    assert paths <= {"/nodes", "/nodes/nodeid0000001", "/networks"}, paths
    assert "SECRET" not in body
    # no service list: SERVICES is off on the proxy
    assert "example/web" not in body and "app_web" not in body
    assert "Total Services" not in body and "All Stacks" not in body
    assert "<script>alert(1)" not in body
    assert "{{" not in body


def test_on_without_a_proxy_url_calls_nothing(server, monkeypatch):
    # skfence: panel on, no proxy for error-pages.
    mod, get, calls = server
    monkeypatch.setenv("ERROR_PAGES_DEBUG", "on")
    status, body = get("/error/500")
    assert status == 500 and 'class="debug-info"' in body
    assert calls == []


# ---------------------------------------------------------------- fill and headers

def test_fill_template_is_one_pass(server):
    mod, _, _ = server
    out = mod.fill_template("<p>{{ user_agent }}</p><pre>{{ debug_json }}</pre><i>{{ unknown }}</i>",
                            {"user_agent": "{{ debug_json }}", "debug_json": "BIG" * 1000})
    assert out == "<p>{{ debug_json }}</p><pre>" + "BIG" * 1000 + "</pre><i></i>"


def test_on_never_expands_placeholders_in_request_fields(server, monkeypatch):
    """A User-Agent full of placeholders stays text: no size blow-up, no expansion."""
    mod, get, _ = server
    monkeypatch.setenv("ERROR_PAGES_DEBUG", "on")
    monkeypatch.setenv("SOCKET_PROXY_URL", "http://tasks.error-pages-docker-proxy:2375")
    monkeypatch.setenv("NODE_ID", "nodeid0000001")
    _, base = get("/error/404", {"User-Agent": "x"})
    ua = "{{ debug_json }}{{ cluster_nodes_json }}{{ node_hostname }}" * 20
    status, body = get("/error/404", {"User-Agent": ua})
    assert status == 404
    assert ua in body  # the literal text, once in the request section
    # Twice the UA (request section, plus once inside the escaped JSON dump) plus slack:
    # a re-expanding fill would paste the whole JSON dump 20 times per occurrence.
    assert len(body) < len(base) + 3 * len(ua) + 200, (len(base), len(body))


@pytest.mark.parametrize("value", ["off", "on"])
def test_server_header_is_generic(server, monkeypatch, value):
    mod, _, _ = server
    monkeypatch.setenv("ERROR_PAGES_DEBUG", value)
    httpd = mod.HTTPServer(("127.0.0.1", 0), mod.ErrorPageHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
        c.request("GET", "/error/502")
        r = c.getresponse()
        r.read()
        assert r.getheader("Server") == "error-pages"
        assert "Python" not in str(r.getheaders()) and "BaseHTTP" not in str(r.getheaders())
    finally:
        httpd.shutdown()
        httpd.server_close()

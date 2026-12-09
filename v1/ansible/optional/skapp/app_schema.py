#!/usr/bin/env python3
# Copyright (C) 2026 S&K Holding QT (Quantum Technologies)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""Validator for skapp app files (``apps/<name>.yml``).

One module, two callers: the deploy play runs it as a script
(``python3 app_schema.py <app file> ...``) and the ``sk-estate`` tool imports it by file
path (``importlib.util.spec_from_file_location``). So it needs nothing but the standard
library (PyYAML is imported only by the command line entry point), has no import-time
side effects, and never touches the network.

Public functions:

* ``validate(data, stem) -> list[str]``: every problem with a parsed app file, as
  readable lines; an empty list means valid. ``stem`` is the file name without ``.yml``.
* ``warnings(data) -> list[str]``: things that are allowed but worth saying (no image
  digest, a field that does nothing for ``kind: host``).
* ``effective_visibility(visibility, tailnet_only, private_cidrs) -> (effective, error)``:
  the visibility the edge actually enforces, decided from the estate's own settings so
  the app file never changes. Exactly one of the two results is ``None``.

Secret VALUES never pass through here: the file only names its secrets.
"""
from __future__ import annotations

import ipaddress
import json
import re
import sys
from functools import lru_cache
from pathlib import Path

SCHEMA_VERSION = 1

KINDS = ("container", "host")
VISIBILITIES = ("sso", "public", "private", "private-sso")

KNOWN_KEYS = (
    "schema", "name", "kind", "image", "port", "visibility", "hostname", "health", "env",
    "secrets", "secret_env", "volumes", "command", "replicas", "resources",
)
# Keys that only mean something for a container (a Swarm service).
CONTAINER_ONLY = ("secrets", "secret_env", "volumes", "command", "replicas")

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}[a-z0-9]$")
# One DNS label, at most 63 characters minus the longest env suffix ("-staging").
LABEL_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,53}[a-z0-9])?")
ENV_KEY_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
SECRET_WORDS = ("password", "secret", "token", "key")
SUBDIR_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
HEALTH_RE = re.compile(r"^/[A-Za-z0-9._~/%?&=+@:,;-]*$")
CPUS_RE = re.compile(r"^[0-9]+(\.[0-9]+)?$")
MEMORY_RE = re.compile(r"^[1-9][0-9]*[bBkKmMgG]$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
REPO_RE = re.compile(r"^[a-z0-9]+([._-][a-z0-9]+)*(:[0-9]+)?(/[a-z0-9]+([._-][a-z0-9]+)*)*$")
CONTAINER_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]*$")

# Ports a host app may never route to: Docker, Swarm, Traefik's ping and metrics, node exporter.
FRAMEWORK_PORTS = (2375, 2376, 2377, 4789, 7946, 8082, 9100)

# Names no app may take: they are the framework's own hostnames and roles.
RESERVED_NAMES = ("sso", "traefik", "www", "capauth")

# Client ranges a private rule may never include: the Swarm and Docker address pools (tunnel
# visitors reach Traefik from the connector's overlay address), loopback and link-local.
UNSAFE_CLIENT_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "127.0.0.0/8", "169.254.0.0/16", "::1/128", "fe80::/10"))

# Defaults (kept next to the rules so the play and the docs have one place to look).
DEFAULT_RESOURCES = {"cpus": "0.50", "memory": "512M"}

# A Swarm secret name is `skapp-<name>-<env>-<var>-<hash>` and Docker caps it at 64 chars.
# The longest env is `staging`; the hash is 10 hex chars.
SECRET_NAME_BUDGET = 64 - len("skapp-") - len("-staging-") - len("-") - 10


@lru_cache(maxsize=1)
def framework_role_names() -> frozenset:
    """Directory names under ``v1/ansible/{core,optional}``, found relative to this file.

    Empty when the file is not inside a framework tree (a lone copy), in which case only
    ``RESERVED_NAMES`` apply."""
    ansible = Path(__file__).resolve().parents[2]
    names = set()
    for tier in ("core", "optional"):
        base = ansible / tier
        if base.is_dir():
            names.update(p.name for p in base.iterdir() if p.is_dir())
    return frozenset(names)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _split_image(image: str):
    """-> (repo, tag or None, digest or None), or None when the reference is malformed."""
    ref, digest = image, None
    if "@" in ref:
        ref, _, digest = ref.partition("@")
        if not DIGEST_RE.fullmatch(digest):
            return None
    tag = None
    last = ref.rsplit("/", 1)[-1]
    if ":" in last:
        ref, _, tag = ref.rpartition(":")
        if not TAG_RE.fullmatch(tag):
            return None
    if not REPO_RE.fullmatch(ref):
        return None
    return ref, tag, digest


def _tag_is_floating(tag: str) -> bool:
    """The framework rule (v1/tests/test_no_latest_images.py): a tag that names no exact
    version. `latest` and friends, a tag with no digit, or a major-only tag."""
    if tag in ("latest", "lts", "stable", "release", "edge", "main", "master", "nightly"):
        return True
    if not any(ch.isdigit() for ch in tag):
        return True
    return re.fullmatch(r"\D*\d+(-\w+)?", tag) is not None


def _image_errors(image) -> list:
    if not isinstance(image, str) or not image:
        return ["image: must be a non-empty string"]
    parts = _split_image(image)
    if parts is None:
        return [f"image: {image!r} is not a valid image reference (repo[:tag][@sha256:<64 hex>], lower case)"]
    _, tag, digest = parts
    if tag is not None and tag.lower() == "latest":
        return ["image: tag 'latest' is refused, pin an exact version (tag plus digest is best)"]
    if tag is None and digest is None:
        return ["image: no tag and no digest means 'latest', pin an exact version (tag plus digest is best)"]
    if digest is None and tag is not None and _tag_is_floating(tag):
        return [f"image: tag {tag!r} is not an exact version (a major-only or moving tag), "
                "pin a full version, ideally with an @sha256 digest"]
    return []


def _looks_secret(key: str) -> bool:
    low = key.lower()
    return any(word in low for word in SECRET_WORDS)


def _string_list_errors(field: str, value) -> list:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return [f"{field}: must be a list of strings"]
    return []


def _volume_errors(volumes) -> list:
    errors = _string_list_errors("volumes", volumes)
    if errors:
        return errors
    seen = set()
    for vol in volumes:
        bits = vol.split(":")
        if len(bits) not in (2, 3) or (len(bits) == 3 and bits[2] != "ro"):
            errors.append(f"volumes: {vol!r} must be '<subdir>:<container path>' or '<subdir>:<container path>:ro'")
            continue
        subdir, path = bits[0], bits[1]
        if not SUBDIR_RE.fullmatch(subdir) or subdir in (".", "..") or ".." in subdir:
            errors.append(f"volumes: subdir {subdir!r} must match {SUBDIR_RE.pattern} and hold no '..'")
        if not CONTAINER_PATH_RE.fullmatch(path) or ".." in path.split("/") or path == "/":
            errors.append(f"volumes: container path {path!r} must be an absolute path with no '..'")
        if path in seen:
            errors.append(f"volumes: container path {path!r} is mounted twice")
        seen.add(path)
    return errors


def _resources_errors(resources) -> list:
    if not isinstance(resources, dict):
        return ["resources: must be a mapping with cpus and memory"]
    errors = [f"resources: unknown key {k!r} (allowed: cpus, memory)" for k in resources if k not in ("cpus", "memory")]
    if "cpus" in resources:
        cpus = resources["cpus"]
        text = str(cpus) if isinstance(cpus, (int, float)) and not isinstance(cpus, bool) else cpus
        if not isinstance(text, str) or not CPUS_RE.fullmatch(text) or float(text) < 0.01:
            errors.append("resources.cpus: must be a number of at least 0.01, for example \"0.50\"")
    if "memory" in resources:
        mem = resources["memory"]
        if not isinstance(mem, str) or not MEMORY_RE.fullmatch(mem):
            errors.append("resources.memory: must look like 512M or 1G")
    return errors


def validate(data, stem: str) -> list:
    """Every problem with a parsed app file; an empty list means valid."""
    if not isinstance(data, dict):
        return ["the app file must be a mapping of fields"]
    errors = []
    for key in data:
        if key == "ports":
            errors.append("ports: never accepted, an app is reached only through the edge (use port)")
        elif key not in KNOWN_KEYS:
            errors.append(f"{key}: unknown field")

    schema = data.get("schema", SCHEMA_VERSION)
    if not _is_int(schema) or schema != SCHEMA_VERSION:
        errors.append(f"schema: must be {SCHEMA_VERSION}")

    name = data.get("name")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        errors.append("name: required, lower case letters, digits and '-', 2 to 32 characters, "
                      "starting with a letter and not ending with '-'")
    else:
        if name != stem:
            errors.append(f"name: {name!r} must equal the file name {stem + '.yml'!r}")
        if name in RESERVED_NAMES or name in framework_role_names():
            errors.append(f"name: {name!r} is reserved (a framework hostname or role name)")

    kind = data.get("kind", "container")
    if kind not in KINDS:
        errors.append("kind: must be 'container' or 'host'")
        kind = None

    if kind == "host":
        if "image" in data:
            errors.append("image: not allowed for kind host (the process runs outside Docker)")
    elif kind == "container":
        if "image" not in data:
            errors.append("image: required for kind container")
        else:
            errors += _image_errors(data["image"])

    port = data.get("port")
    if "port" not in data:
        errors.append("port: required")
    elif not _is_int(port) or not 1 <= port <= 65535:
        errors.append("port: must be an integer from 1 to 65535")

    if kind == "host" and _is_int(port) and port in FRAMEWORK_PORTS:
        errors.append(f"port: {port} is a framework or Docker port, a host app may not take it")

    visibility = data.get("visibility", "sso")
    if visibility not in VISIBILITIES:
        errors.append("visibility: must be one of " + ", ".join(VISIBILITIES))

    if "hostname" in data:
        host = data["hostname"]
        if not isinstance(host, str) or not LABEL_RE.fullmatch(host):
            errors.append("hostname: must be one DNS label (lower case letters, digits and '-', at most 55 characters)")
        elif host in RESERVED_NAMES or host in framework_role_names():
            errors.append(f"hostname: {host!r} is reserved (a framework hostname or role name)")

    if "health" in data:
        health = data["health"]
        if not isinstance(health, str) or not HEALTH_RE.fullmatch(health):
            errors.append("health: must be a path starting with '/' (no spaces or quotes)")

    env = data.get("env", {})
    if not isinstance(env, dict):
        errors.append("env: must be a mapping of NAME to string value")
        env = {}
    for key, value in env.items():
        if not isinstance(key, str) or not ENV_KEY_RE.fullmatch(key):
            errors.append(f"env: key {key!r} must match {ENV_KEY_RE.pattern}")
            continue
        if _looks_secret(key):
            errors.append(f"env: {key} looks like a secret, list it under secrets instead")
        if not isinstance(value, str):
            errors.append(f"env: {key} must be a string (quote numbers and booleans)")

    if kind == "host":
        for key in CONTAINER_ONLY:
            if key in data:
                errors.append(f"{key}: only for kind container")

    secrets = data.get("secrets", [])
    if "secrets" in data:
        errors += _string_list_errors("secrets", secrets)
    if isinstance(secrets, list) and all(isinstance(s, str) for s in secrets):
        seen = set()
        for var in secrets:
            if not ENV_KEY_RE.fullmatch(var):
                errors.append(f"secrets: {var!r} must match {ENV_KEY_RE.pattern}")
                continue
            if var in seen:
                errors.append(f"secrets: {var} is listed twice")
            seen.add(var)
            if var in env or f"{var}_FILE" in env:
                errors.append(f"secrets: {var} is also set in env")
            if isinstance(name, str) and len(name) + len(var) > SECRET_NAME_BUDGET:
                errors.append(f"secrets: {var} is too long with name {name!r} (a Swarm secret name is "
                              f"capped at 64 characters; name plus secret name may total {SECRET_NAME_BUDGET})")

    if "secret_env" in data and not isinstance(data["secret_env"], bool):
        errors.append("secret_env: must be true or false")

    if "volumes" in data:
        errors += _volume_errors(data["volumes"])

    if "command" in data:
        errors += _string_list_errors("command", data["command"])

    if "replicas" in data:
        replicas = data["replicas"]
        if not _is_int(replicas) or not 0 <= replicas <= 3:
            errors.append("replicas: must be an integer from 0 to 3")

    if "resources" in data:
        errors += _resources_errors(data["resources"])

    return errors


def warnings(data) -> list:
    """Allowed, but worth saying. Call on data that ``validate`` accepted."""
    out = []
    if not isinstance(data, dict):
        return out
    kind = data.get("kind", "container")
    image = data.get("image")
    if kind == "container" and isinstance(image, str) and "@sha256:" not in image:
        out.append("image: no @sha256 digest, a tag can be repointed upstream (a digest is recommended)")
    if kind == "host":
        if data.get("env"):
            out.append("env: has no effect for kind host (there is no container to receive it)")
        if "resources" in data:
            out.append("resources: has no effect for kind host (limits apply to containers)")
    return out


def effective_visibility(visibility, tailnet_only, private_cidrs):
    """The visibility the edge enforces: ``(effective, None)`` or ``(None, error)``.

    * ``tailnet_only`` true: ``sso`` becomes ``private-sso``, ``private`` and
      ``private-sso`` stay, ``public`` is refused.
    * no private client CIDRs: ``private`` and ``private-sso`` are refused (no peer could
      ever match the rule).
    """
    if visibility not in VISIBILITIES:
        return None, "visibility: must be one of " + ", ".join(VISIBILITIES)
    effective = visibility
    if tailnet_only:
        if visibility == "public":
            return None, ("visibility public is refused on a tailnet-only estate "
                          "(skapp.TAILNET_ONLY is true), use sso or private")
        if visibility == "sso":
            effective = "private-sso"
    if effective in ("private", "private-sso"):
        cidrs = list(private_cidrs or [])
        if not cidrs:
            return None, (f"visibility {visibility} needs skapp.PRIVATE_CLIENT_CIDRS, which is empty "
                          "(this estate has no private network)")
        for cidr in cidrs:
            try:
                net = ipaddress.ip_network(str(cidr), strict=False)
            except ValueError:
                return None, f"skapp.PRIVATE_CLIENT_CIDRS: {cidr!r} is not a network"
            if net.prefixlen == 0:
                return None, f"skapp.PRIVATE_CLIENT_CIDRS: {cidr!r} matches every address, a private app would be public"
            for bad in UNSAFE_CLIENT_NETS:
                if net.version == bad.version and net.overlaps(bad):
                    return None, (f"skapp.PRIVATE_CLIENT_CIDRS: {cidr!r} overlaps {bad}, where the tunnel "
                                  "connector, Docker networks and the node itself live: a request from there "
                                  "would pass the private rule")
    return effective, None


def fqdn(label, env, cloudflared, domain, cluster=None) -> str:
    """The app's hostname (DESIGN D1). ``label`` is the app file's ``hostname``, or its ``name``.

    ``cloudflared`` true gives ``<label>.<domain>`` (one label under the zone); otherwise
    ``<label>.<cluster>.<domain>``. Outside ``prod`` the label gets ``-<env>``. ``cluster`` is
    only used when ``cloudflared`` is false."""
    host = label + ("" if env == "prod" else "-" + env)
    if cloudflared:
        return f"{host}.{domain}"
    return f"{host}.{cluster}.{domain}"


def _truthy(text: str) -> bool:
    return text.strip().lower() in ("1", "true", "yes", "on")


RFC1918 = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")


def registry_subnets(path) -> list[str]:
    """The subnets in the framework's generated overlay registry (shared/networks), if readable."""
    out = []
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            m = re.match(r"^(\d+\.\d+\.\d+\.\d+/\d+)\s", line)
            if m:
                out.append(m.group(1))
    except OSError:
        pass
    return out


def subnet_errors(app: str, subnets, registered=()) -> list[str]:
    """Problems with skapp.APP_SUBNETS[app] for NETWORK_MODE per_app: a real network address
    (no host bits), private IPv4, /16 to /24, not overlapping a subnet the framework registers
    and not overlapping or repeating another app's entry."""
    if not isinstance(subnets, dict):
        return ["skapp.APP_SUBNETS must be a map of app name to subnet"]
    raw = subnets.get(app)
    if not isinstance(raw, str) or not raw:
        return [f"skapp.APP_SUBNETS.{app} is required with NETWORK_MODE per_app"]
    try:
        net = ipaddress.ip_network(raw, strict=True)
    except ValueError as exc:
        return [f"skapp.APP_SUBNETS.{app} is not a network address: {exc}"]
    if net.version != 4 or not any(net.subnet_of(ipaddress.ip_network(b)) for b in RFC1918) or not 16 <= net.prefixlen <= 24:
        return [f"skapp.APP_SUBNETS.{app} must be an RFC 1918 IPv4 subnet (10/8, 172.16/12 or 192.168/16) between /16 and /24, got {raw}"]
    errors = []
    for other in registered:
        try:
            if net.overlaps(ipaddress.ip_network(other, strict=False)):
                errors.append(f"skapp.APP_SUBNETS.{app} {raw} overlaps {other}, which the framework's network registry "
                              "(v1/ansible/shared/networks) gives to a service; pick a free one")
                break
        except ValueError:
            continue
    for name, val in subnets.items():
        if name == app or not isinstance(val, str):
            continue
        try:
            if net.overlaps(ipaddress.ip_network(val, strict=False)):
                errors.append(f"skapp.APP_SUBNETS.{app} {raw} overlaps the subnet of app {name} ({val})")
        except ValueError:
            continue
    return errors


def main(argv=None) -> int:
    """``app_schema.py <app file> [--tailnet-only true|false] [--private-cidrs JSON]``.

    Prints one JSON object (``ok``, ``errors``, ``warnings``, ``effective``) and exits 0 when
    the file is valid and its visibility can be enforced, 1 when not, 2 on misuse."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("app_file")
    parser.add_argument("--tailnet-only", default="false")
    parser.add_argument("--private-cidrs", default="[]", help="JSON list of private client CIDRs")
    parser.add_argument("--env", default="prod")
    parser.add_argument("--cloudflared", default="false")
    parser.add_argument("--domain", default="")
    parser.add_argument("--cluster", default="")
    parser.add_argument("--network-mode", default="shared", help="skapp.NETWORK_MODE: shared or per_app")
    parser.add_argument("--app-subnets", default="{}", help="JSON map: skapp.APP_SUBNETS")
    parser.add_argument("--registry", default="", help="the framework's shared/networks registry file")
    args = parser.parse_args(argv)
    try:
        cidrs = json.loads(args.private_cidrs)
        if not isinstance(cidrs, list):
            raise ValueError("not a list")
    except ValueError as exc:
        print(f"--private-cidrs must be a JSON list: {exc}", file=sys.stderr)
        return 2
    try:
        import yaml
    except ImportError:
        print("PyYAML is required to read an app file", file=sys.stderr)
        return 2
    path = Path(args.app_file)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        print(json.dumps({"ok": False, "errors": [f"cannot read {path.name}: {exc}"],
                          "warnings": [], "effective": None}))
        return 1
    errors = validate(data, path.stem)
    if args.network_mode == "per_app" and not errors and data.get("kind", "container") == "container":
        try:
            subnets = json.loads(args.app_subnets)
        except ValueError:
            subnets = None
        errors += subnet_errors(data["name"], subnets, registry_subnets(args.registry) if args.registry else ())
    effective = None
    if not errors:
        effective, err = effective_visibility(data.get("visibility", "sso"), _truthy(args.tailnet_only), cidrs)
        if err:
            errors.append(err)
    host = None
    if not errors and args.domain and (_truthy(args.cloudflared) or args.cluster):
        host = fqdn(data.get("hostname", data["name"]), args.env, _truthy(args.cloudflared), args.domain, args.cluster)
    result = {"ok": not errors, "errors": errors, "warnings": [] if errors else warnings(data),
              "effective": effective, "fqdn": host}
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

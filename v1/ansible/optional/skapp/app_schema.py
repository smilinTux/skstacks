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
* ``effective_visibility(visibility, tailnet_only, private_cidrs, docker_nets=None) -> (effective, error)``:
  the visibility the edge actually enforces, decided from the estate's own settings so
  the app file never changes. Exactly one of the two results is ``None``. ``docker_nets`` is
  the list of address ranges Docker really uses on the host (see ``docker_nets_from_probe``
  and ``planned_docker_nets``); ``None`` means unknown and keeps the fixed 10/8 + 172.16/12 list.
* ``docker_nets_from_probe(text)`` / ``planned_docker_nets(swarm_pool)``: those ranges, read
  from what the deploy play collected on the manager, or planned from estate settings.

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

# Client ranges a private rule may never include, whatever Docker says: loopback and link-local.
ALWAYS_UNSAFE_CLIENT_NETS = tuple(ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "169.254.0.0/16", "::1/128", "fe80::/10"))

# When the real Docker ranges are not known (no probe, an unreadable probe, an older caller), the
# Swarm and Docker address pools are assumed to be where they have always been: all of 10/8 (Swarm's
# default pool) and 172.16/12 (the framework's overlay block and Docker's bridge pools). Tunnel
# visitors reach Traefik from the connector's overlay address, so these must never be client ranges.
UNSAFE_CLIENT_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12")) + ALWAYS_UNSAFE_CLIENT_NETS

# What the framework itself puts on a host (the overlay registry, v1/ansible/shared/networks, lives
# in this block), Swarm's pool when none is configured, and the 172.17 to 172.31 pools Docker draws
# bridge networks from when the daemon has no `default-address-pools` of its own (these were
# refused before as part of 172.16/12, so keeping them is no change). Docker's last built-in pool,
# 192.168.0.0/16, is NOT assumed: Docker only reaches it after the fifteen 172 blocks are used and it
# never hands out a range that overlaps a route on the host, so a home LAN on 192.168.x is safe. A
# real network on 192.168 is still found by the full network read (see docker_nets_from_probe).
FRAMEWORK_OVERLAY_BLOCK = "172.16.0.0/16"
SWARM_DEFAULT_POOL = "10.0.0.0/8"
DOCKER_LOCAL_DEFAULT_POOLS = tuple(f"172.{n}.0.0/16" for n in range(17, 32))

# IPv6 ranges that embed an IPv4 address. Only ::ffff:0:0/96 is a proven bypass: Traefik's ClientIP
# rule uses Go's net.ParseCIDR and IPNet.Contains, which turn ::ffff:0:0/96 into 0.0.0.0/0 for IPv4
# clients (and ::ffff:10.0.0.0/104 into 10.0.0.0/8), so such an entry admits every IPv4 client. The
# other ranges (IPv4-compatible, NAT64, 6to4, Teredo) are not matched as IPv4 by Go; they are refused
# as a precaution, because they all stand for IPv4 hosts and a typo or a future matcher change must
# not turn a private app public. List the IPv4 network itself.
IPV4_EMBEDDING_NETS = tuple(ipaddress.ip_network(n) for n in (
    "::ffff:0:0/96",       # IPv4-mapped
    "::ffff:0:0:0/96",     # IPv4-translated (SIIT)
    "::/96",               # IPv4-compatible (deprecated)
    "64:ff9b::/96",        # NAT64
    "64:ff9b:1::/48",      # local-use NAT64
    "2002::/16",           # 6to4
    "2001::/32"))          # Teredo

# A private rule admits a client network, so a prefix that is neither private-use space nor narrow
# is refused: a "private" app must not be open to a large part of the internet. Private-use
# space (RFC 1918, CGNAT 100.64/10 where Tailscale lives, ULA fc00::/7) is judged by the overlap
# rules above, not by its size. Public prefixes must be at least /16 (IPv4) or /48 (IPv6).
PRIVATE_USE_BLOCKS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7"))
MIN_PUBLIC_PREFIX = {4: 16, 6: 48}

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


def _live_nets(docker_nets):
    """``docker_nets`` as networks, or ``None`` when it is not a usable list (unknown ranges)."""
    if docker_nets is None or isinstance(docker_nets, (str, bytes)):
        return None
    out = []
    for raw in docker_nets:
        try:
            out.append(ipaddress.ip_network(str(raw), strict=False))
        except ValueError:
            return None
    return out


def _unsafe_nets(docker_nets):
    """The ranges a private rule may not include: the real Docker ranges plus the framework block
    when they are known, the fixed 10/8 + 172.16/12 list when they are not. Loopback and
    link-local are always in."""
    live = _live_nets(docker_nets)
    if live is None:
        return UNSAFE_CLIENT_NETS, False
    return tuple(live) + (ipaddress.ip_network(FRAMEWORK_OVERLAY_BLOCK),) + ALWAYS_UNSAFE_CLIENT_NETS, True


def _broad_public_prefix(net) -> str | None:
    """A reason when ``net`` is public space broader than the floor, else ``None``."""
    if any(net.version == blk.version and net.subnet_of(blk) for blk in PRIVATE_USE_BLOCKS):
        return None
    floor = MIN_PUBLIC_PREFIX[net.version]
    if net.prefixlen < floor:
        return f"is a public range broader than /{floor}"
    return None


def effective_visibility(visibility, tailnet_only, private_cidrs, docker_nets=None):
    """The visibility the edge enforces: ``(effective, None)`` or ``(None, error)``.

    * ``tailnet_only`` true: ``sso`` becomes ``private-sso``, ``private`` and
      ``private-sso`` stay, ``public`` is refused.
    * no private client CIDRs: ``private`` and ``private-sso`` are refused (no peer could
      ever match the rule).
    * a client network is refused when it matches every address, overlaps loopback or
      link-local, overlaps a range Docker or the framework uses, or is public space broader
      than /16 (IPv4) or /48 (IPv6). ``docker_nets`` lists the Docker ranges (Swarm pool,
      ingress, docker_gwbridge, bridge, daemon pools); ``None`` means they are unknown and the
      fixed 10.0.0.0/8 + 172.16.0.0/12 list applies, as before.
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
        unsafe, live = _unsafe_nets(docker_nets)
        for cidr in cidrs:
            try:
                net = ipaddress.ip_network(str(cidr), strict=False)
            except ValueError:
                return None, f"skapp.PRIVATE_CLIENT_CIDRS: {cidr!r} is not a network"
            if net.prefixlen == 0:
                return None, f"skapp.PRIVATE_CLIENT_CIDRS: {cidr!r} matches every address, a private app would be public"
            for emb in IPV4_EMBEDDING_NETS:
                if net.version == 6 and net.overlaps(emb):
                    return None, (f"skapp.PRIVATE_CLIENT_CIDRS: {cidr!r} overlaps {emb}, an IPv6 range that embeds IPv4 "
                                  "addresses (IPv4-mapped, IPv4-compatible, NAT64, 6to4, Teredo). The IPv4-mapped range "
                                  "::ffff:0:0/96 is matched by the edge as IPv4 (as every IPv4 client) and would make a private "
                                  "app public; the others are refused as a precaution. List the IPv4 network itself")
            for bad in unsafe:
                if net.version == bad.version and net.overlaps(bad):
                    where = ("an address range Docker or the framework uses (or, before Docker is installed, will use) "
                             "on this host: the Swarm pool, Docker's own networks or the framework's overlay block" if live
                             else "where the tunnel connector, Docker networks and the node itself live")
                    return None, (f"skapp.PRIVATE_CLIENT_CIDRS: {cidr!r} overlaps {bad}, {where}: a request from "
                                  "there would pass the private rule")
            broad = _broad_public_prefix(net)
            if broad:
                return None, (f"skapp.PRIVATE_CLIENT_CIDRS: {cidr!r} {broad}, a private app would be open to a "
                              "large part of the internet; list the narrower networks your clients come from")
    return effective, None


def planned_docker_nets(swarm_pool="") -> list[str]:
    """The Docker ranges to assume before Docker has been asked: the framework's overlay block,
    the Swarm pool (``swarm_pool``, or Swarm's default) and the pools Docker draws bridge
    networks from when the daemon has none of its own. For sk-estate, which validates app files
    before it has installed Docker."""
    return [FRAMEWORK_OVERLAY_BLOCK, swarm_pool or SWARM_DEFAULT_POOL, *DOCKER_LOCAL_DEFAULT_POOLS]


PROBE_NETWORK_KEYS = ("network.ingress", "network.docker_gwbridge", "network.bridge")


MANAGER_SEPARATOR = "=== manager ==="


def docker_nets_from_probe(text) -> list[str] | None:
    """The Docker ranges named by the probes of every manager, or ``None`` (unknown, the caller keeps
    the fixed list) when any of them is missing or unreadable.

    Traefik can run on any manager and a local bridge or the daemon's pools exist only on their own
    node, so the deploy play reads each manager and joins the outputs: an optional header
    ``managers_expected=N``, then one section per manager, separated by a line ``=== manager ===``.
    The result is the union of the sections. A section that is empty (a manager that was unreachable
    or exited non-zero) or unreadable, or a section count that differs from the header, makes the
    whole text unknown; so does a section whose ``managers_actual`` (the managers Docker lists) is not
    the number of sections. Without the header and the separator the text is one manager's probe (see
    ``_probe_nets``). Worker nodes are not read: Traefik never runs on one."""
    body, expected = [], None
    for line in str(text or "").splitlines():
        if line.startswith("managers_expected="):
            try:
                expected = int(line.partition("=")[2].strip())
            except ValueError:
                return None
            continue
        body.append(line)
    sections, current = [], []
    for line in body:
        if line.strip() == MANAGER_SEPARATOR:
            sections.append("\n".join(current))
            current = []
        else:
            current.append(line)
    sections.append("\n".join(current))
    if expected is not None and (expected < 1 or expected != len(sections)):
        return None
    if expected is not None:
        # The count above comes from the list the play looped over. Each section also carries what
        # Docker itself says (``docker node ls``), so a manager that is missing from the inventory
        # group (promoted since, or a fallback to one host) makes the probe unknown too.
        for section in sections:
            actual = [ln.partition("=")[2].strip() for ln in section.splitlines() if ln.startswith("managers_actual=")]
            if len(actual) != 1 or not actual[0].isdigit() or int(actual[0]) != len(sections):
                return None
    nets: list[str] = []
    for section in sections:
        got = _probe_nets(section)
        if got is None:
            return None
        nets += got
    return list(dict.fromkeys(nets))


def _probe_nets(text) -> list[str] | None:
    """The Docker ranges named by ONE manager's probe, or ``None`` when
    the probe is missing or unreadable (the caller then keeps the fixed list).

    The probe is ``key=JSON`` lines, and every key below must be present for it to count as
    known: ``swarm_state`` (a word), ``swarm_pool`` (the Swarm's ``DefaultAddrPool`` list or
    null), ``daemon_pools`` (``docker info``'s ``DefaultAddressPools``, a list of
    ``{"Base", "Size"}`` or null), ``network.ingress``, ``network.docker_gwbridge`` and
    ``network.bridge`` (that network's ``IPAM.Config``, a list of ``{"Subnet"}`` or null), and
    ``networks_listed`` (how many networks Docker has) with exactly that many ``network_all``
    lines, the ``IPAM.Config`` of EVERY network on the manager (a per-app network Traefik joined,
    an overlay of another stack, a compose bridge); a line that says ``unreadable`` makes the
    whole probe unknown.
    The result is the Swarm pool (Swarm's default 10.0.0.0/8 when it has no configured pool), the
    daemon's pools (the 172.17 to 172.31 bridge pools when it has none) and the real subnet of
    every network. It is read-only data: no value in it is a secret."""
    lines: dict = {}
    all_networks: list[str] = []
    for line in str(text or "").splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        if key == "network_all":
            all_networks.append(value)
        else:
            lines[key] = value

    def parse(value):
        return None if value in ("", "null", "<nil>", "<no value>") else json.loads(value)

    def load(key):
        if key not in lines:
            raise ValueError(key)
        return parse(lines[key])

    def subnets(cfg) -> list[str]:
        out = []
        for entry in cfg or []:
            if entry.get("Subnet"):
                out.append(str(entry["Subnet"]))
        return out

    nets: list[str] = []
    try:
        if not lines.get("swarm_state"):
            return None
        pool = load("swarm_pool")
        if isinstance(pool, list) and pool:
            nets += [str(p) for p in pool]
        elif pool is None or pool == []:
            nets.append(SWARM_DEFAULT_POOL)
        else:
            return None
        daemon = load("daemon_pools")
        if isinstance(daemon, list) and daemon:
            nets += [str(p["Base"]) for p in daemon]
        elif daemon is None or daemon == []:
            nets += list(DOCKER_LOCAL_DEFAULT_POOLS)
        else:
            return None
        for key in PROBE_NETWORK_KEYS:
            nets += subnets(load(key))      # a missing key raises: the probe did not run to the end
        listed = int(lines["networks_listed"])
        if listed < 1 or listed != len(all_networks) or any(v == "unreadable" for v in all_networks):
            return None
        for value in all_networks:
            nets += subnets(parse(value))
        for raw in nets:
            ipaddress.ip_network(raw, strict=False)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    return list(dict.fromkeys(nets))


def _declared_nets(app_subnets, registry_path) -> list[str]:
    """Networks the framework or the estate declares whether or not Docker has created them yet:
    every ``skapp.APP_SUBNETS`` value (a per-app edge network Traefik joins, any RFC 1918 /16 to
    /24) and the subnets in the framework's overlay registry."""
    out = []
    if isinstance(app_subnets, dict):
        for val in app_subnets.values():
            try:
                out.append(str(ipaddress.ip_network(str(val), strict=False)))
            except ValueError:
                continue
    if registry_path:
        out += registry_subnets(registry_path)
    return out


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
    parser.add_argument("--docker-probe", default="",
                        help="the manager's Docker address ranges as the play reads them (key=JSON lines); "
                             "empty or unreadable keeps the fixed 10/8 + 172.16/12 list")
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
    extra_warnings: list[str] = []
    if not errors:
        docker_nets = docker_nets_from_probe(args.docker_probe) if args.docker_probe.strip() else None
        if docker_nets is not None:
            try:
                declared = json.loads(args.app_subnets)
            except ValueError:
                declared = None
            docker_nets = list(dict.fromkeys(docker_nets + _declared_nets(declared, args.registry)))
        effective, err = effective_visibility(data.get("visibility", "sso"), _truthy(args.tailnet_only), cidrs,
                                              docker_nets)
        if err:
            errors.append(err)
        elif effective in ("private", "private-sso") and docker_nets is None:
            extra_warnings.append("could not read Docker's address ranges on this host: the private client networks "
                                  "were checked against the fixed list (10.0.0.0/8, 172.16.0.0/12) only")
    host = None
    if not errors and args.domain and (_truthy(args.cloudflared) or args.cluster):
        host = fqdn(data.get("hostname", data["name"]), args.env, _truthy(args.cloudflared), args.domain, args.cluster)
    result = {"ok": not errors, "errors": errors, "warnings": [] if errors else warnings(data) + extra_warnings,
              "effective": effective, "fqdn": host}
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

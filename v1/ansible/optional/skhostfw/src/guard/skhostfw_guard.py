# Copyright (C) 2025 S&K Holding QT (Quantum Technologies)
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
# skhostfw lockout guards, pure Python (standard library only). The deploy plays run
# this script (cgnat on the host, hostcheck on the controller) and
# v1/tests/test_skhostfw_render.py imports it, so there is one implementation.
import ipaddress
import json
import re
import socket


def _nets(cidrs):
    return [ipaddress.ip_network(str(c), strict=False) for c in cidrs]


def _inside(addr, nets):
    try:
        ip = ipaddress.ip_address(str(addr).split("%")[0])
    except ValueError:
        return False
    return any(ip.version == n.version and ip in n for n in nets)


def skhostfw_in_cidrs(host, cidrs):
    """True when HOST (an address or a name, resolved) has an address inside CIDRS."""
    nets = _nets(cidrs)
    if _inside(host, nets):
        return True
    try:
        infos = socket.getaddrinfo(str(host), None)
    except OSError:
        return False
    return any(_inside(i[4][0], nets) for i in infos)


def _json(text):
    try:
        return json.loads(text) if str(text).strip() else []
    except ValueError:
        return []


def skhostfw_cgnat_conflicts(addr_json, route_json, resolv_text, cidrs, tailnet_interface, route_get=None):
    """What on this host already lives inside the tailnet ranges: the default
    gateway, a nameserver, or an address on an interface that is not the
    tailnet interface (or lo). Anti-spoof would drop that traffic.

    A nameserver that is reached THROUGH the tailnet interface (MagicDNS) is
    fine: ROUTE_GET(address) returns `ip -j route get` JSON and its dev is
    compared with TAILNET_INTERFACE, so no address is hard coded here."""
    nets = _nets(cidrs)
    found = []
    for r in _json(route_json):
        if r.get("gateway") and _inside(r["gateway"], nets):
            found.append("default gateway %s" % r["gateway"])
    for m in re.finditer(r"^\s*nameserver\s+(\S+)", str(resolv_text), re.M):
        ns = m.group(1)
        if not _inside(ns, nets):
            continue
        via = route_get(ns) if route_get else ""
        if any(r.get("dev") == tailnet_interface for r in _json(via)):
            continue
        found.append("nameserver %s" % ns)
    for ifc in _json(addr_json):
        if ifc.get("ifname") in (tailnet_interface, "lo"):
            continue
        for a in ifc.get("addr_info", []):
            if a.get("local") and _inside(a["local"], nets):
                found.append("address %s on %s" % (a["local"], ifc.get("ifname")))
    return found


def _run(*cmd):
    import subprocess
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _read(*paths):
    out = ""
    for p in paths:
        try:
            with open(p) as fh:
                out += fh.read() + "\n"
        except OSError:
            pass
    return out


def main(argv):
    """cgnat IFACE CIDR...  : print what on THIS host lives inside the ranges (one per line).
    hostcheck HOST CIDR...  : print 'inside' or 'outside' for HOST (run on the controller)."""
    if len(argv) < 3:
        print(main.__doc__)
        return 2
    cmd, rest = argv[1], argv[2:]
    if cmd == "cgnat":
        for line in skhostfw_cgnat_conflicts(
                _run("ip", "-j", "addr", "show"), _run("ip", "-j", "route", "show", "default"),
                _read("/etc/resolv.conf", "/run/systemd/resolve/resolv.conf"), rest[1:], rest[0],
                route_get=lambda ns: _run("ip", "-j", "route", "get", ns)):
            print(line)
        return 0
    if cmd == "hostcheck":
        print("inside" if skhostfw_in_cidrs(rest[0], rest[1:]) else "outside")
        return 0
    print(main.__doc__)
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv))

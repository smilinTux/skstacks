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
# skhostfw lockout guards, pure Python (ipaddress and socket only) so the deploy
# plays and v1/tests/test_skhostfw_render.py share one implementation.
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


def skhostfw_extra_keys(extra):
    """EXTRA_ALLOW entries open to everyone, as 'proto/port' strings."""
    return sorted("%s/%s" % (e.get("proto"), e.get("port")) for e in (extra or []) if e.get("from") == "any")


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


def skhostfw_cgnat_conflicts(addr_json, route_json, resolv_text, cidrs, tailnet_interface):
    """What on this host already lives inside the tailnet ranges: the default
    gateway, a nameserver, or an address on an interface that is not the
    tailnet interface (or lo). Anti-spoof would drop that traffic."""
    nets = _nets(cidrs)
    found = []
    for r in _json(route_json):
        if r.get("gateway") and _inside(r["gateway"], nets):
            found.append("default gateway %s" % r["gateway"])
    for m in re.finditer(r"^\s*nameserver\s+(\S+)", str(resolv_text), re.M):
        if _inside(m.group(1), nets):
            found.append("nameserver %s" % m.group(1))
    for ifc in _json(addr_json):
        if ifc.get("ifname") in (tailnet_interface, "lo"):
            continue
        for a in ifc.get("addr_info", []):
            if a.get("local") and _inside(a["local"], nets):
                found.append("address %s on %s" % (a["local"], ifc.get("ifname")))
    return found


class FilterModule(object):
    def filters(self):
        return {
            "skhostfw_extra_keys": skhostfw_extra_keys,
            "skhostfw_in_cidrs": skhostfw_in_cidrs,
            "skhostfw_cgnat_conflicts": skhostfw_cgnat_conflicts,
        }

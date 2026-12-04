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
#
# skfence_cidr_overlaps: which client address ranges overlap a proxy range.
#
# skfence's DASHBOARD_CLIENT_CIDRS and PRIVATE_CLIENT_CIDRS match the
# connection's remote address. A tunnel connector's requests all arrive from
# its own network (EXTRA_NETWORKS, TRUSTED_PROXIES), so a client range that
# equals, contains or sits inside that network admits every visitor coming
# through the tunnel. The deploy play refuses that with this filter.
#
# Stdlib only (ipaddress), no Ansible dependency; unit tests in
# v1/tests/test_skfence_sso_gate_play.py.

import ipaddress


def _net(value):
    try:
        return ipaddress.ip_network(str(value).strip(), strict=False)
    except ValueError:
        return None


def skfence_cidr_invalid(values):
    """Return "<value> is not an IP address or CIDR" for every entry that
    ipaddress cannot parse (for example 999.1.1.1 or 10.0.0.0/40)."""
    return [f"{v} is not an IP address or CIDR" for v in (values or []) if _net(v) is None]


def skfence_cidr_overlaps(clients, proxies):
    """Return "<client> overlaps <proxy>" for every pair of an entry in
    clients and an entry in proxies whose address ranges overlap (equal,
    one containing the other).

    With an empty clients list it returns [] and looks at nothing else, so a
    legacy instance (no client range set) never fails on its proxies. With
    clients set, an entry of either list that is not an address or CIDR is
    reported too: an unparseable proxy entry would otherwise hide an overlap."""
    if not clients:
        return []
    found = skfence_cidr_invalid(clients) + skfence_cidr_invalid(proxies)
    for c in clients:
        cn = _net(c)
        if cn is None:
            continue
        for p in proxies or []:
            pn = _net(p)
            if pn is None or pn.version != cn.version:
                continue
            if cn.overlaps(pn):
                found.append(f"{c} overlaps {p}")
    return found


class FilterModule:
    def filters(self):
        return {"skfence_cidr_overlaps": skfence_cidr_overlaps,
                "skfence_cidr_invalid": skfence_cidr_invalid}

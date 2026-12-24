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
#
# skflow Postgres connection budget: the most connections the configured
# Windmill pools can open, against Postgres max_connections. No Ansible
# dependency beyond the error type, so the test calls it directly.

# Windmill 1.882 pool defaults (DATABASE_CONNECTIONS unset): windmill-common
# lib.rs and backend/src/db_connect.rs. A worker's pool is 5 + NUM_WORKERS - 1,
# and a native-mode worker forces NUM_WORKERS=8, so its pool is 12.
SERVER_DEFAULT = 50
WORKER_DEFAULT = 5
NATIVE_WORKER_DEFAULT = 12
# The Postgres image default.
PG_DEFAULT_MAX = 100

try:
    from ansible.errors import AnsibleFilterError
except ImportError:  # pragma: no cover
    AnsibleFilterError = ValueError


def _int(vault, key, default, minimum=0):
    value = vault.get(key)
    if value is None or str(value) == "":
        return default
    try:
        number = int(str(value))
    except ValueError:
        raise AnsibleFilterError(f"skflow.{key} must be a whole number")
    if number < minimum:
        raise AnsibleFilterError(f"skflow.{key} must be at least {minimum}")
    return number


def _replicas(value, default):
    # Mirrors the compose template's `default(N, true) | int`: empty or 0 is the default.
    return int(value or default)


def skflow_connection_budget(vault, external_db=False):
    # DATABASE_CONNECTIONS set by hand through EXTRA_ENV reaches every service
    # through the env file; the role knobs (environment:) override it.
    extra = (vault.get("EXTRA_ENV") or {}).get("DATABASE_CONNECTIONS")
    extra = {"DATABASE_CONNECTIONS": extra}
    extra_pool = _int(extra, "DATABASE_CONNECTIONS", None, 1)
    server_pool = _int(vault, "SERVER_DATABASE_CONNECTIONS", extra_pool or SERVER_DEFAULT, 1)
    worker_knob = _int(vault, "WORKER_DATABASE_CONNECTIONS", extra_pool, 1)
    worker_pool = worker_knob or WORKER_DEFAULT
    native_pool = worker_knob or NATIVE_WORKER_DEFAULT
    servers = _replicas(vault.get("SERVER_REPLICAS"), 1)

    # (replicas, pool) per job-running service; the group `native` is native mode.
    pools = [(_replicas(vault.get("WORKER_REPLICAS"), 2),
              native_pool if vault.get("WORKER_GROUP") == "native" else worker_pool),
             (_replicas(vault.get("NATIVE_WORKER_REPLICAS"), 0), native_pool)]
    for tagged in vault.get("TAGGED_WORKERS") or []:
        pools.append((_replicas(tagged.get("replicas"), 1),
                      native_pool if tagged.get("group") == "native" else worker_pool))

    external = _int(vault, "EXTERNAL_WORKERS", 0)
    external_pool = _int(vault, "EXTERNAL_WORKER_DATABASE_CONNECTIONS", worker_pool, 1)
    workers_total = sum(n * pool for n, pool in pools)
    needed = servers * server_pool + workers_total + external * external_pool
    required = (needed * 13 + 9) // 10  # ceil(needed x 1.3) without float rounding

    # An external database's limit is only known when the vault declares it.
    effective = _int(vault, "POSTGRES_MAX_CONNECTIONS", None if external_db else PG_DEFAULT_MAX, 1)
    ok = effective is None or required <= effective
    summary = (
        f"skflow Postgres connection budget: needed {needed} "
        f"(server {servers} x {server_pool}, role workers {sum(n for n, _ in pools)} using {workers_total}, "
        f"external workers {external} x {external_pool}), required with 30 percent reserve {required}, "
        f"effective max_connections {effective if effective is not None else 'unknown (external database, not checked)'}")
    return {"needed": needed, "required": required, "effective": effective, "ok": ok, "summary": summary}


class FilterModule:
    def filters(self):
        return {"skflow_connection_budget": skflow_connection_budget}

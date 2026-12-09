"""The one intended difference between skfence's frozen legacy templates
(v1/tests/fixtures/skfence-legacy/) and today's, with no new knob set.

The frozen copy is what an existing estate rendered before the SSO gate
(PR #605). It stays frozen. Since v2.26.40 one thing differs on purpose: with
no dashboard hash (and DASHBOARD_AUTH_MODE unset or legacy) the dashboard and
API are LAN only, as on skfenceha since 2026-11-09, instead of open:

* dynamic-middlewares.yml: the empty traefikAuth chain (and its comment)
  becomes an ipAllowList of DASHBOARD_FALLBACK_ALLOW_CIDRS;
* routers.yml: the dashboard router gains traefikAuth@file after
  dashboard-chain@file.

intended_render(name, old_text, skfence) applies exactly that change to a
frozen render. Every other byte must still match, so the legacy tests compare
the current render with intended_render(...) of the frozen one. With a hash
set it returns old_text unchanged, except for skfence.yml's header comment
line on DASHBOARD_AUTH_HASH, which is corrected in every case (a comment
only). traefik.yml is always returned unchanged.
"""

DEFAULT_FALLBACK = ["127.0.0.1/32", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]

OLD_STUB = (
    "    # No dashboard credentials configured (skfence.DASHBOARD_AUTH_HASH is\n"
    "    # empty): stub middleware so traefikAuth@file references never fail.\n"
    "    traefikAuth:\n"
    "      chain:\n"
    "        middlewares: []\n"
)

NEW_ALLOWLIST_HEAD = (
    "    # Mode lan, or mode basic or legacy (the default) with no credentials\n"
    "    # configured (skfence.DASHBOARD_AUTH_HASH is empty). Fail safe: the\n"
    "    # dashboard and API answer only skfence.DASHBOARD_FALLBACK_ALLOW_CIDRS,\n"
    "    # never the whole internet.\n"
    "    traefikAuth:\n"
    "      ipAllowList:\n"
    "        sourceRange:\n"
)

# The stack file's header comment described the old hashless dashboard. It is
# corrected for every render (a comment, no configuration).
OLD_STACK_COMMENT = "#   - skfence.DASHBOARD_AUTH_HASH (htpasswd string; empty disables dashboard auth)\n"
NEW_STACK_COMMENT = "#   - skfence.DASHBOARD_AUTH_HASH (htpasswd string; empty: LAN-only dashboard)\n"

OLD_ROUTER_LINE = "        - dashboard-chain@file\n"
NEW_ROUTER_LINES = OLD_ROUTER_LINE + "        - traefikAuth@file\n"


# The Traefik socket proxy became read-only: the frozen stack file still carries the
# old broad block (POST 1 and every section), swapped here for the new one.
OLD_PROXY_ENV = (
    "    environment:\n"
    "      API_VERSION: 1.44\n"
    "      CONTAINERS: 1\n      SERVICES: 1\n      TASKS: 1\n      NODES: 1\n      NETWORKS: 1\n"
    "      CONFIGS: 1\n      SECRETS: 1\n      VOLUMES: 1\n      SWARM: 1\n      INFO: 1\n"
    "      IMAGES: 1\n      POST: 1\n"
)
NEW_PROXY_ENV = (
    "    environment:\n"
    "      API_VERSION: 1.44\n"
    "      # Read-only: Traefik only reads Swarm state. Only the sections its providers call\n"
    "      # are on (swarm provider polls, so EVENTS is off); VERSION is on by default in the proxy image.\n"
    "      POST: 0\n      EVENTS: 0\n"
    "      SERVICES: 1\n      TASKS: 1\n      NETWORKS: 1\n      NODES: 1\n"
)


# The error-pages image is tagged with a hash of its source (the playbook sets
# error_pages_src_tag); the frozen stack file still references :latest. The test
# renders pass this tag, so the swap is one fixed string.
ERROR_PAGES_SRC_TAG = "src-0123456789ab"
OLD_ERROR_PAGES_IMAGE = "-error-pages:latest\n"
NEW_ERROR_PAGES_IMAGE = f"-error-pages:{ERROR_PAGES_SRC_TAG}\n"


def no_hash(skfence):
    return skfence.get("DASHBOARD_AUTH_HASH", "") == ""


def intended_render(name, old_text, skfence):
    """The frozen render of `name` with the v2.26.40 dashboard change applied."""
    if name == "skfence.yml.j2":
        assert old_text.count(OLD_STACK_COMMENT) == 1, "the frozen stack file lost its hash comment"
        assert old_text.count(OLD_PROXY_ENV) == 1, "the frozen stack file lost its socket-proxy env block"
        assert old_text.count(OLD_ERROR_PAGES_IMAGE) == 1, "the frozen stack file lost its error-pages image line"
        return (old_text.replace(OLD_STACK_COMMENT, NEW_STACK_COMMENT).replace(OLD_PROXY_ENV, NEW_PROXY_ENV)
                .replace(OLD_ERROR_PAGES_IMAGE, NEW_ERROR_PAGES_IMAGE))
    if not no_hash(skfence):
        return old_text
    if name == "dynamic-middlewares.yml.j2":
        assert old_text.count(OLD_STUB) == 1, "the frozen render lost its empty traefikAuth chain"
        cidrs = skfence.get("DASHBOARD_FALLBACK_ALLOW_CIDRS") or DEFAULT_FALLBACK
        new = NEW_ALLOWLIST_HEAD + "".join(f'          - "{c}"\n' for c in cidrs)
        return old_text.replace(OLD_STUB, new)
    if name == "routers.yml.j2":
        assert old_text.count(OLD_ROUTER_LINE) == 1, "dashboard-chain@file is not on exactly one router"
        assert "traefikAuth@file" not in old_text
        return old_text.replace(OLD_ROUTER_LINE, NEW_ROUTER_LINES)
    return old_text

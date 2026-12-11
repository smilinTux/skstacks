#!/usr/bin/env python3
"""Create or update skmesh's side of Authentik, idempotently.

What NetBird needs from Authentik (AUTH_MODE: authentik):

* an OAuth2/OpenID provider with a PUBLIC client (the dashboard and the
  CLI use authorization code + PKCE), `sub` = the Authentik user's numeric
  id (NetBird's Authentik IdP manager looks users up by that pk), the
  openid/email/profile/offline_access scopes, and the goauthentik.io/api
  scope (the IdP manager's client_credentials token must be allowed to call
  the Authentik API);
* an application (slug = the issuer path /application/o/<slug>/);
* a service account with an app-password token, allowed to view users, for
  NetBird's IdP manager (it lists users and resolves ids to emails);
* optionally the default brand's device code flow, for `netbird up` on a
  machine with no browser.
* optionally an authentication flow bound to this provider only
  (`authentication_flow`, e.g. sksso's CapAuth login): a user who is not
  logged in to Authentik yet goes through that flow when opening skmesh,
  while every other application keeps the brand's default login. Empty =
  the brand's default (and a bound flow is unbound again).

Input: one JSON object on stdin (secrets included, so nothing is on a
command line or in a process environment). Output: one status line per
object, never a secret. Exit non-zero on any API error.

Runs with the Python standard library only (python:3-alpine), from a
throwaway container on sksso's overlay network, against sksso's server
directly; `host` is sent as the Host header because Authentik answers 404
for a Host it does not know (e.g. a swarm service name with an underscore).
Handles the API differences between Authentik 2024.4 (newline-separated
redirect_uris, /propertymappings/scope/, no invalidation flow) and 2024.8+.
"""
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

MANAGED_SCOPES = {
    "openid": "goauthentik.io/providers/oauth2/scope-openid",
    "email": "goauthentik.io/providers/oauth2/scope-email",
    "profile": "goauthentik.io/providers/oauth2/scope-profile",
    "offline_access": "goauthentik.io/providers/oauth2/scope-offline_access",
    "goauthentik.io/api": "goauthentik.io/providers/oauth2/scope-authentik_api",
}
IDP_MANAGER_PERMISSIONS = ["authentik_core.view_user"]


class ApiError(Exception):
    pass


class Api:
    def __init__(self, url, host, token):
        self.base = url.rstrip("/") + "/api/v3"
        self.host = host
        self.token = token

    def call(self, method, path, body=None, ok=(200, 201, 204)):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self.token)
        req.add_header("Accept", "application/json")
        if self.host:
            req.add_header("Host", self.host)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
        if status not in ok:
            # Authentik error bodies name fields, never echo the token.
            raise ApiError(f"{method} {path}: HTTP {status}: {raw[:400].decode(errors='replace')}")
        return json.loads(raw) if raw else None

    def get(self, path, **params):
        q = ("?" + urllib.parse.urlencode(params)) if params else ""
        return self.call("GET", path + q)

    def first(self, path, **params):
        res = self.get(path, **params).get("results", [])
        return res[0] if res else None


def version_tuple(v):
    parts = []
    for p in str(v).split(".")[:2]:
        digits = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(digits or 0))
    return tuple(parts)


def current_version(api):
    """The running Authentik version, from GET /admin/version/.

    `version_current` is a plain version string on every release this
    supports, 2024.4 through 2026.11. Authentik 2026.11 changed the shape of
    this endpoint elsewhere: `version_latest` became an object and
    `version_latest_valid` is gone. Neither is read here. If
    `version_current` itself ever stops being a string, fail with a message
    that says so rather than a KeyError or a wrong version comparison.
    """
    body = api.get("/admin/version/")
    version = body.get("version_current") if isinstance(body, dict) else None
    if not isinstance(version, str) or not version.strip():
        raise ApiError("GET /admin/version/: no version_current string in the answer "
                       "(an Authentik API change?)")
    return version


GRANT_TYPES = (
    "authorization_code",
    "refresh_token",
    "client_credentials",
    "urn:ietf:params:oauth:grant-type:device_code",
)


def ensure(api, path, lookup, desired, label, key="pk"):
    """Create `desired` at `path` if `lookup` finds nothing, else PATCH the
    fields that differ. Returns the object."""
    current = lookup()
    if current is None:
        obj = api.call("POST", path, desired)
        print(f"{label}: created")
        return obj
    changed = {k: v for k, v in desired.items() if not same(current.get(k), v)}
    if not changed:
        print(f"{label}: unchanged")
        return current
    obj = api.call("PATCH", f"{path}{current[key]}/", changed)
    print(f"{label}: updated ({', '.join(sorted(changed))})")
    return obj


def same(have, want):
    if isinstance(want, list) and isinstance(have, list):
        # Compare list-of-object entries on the keys we set only: Authentik
        # 2026.8 adds redirect_uri_type to every redirect URI it returns, and
        # a whole-object compare would PATCH redirect_uris on every deploy.
        keys = set().union(*(x.keys() for x in want if isinstance(x, dict)))
        trim = lambda x: {k: x.get(k) for k in keys} if isinstance(x, dict) and keys else x  # noqa: E731
        norm = lambda xs: sorted(json.dumps(trim(x), sort_keys=True) for x in xs)  # noqa: E731
        return norm(have) == norm(want)
    if isinstance(want, str) and isinstance(have, str) and "\n" in want:
        return sorted(have.split()) == sorted(want.split())
    return have == want


def flow_pk(api, slug, required=True):
    flow = api.first("/flows/instances/", slug=slug)
    if flow is None and required:
        raise ApiError(f"flow '{slug}' not found in Authentik")
    return flow["pk"] if flow else None


def scope_mappings(api, modern):
    path = "/propertymappings/provider/scope/" if modern else "/propertymappings/scope/"
    pks = []
    for scope, managed in MANAGED_SCOPES.items():
        try:
            m = api.first(path, managed=managed)
        except ApiError as exc:
            # older Authentik rejects an unknown `managed` value with a 400
            if "HTTP 400" not in str(exc):
                raise
            m = None
        if m is None:
            m = api.first(path, scope_name=scope)
        if m is None and scope == "goauthentik.io/api":
            # Authentik before 2024.8 ships no managed API-access mapping;
            # the scope only has to exist for a token to carry it.
            m = api.call("POST", path, {"name": "skmesh: authentik API access",
                                        "scope_name": scope, "expression": "return {}",
                                        "description": "authentik API access (NetBird IdP manager)"})
            print("scope mapping goauthentik.io/api: created")
        if m is None:
            raise ApiError(f"scope mapping for '{scope}' ({managed}) not found")
        pks.append(m["pk"])
    return pks


def signing_key(api, name):
    kp = api.first("/crypto/certificatekeypairs/", name=name, has_key="true")
    if kp is None:
        kp = api.first("/crypto/certificatekeypairs/", has_key="true")
    if kp is None:
        raise ApiError("no certificate keypair with a private key to sign tokens")
    return kp["pk"]


SUB_MODES = ("hashed_user_id", "user_id", "user_uuid", "user_username", "user_email", "user_upn")


def truthy(value):
    """A config flag that may arrive as a bool or as a templated string."""
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def provision(api, cfg):
    if (cfg.get("sub_mode") or "user_id") not in SUB_MODES:
        raise ApiError(f"sub_mode {cfg.get('sub_mode')!r} is not one of {', '.join(SUB_MODES)}")
    version = current_version(api)
    modern = version_tuple(version) >= (2024, 8)
    print(f"authentik: {version}")

    provider = {
        "name": cfg["provider_name"],
        "authorization_flow": flow_pk(api, cfg["authorization_flow"]),
        "client_type": "public",
        "client_id": cfg["client_id"],
        "sub_mode": cfg.get("sub_mode") or "user_id",
        "include_claims_in_id_token": True,
        "issuer_mode": "per_provider",
        "signing_key": signing_key(api, cfg["signing_key"]),
        "property_mappings": scope_mappings(api, modern),
    }
    if version_tuple(version) >= (2026, 2):
        # Authentik 2026.2 added OAuth2Provider.grant_types. Existing
        # providers were migrated to every grant type, but one created
        # through the API without the field gets an empty list and every
        # authorize answers "invalid_request" ("Invalid grant_type for
        # provider"). NetBird uses the code flow with refresh tokens
        # (dashboard, CLI PKCE), client_credentials (the IdP manager's
        # service account) and, with DEVICE_AUTH_FLOW, the device code flow.
        provider["grant_types"] = list(GRANT_TYPES)
    if modern:
        provider["redirect_uris"] = [{"matching_mode": "strict", "url": u} for u in cfg["redirect_uris"]]
    else:
        provider["redirect_uris"] = "\n".join(cfg["redirect_uris"])
    # Provider-only login flow (None = the brand's default authentication flow).
    provider["authentication_flow"] = (
        flow_pk(api, cfg["authentication_flow"]) if cfg.get("authentication_flow") else None)
    inval = flow_pk(api, cfg["invalidation_flow"], required=False)
    if inval:
        provider["invalidation_flow"] = inval
    prov = ensure(api, "/providers/oauth2/",
                  lambda: api.first("/providers/oauth2/", name=cfg["provider_name"]),
                  provider, "provider")

    def app_lookup():
        try:
            return api.call("GET", f"/core/applications/{cfg['app_slug']}/")
        except ApiError as exc:
            if "HTTP 404" in str(exc):
                return None
            raise
    app_fields = {
        "name": cfg["app_name"],
        "slug": cfg["app_slug"],
        "provider": prov["pk"],
        "meta_launch_url": cfg["launch_url"],
        # Every other portal tile opens in a new tab (the shared portal-tile
        # helper defaults it to true); Authentik's own default is False.
        "open_in_new_tab": truthy(cfg.get("open_in_new_tab", True)),
    }
    if cfg.get("icon"):
        app_fields["meta_icon"] = cfg["icon"]
    app = ensure(api, "/core/applications/", app_lookup, app_fields, "application", key="slug")

    # IdP manager service account: view users, nothing else.
    role = ensure(api, "/rbac/roles/",
                  lambda: api.first("/rbac/roles/", name=cfg["sa_role"]),
                  {"name": cfg["sa_role"]}, "role", key="pk")
    api.call("POST", f"/rbac/permissions/assigned_by_roles/{role['pk']}/assign/",
             {"permissions": IDP_MANAGER_PERMISSIONS})
    print(f"role permissions: {', '.join(IDP_MANAGER_PERMISSIONS)}")
    group = ensure(api, "/core/groups/",
                   lambda: api.first("/core/groups/", name=cfg["sa_group"]),
                   {"name": cfg["sa_group"], "is_superuser": False, "roles": [role["pk"]]},
                   "group", key="pk")
    user = ensure(api, "/core/users/",
                  lambda: api.first("/core/users/", username=cfg["sa_username"]),
                  {"username": cfg["sa_username"], "name": "skmesh IdP manager",
                   "type": "service_account", "is_active": True,
                   "path": "goauthentik.io/service-accounts"},
                  "service account", key="pk")
    api.call("POST", f"/core/groups/{group['pk']}/add_user/", {"pk": user["pk"]})
    ensure(api, "/core/tokens/",
           lambda: api.first("/core/tokens/", identifier=cfg["sa_token_identifier"]),
           {"identifier": cfg["sa_token_identifier"], "user": user["pk"],
            "intent": "app_password", "expiring": False,
            "description": "NetBird IdP manager (skmesh)"},
           "service account token", key="identifier")
    api.call("POST", f"/core/tokens/{cfg['sa_token_identifier']}/set_key/", {"key": cfg["sa_password"]})
    print("service account token key: set")

    # client_credentials only succeeds for a user the application lets in. Once a
    # portal tile binds the application to a group (skadmin by default), the IdP
    # manager is shut out ("invalid_grant") and every NetBird SSO login that needs
    # an account lookup fails (one estate, 2026-11-14 to 2026-11-26). So when the
    # application is already restricted by bindings, bind the service account
    # itself (policy mode "any" admits nobody else through it). When it has no
    # binding at all it is open to every signed-in user, and a first binding
    # would close it to everyone else (the release gate login proof caught
    # exactly that), so nothing is added; once a tile restricts it, the next
    # deploy adds the binding. Matched client-side and only ever added, like the
    # portal tile script.
    app_pk = app["pk"]
    bindings = [x for x in api.get("/policies/bindings/", target=app_pk).get("results", [])
                if str(x.get("target")) == str(app_pk)]
    mine = [x for x in bindings if x.get("user") == user["pk"]]
    if mine:
        print("service account application binding: present")
    elif not bindings:
        print("service account application binding: not needed (application is open)")
    else:
        order = max([x.get("order", 0) for x in bindings] + [0]) + 1
        api.call("POST", "/policies/bindings/", {"target": app_pk, "user": user["pk"], "order": order,
                                                  "enabled": True, "negate": False, "timeout": 30})
        print("service account application binding: created")

    if cfg.get("device_flow"):
        brand = api.first("/core/brands/", default="true")
        if brand is None:
            raise ApiError("no default brand to attach the device code flow to")
        if brand.get("flow_device_code"):
            print("brand device code flow: already set, left as is")
        else:
            api.call("PATCH", f"/core/brands/{brand['brand_uuid']}/",
                     {"flow_device_code": flow_pk(api, cfg["device_code_flow"])})
            print("brand device code flow: set")


REQUIRED = ("url", "token", "client_id", "provider_name", "app_name", "app_slug",
            "launch_url", "redirect_uris", "authorization_flow", "invalidation_flow",
            "signing_key", "sa_username", "sa_password", "sa_group", "sa_role",
            "sa_token_identifier")


def main():
    cfg = json.load(sys.stdin)
    missing = [k for k in REQUIRED if not cfg.get(k)]
    if missing:
        print("missing config: " + ", ".join(missing), file=sys.stderr)
        return 2
    try:
        provision(Api(cfg["url"], cfg.get("host"), cfg["token"]), cfg)
    except (ApiError, urllib.error.URLError) as exc:
        print(f"authentik provisioning failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

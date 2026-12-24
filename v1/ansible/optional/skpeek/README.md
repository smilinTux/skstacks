# SKPeek

SearXNG metasearch (`searxng/searxng`, pinned by digest) with a Valkey sidecar
for the limiter/cache, published through Traefik at
`skpeek[-<env>].<cluster>.<domain>`. skseek (Perplexica) uses it as its search
backend and needs it deployed first in the same environment.

## Deployment

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/optional/skpeek/deploy_skpeek-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

Swap `prod` for `staging` or `dev` (and the matching playbook/vault
password/inventory) for the other environments.

## Configuration (vault)

```yaml
skpeek:
  CLUSTERNAME: "cluster1"
  DOMAIN: "example.com"
  SECRET_KEY: "<random, required>"   # SearXNG server.secret_key
  INSTANCE_NAME: "SKPeek"            # optional, settings.yml general.instance_name
  DEBUG: false                       # optional, settings.yml general.debug
  THEME: "simple"                    # optional, settings.yml ui.default_theme
  TRAEFIK_MIDDLEWARES: ""            # optional, router middleware chain (default default-no-crowdsec@file)
  SSO_MIDDLEWARE: ""                 # optional, appended forward auth (default authentik@file; none = public)
  extra_env:                         # optional, appended to skpeek.env
    SEARXNG_PRIVACY: "1"
```

`CLUSTERNAME`/`DOMAIN` fall back to the inventory `cluster_name`/`domain`.

### Sign-in: SSO by default (`skpeek.SSO_MIDDLEWARE`)

SearXNG has no login of its own, so the router appends `SSO_MIDDLEWARE`
(default `authentik@file`, the sksso forward auth defined by
skfence/skfenceha) to the END of the chain, whether `TRAEFIK_MIDDLEWARES` is
the default or an instance override, and never twice when the chain already
names it. **sksso must be deployed** (the middleware must exist), or Traefik
drops the router and skpeek is unreachable.

- `SSO_MIDDLEWARE: none` (or `false`): no forward auth, for a deliberately
  public instance.
- empty or unset: the default, `authentik@file` (fail closed).
- any other value: that middleware instead (for example a second sksso).

skseek calls skpeek over the `skpeek-<env>` overlay network, not through
Traefik, so this does not affect skseek's search backend.

### Custom settings.yml: `skpeek.SETTINGS_YML`

By default the deploy renders `settings.yml` from the framework template
(`src/skpeek/etc/settings.yml.j2`, a full upstream-style file), where only the
keys above are hookable. An instance that runs its own settings (for example
a minimal file without `use_default_settings`, its own engine list, outgoing
timeouts, DNS resolvers or `redis.url`) sets `skpeek.SETTINGS_YML` to the
whole file as a string, and the deploy writes it **verbatim** instead:

```yaml
skpeek:
  CLUSTERNAME: "cluster1"
  DOMAIN: "example.com"
  SECRET_KEY: "<random>"
  SETTINGS_YML: !unsafe |
    general:
      instance_name: "SKPeek"
    server:
      secret_key: "<random>"
      limiter: false
    redis:
      url: valkey://redis:6379/0
    outgoing:
      request_timeout: 4.0
    engines:
      - name: duckduckgo
        engine: duckduckgo
        shortcut: ddg
```

- The value must be a string holding YAML that parses as a mapping. Anything
  else (invalid YAML, a scalar or list, or a YAML map instead of a `|` block
  string) stops the deploy with an error naming `skpeek.SETTINGS_YML`, before
  `settings.yml` is written. The error never prints the value.
- Tag the value `!unsafe` so Ansible writes it literally. Without it, any
  `{{ ... }}` or `{% ... %}` in the file (SearXNG's `command` engines use
  `{{QUERY}}`) is templated by Ansible first.
- None of the other `skpeek.*` settings keys (`INSTANCE_NAME`, `DEBUG`,
  `THEME`, `SECRET_KEY`) are applied to a custom file: it is the whole file.
  Set `server.secret_key` in it (or `SEARXNG_SECRET` via `extra_env`).
- The value can hold `server.secret_key`: keep it in the vault.
- Unset or empty: the framework template is rendered exactly as before.
- `limiter.toml` and `uwsgi.ini` are still rendered from the framework
  templates.

`settings.yml` is written `root:root` mode `0640` either way (it carries
`server.secret_key`, so it is not world-readable). The SearXNG entrypoint runs
as root and chowns `/etc/searxng` to `searxng:searxng`, so the container
still reads it.

## Files on the manager

| Path | Mode |
|---|---|
| `/var/data/skpeek-<env>/etc/settings.yml` | `0640` |
| `/var/data/skpeek-<env>/etc/uwsgi.ini`, `limiter.toml` | `0644` |
| `/var/data/config/skpeek-<env>/skpeek.env` | `0644` |
| `/var/data/config/skpeek-<env>/skpeek.sh.env` | `0640` |

## Networks

| Network | Purpose |
|---|---|
| `cloud-public-<env>` | Traefik ingress (framework-shared subnet) |
| `skpeek-<env>` | Service-local overlay (SearXNG to Valkey) |

Override with `skpeek_<env>_networks` in the vault.

## Verification

```bash
docker service ls --filter name=skpeek-<env>
curl -s -o /dev/null -w '%{http_code}\n' https://skpeek.<cluster>.<domain>/
```

## API router (raw status codes for machine traffic)

The router chain usually ends in `error-pages@file`, which replaces any backend 4xx/5xx with an HTML page and
replays the original method there, so API clients never see the app's own status or JSON error. `skpeek[-env]-api` carries the
machine paths (`/search`, `/healthz`, `/autocompleter`, `/config`) through the same chain with each error-pages-bearing chain swapped for its
no-error-pages form; anything else in the chain (CrowdSec, SSO, custom middlewares) is kept. Vault key
`API_MIDDLEWARES` replaces the derived chain whole. `default-no-error-pages@file` carries CrowdSec (when the edge has
`CROWDSEC_ENABLED`) but not `default@file`'s optional IP allowlist: set `API_MIDDLEWARES` if the main chain relies on it. See "API routers" in
`docs/v1-service-catalog.md`.

## Data directories

A deploy creates this role's data directories only when they are missing. It
never changes the owner, group or mode of an existing one, because the service
that writes it owns it after the first start. If a directory has the wrong
owner, fix it by hand once.

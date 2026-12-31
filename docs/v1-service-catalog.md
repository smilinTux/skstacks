# SKStacks v1 Service Catalog

v1 is the Docker Swarm + Ansible framework the current production clusters run
on (see `v1/README.md` for the instance contract: inventory, vault layout,
`/var/data` requirement). It grew from a handful of services to **43** across
four tiers of work landing in quick succession, so this catalog is the single
place to see what exists, what it needs, and how to deploy it.

Every service is deployed the same way:

```bash
ansible-playbook -i envs/<env>/inventory.ini \
  framework/v1/ansible/<tier>/<service>/deploy_<service>-<env>.yml \
  -e target_manager_group=<manager-group> \
  --vault-password-file ~/.vault_pass_env/.<instance>_<env>_vault_pass
```

- `<tier>` is `core` or `optional` (see the table).
- `<manager-group>` is `swarm_managers` for nearly every service; `skfenceha`
  and `skha` need an instance-specific manager group instead (see their own
  sections) because they run per-host or per-tier, not on one selected
  manager.
- A service's vault file lives at
  `<skstacks_vault_dir>/<tier>/group_vars/<env>/<service>-<env>-<domain with
  dashes>-<cluster>_vault.yml` (falling back to `<service>-<env>_vault.yml`),
  per `v1/README.md`'s "Instance contract".
- `/var/data` must be shared storage across every Swarm node (NFS or
  equivalent). See `v1/README.md`.

"First released" below cites the `skstacks-vX.Y.Z` tag from `CHANGELOG.md`
that first published the service. Entries marked **pending** are on this
branch's `## Unreleased` CHANGELOG section and have not shipped in a numbered
tag yet.

## At a glance

| Service | Tier | What it is | Upstream (pinned) | Depends on | Exposes | Storage under `/var/data` | Required vault vars | Notable opt-in flags | First released |
|---|---|---|---|---|---|---|---|---|---|
| [skfence](#skfence) | core | Single-node Traefik edge (reverse proxy/TLS) | Traefik `v3.7.23` | none | `:80`/`:443`, `:8082` ping, dashboard | `runtime/skfence-<env>/{acme,certs}`, `config/skfence-<env>` | `CLOUDFLARE_EMAIL`+token (if ACME on) | `ACME_ENABLED` (false), `ERROR_PAGES_DEBUG` (off) | pending |
| [skfenceha](#skfenceha) | core | HA multi-manager Traefik edge | Traefik `v3.7.23` | none (alt. to skfence) | `:80`/`:443`/`:222`(ssh)/`:8082`, ACME host `:8080` | `runtime/skfenceha-<env>/{acme,certs}` | `CLOUDFLARE_EMAIL`+token (if ACME on) | `CROWDSEC_ENABLED` (false), `RATE_LIMIT_ENABLED` (true), `ERROR_PAGES_DEBUG` (off) | v2.19.0 |
| [skha](#skha) | core | Keepalived VRRP floating VIP | keepalived (apt, unpinned) | none | VIP only, no container ports | none (host config) | `vip`, `auth_pass` | `health_checks` list | pending |
| [sksec](#sksec) | core | CrowdSec agent + Traefik bouncer | crowdsec `v1.8.3` + Traefik plugin `v1.8.2` (vendored; old bouncer `0.5.0` only in `forwardauth` mode) | skfence or skfenceha | `crowdsec-bouncer@file` middleware only, no public router | `config/sksec-<env>/` | `CROWDSEC_AGENT_HOST`, `COLLECTIONS` | `TRAEFIK_HA_MODE` (false) | v2.19.0 |
| [skaegis](#skaegis) | optional | Continuous CVE detection: the Detect step of the suite (Defend sksec, Detect skaegis, Remediate [skpatch](./skpatch-program.md)) | Wazuh `4.14.11` indexer + manager + dashboard (upstream, digest-pinned) | sksso for default `AUTH_MODE: oidc`; skfence or skfenceha | `skaegis[-env].<cluster>.<domain>` (agents on `:1514`/`:1515`) | `skaegis-<env>/{data,backup}` (indexer on local disk with `DATA_NODE`) | `INDEXER_PASSWORD`, `DASHBOARD_PASSWORD`, `API_PASSWORD`, `ENROLMENT_PASSWORD`, `CLUSTER_KEY`; `OIDC_ISSUER`, `OIDC_CLIENT_SECRET` (oidc) | `AUTH_MODE` (oidc), `DATA_NODE` (floating), `AGENT_PUBLISH` (true) | pending |
| [skapp](#skapp) | optional | Bring your own app: a Swarm service (`container`) or a route to a host process (`host`) from one `apps/<name>.yml` file, behind skfence with a visibility (`public`, `sso`, `private`, `private-sso`); part of the Starter Estate kit | your image, exact tag, digest recommended (the sample is `traefik/whoami v1.12.0`) | skfence; sksso for `sso`; a tailnet for `private`; skdoor (or you) for DNS | `<label>.<domain>` (flat names with `CLOUDFLARED: true`), no published port | `skapp-<env>/<name>/<subdir>` (app volumes), `config/skapp-<env>/<name>/` | none; `apps.<name>.secrets` for each secret an app declares | `CLOUDFLARED` (false), `TAILNET_ONLY` (false), `PRIVATE_CLIENT_CIDRS` (the tailnet ranges; `[]` refuses private apps), `HOST_GATEWAY` (auto) | pending |
| [skboard](#skboard) | optional | Vikunja task board (sqlite) | Vikunja `2.9.1` | none | `skboard[-env].<cluster>.<domain>` | `skboard-<env>/data` | `JWT_SECRET`, `CLUSTERNAME`, `DOMAIN` | mailer (off) | v2.19.0 |
| [skbom](#skbom) | optional | OWASP Dependency-Track (SBOM store + CVE matching), the image-patching half of the skpatch program | Dependency-Track `4.14.8` apiserver + frontend, Postgres `18.7` (all digest-pinned) | skfence or skfenceha; sksso for the portal tile or `OIDC_ENABLED` | `skbom[-env].<cluster>.<domain>` | `skbom-<env>/apiserver-data`, `runtime/skbom-<env>/postgres`, `skbom-<env>/database-dump` | `DB_PASSWORD` | `OIDC_ENABLED` (false), `PLACEMENT_CONSTRAINTS` (`node.labels.skbom == true`, not a bare worker), `DATA_NODE` (floating) | pending |
| [skbook](#skbook) | optional | BookStack wiki + MariaDB | BookStack `v26.09-ls285`, MariaDB `12.3.4` | none | `skbook[-env].<cluster>.<domain>` | `skbook-<env>/bookstack/config`, `runtime/skbook-<env>/db` | `MYSQL_ROOT_PASSWORD`, `DB_USERNAME`/`DB_PASSWORD`, `APP_KEY` | `ENABLE_SSO` (false) | v2.19.0 |
| [skdash](#skdash) | optional | Dashy service dashboard, Traefik-API discovery | Dashy `4.10.10` | none | `skdash[-env].<cluster>.<domain>` | `skdash-<env>/config` | `CLUSTERNAME`, `DOMAIN`; `discovery.traefik_api_url`/`_token` if discovery on | `discovery.enabled` (true) | pending |
| [skdesk](#skdesk) | optional | RustDesk relay (hbbs/hbbr) | rustdesk-server (digest-pinned) | none | host ports 21115-21119 (host networking) | `skdesk-<env>/data` | `PLACEMENT_HOSTNAME` | `ENCRYPTED_ONLY` (true) | v2.19.0 |
| [skdoor](#skdoor) | optional | The Cloudflare door: a tunnel (created by API or from a pasted token), its ingress list, the estate's DNS records and a `cloudflared` connector on its own overlay, or DNS records only; part of the Starter Estate kit | cloudflared `2026.12.2` (digest-pinned) | skfence wired to trust the door subnet; Cloudflare zone and API token | none (outbound only), no Traefik router | `config/skdoor-<env>/` (token and record file, root only) | `CLOUDFLARE_API_TOKEN`; `TUNNEL_TOKEN` with `TUNNEL_SOURCE: token` | `MODE` (`tunnel`; `dns` = records only), `TUNNEL_SOURCE` (`api`), `HOSTS` (`[]`), `ADOPT_DNS` (false), `DNS_PROXIED` (false), `REPLICAS` (1) | pending |
| [skflow](#skflow) | optional | Windmill workflow engine shared by tenant stacks (flows, schedules, webhooks, approvals) | Windmill `1.882.0` + Postgres `18.7` (digest-pinned) | skfence or skfenceha; sksso for `SSO_MIDDLEWARE` | `skflow[-env].<cluster>.<domain>` | `runtime/skflow-<env>/{postgres,logs,worker-cache}`, `skflow-<env>/database-dump` | `DB_PASSWORD` (or `DATABASE_URL`) | `SSO_MIDDLEWARE` (none), `NATIVE_WORKER_REPLICAS` (0), `DATA_NODE` (floating) | pending |
| [skform](#skform) | optional | OpenTofu CLI container (idle, `docker exec`-driven) | OpenTofu `1.10.7` | skstor (only if remote state) | none (no Traefik) | `skform-<env>/{state,workspaces,plugins}` | `STATE_BACKEND_TYPE`/`PATH`, `CLUSTERNAME`, `DOMAIN` | per-provider `PROVIDER_*_ENABLED` | v2.15.0 |
| [skgallery](#skgallery) | optional | Immich photo/video management | Immich `v3.4.2` + pgvector/vectorchord Postgres | none | `skgallery[-env].<cluster>.<domain>` | `skgallery-<env>/{upload,thumbs,profile,model-cache}` | `DB_PASSWORD`, `CLUSTERNAME`, `DOMAIN` | `OAUTH_ENABLED`/`SMTP_ENABLED` (false) | pending |
| [skgit](#skgit) | optional | Forgejo git + CI runners | Forgejo `17.0.4`, runner `13.2.1` | none | `skgit[-env].<cluster>.<domain>`, ssh `:222` | `skgit-<env>/{data,config}`, `runtime/skgit-<env>/{dind-data,runner-data}` | `POSTGRES_PASSWORD`, `SHARED_SECRET`, `SECRET_KEY`, `ADMIN_EMAIL`/`PASSWORD` | Actions runner only if `SKGIT_DIND_NODE` set | pending |
| [skgraph](#skgraph) | optional | FalkorDB graph database (Redis protocol) | FalkorDB `v4.18.8` | none | `:16379` via ingress mesh (Redis protocol, no UI) | `skgraph-<env>/data` | `FALKORDB_PASSWORD`, `CLUSTERNAME`, `DOMAIN` | none notable | **v2.11.0** |
| [skgym](#skgym) | optional | openGym gym and body-weight tracker (passkeys, PWA) | openGym `1.4.5` api + web (upstream, digest-pinned) | skfence or skfenceha | `skgym[-env].<cluster>.<domain>` | `skgym-<env>/{data,backup}` | `SESSION_SECRET` | `INVITE_ONLY` (false), `SSO_MIDDLEWARE` (none), `DATA_NODE` (floating), `BACKUP_ENABLED` (true) | pending |
| [skhome](#skhome) | optional | HomeCenter home/property/vehicle/health manager | HomeCenter `3.4.1` app (upstream, digest-pinned) | skfence or skfenceha; sksso for default `AUTH_MODE: sso` | `skhome[-env].<cluster>.<domain>` | `skhome-<env>/{data,backup}` | `AUTH_SECRET` | `AUTH_MODE` (sso), `DATA_NODE` (floating), `BACKUP_ENABLED` (true), `first_install_wait_seconds` (120) | pending |
| [skhostfw](#skhostfw) | optional (host-level) | Host firewall in its own nftables table: drops new connections you did not allow, closes published container ports such as 8082, never trusts the tailnet interface; part of the Starter Estate kit | nftables (host package) | none | none (no container, no router) | `/etc/skhostfw/` (host config) | none | `PUBLIC_TCP_PORTS` (`[]`), `SSH_ALLOW_FROM` (`any`), `TAILNET_ENABLED` (false), `TAILNET_TCP_PORTS` (`[80, 443]`), `EXTRA_ALLOW` (`[]`) | pending |
| [skhub](#skhub) | optional | Nextcloud file sync/collaboration | Nextcloud `35.0.2`, MariaDB `12.3.4` | skstor (only if `storage_backend: skstor`) | `skhub[-env].<cluster>.<domain>` | `skhub-<env>/{data,html,config}` | `nextcloud_admin_user/_password`, `mysql_*`, `CLUSTERNAME`, `DOMAIN` | `storage_backend` (local), `enable_collabora`/`enable_talk_hpb` (false) | pending |
| [skmail](#skmail) | optional | Full SMTP/IMAP mail server | docker-mailserver `17.0.0` | skfence/skfenceha (for ACME cert) | host ports 25/587/465/143/993 | `skmail-<env>/docker-data/dms/{maildata,mailstate}` | `CLUSTERNAME`, `DOMAIN` | `DMS_VERSION` (16.0.1), Rspamd/ClamAV/Fail2ban (all on) | v2.19.0 |
| [skmem-pg](#skmem-pg) | optional | Postgres 17 + pgvector + pg_search + AGE | Postgres 17 custom image `pg17-bm25-age` | none | internal only, no Traefik | `runtime/skmem-pg-<env>/postgres` | `skmem_pg_password` | `skmem_pg_default_agent`/`skmem_pg_graph` | v2.14.0 |
| [skmesh](#skmesh) | optional | Netbird self-hosted WireGuard mesh VPN | netbird `0.85.2` (mgmt/signal/relay), dashboard `v2.103.1` | sksso (OIDC app) | `skmesh.<cluster>.<domain>` (path-routed) | `skmesh-<env>/database-dump` | `NETBIRD_*` secrets, `POSTGRES_PASSWORD`, `SSO_HOST_IP` | `DEPLOY_COTURN` (false) | v2.19.0 |
| [skmon](#skmon) | optional | Observability stack (metrics, logs, alerts, optional profiles) | VictoriaMetrics `v1.158.0`, Grafana Alloy `v1.21.3`, Loki `3.7.11`, Grafana `13.4.0`, Alertmanager `v0.35.1` (all digest-pinned, `pins.yml`) | Authentik (Grafana OIDC, forward auth for vmui and Alertmanager, tiles) | `skmon\|vmui\|alertmanager[-env].<cluster>.<domain>` | `DATA_PATH` on `DATA_NODE` (local disk, default `/srv/local/skmon-<env>`) | `DATA_NODE`, `ESTATE`, `CLUSTERNAME`, `DOMAIN`, `GRAFANA_ADMIN_USER/_PASSWORD`, `GRAFANA_SECRET_KEY`, `GRAFANA_OIDC_CLIENT_ID/_SECRET`, `AUTHENTIK_HOST`, `HEALTHZ_ALLOW`, `SKALERT_SCRIPT_SRC/_SHA256`, `ALERT_ROUTING`, `ALERT_SECRETS`, `ALERT_OUT_OF_DOMAIN_CHANNEL` | `DATA_PATH`, `PROBES` (default: every Traefik router host), `PROFILING`, `PVE`, `METRICS_RETENTION` (90d), `LOGS_RETENTION` (30d), `replicas` (1; 0 = parked); full table in the [README](../v1/ansible/optional/skmon/README.md) | v2.15.0 |
| [sknet](#sknet) | optional | Network flow visibility: Akvorado flow collector and console (Kafka + ClickHouse), optional live view | Akvorado `2026.10.1`, Kafka `4.4.0` (digest-pinned), ClickHouse `26.8`, Caddy `2.11.9` (tag-pinned) | skfence or skfenceha; sksso for the portal tile and forward auth; exporters (host plays) | `sknet[-env].<cluster>.<domain>`, `sknet-live[-env].<cluster>.<domain>`; UDP `2055` / `4739` host mode on `DATA_NODE` | `DATA_DIR` on `DATA_NODE` (local disk, default `/var/lib/sknet-<env>`) | `DATA_NODE`, `FLOW_SOURCES`, `GATE_SECRET` | `ALLOW_CIDRS` (RFC1918 + CGNAT), `AUTH_MODE` (`authentik`), `FLOW_TTL_DAYS` (30), `FLOW_AGG_TTL_DAYS` (90), `DISK_BUDGET_GB` (20), `MIN_FREE_GB` (5), `LIVE_UPSTREAM` (unset: no live host on the gate), `PROXY_PLACEMENT_CONSTRAINTS`, `STATIC_EXPORTERS`, `NETWORKS`, `*_MEMORY_LIMIT` (3.4 GB total); exporter hostvars `sknet_collector`, `sknet_allow_public_collector`, `sknet_netflow_port`, `allow_package_install`; live host play `live.yml` hostvars `sknet_live_interfaces`, `sknet_live_bind`, `sknet_live_allow_sources`, `sknet_live_memory_max` (512M), `sknet_live_allow_public_bind`, `sknet_live_purge_data`, vault `NTOPNG_IMAGE` | pending |
| [skorch](#skorch) | optional | n8n workflow automation | n8n (digest-pinned) + pgvector Postgres | none | `skorch[-env].<cluster>.<domain>` | `skorch-<env>/{n8n_data,database-backup,gpg-keys}` | `POSTGRES_USER/_PASSWORD/_DB`, `REDIS_PASSWORD` | `enable_gpg_signer` (false) | v2.18.0 |
| [skpatch-hosts](#skpatch-hosts) | optional | Linux update/patch dashboard (SSH, holds a key per estate); host half of the [skpatch program](./skpatch-program.md) | linux-update-dashboard `2026.12.17` (upstream, digest-pinned) | skfence or skfenceha; sksso for default `AUTH_MODE: sso` | `skpatch-hosts[-env].<cluster>.<domain>` | `skpatch-hosts-<env>/data` | `LUDASH_ENCRYPTION_KEY`, `SSH_PUBLIC_KEY` (provisioning) | `AUTH_MODE` (sso), `ALLOW_ACTIONS` (false, enforced by `provision_skpatch_hosts_nodes.yml`, not this deploy), `DATA_NODE` (floating) | pending |
| [skpdf](#skpdf) | optional | Stirling-PDF toolkit | Stirling-PDF `3.6.2` | sksso (forward auth by default, `SSO_MIDDLEWARE: none` opts out) | `skpdf[-env].<cluster>.<domain>` | `skpdf-<env>/{trainingData,customFiles}` | `CLUSTERNAME`, `DOMAIN`; `SECURITY_INITIAL_PASSWORD` if login on | `SECURITY_ENABLELOGIN` (false) | v2.13.0 |
| [skpeek](#skpeek) | optional | SearXNG metasearch engine | SearXNG (digest-pinned) + Valkey `9.2.2-alpine` | sksso (forward auth by default, `SSO_MIDDLEWARE: none` opts out) | `skpeek[-env].<cluster>.<domain>` | `skpeek-<env>/etc` | `SECRET_KEY` | none notable | v2.16.0 |
| [skport](#skport) | optional | Portainer CE (Swarm web UI) | Portainer CE `2.45.6` | none (its own socket-proxy in the stack) | `skport[-env].<cluster>.<domain>` | `skport-<env>/data` | `CLUSTERNAME`, `DOMAIN` | none (no baked admin password) | v2.19.0 |
| [skpods](#skpods) | optional | Solid pod hosting (WebID + storage per user); engine `nextcloud`: a slim standalone Nextcloud with only the Solid app | instance-built engine image (official Nextcloud + Solid app, digest-pinned), Postgres `18.7`, Redis `8.10.3` | skfence or skfenceha | `pods[-env].<cluster>.<domain>` | `skpods-<env>/{html,config,data}`, `runtime/skpods-<env>/{postgres,redis}` | `NEXTCLOUD_IMAGE`, `ADMIN_PASSWORD`, `DB_PASSWORD` | `ENGINE` (nextcloud), `INGRESS_NETWORK`, `REGISTRY_LOGIN`, `SEED_USERS`, `DATA_NODE` (floating) | pending |
| [skpulse](#skpulse) | optional | Uptime Kuma status monitoring | Uptime Kuma `2.5.13` | sksso (Authentik forward auth, `AUTH_MODE: sso`, the default) | `skpulse[-env].<cluster>.<domain>` | `skpulse-<env>/uptime-kuma` | `CLUSTERNAME`, `DOMAIN` | `AUTH_MODE` (sso/local), `SSO_MIDDLEWARE`, `METRICS_BYPASS_SSO`, manual `discover-traefik-frontends.sh` helper | v2.16.0 (AUTH_MODE: v2.26.11) |
| [skreg](#skreg) | optional | Docker Registry v2 | `registry:2` (floating) | none | `:5000` (no Traefik/TLS) | `skreg-<env>/data` | `vault_skreg_registry_http_secret` | none | v2.14.0 |
| [skseek](#skseek) | optional | Perplexica AI search UI | Perplexica (digest-pinned) | **skpeek** (must be deployed first, same env); sksso (forward auth by default, `SSO_MIDDLEWARE: none` opts out) | `skseek[-env].<cluster>.<domain>` | `skseek-<env>/data` | none framework-required (model keys all opt-in) | model provider keys (all off) | v2.19.0 |
| [sksso](#sksso) | optional | Authentik OIDC identity provider | Authentik `2024.4.2` | none | `sso[-env].<cluster or bare>.<domain>` | `sksso-<env>/media`, `runtime/sksso-<env>/postgres` | `postgres_user/_password`, `authentik_secret_key`, `CLUSTERNAME`, `DOMAIN` | `csrf_extra_origins` ([]) | pending |
| [skstor](#skstor) | optional | Garage S3-compatible object storage | Garage `v2.6.0` (digest-pinned) | none (consumed by skhub/skform/skbackup) | `skstor[-env].<cluster>.<domain>`, S3 API `:3900` | `skstor-<env>/{meta,data}` | `rpc_secret`, `CLUSTERNAME`, `DOMAIN` | `REPLICATION_FACTOR` (1), `db_engine` (sqlite) | v2.18.0 |
| [sksync](#sksync) | optional | Syncthing continuous file sync | Syncthing `2.2.0` (digest-pinned, `SYNCTHING_VERSION`) | none | `sksync[-env].<cluster>.<domain>`, `:22000` tcp/udp | `sksync-<env>/sync-data` | `SYNCWALLET`, `ENCRYPTION_TOKEN`, `UUID`, `TZ` | none | v2.16.0 |
| [sktailnet](#sktailnet) | optional (host-level) | Tailscale on the host (or against a self-hosted headscale), joined by auth key or login URL; part of the Starter Estate kit | Tailscale `1.104.7` (vendor apt package, held) | none | none (no container, no router); gives the host a tailnet address | `/var/lib/sktailnet/facts.json` (host) | `AUTH_KEY` with `LOGIN_MODE: authkey` | `LOGIN_MODE` (`authkey`), `LOGIN_SERVER` (`""`), `ACCEPT_DNS` (false), `SSH` (false), `STATE` (`present`) | pending |
| [skvector](#skvector) | optional | Qdrant vector database | Qdrant `v1.17.0` | none | `skvector[-env].<cluster>.<domain>` (HTTP+gRPC) | `skvector-<env>/{storage,snapshots}` | `CLUSTERNAME`, `DOMAIN` | `QDRANT_API_KEY` (unset = no auth), `QDRANT_READ_ONLY_API_KEY`, `UI_HOST_ENABLED` (false, SSO web UI host `skvector-ui[-env]`), `UI_KEY_MODE` (read_only) | v2.12.0 |
| [skwhoami](#skwhoami) | optional | traefik/whoami echo/test service | traefik/whoami `v1.12.0` | none | 3x `skwhoami0{1,2,3}[-env].<cluster>.<domain>` | none (stateless) | `CLUSTERNAME`, `DOMAIN` | none | v2.19.0 |
| [skwrit](#skwrit) | optional | Matter engine worker (drafting with gates, release, publishing to Nextcloud) | per-site image, digest-pinned; optional nextcloud-mcp `0.218.0` | skflow (calls it), skhub | none (internal overlay, port 8080) | none (external state volume) | `SKWRIT_IMAGE`, `NEXTCLOUD_URL` | `NEXTCLOUD_MCP_ENABLED` (false), `STACK_NAME`, `WORKER_SERVICE` | pending |
| [skbackup](#skbackup) | optional (host-level) | Snapshots, per-app copies, dump hooks, restic offsite, restore tests, alerts on the storage host | sanoid + rsync + restic (host packages) | a storage host in an inventory group (default `storage_hosts`), ideally ZFS | none (no web UI, no swarm stack) | `/etc/<short_name>`, `/var/lib/<short_name>` on the storage host | `data_target`; `offsite.repository` + `offsite.password` when offsite is on | every tier toggle, `branding` (white-label) | v2.23.0 (restic; the Duplicati app of v2.19.0 to v2.22.0 is retired) |

## Router middleware overrides

Services whose Traefik router used to hardcode `default-no-crowdsec@file` read
the router's whole middleware chain from one vault key, so an instance can put
a router behind sksec's `crowdsec-bouncer@file` (or any other chain) without
hand-editing live service labels. Same convention as
`skgallery.TRAEFIK_MIDDLEWARES`. Unset or empty renders byte-identical to
earlier releases. The value REPLACES the chain: copy the default and edit it,
so a service's own middleware (skpdf's upload limit, skvector's buffering) is
kept. `[-env]` is empty on prod and `-dev`/`-staging` otherwise.

| Vault key | Router | Default chain |
|---|---|---|
| `skboard.TRAEFIK_MIDDLEWARES` | `skboard[-env]` | `default-no-crowdsec@file` |
| `skflow.TRAEFIK_MIDDLEWARES` | `skflow[-env]` (and `-api`, `-outpost` with SSO) | `default-no-crowdsec@file` |
| `skgit.TRAEFIK_MIDDLEWARES` | `skgit[-env]` | `default-no-crowdsec@file` |
| `skgit.API_MIDDLEWARES` | `skgit[-env]-api` (`/api/`, git smart HTTP, LFS) | the main chain with `default@file` swapped for `default-no-error-pages@file` and `default-no-crowdsec@file` for `default-no-crowdsec-no-error-pages@file` |
| `skgit.RUNNER_RPC_MIDDLEWARES` | `skgit[-env]-runner-rpc` (only with the bouncer on the main router) | `default-no-crowdsec-no-error-pages@file` (a deliberate bypass: a slow LAPI must not starve runners) |
| `skorch.TRAEFIK_MIDDLEWARES` | `skorch[-env]` | `default-no-crowdsec@file` |
| `skpdf.TRAEFIK_MIDDLEWARES` | `skpdf[-env]` | `default-no-crowdsec@file,skpdf[-env]-upload` (then `SSO_MIDDLEWARE`) |
| `skpeek.TRAEFIK_MIDDLEWARES` | `skpeek[-env]` | `default-no-crowdsec@file` (then `SSO_MIDDLEWARE`) |
| `skport.TRAEFIK_MIDDLEWARES` | `skport[-env]` | `default-no-crowdsec@file` |
| `skpulse.TRAEFIK_MIDDLEWARES` | `skpulse[-env]` | `default-no-crowdsec@file` |
| `skseek.TRAEFIK_MIDDLEWARES` | `skseek[-env]` | `default-no-crowdsec@file` (then `SSO_MIDDLEWARE`) |
| `skstor.TRAEFIK_MIDDLEWARES` | `skstor[-env]` (web, the S3 API) | `default-no-error-pages@file` (S3 clients need the XML error bodies) |
| `skvector.TRAEFIK_MIDDLEWARES` | `skvector[-env]` (HTTP) | `skvector[-env]-buffering,default-no-error-pages@file` |
| `skvector.TRAEFIK_MIDDLEWARES_GRPC` | `skvector[-env]-grpc` | `default-no-error-pages@file` |
| `skorch.API_MIDDLEWARES` | `skorch[-env]-api` (`/webhook`, `/api/`, `/rest/`, `/mcp`, `/healthz`, `/metrics`) | derived, see below |
| `skport.API_MIDDLEWARES` | `skport[-env]-api` (`/api/`) | derived |
| `skpdf.API_MIDDLEWARES` | `skpdf[-env]-api` (`/api/`, `/v3/api-docs`) | derived from the resolved chain (keeps `skpdf[-env]-upload` and `SSO_MIDDLEWARE`) |
| `skseek.API_MIDDLEWARES` | `skseek[-env]-api` (`/api/`) | derived from the resolved chain (keeps `SSO_MIDDLEWARE`) |
| `skpeek.API_MIDDLEWARES` | `skpeek[-env]-api` (`/search`, `/healthz`, `/autocompleter`, `/config`) | derived from the resolved chain (keeps `SSO_MIDDLEWARE`) |
| `skboard.API_MIDDLEWARES` | `skboard[-env]-api` (`/api/`, `/dav/`, `/.well-known/`, `/health`) | derived |
| `skgallery.API_MIDDLEWARES` | `skgallery[-env]-api` (`/api/`, `/.well-known/`) | `large-upload-buffering@file,default-security-headers@file` |
| `skflow.API_MIDDLEWARES` | `skflow[-env]-api` (`/api/`, or `SSO_EXEMPT_PREFIXES` with SSO) | derived |
| `skaegis.API_MIDDLEWARES` | `skaegis[-env]-api` (`/api/`; the SSO middleware is appended) | derived |
| `skpayment.API_MIDDLEWARES` | `skpayment[-env]-api` (`/checkout/`, `/portal/`, `/health`, `/status`) | derived |
| `skpayment.WEBHOOK_MIDDLEWARES` | `skpayment[-env]-webhook` | `default-no-crowdsec-no-error-pages@file` (a deliberate bypass: Stripe's callers are never banned) |
| `skbook.API_MIDDLEWARES` | `skbook[-env]-api` (`/api/`, `/status`), only when the instance sets `router_middlewares` | derived from `router_middlewares` |
| `skstream.API_MIDDLEWARES` | `skstream[-env]-api` (everything except `/web`), only when the instance sets `router_middlewares` | derived from `router_middlewares` |
| `sksso.API_MIDDLEWARES` | `sksso[-env]-server-api` (`/application/o/`, `/api/v3/`, `/-/`, `/.well-known/`), only when the instance sets `router_middlewares` | derived from `router_middlewares` |
| `skhub.API_MIDDLEWARES` | `skhub-api` (OCS, `/remote.php/`, `/public.php/`, `/status.php`, `/.well-known/`, login flow v2, apps' `/api/`) | derived from the secure router's chain (`skhub,skhub-dav` kept) |
| `skpulse.BYPASS_TRAEFIK_MIDDLEWARES`, `skpulse.METRICS_TRAEFIK_MIDDLEWARES` | `skpulse[-env]-public` (push, status pages, badges), `-metrics` | `TRAEFIK_MIDDLEWARES` with error pages removed |
| `skrac.AGENT_TRAEFIK_MIDDLEWARES` | `skrac[-env]-agent` (MeshAgent paths) | `TRAEFIK_MIDDLEWARES` with error pages removed |

### API routers: machine traffic never meets error-pages

The shared chains `default@file`, `default-no-crowdsec@file`, `upload-chain*@file` and `skai-chain@file` end in
`error-pages@file`, which replaces any backend 400 and 402-599 with an HTML "Error NNN" page and replays the
ORIGINAL method there. The page carries the status, a title and a message only; the edge role's
`ERROR_PAGES_DEBUG` (default `off`) adds a debug panel with cluster details that every visitor can read, so it
stays off on anything reachable from the internet (skfence and skfenceha READMEs, "Error pages"). API clients, webhook senders, WebDAV and S3 clients, git, OIDC clients and health probes
then never see the app's real status or JSON error. Every app with machine traffic therefore has a second,
higher-priority router (`-api`) for its machine paths. Its default chain is the main chain with each
error-pages-bearing chain swapped for its no-error-pages form: `default@file` and `default-no-crowdsec@file`
become `default-no-error-pages@file` and `default-no-crowdsec-no-error-pages@file` (rate limit, security headers,
gzip; the first also carries CrowdSec when the edge has `CROWDSEC_ENABLED`), the upload chains become
`large-upload-buffering@file,default-security-headers@file`, and every other middleware in the chain
(CrowdSec bouncer, SSO, an app's own limits) is kept. The `API_MIDDLEWARES` knob replaces it whole. Three caveats:
`default-no-error-pages@file` carries CrowdSec (same switch and place as `default@file`) but not `default@file`'s
optional IP allowlist, so an instance whose main chain is `default@file` with `WHITELIST_IPS` and wants the same on
the API router sets `API_MIDDLEWARES` explicitly; an app whose main chain is `default-no-crowdsec@file` (a deliberate CrowdSec
bypass) keeps the bypass on its `-api` router, because that swap lands on `default-no-crowdsec-no-error-pages@file`
(sksso's machine router is the exception and always keeps the bouncer); and an app whose chain comes from the instance vault (`router_middlewares`:
skbook, skstream, sksso, skhub) only gets the API router when that chain is set. skstor, skvector and skwhoami
are API-only, so their default chain simply has no error pages. `v1/tests/test_error_pages_api_paths.py` asserts
the real machine paths of each app and fails a new app that routes through error-pages without declaring its
machine paths.

skpdf, skpeek and skseek append `<svc>.SSO_MIDDLEWARE` (default
`authentik@file`) after the chain, including an overridden one; see each
service below. Do not copy it into `TRAEFIK_MIDDLEWARES` (it is never added
twice, but it is not needed either).

Example (prod, one router behind the bouncer):

```yaml
skpulse:
  TRAEFIK_MIDDLEWARES: "crowdsec-bouncer@file,default@file"
```

skgallery (`skgallery.TRAEFIK_MIDDLEWARES`, default
`upload-chain-no-crowdsec@file`) and skwhoami (`skwhoami.MIDDLEWARES`, a map of
service name to chain) had their own keys already. Follow sksec's activation
order (CHANGELOG, `skstacks-v2.22.0` upgrade notes) before pointing a real router at
the fail-closed bouncer.

---

## Core services

### skfence

Single-node Traefik edge: reverse proxy, TLS termination, a
`docker-socket-proxy` sidecar (Traefik never touches `docker.sock` directly),
`certs-dumper`, and branded error pages. Every other service's Traefik labels
assume one of skfence or skfenceha is running.

**Prerequisites**: none. Deploy this (or skfenceha) first on a new cluster.

**Minimal vault snippet** (`core/group_vars/prod/skfence-prod-<domain>-<cluster>_vault.yml`):

```yaml
skfence:
  ACME_ENABLED: false            # true for real Let's Encrypt certs
  # CLOUDFLARE_EMAIL: "changeme@example.com"   # required only if ACME_ENABLED: true
  # CLUSTERNAME / DOMAIN fall back to the inventory's own cluster_name/domain
```

**Deploy**:

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/core/skfence/deploy_skfence-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

**Health check**: `curl http://<manager-ip>:8082/ping`; certs-dumper carries
its own container healthcheck.

**Gotchas**: single replica, so there is exactly one ACME lease per cluster.
Run skfenceha instead on a multi-manager cluster that needs HA. Rate limiting
is unconditional (always on) in skfence's own dynamic-middlewares template;
there is no `RATE_LIMIT_ENABLED` toggle here (that knob only exists on
skfenceha). See `v1/ansible/core/skfence/README.md` for the quick reference
skfenceha's own comments point at.

**SSO gate (opt-in)**: skfence can gate apps and its dashboard with sksso on a
single node. `SSO_MIDDLEWARE_ENABLED` renders `authentik@file` (as skfenceha),
`DASHBOARD_AUTH_MODE` (`sso`, `basic`, `lan`; unset keeps today's `legacy`
rendering) picks the dashboard gate, `SHARED_CHAINS_ENABLED` adds the chains other
roles' labels name, `DROP_FORWARDED_HEADERS` strips forged forwarded headers on
`websecure`, `DASHBOARD_CLIENT_CIDRS` and `PRIVATE_CLIENT_CIDRS`
(`private-allowlist@file`) limit routers to client addresses such as a tailnet,
`SECURITY_HEADERS` replaces the default headers, `EXTRA_NETWORKS` joins Traefik to
extra overlays and `SKAPP_ROUTES_ENABLED` reserves `skapp-*.yml`. All default off;
the README has the table and an example.

**Starter Estate wiring**: `sk-estate` sets the knobs above for a single machine and, for
the tunnel door, `TRUSTED_PROXIES` and `EXTRA_NETWORKS` for the connector's overlay. Hand
built estates follow the skdoor README's "Wiring the edge". See
[docs/starter-estate/QUICKSTART.md](./starter-estate/QUICKSTART.md).

**Dashboard default**: with no `DASHBOARD_AUTH_HASH` and no `DASHBOARD_AUTH_MODE`
the dashboard and API are LAN only (`DASHBOARD_FALLBACK_ALLOW_CIDRS`, default
loopback and RFC 1918), as on skfenceha; until v2.26.40 they were open. Set a
hash, `DASHBOARD_AUTH_MODE: sso`, or your own client ranges in
`DASHBOARD_FALLBACK_ALLOW_CIDRS` to reach it from elsewhere. Behind a
host-installed tunnel or a LAN reverse proxy (cloudflared or nginx on the host,
relaying from loopback or the LAN), the dashboard stays reachable through it and
the play cannot warn, so set a hash or use `sso`.

### skfenceha

The HA alternative to skfence for multi-manager clusters: a dedicated
ACME-master Traefik instance plus a `global`-mode worker tier, dynamic
middlewares/TLS, and the same error-pages/certs-dumper sidecars. **Do not run
skfence and skfenceha on the same cluster.**

**Prerequisites**: a multi-manager Swarm cluster; a manager group specific to
this instance (not the shared `swarm_managers`).

**Minimal vault snippet**:

```yaml
skfenceha:
  ACME_ENABLED: false
  RATE_LIMIT_ENABLED: true       # skfenceha defaults this ON (skfence has no such toggle)
  CROWDSEC_ENABLED: false        # true only if sksec's bouncer is deployed on this cluster
  # CLOUDFLARE_EMAIL / vault_skfenceha_cloudflare_dns_token required only if ACME_ENABLED: true
```

**Deploy**:

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/core/skfenceha/deploy_skfenceha-prod.yml \
  -e target_manager_group=<instance>-managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

**Health check**: `curl http://<manager-ip>:8082/ping` against any worker.

**Gotchas**: exactly one manager must carry the `traefik.acme.master=true`
node label. The playbook itself relocates this label to the run's selected
manager and strips it from every other node in `target_manager_group` on
each run, so a manual label never sticks. `cf_token_update.sh` and
`create_user_password.sh` are operator helpers, not part of the deploy
itself. Each tier's overlay subnet is pinned to a distinct `172.16.x.0/24`;
review against any existing cluster allocation before first deploy.

### skha

Keepalived VRRP floating VIP failover. This is the framework's one documented
**per-host exemption**: it runs on every host in `target_manager_group`, not
a single selected manager, because VRRP identity (priority, peers, interface)
is legitimately per-node.

**Prerequisites**: skfence or skfenceha already deployed if you want the
default health check (port 80/443) to mean anything.

**Minimal vault snippet**:

```yaml
skha:
  vip: "203.0.113.10/24"    # REQUIRED, no default
  auth_pass: "changeme"     # REQUIRED, same value on every manager
```

**Deploy**:

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/core/skha/deploy_skha-prod.yml \
  -e target_manager_group=<instance>-managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

**Health check**: `ip -4 addr show <interface>` on each manager. Exactly one
should carry the VIP as a secondary address.

**Gotchas**: the node labeled `traefik.acme.master=true` runs as `state
MASTER` with **no health checks**, so the VIP never migrates off it mid
certificate-renewal; `nopreempt` means a failed-over VIP does not
automatically return once the higher-priority node recovers. See
[skha's own README](../v1/ansible/core/skha/README.md) for the full detail.

### sksec

CrowdSec agent plus a bouncer that runs inside Traefik: behavioral intrusion
detection and automated blocking for every router that opts a
`crowdsec-bouncer@file` middleware in. Since v2.26.39 the bouncer is the
CrowdSec hub's Traefik plugin, vendored and loaded as a Traefik local plugin
by skfence/skfenceha (`sksec.BOUNCER_MODE: plugin`, the default); the old
`fbonalair/traefik-crowdsec-bouncer` forwardAuth container is kept for one
release as `BOUNCER_MODE: forwardauth`. **Deploy skfence/skfenceha before
sksec** on an upgrade. Full detail, verification steps and rollback in the
[sksec README](../v1/ansible/core/sksec/README.md).

**Prerequisites**: skfence or skfenceha already deployed (sksec auto-detects
which one is running from the live Docker services, falling back to
on-disk config).

**Minimal vault snippet**:

```yaml
sksec:
  APP_ENV: "prod"
  CROWDSEC_AGENT_HOST: "sksec-prod_crowdsec:8080"
  COLLECTIONS: "crowdsecurity/linux crowdsecurity/traefik"
  TRAEFIK_HA_MODE: false   # true only on a skfenceha (multi-node) cluster
```

**Deploy**:

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/core/sksec/deploy_sksec-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

**Health check**: `cscli` commands in `src/sksec/crowdsec_commands`; confirm
the bouncer is registered (`cscli bouncers list`).

**Gotchas**: sksec only stands up the agent and bouncer. To actually put
skfenceha's routers behind it, also set `skfenceha.CROWDSEC_ENABLED: true`
(off by default there). `CROWDSEC_BOUNCER_API_KEY` is auto-generated and
persisted on first deploy if left unset, so re-running the playbook does not
rotate it.

---

## Optional services

### skaegis

Continuous CVE detection on unmodified upstream [Wazuh](https://github.com/wazuh/wazuh-docker) 4.14.11
(GPL-2.0): an indexer, a manager, a dashboard and a backup sidecar, every image
pinned by digest. It is the Detect step of the suite: Defend (sksec), Detect
(skaegis), Remediate ([skpatch](./skpatch-program.md)). It detects known,
published CVEs on every host that runs an agent; it does not patch anything,
and the remediation loop drafts changes for a human to review, never
auto-merging. Sign-in is the dashboard's own OpenID login against sksso,
admin-only: the gate and the in-app admin role are the group `skadmin`.

**Prerequisites**: sksso deployed first with `SKAEGIS_OIDC_CLIENT_SECRET` set
(it creates the provider, the application and the `skadmin` binding); a node
labelled `docker node update --label-add skaegis=true <node>`; `vm.max_map_count`
262144 on the indexer node (the play sets it when `DATA_NODE` is set); the
indexer's data on local disk, never NFS.

**Minimal vault snippet**:

```yaml
skaegis:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  INDEXER_PASSWORD: "<openssl rand -base64 24 | tr -d '/+=\n'>"
  DASHBOARD_PASSWORD: "<openssl rand -base64 24 | tr -d '/+=\n'>"
  API_PASSWORD: "Aa1.<openssl rand -hex 16>"
  ENROLMENT_PASSWORD: "<openssl rand -base64 24 | tr -d '/+=\n'>"
  CLUSTER_KEY: "<openssl rand -hex 16>"
  OIDC_ISSUER: "https://sso.<cluster>.<domain>/application/o/skaegis/"
  OIDC_CLIENT_SECRET: "<same as sksso.SKAEGIS_OIDC_CLIENT_SECRET>"
```

**Deploy**: `deploy_skaegis-<env>.yml`, standard invocation, then
`provision_skaegis_agents.yml -l <hosts>` for Linux agents (Windows through the
skrac rail, see the SOP).

**Health check**: `docker service ls | grep skaegis-<env>` shows `1/1` for
indexer, manager and dashboard; `curl -sI https://skaegis.<cluster>.<domain>/`
returns the dashboard's redirect to sign-in.

**Gotchas**: API_PASSWORD must satisfy the Wazuh API password policy or the
manager refuses to start. The internal `admin` user (`INDEXER_PASSWORD`) is the
break-glass login: store it off-cluster. Agents are held at the pinned version
(`apt-mark hold`) so skpatch-hosts never moves them. Sizing: about 9 to 11 GB
RAM reserved, 4 to 5 vCPU and 150 GB local disk for a comfortable production
instance. See the [README](../v1/ansible/optional/skaegis/README.md) and
[SOP](../v1/ansible/optional/skaegis/SOP.md).

### skboard

Vikunja Kanban/task board, single container, sqlite (no database sidecar).

**Prerequisites**: none.

**Minimal vault snippet**:

```yaml
skboard:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  JWT_SECRET: "changeme"   # pin this; rotating it invalidates every session
```

**Deploy**: `deploy_skboard-<env>.yml`, standard invocation.

**Health check**: no container healthcheck ships (the image has no
shell/curl). Check `docker service ps <stack>_vikunja` or hit the router URL.

**Gotchas**: single-manager, sqlite-on-shared-storage deploy; after 3
restart failures in 120s Swarm stops retrying and the service sits at 0
replicas until forced. See its [README](../v1/ansible/optional/skboard/README.md).

### skbom

OWASP Dependency-Track: `apiserver` (Java API, does the CVE matching) and
`frontend` (static SPA) behind one host, Traefik routing
`PathPrefix(`/api`)` to `apiserver` and everything else to `frontend`,
plus its own Postgres and a `pg_dumpall` sidecar (the same Postgres image
[skflow](#skflow) defaults to, so the two share a layer). The image-side
CVE register for the wider [skpatch program](../docs/skpatch-program.md);
the host-patching half is the separate [skpatch-hosts](#skpatch-hosts) role.

**Prerequisites**: none to deploy; the planned `skflow` `f/skpatch/sbom`
flow is what actually feeds it SBOMs on a schedule.

**Minimal vault snippet**:

```yaml
skbom:
  DB_PASSWORD: "changeme"
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
```

**Deploy**: `deploy_skbom-<env>.yml`, standard invocation. Label the
target node first (`docker node update --label-add skbom=true <node>`):
the default placement constraint is the node label, not a bare worker
match, because apiserver needs a node sized for its JVM heap.

**Health check**: `curl -s https://skbom.<cluster>.<domain>/api/version`
(apiserver's `/health` is the container healthcheck; `/api/version` is a
second unauthenticated endpoint that doubles as a human-friendly probe).

**Gotchas**: `apiserver`'s `/data` (its own secret/keystore, encrypts any
integration credential it stores) is local state exactly like Postgres's
data directory, not stateless like a typical API container, so it shares
Postgres's `DATA_NODE` pin rather than the stateless placement the
frontend gets. OIDC login (Dependency-Track's own, not a forward-auth
proxy) is off by default and validated all-or-nothing: `OIDC_ENABLED:
true` needs both `OIDC_ISSUER` and `OIDC_CLIENT_ID`, or the deploy
refuses. See the [README](../v1/ansible/optional/skbom/README.md).

### skbook

BookStack wiki + MariaDB + a `mysqldump` backup sidecar.

**Prerequisites**: none.

**Minimal vault snippet**:

```yaml
skbook:
  MYSQL_ROOT_PASSWORD: "changeme"
  DB_DATABASE: "bookstack"
  DB_USERNAME: "bookstack"      # BookStack's actual .env key
  DB_PASSWORD: "changeme"
  APP_KEY: "base64:changeme"    # generate once, pin it
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  ENABLE_SSO: false              # true needs OIDC_CLIENT_ID/_SECRET/_ISSUER, no defaults
```

**Deploy**: `deploy_skbook-<env>.yml`, standard invocation.

**Health check**: container healthcheck `curl -sf http://localhost/`
(30s/5 retries); db healthcheck `mysqladmin ping`.

**Gotchas**: BookStack reads `/config/.env` as a literal dotenv file, and its
real keys are `DB_USERNAME`/`DB_PASSWORD`. An earlier internal pass used
`DB_USER`/`DB_PASS` and broke DB connectivity entirely (fixed; see
CHANGELOG). See its [README](../v1/ansible/optional/skbook/README.md) before
enabling SSO.

### skdash

Dashy service dashboard with generic Traefik-API discovery (auto-populates
sections from live routers) and a static fallback.

**Prerequisites**: none. Discovery degrades to the static `sections` list
if its Traefik API target is unreachable.

**Minimal vault snippet**:

```yaml
skdash:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  discovery:
    enabled: true
    traefik_api_url: "https://skfence.<cluster>.example.com"
    traefik_api_token: ""     # set "" explicitly if the API needs no auth
    exclude_patterns: ["^skdash"]
    group_map:
      - { pattern: "skfence|skfenceha|traefik", group: "Core Infrastructure" }
```

**Deploy**: `deploy_skdash-<env>.yml`, standard invocation.

**Health check**: container healthcheck (`node /app/services/healthcheck`).

**Gotchas**: no service README yet, but the design is fully documented in
[`v1/docs/skdash-discovery.md`](../v1/docs/skdash-discovery.md), including the
exact vault block to reproduce a fully-discovered dashboard.

### skdesk

Self-hosted RustDesk relay (hbbs ID/rendezvous server + hbbr relay).

**Prerequisites**: a specific node to pin it to (RustDesk's protocol needs
real host ports, so this runs on Swarm's built-in `host` network via a
placement constraint, not an overlay network).

**Minimal vault snippet**:

```yaml
skdesk:
  PLACEMENT_HOSTNAME: "<node-hostname>"   # REQUIRED, no default
  ENCRYPTED_ONLY: "1"
```

**Deploy**: `deploy_skdesk-<env>.yml`, standard invocation.

**Health check**: `docker service ps <stack>_hbbs`; no container healthcheck.

**Gotchas**: uniquely excluded from the framework's unique-subnet test (it
has no overlay network at all). Its compose image line now reads the
namespaced `skdesk.IMAGE_TAG`, fixed in v2.19.0 (a bare, unnamespaced var
was silently ignoring per-instance overrides before that).

### skdoor

The Cloudflare side of the door: a Cloudflare Tunnel (created by API, or a
pasted dashboard token), its ingress list and the estate's DNS records, with
a pinned `cloudflared` connector on its own overlay `cloud-door-<env>`
(`MODE: tunnel`); or DNS records only (`MODE: dns`). New and opt-in.

**Prerequisites**: a Cloudflare API token with Account / Cloudflare Tunnel /
Edit, Zone / DNS / Edit and Zone / Zone / Read on one account and zone (not
the ACME token skfence uses). An edge (skfence) wired to trust the door
subnet (role README "Wiring the edge").

**Minimal vault snippet**:

```yaml
skdoor:
  CLOUDFLARE_API_TOKEN: "<token>"
  HOSTS:
    - {name: app.example.com, visibility: public}
    - {name: notes.example.com, visibility: private}
  PRIVATE_ADDRESS_V4: "198.51.100.10"
```

Other keys (all optional): `MODE` (`tunnel`, the default, or `dns` for DNS
records only and no connector stack), `TUNNEL_SOURCE` (`api`, or `token` with a
pasted `TUNNEL_TOKEN`), `TUNNEL_NAME`, `ZONE`, `ACCOUNT_ID`, `ORIGIN_SERVICE`,
`PRIVATE_ADDRESS_V4`/`_V6` (target of `private` records, required when a private
host exists), `PUBLIC_ADDRESS_V4`/`_V6` and `DNS_PROXIED` (`dns` mode),
`ADOPT_DNS` (false), `CLOUDFLARED_IMAGE`, `REPLICAS` (1), `STATE`. Full table:
[README](../v1/ansible/optional/skdoor/README.md).

**Deploy**: `deploy_skdoor-<env>.yml`, standard invocation. Teardown:
`-e skdoor_state=absent` (deletes only what its record file says it
created). The overlay is `cloud-door-<env>` (`172.16.196.0/24` prod,
`172.16.197.0/24` staging, `172.16.198.0/24` dev). `sk-estate` writes the vault
and the skfence wiring for you on a starter estate.

**Health check**: `docker service ls --filter name=skdoor-<env>_cloudflared`
shows `1/1`; `cf_api.py status` (role README) shows the tunnel healthy and
the ingress and DNS matching.

**Gotchas**: the edge only sees the visitor's address once skfence trusts the
door subnet (`TRUSTED_PROXIES`, `EXTRA_NETWORKS`, `DROP_FORWARDED_HEADERS`; the
role README's "Wiring the edge"), and the ACME token skfence holds is a
different, DNS-only token: never give skfence this one. The ingress never lists
a `private` or `private-sso` host;
names are one label under the zone on the free plan; Cloudflare's free plan
caps request bodies at 100 MB and origin responses at 100 s; behind the
tunnel the leftmost `X-Forwarded-For` entries are visitor-controlled.

### skflow

[Windmill](https://github.com/windmill-labs/windmill) (AGPLv3): the
cluster's shared workflow engine. `server` (UI and API), `worker`
(`WORKER_REPLICAS`), optional `worker-native`, and its own Postgres with a
`pg_dumpall` sidecar, or an external `DATABASE_URL` instead. Tenants (a
document pipeline, an agent) run as their own stacks and use the API over
the `skflow-<env>` overlay or the public host; nothing tenant-specific goes
in this stack.

**Prerequisites**: skfence or skfenceha (Traefik). sksso with a forward-auth
proxy provider for the host if `SSO_MIDDLEWARE` is set.

**Minimal vault snippet**:

```yaml
skflow:
  DB_PASSWORD: "<openssl rand -hex 24>"
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
```

**Deploy**: `deploy_skflow-<env>.yml`, standard invocation. Then log in as
`admin@windmill.dev` / `changeme`, create your own superadmin and remove the
default account.

**Health check**: `curl -s https://skflow.<cluster>.<domain>/api/version`.

**Gotchas**: with `SSO_MIDDLEWARE` set, `SSO_EXEMPT_PREFIXES` (default
`/api/`) stays outside forward auth so webhooks and token clients keep
working. `DISABLE_NSJAIL` defaults to true: workspace script authors can
read what the worker can, so treat them as trusted. See the
[README](../v1/ansible/optional/skflow/README.md).

### skform

An idle OpenTofu (Terraform-compatible) CLI container, driven by `docker
exec`, not a web service.

**Prerequisites**: none, unless using skstor for remote state.

**Minimal vault snippet**:

```yaml
skform:
  STATE_BACKEND_TYPE: "local"   # or "s3" against skstor
  STATE_BACKEND_PATH: "/state"
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  APP_ENV: "prod"
  SKSTOR_ENABLED: false
```

**Deploy**: `deploy_skform-<env>.yml`, standard invocation.

**Health check**: `docker exec <container> tofu version`.

**Gotchas**: unlike most other services, its required-looking vars have no
explicit fail-closed guard (`fail:`/`assert:`). An incomplete vault renders
blank values into `skform.env` instead of stopping the deploy (see
Inconsistencies below). Every cloud-provider credential block is opt-in via
its own `PROVIDER_*_ENABLED` flag.

### skgallery

Immich photo/video management: server, ML worker, pgvector/vectorchord
Postgres, Redis, and a `postgres-backup` sidecar.

**Prerequisites**: none.

**Minimal vault snippet**:

```yaml
skgallery:
  DB_PASSWORD: "changeme"
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  OAUTH_ENABLED: false
  SMTP_ENABLED: false
```

**Deploy**: `deploy_skgallery-<env>.yml`, standard invocation.

**Health check**: container healthchecks on all four core services (server
`curl /api/server/ping`, ML `:3003/ping`, redis `redis-cli ping`, postgres
`pg_isready`).

**Gotchas**: the only service in the catalog whose playbook installs
`python3-pip` + the Docker SDK on the target host (needed to query service
info post-deploy). Restart windows are long (600s, up to 20 attempts) to
tolerate slow ML/DB cold starts.

### skgit

Forgejo (Git + CI) with opt-in Actions runners via Docker-in-Docker.

**Prerequisites**: a specific node if you want CI runners (DIND needs
node-local storage, not shared `/var/data`).

**Minimal vault snippet**:

```yaml
skgit:
  POSTGRES_PASSWORD: "changeme"
  SHARED_SECRET: "changeme"
  SECRET_KEY: "changeme"
  INTERNAL_TOKEN: "changeme"
  LFS_JWT_SECRET: "changeme"
  OAUTH2_JWT_SECRET: "changeme"
  ADMIN_EMAIL: "admin@example.com"
  ADMIN_PASSWORD: "changeme"
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  # DIND_NODE: "<node-hostname>"   # unset = runners skip startup (fail-safe)
```

**Deploy**: `deploy_skgit-<env>.yml`, standard invocation.

**Health check**: compose healthcheck `curl http://localhost:3000/`; for
runners, `docker exec skgit-<env>-dind docker info`.

**Gotchas**: `SKGIT_DIND_NODE` must be set to the one node that should run
DIND + runners; leaving it unset is a deliberate fail-safe skip, not a bug. A
`dind-cleanup` sidecar prunes every 2h to keep DIND's node-local root
filesystem from filling.

### skgraph

FalkorDB (Redis-protocol graph database). No web UI, no Traefik routing.

**Prerequisites**: none.

**Minimal vault snippet**:

```yaml
skgraph:
  FALKORDB_PASSWORD: "changeme"
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  APP_ENV: "prod"
```

**Deploy**: `deploy_skgraph-<env>.yml`, standard invocation.

**Health check**: `redis-cli -a <password> -p 16379 ping` from any node (it
is published via the Swarm ingress mesh, reachable at `<any-node-ip>:16379`).

**Gotchas**: bind-mounts at the image's real data directory,
`/var/lib/falkordb/data` (not `/data`). A documented trap in the template
itself. The only access control is the Redis password; firewall the
published port if it shouldn't be public.

### skgym

[openGym](https://github.com/DuarteSantos8/openGym) (AGPL-3.0): workout
plans, guided sessions, body weight and stats, passkey sign-in. Upstream
`api` (one replica, JSON files in `/data`) and `web` (nginx, app plus `/api`
proxy) images by digest, and a `backup` sidecar that writes a verified
tar.gz of the data dir for skbackup.

**Prerequisites**: skfence or skfenceha (Traefik). sksso (Authentik) with
a forward-auth proxy provider covering the host for the default
`AUTH_MODE: sso`; `AUTH_MODE: none` needs no sksso. openGym has no OIDC.

**Minimal vault snippet**:

```yaml
skgym:
  SESSION_SECRET: "<openssl rand -hex 32>"
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
```

**Deploy**: `deploy_skgym-<env>.yml`, standard invocation. Sign-up is open
on the first deploy (`SIGNUP: auto`): create your own profile (it becomes
the admin), then rerun the same deploy with no vault change, which makes
sign-up invite-only.

**Health check**: `curl -s https://skgym.<cluster>.<domain>/api/health`.

**Gotchas**: passkeys are bound to the exact host (`RP_ID`); changing the
host locks existing passkeys out (enable `PASSWORD_LOGIN` first). Never put
`/api/` behind forward auth. The `web` image carries exercise media licensed
to openGym only: reference the upstream image, never rebuild or republish
it. See the [README](../v1/ansible/optional/skgym/README.md).

### skhome

[HomeCenter](https://github.com/yatzin/home-center) (PolyForm Noncommercial): a self-hosted
home manager for properties, vehicles and equipment, warranties, receipts
with OCR, costs, maintenance reminders and optional family health records,
with an optional AI assistant. One upstream image by digest, service `app`
(one replica, SQLite under `/data`) and an optional `backup` sidecar that
runs HomeCenter's own backup engine (never a raw SQLite copy) and verifies
every run.

**Prerequisites**: skfence or skfenceha (Traefik). sksso (Authentik) with
a forward-auth proxy provider covering the host for the default
`AUTH_MODE: sso`; `AUTH_MODE: local` needs no sksso. HomeCenter has no
OIDC of its own.

**Minimal vault snippet**:

```yaml
skhome:
  AUTH_SECRET: "<openssl rand -base64 32>"
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
```

**Deploy**: `deploy_skhome-<env>.yml`, standard invocation. `ADMIN_NAME`/
`ADMIN_EMAIL`/`ADMIN_PASSWORD` seed the first account on an empty database
only; HomeCenter ignores them after that.

**Health check**: `curl -s https://skhome.<cluster>.<domain>/api/health`.

**Gotchas**: health records are sensitive data, which is why `AUTH_MODE`
defaults to `sso` here; restrict the Authentik application to the
instance's admin group rather than every Authentik user when health data
is in scope. The AI assistant has no vault knob (upstream: 100%
admin-configured in-app); pointing it at skgateway, if wanted, is a
post-deploy admin step. See the [README](../v1/ansible/optional/skhome/README.md).

### skhostfw

Host firewall in its own nftables table (`table inet skhostfw`), installed on every node:
new connections from outside are dropped unless a port is listed, the tailnet interface is
never trusted, and tailnet-range sources that arrive on any other interface are dropped
(the anti-spoof rule `private` app visibility relies on). Hooks `input` and `forward` ahead
of Docker's iptables chains, so it also closes published container ports (such as Traefik's
8082); never edits `DOCKER-USER` or Docker's tables, never flushes the ruleset. Not a swarm
stack, no container.

**Prerequisites**: none (installs `nftables`). `SSH_ALLOW_FROM: tailnet` needs Tailscale
running on the host.

**Minimal vault snippet** (direct shape; `skhostfw: {}` leaves only SSH open):

```yaml
skhostfw:
  PUBLIC_TCP_PORTS: [80, 443]
```

Keys: `PUBLIC_TCP_PORTS`, `SSH_PORT`, `SSH_ALLOW_FROM` (`any` or `tailnet`), `TAILNET_ENABLED`,
`TAILNET_INTERFACE`, `TAILNET_CIDRS`, `TAILNET_TCP_PORTS`, `TRUSTED_INTERFACES`,
`EXTRA_ALLOW`, `STATE`. Full reference, the Docker and UFW interaction and the multi-node
note: `v1/ansible/optional/skhostfw/README.md`.

**Playbook**: `deploy_skhostfw-prod.yml` (also `-dev`, `-staging`). Teardown: `STATE: absent`
(removes the table, the unit and `/etc/skhostfw/`, nothing else).

**Health check**: `nft list table inet skhostfw` shows the table and
`systemctl is-failed skhostfw` says `active`. A failed load at boot leaves no
table, which fails open, so check both after a reboot.

**Gotchas**: with `SSH_ALLOW_FROM: tailnet` nothing else accepts SSH, so keep a
console as the way back. The play refuses a remote run whose `ansible_port`
differs from `SSH_PORT`. UFW may stay installed; the play warns when it is active.

### skhub

Nextcloud file sync/collaboration: Nextcloud, MariaDB, Redis, ClamAV,
notify_push, whiteboard, imaginary, and a db-backup sidecar.

**Prerequisites**: skstor already deployed, only if using
`storage_backend: skstor`.

**Minimal vault snippet**:

```yaml
skhub:
  nextcloud_admin_user: "admin"
  nextcloud_admin_password: "changeme"
  mysql_root_password: "changeme"
  mysql_user: "nextcloud"
  mysql_password: "changeme"
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  storage_backend: "local"   # or "skstor" (see below) or "s3"
  enable_collabora: false
  enable_talk_hpb: false
```

**Deploy**: `deploy_skhub-<env>.yml`, standard invocation.

**Health check**: compose healthcheck `curl -sf http://localhost/status.php`.

**Gotchas**: `storage_backend: skstor` is a first-install-only shortcut.
Nextcloud only reads `OBJECTSTORE_S3_*` on first install, so switching it on
a running instance is **not supported**. See the
[README](../v1/ansible/optional/skhub/README.md) for the full storage-backend
matrix.

### skmail

Full SMTP/IMAP mail server: docker-mailserver + Rspamd + ClamAV + Fail2ban.

**Prerequisites**: skfence or skfenceha already deployed (skmail reads its
`acme.json` for TLS) and a node labeled `mail-vip` externally (e.g. by a
keepalived notify script) that the playbook only verifies, not sets.

**Minimal vault snippet**:

```yaml
skmail:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  # DMS_VERSION defaults to 16.0.1; set to pin a different docker-mailserver release
```

**Deploy**: `deploy_skmail-<env>.yml`, standard invocation.

**Health check**: compose healthcheck `ss -tlnp | grep ':25'`.

**Gotchas**: needs real host ports (25/587/465/143/993) and matching DNS
(MX/SPF/DKIM) records. It is not just a `docker stack deploy` away from
working mail. docker-mailserver upgrades are never automatic even though
`DMS_VERSION` has a default; bumping it on an existing instance can jump a
major version unexpectedly. See the
[README](../v1/ansible/optional/skmail/README.md).

### skmem-pg

Postgres 17 with pgvector, ParadeDB `pg_search` (BM25 full-text) and Apache
AGE (graph) extensions. The shared "skmemory" store.
An 18 image (`image/Dockerfile.pg18`) exists beside it; the swarm template
stays on 17, and a node moves by the dump and restore runbook in the
[README](../v1/ansible/optional/skmem-pg/README.md#upgrading-postgres-to-18).

**Prerequisites**: none.

**Minimal vault snippet** (note: flat, underscore-separated vars, since a dash
in `skmem-pg` cannot be a Jinja attribute name):

```yaml
skmem_pg_password: "changeme"
skmem_pg_default_agent: "default"
skmem_pg_graph: "agent_knowledge"
```

**Deploy**: `deploy_skmem-pg-<env>.yml`, standard invocation.

**Health check**: compose healthcheck `pg_isready -U postgres`; the init SQL
also creates `hybrid_search_docs`/`hybrid_search_memories` functions an
operator can call directly to confirm the extensions loaded.

**Gotchas**: init SQL runs only once on a fresh data volume (standard
Postgres semantics). Re-running the playbook against an existing data dir
does not pick up schema changes.

### skmesh

Netbird self-hosted WireGuard mesh VPN: management, signal, relay, dashboard,
Postgres, and optional bundled coturn, fronted by Traefik and authenticating
against sksso.

**Prerequisites**: an Authentik OIDC application named `skmesh` on this
cluster's sksso instance. **Prod-only**. No dev/staging playbook ships for
this service.

**Minimal vault snippet**:

```yaml
skmesh:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  NETBIRD_AUTH_CLIENT_ID: "<authentik-oidc-client-id>"
  NETBIRD_DATASTORE_ENC_KEY: "changeme"   # openssl rand -base64 32
  NETBIRD_RELAY_AUTH_SECRET: "changeme"   # openssl rand -base64 32
  POSTGRES_PASSWORD: "changeme"
  TURN_PASSWORD: "changeme"
  TURN_SECRET: "changeme"
  NETBIRD_RELAY_ENDPOINT: "rels://skmesh.example.com:443"
  SSO_HOST_IP: "<ip management container uses to reach sksso>"
  DEPLOY_COTURN: false
```

**Deploy**:

```bash
ansible-playbook -i envs/prod/inventory.ini \
  framework/v1/ansible/optional/skmesh/deploy_skmesh-prod.yml \
  -e target_manager_group=swarm_managers \
  --vault-password-file ~/.vault_pass_env/.<instance>_prod_vault_pass
```

**Health check**: dashboard reachable at its Traefik hostname; management
gRPC/API responds.

**Gotchas**: **prod-only**, unlike every other optional service. Add this
stack's hostname to `sksso.csrf_extra_origins` if sksso enforces CSRF-trusted
origins, or login redirects are rejected. See the
[README](../v1/ansible/optional/skmesh/README.md).

### skmon

Observability stack: VictoriaMetrics, a Grafana Alloy agent on every host, Loki, Grafana and
Alertmanager. Prometheus, Promtail, node-exporter, cAdvisor and Jaeger are gone.

**Prerequisites**: sksso (Authentik) for Grafana OIDC and forward auth, and the estate's own
`sk-alert` script pinned by sha256. It scrapes and logs the rest of the cluster through one Alloy agent per
host. The full vault table, install modes, sizing and the migration runbook are in the
[README](../v1/ansible/optional/skmon/README.md). `DATA_NODE` (a swarm node) and local-disk `DATA_PATH` are required; old `PROMETHEUS_*`,
`NODE_EXPORTER_*`, `CADVISOR_*`, `PROMTAIL_*` and `JAEGER_*` vault keys fail the deploy.

**Minimal vault snippet**:

```yaml
skmon:
  GRAFANA_ADMIN_USER: "admin"
  GRAFANA_ADMIN_PASSWORD: "changeme"
  GRAFANA_SECRET_KEY: "changeme"
  GRAFANA_ROOT_URL: "https://skmon.example.com"
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  DATA_NODE: "<swarm node hostname>"
  ESTATE: "<estate label>"
  GRAFANA_OIDC_CLIENT_ID: "<32+ characters>"
  GRAFANA_OIDC_CLIENT_SECRET: "<32+ characters>"
  AUTHENTIK_HOST: "sso.<cluster>.<domain>"
  HEALTHZ_ALLOW: ["<outside monitor IPv4>"]
  SKALERT_SCRIPT_SRC: "sk-alert"            # beside this vault file
  SKALERT_SCRIPT_SHA256: "<sha256 of that script>"
  ALERT_ROUTING: {TELEGRAM_CHAT_ID: "<chat id>"}
  ALERT_SECRETS: {TELEGRAM_BOT_TOKEN: "<token>"}
  ALERT_OUT_OF_DOMAIN_CHANNEL: "telegram"
```

**Deploy**: `deploy_skmon-<env>.yml`, standard invocation.

**Health check**: per-component endpoints (`/health` VictoriaMetrics, `/ready` Loki,
`/-/healthy` Alertmanager, `/api/health` Grafana).

**Gotchas**: Grafana signs in through Authentik OIDC (only `skadmin`, mapped to Grafana
Admin; the local admin and login form stay for break-glass). vmui and Alertmanager sit
behind the Authentik forward-auth middleware (`skmon.FORWARD_AUTH_MIDDLEWARE`, default
`authentik@file`). The vault needs `GRAFANA_OIDC_CLIENT_ID` and `GRAFANA_OIDC_CLIENT_SECRET`
(32+ characters each) and `AUTHENTIK_HOST`; `AUTHENTIK_PROVISION: false` skips creating
the Authentik objects. Extra scrape targets go in `skmon.EXTRA_SCRAPE_CONFIGS`, not a
bespoke scrape job. Blackbox probes default to every Traefik router host
found at deploy time; `skmon.PROBES` replaces that list.
`skmon.replicas: 0` parks the whole stack and every agent and keeps it parked across
redeploys; `DATA_PATH` stays on disk and the deploy script skips forced updates. `skmon.GRAFANA_PLUGINS` replaces the default plugin
list: current Grafana refuses the Angular ones in it
(`grafana-simple-json-datasource`, `grafana-piechart-panel`,
`grafana-worldmap-panel`), so drop them there.
On a slow shared
filesystem Grafana's first boot can outlast the 60s health start period;
raise `skmon.GRAFANA_HEALTH_START_PERIOD` (for example `5m`).

### sknet

Network flow visibility on [Akvorado](https://github.com/akvorado/akvorado)
(AGPL-3.0, used unchanged): `orchestrator`, `inlet`, `outlet` and `console`
plus single-node KRaft Kafka and ClickHouse, flattened from the upstream
compose into one Swarm stack. Every stateful service is pinned to `DATA_NODE`
with its data on local disk (`DATA_DIR`, never NFS); the inlet's NetFlow v9
(`2055`) and IPFIX (`4739`) UDP ports are published in host mode so the
exporter's source address survives, and an iptables allowlist
(`sknet-<env>-fw.service`) drops every source not in `FLOW_SOURCES`. The
console is routed through Traefik with an `sknet-<env>-allow` ipAllowList
(`ALLOW_CIDRS`) on every router plus Authentik forward auth. A pinned Caddy
`gate` is the only service on the shared `cloud-public-<env>` network: Traefik
adds a secret `X-Sknet-Gate` header (vault `GATE_SECRET`, required) and the gate
answers 403 without it, then proxies to the console (on the private
`sknet-<env>` network). With `LIVE_UPSTREAM` set, the gate also fronts an ntopng
running on a host under `sknet-live[-env].<cluster>.<domain>`; unset, the gate
has no live host block.

**Prerequisites**: a swarm node with AVX2 (ClickHouse 26.6+) and local disk
for `DATA_DIR`; flow exporters (the exporter host play, softflowd) on the
hosts and interfaces to watch.

**Live view host play** (`live.yml`, hosts `sknet_live_hosts`): ntopng
Community 7.0 as a pinned container (`NTOPNG_IMAGE`, a digest) under
`sknet-live.service` with host networking, capped by `sknet_live_memory_max`
(default `512M`, applied to the container and the unit). Hostvars:
`sknet_live_interfaces` (names, same rule as the exporters), `sknet_live_bind`
(IPv4 literal, `0.0.0.0` always refused, public refused unless
`sknet_live_allow_public_bind: true`) and `sknet_live_allow_sources`
(non-empty IPv4 or CIDR list). ntopng's own login is off (`-l 1`), so the
allowlist chain `SKNET-LIVE` (tcp 3000 on the bind address,
`sknet-live-fw.service`) and the SSO proxy are the access control. `sknet_state: absent` removes unit, container and
chain, keeps the image, and keeps the data dir unless
`sknet_live_purge_data: true`.

**Minimal vault snippet**:

```yaml
sknet:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  DATA_NODE: "<swarm node hostname>"
  GATE_SECRET: "<random, 32+ characters>"
  FLOW_SOURCES: ["192.0.2.10"]
  STATIC_EXPORTERS:
    gw-example:
      sknet_export_address: "192.0.2.10"
      sknet_interfaces:
        - { name: eth0, index: 101, class: lan }
```

`STATIC_EXPORTERS` is the fallback; run the deploy with
`-i <exporters ini>` (group `sknet_exporter_hosts`, hostvars
`sknet_export_address` and `sknet_interfaces`) to build the same metadata from
the inventory instead. With neither, the deploy fails rather than render a
collector that discards every flow.

**Deploy**: `deploy_sknet-<env>.yml`, standard invocation.

**Health check**: `docker service ls --filter name=sknet-<env>` (the
Akvorado images carry their own healthcheck, Kafka and ClickHouse have one in
the stack file), then open the console through its router: the home page
shows the last flow once an exporter is sending.

**Gotchas**: decide `FLOW_TTL_DAYS` before the first start, ClickHouse sizes
its partitions from the TTL when it creates the tables. The deploy refuses a
data disk where what `DATA_DIR` already uses plus what is free is below
`DISK_BUDGET_GB`, and ClickHouse stops writing below `MIN_FREE_GB` free.
`AUTH_MODE: allowlist` is refused with `CLOUDFLARED` (the gate needs real client addresses). softflowd reports one ifindex
as both input and output, so group by exporter and interface, and traffic
forwarded between two monitored interfaces counts twice.

### skorch

n8n workflow automation with an optional detached-PGP-signing sidecar.

**Prerequisites**: none; the gpg-signer sidecar needs pre-provisioned keys in
`GNUPGHOME` if enabled.

**Minimal vault snippet**:

```yaml
skorch:
  POSTGRES_USER: "n8n"
  POSTGRES_PASSWORD: "changeme"
  POSTGRES_DB: "n8n"
  REDIS_PASSWORD: "changeme"
  enable_gpg_signer: false
  # GPG_SIGNER_API_SECRET: "changeme"   # required only if enable_gpg_signer: true
```

**Deploy**: `deploy_skorch-<env>.yml`, standard invocation.

**Health check**: `docker service ls` (n8n itself has no compose-level
healthcheck; only Postgres does). The gpg-signer sidecar exposes
`GET /health`.

**Gotchas**: the gpg-signer's `/import-key` endpoint is gated behind
`GPG_SIGNER_ALLOW_KEY_IMPORT` (default off). Keys are meant to be
pre-provisioned, not imported over the API by default. See
`v1/ansible/optional/skorch/src/gpg-signer/README.md` for the sidecar's own
auth model.

### skpatch-hosts

[linux-update-dashboard](https://github.com/TheDuffman85/linux-update-dashboard)
(AGPL-3.0): a dashboard that checks, and if armed applies, Linux package
updates across a fleet over SSH. The highest-trust app in this catalog: it
is designed to hold a credential that can SSH into every node it is
pointed at. `ALLOW_ACTIONS` in the vault is metadata only; the real
enforcement is a separate playbook. This role is the host-patching half
of the wider [skpatch program](./skpatch-program.md), which also covers
container-image scanning and the Renovate/release pipeline that keeps
images current.

**Prerequisites**: run `provision_skpatch_hosts_nodes.yml` against the target
estate's nodes (creates the low-privilege account, installs one
estate-dedicated SSH key, writes the sudoers rule) before pointing the
deployed dashboard at any of them.

**Minimal vault snippet**:

```yaml
skpatch_hosts:
  LUDASH_ENCRYPTION_KEY: "<openssl rand -base64 32>"
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  AUTH_MODE: sso
  ALLOW_ACTIONS: false
  SSH_PUBLIC_KEY: "<estate-dedicated ed25519 public key>"
```

**Deploy**: `deploy_skpatch-hosts-<env>.yml`, standard invocation, plus
`provision_skpatch_hosts_nodes.yml -l <estate-group>` against the nodes it
should reach.

**Health check**: `curl -s https://skpatch-hosts.<cluster>.<domain>/`.

**Gotchas**: `ALLOW_ACTIONS: true` grants nothing by itself; a target
node only gets the upgrade/reboot sudoers lines when ITS OWN
`skpatch_hosts_allow_actions` (or, if that host sets nothing, the vault's
`ALLOW_ACTIONS`) is true. Set `skpatch_hosts_allow_actions: false` in the
group_vars of every hypervisor and NAS, permanently, regardless of the
instance-wide knob. One SSH keypair per estate, never a reused admin key;
never let one estate's instance hold another estate's keys. See the
[README](../v1/ansible/optional/skpatch-hosts/README.md) and
[SOP](../v1/ansible/optional/skpatch-hosts/SOP.md) for the full detail, and
[the skpatch program](./skpatch-program.md) for how this fits the image
side of the same effort.

### skpdf

Stirling-PDF: merge, split, OCR, convert, sign.

**Prerequisites**: sksso (see Sign-in below).

**Minimal vault snippet**:

```yaml
skpdf:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  SECURITY_ENABLELOGIN: false
  # SECURITY_INITIAL_PASSWORD: "changeme"   # required only if SECURITY_ENABLELOGIN: true
  # AUTO_KEY: "<uuidgen output>"            # optional; must be a UUID
```

**Deploy**: `deploy_skpdf-<env>.yml`, standard invocation.

**Sign-in (SSO by default)**: skpdf has no login of its own, so its router
appends `skpdf.SSO_MIDDLEWARE` (default `authentik@file`, the sksso forward
auth that skfence/skfenceha define) to the end of the chain, whatever
`TRAEFIK_MIDDLEWARES` resolves to, and never twice when the chain already
names it. **sksso must be deployed** (the middleware must exist), or Traefik
drops the router and the app is unreachable. `SSO_MIDDLEWARE: none` (or
`false`) keeps a deliberately public instance open; empty or unset keeps the
default. Stirling's own login
(`SECURITY_ENABLELOGIN`) or OAuth2 sits behind it, not instead of it; set
`SSO_MIDDLEWARE: none` only if Stirling's own login is the gate you want.

**Health check**: no container-level healthcheck ships. Verify via
`curl -f https://skpdf.<cluster>.<domain>/` or `docker service ls`.

**Gotchas**: `LARGE_FILE_UPLOAD` (default true) drives an upload-buffering
Traefik middleware that must be attached to the router for
`MAX_UPLOAD_SIZE`/`MAX_RESPONSE_SIZE` to actually take effect (a prior gap
here was fixed; see the template's own dated comment).

The Stirling-PDF image runs `chmod -R 755 /configs` (= `extraConfigs/`) on
every start, so nothing secret goes in `settings.yml`: the initial admin
password, the OAuth2 client secret and `AUTO_KEY` reach the container through
`skpdf.env` (0600) as `SECURITY_INITIALLOGIN_PASSWORD`,
`SECURITY_OAUTH2_CLIENTSECRET` and `AUTOMATICALLYGENERATED_KEY`.
`/var/data/skpdf-<env>` is 0750 root:root because Stirling's own state in
`/configs` (H2 user DB, a generated key) has no env override. Leave `AUTO_KEY`
unset or set a UUID: Stirling replaces any other value with a random key.

### skpeek

SearXNG self-hosted metasearch engine, backed by Valkey.

**Prerequisites**: sksso (see Sign-in below), and **skseek** depends on this being deployed
first if you plan to run both.

**Minimal vault snippet**:

```yaml
skpeek:
  SECRET_KEY: "changeme"   # REQUIRED, no default (fails closed)
```

**Deploy**: `deploy_skpeek-<env>.yml`, standard invocation.

**Sign-in (SSO by default)**: skpeek has no login of its own, so its router
appends `skpeek.SSO_MIDDLEWARE` (default `authentik@file`, the sksso forward
auth that skfence/skfenceha define) to the end of the chain, whatever
`TRAEFIK_MIDDLEWARES` resolves to, and never twice when the chain already
names it. **sksso must be deployed** (the middleware must exist), or Traefik
drops the router and the app is unreachable. `SSO_MIDDLEWARE: none` (or
`false`) keeps a deliberately public instance open; empty or unset keeps the
default. skseek reaches skpeek over
the `skpeek-<env>` overlay, not through Traefik, so SSO here does not affect
skseek's search backend.

**Health check**: compose healthcheck `wget --spider http://localhost:8080/`.

**Gotchas**: if you plan to also deploy skseek, do not let skseek's playbook
allocate a fresh overlay subnet for the `skpeek-<env>` network. It must
match this service's own `deploy_skpeek-<env>.yml` allocation exactly.

### skport

Portainer CE, a web UI for the Swarm cluster itself.

**Prerequisites**: none beyond the swarm. skport reaches the Swarm API through
a socket-proxy service in its own stack (private internal network, never a
direct `docker.sock` mount in Portainer), so it does not depend on which edge
stack is deployed.

**Minimal vault snippet**:

```yaml
skport:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
```

**Deploy**: `deploy_skport-<env>.yml`, standard invocation.

**Health check**: `docker service logs <stack>_portainer`;
`curl -I https://skport.<cluster>.<domain>`.

**Gotchas**: bakes no admin password by design. Portainer's own first-run
setup wizard is interactive and times out after 5 minutes, so complete it
promptly after first deploy. `target_manager_group` has no default in this
playbook; it must always be passed explicitly.

### skpods

Solid pod hosting: every user gets a WebID and pod storage, served over
Solid-OIDC with DPoP. One engine setting (`ENGINE`); today `nextcloud`, a
standalone Nextcloud whose only added app is Solid. See the role
[README](../v1/ansible/optional/skpods/README.md) and
[SOP](../v1/ansible/optional/skpods/SOP.md).

**Prerequisites**: an engine image the cluster can pull (official Nextcloud
plus the Solid app, built by the instance and pinned by digest).

**Minimal vault snippet**:

```yaml
skpods:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  NEXTCLOUD_IMAGE: "registry.example.com/skpods/skpods-nextcloud:35.0.3-solid-<sha>@sha256:<digest>"
  ADMIN_PASSWORD: "<16+ characters>"
  DB_PASSWORD: "<16+ characters>"
```

**Deploy**: `deploy_skpods-<env>.yml`, standard invocation. Seed or reset
test users: `--tags seed [-e skpods_reset=true]`.

**Health check**: the play prints the issuer from
`https://pods[-env].<cluster>.<domain>/.well-known/openid-configuration`.

**Gotchas**: the hostname is permanent once pods exist (each pod's root ACL
stores the absolute WebID). The router carries only the role's own headers
middleware: no CORS, error pages or forward auth, which would break Solid
clients. A dev stack on a cluster whose Traefik only joins
`cloud-public-prod` sets `INGRESS_NETWORK`.

### skpulse

Uptime Kuma status monitoring.

**Prerequisites**: none (an Authentik app for `AUTH_MODE: sso`, the
default; see the role README "Authentik setup").

**Minimal vault snippet**:

```yaml
skpulse:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
```

**Sign-in (v2.26.11+)**: `AUTH_MODE: sso` (default) puts Authentik forward
auth on the dashboard/login/`/socket.io/` router only; push monitors
(`/api/push/`), public status pages (`/status`, `/api/status-page/`) and
badges (`/api/badge/`) always render on a separate router that never
carries SSO. `AUTH_MODE: local` is Kuma's own login only. See the role
README "Sign-in, SSO and the first admin" for the full knob list
(`SSO_MIDDLEWARE`, `BYPASS_TRAEFIK_MIDDLEWARES`, `METRICS_BYPASS_SSO`,
`METRICS_TRAEFIK_MIDDLEWARES`).

**Deploy**: `deploy_skpulse-<env>.yml`, standard invocation.

**Health check**: `docker service ls --filter name=skpulse-<env>_skpulse`
shows `1/1`.

**Gotchas**: admin credentials are set via Uptime Kuma's own first-run web
UI, not vault. A separate `discover-traefik-frontends.sh` helper (not run by
the playbook) can auto-register every Traefik-fronted service as a monitor
via the Uptime Kuma API, given an `UPTIME_KUMA_API_TOKEN`.

### skreg

Docker Registry v2, a private image registry.

**Prerequisites**: none.

**Minimal vault snippet** (flat var name, not namespaced like most services):

```yaml
vault_skreg_registry_http_secret: "changeme"   # REQUIRED, no default
```

**Deploy**: `deploy_skreg-<env>.yml`, standard invocation.

**Health check**: `curl http://<manager-ip>:5000/v2/`.

**Gotchas**: not fronted by Traefik at all. No TLS, no auth beyond the
registry's own token secret, on a raw published port. Every deploy
deliberately destroys and recreates the registry service (`docker service
rm` then redeploy). Expect a brief visible gap in `docker service ls`
during a redeploy.

### skseek

Perplexica: an AI-powered search UI that answers from live search results.

**Prerequisites**: **skpeek must already be deployed in the same
environment**, since skseek reads SearXNG's API and its own overlay subnet
must match skpeek's exactly, not a fresh allocation.

**Minimal vault snippet**:

```yaml
# No framework-required vars; enable at least one model provider or every
# search-with-AI feature is effectively disabled:
skseek:
  MODELS:
    OPENAI_API_KEY: "changeme"   # or GROQ_API_KEY / ANTHROPIC_API_KEY / etc.
```

**Deploy**: `deploy_skseek-<env>.yml`, standard invocation.

**Sign-in (SSO by default)**: skseek has no login of its own, so its router
appends `skseek.SSO_MIDDLEWARE` (default `authentik@file`, the sksso forward
auth that skfence/skfenceha define) to the end of the chain, whatever
`TRAEFIK_MIDDLEWARES` resolves to, and never twice when the chain already
names it. **sksso must be deployed** (the middleware must exist), or Traefik
drops the router and the app is unreachable. `SSO_MIDDLEWARE: none` (or
`false`) keeps a deliberately public instance open; empty or unset keeps the
default. This matters more here than
anywhere: Perplexica's `GET /api/config` returns the configured model
provider API keys to any caller. `/api` and the websocket hang off the same
`Host` router, so they are gated too; the browser UI sends the Authentik
session cookie on its same-origin calls.

**Health check**: container healthcheck `curl -sf http://localhost:3000/`.

**Gotchas**: the skpeek dependency is enforced only by a comment in the
playbook, not a deploy-time check. If skpeek isn't up yet, skseek's
`SEARXNG_API_URL` never resolves and it silently has no search backend.

### sksso

Authentik: OIDC identity provider and forward-auth, server/worker/postgres/redis.

**Prerequisites**: none. Self-contained.

**Minimal vault snippet**:

```yaml
sksso:
  postgres_user: "authentik"
  postgres_password: "changeme"
  authentik_secret_key: "changeme"
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  csrf_extra_origins: []   # add any extra hostname Authentik is reached through
```

**Deploy**: `deploy_sksso-<env>.yml`, standard invocation.

**Health check**: `curl -sf https://sso.<cluster>.<domain>/-/health/live/`.

**Single node and the starter kit**: on a one-node Swarm set
`placement_use_worker_constraint: false` (there are no workers). `sk-estate` also sets
`CLOUDFLARED: true` (the host is `sso.<domain>`) and passes `AUTHENTIK_BOOTSTRAP_*` through
`extra_env` so the first admin exists, then adds that user to `skadmin`, the only group the
forward-auth catch-all admits (an `sso` app is reachable only by its members).

**Gotchas**: never add the forward-auth middleware to a route that an app's
own native OIDC callback needs. Authentik's own guidance, called out
explicitly in this [README](../v1/ansible/optional/sksso/README.md). Add any
other service's hostname here (e.g. skmesh's) via `csrf_extra_origins` before
that service tries to log in through this instance.

### skstor

Garage, S3-compatible object storage, single node. The framework's answer
after MinIO's upstream died (see
[`docs/decisions/skstor-backend.md`](../docs/decisions/skstor-backend.md)).

**Prerequisites**: none. Consumed by skhub (`storage_backend: skstor`),
skform (remote OpenTofu state) and skbackup (a common destination).

**Minimal vault snippet**:

```yaml
skstor:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  rpc_secret: "changeme"   # openssl rand -hex 32; node-to-node RPC auth, NOT an S3 credential
```

**Deploy**: `deploy_skstor-<env>.yml`, standard invocation (the service's own
README does not show a deploy command; use the framework's standard pattern
above).

**Health check**: container healthcheck runs `garage status`; the deploy
script itself polls for `1/1` replicas and fails if Garage doesn't come up.

**Gotchas**: the one-time single-node cluster layout (`garage layout
assign`/`apply`) **is** automated on first deploy, but bucket and key
creation (`garage key create`, `garage bucket create`, `garage bucket
allow`) is **not**. Each consumer needs a one-time manual bootstrap step per
environment (see the [README](../v1/ansible/optional/skstor/README.md) for
the exact commands). `REPLICATION_FACTOR` defaults to `1`: zero redundancy.

### sksync

Syncthing, continuous file synchronization.

**Prerequisites**: none.

**Minimal vault snippet**:

```yaml
sksync:
  SYNCWALLET: "changeme"
  ENCRYPTION_TOKEN: "changeme"
  UUID: "changeme"
  TZ: "UTC"
```

**Deploy**: `deploy_sksync-<env>.yml`, standard invocation.

**Health check**: `curl -I https://sksync.<cluster>.<domain>`; confirm peers
can reach `:22000` tcp+udp.

**Gotchas**: firewall rules for the selected manager are re-applied on every
deploy but not removed from a previously-selected manager after a failover.
Stale open ports can accumulate over time on nodes that used to hold this
service.

### skvector

Qdrant, a vector database for embeddings/similarity search.

**Prerequisites**: none.

**Minimal vault snippet**:

```yaml
skvector:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
  # QDRANT_API_KEY: "changeme"   # unset = no authentication at all
  # QDRANT_READ_ONLY_API_KEY: "changeme-read-only"   # optional second, read-only key
  # UI_HOST_ENABLED: false        # true: SSO web UI host skvector-ui[-env].<cluster>.<domain>
  # UI_KEY_MODE: read_only        # key Traefik injects on the UI host: read_only or full
```

**Deploy**: `deploy_skvector-<env>.yml`, standard invocation.

**Health check**: `curl https://skvector.<cluster>.<domain>/healthz`.

**Gotchas**: with `QDRANT_API_KEY` unset, the instance runs with **no
authentication**. Set it unless the overlay network is the only thing
reaching it. gRPC is on a separate router/port (`:6334`) from the HTTP API
(`:6333`). The optional web UI host (`UI_HOST_ENABLED`) puts the Qdrant
dashboard behind Authentik forward auth with the key injected by Traefik; see
the role README "Web UI behind SSO" before turning it on.

### skwrit

The worker of the skwrit matter engine: one digest-pinned service that
skflow calls over a shared overlay, plus an optional Nextcloud MCP service.
The image is built per site. Secrets and the state volume are external and
referenced by name; the play never handles a secret value.

**Prerequisites**: skflow (the `skflow-<env>` overlay), skhub (Nextcloud), the
Swarm secrets and the state volume (see the README).

**Minimal vault snippet**:

```yaml
skwrit:
  SKWRIT_IMAGE: "registry.example.test/skwrit-worker:1.0.0@sha256:<digest>"
  NEXTCLOUD_URL: "https://files.example.test"
```

**Deploy**: `deploy_skwrit-<env>.yml`, standard invocation.

**Health check**: `/health` on the worker (port 8080, overlay only).

**Gotchas**: `STACK_NAME` and `WORKER_SERVICE` set the Swarm DNS name flows
call; change them only together with the flows. See the
[README](../v1/ansible/optional/skwrit/README.md).

### skwhoami

`traefik/whoami`: a trivial HTTP echo service for verifying Traefik + TLS +
service discovery on a fresh cluster.

**Prerequisites**: none.

**Minimal vault snippet**:

```yaml
skwhoami:
  CLUSTERNAME: "<cluster>"
  DOMAIN: "example.com"
```

**Deploy**: `deploy_skwhoami-<env>.yml`, standard invocation.

**Health check**: `curl -s https://skwhoami01.<cluster>.<domain>` (and
`02`/`03`). Each should echo its own hostname and request headers.

**Gotchas**: deploys three independent instances (`skwhoami01/02/03`) on
unconstrained placement, useful for proving load distribution across nodes,
not just that one router works.

### skapp

Bring your own app: one app per run from an `apps/<name>.yml` file, as a Swarm service
(`kind: container`) or a route to a process on the host (`kind: host`), behind skfence with
the visibility you pick (`public`, `sso`, `private`, `private-sso`). Optional role; no
effect on a stack that does not use it. Full guide:
[v1/ansible/optional/skapp/README.md](../v1/ansible/optional/skapp/README.md).

**Prerequisites**: skfence (its dynamic config must define the middlewares the app names);
sksso for `sso`; a private network (a tailnet) for `private`. skapp does not create DNS
records or tunnel routes: that is skdoor's job, or yours.

**Visibility**: `public` (anyone, `default@file`), `sso` (the login gate, the default),
`private` (tailnet clients only, by the router rule and `private-allowlist@file`) and
`private-sso` (both). With `TAILNET_ONLY: true`, `sso` becomes `private-sso` and `public`
is refused.

**Minimal vault snippet** (all keys optional; secrets only for apps that declare them):

```yaml
skapp:
  CLOUDFLARED: false
  apps:
    notes:
      secrets: {DB_PASSWORD: "<value>"}
```

**Deploy**: `deploy_skapp-<env>.yml -e skapp_app=<name> -e skapp_apps_dir=<instance>/apps`
(`-e skapp_state=absent` removes the stack or route and keeps the data).

**Health check**: `python3 v1/ansible/optional/skapp/app_schema.py apps/<name>.yml` answers
`"ok": true`; `docker service ls --filter name=skapp-<name>-<env>` shows `1/1`; then open
`https://<label>.<domain>`.

**Gotchas**: images must be pinned (never `latest`); no value is ever set in the service
environment unless `secret_env: true` (secrets are Swarm secrets plus a `<VAR>_FILE`
variable); a `host` app should listen on the `docker_gwbridge` gateway address, not
`0.0.0.0` (loopback only is unreachable from the edge). Apps are reached only through the
edge: `ports` is refused. Names are one label under `DOMAIN` with `CLOUDFLARED: true`, which
a starter estate sets. The edge's Content Security Policy applies to every app; one that
loads third-party scripts needs `skfence.SECURITY_HEADERS`. Teardown keeps the data under
`/var/data/skapp-<env>/<name>/`.

### skbackup

Host-level backups for the storage host that serves the swarm's data. Not a
swarm stack: the playbook targets a storage-host inventory group and installs
a small engine, one config file, restic credentials, sanoid.conf and systemd
timers there. Tiers (each toggled in the vault): 1 sanoid snapshots of the
data dataset plus a pre-deploy snapshot helper, 2 per-app copy from a frozen
snapshot into a second pool, 3 DB dump hooks and freshness gates, 4 restic to
S3/B2, 5 a monthly restore test, 6 staleness alerts. Every customer-visible
name comes from `skbackup.branding` (white-label).

**Prerequisites**: the storage host in an inventory group (`storage_hosts` by
default, `-e skbackup_hosts=<group>` otherwise) with the swarm's `domain` and
`cluster_name` host vars; ZFS (the data must live on a ZFS dataset);
the copy pool created by hand if tier 2 is on; a restic repository target if
tier 4 is on.

**Minimal vault snippet**:

```yaml
skbackup:
  data_dataset: tank/data         # the ZFS dataset the swarm's NFS data lives on
  copy:
    enabled: true
    target: backup/copies         # a pool on ANOTHER disk
    apps:
      - {name: app-one, dump: database-dump, newest: [{dir: database-dump, keep: 2}]}
      - {name: app-two, excludes: [/cache/], retention: {daily: 14}}
  offsite:
    enabled: true
    repository: "s3:https://s3.<region>.backblazeb2.com/<bucket>"
    password: "<restic repository password: keep an offline copy>"
    env: {B2_ACCOUNT_ID: "<key id>", B2_ACCOUNT_KEY: "<key>"}
    sets: [{name: kept-apps, kind: apps}, {name: photos, kind: paths, paths: [app-three/originals]}]
  restore_test: {enabled: true, app: app-one, sample_set: photos}
```

**Deploy**: `deploy_skbackup-<env>.yml` against the storage host group.

**Health check**: `<short_name> status` and `<short_name> check` on the
storage host (exit 0 = every tier fresh); `<short_name> restic restore-test`
for the offsite chain.

**Gotchas**: the first copy and the first offsite seed read everything once:
run them at night, capped (the copy defaults to 10000 KiB/s: 40000 slowed NFS
writes to 45 s on a USB SSD pool). Snapshots pin deleted data, so decide on legacy
data before retention starts. The deploy refuses the retired Duplicati vault
keys. See the [README](../v1/ansible/optional/skbackup/README.md) (it is the
backup pattern doc: tiers, B2 setup, app selection, restores, white-labelling).

---

### sktailnet

Tailscale on the host (`v1/ansible/optional/sktailnet`): the vendor's apt
package, version pinned and held, joined to a tailnet by auth key or by a login
URL a human opens. A host-level every-node role: no container, no swarm stack,
no Traefik router. It gives the machine a tailnet address and writes
`/var/lib/sktailnet/facts.json` for the other starter roles (private apps, the
host firewall, `sk-estate`). Supported: Ubuntu 24.04 and Debian 13, x86_64 and
aarch64. New and opt-in: nothing an existing estate renders changes.

**Prerequisites**: an auth key from Tailscale or from a self-hosted headscale
(`url` mode needs none). The play needs `become` on the node and outbound HTTPS
to the vendor repository.

**Minimal vault snippet** (`sktailnet-<env>_vault.yml`):

```yaml
sktailnet:
  AUTH_KEY: "<auth key>"
  # LOGIN_SERVER: "https://headscale.example.com"   # self-hosted control server
```

Other keys (all optional): `VERSION` (`1.104.7`, installed as
`tailscale=<VERSION>` and held), `APT_REPO`, `APT_KEY_FINGERPRINT` (the vendor key is checked against it on every run), `LOGIN_MODE` (`authkey` or `url`),
`HOSTNAME`, `ACCEPT_DNS` (false), `ACCEPT_ROUTES` (false), `ADVERTISE_TAGS`,
`SSH` (false), `STATE` (`present` or `absent`). Full table in
the [README](../v1/ansible/optional/sktailnet/README.md).

**Deploy**: `deploy_sktailnet-<env>.yml` (runs on `swarm_managers:swarm_workers`;
narrow with `-e sktailnet_hosts=<group or host>`).

**Health check**: `tailscale status`, and `cat /var/lib/sktailnet/facts.json`
(`backend_state` is `Running` and `ipv4` is set).

**Gotchas**: the auth key goes to the node as a root-only file handed to
`tailscale up` as `--auth-key=file:<path>` and removed after the login, never on
a command line. In `url` mode the play fails on purpose with the single line
`SKTAILNET_NEEDS_LOGIN url=<url>`: open the URL, then run the play again. A
logged-in node is changed with `tailscale set`, never a fresh `up`; moving to
another login server, or changing `ADVERTISE_TAGS`, needs a one-run `-e sktailnet_relogin=true` (never a vault key: it logs the node out first). `private` trusts the whole tailnet
(including shared-in devices), so restrict who may reach the host's 80 and 443
with tailnet access rules. This role does not edit the edge or the host
firewall: private enforcement lives in `skfence`, `skapp` and `skhostfw`. Teardown:
`STATE: absent`.

---

## Vault variable naming convention

**Going forward**: a new service namespaces every vault var as the dotted
`<svc>.<KEY>` (e.g. `skpeek.REDIS_VERSION`), the pattern the large majority
of the 30 services above already use. A network override is the one
exception: use the flat, per-env `<svc>_<env>_networks`
(`skpeek_prod_networks`), not a single `<svc>.networks` shared across all
three envs - see the legacy exceptions below for why a shared var is a
footgun.

Nothing existing is renamed by this note: instances already depend on the
vars as they're spelled today, and a silent rename would break every one of
them on their next deploy. This is guidance for new services and new vars
on existing services only.

**Legacy exceptions** (existing vars, kept as-is):

- **Flat instead of dotted**: skreg's `vault_skreg_registry_http_secret` /
  `vault_skreg_registry_http_addr`; skpeek's `redis_image`, `skpeek_image`,
  `uwsgi_workers`, `uwsgi_threads`, `enable_limiter`; skpulse's
  `skpulse_image`; skseek's `skseek_image`; skha's `skha_priority` /
  `skha_state`.
- **Flat by necessity, not choice**: skmem-pg's `skmem_pg_*` vars (a Jinja
  attribute name can't contain a hyphen, so `skmem-pg.KEY` isn't
  representable - `skmem_pg.KEY` is the closest dotted equivalent and is
  what its network override actually uses, inconsistently with its own
  other flat `skmem_pg_*` vars).
- **Network override uses a single `<svc>.networks` for all three envs**
  instead of the flat per-env form: skbackup, skboard, skbook, skdash,
  skform, skgallery, skgit, skhub, skmem-pg, skmon, skstor. skgraph and
  skvector are split - dotted `<svc>.networks` in prod, flat
  `<svc>_dev_networks` / `<svc>_staging_networks` in dev/staging - which
  means copying one env's vault snippet to another silently gets the wrong
  (framework-default) subnet instead of the one you meant to override.

## Inconsistencies found while researching this catalog

These are documentation/config drift found while reading every service's
README, playbooks and templates. Nothing below was changed as part of this
catalog; flagging for a follow-up cleanup pass.

**Fail-open vs. fail-closed `CLUSTERNAME`/`DOMAIN`.** *Fixed for the
placeholder-fallback services in the v1 consistency pass*: skboard, skdesk,
skorch, skpeek, skport, skpulse, skseek, sksync and skwhoami now fail closed
the same way skfence/skfenceha/sksec always did (`<svc>.KEY | default(cluster_name)`,
no literal placeholder), guarded by `test_hostname_fails_closed.py`. Still
open: skdash and skgallery reference their own `CLUSTERNAME`/`DOMAIN`
directly (fail closed) but, unlike most services, do not fall back to the
inventory-level `cluster_name`/`domain` the way skfence/skfenceha/skform/
skdesk/skboard/skbook do - not a fail-open bug, just a missing convenience,
left as-is.

**Vault variable naming convention breaks in three places.** *Not renamed
(instances depend on the existing spelling); documented going forward in
"Vault variable naming convention" above, which also lists these as legacy
exceptions.* Nearly every
service namespaces vault vars as `<svc>.<KEY>`. skreg instead uses a flat
`vault_skreg_registry_http_secret`. skmem-pg uses flat `skmem_pg_*` vars
(unavoidable. `skmem-pg`'s hyphen can't be a Jinja attribute name), but its
own network-override line reads the dotted `skmem_pg.networks`, which will
never match its own flat vault convention. That particular override is
effectively dead. skpeek's and skorch's image/tuning vars (`skpeek_image`,
`redis_image`, `uwsgi_workers`) are flat rather than namespaced like every
comparable knob elsewhere.

**Network-override variable naming is inconsistent across services.** *Not
renamed; see "Vault variable naming convention" above for the going-forward
standard (flat, per-env).* skhub/skmon use a single dotted `<svc>.networks` var across all three envs.
skgraph uses `skgraph.networks` in prod but flat `skgraph_dev_networks`/
`skgraph_staging_networks` in dev/staging. skorch and skpeek use flat
`<svc>_<env>_networks` in all three envs. An operator copying one service's
vault pattern to another will silently get the wrong (default) subnet.

**Deploy-command style diverges from `v1/README.md`'s own documented
pattern.** *Fixed in the v1 consistency pass*: skport's and skwhoami's
READMEs now use the framework convention (`envs/<env>/inventory.ini` +
`target_manager_group`), and skstor's README has a deploy-command example.
This catalog already used the framework's convention consistently for all
30 services above.

**`target_manager_group` has no default in three playbooks**
(skport, skpulse, skwhoami). It must always be passed explicitly with
`-e target_manager_group=...`, unlike the majority which default to
`swarm_managers`.

**Image pinning strategy is inconsistent.** *Fixed in the v1 consistency
pass*: `test_no_latest_images.py` now also rejects variant-only tags
(`redis:alpine`) and major-only tags (`registry:2`, `postgres:16`) unless
digest-pinned, and every image it now catches is pinned - to the exact
version matching a production instance's running digest where it runs that
image, otherwise to the current stable release. sksync's image is now an
instance-overridable var (`sksync.SYNCTHING_VERSION`) like every other
service.

**skform breaks the framework's fail-closed convention.** Every other
service with genuinely required vars guards them with an explicit
`fail:`/`assert:` task or a no-default Jinja reference. skform's
required-looking vars (`TOFU_VERSION`, `STATE_BACKEND_TYPE`,
`STATE_BACKEND_PATH`, `CLUSTERNAME`, `DOMAIN`, `APP_ENV`) have neither.
An incomplete vault renders blank/undefined values into `skform.env` rather
than stopping the deploy before it starts.

**skfence's rate-limiting default is misdescribed.** *Fixed in the v1
consistency pass*: the CHANGELOG entry now says skfence has no such toggle
at all (rate limiting is unconditional there), rather than implying it
defaults off.

**skgallery's telemetry default contradicts its own inline comment.**
*Fixed in the v1 consistency pass*: per upstream Immich,
`IMMICH_TELEMETRY_INCLUDE` only selects which categories Immich's own local
metrics endpoint exposes (gated by `IMMICH_METRICS`, off by default) - it is
not phone-home telemetry, so there was no privacy default to fix. The
comment now describes what the var actually does; the default (`'all'`,
upstream's own default) is unchanged.

**A nonexistent README is cited by name.** *Fixed in the v1 consistency
pass*: `v1/ansible/core/skfence/README.md` now exists (short, mirrors this
catalog's skfence section).

**skbackup's CHANGELOG entry mislabels its own tier.** *Fixed in the v1
consistency pass*: the entry now reads "v1 optional". This catalog already
listed it correctly.

**skgit's admin-bootstrap task is mislabeled.** Its task name/comment says
"(DEV/STAGING ONLY)" but the identical task (gated only by
`skgit.admin_enabled | default(false)`) is present verbatim in
`deploy_skgit-prod.yml` too. A documentation mismatch, not a behavior bug,
since the flag still defaults it off everywhere.

**skvector's dev/staging playbooks lag prod slightly.** They use
differently-named network-override facts (`skvector_dev_networks`/
`skvector_staging_networks` vs. prod's `skvector.networks`) and are missing
a `- config` tag prod's compose-template task carries. A residue of an
earlier pass that brought dev/staging only partway to prod parity.

**The top-level `README.md` is stale relative to this catalog.** *Fixed in
the v1 consistency pass*: it now points at v1/'s README and this catalog
instead of calling v1 private and frozen, and links the framework/instance
submodule model.

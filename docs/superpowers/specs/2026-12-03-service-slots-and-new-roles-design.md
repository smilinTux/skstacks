# Service slot records, six new roles, skgraph retirement, skhaus rename

Status: approved by the operator 2026-12-03 ("do all steps").

## Why

A review of a well-known self-hoster's 2026 app list against SKStacks found a few
real gaps (a password manager, an open source media server, music streaming, a
browser jump host, web analytics, invoicing) and one naming clash. The operator
also wants every service slot to carry a written comparison of its closest
competitors and why we picked what we did, with screenshots where they help, so
operators and other self-hosters can see the reasoning.

## Goals

1. A `docs/decisions/` record for every slot (template in
   `docs/decisions/TEMPLATE.md`, index in `docs/decisions/README.md`), 2 to 5
   contenders each, sourced, with screenshots where they add something.
2. Six new v1 optional roles, each with its decision record in the same PR:

   | Service | Pick | Subnets prod / staging / dev | Local test port |
   |---|---|---|---|
   | skpass | Vaultwarden | 172.16.72/73/74.0/24 | 127.0.0.1:18101 |
   | skcinema | Jellyfin (added beside skstream's Plex, not replacing it) | 172.16.75/76/77.0/24 | 127.0.0.1:18102 |
   | sktunes | Navidrome | 172.16.84/85/86.0/24 | 127.0.0.1:18103 |
   | skjump | Apache Guacamole | 172.16.87/88/89.0/24 | 127.0.0.1:18104 |
   | skstats | Umami (picked over Matomo, Plausible CE, GoatCounter) | 172.16.93/94/95.0/24 | 127.0.0.1:18105 |
   | skinvoice | Invoice Ninja v5 | 172.16.109/110/111.0/24 | 127.0.0.1:18106 |

3. A Metabase (`skinsight`) decision record only. Likely consumers are service
   businesses' numbers; no role until one of them needs it.
4. Retire `skgraph` (FalkorDB). skvector (Qdrant) stays: a private project still
   uses it, but it is no longer the vector store for agent memory; its README and
   record say so.
5. Rename the v2 Home Assistant pack from `skhome` to `skhaus`. v1 `skhome` is
   HomeCenter and is live; the v2 pack and design spec reused the name.

## Non-goals and anti-goals

- No production deploys from this work. Roles ship in the framework; instances
  pin a release and deploy on their own schedule.
- skstream (Plex) is not replaced or changed.
- No v1 Home Assistant role yet (USB radios, mDNS and host networking fit Swarm
  badly); only the v2 rename and a refreshed spec.
- No screenshot of any production instance, ever: the repo is public. Pick
  screenshots come from a local test instance with sample data; contender
  screenshots come from public demos (captioned with URL and date) or are left
  out.
- No estate names, hostnames, private IPs or people in anything committed.

## Constraints (from AGENTS.md and the role checklist)

- Branch from fresh `origin/main`, one PR per piece, merge queue, never `--admin`.
- No em or en dashes anywhere.
- Every image pinned by tag or digest; new roles follow the dev/staging/prod
  playbook triad, a portal tile (`shared/tasks/authentik_portal_tile.yml`), a
  README hub plus `SOP.md` (reference: `optional/skpatch-hosts`), backups for
  stateful data, tests (happy path, edge, failure), render gate, a CHANGELOG bullet
  with `**Instance action**` in the topmost section, a catalog row in
  `docs/v1-service-catalog.md`, and a regenerated `v1/ansible/shared/networks`.
- Commit as soon as a fast check passes, before long suites.

## Per-role design notes

- **skpass (Vaultwarden)**: must stay reachable without forward auth for the
  Bitwarden mobile, desktop and browser clients; signups off by default, admin
  page token as an argon2 hash, nightly backup (SQLite `.backup` or Postgres
  dump, plus attachments and keys). Native OIDC SSO if the pinned release has it,
  verified against upstream, as an opt-in.
- **skcinema (Jellyfin)**: media path is an instance setting; it can read the same
  library as skstream or skfetch's dataset read-only. Software transcoding by
  default (Swarm services cannot pass GPU devices cleanly); placement knob for a
  node with local cache. OIDC via the SSO plugin is documented as optional; native
  clients use Jellyfin accounts.
- **sktunes (Navidrome)**: music folder from skfetch's Lidarr dataset or any path.
  The Subsonic API (`/rest/`) must bypass forward auth for phone apps; the web UI
  can sit behind Authentik with Navidrome's reverse-proxy user header.
- **skjump (Guacamole)**: guacd + web app + Postgres; OIDC through the
  `guacamole-auth-sso-openid` extension against Authentik; session recording
  optional. Complements skrac (agent-based MeshCentral): skjump is agentless.
- **skstats (Umami)**: Umami + Postgres. The tracker script and collect endpoint
  stay public; the dashboard is behind the SSO middleware when the instance wants
  it.
- **skinvoice (Invoice Ninja)**: the client portal and payment pages stay public.
  The decision record states the Elastic License 2.0 terms and the white-label
  fee plainly.

## Approaches considered

- **One big PR** for everything: rejected; unreviewable and one failing role
  blocks the rest.
- **Records only, roles later**: rejected; the operator asked for the roles now.
- **Chosen**: one docs PR (template, index, backfilled records, Metabase record),
  one housekeeping PR (skgraph, skvector note), one v2 rename PR, and one PR per
  new role carrying its own record. Shared files (CHANGELOG, catalog, networks
  registry) are rebased in merge order.

## Left to the builder

Exact pinned versions and digests, env var names, the backup mechanism per app,
which contender demos exist for screenshots, and test cases, all verified against
upstream at build time.

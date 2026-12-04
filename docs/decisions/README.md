# Service slot decisions

Every SKStacks service fills a **slot**: a job a self-hosted estate needs done
(single sign-on, photos, a mesh VPN, invoicing). For each slot this directory
keeps one record of the projects we compared, the one we picked, the runner-up,
and what would make us switch. It exists for two readers:

- **Operators of an SKStacks instance**, who want to know why a role ships the
  app it does before they deploy it or propose a swap.
- **Anyone self-hosting**, who wants a short, sourced comparison of the 2 to 5
  closest options for a job, with screenshots, without reading ten blog posts.

Write a new record from [TEMPLATE.md](./TEMPLATE.md). A new role should land
with its record in the same PR. A record is reviewed again when its pick has a
license change, an abandoned upstream, or a consumer needs something only the
runner-up has.

Statuses: **built** (a role ships it), **chosen, role pending** (picked, role in
progress), **evaluated, not built** (compared so the work is ready when a need
appears), **retired** (the role was removed; the record says why).

## Identity, access and the edge

| Slot | Service | Pick | Runner-up | Status | Record |
|---|---|---|---|---|---|
| Reverse proxy and TLS edge | skfence, skfenceha | Traefik | Caddy | built | [skfence](./skfence.md) |
| Floating virtual IP | skha | keepalived | | built | [skha](./skha.md) |
| Intrusion prevention | sksec, sksec-web | CrowdSec | | built | [sksec](./sksec.md) |
| Single sign-on | sksso | Authentik | | built | [sksso](./sksso.md) |
| Mesh VPN | skmesh | NetBird | | built | [skmesh](./skmesh.md) |
| Remote device management | skrac | MeshCentral | | built | [skrac](./skrac.md) |
| Remote desktop relay | skdesk | RustDesk server | | built | [skdesk](./skdesk.md) |
| Browser jump host (SSH, RDP, VNC) | skjump | Apache Guacamole | | chosen, role pending | [skjump](./skjump.md) |
| Password manager | skpass | Vaultwarden | | chosen, role pending | [skpass](./skpass.md) |

## Security operations

| Slot | Service | Pick | Runner-up | Status | Record |
|---|---|---|---|---|---|
| CVE detection (hosts) | skaegis | Wazuh | | built | [skaegis](./skaegis.md) |
| SBOM and image CVE tracking | skbom | OWASP Dependency-Track | | built | [skbom](./skbom.md) |
| Host patch dashboard | skpatch-hosts | linux-update-dashboard | | built | [skpatch-hosts](./skpatch-hosts.md) |

## Collaboration and content

| Slot | Service | Pick | Runner-up | Status | Record |
|---|---|---|---|---|---|
| Files, calendar, chat, office | skhub | Nextcloud | | built | [skhub](./skhub.md) |
| Wiki and documentation | skbook | BookStack | | built | [skbook](./skbook.md) |
| Task board | skboard | Vikunja | | built | [skboard](./skboard.md) |
| PDF toolkit | skpdf | Stirling-PDF | | built | [skpdf](./skpdf.md) |
| Photos and video | skgallery | Immich | | built | [skgallery](./skgallery.md) |
| Personal data pods | skpods | Nextcloud Solid engine | | built | [skpods](./skpods.md) |
| Mail server | skmail | docker-mailserver | | built | [skmail](./skmail.md) |
| Start page | skdash | Dashy | | built | [skdash](./skdash.md) |
| Agent-published pages | skpages | in-house | | built | [skpages](./skpages.md) |
| Web analytics | skstats | Umami | | chosen, role pending | [skstats](./skstats.md) |

## Media and home

| Slot | Service | Pick | Runner-up | Status | Record |
|---|---|---|---|---|---|
| Media server (Real-Debrid library) | skstream | Plex + DUMB | | built | [skstream](./skstream.md) |
| Media server (open source) | skcinema | Jellyfin | | chosen, role pending | [skcinema](./skcinema.md) |
| Music streaming (Subsonic) | sktunes | Navidrome | | chosen, role pending | [sktunes](./sktunes.md) |
| Media acquisition | skfetch | Sonarr, Radarr, Lidarr, Prowlarr | | built | [skfetch](./skfetch.md) |
| Household manager | skhome | HomeCenter | | built | [skhome](./skhome.md) |
| Home automation (v2 pack) | skhaus | Home Assistant | | v2 design | [skhaus](./skhaus.md) |
| Fitness tracker | skgym | openGym | | built | [skgym](./skgym.md) |

## Business

| Slot | Service | Pick | Runner-up | Status | Record |
|---|---|---|---|---|---|
| Invoicing and client billing | skinvoice | Invoice Ninja | | chosen, role pending | [skinvoice](./skinvoice.md) |
| Business intelligence dashboards | skinsight | Metabase | | evaluated, not built | [skinsight](./skinsight.md) |
| Subscription payments gateway | skpayment | in-house (Stripe) | | built | [skpayment](./skpayment.md) |

## Developer and operations tooling

| Slot | Service | Pick | Runner-up | Status | Record |
|---|---|---|---|---|---|
| Git forge and CI | skgit | Forgejo | | built | [skgit](./skgit.md) |
| Container registry | skreg | Distribution (Registry v2) | | built | [skreg](./skreg.md) |
| Swarm web UI | skport | Portainer CE | | built | [skport](./skport.md) |
| Infrastructure as code | skform | OpenTofu | | built | [skform](./skform.md) |
| Workflow automation (low code) | skorch | n8n | | built | [skorch](./skorch.md) |
| Workflow engine (code first) | skflow | Windmill | | built | [skflow](./skflow.md) |

## Observability

| Slot | Service | Pick | Runner-up | Status | Record |
|---|---|---|---|---|---|
| Metrics, logs, alerts | skmon | VictoriaMetrics, Loki, Grafana | | built | [skmon](./skmon.md) |
| Uptime and status pages | skpulse | Uptime Kuma | | built | [skpulse](./skpulse.md) |
| Host health checks | skhealth | in-house | | built | [skhealth](./skhealth.md) |
| Network flow visibility | sknet | Akvorado | | built | [sknet](./sknet.md) |

## Data, search and AI

| Slot | Service | Pick | Runner-up | Status | Record |
|---|---|---|---|---|---|
| Object storage (S3) | skstor | Garage | SeaweedFS | built | [skstor](./skstor.md), [backend decision](./skstor-backend.md) |
| Vector database | skvector | Qdrant | | built | [skvector](./skvector.md) |
| Postgres with vector, BM25 and graph | skmem-pg | Postgres 17 + pgvector, pg_search, AGE | | built | [skmem-pg](./skmem-pg.md) |
| Graph database | skgraph | FalkorDB | | retired | [skgraph](./skgraph.md) |
| AI chat and answer engine | skai | Open WebUI | | built | [skai](./skai.md) |
| Text embeddings | skembed | in-house (CPU embedding server) | | built | [skembed](./skembed.md) |
| Metasearch | skpeek | SearXNG | | built | [skpeek](./skpeek.md) |
| AI search | skseek | Perplexica | | built | [skseek](./skseek.md) |
| Corpus search tool server | skcorpus | in-house | | built | [skcorpus](./skcorpus.md) |
| Matter engine worker | skwrit | in-house | | built | [skwrit](./skwrit.md) |

## Backup and sync

| Slot | Service | Pick | Runner-up | Status | Record |
|---|---|---|---|---|---|
| Host backups (snapshots, offsite) | skbackup | sanoid + restic | | built | [skbackup](./skbackup.md) |
| Continuous file sync | sksync | Syncthing | | built | [sksync](./sksync.md) |

## Watch list from the 2026-12-03 review

Upstream changes the records found that an operator should act on or keep an eye on.
Each one is detailed, with sources, in the record named.

- **License changes**: HomeCenter moved from MIT to PolyForm Noncommercial
  ([skhome](./skhome.md)); FalkorDB is now dual SSPL or AGPL ([skgraph](./skgraph.md));
  Wazuh's engine is moving to AGPL in 5.0 ([skaegis](./skaegis.md)); Weaviate went
  open core ([skvector](./skvector.md)); Stirling-PDF caps its free plan
  ([skpdf](./skpdf.md)); Open WebUI's license restricts rebranding above 50 users
  ([skai](./skai.md)).
- **End of support**: Dependency-Track 4.x security support ends 2026-12-09; 5.x
  is a new architecture ([skbom](./skbom.md)).
- **Pins far behind upstream**: authentik's framework default 2024.4.2 against an
  upstream that supports only 2026.8 and later ([sksso](./sksso.md)); CrowdSec
  v1.6.11 predates the 1.7.8 security fixes ([sksec](./sksec.md)).
- **Renamed or dormant upstreams**: Perplexica is now Vane ([skseek](./skseek.md));
  Readarr is archived ([skfetch](./skfetch.md)); the community Jellyfin SSO plugin
  is archived ([skcinema](./skcinema.md)).

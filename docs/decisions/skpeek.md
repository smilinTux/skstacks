# skpeek: private metasearch for people and for AI search

| | |
|---|---|
| **Status** | `built` |
| **Pick** | SearXNG `2026.9.16-461f174b0` (pinned by digest) (AGPL-3.0-or-later) |
| **Runner-up** | 4get |
| **Role** | [`v1/ansible/optional/skpeek`](../../v1/ansible/optional/skpeek/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

A self-hosted metasearch engine: it queries many public search engines on
the user's behalf, strips tracking, and returns one merged result page. People
use it as their browser's search engine. Machines use its JSON API: the AI
answer engines [skseek](./skseek.md) and [skai](./skai.md) search the web
through it. It replaces sending every query straight to one commercial
engine.

## What we required

- **A JSON API** for the AI consumers, not just a web page.
- **Many engines, maintained**: scrapers break when engines change, so an
  active upstream is the main criterion.
- **SSO**: no login of its own is fine; the role puts Authentik forward auth
  in front (an open instance invites abuse and gets the egress IP blocked).
- **Swarm fit and footprint**: stateless app plus a small cache.
- **License**: OSI open source.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| SearXNG | AGPL-3.0 | 1 container plus Valkey for the limiter and cache | none; forward auth | 200+ engines, JSON API, the backend Open WebUI and Perplexica (now Vane) expect, commits daily | Rolling releases only (no versioned tags beyond date builds); engines break and need image updates; results depend on what upstream engines allow | **Pick** |
| 4get | AGPL-3.0-only | PHP app, 1 container | none | Fast, proxy-per-scraper, its own scrapers for DuckDuckGo, Google, Brave, Yandex and more, active | Far fewer engines; no JSON API that AI tools already speak; hosted on a personal Gitea, small bus factor | Runner-up |
| LibreY | AGPL-3.0 | PHP app | none | Lightweight fork of LibreX | No releases, last commit 2026-06-10; few engines | Rejected: low activity |
| LibreX | AGPL-3.0 | PHP app | none | | Last commit 2023-06-24: abandoned | Rejected: abandoned |
| Whoogle | MIT | 1 container | none | Was the simplest Google-only proxy | Archived; final release v1.2.4 on 2026-04-15 after Google required JavaScript for search | Rejected: dead upstream |

## Why the pick

1. **API the consumers already speak.** Open WebUI and Perplexica (Vane)
   ship a SearXNG connector; nothing else on this list is a drop-in.
2. **Upstream health.** SearXNG is the one active, broadly maintained
   metasearch project; scrapers are fixed upstream within days.
3. **Breadth.** Many engines and categories (general, news, science, IT,
   files) means one dead engine degrades results instead of breaking them.
4. **Footprint.** Stateless; the only state is the rendered `settings.yml`.

Weaknesses we accept: we pin a dated build by digest, so a broken engine
stays broken until the pin moves; and an instance with heavy use from one
egress IP will hit engine rate limits and CAPTCHAs no matter which project
runs it.

## When we would switch

To **4get** if SearXNG's upstream stalls or its scrapers fall behind, and the
AI consumers gain a 4get or generic connector. Revisit the whole slot if a
consumer needs a paid search API (Brave, Kagi) instead of scraping; Open
WebUI already supports those directly and would skip this role.

Our pinned build is dated 2026-09-16; upstream builds daily (`2026.12.3`
on the review date), so the pin should move.

## Screenshots

![SearXNG result page for a sample query](./img/skpeek/results.webp)

Our local test instance, `searxng/searxng` at the role's pinned digest
(build `2026.9.16-461f174b0`), default settings, sample query, captured
2026-12-03.

![SearXNG preferences, engine list](./img/skpeek/engines.webp)

Engine preferences of the same local test instance, captured 2026-12-03.

## Sources

- SearXNG repo and license: https://github.com/searxng/searxng
- SearXNG image tags (rolling date builds): https://hub.docker.com/r/searxng/searxng/tags
- 4get (AGPLv3-only, last commit 2026-12-01): https://git.lolcat.ca/lolcat/4get
- LibreY: https://github.com/Ahwxorg/LibreY
- LibreX: https://github.com/hnhx/librex
- Whoogle, archived, final release notice: https://github.com/benbusby/whoogle-search
- Open WebUI web search engines (SearXNG among them): https://docs.openwebui.com/features/chat-conversations/web-search/providers/searxng/
- Vane (formerly Perplexica), uses SearXNG: https://github.com/ItzCrazyKns/Vane

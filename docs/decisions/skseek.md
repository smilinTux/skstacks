# skseek: AI search with cited answers

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Perplexica `1.12.1` (MIT), in our rebuilt runtime image; upstream is now named Vane |
| **Runner-up** | Open WebUI web search (already in [skai](./skai.md)) |
| **Role** | [`v1/ansible/optional/skseek`](../../v1/ansible/optional/skseek/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

A Perplexity-style search page: ask a question, it searches the web through
[skpeek](./skpeek.md) (SearXNG), reads the results and writes an answer with
numbered citations. People use it instead of a search engine when they want
an answer rather than links. It replaces Perplexity and similar paid AI
search.

## What we required

- **SearXNG as the search backend**, so queries stay on our metasearch.
- **Any model provider**: OpenAI-compatible endpoints and local runtimes.
- **Search-first UI** with sources shown, not a general chat app.
- **SSO**: forward auth is acceptable (no accounts needed).
- **License**: OSI open source.
- **Upstream health**: a maintained project.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Perplexica (now Vane) | MIT | 1 container | none; forward auth | Search-first UI with focus modes and citations, SearXNG built in, many providers | Renamed to Vane on 2026-03-09 with a new image; the old `perplexica` image was last built 2026-02-13, which is why we rebuild our own; a single main maintainer | **Pick** |
| Open WebUI web search | Open WebUI License | already deployed as skai | OIDC | Same SearXNG backend, cited answers inside the chat UI we already run, no extra service | A chat app, not a search page; heavier per query when RAG on fetched pages is on | Runner-up |
| Morphic | Apache-2.0 | app plus Postgres; Redis optional | built-in accounts or Supabase Auth | Generative UI, SearXNG, Tavily, Brave or Exa backends, active (v1.11.0, 2026-11-28) | Built around the Vercel AI SDK; more moving parts | Considered |
| Farfalle | Apache-2.0 | frontend plus backend | none | Clean Perplexity clone | No commits since 2024-09-27 | Rejected: inactive |

## Why the pick

1. **The right shape.** A search page that answers with citations, separate
   from the chat app, is what people asked for.
2. **SearXNG native.** It talks to skpeek directly.
3. **Footprint.** One container with a data directory.
4. **License.** MIT.

Weaknesses we accept, plainly: the upstream we pin is the pre-rename
Perplexica `1.12.1`. Upstream renamed the project to Vane, released `v1.12.2`
on 2026-04-10 and publishes new images only as `itzcrazykns1337/vane`. Our
runtime image is rebuilt from the pinned source to clear CVEs, so it does not
age with the abandoned old image, but it also does not get upstream changes
until the role moves to Vane.

## When we would switch

Move the role to **Vane** (same project, new name and image) as the next
upgrade. Drop the slot in favour of **Open WebUI web search** if few people
use the separate search page, since skai already answers with citations
through the same SearXNG. Consider **Morphic** if Vane's maintenance stalls.

## Sources

- Vane (formerly Perplexica), repo, license and rename: https://github.com/ItzCrazyKns/Vane
- Vane releases (v1.12.2, 2026-04-10): https://github.com/ItzCrazyKns/Vane/releases
- Image tags, old and new name: https://hub.docker.com/r/itzcrazykns1337/perplexica/tags and https://hub.docker.com/r/itzcrazykns1337/vane/tags
- Open WebUI SearXNG provider: https://docs.openwebui.com/features/chat-conversations/web-search/providers/searxng/
- Morphic: https://github.com/miurla/morphic and https://github.com/miurla/morphic/releases
- Farfalle: https://github.com/rashadphz/farfalle

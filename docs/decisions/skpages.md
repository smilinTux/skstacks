# skpages: HTML pages that agents publish, private by default

| | |
|---|---|
| **Status** | `built` |
| **Pick** | In-house: Caddy `2.11.9` (Apache-2.0) over a read-only Nextcloud group folder, Traefik and Authentik in front, plus the `sk-pages` publish CLI |
| **Runner-up** | git-pages on the estate's own Forgejo (skgit) |
| **Role** | [`v1/ansible/optional/skpages`](../../v1/ansible/optional/skpages/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

Agents produce HTML: reports, charts, dashboards, small static sites. A person
needs a link to open, not a file path or a chat attachment. This slot gives
each page a URL on the estate's own domain, behind single sign-on unless the
agent deliberately publishes it under a public-by-link token path. It
replaces pasting HTML into a third-party host, emailing attachments, or
committing every report to a git repo just to get Pages hosting.

## What we required

- **Publish without git**: one command (WebDAV upload) and the page is live;
  no commit, build or CI run per report.
- **Private by default**: SSO in front of everything, with an explicit
  public-by-link area for pages meant to be shared.
- **Isolation**: agent-written HTML with scripts must not run on an origin
  that holds other apps' cookies, and must not send data out.
- **No third party** sees the content (reports often hold internal data).
- **Footprint**: tiny; no database; backups come from the storage it reads.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| In-house (Caddy + group folder + `sk-pages`) | Apache-2.0 (Caddy); role and CLI are ours | 1 Caddy container, no DB | Authentik forward auth on everything except `/p/<token>/` | WebDAV publish, private by default, own origin with a CSP that blocks `connect-src` and `form-action` elsewhere, files already backed up with Nextcloud | We maintain the CLI and the Caddyfile; no versioning beyond Nextcloud file versions; no build pipeline for generated sites | **Pick** |
| Plain static server (Caddy or nginx alone) | Apache-2.0 / BSD-2-Clause | 1 container | Whatever is put in front | Simplest possible | Leaves publishing, private and public areas, CSP and the docroot to each operator; the pick is this plus those pieces | Considered: the pick is built on it |
| git-pages with Forgejo (Codeberg's pages server) | 0BSD | 1 Go server beside skgit | Forge permissions, not Authentik forward auth | Git history per site, an official Forgejo Actions action, and a git-pages webhook type in the upcoming Forgejo 18.0 | One repo or branch per site and a commit per publish; private sites are not its focus; we pin Forgejo 17, so the webhook path is not available yet | Runner-up |
| GitHub Pages | Proprietary service | Hosted | Private sites only on GitHub Enterprise Cloud | Free, familiar, CI built in | Content leaves the estate; private access needs an Enterprise plan; git-based publish | Rejected: third party, and private pages are paywalled |
| Cloudflare Pages (now steered to Workers static assets) | Proprietary service | Hosted | Cloudflare Access in front for private pages | Global CDN, generous free tier | Content leaves the estate; Cloudflare recommends Workers static assets for new projects | Rejected: third party |

## Why the pick

1. **Publishing is a file upload.** Agents already hold Nextcloud
   credentials; `sk-pages publish report.html` writes into a group folder and
   the page is served at once. No git round trip per report.
2. **Private by default**: every path except `/p/<token>/` goes through
   Authentik, and `/p/` itself is never listable.
3. **Isolation**: pages live on their own `pages.` origin, so a page cannot
   read Nextcloud's cookies or call its API, and the CSP stops a page sending
   data to anywhere but its own origin and common CDNs.
4. **Nothing leaves the estate**, and nothing new to back up: the docroot is
   Nextcloud storage, mounted read-only.

Weaknesses we accept: the CLI and Caddyfile are ours to maintain (small, but
no upstream community), there is no per-page history beyond Nextcloud's file
versions, and the role depends on skhub for the docroot unless an instance
points `DOCROOT` at a plain `/var/data` directory.

## When we would switch

- To **git-pages on skgit** once the estate runs a Forgejo with the git-pages
  webhook and a use case wants git history and review on published sites
  (documentation sites, not one-off agent reports).
- To a hosted service only for public marketing sites where CDN reach
  matters more than keeping content in the estate.

## Sources

- Caddy: https://github.com/caddyserver/caddy (Apache-2.0)
- sk-pages CLI: https://github.com/smilinTux/skpages
- git-pages and Forgejo: https://codeberg.org/git-pages/git-pages (0BSD), https://docs.codeberg.org/codeberg-pages/,
  https://forgejo.org/docs/next/user/repository/git-pages-webhook/
- GitHub Pages private sites:
  https://docs.github.com/en/enterprise-cloud@latest/pages/getting-started-with-github-pages/about-privately-published-github-pages-sites
- Cloudflare Pages to Workers:
  https://developers.cloudflare.com/workers/static-assets/migrate-from-pages/,
  https://blog.cloudflare.com/pages-and-workers-are-converging-into-one-experience/

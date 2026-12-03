# Service slot records and six new roles: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give every SKStacks service slot a sourced competitor comparison with screenshots, ship six new v1 roles (skpass, skcinema, sktunes, skjump, skstats, skinvoice), retire skgraph and rename the v2 Home Assistant pack to skhaus.

**Architecture:** Records are Markdown files under `docs/decisions/` following `TEMPLATE.md`, images under `docs/decisions/img/<service>/`. Each new role copies the shape of `v1/ansible/optional/skgym` (simple stateful app) or `skpatch-hosts` (README plus SOP), pins images by digest, and lands with its own record. Each task is its own branch, worktree and PR against `main`.

**Tech Stack:** Ansible, Docker Swarm compose templates (Jinja2), Traefik v3 labels, Authentik portal tile task, pytest (`v1/tests`), render gate (`v1/tests/render`), Playwright with system Chromium for screenshots.

**Spec:** `docs/superpowers/specs/2026-12-03-service-slots-and-new-roles-design.md`

## Global Constraints

- Public repo: no estate names, hostnames, domains, private IPs, people or home paths. Placeholders `example.com`, `site-a`, `192.0.2.x`.
- No em dash (U+2014) or en dash (U+2013) in any file, commit or PR body.
- Branch from fresh `origin/main` with `wt switch -c <branch> -b origin/main --no-cd` run in `~/work/smilintux-org/skstacks`; never touch that main checkout's working tree (it has someone else's uncommitted edits).
- Commit and push as soon as a fast check passes, before the full suite. Never end with uncommitted work.
- Every image pinned by tag plus digest; no `:latest`.
- Subnets (prod/staging/dev): skpass 172.16.72/73/74, skcinema 75/76/77, sktunes 84/85/86, skjump 87/88/89, skstats 93/94/95, skinvoice 109/110/111 (all `.0/24`). Regenerate `v1/ansible/shared/networks` with `python v1/scripts/networks_registry.py`.
- Local test ports: skpass 18101, skcinema 18102, sktunes 18103, skjump 18104, skstats 18105, skinvoice 18106, bound to `127.0.0.1` only. Contender spin-ups use 18200 to 18299 (task N uses 182N0 to 182N9).
- Screenshots: `$SHOT URL OUT.webp [--wait MS] [--full]` where `SHOT="/tmp/claude-1000/-home-cbrd21-work-smilinTux-SKStacks/de41c3d1-cb73-4f66-8885-3fd6966a4302/scratchpad/shotvenv/bin/python -I /tmp/claude-1000/-home-cbrd21-work-smilinTux-SKStacks/de41c3d1-cb73-4f66-8885-3fd6966a4302/scratchpad/shot.py"`. For flows that need a login, write a Playwright script using `executable_path="/usr/bin/chromium"` with the same venv, then shrink with `magick in.png -resize '1280x>' -strip -quality 80 out.webp`. Each image at most 250 KB, at most 4 per record. Never screenshot a production instance.
- Clean up: `docker compose down -v` every local stack, remove temp dirs, leave no containers running.
- `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` on commits; PR bodies end with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`.
- Every behavior change: a bullet in the topmost CHANGELOG section (`## Unreleased (v2.26.39)` today) with `**Instance action**: ...`.
- Facts in records (license, latest version, last release date, SSO support) verified on the web on the day, with links in Sources.

## Review Focus

- Mobile and desktop clients behind forward auth: Bitwarden apps (skpass), Subsonic apps (sktunes), Jellyfin apps (skcinema), Umami tracker (skstats), Invoice Ninja client portal (skinvoice) must keep working with SSO on. Each role has a render test asserting the API router does not carry the SSO middleware.
- First install with an empty vault: each role fails closed with a clear message when a required secret is missing (`test_no_default_secrets.py` style), never deploys with a default password.
- Redeploy keeps data: bind mounts under `/var/data/<svc>-<env>/` and DB dumps, never named volumes that a `--prune` can orphan.
- skgraph removal on an instance that still sets `skcorpus.CONNECT_NETWORKS` or `FALKORDB_HOST`: skcorpus still renders and deploys; graph is simply absent.
- Instances that pinned the v2 `skhome` pack name: the rename keeps an alias or the CHANGELOG says exactly what to change.

---

### Task 1: Backfill slot records (three parallel batches) and the skinsight record

**Branch per batch:** `docs/slot-records-a`, `-b`, `-c` (merged into `docs/service-slot-decisions` by the orchestrator).

**Files:** Create `docs/decisions/<service>.md` and `docs/decisions/img/<service>/*.webp` for the batch's services. Batch A: skfence, skha, sksec (covers sksec-web), sksso, skmesh, skrac, skdesk, skaegis, skbom, skpatch-hosts, skhub, skbook, skboard, skpdf. Batch B: skgallery, skpods, skmail, skdash, skpages, skstream, skfetch, skhome, skgym, skpayment, skgit, skreg, skport, skform, skinsight. Batch C: skorch, skflow, skmon, skpulse, skhealth, sknet, skstor (also strip the dashes from `skstor-backend.md`), skvector, skmem-pg, skgraph (status retired), skai, skembed, skpeek, skseek, skcorpus, skwrit, skbackup, sksync.

- [ ] Read the role README and pinned version for each service in the batch.
- [ ] Research 2 to 5 contenders per slot; in-house services compare against the off-the-shelf projects they replace and say why we built.
- [ ] Capture screenshots where useful (public demos, or a quick local run of the pick).
- [ ] Write the record from `TEMPLATE.md`; run `grep -nP '[\x{2013}\x{2014}]' docs/decisions` (expect nothing) and `python -m pytest -q v1/tests/test_readme_references_exist.py`.
- [ ] Commit and push the batch branch.

### Task 2: Retire skgraph, mark skvector status

**Branch:** `chore/retire-skgraph`.

**Files:** Delete `v1/ansible/optional/skgraph/`, `v1/tests/render/vars/skgraph.*`; modify `v1/tests/test_skgraph_skvector_local_data.py` (keep the skvector half), skcorpus defaults (`CONNECT_NETWORKS` no longer adds `skgraph-<env>`, `FALKORDB_HOST` default empty, README says bring your own FalkorDB), `docs/v1-service-catalog.md` (drop row and section, count), `v1/ansible/shared/networks` (regenerate), skvector README (status: maintained for existing consumers, not the agent memory store), CHANGELOG.

- [ ] Test first: in the skcorpus render test, assert the rendered compose has no `skgraph-` network when `CONNECT_NETWORKS` is unset, and still renders when the instance sets `FALKORDB_HOST`.
- [ ] Run it, see it fail; make the change; run `python -m pytest -q v1/tests` and the render gate; commit, push, PR.
- [ ] Instance follow-ups (separate PRs, private repos): nor `skstack01-prod` drops `docs/runbooks/skgraph.md`, the skgraph vault example, the backups list entry and README rows; nam `namstack01-prod` drops its README rows and skgraph references. Instance action documented: `docker network rm skgraph-<env>` only after confirming nothing is attached (not done by this work).

### Task 3: Rename the v2 Home Assistant pack to skhaus

**Branch:** `feat/v2-skhaus-rename`.

**Files:** `v2/skwire/packs/skhome.py` to `skhaus.py`, `v2/skwire/catalog.py`, `v2/skwire/tests/test_home_dev_packs.py`, `v2/docs/skhome-skmedia-design.md` (rename to `skhaus-skmedia-design.md`, refresh Home Assistant facts: current release, install methods, Matter/Thread notes), `v2/docs/STACK-MAP.md`, CHANGELOG, and `docs/decisions/skhaus.md` (Home Assistant vs openHAB, Domoticz, ioBroker, FHEM).

- [ ] Test first: `catalog` resolves `skhaus`; `skhome` resolves to the same pack with a deprecation warning (or fails with a message naming `skhaus`, whichever the catalog's existing alias pattern supports).
- [ ] Rename, update references (`git grep -n skhome v2` shows only the alias), run `(cd v2 && python -m pytest skwire/tests -q)`; commit, push, PR.

### Tasks 4 to 9: New roles (one agent each, run in parallel)

Common shape for `<svc>` in {skpass, skcinema, sktunes, skjump, skstats, skinvoice}, branch `feat/<svc>`:

**Files:**
- Create `v1/ansible/optional/<svc>/{README.md,SOP.md,deploy_<svc>-{prod,staging,dev}.yml,src/config/<svc>/<svc>.yml.j2,src/config/<svc>/<svc>.env.j2,src/<svc>/deploy.j2}` plus a backup script when stateful, modelled on `optional/skgym`.
- Create `v1/tests/test_<svc>_render.py`, `v1/tests/render/vars/<svc>.{example,set,with.sksso}.yml`.
- Create `docs/decisions/<svc>.md` and `docs/decisions/img/<svc>/`.
- Modify `docs/v1-service-catalog.md` (row and section), `v1/ansible/shared/networks` (regenerated), `CHANGELOG.md`.

**Interfaces:** vault namespace `<svc>.*`; router `<svc>[-env]` and, where clients need it, `<svc>[-env]-api` without the SSO middleware; `SSO_MIDDLEWARE` and `TRAEFIK_MIDDLEWARES` knobs as in `docs/v1-service-catalog.md` "Router middleware overrides"; `DATA_NODE` placement knob; portal tile via `shared/tasks/authentik_portal_tile.yml`.

- [ ] Verify upstream: latest stable release, digest, license, env vars, SSO support, backup method.
- [ ] Write `test_<svc>_render.py` first: renders for all three envs; image pinned by digest; API router has no SSO middleware; required secrets missing fails closed; data under `/var/data/<svc>-<env>/`.
- [ ] Run it, see it fail; build the role until it passes; run fast targeted tests; commit and push.
- [ ] Run the pick locally (plain `docker compose`, same pinned images, `127.0.0.1:<port>`), complete first-run with sample data, take 2 to 4 screenshots; capture contender demos where public.
- [ ] Write the decision record and README screenshot section; `docker compose down -v`.
- [ ] Full suite `python -m pytest -q v1/tests` and `python v1/tests/render/render_playbooks.py`; fix; commit, push, open PR to `main`.

Role specifics (from the spec): skpass Vaultwarden, signups off, argon2 admin token, OIDC opt-in if the pinned release supports it, nightly SQLite or Postgres dump plus attachments; skcinema Jellyfin, read-only media mounts from instance-set paths, software transcode default; sktunes Navidrome, `/rest/` bypasses SSO, reverse-proxy user header opt-in; skjump Guacamole guacd + web + Postgres, OIDC extension against Authentik, schema init on first install; skstats Umami + Postgres, `/script.js` and `/api/send` public; skinvoice Invoice Ninja v5 + MariaDB, client portal and payment routes public, license stated in README and record.

### Task 10: Integrate

- [ ] Merge batch branches A, B, C into `docs/service-slot-decisions`; fill the index's Runner-up column from the records; push; open the docs PR.
- [ ] For each role PR, rebase on `main` in merge order, regenerate the networks registry, resolve CHANGELOG and catalog conflicts, rerun the suite.
- [ ] Report PR links, CI state and anything left for the operator.

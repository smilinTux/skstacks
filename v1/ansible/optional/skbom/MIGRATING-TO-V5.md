# skbom: migrating Dependency-Track 4.x to 5.x

Upstream security support for Dependency-Track 4.x ended on 2026-12-09. This
runbook moves one skbom instance to 5.x. It is not an image swap, and the deploy
refuses to treat it as one.

Upstream references (read them before the first run, they are the authority):
the [migration guide](https://dependencytrack.github.io/docs/next/guides/administration/migrating-from-v4/),
[changes in v5](https://dependencytrack.github.io/docs/next/concepts/changes-in-v5/) and
the [v5 REST API breaking changes](https://dependencytrack.github.io/docs/next/reference/api/v5-breaking-changes/).

## What changes

- **A new database.** The v4 migrator (`dependencytrack/v4-migrator`) reads the
  v4 database and loads a separate, empty v5 database. It never writes to v4.
  skbom keeps both in the same Postgres: v4 in `DB_NAME` (`dtrack`), v5 in
  `DB_NAME_V5` (`dtrack5`). The v4 database is the rollback.
- **Downtime.** v4 must be stopped for the whole migration. Upstream estimates
  about 50 MB/s Postgres to Postgres; an skbom database (a few hundred MB to a
  few GB) takes minutes, not hours.
- **Config names.** v5 ignores every `ALPINE_*` variable. With `DTRACK_MAJOR: 5`
  the role renders `DT_DATASOURCE_*`, `DT_OIDC_*` and `DT_METRICS_ENABLED`, and
  refuses `ALPINE_*` keys in `EXTRA_ENV`. Rewrite any `EXTRA_ENV` keys yourself
  (upstream publishes no mapping table; see its configuration reference).
- **Health.** Port 9000 (management) serves `/health`, `/health/ready` and
  `/metrics`. The API stays on 8080. The role switches both checks.
- **Time zone.** v5 must run in UTC for its whole life. The image sets
  `TZ=Etc/UTC`; with `DTRACK_MAJOR: 5` the role no longer writes `TZ` for the
  apiserver.
- **Secrets.** Stored credentials do not survive. The migrator nulls every
  encrypted v4 property (NVD, GitHub, OSV and analyzer API keys such as OSS
  Index, Snyk, Trivy) and every repository password, and disables those
  repositories. You re-enter them in v5's secret management.
- **Secret key (KEK).** v5 creates its key-encryption keyset on first start
  under its data directory (`HOME=/data/`, so inside `APISERVER_DATA_PATH`).
  Back that directory up with the database from then on: a database without its
  keyset cannot decrypt the secrets stored in it.
- **Notification rules** are migrated switched off, and their templates use a
  new (Protobuf) payload schema. Rewrite templates before switching rules on.
- **REST API v1** drops `/v1/search/*` and `/v1/integration/osv/*`, and now pages
  `/v1/finding` and `/v1/team` at 100 by default. CI that only uploads SBOMs
  (`PUT /api/v1/bom` with an API key) is unaffected; anything that reads findings
  must page.
- **OSV automation.** `osv_enable.py` drives v4 config properties, so the role
  skips it on 5.x. Re-check the OSV source in the UI after the migration (step 8).
- **Users.** OIDC and LDAP users whose name collides with a managed user get a
  `-CONFLICT-OIDC` / `-CONFLICT-LDAP` suffix. The role sets
  `DT_OIDC_USERNAME_CLAIM` to `preferred_username` (v5's default is `name`), so
  existing OIDC users keep matching.
- **Findings.** v5 deactivates findings that analyzers no longer report, so
  expect a one-time drop in active finding counts after the first analysis.

## Before you start

- [ ] The instance runs skbom at **4.14.8** (the migrator needs 4.14.2 or newer;
      take 4.14.8 first for its OIDC fix anyway).
- [ ] A maintenance window and someone who can approve it. Nothing here is
      automated by the deploy; every step is run by hand on the manager.
- [ ] Free disk next to Postgres of about twice the v4 database size
      (`du -sh <POSTGRES_PATH>`): the migrator stages data in a
      `dt_v4_migration` schema inside the v5 database.
- [ ] A test run on a copy first (a staging instance restored from the latest
      dump) if the instance matters.

Shell variables used below (prod shown; adjust `ENV`):

```bash
ENV=prod
STACK=skbom-$ENV
NET=skbom-$ENV                      # attachable overlay, the stack's own network
DB_USER=dtrack                      # skbom.DB_USERNAME
V4_DB=dtrack                        # skbom.DB_NAME
V5_DB=dtrack5                       # skbom.DB_NAME_V5
MIGRATOR=dependencytrack/v4-migrator:5.2.3@sha256:7e4bea2240ba9815f8e1d7ac9079a27f1f9d298b95612e60ae4e1c4dccaab919
pg() { docker exec -i "$(docker ps -q -f name=${STACK}_postgres. | head -1)" "$@"; }
```

Run `pg` on the node that runs the Postgres task (`docker service ps
${STACK}_postgres`). The migrator version matches the 5.x apiserver the role
pins (5.2.3); keep them equal.

## Steps

1. **Back up.** Take a fresh dump and copy the apiserver data directory:

   ```bash
   pg pg_dumpall -U "$DB_USER" | gzip > /root/skbom-$ENV-v4-$(date +%F).sql.gz
   cp -a <APISERVER_DATA_PATH> <APISERVER_DATA_PATH>.v4
   ```

2. **Stop v4** (Postgres stays up):

   ```bash
   docker service scale ${STACK}_apiserver=0 ${STACK}_frontend=0
   ```

3. **Optional tuning for a large database** (upstream's numbers; skip for a
   small one). `ALTER SYSTEM SET max_wal_size='8GB'; ... maintenance_work_mem='1GB';
   checkpoint_timeout='30min'; checkpoint_completion_target=0.9;` then
   `SELECT pg_reload_conf();`. `max_locks_per_transaction = 256` needs a Postgres
   restart; only change it if the run fails on locks. Reset them afterwards.

4. **Create the empty v5 database**, owned by the same role the apiserver uses
   (a different owner breaks v5's own startup migrations later):

   ```bash
   pg createdb -U "$DB_USER" -O "$DB_USER" "$V5_DB"
   ```

5. **Run the migrator** in a throwaway container on the stack network. Each
   command prompts for the passwords (pass `--source-pass`/`--target-pass` with
   no value); never put a password on the command line.

   ```bash
   M() { docker run --rm -it --network "$NET" "$MIGRATOR" "$@"; }
   T=(--target-url "jdbc:postgresql://postgres:5432/$V5_DB" --target-user "$DB_USER" --target-pass)
   S=(--source-url "jdbc:postgresql://postgres:5432/$V4_DB" --source-user "$DB_USER" --source-pass)
   M bootstrap "${T[@]}"                       # applies the v5 schema; safe to repeat
   M verify "${T[@]}"                          # schema head OK, ends with "== verify complete =="
   M run "${T[@]}" "${S[@]}" --metrics-retention-days 90 --dry-run
   M run "${T[@]}" "${S[@]}" --metrics-retention-days 90
   M verify "${T[@]}" "${S[@]}"                # row counts: source, staging, v5
   M cleanup "${T[@]}"                         # drops the dt_v4_migration staging schema
   ```

   If `load` fails, it does not resume. Drop and recreate the v5 database
   (`pg dropdb -U "$DB_USER" "$V5_DB"`, then step 4), run `bootstrap`, then `run`
   again. Never truncate tables by hand. Do NOT start a v5 apiserver against
   `$V5_DB` before this step succeeds: its first start seeds tables the migrator
   must fill, and the migrator then refuses the database.

6. **Switch the instance to 5.x** in the skbom vault:

   ```yaml
   skbom:
     DTRACK_MAJOR: 5
     V5_DATABASE: migrated
     # DB_NAME_V5: dtrack5        # only if you used another name in step 4
     # APISERVER_IMAGE / FRONTEND_IMAGE: unset, or a 5.x pin of your own
     # EXTRA_ENV: rewrite any ALPINE_* keys to their DT_* names
   ```

   Then deploy skbom as usual. The deploy scales both services back up.

7. **Check it came up:**

   ```bash
   docker service ps ${STACK}_apiserver                     # Running, healthy
   curl -fsS https://<skbom host>/api/version                # {"version":"5.2.3",...}
   ```

   Log in (admin, then an OIDC user if `OIDC_ENABLED`), open a known project,
   and check its components and findings are there.

8. **Restore what the migrator wiped:**
   - Administration, vulnerability sources: NVD and GitHub API keys; check OSV
     is enabled with the ecosystems you had (`OSV_ECOSYSTEMS`).
   - Administration, analyzers: OSS Index, Snyk, Trivy credentials if used.
   - Repositories with a password: re-enter and re-enable them.
   - Notification rules: rewrite templates for the v5 payload, then enable.
   - API keys used by CI: upload one SBOM from CI and check it lands. Upstream
     does not say whether v4 API keys carry over; if the upload gets 401,
     create a new key for the team and update the CI secret.

9. **Watch for a day**, then retire v4: keep `$V4_DB` and the step 1 dump for
   the rollback window you agreed (two weeks is reasonable), then
   `pg dropdb -U "$DB_USER" "$V4_DB"` and remove `<APISERVER_DATA_PATH>.v4`.
   From now on the KEK under `APISERVER_DATA_PATH` belongs in every backup.

## Rollback

Until step 9 the v4 database is untouched. Set `DTRACK_MAJOR: 4` (remove
`V5_DATABASE`, restore any 4.x image pins), move `<APISERVER_DATA_PATH>.v4`
back if the data directory changed, and deploy. Everything written in v5 since
the cutover (new SBOMs, audits) is lost; re-upload the SBOMs from CI. Upstream
does not document a rollback, so this is the plan, not a tested procedure.

## Fresh install on 5.x

A new instance with no v4 data skips the migration: set `DTRACK_MAJOR: 5` and
`V5_DATABASE: fresh` before the first deploy. Postgres then creates
`DB_NAME_V5` at initdb and the apiserver seeds it.

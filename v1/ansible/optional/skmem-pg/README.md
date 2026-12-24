# skmem-pg

skmemory's Postgres: one engine with **pgvector** (HNSW, cosine, mxbai-embed-large 1024-dim),
**ParadeDB pg_search** (BM25 with English stemming and stopwords, the `@@@` operator) and
**Apache AGE** (the per-agent knowledge graphs), plus the `hybrid_search_docs/memories()` RRF
functions from `init/01-init-skmem-pg.sql.j2`. It is a derived cache: skmemory's flat JSON files
are the source of truth and `skmemory sync --vector --graph` can rebuild it (slowly, it re-embeds).
A dump and restore is the fast path.

## Images

| Major | Build file | Local tag | Base | pg_search | AGE |
|---|---|---|---|---|---|
| 17 | `image/Dockerfile` | `skmem-pg:pg17-bm25-age` | `pgvector/pgvector:0.8.7-pg17-bookworm` | 0.24.0 | `PG17/v1.7.0-rc0` |
| 18 | `image/Dockerfile.pg18` | `skmem-pg:pg18-bm25-age` | `pgvector/pgvector:0.8.7-pg18-bookworm` | 0.24.0 | `PG18/v1.7.0-rc0` (commit-pinned) |

Both bases are pinned by digest and stay on Debian 12, so a rebuild never moves glibc collation
under a data directory. The extension versions are the same on both majors, so a 17 to 18 dump
and restore lands on the versions it left (pgvector excepted where an old 17 image still runs an
older pgvector: the restore creates 0.8.7, which reads the same `vector` type).

Upstream 18 sources: pgvector `0.8.7-pg18-bookworm` on Docker Hub; ParadeDB
[v0.24.0](https://github.com/paradedb/paradedb/releases/tag/v0.24.0) ships
`postgresql-18-pg-search_0.24.0-1PARADEDB-bookworm_amd64.deb`; Apache AGE
[PG18/v1.7.0-rc0](https://github.com/apache/age/releases/tag/PG18%2Fv1.7.0-rc0) (AGE names every
release `-rc0`; GitHub marks it a full release). AGE `PG18/v1.8.0-rc0` exists too; moving to it is
a separate `ALTER EXTENSION age UPDATE`, not part of the major upgrade.

The swarm stack template (`src/config/skmem-pg/skmem-pg.yml.j2`) still pins the 17 image.

## Run locally

```bash
docker compose up -d                              # Postgres 17, volume skmem_pgdata
docker compose -f docker-compose.pg18.yml up -d   # Postgres 18, volume skmem_pgdata18
```

Both build the image and run the init SQL on a fresh volume. Set `SKMEM_PG_PORT=5433` if 5432 is
taken. Point skmemory at it with `SKMEMORY_PG_DSN` and an mxbai embed endpoint
(`SKMEMORY_EMBED_URL`, `SKMEMORY_EMBED_MODEL=mxbai-embed-large`).

## Upgrading Postgres to 18

**Postgres 18 cannot open a 17 data directory, and the upgrade is never automatic.** 18 images
keep the cluster in `/var/lib/postgresql/18/docker` and declare `VOLUME /var/lib/postgresql`, so the
18 container mounts its volume at `/var/lib/postgresql`. Never give it the 17 volume: it would
initdb an empty 18 cluster beside the old files and skmemory would come up empty. Use a new
volume; the 17 volume stays untouched as the rollback copy.

### Runbook: dump and restore (17 to 18)

`skmem-pg` is the 17 container. Dumps hold password hashes and private memories: keep them `0700`,
outside any Syncthing-replicated tree. Done this way on two estate nodes (2026-12-07):
about 2 minutes with clients cut off, the restore itself ran beside the live 17.

1. **Build** `docker build -f image/Dockerfile.pg18 -t smilintux/skmem-pg:pg18-bm25-age image/`.
2. **Pause the writers**: stop the `skmemory-sync@*`, `skmemory-sweep@*` and other ingest timers and
   `skwhisper@*`. **Let a sync that is already running finish**: `skmemory sync` rebuilds the local
   SQLite index by deleting it and re-inserting from the flat files, so an interrupted run leaves
   that index partial until the next run. MCP servers keep running; they reconnect.
3. **Dump with the 18 client** (newer `pg_dump` against the older server), in the 17 container's
   network namespace so the local trust rule applies, with a snapshot you also run the checks of
   step 7 in (`pg_export_snapshot()` in a held `REPEATABLE READ` transaction, `pg_dump --snapshot`):
   `docker run --rm --network container:skmem-pg smilintux/skmem-pg:pg18-bm25-age pg_dump -h 127.0.0.1 -U postgres -d <db> -Fc --snapshot=<id> > <db>.dump`
   for every database in the cluster (`skmemory` and any other), plus
   `pg_dumpall -h 127.0.0.1 -U postgres --globals-only > globals.sql`.
4. **Copy the cluster files the dump does not carry** out of the 17 data directory:
   `pg_hba.conf`, `postgresql.auto.conf` and any `server.crt`/`server.key`.
5. **Start the 18 container beside the 17** on a spare loopback port, on a new volume mounted at
   `/var/lib/postgresql`, with `--shm-size=3g` and `-c shared_preload_libraries=pg_search,age`, without
   the init SQL. Docker's default 64 MB `/dev/shm` makes parallel HNSW builds fail with `could not
   resize shared memory segment`. Initdb needs a `POSTGRES_PASSWORD`; any value, step 6 replaces
   the hash. Copy the files of step 4 into `/var/lib/postgresql/18/docker` (owner `postgres`,
   `0600`) and restart it.
6. **Restore**: `psql -d postgres -f globals.sql` (the only expected error is
   `role "postgres" already exists`; it also sets the old `postgres` password hash), then per
   database `DROP DATABASE <db>` and `pg_restore -d postgres --create -j 3 <db>.dump` with
   `PGOPTIONS='-c maintenance_work_mem=1GB'`. Any `pg_restore` error is a stop. Then **repair
   AGE**: the graph registry keeps the source server's namespace oids and every Cypher query fails
   with `graph with oid N does not exist` until `ag_graph.graphid` and `ag_label.graph` are
   re-pointed at `namespace::oid` (skmemory `scripts/skmem-pg-restore.sh`, step 4b, has the SQL).
   Finish with `ANALYZE`.
7. **Verify against the snapshot**: exact row count and content hash of every table in every
   schema (including `ag_catalog` and each graph schema), sequence values, extension versions,
   database settings and grants, a vector query (HNSW and exact) and a BM25 query returning the same
   top ids, and a Cypher node and edge count per graph. Two differences are expected: the `vector`
   version when the 17 image had an older pgvector, and the GENERATED `tsv` columns of `memories`
   and `docs`, which 18 recomputes with its newer Snowball English stemmer (`adding` now stems to
   `add`, not `ad`), so hash those tables without their generated columns.
8. **Catch up and cut over**: `docker network disconnect bridge skmem-pg` (clients are cut off;
   `docker exec` still works), copy anything written after the snapshot (`memories` rows by
   `created_at`/`updated_at`, AGE label-table rows with a higher graphid, every sequence value), and
   compare counts and hashes of the changed tables. Then `docker stop` both, `docker rename skmem-pg
   skmem-pg-pg17-rollback`, `docker update --restart=no` it and `docker network connect bridge` it
   again, remove the staging container and `docker run` the 18 image as `skmem-pg` on the old ports
   and the new volume.
9. **Restart the writers** and check `skmemory health`: `embed_ok`, `vector_ok` and `graph_ok`
   true. Long-running MCP servers may report one `SSL error: unexpected eof` from a pooled
   connection to the old server before they reconnect.

Rollback: `docker stop skmem-pg && docker rename skmem-pg skmem-pg-18 && docker rename
skmem-pg-pg17-rollback skmem-pg && docker update --restart=unless-stopped skmem-pg && docker start
skmem-pg`. The 17 volume was never written after the snapshot; anything written to 18 since is in
the flat files and comes back with the next `skmemory sync`.

## Data directories

A deploy creates this role's data directories only when they are missing. It
never changes the owner, group or mode of an existing one, because the service
that writes it owns it after the first start. If a directory has the wrong
owner, fix it by hand once.

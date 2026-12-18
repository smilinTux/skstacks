# Backups for a starter estate

`sk-estate backup` copies the things you cannot rebuild to a place you choose, and `sk-estate backup --check`
proves the copy can be restored. It is for the single-machine starter estate, which has no ZFS and so cannot
use the `skbackup` role. It is off until you turn it on: an estate that never configures it behaves exactly
as before.

It uses [restic](https://restic.net/): encrypted, deduplicated snapshots, to a local directory or to any
S3-compatible bucket (Backblaze B2, Wasabi, MinIO, AWS and others).

## What is backed up

| What | How |
|---|---|
| The SSO database | a fresh `pg_dump` taken inside its container on every run |
| Any other Postgres database you list in `backup.databases` | the same, one dump each |
| The instance directory (`estate.yml`, the encrypted vaults, `apps/`, the state) | files, without `framework/` and the controller venv (both come back from the pinned release tag) |
| `/var/data` (app volumes, the SSO's media and certificates, the edge's certificates) | files, without the SSO's live database directories and the `data_dir` of every database you list (the dumps replace them) |
| The vault password file | a file. It sits inside the encrypted repository, so keeping it there is no weaker, and without it the vaults cannot be opened after a total loss |

A run takes the dumps first, writes a manifest with their checksums, then takes one snapshot of
everything. If any dump fails the run stops and no snapshot is made (the failure is recorded, and
`doctor` shows it), so a "successful" backup always contains the databases.

## What is NOT backed up

Be honest with yourself about these:

- Anything outside the instance directory, `/var/data` and the vault password file. A `kind: host` app that
  keeps its data elsewhere: move that data under `/var/data/<name>/` or back it up yourself. (A container
  app's volumes already live under `/var/data/<name>/`.)
- The live data files of a database you listed. A listed database comes back from its dump only. Give each
  entry its `data_dir`: the Postgres volume of that database on the host. A starter app's volumes are
  `/var/data/skapp-<env>/<name>/<subdir>`, so the volume holding the database is, for example,
  `/var/data/skapp-prod/shop/postgres` (not `/var/data/skapp-prod/shop`, which also holds the app's uploads).
  Those files are left out of the snapshot: copied while the database writes, they are torn and useless, and
  they double the size. Everything in `data_dir` is left out, so it must BE the Postgres directory: `PG_VERSION`
  directly in it, or below directories that each hold exactly one entry (`pgdata/`, or the 18+ images'
  `<major>/docker/`), and next to `PG_VERSION` must be a `base/` or `global/` directory (a stray file of that name
  is not a database). A run refuses anything else (an app volume with other directories, the data root, a
  link, the instance directory, a wildcard), says which Postgres directory it found in it so you can copy that
  path, and also refuses a `data_dir` that is not inside one of the places where the database's Swarm service
  keeps its data (the bind mounts at the Postgres data path, read from `docker service inspect`). The check runs
  again right after the dumps, before the snapshot, so a directory that appears during a long dump is caught. A refusal is a failed attempt and nothing is snapshotted. A run warns when a
  listed database has no `data_dir`.
- Databases you did not list. Only Postgres has a built-in dump; for another database, have the app write
  a dump file under `/var/data/<name>/` on a schedule and it is picked up as a file.
- A database file that is not Postgres (SQLite and similar) is copied while the app may be writing it. Stop
  the app for a moment, or have it write its own dump.
- The Cloudflare tunnel and DNS records. They live at Cloudflare and `sk-estate up` recreates them from
  your tokens.
- Your Cloudflare tokens and any Tailscale key: keep your own copy. Only generated secrets are in the vault.

## Before you start

1. A target. Pick one:
   - **A local directory** (`target: local`): an external disk, a mounted network share. A directory on the
     same disk as `/var/data` protects you from a mistake (a deleted volume, a bad upgrade), not from losing
     the disk. `doctor` says so when it sees the same filesystem. A path on the same filesystem as `/`,
     `/var/data` or the instance directory is refused (`--setup` and every run) unless you set
     `allow_same_disk: true`: an external disk that is not mounted looks exactly like that, and the backup
     would silently fill the machine it protects. Also set `mountpoint: /mnt/backup-disk`: the path must be
     under it and the run refuses while it is not mounted. (The check compares filesystems, so a second
     partition of the same disk, or a ZFS dataset or btrfs subvolume of it, counts as a different one;
     `mountpoint` is the sure way to name the disk you mean.) A `mountpoint` that is a symbolic link is followed to the real directory before the mount test.
   - **An S3 bucket** (`target: s3`): create a bucket and an access key that may read and write only that
     bucket. A bucket is off the machine, so it can survive losing the machine (only the local-directory
     path and the restore check are proven in the lab; see "Limits").
2. restic on the machine: `sudo apt-get install -y restic`.

## Set it up

Add a `backup:` section to `/srv/estate/estate.yml` (every key is explained in
`templates/config-repo/starter/estate.yml.example`):

```yaml
backup:
  enabled: true
  target: s3
  s3:
    endpoint: https://s3.example.com
    bucket: example-estate-backups
    prefix: estate
  timer:
    enabled: true             # a nightly run; leave it out for manual backups only
```

or, for a directory:

```yaml
backup:
  enabled: true
  target: local
  path: /mnt/backup-disk/estate    # a mounted disk; on the root filesystem you must set allow_same_disk: true
  mountpoint: /mnt/backup-disk     # refuse to run while this is not mounted
```

Store the credentials. They go in a root-only file for one command, never on a command line. For S3, type
them at hidden prompts so they never reach your shell history:

```bash
sudo -s
umask 077
read -rp 'S3 access key id: ' S3ID
read -rsp 'S3 secret access key: ' S3SECRET; echo
printf 's3_access_key_id: %s\ns3_secret_access_key: %s\n' "$S3ID" "$S3SECRET" > /root/backup-creds.yml
unset S3ID S3SECRET
tools/sk-estate backup --setup --credentials-file /root/backup-creds.yml
shred -u /root/backup-creds.yml
```

`--setup` encrypts the credentials into `backup.vault.yml` (same vault password file as the other vaults),
creates the repository and, if `backup.timer.enabled` is true, installs the systemd timer. It is safe to run
again. Setup is also the way to turn the timer off: set `timer.enabled: false` and run `--setup`; it removes
the units it installed.

If you did not supply `restic_password`, setup generates one. **Print it once and store it somewhere that is
not this machine** (a password manager):

```bash
sudo tools/sk-estate backup --reveal-key       # a terminal only; never prints in --json or a pipe
```

### What you must keep off the machine

If the machine is lost, three things bring everything back, and only you hold them:

1. where the repository is (the bucket, endpoint and prefix, or the directory),
2. the access key for it (S3), and
3. the repository password (`--reveal-key`).

Everything else, including the vault password file, is inside the backup.

## Take a backup and check it

```bash
sudo tools/sk-estate backup            # dumps, one snapshot, then prune by the retention below
sudo tools/sk-estate backup --check    # the restore check (see below)
sudo tools/sk-estate backup --status   # offline: what the last run and the last check did
sudo tools/sk-estate backup --snapshots
sudo tools/sk-estate doctor            # shows the backups.last row
```

### Retention

Defaults, changed with `backup.keep`: **7 daily, 4 weekly and 6 monthly** snapshots, chosen by restic's own
rules (`restic forget --keep-daily 7 --keep-weekly 4 --keep-monthly 6`, so a day with several runs can keep more
than one). Older snapshots are removed after each run (`--prune`). A key set to 0 turns that
rule off; setting all three to 0 is refused because it would delete every backup. On a paid bucket, pruning
costs a few requests each run; that is the price of a repository that does not grow forever.

**A wrong clock stops pruning.** Retention works by snapshot dates. When any snapshot is dated more than five
minutes after now, or the snapshot this run just wrote is not the newest one, the clock is not to be trusted: the
run forgets and prunes NOTHING, says why, records it, and `doctor` shows a warning ("Old backups are not being
pruned: the clock looks wrong") until the clock is right and a run prunes again. After pruning, the run checks
that its own snapshot still exists; if it does not, the run fails.

### The restore check

A backup you have never restored is a hope. `sk-estate backup --check`:

1. runs `restic check` (the repository structure and 5% of the data files; `--full` reads every file),
2. restores the newest snapshot into a scratch directory under the instance (mode 0700), with restic's own
   `--verify` (every restored file is compared with what was stored),
3. reads the manifest and compares every database dump with its checksum,
4. confirms `estate.yml` and the vault password file are in the snapshot,
5. removes the scratch directory.

By default it restores only the small parts (dumps, manifest, settings, vaults, apps, the vault password
file), so it needs almost no disk. `--full` restores everything and needs the disk space for it.
`--deep` goes further for every Postgres dump: it starts a throwaway database container from the same image
the running database uses, loads the dump with `pg_restore` and counts the tables. The throwaway has no
network, its data lives in a RAM-only filesystem capped at `backup.deep_tmpfs_mb` (default 1024 MB; the row
is skipped when the machine has less than twice that free), and it is removed with its volumes when the
check ends. A database larger than the cap fails the row and says so: raise `deep_tmpfs_mb` if you have the memory.
A killed `--deep` run can leave its throwaway container running; the next `--check --deep` removes it first.
Which snapshot it checks (and `--restore-to` restores) when you name none: the last successful backup this tool
recorded, if the repository still has it; otherwise the newest snapshot dated no later than now (a snapshot dated
in the future, from a clock that ran ahead, is never picked for being the newest). The output prints the
snapshot's id and time and says how it was chosen.
Exit 0 means every row passed; 1 means one failed and the output says which. Run `--check` after setup, after
any change to the target, and about once a month.

`doctor` shows the age of the newest backup and when the last check ran, and warns when the newest backup is
older than `backup.max_age_hours` (default 36, so a nightly timer that misses one night is not an alarm, two
is). It fails when it is older than three times that.

## Getting data back

Restores never go over the live data. They go into an empty directory, and you copy back what you need.

### One volume (an app's files)

This is for file volumes. Never `rsync` the data directory of a database back: that comes from its dump
(see "A database"), and a listed database's `data_dir` is not in the snapshot.

```bash
sudo tools/sk-estate backup --restore-to /root/restore --only /var/data/myapp
ls /root/restore/var/data/myapp
# stop whatever uses it, then copy it into place
sudo docker service scale myapp-prod_myapp=0     # your app's service name
sudo rsync -a /root/restore/var/data/myapp/ /var/data/myapp/
sudo docker service scale myapp-prod_myapp=1
```

Leave out `--only` to restore everything; `--snapshot ID` picks an older snapshot (see `--snapshots`).

### A database

The dumps are in `/root/restore/<instance directory>/.sk-estate/backup/staging/dumps/` (for a default install
`/root/restore/srv/estate/.sk-estate/backup/staging/dumps/sso.pgdump`). Stop the services that use the database,
load the dump into the running Postgres container, start them again:

```bash
CID=$(docker ps -q --filter label=com.docker.swarm.service.name=sksso-prod_postgres | head -n1)
docker service scale sksso-prod_server=0 sksso-prod_worker=0
docker exec -i "$CID" sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner' < sso.pgdump
docker service scale sksso-prod_server=1 sksso-prod_worker=1
```

### A lost machine

These steps were assembled from parts that were each run in the lab (open a repository by hand, restore a
snapshot, copy files back, load a dump into a fresh database). The whole rebuild on a new machine was not
run end to end. Do it once on a spare machine before you need it.

On a new machine with the same name for the instance directory:

1. Install Docker's prerequisites as in the quickstart, and `restic`.
2. Open the repository by hand, with the three things from "What you must keep off the machine":
   ```bash
   export RESTIC_REPOSITORY=s3:https://s3.example.com/example-estate-backups/estate
   export AWS_ACCESS_KEY_ID=...  AWS_SECRET_ACCESS_KEY=...     # S3 only
   read -rsp 'repository password: ' RESTIC_PASSWORD; export RESTIC_PASSWORD
   restic restore latest --tag sk-estate --target /root/restore
   ```
3. Put the files back: the instance directory to its old path, the vault password file to its old path (mode
   0600), `/var/data` with `rsync -a`. The restore holds all three under `/root/restore`.
4. Run `sk-estate up --execute` from a checkout of the release the estate was pinned to (it fetches
   `framework/` again), then load the database dumps as above and run `sk-estate doctor`.

## Limits

- One machine, one repository. Two estates must not share a bucket prefix.
- The S3 target is covered by unit tests of its settings and environment only. The restore check and the
  disaster drill were run against a local directory repository; nothing was run against a real bucket.
- The dumps sit in plaintext in `<instance>/.sk-estate/backup/staging/` (root only, mode 0600) for the length
  of a run and are removed afterwards. The repository itself is encrypted; the S3 provider sees only ciphertext.
- A file that changes while it is read can be inconsistent in the snapshot. That is why databases are dumped
  and why a SQLite file needs a quiet moment. Files restic cannot read are listed as warnings and the run is
  marked partial (`doctor` warns, and says so when it is the last three or more runs in a row). Partial
  snapshots are tagged and counted apart from complete ones, so a stretch of partial runs cannot push complete
  snapshots out of the retention counts, and pruning never stops; a partial snapshot older than the newest
  complete one is removed. Fix or exclude the file that cannot be read (a file that vanishes while it is read,
  such as a temporary file, can be excluded with `backup.exclude`).
- The systemd timer runs `sk-estate backup` as root with a random delay of up to 30 minutes and
  `Persistent=true`, so a missed run happens at the next boot.
- Only Postgres is dumped by the tool. MySQL and others: have the app write a dump file under `/var/data`.
- `sk-estate backup` takes the instance's shared lock, so it refuses at once (exit 75) while `up`, `down` or
  a full `doctor` runs, and a timer run that hits that fails and tries again the next night. Run it again
  when the other command has finished.

## Changing what is backed up

Retention works per group of snapshots that have the same host, paths and tags. If you change what is backed
up (for example you move the vault password file, which is one of the paths), the next snapshot starts a new
group and the old group stays as it is: restic does not prune it any more. List the groups and remove the old
one by hand, with the repository variables from "A lost machine" set:

```bash
restic snapshots --tag sk-estate --group-by host,paths,tags     # the Paths column tells the groups apart
restic forget --prune ID1 ID2 ...                               # the ids of the old group
```

## Exit codes

| Code | Meaning |
|---|---|
| 0 | done; `--check`: every row passed |
| 1 | a dump, the snapshot or a check row failed; the output names it |
| 64 | backups not configured in `estate.yml`, a flag that does not fit the mode, a restore target inside live data (a second mount of it counts) or a symbolic link |
| 65 | bad credentials file or vault, a changed repository password, a `backup:` section that is invalid, a local target on the same filesystem as `/`, `/var/data` or the instance (or its `mountpoint` not mounted), a `data_dir` that is wrong |
| 69 | restic is not installed |
| 75 | another sk-estate run holds a lock (try again) |
| 77 / 78 | not root / no instance, as for every command |

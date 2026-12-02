# skbackup client pattern: Windows laptop with WSL

A daily, client-side encrypted restic backup of a Windows laptop **and** its WSL distro to an
S3-compatible bucket (Backblaze B2 in production), with retention on the laptop, prune and a
staleness alert on a trusted server, and a restore test as the proof.

This is a **client pattern**, not part of the skbackup playbook: nothing here is deployed by
`deploy_skbackup-<env>.yml`, and the storage-host engine never touches a laptop. It lives under
`skbackup/clients/` because it follows the same model as the storage-host tiers (restic,
client-side encryption, a bucket scoped key, forget plus a separately scheduled prune, a
staleness check, a hash-compared restore test) and reuses the "B2 setup" section of the
[skbackup README](../../README.md#b2-setup-backblaze-s3-api). Further client patterns (macOS, a
Linux workstation) go next to it as `clients/<platform>/`.

The scripts come from a real install on a Windows 11 laptop with an Ubuntu WSL distro and carry
the fixes that install needed (see "Troubleshooting").

## Files

| File | Runs on | What it is |
|---|---|---|
| `install-task.ps1` | laptop, once, as Administrator | Downloads a pinned restic (SHA-256 checked against the release's `SHA256SUMS`), locks down `C:\ProgramData\sk-backup`, registers the two scheduled tasks. Never writes secrets. |
| `sk-laptop-backup.ps1` | laptop, daily, as SYSTEM | The Windows part: every real user profile from a VSS snapshot, then `forget`. |
| `excludes-windows.txt` | laptop | What the Windows part skips (caches, temp, the WSL disk image). |
| `wsl-backup.sh` | laptop, in WSL, daily and at logon, as the user | The WSL part: `$HOME` minus caches, then `forget`. |
| `laptop-backup-check` | trusted server, hourly | Alerts when a laptop's newest snapshot is older than 36 h. |

## Design (the why)

**One bucket per laptop, one key per bucket.** Each laptop gets its own bucket (for example
`example-laptop-backup`) and an application key that can only read and write that bucket. A
laptop is the device most likely to be lost, stolen or compromised; its key must not reach the
server backups, and the server keys never go on a laptop.

**History the laptop cannot erase.** The bucket's lifecycle keeps hidden and deleted file
versions for 30 days ("keep prior versions for 30 days" on B2). restic deletes objects only on
prune, which never runs on the laptop, and even a stolen key that deletes objects leaves them
recoverable for 30 days. This is the deliberate exception to the "keep only the last version"
advice for storage hosts in the skbackup README: on a laptop the undo window against a
compromised key is worth the storage cost.

**Encrypted on the laptop.** restic encrypts before anything leaves the machine. The bucket
never sees plaintext, so the bucket's own encryption (SSE-B2) is defence in depth only. The
repository password is the only way to read the backups: it lives in a password manager (two
people's, ideally), never only on the laptop.

**Windows part as SYSTEM.** Task "SK Laptop Backup" runs `sk-laptop-backup.ps1` as SYSTEM with
highest privileges, because VSS needs them. It backs up every real user profile under
`C:\Users` from a VSS snapshot (`--use-fs-snapshot`), so open files (mail stores, browser
profiles, databases) are consistent. It runs daily with `StartWhenAvailable` (a start missed
while the laptop was asleep or off runs as soon as it is back), on battery too, only with a
network, and stops after 6 h. Host name in restic: the computer name in lower case. Tags:
`laptop`, `windows`.

**WSL part as the user.** WSL distros belong to the user, and SYSTEM cannot start a user's
distro, so task "SK Laptop Backup WSL" runs `wsl-backup.sh` as the logged-on user (no stored
password), daily and at logon, only while the user is logged on. It backs up `$HOME` (WSL `/etc`
is rebuildable) minus caches, `node_modules`, `.venv` and the trash. Host name:
`<computer>-wsl`, so the two parts never share a host in restic and `forget` never mixes them.
Tags: `laptop`, `wsl`. The WSL disk image (`ext4.vhdx`) is excluded from the Windows part: it is
one huge, always-changing file that restic would re-read every day.

**Retention on the client, prune on the server.** Each part runs `restic forget --keep-daily 14
--keep-weekly 8 --keep-monthly 12` for its own host and tag. `forget` only removes snapshot
records; the data stays until `restic prune`, which runs monthly from a trusted server with its
own copy of the credentials, never from the laptop. A compromised laptop can then forget its
snapshots, but cannot destroy the data behind them, and the bucket lifecycle covers the rest.

**Monitoring from outside.** A laptop cannot report that it stopped backing up. The trusted
server runs `laptop-backup-check` hourly: for each host in `CHECK_HOSTS` it reads the newest
snapshot and alerts when it is older than 36 h (one missed day plus slack for a laptop that was
off overnight) or missing, or when the repository cannot be read. One alert thread per laptop
part (`laptop-backup/<host>`), resolved when backups resume.

**Secrets.** On Windows, `C:\ProgramData\sk-backup\restic.env` with the folder's ACL reduced to
SYSTEM and Administrators (inheritance removed). In WSL, `~/.config/sk-backup/restic.env`, mode
600. On the server, `~/.config/sk-backup/<laptop>.env`, mode 600. Never print, paste or log
any of them; the scripts never echo them.

## Setup

### 1. Bucket and key (once per laptop)

Follow the skbackup README's [B2 setup](../../README.md#b2-setup-backblaze-s3-api) with two
differences: lifecycle **keep prior versions for 30 days**, and one bucket per laptop. Then:

- Create an application key: this bucket only, read and write.
- Generate a long random restic password.
- Store the repository URL, password, key ID and key in your password manager.

The env file (the same values on the laptop, in WSL and on the server):

```
RESTIC_REPOSITORY=s3:https://s3.<region>.backblazeb2.com/example-laptop-backup/restic
RESTIC_PASSWORD=<from the password manager>
AWS_ACCESS_KEY_ID=<key ID>
AWS_SECRET_ACCESS_KEY=<application key>
```

restic's S3 backend reads only the `AWS_*` names.

### 2. Windows

Copy this folder to the laptop, open **PowerShell as Administrator** in it:

```powershell
wsl -l -v                       # distro name, usually Ubuntu
wsl -d Ubuntu -- whoami         # WSL user
Get-ChildItem | Unblock-File
powershell -NoProfile -ExecutionPolicy Bypass -File .\install-task.ps1
# other distro, user or times:
# ... -File .\install-task.ps1 -Distro Ubuntu -WslUser <user> -At 12:30 -WslAt 13:00
Get-ScheduledTask "SK Laptop Backup","SK Laptop Backup WSL" | Select TaskName,State   # both Ready
```

`-WslUser` defaults to the distro's default user. Then put the env file in place without
opening it, and check the ACL lists only `NT AUTHORITY\SYSTEM` and `BUILTIN\Administrators`:

```powershell
Copy-Item .\restic.env C:\ProgramData\sk-backup\restic.env -Force
icacls C:\ProgramData\sk-backup\restic.env
```

Create the repository once, from a window that loads the env file into its own process only:

```powershell
Get-Content C:\ProgramData\sk-backup\restic.env | ForEach-Object {
  if ($_ -match '^\s*([A-Z0-9_]+)=(.*)$') { Set-Item "env:$($Matches[1])" $Matches[2].Trim() }
}
C:\ProgramData\sk-backup\restic.exe init        # "already exists": run snapshots instead, never init twice
Start-ScheduledTask "SK Laptop Backup"
Get-Content "C:\ProgramData\sk-backup\logs\backup-$(Get-Date -Format yyyyMMdd).log" -Tail 20 -Wait
```

Done when the log shows `windows backup rc=0` (or `rc=3`: some locked files were skipped and the
snapshot was still saved). The first run uploads everything; do it on a fast network.

### 3. WSL

In the distro, as the WSL user:

```bash
sudo apt-get update && sudo apt-get install -y restic
install -D -m 755 /mnt/c/<path to this folder>/wsl-backup.sh ~/.local/bin/wsl-backup.sh
install -D -m 600 /mnt/c/<path to this folder>/restic.env ~/.config/sk-backup/restic.env
sed -i 's/\r$//' ~/.local/bin/wsl-backup.sh ~/.config/sk-backup/restic.env   # strip Windows line endings
~/.local/bin/wsl-backup.sh                    # first run by hand: "snapshot ... saved"
```

Then, in PowerShell, check the scheduled task works (`267009` means still running):

```powershell
Start-ScheduledTask "SK Laptop Backup WSL"; Start-Sleep 120
Get-ScheduledTaskInfo "SK Laptop Backup WSL" | Select LastRunTime,LastTaskResult   # 0
```

Delete the downloaded `restic.env` once both copies are in place.

### 4. Server: staleness check and prune

On a trusted server with restic and an `sk-alert` compatible alert command:

```bash
install -D -m 755 laptop-backup-check ~/.local/bin/laptop-backup-check
install -D -m 600 /dev/null ~/.config/sk-backup/example-laptop.env   # then fill in the env, plus:
# CHECK_HOSTS="example-laptop example-laptop-wsl"
crontab -e
# 17 * * * * ALERT=/path/to/sk-alert ~/.local/bin/laptop-backup-check >/dev/null
# 40 5 2 * * bash -c 'set -a; . ~/.config/sk-backup/example-laptop.env; restic prune --quiet'
```

Without `ALERT` the check prints `OK`, `STALE` or `ERROR` per host and exits 1 when anything is
not OK, so it also fits a monitor that runs a command. `MAX_AGE_H` (default 36) sets the limit.
Use absolute paths in anything a scheduler runs.

### 5. Prove it: restore test

A backup is not proven until a file comes back identical. From the PowerShell window that has
the env loaded:

```powershell
$f = Get-ChildItem "$env:USERPROFILE\Documents" -File -Recurse | Select-Object -First 1
C:\ProgramData\sk-backup\restic.exe restore latest --host <computer> --target C:\sk-restore-test --include $f.FullName
$r = Get-ChildItem C:\sk-restore-test -Recurse -File | Where-Object Name -eq $f.Name | Select-Object -First 1
(Get-FileHash $f.FullName).Hash -eq (Get-FileHash $r.FullName).Hash     # True
Remove-Item C:\sk-restore-test -Recurse -Force
```

Repeat it from another machine (the server) for a stronger proof: that is the machine you will
have when the laptop is gone. Then close the window that holds the env.

## Restore

```powershell
restic snapshots --host <computer>
restic restore latest --host <computer> --target D:\restore --include "C:\Users\<user>\Documents"
```

```bash
restic restore latest --host <computer>-wsl --target /var/tmp/restore
```

For a replacement laptop: install restic, load the env values from the password manager, and
restore. Nothing depends on the old laptop.

## Troubleshooting

The first real install hit these; all are fixed in the scripts here, and
`v1/tests/test_skbackup_windows_wsl_client.py` keeps them fixed.

1. **The Windows backup aborts on the first restic warning, with no `rc=` line and no
   forget.** Windows PowerShell 5.1 with `$ErrorActionPreference = "Stop"` and `2>&1` turns any
   stderr line from a native command into a terminating error, and a locked file makes restic
   print a warning on every run. `sk-laptop-backup.ps1` sets `"Continue"` just before the restic
   calls and judges the result by the exit code instead (`0` ok, `3` some files unreadable but
   snapshot saved).
2. **restic gets `C`, `:`, `\`, `U` ... as paths.** With a single profile, `$Paths` is a string,
   and `@Paths` splats it letter by letter. The assignment is wrapped in `@( )` so it is always
   an array, and it is passed as `$Paths`.
3. **"Device IDs are not supported on Windows".** restic's `--one-file-system` does not work on
   Windows. The Windows part does not use it; the excludes keep it off the WSL image and caches.
4. **WSL snapshots land on the Windows host name.** `cmd.exe` is often not on `PATH` inside
   WSL, and the WSL hostname usually equals the Windows one, so a fallback to `hostname` gave
   both parts the same restic host (and `forget` then mixed them). `wsl-backup.sh` calls
   `/mnt/c/Windows/System32/cmd.exe` by full path for `%COMPUTERNAME%`, and the fallback keeps
   the `-wsl` suffix. The lookup also tolerates a missing `cmd.exe` (WSL interop off): under
   `set -euo pipefail` a failed lookup used to stop the script before the fallback ran.
5. **The installer stops at a security prompt.** On a fresh Windows, `Invoke-WebRequest`
   without `-UseBasicParsing` asks interactively. Both downloads pass it.

Other things to check:

- `LastTaskResult` `267009` means the task is still running; `0` is success.
- The WSL task does nothing while nobody is logged on. That is by design; it catches up at the
  next logon.
- A `.sh` or `.env` copied from Windows fails with `$'\r': command not found`: strip the line
  endings (step 3).
- Logs: `C:\ProgramData\sk-backup\logs\` (30 days kept) and the WSL task's own output in Task
  Scheduler history.

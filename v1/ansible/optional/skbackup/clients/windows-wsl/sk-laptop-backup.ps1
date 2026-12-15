# sk-laptop-backup.ps1: daily restic backup of a Windows laptop's user profiles.
# Runs as SYSTEM from Task Scheduler (install-task.ps1). Reads the repository settings from
#   C:\ProgramData\sk-backup\restic.env   (RESTIC_REPOSITORY, RESTIC_PASSWORD,
#   AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY; ACL: SYSTEM and Administrators only)
# Windows part: every real user profile, read from a VSS snapshot (--use-fs-snapshot) so
# open files (mail stores, browser profiles, databases) copy consistently.
# WSL part: NOT here. WSL distros belong to the user, and SYSTEM cannot start them, so a
# second task "SK Laptop Backup WSL" runs wsl-backup.sh as the user (install-task.ps1).
# The WSL disk image (ext4.vhdx) is excluded here.
# Retention is forget only; prune runs on a trusted server, never on the laptop.
# Never echo the env file; never run with Set-PSDebug -Trace.
param([string]$Profile = "")              # default: every real user profile
$ErrorActionPreference = "Stop"
$Base   = "C:\ProgramData\sk-backup"
$Restic = Join-Path $Base "restic.exe"
$Log    = Join-Path $Base ("logs\backup-" + (Get-Date -Format "yyyyMMdd") + ".log")
New-Item -ItemType Directory -Force -Path (Split-Path $Log) | Out-Null
function Say($m) { "$(Get-Date -Format s) $m" | Tee-Object -FilePath $Log -Append }

Get-Content (Join-Path $Base "restic.env") | ForEach-Object {
  if ($_ -match '^\s*(?:export\s+)?([A-Z0-9_]+)=(.*)$') {
    [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2].Trim().Trim('"').Trim("'"), "Process")
  }
}
$env:RESTIC_CACHE_DIR = Join-Path $Base "cache"
$HostName = $env:COMPUTERNAME.ToLower()

# @( ) so a single profile stays an array (a bare string would be passed to restic letter by letter).
$Paths = @(if ($Profile) { $Profile } else {
  Get-CimInstance Win32_UserProfile | Where-Object { -not $_.Special -and $_.LocalPath -like "C:\Users\*" } | ForEach-Object LocalPath
})
Say "windows backup start: $($Paths -join ', ')"
# PowerShell 5.1: with "Stop", any restic stderr line (a locked-file warning) piped through 2>&1
# becomes a terminating error, so the run would die before rc= and forget. Use Continue from here.
$ErrorActionPreference = "Continue"
# No --one-file-system: restic does not support device IDs on Windows and fails with it.
& $Restic backup --use-fs-snapshot --host $HostName --tag laptop --tag windows `
  --exclude-file (Join-Path $Base "excludes-windows.txt") --exclude-caches `
  $Paths 2>&1 | Tee-Object -FilePath $Log -Append
$winRc = $LASTEXITCODE   # 3 = some files unreadable, snapshot still written
Say "windows backup rc=$winRc"

& $Restic forget --host $HostName --tag windows --keep-daily 14 --keep-weekly 8 --keep-monthly 12 2>&1 | Tee-Object -FilePath $Log -Append
Get-ChildItem (Split-Path $Log) -Filter "backup-*.log" | Where-Object LastWriteTime -lt (Get-Date).AddDays(-30) | Remove-Item -Force
if ($winRc -ne 0 -and $winRc -ne 3) { exit 1 }
exit 0

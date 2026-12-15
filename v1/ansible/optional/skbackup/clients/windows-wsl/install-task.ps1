# install-task.ps1: one-time setup of sk-laptop-backup on a Windows laptop (run as Administrator).
# 1. Downloads restic.exe (pinned version) into C:\ProgramData\sk-backup and checks its SHA-256
#    against the release's SHA256SUMS.
# 2. Locks C:\ProgramData\sk-backup to SYSTEM and Administrators.
# 3. Registers task "SK Laptop Backup": daily at -At, runs as SYSTEM with highest privileges
#    (VSS needs it), runs as soon as possible after a missed start (laptop asleep or away),
#    on battery too, stops after 6 h.
# 4. Registers task "SK Laptop Backup WSL" for the user running this installer: daily at -WslAt
#    and at logon, only while that user is logged on (no stored password), runs wsl-backup.sh
#    in the distro.
# restic.env is created separately from your password manager; this script never writes secrets.
# See README.md in this folder.
param(
  [string]$At = "12:30",
  [string]$WslAt = "13:00",
  [string]$Distro = "Ubuntu",
  [string]$WslUser = "",          # empty: the distro's default user
  [string]$Ver = "0.18.1"
)
$ErrorActionPreference = "Stop"
$Base = "C:\ProgramData\sk-backup"
$Url  = "https://github.com/restic/restic/releases/download/v$Ver/restic_${Ver}_windows_amd64.zip"
New-Item -ItemType Directory -Force -Path $Base, "$Base\logs", "$Base\cache" | Out-Null
$zip = Join-Path $env:TEMP "restic.zip"
# -UseBasicParsing: without it Windows PowerShell 5.1 on a fresh install (IE engine never run)
# stops with an interactive security prompt in the middle of the install.
Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $zip
$sums = (Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/restic/restic/releases/download/v$Ver/SHA256SUMS").Content
$want = ($sums -split "`n" | Where-Object { $_ -match "restic_${Ver}_windows_amd64.zip" }) -replace '\s.*$',''
$have = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
if ($want -ne $have) { throw "restic download checksum mismatch" }
Expand-Archive -Force $zip -DestinationPath $env:TEMP\restic-x
Copy-Item -Force (Get-ChildItem $env:TEMP\restic-x -Filter "restic*.exe" | Select-Object -First 1).FullName (Join-Path $Base "restic.exe")
Copy-Item -Force (Join-Path $PSScriptRoot "sk-laptop-backup.ps1"), (Join-Path $PSScriptRoot "excludes-windows.txt") $Base
icacls $Base /inheritance:r /grant:r "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" | Out-Null

$act = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$Base\sk-laptop-backup.ps1`""
$trg = New-ScheduledTaskTrigger -Daily -At $At
$set = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
         -ExecutionTimeLimit (New-TimeSpan -Hours 6) -RunOnlyIfNetworkAvailable
$pri = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName "SK Laptop Backup" -Action $act -Trigger $trg -Settings $set -Principal $pri -Force | Out-Null

# WSL belongs to the user: SYSTEM cannot start a user's distro, so this task runs as the user.
$me   = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$u    = if ($WslUser) { "-u $WslUser " } else { "" }
$wact = New-ScheduledTaskAction -Execute "wsl.exe" -Argument "-d $Distro $u-- bash -lc ~/.local/bin/wsl-backup.sh"
$wtrg = @((New-ScheduledTaskTrigger -Daily -At $WslAt), (New-ScheduledTaskTrigger -AtLogOn -User $me))
$wset = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
          -ExecutionTimeLimit (New-TimeSpan -Hours 4) -RunOnlyIfNetworkAvailable -MultipleInstances IgnoreNew
$wpri = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive
Register-ScheduledTask -TaskName "SK Laptop Backup WSL" -Action $wact -Trigger $wtrg -Settings $wset -Principal $wpri -Force | Out-Null
Write-Host "Installed. Next: create $Base\restic.env, then run: Start-ScheduledTask 'SK Laptop Backup'"

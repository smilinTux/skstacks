#!/usr/bin/env bash
# wsl-backup.sh: the WSL half of sk-laptop-backup (run by the Windows task "SK Laptop Backup WSL"
# via wsl.exe, as the logged-on user). Backs up $HOME only (WSL /etc is rebuildable) to the same
# restic repository as the Windows half, host <windows-computer-name>-wsl. Env file
# ~/.config/sk-backup/restic.env (mode 600), the same values as the Windows one.
# Retention is forget only; prune runs on a trusted server, never on the laptop.
set -euo pipefail
set -a; . "$HOME/.config/sk-backup/restic.env"; set +a
export RESTIC_CACHE_DIR=${RESTIC_CACHE_DIR:-$HOME/.cache/restic}
# Full path: cmd.exe is often not on PATH in WSL, and the WSL hostname usually equals the
# Windows one, so the fallback keeps the -wsl suffix or WSL snapshots would land on the
# Windows host. WIN_CMD exists for tests only.
CMD=${WIN_CMD:-/mnt/c/Windows/System32/cmd.exe}
H="$("$CMD" /c 'echo %COMPUTERNAME%' 2>/dev/null | tr -d '\r' | tr '[:upper:]' '[:lower:]' || true)"
H="${H:-$(hostname)}-wsl"
restic backup --host "$H" --tag laptop --tag wsl --exclude-caches \
  --exclude "$HOME/.cache" --exclude "**/node_modules" --exclude "**/.venv" \
  --exclude "$HOME/.local/share/Trash" "$HOME"
restic forget --host "$H" --tag wsl --keep-daily 14 --keep-weekly 8 --keep-monthly 12

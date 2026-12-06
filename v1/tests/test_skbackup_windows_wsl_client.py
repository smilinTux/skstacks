"""The skbackup Windows-with-WSL client pattern (v1/ansible/optional/skbackup/clients/windows-wsl).

The PowerShell scripts cannot run here, so their fixes from a real install are pinned as text
(each one broke a run on Windows PowerShell 5.1 or restic on Windows). The bash parts run for
real against a local restic repository: wsl-backup.sh names the host <computer>-wsl (and keeps
the suffix on the fallback), and laptop-backup-check reports OK, STALE and ERROR and alerts.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

CLIENT = Path(__file__).resolve().parents[1] / "ansible/optional/skbackup/clients/windows-wsl"
WSL = CLIENT / "wsl-backup.sh"
CHECK = CLIENT / "laptop-backup-check"
needs_restic = pytest.mark.skipif(shutil.which("restic") is None, reason="restic not installed")


def code(path: Path) -> str:
    """The file without comment lines, so a fix is pinned in code, not only explained."""
    return "\n".join(l for l in path.read_text().splitlines() if not l.lstrip().startswith("#"))


def test_files_exist():
    names = {p.name for p in CLIENT.iterdir()}
    assert names >= {"README.md", "install-task.ps1", "sk-laptop-backup.ps1", "wsl-backup.sh",
                     "excludes-windows.txt", "laptop-backup-check"}


@pytest.mark.parametrize("name", ["install-task.ps1", "sk-laptop-backup.ps1", "excludes-windows.txt"])
def test_windows_files_are_ascii(name):
    """Windows PowerShell 5.1 reads a BOM-less script as the ANSI code page: a non-ASCII
    character (a typographic dash or quote) can break parsing on the laptop."""
    (CLIENT / name).read_bytes().decode("ascii")


def test_fix_continue_before_restic():
    """Fix 1: "Stop" plus 2>&1 turns a restic stderr warning (a locked file) into a
    terminating error, so the run dies before rc= and forget."""
    src = code(CLIENT / "sk-laptop-backup.ps1")
    cont = src.index('$ErrorActionPreference = "Continue"')
    assert src.index('$ErrorActionPreference = "Stop"') < cont < src.index("& $Restic backup")


def test_fix_paths_stay_an_array():
    """Fix 2: a single profile as a bare string is splatted to restic letter by letter."""
    src = code(CLIENT / "sk-laptop-backup.ps1")
    assert re.search(r"\$Paths = @\(", src)
    assert "@Paths" not in src
    assert re.search(r"^\s*\$Paths 2>&1", src, re.M)


def test_fix_no_one_file_system_on_windows():
    """Fix 3: restic on Windows fails with "Device IDs are not supported"."""
    assert "--one-file-system" not in code(CLIENT / "sk-laptop-backup.ps1")


def test_fix_cmd_exe_by_full_path():
    """Fix 4: cmd.exe is often not on PATH in WSL."""
    assert "/mnt/c/Windows/System32/cmd.exe" in code(WSL)


def test_fix_use_basic_parsing():
    """Fix 5: a fresh Windows prompts interactively without -UseBasicParsing."""
    calls = re.findall(r"Invoke-WebRequest[^\n]*", code(CLIENT / "install-task.ps1"))
    assert len(calls) == 2 and all("-UseBasicParsing" in c for c in calls)


def test_windows_part_uses_vss_and_forget_only():
    src = code(CLIENT / "sk-laptop-backup.ps1")
    assert "--use-fs-snapshot" in src
    assert "--keep-daily 14 --keep-weekly 8 --keep-monthly 12" in src
    for path in (CLIENT / "sk-laptop-backup.ps1", WSL):
        assert "prune" not in code(path), f"{path.name}: prune belongs on the server, not the laptop"


def test_installer_task_settings():
    src = code(CLIENT / "install-task.ps1")
    assert src.count("-StartWhenAvailable") == 2 and src.count("-AllowStartIfOnBatteries") == 2
    assert '-UserId "SYSTEM"' in src and "-AtLogOn" in src
    assert '"SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F"' in src and "/inheritance:r" in src
    assert "if ($want -ne $have) { throw" in src


def test_excludes_skip_the_wsl_disk_image():
    lines = (CLIENT / "excludes-windows.txt").read_text().splitlines()
    assert "**\\*.vhdx" in lines and "**\\AppData\\Local\\Temp" in lines


@pytest.mark.parametrize("script", [WSL, CHECK], ids=lambda p: p.name)
def test_bash_parses_and_is_executable(script):
    assert os.access(script, os.X_OK)
    proc = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")
def test_shellcheck_clean():
    proc = subprocess.run(["shellcheck", "-s", "bash", "-e", "SC1090,SC1091", str(WSL), str(CHECK)],
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr


# --- real restic runs -------------------------------------------------------------------------

@pytest.fixture
def repo(tmp_path):
    env = {**os.environ, "RESTIC_REPOSITORY": str(tmp_path / "repo"), "RESTIC_PASSWORD": "test-only-password",
           "RESTIC_CACHE_DIR": str(tmp_path / "cache")}
    subprocess.run(["restic", "init"], env=env, check=True, capture_output=True)
    return env


def restic(env, *args):
    return subprocess.run(["restic", *args], env=env, check=True, capture_output=True, text=True).stdout


def wsl_home(tmp_path, env):
    home = tmp_path / "home"
    (home / ".config/sk-backup").mkdir(parents=True)
    (home / ".cache").mkdir()
    (home / "notes.txt").write_text("keep me\n")
    (home / ".cache/junk").write_text("skip me\n")
    (home / ".config/sk-backup/restic.env").write_text(
        f"RESTIC_REPOSITORY={env['RESTIC_REPOSITORY']}\nRESTIC_PASSWORD={env['RESTIC_PASSWORD']}\n")
    return home


def run_wsl(home, win_cmd, env):
    run_env = {k: v for k, v in env.items() if not k.startswith("RESTIC_")}
    run_env.update(HOME=str(home), WIN_CMD=str(win_cmd), RESTIC_CACHE_DIR=env["RESTIC_CACHE_DIR"])
    return subprocess.run(["bash", str(WSL)], env=run_env, capture_output=True, text=True)


@needs_restic
def test_wsl_backup_names_host_after_windows_computer(tmp_path, repo):
    home = wsl_home(tmp_path, repo)
    fake_cmd = tmp_path / "cmd.exe"
    fake_cmd.write_text("#!/bin/sh\nprintf 'EXAMPLE-LAPTOP\\r\\n'\n")
    fake_cmd.chmod(0o755)
    proc = run_wsl(home, fake_cmd, repo)
    assert proc.returncode == 0, proc.stderr
    snaps = json.loads(restic(repo, "snapshots", "--json"))
    assert [s["hostname"] for s in snaps] == ["example-laptop-wsl"]
    assert sorted(snaps[0]["tags"]) == ["laptop", "wsl"]
    files = restic(repo, "ls", "latest")
    assert "notes.txt" in files and "junk" not in files


@needs_restic
def test_wsl_backup_fallback_keeps_wsl_suffix(tmp_path, repo):
    """No cmd.exe at all (interop off): the run still works, and the WSL snapshots never
    land on the Windows host name."""
    home = wsl_home(tmp_path, repo)
    proc = run_wsl(home, tmp_path / "missing-cmd.exe", repo)
    assert proc.returncode == 0, proc.stderr
    hostname = subprocess.run(["hostname"], capture_output=True, text=True, check=True).stdout.strip()
    assert [s["hostname"] for s in json.loads(restic(repo, "snapshots", "--json"))] == [f"{hostname}-wsl"]


def run_check(tmp_path, repo, hosts, **extra):
    conf = tmp_path / "conf"
    conf.mkdir(exist_ok=True)
    (conf / "example-laptop.env").write_text(
        f"RESTIC_REPOSITORY={repo['RESTIC_REPOSITORY']}\nRESTIC_PASSWORD={extra.pop('password', repo['RESTIC_PASSWORD'])}\n"
        f'CHECK_HOSTS="{hosts}"\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith("RESTIC_")}
    env.update(CONF_DIR=str(conf), RESTIC_CACHE_DIR=repo["RESTIC_CACHE_DIR"], **extra)
    return subprocess.run(["bash", str(CHECK)], env=env, capture_output=True, text=True)


@needs_restic
def test_check_ok_stale_and_missing(tmp_path, repo):
    data = tmp_path / "data"
    data.mkdir()
    (data / "f").write_text("x")
    restic(repo, "backup", "--host", "fresh", str(data))
    restic(repo, "backup", "--host", "old", "--time", "2020-01-01 00:00:00", str(data))
    log = tmp_path / "alerts.log"
    fake_alert = tmp_path / "alert"
    fake_alert.write_text(f'#!/bin/sh\necho "$*" >> {log}\n')
    fake_alert.chmod(0o755)

    proc = run_check(tmp_path, repo, "fresh old absent", ALERT=str(fake_alert))
    assert proc.returncode == 1, proc.stderr
    lines = proc.stdout.splitlines()
    assert lines[0] == "OK fresh 0h"
    assert re.fullmatch(r"STALE old \d+h", lines[1])
    assert lines[2] == "STALE absent missing"
    alerts = log.read_text().splitlines()
    assert alerts[0].startswith("-g laptop-backup/fresh --resolve")
    assert alerts[1].startswith("-l warn -g laptop-backup/old --title Laptop backup stale: old")
    assert alerts[2].startswith("-l warn -g laptop-backup/absent")

    proc = run_check(tmp_path, repo, "fresh")
    assert (proc.returncode, proc.stdout) == (0, "OK fresh 0h\n")


@needs_restic
def test_check_unreadable_repository_is_an_error(tmp_path, repo):
    proc = run_check(tmp_path, repo, "fresh", password="wrong-password")
    assert proc.returncode == 1
    assert proc.stdout == "ERROR fresh repository unreadable\n"


def test_check_with_nothing_to_check_fails(tmp_path):
    (tmp_path / "empty").mkdir()
    env = {**os.environ, "CONF_DIR": str(tmp_path / "empty")}
    proc = subprocess.run(["bash", str(CHECK)], env=env, capture_output=True, text=True)
    assert proc.returncode == 2 and "no readable repository env files" in proc.stderr

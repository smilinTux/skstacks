"""ansible-vault wrapper: plaintext goes over stdin, the password only as a
file path, so no secret is ever on a command line.

The binary is the controller venv's (`<instance>/.sk-estate/venv/bin/ansible-vault`)
when it exists, else the first on PATH.
"""
from __future__ import annotations

import os
import secrets as _secrets
import shutil
import subprocess
from pathlib import Path

import yaml

from . import EXIT_DATA, EXIT_UNSUPPORTED, EstateError, scrubbed_env


def find_binary(instance: Path | None = None) -> str:
    if instance is not None:
        venv = Path(instance) / ".sk-estate" / "venv" / "bin" / "ansible-vault"
        if venv.exists():
            return str(venv)
    found = shutil.which("ansible-vault")
    if not found:
        raise EstateError("ansible-vault not found", EXIT_UNSUPPORTED,
                          "run `sk-estate init` (it builds the controller venv) or install ansible-core")
    return found


class Vault:
    def __init__(self, password_file: Path, binary: str):
        self.password_file = Path(password_file)
        self.binary = binary

    def _run(self, args: list[str], stdin: str | None = None) -> str:
        res = subprocess.run(
            [self.binary, *args, "--vault-password-file", str(self.password_file)],
            input=stdin, capture_output=True, text=True, timeout=120, env=scrubbed_env(),
        )
        if res.returncode != 0:
            # stderr from ansible-vault never carries the plaintext
            raise EstateError(f"ansible-vault {args[0]} failed: {res.stderr.strip()[:300]}")
        return res.stdout

    def encrypt_text(self, plaintext: str, dest: Path) -> None:
        dest = Path(dest)
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        try:
            self._run(["encrypt", "--output", str(tmp), "-"], stdin=plaintext)
            os.chmod(tmp, 0o600)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)

    def view_text(self, path: Path) -> str:
        return self._run(["view", str(path)])

    def load_yaml(self, path: Path) -> dict:
        try:
            data = yaml.safe_load(self.view_text(path))
        except yaml.YAMLError:
            # the parser's message quotes the offending line, which may be a secret
            raise EstateError(f"{Path(path).name} is not valid YAML", EXIT_DATA,
                              "fix the file with ansible-vault edit") from None
        return data if isinstance(data, dict) else {}

    def write_if_changed(self, dest: Path, plaintext: str) -> bool:
        """Encrypt `plaintext` to `dest` unless it already decrypts to the same text."""
        dest = Path(dest)
        if dest.exists():
            try:
                if self.view_text(dest) == plaintext:
                    os.chmod(dest, 0o600)
                    return False
            except EstateError:
                raise EstateError(f"cannot decrypt {dest}: wrong vault password file?",
                                  next_action="restore the vault password file this instance was created with")
        self.encrypt_text(plaintext, dest)
        return True


def is_encrypted(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(14) == b"$ANSIBLE_VAULT"
    except OSError:
        return False


def ensure_password_file(path: Path, vaults_exist: bool) -> bool:
    """Create the vault password file (root 0600) if absent. Returns True if created.

    Never creates a new password when vault files already exist (that would
    lock the instance out of its own secrets)."""
    path = Path(path)
    if path.is_symlink():
        raise EstateError(f"vault password file {path} is a symlink", EXIT_DATA,
                          "use a regular file (root, mode 0600)")
    if path.exists():
        os.chmod(path, 0o600)
        return False
    if vaults_exist:
        raise EstateError(
            f"vault password file {path} is missing but the instance already has vault files",
            next_action="restore the file from your backup; a new password cannot decrypt them",
        )
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(_secrets.token_urlsafe(48) + "\n")
    return True

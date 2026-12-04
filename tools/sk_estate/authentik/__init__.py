"""Scripts that run inside Authentik (`ak shell`), shipped as text."""
from __future__ import annotations

from pathlib import Path

HERE = Path(__file__).resolve().parent


def admin_script() -> str:
    return (HERE / "add_admin.py").read_text()


def outpost_script() -> str:
    return (HERE / "outpost_host.py").read_text()

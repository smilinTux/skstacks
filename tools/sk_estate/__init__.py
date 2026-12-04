"""sk-estate: the SKStacks Starter Estate tool (DESIGN section 4.7).

This package holds the exit codes and the one error type every module shares.
The subcommands live in cli.py's registry; see tools/README.md (## sk-estate).
"""
from __future__ import annotations

TOOL = "sk-estate"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 64
EXIT_DATA = 65
EXIT_UNSUPPORTED = 69
EXIT_INTERNAL = 70
EXIT_TRY_LATER = 75
EXIT_NOT_ROOT = 77
EXIT_NO_INSTANCE = 78

APT_HINT = "apt-get install -y git python3-venv python3-yaml"


import os
import re

_SECRET_ENV = re.compile(r"^SK_ESTATE_.*(TOKEN|KEY|PASSWORD|SECRET)", re.I)


def scrubbed_env() -> dict[str, str]:
    """The environment for child processes (git, pip, ansible): no SK_ESTATE_* secret variables."""
    return {k: v for k, v in os.environ.items() if not _SECRET_ENV.match(k)}


class EstateError(Exception):
    """An expected failure: carries the exit code and what to do next.

    Messages never contain a secret value; name the key or file instead.
    """

    def __init__(self, message: str, code: int = EXIT_FAILED, next_action: str | None = None):
        super().__init__(message)
        self.code = code
        self.next_action = next_action

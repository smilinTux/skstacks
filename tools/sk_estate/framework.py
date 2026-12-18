"""Where the framework lives, and how to load its skapp validator.

The root is `SK_ESTATE_FRAMEWORK_ROOT` when set (tests, odd layouts), else the
checkout this tool sits in: `Path(__file__).resolve().parents[2]`. In an
instance, sk-estate runs from `<instance>/framework/tools/`, so that is the
`framework/` submodule at `framework_ref`, the same tree the playbooks run.
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

from . import EXIT_UNSUPPORTED, EstateError

TAG_RE = re.compile(r"^skstacks-v\d+\.\d+\.\d+$")
APP_SCHEMA_REL = Path("v1/ansible/optional/skapp/app_schema.py")


def framework_root() -> Path:
    env = os.environ.get("SK_ESTATE_FRAMEWORK_ROOT")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2]


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=20
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


def running_tag(root: Path | None = None) -> str | None:
    """The released tag the framework checkout is exactly at, else None."""
    tag = _git(root or framework_root(), "describe", "--tags", "--exact-match", "--match", "skstacks-v*")
    return tag if tag and TAG_RE.match(tag) else None


def framework_version(root: Path | None = None) -> str:
    """The tag, or `<tag>-N-g<sha>`, or a short commit; 'unknown' outside git."""
    return _git(root or framework_root(), "describe", "--tags", "--always", "--match", "skstacks-v*") or "unknown"


def load_app_schema(root: Path | None = None) -> ModuleType:
    """Load v1/ansible/optional/skapp/app_schema.py by file path (DESIGN 4.5).

    Fails cleanly (EstateError, exit 69) when the framework predates the skapp
    role or the module lacks the two functions sk-estate calls.
    """
    root = root or framework_root()
    path = root / APP_SCHEMA_REL
    if not path.is_file():
        raise EstateError(
            f"the framework at {root} has no {APP_SCHEMA_REL} (the skapp role is missing)",
            EXIT_UNSUPPORTED,
            "pin a framework release that includes the skapp role (framework_ref in estate.yml)",
        )
    spec = importlib.util.spec_from_file_location("skstacks_app_schema", path)
    if spec is None or spec.loader is None:
        raise EstateError(f"cannot load {path}", EXIT_UNSUPPORTED)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses and typing look the module up by name
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # a broken module is a framework problem, not ours
        sys.modules.pop(spec.name, None)
        raise EstateError(
            f"{path} failed to import: {type(exc).__name__}: {exc}", EXIT_UNSUPPORTED
        ) from exc
    for fn in ("validate", "effective_visibility"):
        if not callable(getattr(module, fn, None)):
            raise EstateError(f"{path} does not define {fn}()", EXIT_UNSUPPORTED)
    return module


def effective_visibility(schema: ModuleType, visibility, tailnet_only: bool, cidrs, swarm_pool: str = ""):
    """`schema.effective_visibility` with the Docker ranges the estate will have.

    sk-estate checks app files before Docker is installed, so it passes the ranges it plans
    (the framework overlay block, the Swarm pool from `swarm.default_addr_pool` or Swarm's
    default, Docker's built-in bridge pools). The deploy play checks again against the real
    ranges it reads on the node. A framework that predates the live-range check has no
    `planned_docker_nets` and gets the old call, so a pinned older release behaves as it did.
    """
    planned = getattr(schema, "planned_docker_nets", None)
    if not callable(planned):
        return schema.effective_visibility(visibility, tailnet_only, cidrs)
    return schema.effective_visibility(visibility, tailnet_only, cidrs, planned(swarm_pool))

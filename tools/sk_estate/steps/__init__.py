"""The ordered `up` steps (DESIGN 4.7). `build_steps()` is the one list; ids are the CLI's `--only`/`--from` values."""
from __future__ import annotations

from .base import Step


def build_steps() -> list[Step]:
    from .final import Verify
    from .host import Controller, DataDir, Docker, HostPackages, Preflight, Render, Swarm
    from .stacks import Apps, Door, Edge, EdgeFinal, Firewall, Gate, GateAdmin, Shield, Tailnet

    return [Preflight(), HostPackages(), Controller(), Render(), Docker(), Swarm(), DataDir(), Tailnet(),
            Firewall(), Edge(), Shield(), Gate(), GateAdmin(), EdgeFinal(), Door(), Apps(), Verify()]


STEP_IDS = ("preflight", "host.packages", "controller", "render", "docker", "swarm", "datadir", "tailnet",
            "firewall", "edge", "shield", "gate", "gate.admin", "edge.final", "door", "apps", "verify")

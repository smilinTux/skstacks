"""pytest plugin: run one shard of the collected tests (CI only).

Loaded with `-p ci_shard` (PYTHONPATH=.github/pytest) and driven by
CI_SHARD="<index>/<count>", e.g. "0/4". Each test goes to the shard picked by
a stable hash of its node id, so the split is the same on every run and every
worker, and a test added or removed moves no other test. Without CI_SHARD the
plugin does nothing.
"""
import os
import zlib


def pytest_collection_modifyitems(config, items):
    spec = os.environ.get("CI_SHARD", "").strip()
    if not spec:
        return
    index, count = (int(x) for x in spec.split("/"))
    if not 0 <= index < count:
        raise ValueError(f"CI_SHARD={spec}: index must be in 0..{count - 1}")
    keep, drop = [], []
    for item in items:
        (keep if zlib.crc32(item.nodeid.encode()) % count == index else drop).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
    items[:] = keep

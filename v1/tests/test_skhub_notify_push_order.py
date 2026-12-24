"""notify_push base_endpoint must be set before the fatal self-test runs.

The self-test reports "no push server configured" until base_endpoint exists,
and notify_push:setup only sets it when its own test passes. With the endpoint
task after the self-test, a first install failed the play on every fresh hub.
"""
from pathlib import Path

import yaml

PLAY = Path(__file__).resolve().parents[1] / "ansible/optional/skhub/deploy_skhub-dev.yml"


def _task_names():
    names = []
    for play in yaml.safe_load(PLAY.read_text()):
        for key in ("pre_tasks", "tasks", "post_tasks"):
            names += [t.get("name", "") for t in play.get(key) or []]
    return names


def test_endpoint_configured_before_self_test():
    names = _task_names()
    endpoint = names.index("Configure notify_push endpoint in Nextcloud")
    selftest = names.index("Verify notify_push self-test passes (fails the play)")
    assert endpoint < selftest

"""notify_push base_endpoint must be set before the fatal self-test runs.

The self-test reports "no push server configured" until base_endpoint exists,
and notify_push:setup only sets it when its own test passes. With the endpoint
task after the self-test, a first install failed the play on every fresh hub.
"""
from pathlib import Path

import yaml

PLAYS = sorted((Path(__file__).resolve().parents[1] / "ansible/optional/skhub").glob("deploy_skhub-*.yml"))


def _task_names(path):
    names = []
    for play in yaml.safe_load(path.read_text()):
        for key in ("pre_tasks", "tasks", "post_tasks"):
            names += [t.get("name", "") for t in play.get(key) or []]
    return names


def test_endpoint_configured_before_self_test():
    assert len(PLAYS) == 3
    for path in PLAYS:
        names = _task_names(path)
        endpoint = names.index("Configure notify_push endpoint in Nextcloud")
        selftest = names.index("Verify notify_push self-test passes (fails the play)")
        assert endpoint < selftest, path.name


def _task(path, name):
    for play in yaml.safe_load(path.read_text()):
        for t in play.get("tasks") or []:
            if t.get("name") == name:
                return t
    raise AssertionError(name)


def test_self_test_fatal_by_default_with_an_opt_out():
    for path in PLAYS:
        _check_opt_out(path)


def _check_opt_out(path):
    t = _task(path, "Verify notify_push self-test passes (fails the play)")
    knob = t["vars"]["_notify_push_selftest_fatal"]
    assert "skhub.notify_push_selftest_fatal | default(true)" in knob
    assert t["failed_when"].startswith("_notify_push_selftest_fatal and ")
    warn = _task(path, "Warn that the notify_push self-test failed (skhub.notify_push_selftest_fatal is false)")
    assert "notify_push_selftest.rc != 0" in warn["when"]

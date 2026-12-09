"""A failed framework fetch or checkout fails loudly and leaves estate.yml and framework/ untouched.

Real temporary git repos: an upstream, a shallow bare mirror of it, and an instance whose
`framework/` submodule points at the mirror. The shallow mirror then takes a new tag as a
disconnected commit, so the instance's shallow checkout has git reject the tag while exiting 0.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import sk_estate_testkit as kit  # noqa: E402
from sk_estate import EstateError, answers, instance  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="git not installed")

OLD, NEW = "skstacks-v1.0.0", "skstacks-v1.0.1"


def git(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def world(tmp_path, monkeypatch):
    kit.install_fake_vault(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_VAULT_LOG", str(tmp_path / "vault.log"))
    for k, v in (("GIT_CONFIG_COUNT", "1"), ("GIT_CONFIG_KEY_0", "protocol.file.allow"),
                 ("GIT_CONFIG_VALUE_0", "always"), ("GIT_AUTHOR_NAME", "test"), ("GIT_COMMITTER_NAME", "test"),
                 ("GIT_AUTHOR_EMAIL", "test@example.test"), ("GIT_COMMITTER_EMAIL", "test@example.test")):
        monkeypatch.setenv(k, v)
    up = tmp_path / "up"
    up.mkdir()
    git("init", "-q", "-b", "main", cwd=up)
    (up / "a.txt").write_text("1")
    git("add", ".", cwd=up)
    git("commit", "-qm", "one", cwd=up)
    git("tag", OLD, cwd=up)
    mirror = tmp_path / "mirror.git"
    git("clone", "-q", "--bare", "--depth", "1", f"file://{up}", str(mirror))
    hooks = kit.hooks(instance.GitOps())
    hooks.framework_url = f"file://{mirror}"
    inst = tmp_path / "estate"
    ans = answers.load(kit.write_answers(tmp_path), env={})
    instance.init_instance(inst, ans, OLD, hooks=hooks)
    # make the instance checkout shallow, as a depth-1 mirror clone leaves it
    fw = inst / "framework"
    git("fetch", "-q", "--depth", "1", "origin", f"refs/tags/{OLD}:refs/tags/{OLD}", cwd=fw)
    return type("W", (), dict(tmp=tmp_path, up=up, mirror=mirror, hooks=hooks, inst=inst, fw=fw, ans=ans))


def advance_upstream_disconnected(w):
    (w.up / "a.txt").write_text("2")
    git("commit", "-qam", "two", cwd=w.up)
    git("tag", NEW, cwd=w.up)
    git("-C", str(w.mirror), "fetch", "-q", "--depth", "1", f"file://{w.up}", f"refs/tags/{NEW}:refs/tags/{NEW}")


def snapshot(w):
    return (w.inst / "estate.yml").read_bytes(), git("-C", str(w.fw), "rev-parse", "HEAD")


def update(w, ref):
    return instance.init_instance(w.inst, w.ans, ref, update=True, hooks=w.hooks)


def test_rejected_tag_fetch_fails_at_the_fetch_and_leaves_estate_yml_alone(world):
    advance_upstream_disconnected(world)
    before = snapshot(world)
    with pytest.raises(EstateError) as exc:
        update(world, NEW)
    msg = str(exc.value)
    assert f"refs/tags/{NEW}" in msg and "fetching" in msg and "mirror.git" in msg
    assert "checkout" not in msg and "--detach" not in msg
    assert "not reachable from the remote" in exc.value.next_action
    assert snapshot(world) == before  # estate.yml byte-identical, old checkout HEAD unchanged


def test_unknown_tag_fails_at_the_fetch_with_estate_yml_unchanged(world):
    before = snapshot(world)
    with pytest.raises(EstateError) as exc:
        update(world, "skstacks-v9.9.9")
    assert "refs/tags/skstacks-v9.9.9" in str(exc.value) and "--detach" not in str(exc.value)
    assert snapshot(world) == before


def test_credentials_in_the_remote_url_never_reach_the_message(world):
    for url in ("https://user:s3cret@example.invalid/x.git", "https://u:p@ss@example.invalid/x.git"):
        git("-C", str(world.fw), "remote", "set-url", "origin", url)
        with pytest.raises(EstateError) as exc:
            update(world, NEW)
        text = str(exc.value) + str(exc.value.next_action)
        assert "s3cret" not in text and "user:" not in text and "u:p" not in text and "ss@" not in text
        assert "example.invalid/x.git" in text


def test_a_failed_pin_leaves_secrets_vault_byte_identical_after_a_token_rotation(world):
    sec = world.inst / "secrets.vault.yml"
    before = (sec.read_bytes(), snapshot(world))
    (world.tmp / "cf-token").write_text("rotated-token-not-real\n")
    ans = answers.load(kit.write_answers(world.tmp), env={})
    with pytest.raises(EstateError):
        instance.init_instance(world.inst, ans, "skstacks-v9.9.9", update=True, hooks=world.hooks)
    assert (sec.read_bytes(), snapshot(world)) == before


def test_the_hint_names_the_shallow_remedy(world):
    advance_upstream_disconnected(world)
    with pytest.raises(EstateError) as exc:
        update(world, NEW)
    assert "unshallow" in exc.value.next_action


def test_the_hint_matches_the_cause_when_git_fails_but_the_ref_resolves(world):
    git("-C", str(world.fw), "remote", "set-url", "origin", f"file://{world.tmp}/gone.git")
    with pytest.raises(EstateError) as exc:
        instance.GitOps()._fetch_tag(world.fw, OLD)
    assert "resolves locally" in str(exc.value) and "not reachable" not in exc.value.next_action


def test_a_fresh_init_that_fails_at_checkout_can_be_rerun_after_the_tag_is_fixed(world):
    bad = "skstacks-v1.0.2"
    git("tag", bad, "HEAD^{tree}", cwd=world.up)  # a tag that is not a commit: checkout fails
    git("-C", str(world.mirror), "fetch", "-q", f"file://{world.up}", f"refs/tags/{bad}:refs/tags/{bad}")
    inst2 = world.tmp / "estate2"
    ans = answers.load(kit.write_answers(world.tmp), env={})
    with pytest.raises(EstateError):
        instance.init_instance(inst2, ans, bad, hooks=world.hooks)
    assert not (inst2 / "estate.yml").exists()
    git("tag", "-f", bad, "main", cwd=world.up)
    git("-C", str(world.mirror), "fetch", "-q", "--force", f"file://{world.up}", f"+refs/tags/{bad}:refs/tags/{bad}")
    git("-C", str(inst2 / "framework"), "tag", "-d", bad)  # drop the stale local copy of the bad tag
    instance.init_instance(inst2, ans, bad, hooks=world.hooks)  # not refused as a foreign directory
    assert f"framework_ref: {bad}" in (inst2 / "estate.yml").read_text()


def test_happy_path_pins_then_writes(world):
    (world.up / "a.txt").write_text("2")
    git("commit", "-qam", "two", cwd=world.up)
    git("tag", NEW, cwd=world.up)
    git("-C", str(world.mirror), "fetch", "-q", f"file://{world.up}", f"refs/tags/{NEW}:refs/tags/{NEW}")
    rep = update(world, NEW)
    assert git("-C", str(world.fw), "describe", "--tags", "--exact-match") == NEW
    assert f"framework_ref: {NEW}" in (world.inst / "estate.yml").read_text()
    assert next(s for s in rep.steps if s["id"] == "framework")["changed"] is True


def test_checkout_failure_after_a_good_fetch_leaves_estate_yml_alone(world, monkeypatch):
    (world.up / "a.txt").write_text("2")
    git("commit", "-qam", "two", cwd=world.up)
    git("tag", NEW, cwd=world.up)
    git("-C", str(world.mirror), "fetch", "-q", f"file://{world.up}", f"refs/tags/{NEW}:refs/tags/{NEW}")
    before = snapshot(world)
    (world.fw / "a.txt").write_text("dirty")  # a local change the checkout refuses to overwrite
    with pytest.raises(EstateError) as exc:
        update(world, NEW)
    assert f"checkout of refs/tags/{NEW} failed" in str(exc.value)
    (world.fw / "a.txt").write_text("1")
    assert snapshot(world) == before


def test_a_fresh_init_that_cannot_pin_writes_no_estate_yml(tmp_path, world):
    inst2 = tmp_path / "estate2"
    ans = answers.load(kit.write_answers(tmp_path), env={})
    with pytest.raises(EstateError):
        instance.init_instance(inst2, ans, "skstacks-v9.9.9", hooks=world.hooks)
    assert not (inst2 / "estate.yml").exists()

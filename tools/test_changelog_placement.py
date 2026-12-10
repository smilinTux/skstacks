"""tools/changelog_placement.py on a throwaway git repo."""
import pytest
import subprocess
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parent / "changelog_placement.py"

BASE = """# Changelog

## Unreleased

- one

## skstacks-v1.0.1 - 2026-01-02

- fix a

## skstacks-v1.0.0 - 2026-01-01

- first
"""


def repo(tmp_path, new, tag=None):
    def git(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "CHANGELOG.md").write_text(BASE)
    git("add", "."); git("commit", "-qm", "base")
    if tag:
        git("tag", tag)
    git("checkout", "-qb", "pr")
    (tmp_path / "CHANGELOG.md").write_text(new)
    git("commit", "-qam", "pr")
    return subprocess.run([sys.executable, str(TOOL), "main"], cwd=tmp_path, capture_output=True, text=True)


def test_addition_in_top_section_passes(tmp_path):
    r = repo(tmp_path, BASE.replace("- one\n", "- one\n- two\n"))
    assert r.returncode == 0, r.stdout + r.stderr


def test_addition_under_a_tagged_release_fails(tmp_path):
    r = repo(tmp_path, BASE.replace("- fix a\n", "- fix a\n- sneaked in\n"))
    assert r.returncode == 1
    assert "skstacks-v1.0.1" in r.stdout


def test_moving_old_lines_up_passes(tmp_path):
    new = BASE.replace("- one\n", "- one\n- fix a\n").replace("\n- fix a\n\n## skstacks-v1.0.0", "\n\n## skstacks-v1.0.0")
    r = repo(tmp_path, new)
    assert r.returncode == 0, r.stdout + r.stderr


def test_new_release_heading_on_top_passes(tmp_path):
    new = BASE.replace("## Unreleased\n\n- one\n", "## skstacks-v1.0.2 - 2026-01-03\n\n- one\n- two\n")
    r = repo(tmp_path, new)
    assert r.returncode == 0, r.stdout + r.stderr


def test_blank_lines_below_are_ignored(tmp_path):
    r = repo(tmp_path, BASE.replace("- first\n", "- first\n\n"))
    assert r.returncode == 0, r.stdout + r.stderr


TAGGED_TOP = BASE.replace("## Unreleased\n\n- one\n\n", "")


def test_addition_under_a_tagged_top_section_fails(tmp_path):
    """The #474 case: the top heading was tagged without the new notes."""
    r = repo(tmp_path, TAGGED_TOP.replace("- fix a\n", "- fix a\n- late note\n"), tag="skstacks-v1.0.1")
    assert r.returncode == 1 and "skstacks-v1.0.1" in r.stdout


def test_untagged_top_release_section_accepts_additions(tmp_path):
    r = repo(tmp_path, TAGGED_TOP.replace("- fix a\n", "- fix a\n- note\n"))
    assert r.returncode == 0, r.stdout + r.stderr


def test_fresh_unreleased_above_a_tagged_top_passes(tmp_path):
    new = TAGGED_TOP.replace("## skstacks-v1.0.1", "## Unreleased\n\n- new\n\n## skstacks-v1.0.1", 1)
    r = repo(tmp_path, new, tag="skstacks-v1.0.1")
    assert r.returncode == 0, r.stdout + r.stderr


def test_splitting_a_tagged_top_section_passes(tmp_path):
    """The #529 case: a note landed under the tagged top heading after the tag; the
    release PR puts a new heading above it and re-adds the old heading below it."""
    new = TAGGED_TOP.replace("## skstacks-v1.0.1 - 2026-01-02\n\n- fix a\n",
                             "## skstacks-v1.0.2 - 2026-01-03\n\n- fix a\n\n## skstacks-v1.0.1 - 2026-01-02\n\n- older\n", 1)
    r = repo(tmp_path, new, tag="skstacks-v1.0.1")
    assert r.returncode == 1 and "skstacks-v1.0.1" in r.stdout  # "- older" is a real new note below
    new_ok = TAGGED_TOP.replace("## skstacks-v1.0.1 - 2026-01-02\n\n- fix a\n",
                                "## skstacks-v1.0.2 - 2026-01-03\n\n- fix a\n- two\n\n## skstacks-v1.0.1 - 2026-01-02\n", 1)
    r2 = repo(tmp_path / "b", new_ok, tag="skstacks-v1.0.1") if (tmp_path / "b").mkdir() is None else None
    assert r2.returncode == 0, r2.stdout + r2.stderr


class Fake:
    """Offline stand-in for the GitHub API: one PR, its timeline, and this workflow's runs.

    A run is a timestamp (a run of the current head on the PR's own repo and branch) or a dict
    overriding head_sha, head_repository.full_name or head_branch.
    """

    def __init__(self, labeled=("2026-01-01T12:00:00Z",), runs=("2026-01-01T11:00:00Z",),
                 head="h1", has_label=True, forced=()):
        self.labeled, self.runs, self.head, self.has_label = labeled, runs, head, has_label
        self.forced = forced
        self.paths = []

    def run(self, r):
        r = {"created_at": r} if isinstance(r, str) else dict(r)
        return {"head_sha": self.head, "head_branch": "b",
                "head_repository": {"full_name": "o/r"}, **r}

    def __call__(self, path):
        self.paths.append(path)
        if "page=2" in path:
            return []
        if path.startswith("pulls/"):
            return {"head": {"sha": self.head, "ref": "b", "repo": {"full_name": "o/r"}},
                    "labels": [{"name": "changelog-edit-released"}] if self.has_label else []}
        if path.startswith("issues/"):
            return ([{"event": "labeled", "created_at": t, "label": {"name": "changelog-edit-released"}}
                     for t in self.labeled]
                    + [{"event": "head_ref_force_pushed", "created_at": t} for t in self.forced]
                    + [{"event": "labeled", "created_at": "2099-01-01T00:00:00Z", "label": {"name": "bug"}}])
        if path.startswith("actions/workflows/changelog.yml/runs"):
            assert "event=pull_request" in path and "head_sha" not in path and "branch=b" in path
            return {"workflow_runs": [self.run(r) for r in self.runs]}
        raise AssertionError(path)


class Result:
    def __init__(self, returncode, stdout, stderr):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def run_label(tmp_path, new, label, api=None, mode="true", event_head="",
              expect_lookup_error=False):
    """label=False runs the script as a subprocess with no override env, like a run without the
    label; label=True runs main() in-process with the fake API and the override env set."""
    import contextlib, io, os
    def git(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "CHANGELOG.md").write_text(BASE)
    git("add", "."); git("commit", "-qm", "base")
    git("checkout", "-qb", "pr")
    (tmp_path / "CHANGELOG.md").write_text(new)
    git("commit", "-qam", "pr")
    if not label:
        return subprocess.run([sys.executable, str(TOOL), "main"], cwd=tmp_path, capture_output=True, text=True)
    sys.path.insert(0, str(TOOL.parent))
    import changelog_placement as cp
    env = {"CHANGELOG_ALLOW_RELEASED_EDITS": mode, "CHANGELOG_PR_NUMBER": "7",
           "CHANGELOG_EVENT_HEAD_SHA": event_head}
    old_env, old_cwd = dict(os.environ), os.getcwd()
    out, err = io.StringIO(), io.StringIO()
    os.environ.update(env)
    os.chdir(tmp_path)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cp.main(["x", "main"], api=api or Fake())
    finally:
        os.chdir(old_cwd)
        os.environ.clear(); os.environ.update(old_env)
    if not expect_lookup_error:
        # A Fake API bug (KeyError, TypeError) is caught and exits 1 like an absent label, so an
        # exit-code check alone would pass for the wrong reason.
        assert "label lookup failed" not in err.getvalue(), err.getvalue()
    return Result(rc, out.getvalue(), err.getvalue())


RELEASED_EDIT = BASE.replace("- fix a\n", "- fix a reworded\n- fix a extra\n")


def test_released_edit_fails_without_label(tmp_path):
    r = run_label(tmp_path, RELEASED_EDIT, label=False)
    assert r.returncode == 1 and "waving through" not in r.stdout


def test_released_edit_passes_with_label_and_lists_hunks(tmp_path):
    new = RELEASED_EDIT.replace("- first\n", "- first\n- first extra\n")
    r = run_label(tmp_path, new, label=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "waving through 3 added" in r.stdout
    assert "under '## skstacks-v1.0.1 - 2026-01-02': lines 9-10, +2 -1" in r.stdout
    assert "under '## skstacks-v1.0.0 - 2026-01-01': lines 15-15, +1 -0" in r.stdout


def test_label_still_passes_top_section_addition(tmp_path):
    r = run_label(tmp_path, BASE.replace("- one\n", "- one\n- two\n"), label=True)
    assert r.returncode == 0 and "waving through" not in r.stdout


def test_label_changes_nothing_without_released_edits(tmp_path):
    new = BASE.replace("- one\n", "- one\n- two\n")
    a = run_label(tmp_path / "a", new, label=False) if (tmp_path / "a").mkdir() is None else None
    b = run_label(tmp_path / "b", new, label=True) if (tmp_path / "b").mkdir() is None else None
    assert (a.returncode, a.stdout, a.stderr) == (b.returncode, b.stdout, b.stderr)


def test_only_released_headings_are_waived():
    sys.path.insert(0, str(TOOL.parent))
    import changelog_placement as cp
    assert cp.is_released("skstacks-v1.0.1 - 2026-01-02") and not cp.is_released("Unreleased")


def test_plus_plus_line_is_not_taken_for_a_file_header(tmp_path):
    r = repo(tmp_path, BASE.replace("- fix a\n", "- fix a\n++ sneaked\n"))
    assert r.returncode == 1 and "skstacks-v1.0.1" in r.stdout


def test_plus_plus_line_does_not_skew_later_line_numbers(tmp_path):
    new = BASE.replace("- one\n", "- one\n++ two\n- three\n")
    r = repo(tmp_path, new)
    assert r.returncode == 0, r.stdout + r.stderr
    r2 = repo(tmp_path / "b", BASE.replace("- first\n", "- first\n++ x\n- y\n")) if (tmp_path / "b").mkdir() is None else None
    assert r2.returncode == 1 and r2.stdout.count("skstacks-v1.0.0") == 2


PREAMBLE = BASE.replace("# Changelog\n", "# Changelog\n\nstray preamble note\n", 1)


def test_preamble_addition_fails_without_label(tmp_path):
    r = run_label(tmp_path, PREAMBLE, label=False)
    assert r.returncode == 1 and "above the first '## ' heading" in r.stdout


def test_preamble_addition_is_not_waived_by_label(tmp_path):
    r = run_label(tmp_path, PREAMBLE, label=True)
    assert r.returncode == 1 and "waving through" not in r.stdout


def test_label_does_not_waive_a_mix_of_preamble_and_released(tmp_path):
    r = run_label(tmp_path, PREAMBLE.replace("- fix a\n", "- fix a\n- more\n"), label=True)
    assert r.returncode == 1


def test_only_an_exact_unreleased_first_word_is_unreleased():
    sys.path.insert(0, str(TOOL.parent))
    import changelog_placement as cp
    for name in ("unreleased", "Unreleased-notes", "unreleased-notes", "UNRELEASED", "skstacks-v1.0.1"):
        assert cp.is_released(name), name
    assert not cp.is_released("Unreleased") and not cp.is_released("Unreleased (next)")
    assert not cp.is_released(None)


def test_label_writes_step_summary_and_notice(tmp_path):
    import os
    summary = tmp_path / "summary.md"
    old = os.environ.get("GITHUB_STEP_SUMMARY")
    os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
    try:
        r = run_label(tmp_path / "w", RELEASED_EDIT, label=True) if (tmp_path / "w").mkdir() is None else None
    finally:
        if old is None:
            del os.environ["GITHUB_STEP_SUMMARY"]
    assert r.returncode == 0
    assert "::notice::changelog-edit-released waved through 2 added line(s)" in r.stdout
    assert "skstacks-v1.0.1" in summary.read_text()


MSG = "changelog-edit-released was applied before the latest push; re-apply it after reviewing the printed hunks"


def test_label_applied_after_the_head_push_passes(tmp_path):
    r = run_label(tmp_path, RELEASED_EDIT, label=True, api=Fake())
    assert r.returncode == 0 and "waving through" in r.stdout and MSG not in r.stdout


def test_label_applied_before_a_later_push_fails_with_the_message(tmp_path):
    # the head's earliest run (its push) is newer than the label
    r = run_label(tmp_path, RELEASED_EDIT, label=True, api=Fake(runs=("2026-01-01T13:00:00Z",)))
    assert r.returncode == 1 and MSG in r.stdout and MSG in r.stderr and "waving through" not in r.stdout


def test_label_in_the_same_second_as_the_push_is_stale(tmp_path):
    r = run_label(tmp_path, RELEASED_EDIT, label=True, api=Fake(runs=("2026-01-01T12:00:00Z",)))
    assert r.returncode == 1 and MSG in r.stdout


def test_relabeling_after_the_push_passes_again(tmp_path):
    api = Fake(labeled=("2026-01-01T10:00:00Z", "2026-01-01T14:00:00Z"), runs=("2026-01-01T11:00:00Z", "2026-01-01T15:00:00Z"))
    assert run_label(tmp_path, RELEASED_EDIT, label=True, api=api).returncode == 0


def test_no_run_for_the_head_is_no_proof(tmp_path):
    r = run_label(tmp_path, RELEASED_EDIT, label=True, api=Fake(runs=()))
    assert r.returncode == 1 and MSG in r.stdout


def test_run_from_an_older_head_is_stale(tmp_path):
    r = run_label(tmp_path, RELEASED_EDIT, label=True, api=Fake(head="h2"), event_head="h1")
    assert r.returncode == 1 and MSG in r.stdout


def test_merge_group_lookup_passes_and_fails_like_the_pr_run(tmp_path):
    ok = run_label(tmp_path / "a", RELEASED_EDIT, label=True, mode="lookup", api=Fake()) if (tmp_path / "a").mkdir() is None else None
    assert ok.returncode == 0 and "waving through" in ok.stdout
    bad = run_label(tmp_path / "b", RELEASED_EDIT, label=True, mode="lookup",
                    api=Fake(runs=("2026-01-01T13:00:00Z",))) if (tmp_path / "b").mkdir() is None else None
    assert bad.returncode == 1 and MSG in bad.stdout


def test_merge_group_without_the_label_fails_as_before(tmp_path):
    r = run_label(tmp_path, RELEASED_EDIT, label=True, mode="lookup", api=Fake(has_label=False))
    assert r.returncode == 1 and MSG not in r.stdout and "skstacks-v1.0.1" in r.stdout


def test_label_state_true_but_label_gone_from_the_pr_fails(tmp_path):
    r = run_label(tmp_path, RELEASED_EDIT, label=True, api=Fake(has_label=False))
    assert r.returncode == 1 and "waving through" not in r.stdout


def test_merge_group_top_section_addition_needs_no_lookup(tmp_path):
    api = Fake()
    r = run_label(tmp_path, BASE.replace("- one\n", "- one\n- two\n"), label=True, mode="lookup", api=api)
    assert r.returncode == 0 and api.paths == []


def test_pages_follows_pagination():
    sys.path.insert(0, str(TOOL.parent))
    import changelog_placement as cp
    calls = []
    def api(path):
        calls.append(path)
        return [{"i": i} for i in range(100)] if path.endswith("page=1") else [{"i": 100}]
    assert len(cp.pages(api, "x?a=1")) == 101 and len(calls) == 2


def test_force_push_back_to_an_earlier_sha_is_stale(tmp_path):
    """Push X (T0), push Y (T1), label (T2), force-push back to X (T3): X was never reviewed."""
    runs = ("2026-01-01T10:00:00Z", {"created_at": "2026-01-01T11:00:00Z", "head_sha": "hY"},
            "2026-01-01T13:00:00Z")
    r = run_label(tmp_path, RELEASED_EDIT, label=True,
                  api=Fake(labeled=("2026-01-01T12:00:00Z",), runs=runs))
    assert r.returncode == 1 and MSG in r.stdout


def test_decoy_runs_of_the_same_sha_elsewhere_do_not_count(tmp_path):
    other = ({"created_at": "2026-01-01T09:00:00Z", "head_repository": {"full_name": "fork/r"}},
             {"created_at": "2026-01-01T09:30:00Z", "head_branch": "other"})
    r = run_label(tmp_path, RELEASED_EDIT, label=True,
                  api=Fake(labeled=("2026-01-01T12:00:00Z",), runs=other + ("2026-01-01T13:00:00Z",)))
    assert r.returncode == 1 and MSG in r.stdout
    # with only decoys and no run of its own, there is no proof either
    r2 = run_label(tmp_path / "b", RELEASED_EDIT, label=True, api=Fake(runs=other)) \
        if (tmp_path / "b").mkdir() is None else None
    assert r2.returncode == 1


def test_label_must_be_newer_than_the_last_force_push(tmp_path):
    r = run_label(tmp_path, RELEASED_EDIT, label=True, api=Fake(forced=("2026-01-01T12:30:00Z",)))
    assert r.returncode == 1 and MSG in r.stdout
    r2 = run_label(tmp_path / "b", RELEASED_EDIT, label=True, api=Fake(forced=("2026-01-01T11:30:00Z",))) \
        if (tmp_path / "b").mkdir() is None else None
    assert r2.returncode == 0


def test_later_runs_of_the_same_head_do_not_move_the_push_time(tmp_path):
    """A `labeled` run of the same head, created after the label, extends the streak."""
    runs = ("2026-01-01T11:00:00Z", "2026-01-01T12:00:01Z")
    assert run_label(tmp_path, RELEASED_EDIT, label=True, api=Fake(runs=runs)).returncode == 0


def test_workflow_has_no_paths_filter_and_stable_job_name():
    wf = (TOOL.parents[1] / ".github/workflows/changelog.yml").read_text()
    assert "paths:" not in wf and "\n  placement:\n" in wf and "merge_group:" in wf


class FullTimeline(Fake):
    """Every timeline page is full, so pages() would have to cut off the newest events."""

    def __call__(self, path):
        if path.startswith("issues/"):
            self.paths.append(path)
            return [{"event": "commented", "created_at": "2026-01-01T00:00:00Z"}] * 100
        return super().__call__(path)


def test_a_truncated_timeline_is_stale(tmp_path):
    """A force-push event past the last page must not be missed silently: fail closed."""
    api = FullTimeline()
    r = run_label(tmp_path, RELEASED_EDIT, label=True, api=api)
    assert r.returncode == 1 and MSG in r.stdout
    sys.path.insert(0, str(TOOL.parent))
    import changelog_placement as cp
    assert sum(p.startswith("issues/") for p in api.paths) == cp.MAX_PAGES


def test_pages_raises_when_the_last_page_is_full():
    sys.path.insert(0, str(TOOL.parent))
    import changelog_placement as cp
    with pytest.raises(cp.Truncated):
        cp.pages(lambda path: [{}] * 100, "x")


def test_an_api_error_fails_closed_with_a_one_line_reason(tmp_path):
    import urllib.error
    def broken(path):
        raise urllib.error.URLError("unreachable")
    r = run_label(tmp_path, RELEASED_EDIT, label=True, api=broken,
                  expect_lookup_error=True)
    assert r.returncode == 1 and "waving through" not in r.stdout
    assert "label lookup failed (URLError)" in r.stderr and "Traceback" not in r.stderr


def test_an_incomplete_read_fails_closed_with_a_one_line_reason(tmp_path):
    import http.client
    def broken(path):
        raise http.client.IncompleteRead(b"par", 10)
    r = run_label(tmp_path, RELEASED_EDIT, label=True, api=broken, expect_lookup_error=True)
    assert r.returncode == 1 and "waving through" not in r.stdout
    assert "label lookup failed (IncompleteRead)" in r.stderr and "Traceback" not in r.stderr

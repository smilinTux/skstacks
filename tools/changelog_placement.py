#!/usr/bin/env python3
"""Fail when a change adds CHANGELOG.md lines under a release that is already tagged.

A PR's release notes belong in the topmost section (`## Unreleased` or the
release being cut), and that section must not name a release that is already
tagged: after a tag, new notes start a fresh `## Unreleased` on top. Twice in v2.26.30, notes landed under an older heading
(#474 under v2.26.29, #410 under v2.26.27): that heading's tag never shipped
them, and the gate reads the topmost heading. Deleting or moving old lines is
fine (a release-notes PR does that); only additions are checked.

A maintainer who must deliberately edit released entries (a reword) puts the PR label
`changelog-edit-released` on it. The workflow then sets CHANGELOG_ALLOW_RELEASED_EDITS=true (a
pull_request run) or `lookup` (a merge_group run, which carries no labels) and CHANGELOG_PR_NUMBER.
The check still runs in full, prints every hunk it waves through, and passes only when each
violation sits under a released heading AND the label was applied after the PR's current head was
pushed (see label_is_fresh). The only override in this script is that label.

Usage: changelog_placement.py <base-ref> [file]   (exit 1 on a misplaced line)
"""
import os
import re
import http.client
import json
import subprocess
import sys
import urllib.parse
import urllib.request

HEADING = re.compile(r"^## (\S+)")
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def diff_hunks(base, path):
    """One dict per hunk of `git diff base...HEAD`: start, new line numbers added, removed count, text."""
    diff = subprocess.run(
        ["git", "diff", "--unified=0", f"{base}...HEAD", "--", path],
        check=True, capture_output=True, text=True,
    ).stdout
    hunks, line = [], 0
    for row in diff.splitlines():
        m = HUNK.match(row)
        if m:
            line = int(m.group(1))
            hunks.append({"start": line, "added": [], "removed": 0, "text": []})
        elif not hunks:
            continue  # `--- a/..` / `+++ b/..` headers exist only before the first `@@`
        elif row.startswith("+"):
            hunks[-1]["added"].append(line)
            hunks[-1]["text"].append(row)
            line += 1
        elif row.startswith("-"):
            hunks[-1]["removed"] += 1
            hunks[-1]["text"].append(row)
    return hunks


def added_lines(base, path):
    """New-file line numbers of every added line, from `git diff base...HEAD`."""
    return [n for h in diff_hunks(base, path) for n in h["added"]]


def is_released(heading):
    """Every section whose first word is not exactly `Unreleased` (case-sensitive) names a release.

    `None` is the preamble above the first `## ` heading: never a release, never waivable.
    """
    return heading is not None and heading.split()[0] != "Unreleased"


LABEL = "changelog-edit-released"
STALE = (f"{LABEL} was applied before the latest push; "
         "re-apply it after reviewing the printed hunks")


def github_api(path):
    """GET one API page for $GITHUB_REPOSITORY (read-only; the workflow grants read permissions only)."""
    req = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/{path}",
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                 "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


class Truncated(Exception):
    """A list endpoint had more items than pages() reads; the caller must fail closed."""


MAX_PAGES = 20


def pages(api, path):
    """Every item of a paginated list endpoint (`workflow_runs` is unwrapped).

    Raises Truncated when the last allowed page is full: the timeline is oldest first, so a cut
    would drop exactly the newest force-push events, and a partial answer must not read as fresh.
    """
    out, page = [], 1
    sep = "&" if "?" in path else "?"
    while True:
        data = api(f"{path}{sep}per_page=100&page={page}")
        if isinstance(data, dict):
            data = data.get("workflow_runs", [])
        out += data
        if len(data) < 100:
            return out
        if page >= MAX_PAGES:
            raise Truncated(path.split("?")[0])
        page += 1


def label_is_fresh(api, pr, event_head=""):
    """'fresh', 'stale' or 'absent': was the label applied after the PR's current head was pushed?

    A commit's author and committer dates are set by the pusher and can be forged, and the
    timeline has no event for an ordinary push. The server-stamped push time used instead comes
    from this workflow's own `pull_request` runs, which GitHub creates when a head is pushed:
    keep only the runs of THIS PR's head repository and branch (a SHA also runs for other PRs,
    forks and branches), sort them by creation time, take the newest unbroken streak of runs
    whose head_sha is the current head, and use the first run of that streak as the push time.
    A SHA that was the head earlier, then replaced, then force-pushed back starts a new streak,
    so an old run of it cannot predate the label. The label must also be newer than the newest
    `head_ref_force_pushed` event. No run for the head means no proof: stale. A SHA's content
    is not an argument here: the label means "reviewed while this head was current".
    """
    p = api(f"pulls/{pr}")
    head = p["head"]["sha"]
    if event_head and event_head != head:
        return "stale"  # the checked-out merge ref predates a newer push
    if LABEL not in [lb["name"] for lb in p.get("labels", [])]:
        return "absent"
    try:
        events = pages(api, f"issues/{pr}/timeline")
    except Truncated:
        return "stale"
    labeled = [e["created_at"] for e in events
               if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == LABEL]
    if not labeled:
        return "absent"
    repo = ((p["head"].get("repo") or {}).get("full_name"))
    branch = p["head"].get("ref")
    if not repo or not branch:
        return "stale"
    try:
        runs = pages(api, "actions/workflows/changelog.yml/runs?event=pull_request&branch="
                          + urllib.parse.quote(branch, safe=""))
    except Truncated:
        return "stale"
    runs = sorted((r for r in runs
                   if (r.get("head_repository") or {}).get("full_name") == repo
                   and r.get("head_branch") == branch),
                  key=lambda r: (r["created_at"], r.get("id", 0)))
    push = None
    for r in reversed(runs):
        if r.get("head_sha") != head:
            break
        push = r["created_at"]
    if push is None:
        return "stale"
    forced = [e["created_at"] for e in events if e.get("event") == "head_ref_force_pushed"]
    # ISO 8601 UTC timestamps compare correctly as strings; strictly later, ties are stale.
    label = max(labeled)
    return "fresh" if label > push and (not forced or label > max(forced)) else "stale"


def tag_exists(name):
    return subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{name}"],
                          capture_output=True).returncode == 0


def misplaced(text, added, tagged=tag_exists):
    """(line, heading) for each added non-blank line outside an untagged top section.

    heading is None for a line above the first `## ` heading (the preamble).
    """
    lines = text.splitlines()
    section = {}  # line number -> index of the `## ` section it sits in (0 = top)
    idx, heading, names = -1, None, {}
    for n, row in enumerate(lines, 1):
        m = HEADING.match(row)
        if m:
            idx += 1
            heading = row[3:].strip()
            names[idx] = heading
        section[n] = idx
    top_tagged = 0 in names and tagged(names[0].split()[0])
    bad = []
    for n in added:
        sec = section.get(n, -1)
        if n > len(lines) or HEADING.match(lines[n - 1]):
            # A `## ` heading line carries no notes: a release PR that splits the top
            # section re-adds the older heading below the new one (#529).
            continue
        if lines[n - 1].strip() and (sec < 0 or sec > 0 or (sec == 0 and top_tagged)):
            bad.append((n, names.get(sec)))  # None: above the first `## ` heading
    return bad


def waved_through(path, hunks, bad):
    """Label `changelog-edit-released` is set: list each hunk with a released-section edit, pass."""
    heading_of = dict(bad)
    print(f"{path}: label changelog-edit-released is set; waving through {len(bad)} added "
          "line(s) under released headings:")
    summary = [f"### changelog-edit-released: {len(bad)} added line(s) waved through", ""]
    for h in hunks:
        hit = [n for n in h["added"] if n in heading_of]
        if not hit:
            continue
        headings = list(dict.fromkeys(heading_of[n] for n in hit))
        end = h["start"] + max(len(h["added"]), 1) - 1
        head = (f"under '## {', '.join(headings)}': lines {h['start']}-{end}, "
                f"+{len(h['added'])} -{h['removed']}")
        print(f"  {head}")
        summary += [f"- {head}", "", "```diff", *h["text"], "```", ""]
        for row in h["text"]:
            print(f"    {row}")
    print(f"::notice::changelog-edit-released waved through {len(bad)} added line(s) under released headings")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("\n".join(summary) + "\n")
    return 0


def main(argv, api=None):
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    base, path = argv[1], (argv[2] if len(argv) > 2 else "CHANGELOG.md")
    text = open(path, encoding="utf-8").read()
    hunks = diff_hunks(base, path)
    bad = misplaced(text, [n for h in hunks for n in h["added"]])
    stale = False
    mode = os.environ.get("CHANGELOG_ALLOW_RELEASED_EDITS")
    if bad and mode in ("true", "lookup") and all(is_released(heading) for _, heading in bad):
        pr = os.environ.get("CHANGELOG_PR_NUMBER", "")
        state = "absent"
        if pr.isdigit():
            try:
                state = label_is_fresh(api or github_api, pr,
                                       os.environ.get("CHANGELOG_EVENT_HEAD_SHA", ""))
            except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
                # urllib's URLError/HTTPError are OSErrors; IncompleteRead is an HTTPException.
                # Fail closed with a one-line reason.
                print(f"{LABEL}: label lookup failed ({type(exc).__name__}); treating it as absent",
                      file=sys.stderr)
                state = "absent"
        if state == "fresh":
            return waved_through(path, hunks, bad)
        stale = state == "stale"
    for n, heading in bad[:20]:
        if heading is None:
            print(f"{path}:{n}: added above the first '## ' heading, which is not a notes section")
        else:
            print(f"{path}:{n}: added under '## {heading}', which is not an untagged top section")
    if bad:
        if stale:
            print(STALE)
            print(STALE, file=sys.stderr)
        print(f"{len(bad)} added line(s) below the top section. Put new notes in the topmost "
              "untagged '## ' section (Unreleased or the release being cut).", file=sys.stderr)
        return 1
    print(f"{path}: every added line is in the top section")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

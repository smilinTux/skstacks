# Contributing to SKStacks

SKStacks is the public framework: roles, playbooks and modules that private instance repos pin.
Anything in this repo is public, so commits, PRs, tests and docs carry no hostnames, IPs, estate
names or secrets ([AGENTS.md](./AGENTS.md) has the full rule set for humans and agents alike).

## Branches and commits

- Never commit to `main`. Branch from a fresh `origin/main` (`fix/...`, `feat/...`, `docs/...`,
  `ci/...`, `chore/...`), commit early and push before long test runs.
- Conventional commit subjects (`fix(skgit): ...`). A `Co-Authored-By` trailer names the agent that
  actually did the work, or is left out.
- No em or en dashes anywhere: commas, parentheses, colons or a new sentence instead.

## Tests

Every behavior change arrives with tests that fail without it ([docs/testing.md](./docs/testing.md)):

```bash
python -m pytest -q v1/tests v2/platform/swarm/tests v2/platform/k3d/tests   # framework tests
python v1/tests/render/render_playbooks.py                                    # render gate
python -m pytest -q tools                                                      # repo tooling
```

A full release is gated separately: a fresh full run of the skstack06 test cluster against the
exact commit that gets tagged (the release flow in [AGENTS.md](./AGENTS.md)).

## CHANGELOG

Every behavior change adds a bullet with an **Instance action** line to the topmost section of
[CHANGELOG.md](./CHANGELOG.md): `## Unreleased`, or the release being cut. Never add under a release
that is already tagged; after a tag, start a fresh `## Unreleased` on top. The `changelog
placement` check (`tools/changelog_placement.py`) fails a PR that adds lines anywhere else. Moving
or deleting old lines is allowed.

To deliberately edit released entries (a reword), a maintainer adds the PR label
`changelog-edit-released`. The check still runs, prints every hunk it waves through (heading, line
range, added and removed counts; also in the job summary), and fails anything else. Lines added
above the first `## ` heading can never be waived; changing that takes a reviewed CI change to the
script. The label is the only override inside the script, but the workflow and script run from the
PR head, so a PR that edits them is reviewed as a CI change. Anyone with triage access can apply
the label.

The label counts only if it was applied after the PR's current head commit was pushed. The script
takes the push time from this workflow's own `pull_request` runs for the PR's head repository and
branch (server stamped; commit dates are set by the pusher and not trusted), and also requires the
label to be newer than the last force-push. After every later push, review the printed hunks and
re-apply the label (remove it, add it again); until then the check fails with "re-apply it after
reviewing the printed hunks". Add or remove the label rather than re-running an old run: a re-run
reuses the labels of the original event.

The same job (`placement`) runs on every PR (it passes at once when CHANGELOG.md is untouched) and
in the merge queue, where there are no labels, so it looks the PR up and applies the same rules.
The queue diff against its base must hold no released-section edit unless the PR qualifies. Queue a
labelled PR alone: the lookup covers only the last PR of a queue group, so PRs batched behind it
may be ejected. The check is not a required status check until a maintainer adds `placement` to
branch protection; until then it does not by itself block a merge.

## Merging: the merge queue

`main` is protected by a merge queue, squash only.

1. Open the PR and wait for its checks. Read every check, not only the required one: `scan` is
   required; the framework tests are advisory but a red one is not merged.
2. Queue it with "Merge when ready" in the UI, or from a shell:
   `gh api graphql -f query='mutation{enqueuePullRequest(input:{pullRequestId:"<PR node id>"}){mergeQueueEntry{position}}}'`
   (the node id is `gh pr view <N> --json id --jq .id`). `gh pr merge <N> --squash` only works
   once the repository allows auto-merge, which it does not today: gh queues through auto-merge.
   Do not pass `--admin`; that bypasses the queue.
3. The queue builds a merge commit on top of `main` plus every PR ahead of it and runs `scan` and
   the framework tests on that commit (`merge_group` event). Green, it lands; red, the PR leaves
   the queue and the ones behind it are re-tested without it.

Why: with "require branches to be up to date", every merge put every other open PR behind `main`,
and each needed a fresh full CI run (25 to 60 minutes) before it could merge, often more than once.
The queue tests each combined state once.

## Review

A PR from an agent is reviewed by someone other than its author: check `git log origin/main..HEAD`,
the diff, and the CI result yourself, never the author's summary alone.

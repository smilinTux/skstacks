# skwrit: matter engine worker

| | |
|---|---|
| **Status** | `built` |
| **Pick** | In-house: the skwrit engine (private repository), deployed as a per-site image |
| **Runner-up** | docassemble |
| **Role** | [`v1/ansible/optional/skwrit`](../../v1/ansible/optional/skwrit/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

The worker that turns a taught process into finished paperwork: drafting
with quality gates, an independent reviewer pass, release, and publishing
into Nextcloud ([skhub](./skhub.md)) with a re-download check. [skflow](./skflow.md)
(Windmill) orchestrates it; this role only runs the worker image. It
replaces drafting by hand from templates and copy-paste.

## Why in-house

Nothing off the shelf combines the parts this job needs: process packs as
data, LLM drafting held to gates, a second reviewer that can block release,
and publishing that is verified by fetching the result back. The closest
open project, **docassemble** (MIT, guided interviews that assemble
documents from templates, v1.10.16), is strong at structured interviews and
templates but has no gated LLM drafting or review step, and would bring its
own server, database and UI to run. Generic agent frameworks have the
drafting but none of the gates, release or publishing.

The framework part stays small and generic: the play refuses an image
without a digest, references secrets by name only, and never templates a
secret value. The engine and its packs live in a private repository because
the packs are site-specific.

## Weaknesses

- Ours to maintain, with a bus factor of the people who know the engine.
- The image is built per site; the framework cannot test it end to end.
- Its state volume and some render assets are created by hand (see the role
  README).

## When we would switch

If docassemble or a similar open project gains gated, reviewable LLM drafting
and verified publishing, compare it again. Until then this stays in-house.

## Sources

- docassemble (MIT): https://github.com/jhpyle/docassemble and https://docassemble.org/
- Role design and prerequisites: [skwrit README](../../v1/ansible/optional/skwrit/README.md)

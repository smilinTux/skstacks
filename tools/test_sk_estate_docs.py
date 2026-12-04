"""The docs show real commands.

`docs/starter-estate/QUICKSTART.md` and the "Starter Estate: agent runbook" section of the
repo's `AGENTS.md` show `sk-estate <command> [--flags]` lines. This test pulls every one out
of code blocks and inline code and checks it against the real argparse parser in
`tools/sk_estate/cli.py`: the command (and sub-command) must exist, every flag must belong to
that command, and the line must parse. Rename or remove a flag and a doc that still shows it
fails here.
"""
from __future__ import annotations

import io
import json
import re
import shlex
import sys
from contextlib import redirect_stderr
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import sk_estate  # noqa: E402
from sk_estate import cli  # noqa: E402

QUICKSTART = ROOT / "docs" / "starter-estate" / "QUICKSTART.md"
AGENTS = ROOT / "AGENTS.md"
RUNBOOK_HEADING = "## Starter Estate: agent runbook"

# `sk-estate` as a command word: after start, whitespace or a path slash (tools/sk-estate),
# followed by whitespace. `/etc/sk-estate/x`, `.sk-estate/` and `SK_ESTATE` do not match.
INVOCATION = re.compile(r"(?:^|(?<=[\s/]))sk-estate(?=\s)")
OPERATORS = {"|", "||", "&&", ";", ">", ">>", "<", "<<", "2>", "2>&1", "&"}
FENCE = re.compile(r"^(\s*)```")
INLINE = re.compile(r"`([^`\n]+)`")


# ----------------------------------------------------------------- extraction --

def runbook_section(text: str) -> str:
    start = text.index(RUNBOOK_HEADING)
    nxt = re.search(r"^## ", text[start + len(RUNBOOK_HEADING):], re.M)
    end = start + len(RUNBOOK_HEADING) + nxt.start() if nxt else len(text)
    return text[start:end]


def code_snippets(text: str) -> list[str]:
    """Every fenced code line (backslash continuations joined) and every inline code span."""
    out: list[str] = []
    in_fence = False
    pending = ""
    for line in text.splitlines():
        if FENCE.match(line):
            in_fence = not in_fence
            pending = ""
            continue
        if in_fence:
            joined = (pending + line.strip()) if pending else line.strip()
            if joined.endswith("\\"):
                pending = joined[:-1].rstrip() + " "
                continue
            pending = ""
            out.append(joined)
        else:
            out.extend(m.group(1) for m in INLINE.finditer(line))
    return out


def invocations(text: str) -> list[list[str]]:
    """Token lists, one per `sk-estate ...` found in code, cut at the first shell operator."""
    found: list[list[str]] = []
    for snippet in code_snippets(text):
        for m in INVOCATION.finditer(snippet):
            rest = snippet[m.end():]
            try:
                tokens = shlex.split(rest)
            except ValueError:
                tokens = rest.split()
            cut: list[str] = []
            for tok in tokens:
                if tok in OPERATORS or tok.startswith(("#", ">", "2>")):
                    break
                cut.append(tok)
            if cut:  # a bare `sk-estate` (as in "sk-estate means ...") names no command
                found.append(cut)
    return found


# ------------------------------------------------------------------ checking --

def _subparsers(parser):
    for action in parser._actions:  # noqa: SLF001 (argparse has no public way to list them)
        if hasattr(action, "choices") and isinstance(action.choices, dict) and action.dest != "help":
            return action.choices
    return {}


def _normalise(tok: str) -> str:
    tok = tok.strip("[]")
    tok = re.sub(r"\.\.\.$", "", tok)
    return tok


def check(tokens: list[str]) -> list[str]:
    """Problems with one documented invocation (an empty list means it is real)."""
    toks = [t for t in (_normalise(t) for t in tokens) if t]
    if not toks:
        return []
    parser = cli.build_parser()
    problems: list[str] = []
    line = "sk-estate " + " ".join(tokens)

    # walk to the (sub)command parser
    node = parser
    path: list[str] = []
    i = 0
    while True:
        choices = _subparsers(node)
        if not choices or i >= len(toks) or toks[i].startswith("-"):
            break
        word = toks[i]
        if word not in choices:
            if not path:
                return [f"{line}: no such command {word!r} (have: {', '.join(sorted(choices))})"]
            break  # a positional of the command (an app name, a variable), not a sub-command
        node = choices[word]
        path.append(word)
        i += 1
    if not path:
        return [f"{line}: names no command"]
    # a command that needs a sub-command must have one
    if _subparsers(node) and i >= len(toks):
        problems.append(f"{line}: {' '.join(path)} needs one of {', '.join(sorted(_subparsers(node)))}")

    # every flag must exist on this command's parser
    known = set(node._option_string_actions)  # noqa: SLF001
    for tok in toks[i:]:
        if tok.startswith("--"):
            flag = tok.split("=", 1)[0]
            if flag not in known:
                problems.append(f"{line}: {' '.join(path)} has no flag {flag}")
    if problems:
        return problems

    # and the whole line must parse; placeholders (<name>) become plain words
    argv = [re.sub(r"<([^>]*)>", r"\1", t) for t in toks]
    err = io.StringIO()
    try:
        with redirect_stderr(err):
            parser.parse_args(argv)
    except SystemExit as exc:
        problems.append(f"{line}: does not parse (exit {exc.code}): {err.getvalue().strip().splitlines()[-1:]}")
    return problems


def check_text(text: str) -> list[str]:
    problems: list[str] = []
    for toks in invocations(text):
        problems += check(toks)
    return problems


# --------------------------------------------------------------------- tests --

@pytest.fixture(scope="module")
def quickstart() -> str:
    return QUICKSTART.read_text()


@pytest.fixture(scope="module")
def runbook() -> str:
    return runbook_section(AGENTS.read_text())


def command_path(tokens: list[str]) -> str:
    """'app add', 'doctor' ...: the command words of an invocation (first non-flag words)."""
    node = cli.build_parser()
    words: list[str] = []
    for tok in (_normalise(t) for t in tokens):
        choices = _subparsers(node)
        if not choices or tok.startswith("-") or tok not in choices:
            break
        words.append(tok)
        node = choices[tok]
    return " ".join(words)


def test_quickstart_commands_exist(quickstart):
    assert check_text(quickstart) == []


def test_runbook_commands_exist(runbook):
    assert check_text(runbook) == []


def test_every_command_is_shown_somewhere(quickstart, runbook):
    """If the tool grows a command nobody documented, say so (add it to the quickstart)."""
    shown = {command_path(t) for t in invocations(quickstart)}
    real = {name for name in cli.COMMANDS if name != "app"} | {"app add", "app list", "app secret set"}
    assert real <= shown, f"the quickstart never shows: {sorted(real - shown)}"
    # the agent runbook must cover the build path and the app and teardown commands
    in_runbook = {command_path(t) for t in invocations(runbook)}
    assert {"init", "preflight", "up", "doctor", "status", "app add", "app secret set", "down"} <= in_runbook


def test_the_documented_flags_are_the_ones_the_tool_has(quickstart, runbook):
    """Spot checks that mean something: the flags the docs lean on are really defined."""
    flags = {tok.split("=")[0] for toks in invocations(quickstart) + invocations(runbook)
             for tok in toks if tok.startswith("--")}
    assert {"--answers", "--execute", "--from", "--no-outside", "--check", "--image", "--port",
            "--visibility", "--health", "--teardown-cloudflare", "--json"} <= flags
    parser = cli.build_parser()
    up = _subparsers(parser)["up"]
    assert {"--execute", "--only", "--from", "--console"} <= set(up._option_string_actions)  # noqa: SLF001


# ---- the checker itself must be able to fail ---------------------------------

@pytest.mark.parametrize("text, fragment", [
    ("`sk-estate dcotor`", "no such command"),
    ("```\nsudo tools/sk-estate doctor --everything\n```", "no flag --everything"),
    ("```\nsk-estate doctor --execute\n```", "no flag --execute"),            # a flag of another command
    ("`sk-estate up --run`", "no flag --run"),                                # a renamed --execute
    ("`sk-estate app`", "needs one of"),
    ("`sk-estate app add notes --imagee x`", "no flag --imagee"),
    ("`sk-estate app remove notes`", "does not parse"),                        # no such sub-command
    ("`sk-estate reveal password`", "does not parse"),                        # not a valid choice
    ("```\nsk-estate down \\\n  --teardown-cloud\n```", "no flag --teardown-cloud"),  # continuation joined
])
def test_checker_catches_wrong_commands(text, fragment):
    problems = check_text(text)
    assert problems, f"expected a problem in {text!r}"
    assert any(fragment in p for p in problems), problems


@pytest.mark.parametrize("text", [
    "`sk-estate`",                                    # no command named: prose
    "see `/etc/sk-estate/estate.vault-pass`",         # a path, not an invocation
    "`.sk-estate/state.json`",
    "```\nsudo tools/sk-estate up --execute --only edge --only gate\n```",
    "```\nsk-estate doctor --json > \"$OUT\"; echo \"exit $?\"\n```",
    "```\nsk-estate app secret set notes DB_PASSWORD < /root/db-password\n```",
    "```\nprintf %s x | sudo tools/sk-estate app secret set notes DB_PASSWORD\n```",
    "`sk-estate app add NAME --image REF --port N [--visibility V] [--health PATH]`",
    "`sk-estate up --execute [--only STEP]... [--from STEP]`",
    "`sk-estate reveal sso-admin-password`",
])
def test_checker_accepts_real_commands(text):
    assert check_text(text) == []


def test_a_renamed_flag_in_the_tool_fails_the_docs(monkeypatch, quickstart):
    """Rename --teardown-cloudflare in the real definition: the docs that show it must now fail."""
    def renamed(p):
        p.add_argument("--execute", action="store_true")
        p.add_argument("--teardown-cf", action="store_true")

    monkeypatch.setitem(cli.COMMANDS, "down", cli.Command(renamed, cli.COMMANDS["down"].run, help="x"))
    problems = check_text(quickstart)
    assert any("--teardown-cloudflare" in p for p in problems), problems


# ---- what the runbook says about --json and exit codes matches the tool --------

def test_runbook_exit_codes_match_the_tool(runbook):
    codes = {sk_estate.EXIT_OK, sk_estate.EXIT_FAILED, sk_estate.EXIT_USAGE, sk_estate.EXIT_DATA,
             sk_estate.EXIT_UNSUPPORTED, sk_estate.EXIT_INTERNAL, sk_estate.EXIT_TRY_LATER,
             sk_estate.EXIT_NOT_ROOT, sk_estate.EXIT_NO_INSTANCE}
    rows = {int(m.group(1)) for m in re.finditer(r"^\| (\d+) \|", runbook, re.M)}
    assert rows == codes


def test_runbook_json_fields_are_the_fields_the_tool_prints(runbook, capsys):
    import argparse
    res = cli.Result("doctor")
    cli.emit(res, argparse.Namespace(json=True, instance="/srv/estate"))
    obj = json.loads(capsys.readouterr().out)
    documented = ("ok", "exit_code", "summary", "checks", "steps", "needs_human", "next_action")
    for key in documented:
        assert key in obj, f"the tool no longer prints {key!r}"
        assert f"`{key}`" in runbook, f"the runbook no longer mentions {key!r}"
    for status in ("planned", "skipped", "done", "changed", "failed", "pending"):
        assert status in runbook


def test_the_runbook_section_exists_and_is_linked():
    text = AGENTS.read_text()
    assert RUNBOOK_HEADING in text
    assert "docs/starter-estate/QUICKSTART.md" in text
    assert (ROOT / "docs" / "starter-estate" / "QUICKSTART.md").is_file()


# ---- hygiene the docs must keep -------------------------------------------------

DOCS = {"quickstart": QUICKSTART, "agents": AGENTS, "catalog": ROOT / "docs" / "v1-service-catalog.md"}


@pytest.mark.parametrize("name", sorted(DOCS))
def test_no_em_or_en_dashes_in_the_docs_this_card_owns(name):
    text = DOCS[name].read_text()
    if name == "catalog":
        # the catalog predates this card; only the starter roles' own sections are held to it here
        text = "\n".join(re.findall(r"(?ms)^### (?:skapp|skdoor|skhostfw|sktailnet)\n.*?(?=^### |^---$)", text))
    assert not re.search("[\\u2013\\u2014]", text)


def test_no_tailnet_literals_or_real_addresses_in_the_new_docs(quickstart, runbook):
    text = quickstart + runbook
    # the shared tailnet range (RFC 6598) and Tailscale's IPv6 prefix are never written out
    assert not re.search(r"\b100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+", text)
    assert "fd7a:115c:a1e0" not in text
    # the only addresses allowed are the documentation ranges
    for ip in re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text):
        assert ip == "0.0.0.0" or ip.startswith(("192.0.2.", "198.51.100.", "203.0.113.")), ip


def test_the_quickstart_keeps_its_placeholder_and_honest_sections(quickstart):
    for heading in ("## Footprint (measured in the lab)", "## What the kit does not do", "## Not yet proven",
                    "## When a step fails", "## Tear down", "## Add your own app", "## Pick a profile"):
        assert heading in quickstart, heading
    for profile in ("`tunnel`", "`tailnet`", "`direct`"):
        assert profile in quickstart

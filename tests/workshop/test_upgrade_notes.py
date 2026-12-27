"""The upgrade runbook's newest section, `docs/runbooks/upgrades.md`'s `## 0.2.28` (#1810), quotes
what the driver, the bots and the scripts say, and gives commands to paste. Here the lines it
quotes are the code's: printed by it where a call does, and otherwise matched with the strings of
its source. In a quoted span, `…` and a `<placeholder>` stand for any text. Each command it sends
parses with the bots' grammar.

Steps 1 and 2's plan run v0.2.27's code, which no test here can run: its lines are held to this
tree's, which had the same driver and plan helper when the section was written.

The runbooks are private (#773), so the exported suite skips this module; and a release's section
is a record once a later one is written above it, so it is held only while it is the newest."""

import ast
import pathlib
import re
import textwrap

import push_config as pc
import pytest
import trust_fix_remote

from zab import pins
from zab.admin import actions, fileshost, ghtoken, grammar, tagcheck, upgradehelper
from zab.backends import codex

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs" / "runbooks" / "upgrades.md"
if not RUNBOOK.exists():
    pytest.skip("docs/runbooks/ is private: the exported tree has none", allow_module_level=True)
HEAD, SECTION = RUNBOOK.read_text().split("\n## ", 2)[1].split("\n", 1)
if HEAD != "0.2.28":
    pytest.skip(f"the newest section is {HEAD}'s", allow_module_level=True)

#: v0.2.27's public commit, and its tag object there, which the section names
PUBLIC, TAG = "9312cb7dd6f69a6dc8bd9a4d4f9aef92fd40bb62", "2221a7083a85532e64041cd3f3c4c50b252796d2"

#: The section's fenced blocks (their language, their text without its indent), and its prose.
_FENCE = re.compile(r"(?ms)^( *)```(\w*)\n(.*?)^\1```$")
BLOCKS = [(m[2], textwrap.dedent(m[3])) for m in _FENCE.finditer(SECTION)]
PROSE = " ".join(_FENCE.sub("\n", SECTION).split())
SPANS = [a or b for a, b in re.findall(r"``(.+?)``(?!`)|(?<!`)`([^`]+)`(?!`)", PROSE)]
SPANS += [line for _, text in BLOCKS for line in text.splitlines()]


def quoted(line: str) -> bool:
    """Whether a span or a block's line is `line`, its `…` and `<placeholders>` any text."""
    line = " ".join(line.split())
    for span in SPANS:
        span = " ".join(span.split())
        text = re.sub(r"…|<[^<>]+>", "", span).strip()
        if len(text) < min(40, 0.4 * len(line)):
            continue  # mostly placeholders: it would match anything
        pattern = re.sub(r"…|<[^<>]+>", "\0", span)
        if re.fullmatch(re.escape(pattern).replace("\0", ".+?").replace("\\\0", ".+?"), line):
            return True
    return False


def strings(path: str) -> list[re.Pattern[str]]:
    """Each line of the string literals of a source, an f-string's fields any text; not one with
    less than 8 characters of its own."""
    found = set()
    for node in ast.walk(ast.parse((ROOT / path).read_text())):
        if isinstance(node, ast.JoinedStr):
            parts = (v.value if isinstance(v, ast.Constant) else "\0" for v in node.values)
            found.update("".join(map(str, parts)).split("\n"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.update(node.value.split("\n"))
    whole = (line for line in found if len(line.replace("\0", "").strip()) >= 8)
    return [re.compile(".*?".join(map(re.escape, line.split("\0")))) for line in whole]


def says(path: str, words: str) -> bool:
    """Whether a line of those has these words together."""
    return any(re.escape(words) in line.pattern for line in strings(path))


def block(start: str) -> list[str]:
    (text,) = [text for _, text in BLOCKS if text.startswith(start)]
    return text.splitlines()


def test_a_line_that_differs_is_not_quoted():
    """`quoted` itself: a whole line, with nothing before or after it, and no near miss."""
    line = f"files host: zab v0.2.27+{PUBLIC[:12]} · "
    assert quoted(line + "up to date")
    assert not quoted(line + "up to date, too") and not quoted(line + "differs")


def test_the_drivers_lines_are_its_sources():
    """Step 1's blocks, line by line: the driver's own or the export's, a step's name after
    `[2/5] ` or `  2. `; and the three lines of deploy.sh's review."""
    printed = strings("workshop/adminserver/upgrade.py") + strings("tools/publish/export.py")
    left = []
    for line in block("this copy: ") + block("The reviewed diff, ") + block("[2/5] "):
        line = re.sub(r"^\[\d/5\] |^  \d\. |: (to do|every run)$", "", line).strip()
        if not any(p.fullmatch(line) or p.fullmatch(f"  {line}") for p in printed):
            left.append(line)
    assert left.pop(0) == "plan:"
    review, sha, shown, *files = (line for line in left if line != "…")
    assert files[:2] == ["P M pyproject.toml", "P M uv.lock"], files
    deploy = (ROOT / "workshop/adminserver/deploy.sh").read_text().replace("$how", "as shown")
    for line, words in ((review, "The reviewed diff, "), (shown, "The review, as shown, is "),
                        (sha, "SHA-256 "), (sha, "; release tree ")):  # fmt: skip
        assert words in line and words in deploy, line
    assert "(<n> paths of workshop/adminserver/release-paths)" in sha
    # the export's, whose name comes from another string, and the prompt, which ends in a blank
    ended = "Type v0.2.28 to sign it on <first 12 of C> and publish it:"
    assert set(files[2:]) <= {"tests: passed (tests.log)", ended,
                              "manifest: /home/<you>/zab-public/v0.2.28/manifest.txt"}  # fmt: skip


def test_where_the_driver_stops_is_quoted():
    """The refusals that step 1 answers begin as the driver's do."""
    for said in ("not confirmed", "interrupted; run the same command again to go on",
                 "the public main moved since the export, ", " makes no venv with pip, ",
                 "run this again"):  # fmt: skip
        assert says("workshop/adminserver/upgrade.py", said) and said in PROSE, said


def test_the_upgrades_plan_and_result_are_the_helpers():
    """Step 2's plan, line by line, and what its result says of the wheel."""
    key = "ED25519 key SHA256:gTGOWot/5rxMwPKceRsy7CGeDWQMLK/LvuDeq0xzQds"
    old = tagcheck.Tag("v0.2.27", TAG, PUBLIC, "you", key)
    new = tagcheck.Tag("v0.2.28", "b" * 40, "b" * 40, "you", key)
    review = upgradehelper.Review("0" * 64, "1" * 64, 69, ("M pyproject.toml", "M uv.lock"), "")
    source = strings("src/zab/admin/upgradehelper.py")
    policy, files = block("!upgrade-server v0.2.28, from ")[5:7]
    assert all(any(p.fullmatch(line) for p in source) for line in (policy, files))
    plan = upgradehelper.plan_text(old, new, review, [], policy, files).split("\n\n")[0]
    said = plan.splitlines()
    assert len(said) == len(block("!upgrade-server v0.2.28, from "))
    for line in said:
        assert quoted(line), line
    words = " is installed and current, with its fleet wheel"
    assert says("src/zab/admin/upgradehelper.py", words) and words in PROSE


def test_the_privileged_files_are_listed_twice_alike():
    """Step 1's `P` lines and the plan's: the same two files, there and privileged, and each with
    what its diff shows."""
    lists = [re.findall(r"(?m)^ *P [AM] (\S+)$", text) for _, text in BLOCKS]
    first, second = [found for found in lists if found]
    assert first == second == ["pyproject.toml", "uv.lock"]
    paths = (ROOT / "workshop/adminserver/privileged-paths").read_text().splitlines()
    assert set(first) <= set(paths)
    assert "**Read the 2 `P` files' diffs:** `pyproject.toml`, one line" in PROSE


def test_versions_lines_are_the_bots():
    """A files host at the release before, whose code is the server's, is up to date; and the
    token's line."""
    status = fileshost.Status("v0.2.27", PUBLIC, "t", "P-7", "done", "")
    assert quoted(fileshost.line(status, "t"))
    assert quoted(ghtoken.line(ghtoken.Expiry(2e9), 1.9e9))


def test_the_rollouts_notes_are_quoted():
    """Step 5: the note where nothing changes, the notes that stop it, and what `if-idle` takes for
    a load."""
    source = (ROOT / "src/zab/admin/kept.py").read_text()
    for head in ("**Changes:**", "**Not confirmed**", "**No readable rollout on record**",
                 "**Set back before 0.2.24:**", "**A later VM is refused ", "also overwrites",
                 "**Unreadable, so not compared**", "**In the config, not in effect yet:**",
                 "**Not passed on**"):  # fmt: skip
        assert head in source and head in PROSE, head
    assert "no change on any row from the record" in source
    assert (
        "**Settings** (kept since 0.2.24, #1147): no change on any row from the record. …" in SPANS
    )
    assert "a load under 0.5" in actions.IF_IDLE and "load at 0.5 or more" in PROSE


def test_the_skips_are_quoted():
    """Step 5: how the reasons end that no later `if-idle` gets past, a started VM left running, and
    the note on the Codex daemon."""
    for reason in (pc.NO_GATE, pc.NO_GATED_BRIDGE, pc.DAEMON_RESTARTS):
        assert reason.endswith("use !rollout without if-idle")
    assert "row whose reason ends `use !rollout without if-idle`" in PROSE
    assert "`started, left running: …`" in PROSE
    assert says("workshop/aws/power.py", "started, left running: ")
    source = (ROOT / "workshop/admin/push_config.py").read_text()
    assert "codex daemon kept: " in source and "`note: codex daemon kept: …`" in PROSE
    assert "so nothing runs" in SPANS and says("src/zab/admin/actions.py", "nothing runs")
    assert "nothing to select" in SPANS and says("src/zab/admin/grammar.py", "nothing to select")


def test_the_transcripts_notes_are_quoted(tmp_path, monkeypatch):
    """#1811: what a row notes the first time, where the file was missing, and where it failed."""
    said, managed = trust_fix_remote.keep_transcripts, tmp_path / "managed-settings.json"
    monkeypatch.setattr(trust_fix_remote, "MANAGED", managed)
    monkeypatch.setattr(trust_fix_remote, "take_lock", lambda: 7)
    note = f"note: {trust_fix_remote.TRANSCRIPTS}"
    missing = "(there was no managed-settings.json)"
    assert said().endswith(missing) and missing in SPANS
    managed.write_text("{}")
    unset = said()
    assert quoted(note + unset) and "cleanupPeriodDays was unset" in unset
    assert said().endswith(", current")  # which a row doesn't note
    managed.write_text("not JSON")
    assert said().startswith("FAILED: ") and f"{note}FAILED: …" in SPANS


def test_what_a_codex_topic_says_over_the_update_is_quoted():
    """The organizers' message, by the words of the held topic's `!status`, and the pins that don't
    move."""
    assert "unverified git identity" in codex.REFUSED
    assert '**A topic that says "unverified git identity":**' in SECTION
    stop = "No stop confirmation after 30 seconds."
    assert stop in SECTION and stop in (ROOT / "src/zab/core/session.py").read_text()
    assert f"Codex {pins.CODEX_VERSION} and Claude Code {pins.CLAUDE_VERSION}, so" in PROSE


def test_each_command_it_sends_parses():
    """Each `!` command of a block of its own, as the bot that gets it reads it."""
    roster = grammar.Roster(("alice", "bob"), ("zab-spare-1",))
    release = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
    fill = {"<REVIEW_SHA256>": "0" * 64, "P-<n>": "P-7", "<hash6>": "0a1b2c", "<n>": "2",
            "<slug> <slug>": "alice bob", "<slug>": "alice", "<your slug>": "alice"}  # fmt: skip
    seen = set()
    for _, text in BLOCKS:
        for line in text.splitlines():
            if not line.startswith("!") or ", from " in line:
                continue  # not a command, or the first line of a plan
            for old, new in fill.items():
                line = line.replace(old, new)
            where = None if line.startswith("!upgrade-server") else roster
            got = grammar.parse(line, grammar.Context(901, "Workshop admin", release, where))
            assert isinstance(got, grammar.Command), (line, got)
            seen.add(line.replace("alice", "<slug>"))
    assert {"!version", "!status all", "!rollout v0.2.28 all if-idle", "!rollout v0.2.28 <slug>",
            "!trust-fix all"} <= seen  # fmt: skip

"""The upgrade runbook's newest section, `docs/runbooks/upgrades.md`'s `## 0.2.29` (#1939), quotes
what the driver, the bots and the scripts say, and gives commands to paste. Here the lines it
quotes are the code's: printed by it where a call does, and otherwise matched with the strings of
its source. In a quoted span, `…` and a `<placeholder>` stand for any text. Each command it sends
parses with the bots' grammar.

Step 1 runs v0.2.28's code, which no test here can run: its lines are held to this tree's, which had
the same driver when the section was written.

The runbooks are private (#773), so the exported suite skips this module; and a release's section
is a record once a later one is written above it, so it is held only while it is the newest."""

import ast
import pathlib
import re
import textwrap

import push_config as pc
import pytest

from zab import pins
from zab.admin import fileshost, grammar, kept, rolled
from zab.backends import claude

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs" / "runbooks" / "upgrades.md"
if not RUNBOOK.exists():
    pytest.skip("docs/runbooks/ is private: the exported tree has none", allow_module_level=True)
HEAD, SECTION = RUNBOOK.read_text().split("\n## ", 2)[1].split("\n", 1)
if HEAD != "0.2.29":
    pytest.skip(f"the newest section is {HEAD}'s", allow_module_level=True)

#: v0.2.27's public commit, which the files host stays at
PUBLIC = "9312cb7dd6f69a6dc8bd9a4d4f9aef92fd40bb62"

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
    ended = "Type v0.2.29 to sign it on <first 12 of C> and publish it:"
    assert set(files[2:]) <= {"tests: passed (tests.log)", ended,
                              "manifest: /home/<you>/zab-public/v0.2.29/manifest.txt"}  # fmt: skip


def test_where_the_driver_stops_is_quoted():
    """The refusals that step 1 answers begin as the driver's do."""
    for said in ("not confirmed", "interrupted; run the same command again to go on",
                 "the public main moved since the export, ", " makes no venv with pip, ",
                 "run this again"):  # fmt: skip
        assert says("workshop/adminserver/upgrade.py", said) and said in PROSE, said


def test_the_upgrades_plan_and_result_are_the_bots():
    """Step 2: the line of the plan that a person reads, and the result's headline."""
    source = strings("src/zab/admin/upgradehelper.py")
    assert any(p.fullmatch("render_policy.py: unchanged since v0.2.28") for p in source)
    assert "render_policy.py: unchanged since v0.2.28" in SPANS
    assert "every step exited 0" in PROSE + block("✅ **P-<n>** · `!upgrade-server ")[0]
    assert "every step exited 0" in (ROOT / "src/zab/admin/runner.py").read_text()


def test_the_privileged_files_are_the_ones_to_read():
    """Step 1's `P` lines: two files, there and privileged, each with what its diff shows."""
    (listed,) = filter(None, (re.findall(r"(?m)^ *P [AM] (\S+)$", text) for _, text in BLOCKS))
    assert listed == ["pyproject.toml", "uv.lock"]
    paths = (ROOT / "workshop/adminserver/privileged-paths").read_text().splitlines()
    assert set(listed) <= set(paths)
    assert "**Read the 2 `P` files' diffs:** `pyproject.toml`, one line" in PROSE


def test_versions_line_is_the_bots():
    """A files host two releases before, whose code is the server's, is up to date."""
    assert quoted(fileshost.line(fileshost.Status("v0.2.27", PUBLIC, "t", "P-7", "done", ""), "t"))


def test_the_rollouts_note_is_quoted():
    """Step 4's plan: the note where nothing changes, one a workshop."""
    note = "**Settings** (kept since 0.2.24, #1147): no change on any row from the record. …"
    assert "no change on any row from the record" in (ROOT / "src/zab/admin/kept.py").read_text()
    assert says("src/zab/admin/fleetwide.py", ":** ") and f"**<workshop>:** {note}" in SPANS


def test_a_plan_that_would_overwrite_a_vms_own_setting_is_rejected():
    """The record alone makes that note (Codex on #1951), so step 4 names the words of those on
    what the VMs run with (#1163)."""
    ours = {"steer": "on", "multi-party": "on", "raw-log": "off", "unmentioned": "last",
            "claude-effort": "medium"}  # fmt: skip
    off = ours | {"multi-party": "off"}
    record = {"alice": {key: kept.Setting(value, False, "P-1") for key, value in ours.items()}}
    same = kept.notes({}, kept.Resolved({"alice": {}}, {}, ()), record, {}, ours)
    assert "no change on any row from the record" in same[0] and len(same) == 1
    for vm, words in (
        (kept.OnVm(running=off, file=off), "also overwrites"),
        (kept.OnVm(running=ours, file=off), "**In the config, not in effect yet:**"),
        (kept.OnVm(running=off | {"multi-party": kept.UNREADABLE}, file=ours),
         "**Unreadable, so not compared**"),
    ):  # fmt: skip
        said = kept.overwritten({"alice": vm}, record, {"rows": {}, "defaults": ours})
        assert words in " ".join(said) and words in SPANS, words
    fine = kept.overwritten({"alice": kept.OnVm(running=ours, file=ours)}, record,
                            {"rows": {}, "defaults": ours})  # fmt: skip
    assert len(fine) == 1 and "this rollout overwrites nothing on the row read" in fine[0]
    for state in ("stopped", "unreachable"):  # nothing read of it: usual, and no reason to reject
        vms = {"alice": kept.on_vm({"bridge": state})}
        (usual,) = kept.overwritten(vms, record, {"rows": {}, "defaults": ours})
        assert usual.startswith("**Not compared** (") and "**Not compared**" in SPANS


def test_with_if_idle_no_vm_would_get_the_release(monkeypatch):
    """Why step 4 has no `if-idle`: it skips a VM with v0.2.28's Codex, however idle."""
    was = pc.DaemonRead(link="/home/agent/.local/lib/codex-0.177.3/bin/codex")
    monkeypatch.setattr(pc, "parse_daemon_read", lambda _: was)
    new = pc.agent_clis.Pins("0.180.0", "0" * 64, "2.1.358", "0" * 64)
    row, opts = pc.VmResult("alice", "198.51.100.1"), pc.Options(agent_pins=new)
    pc.codex_stays(row, opts, lambda *_, **kw: pc.RunResult(0, "", ""), lambda cmd: [cmd], "")
    assert row.skipped.startswith("Codex 0.177.3, and this release's 0.180.0 would restart its")
    assert "with `if-idle` the release would go in on no VM" in PROSE
    assert not any("if-idle" in text for _, text in BLOCKS)
    assert f"Codex {pins.CODEX_VERSION} and Claude Code {pins.CLAUDE_VERSION}, in place of" in PROSE


def test_the_last_message_is_quoted():
    """Step 4's end: the headline of an `every-workshop` run, and what the summary under it says
    (#1938), in the order it says it."""
    assert says("src/zab/admin/runner.py", " workshops done in ")
    assert quoted("✅ **P-9** · `!rollout v0.2.29 every-workshop`: 6 of 6 workshops done in 41 min")
    need = rolled.Need("alice", "disk: …", "!rollout v0.2.29 {}", pc.WHEN_FIXED)
    fine = rolled.Rolled("harvard-2026", "done", 1, 1)
    left = rolled.Rolled("mit-2027", "failed", 1, 0, 0, (need,))
    ended = rolled.Rolled("mit-2027", "failed", 1, 1)
    for parts, words in (
        ((fine, fine), "**Nothing is left to do.**"),
        ((fine, left), "**<n> of <n> rows need something,** listed here."),
        ((fine, ended), "But the run of <workshop> didn't end well: its result says why."),
    ):
        said = rolled.text(parts, own=False).replace("1 of 2 rows needs", "<n> of <n> rows need")
        assert words in said.replace("run of mit-2027", "run of <workshop>"), said
        assert words in SPANS, words
    one = rolled.text((fine, left), own=False)
    assert "1 of 2 rows needs something" in one and "`rows needs something`" in PROSE
    assert "The release went in on 1 of 2" in one
    waits = rolled.text((rolled.Rolled("mit-2027", "done", 2, 2, 2),), own=False)
    assert quoted(waits.split("on 2 of 2. ")[1]) and waits.startswith("**Nothing is left to do.**")
    assert "agent CLIs: failed: download …" in SPANS
    assert "call the deployer" in pc.WHEN_FIXED and "`call the deployer`" in PROSE
    for words, when in (
        ("Once the cause is fixed", pc.WHEN_FIXED),
        ("Now, or once the cause of the failure is fixed", rolled.WHEN_NOT_REACHED),
        ("Later, …", pc.WHEN_START),
        ("Once the disk has room", pc.WHEN_ROOM),
        ("Once the roster is fixed", pc.WHEN_ROSTER),
    ):
        assert when.startswith(words.removesuffix("…")) and words in SPANS, words
    assert rolled.WHEN_UNREAD == "After a look at `!status`"
    assert "or a look at `!status` first: send it 15 minutes later" in PROSE
    assert says("src/zab/admin/planning.py", " was interrupted by a restart of the bots")
    assert "⏹ P-<n> was interrupted by a restart of the bots: …" in SPANS


def test_the_organizers_text_is_the_codes():
    """How a turn that was cut off ends, and what a topic lost (#1943)."""
    ended = "⏹ interrupted by bridge restart; send a message to continue"
    assert says("src/zab/core/recovery.py", ended)
    said = " ".join(block("**v0.2.29 is on your workshop's VMs.**"))
    assert f"`{ended}`" in said
    assert "`/schedule` doesn't make" in said and "RemoteTrigger" in claude.ACCOUNT_TOOLS


def test_each_command_it_sends_parses():
    """Each `!` command of a block of its own, as the server's bot reads it."""
    release = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
    sent = [text.strip() for _, text in BLOCKS if text.startswith("!")]
    assert sent == ["!upgrade-server v0.2.29 sha256=<REVIEW_SHA256>", "!version",
                    "!rollout v0.2.29 every-workshop"]  # fmt: skip
    for line in sent:
        line = line.replace("<REVIEW_SHA256>", "0" * 64)
        got = grammar.parse(line, grammar.Context(901, "Workshop admin", release, None))
        assert isinstance(got, grammar.Command), (line, got)
    # to a workshop's own bot, for a spare (`fleet.Ledger._applied`), once its VMs have the Codex
    assert "!rollout v0.2.29 all if-idle" in SPANS
    own = grammar.Context(901, "Workshop admin · w", release, grammar.Roster(("alice",)))
    got = grammar.parse("!rollout v0.2.29 all if-idle", own)
    assert isinstance(got, grammar.Command) and got.selection.all

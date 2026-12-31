"""The upgrade runbook's newest section, `docs/runbooks/upgrades.md`'s `## 0.2.30` (#2022), quotes
what the driver, the bots and the scripts say, and gives commands to paste. Here the lines it
quotes are the code's: printed by it where a call does, and otherwise matched with the strings of
its source. In a quoted span, `…` and a `<placeholder>` stand for any text. Each command it sends
parses with the bots' grammar.

Step 1 runs v0.2.29's code, which no test here can run: its lines are held to this tree's, which had
the same driver when the section was written.

The runbooks are private (#773), so the exported suite skips this module; and a release's section
is a record once a later one is written above it, so it is held only while it is the newest."""

import ast
import pathlib
import re
import textwrap

import pytest
import upgrade_files

from zab.admin import fileshost, grammar

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs" / "runbooks" / "upgrades.md"
if not RUNBOOK.exists():
    pytest.skip("docs/runbooks/ is private: the exported tree has none", allow_module_level=True)
HEAD, SECTION = RUNBOOK.read_text().split("\n## ", 2)[1].split("\n", 1)
if HEAD != "0.2.30":
    pytest.skip(f"the newest section is {HEAD}'s", allow_module_level=True)

#: v0.2.27's public commit, which the files host runs before step 3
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
    line = f"files host: zab v0.2.30+{PUBLIC[:12]} · "
    assert quoted(line + "up to date · 170 GiB free")
    assert not quoted(line + "up to date") and not quoted(line + "differs · 170 GiB free")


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
    ended = "Type v0.2.30 to sign it on <first 12 of C> and publish it:"
    assert set(files[2:]) <= {"tests: passed (tests.log)", ended,
                              "manifest: /home/<you>/zab-public/v0.2.30/manifest.txt"}  # fmt: skip


def test_where_the_driver_stops_is_quoted():
    """The refusals that step 1 answers begin as the driver's do."""
    for said in ("not confirmed", "interrupted; run the same command again to go on",
                 "the public main moved since the export, ", " makes no venv with pip, ",
                 "run this again"):  # fmt: skip
        assert says("workshop/adminserver/upgrade.py", said) and said in PROSE, said


def test_the_upgrades_plan_and_result_are_the_bots():
    """Step 2: the two lines of the plan that a person reads, and the result's headline."""
    source = strings("src/zab/admin/upgradehelper.py")
    for line in ("render_policy.py: unchanged since v0.2.29",
                 "files host: its code changes since v0.2.29 (files_tree 3c26)"):  # fmt: skip
        assert any(p.fullmatch(line) for p in source) and quoted(line), line
    for sent in ("!upgrade-server ", "!upgrade-files "):
        assert "every step exited 0" in block(f"✅ **P-<n>** · `{sent}")[0]
    assert "every step exited 0" in (ROOT / "src/zab/admin/runner.py").read_text()


def test_the_privileged_files_are_the_ones_to_read():
    """Step 1's `P` lines: two files, there and privileged, each with what its diff shows; and the
    files host's server is on neither list."""
    (listed,) = filter(None, (re.findall(r"(?m)^ *P [AM] (\S+)$", text) for _, text in BLOCKS))
    assert listed == ["pyproject.toml", "uv.lock"]
    paths = (ROOT / "workshop/adminserver/privileged-paths").read_text().splitlines()
    assert set(listed) <= set(paths)
    assert "**Read the 2 `P` files' diffs:** `pyproject.toml`, one line" in PROSE
    paths += (ROOT / "workshop/adminserver/release-paths").read_text().splitlines()
    assert not any("workshop/files/server.py".startswith(path) for path in paths if path)
    assert "`workshop/files/server.py`, isn't in it" in PROSE


def test_how_the_files_hosts_update_ends_is_the_scripts():
    """Step 3's `❌`s begin as `upgrade_files.py`'s last lines and the host's phases do, and the
    disk's reserve and the hours are the README's."""
    said = strings("workshop/admin/upgrade_files.py")
    line = "refused: see the files host's journal (journalctl -u zab-files-update)"
    assert any(p.fullmatch(line) for p in said) and quoted(line)
    for words in ("no answer: ", "done, says the files host, but "):
        assert says("workshop/admin/upgrade_files.py", words) and f"{words}…" in SPANS, words
    assert says("workshop/adminserver/files-host/switch.py", "rolled back: ")
    assert "rolled back: …" in SPANS and "broken: …" in SPANS
    assert upgrade_files.WAIT == 1200 and "and may take 20:" in PROSE
    readme = " ".join((ROOT / "workshop/files/README.md").read_text().split())
    assert "from 05:45 to 07:30 of its clock, nor in the first 90 minutes after a boot" in readme
    assert "not from 05:45 to 07:30 UTC,** in Boston" in PROSE
    assert fileshost.RESERVE_GIB == 2 and "**The host must have 2 GiB free,**" in PROSE
    assert "**A full disk** (#2022)" in readme and "*A full disk*" in PROSE


def test_versions_line_is_the_bots():
    """Step 4: the files host at the server's code, with its free space, and what may follow."""
    now = fileshost.Status("v0.2.30", PUBLIC, "t", "P-7", "done", "")
    assert quoted(fileshost.line(now, "t", fileshost.Health(170, 0)))
    behind = fileshost.line(now, "t", fileshost.Health(170, 2)).removeprefix(
        fileshost.line(now, "t", fileshost.Health(170, 0)))  # fmt: skip
    assert behind == " · can't fetch 2 repositories"
    assert "· can't fetch <n> repositories" in SPANS and "· updating (…)" in SPANS
    low = f"when less than {fileshost.LOW_GIB} GiB is free"
    assert low in PROSE and f"topic `{fileshost.TOPIC}`" in PROSE
    assert fileshost.EVERY == 600 and "every 10 minutes" in PROSE


def test_what_a_link_says_meanwhile_is_the_servers():
    """The words that somebody may ask about, and what an earlier `zab share` says of them."""
    server = (ROOT / "workshop/files/server.py").read_text()
    words = "This link can't be opened yet"
    assert f'b"{words}: ' in server and words in SPANS
    assert says("src/zab/tools/share.py", "HTTP ") and "HTTP 503" in SPANS
    for limit, words in (("GIT_LIMIT, FETCH_LIMIT = 30.0, 900.0", "GitHub may take 15 minutes"),
                         ("SILENT_LIMIT = 300.0", "(5 minutes, when nothing has come by then)"),
                         ("GIT_LIMIT, ", "hourly check still stops after 30 seconds")):  # fmt: skip
        assert f"\n{limit}" in server and words in PROSE, limit


def test_each_command_it_sends_parses():
    """Each `!` command of a block of its own, as the server's bot reads it; no rollout."""
    release = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
    sent = [text.strip() for _, text in BLOCKS if text.startswith("!")]
    assert sent == ["!upgrade-server v0.2.30 sha256=<REVIEW_SHA256>", "!upgrade-files v0.2.30",
                    "!version"]  # fmt: skip
    for line in sent:
        line = line.replace("<REVIEW_SHA256>", "0" * 64)
        got = grammar.parse(line, grammar.Context(901, "Workshop admin", release, None))
        assert isinstance(got, grammar.Command), (line, got)

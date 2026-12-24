"""`tools/verification.py`: the verification log's fragments, checked and assembled (#1330)."""

from __future__ import annotations

import os
import subprocess
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
spec = spec_from_file_location("verification_tool", ROOT / "tools/verification.py")
vt = module_from_spec(spec)
spec.loader.exec_module(vt)

HEAD = (
    "| Date | SPEC § | Item | Checked against | Result | Follow-up |\n|---|---|---|---|---|---|\n"
)
OLD = "| 2026-12-05 | §9 | An old row, `a \\| b` | x | y | z |"
DECISIONS = f"# Decisions\n\n## Verification log\n\nThe log.\n\n{HEAD}{OLD}\n\n## After\n\nText.\n"


@pytest.fixture(autouse=True)
def local(monkeypatch):
    """Run as on a laptop, CI's or not: the test of CI's quiet sets `GITHUB_ACTIONS` itself
    (Codex round 1 on #1395)."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


def tree(tmp_path, decisions=DECISIONS, **fragments):
    """A checkout with `decisions` and the fragments `name=text`, beside the README."""
    (tmp_path / "docs/verification.d").mkdir(parents=True)
    (tmp_path / "docs/DECISIONS.md").write_text(decisions)
    (tmp_path / "docs/verification.d/README.md").write_text("Not a fragment.\n")
    for name, text in fragments.items():
        (tmp_path / "docs/verification.d" / f"{name.removeprefix('n')}.md").write_text(text)
    return tmp_path


def run(root, command, capsys):
    code = vt.main(["--root", str(root), command])
    out = capsys.readouterr()
    return code, out.out + out.err


def test_the_rows_go_at_the_tables_end_by_date_then_fragment_and_nothing_else_changes(
    tmp_path, capsys
):
    # links as from DECISIONS.md, where the rows go; one in code is no link (Codex round 1)
    late = (
        "| 2026-12-08 | [§1](DECISIONS.md?plain=1#L9) | Late, `[a](b)` | [x](https://x) | b | c |"
    )
    early = (
        "| 2026-12-06 | §2 | Early, `x \\| y` | a | b | c |\n| 2026-12-08 | §3 | Two | a | b | c |"
    )
    # the lower number the later date: the order by fragment alone would differ (review, N1)
    root = tree(tmp_path, n9=late + "\n", n10=early + "\n", slug=late.replace("Late", "Slug"))
    assert run(root, "check", capsys) == (0, "4 rows, 3 fragments: ok\n")
    assert run(root, "assemble", capsys) == (
        0, "docs/DECISIONS.md: 4 rows added to the log; deleted: 3 fragments\n"
    )  # fmt: skip
    rows = [early.split("\n")[0], late, early.split("\n")[1], late.replace("Late", "Slug")]
    want = DECISIONS.replace(f"{OLD}\n", f"{OLD}\n" + "".join(f"{r}\n" for r in rows))
    assert (root / "docs/DECISIONS.md").read_text() == want
    assert [p.name for p in (root / "docs/verification.d").iterdir()] == ["README.md"]
    assert run(root, "assemble", capsys) == (
        0, "no fragment in docs/verification.d: docs/DECISIONS.md unchanged\n"
    )  # fmt: skip
    assert (root / "docs/DECISIONS.md").read_text() == want


def test_the_logs_own_rows_move_into_fragments_and_back_unchanged(tmp_path, capsys):
    """#1330's criterion 5, on the real DECISIONS.md: its last row, taken out of the table into a
    fragment, comes back to the same place, the file byte for byte as it was."""
    text = (ROOT / "docs/DECISIONS.md").read_text(encoding="utf-8")
    lines = text.split("\n")
    _, end = vt.table(lines)
    last = lines[end - 1]
    assert vt.date(vt.cells(last)[0].strip()) and len(vt.cells(last)) == 6
    root = tree(tmp_path, "\n".join(lines[: end - 1] + lines[end:]), n1330=last + "\n")
    # the rest of the checkout, linked in, for whatever the row links to (Codex rounds 2, 3)
    for folder, keep in ((ROOT, {"docs"}), (ROOT / "docs", {"DECISIONS.md", "verification.d"})):
        for entry in folder.iterdir():
            if entry.name not in keep:
                (root / entry.relative_to(ROOT)).symlink_to(entry)
    assert run(root, "assemble", capsys)[0] == 0
    assert (root / "docs/DECISIONS.md").read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    ("text", "said"),
    [
        (
            "| 2026-12-07 | a | b | c | d | e |\n\n| 2026-12-07 | a | b | c | d | e |\n",
            "1330.md:2: not a row of 6 cells",
        ),  # a blank line ends the table
        ("| 2026-12-07 | a | `x|y` | c | d | e |\n", "1330.md:1: not a row of 6 cells"),
        ("| 2026-12-07 | a | b | c | d |\n", "1330.md:1: not a row of 6 cells"),
        ("| 2026-02-30 | a | b | c | d | e |\n", "1330.md:1: the first cell is no date"),
        ("| 2026-12-07 | a | b </BODY> | c | d | e |\n", "1330.md:1: a closing </body>"),
        ("| 2026-12-07 | a | b <table> | c | d | e |\n", "1330.md:1: a <table> or </table> tag"),
        ("| 2026-12-07 | a | b </TABLE > | c | d | e |\n", "1330.md:1: a <table> or </table> tag"),
        (f"{OLD}\n", "1330.md:1: docs/DECISIONS.md or a fragment before has this row already"),
        ("| 2026-12-07 | [§1](../SPEC.md) | b | c | d | e |\n", "1330.md:1: a link to ../SPEC.md,"),
        ("| 2026-12-07 | [a](verification.d/1330.md) | b | c | d | e |\n", "1330.md:1: a link to"),
        ("| 2026-12-07 | [a](</docs/verification.d/1330.md>) | b | c | d | e |\n", "1330.md:1: a"),
        ("| 2026-12-07 | [a](<DECISIONS.md missing>) | b | c | d | e |\n", "1330.md:1: a link to"),
        ("| 2026-12-07 | a ` | [s](missing.md) | b ` | d | e |\n", "1330.md:1: a link to"),
        ("| 2026-12-07 | a | b | c | d | e |\r\n", "1330.md: a carriage return"),
        ("\n\n", "1330.md: no row"),
        # #1384, item 1: an escaped backtick opens no code span; GitHub shows the link
        ("| 2026-12-07 | a | \\` [p](missing.md) \\` | c | d | e |\n", "1330.md:1: a link to"),
        # item 8: text before the first `|`; blanks around a row; `<table>` in code too
        ("x| 2026-12-07 | a | b | c | d | e |\n", "1330.md:1: not a row of 6 cells"),
        ("  | 2026-12-07 | a | b | c | d | e |\n", "1330.md:1: not a row of 6 cells"),
        ("| 2026-12-07 | a | `<table>` | c | d | e |\n", "1330.md:1: a <table> or </table>"),
        ("| 2026-12-07 | a | \\` <table> \\` | c | d | e |\n", "1330.md:1: a <table>"),
    ],
)
def test_a_fragment_that_isnt_rows_of_the_table_is_refused(tmp_path, capsys, text, said):
    root = tree(tmp_path, n1330=text)
    before = (root / "docs/DECISIONS.md").read_text()
    for command in ("check", "assemble"):
        code, out = run(root, command, capsys)
        assert code == 1 and out.startswith(f"refused: docs/verification.d/{said}"), out
    assert (root / "docs/DECISIONS.md").read_text() == before
    assert (root / "docs/verification.d/1330.md").exists()


def test_a_row_two_fragments_add_is_refused_in_the_second(tmp_path, capsys):
    """Codex round 1 on #1368: `assemble` would write it twice."""
    row = "| 2026-12-07 | a | b | c | d | e |\n"
    root = tree(tmp_path, n7=row, n8="| 2026-12-07 | f | g | h | i | j |\n" + row)
    assert run(root, "check", capsys) == (
        1, "refused: docs/verification.d/8.md:2: docs/DECISIONS.md or a fragment before has this "
        "row already\n",
    )  # fmt: skip


def test_a_link_to_a_changelog_fragment_is_refused(tmp_path, capsys):
    """Codex round 4 on #1368: the version PR's `changelog.py assemble` deletes it first."""
    root = tree(tmp_path, n7="| 2026-12-07 | [c](../changelog.d/9.md) | b | c | d | e |\n")
    (root / "changelog.d").mkdir()
    (root / "changelog.d/9.md").write_text("Docs\n\n- Nine.\n")
    (root / "changelog.d/README.md").write_text("How.\n")
    assert run(root, "check", capsys)[1].startswith("refused: docs/verification.d/7.md:1: a link")
    (root / "docs/verification.d/7.md").write_text(
        "| 2026-12-07 | [c](../changelog.d/README.md) | b | c | d | e |\n"
    )
    assert run(root, "check", capsys) == (0, "1 row, 1 fragment: ok\n")


@pytest.mark.parametrize(
    "target",
    ["../../outside.md", "../.git/HEAD", "/.git/config", "../../root/docs/DECISIONS.md", ".git/x"],
)
def test_a_link_out_of_the_checkout_or_into_its_git_is_refused(tmp_path, capsys, target):
    """#1384, item 2 (Codex round 5 on #1368): the file is there, beside the checkout or in its
    .git, but no page of the repository's: refused, read as written. One out of the checkout
    and back into it, by its directory's name, is no page on GitHub either, which takes the name
    for a branch's; nor one in a `.git` of a directory's, which git tracks no file in (Codex
    round 2 on #1395)."""
    (tmp_path / "outside.md").write_text("x\n")
    root = tree(tmp_path / "root", n7=f"| 2026-12-07 | [o]({target}) | b | c | d | e |\n")
    (root / ".git").mkdir()
    (root / ".git/HEAD").write_text("ref: refs/heads/main\n")
    (root / ".git/config").write_text("[core]\n")
    (root / "docs/.git").mkdir()
    (root / "docs/.git/x").write_text("x\n")
    code, out = run(root, "check", capsys)
    assert code == 1 and out.startswith(f"refused: docs/verification.d/7.md:1: a link to {target}")


@pytest.mark.parametrize(
    "target", ["a" * 300 + ".md", "a%00b.md", "loop/x.md", "https://[example.invalid]/result"]
)
def test_a_link_no_path_can_be_is_refused_quietly_in_ci(tmp_path, capsys, monkeypatch, target):
    """Codex round 2 on #1395: a name too long, a NUL or a loop of links, which the system
    refuses to look up, is a broken link, refused as one: in CI, naming no target."""
    root = tree(tmp_path, n7=f"| 2026-12-07 | [l]({target}) | b | c | d | e |\n")
    (root / "docs/loop").symlink_to("loop")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    code, out = run(root, "check", capsys)
    assert code == 1 and out.startswith("refused: docs/verification.d/7.md:1: a link, which")
    assert "aaaa" not in out and "%00" not in out and "loop" not in out
    assert "example" not in out  # urlsplit's error quotes the host (Codex round 3 on #1395)


def test_a_link_through_a_symbolic_link_out_of_the_checkout_is_refused(tmp_path, capsys):
    """Codex round 2 on #1395: `docs/evidence`, a symbolic link to a directory beside the
    checkout, leads to no page GitHub serves: refused, though the file is there; one to a
    directory of the checkout is taken."""
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside/result.md").write_text("x\n")
    row = "| 2026-12-07 | [r]({}/result.md) | b | c | d | e |\n"
    root = tree(tmp_path / "root", n7=row.format("evidence"))
    (root / "docs/evidence").symlink_to(tmp_path / "outside")
    code, out = run(root, "check", capsys)
    assert code == 1 and out.startswith("refused: docs/verification.d/7.md:1: a link to evidence")
    (root / "docs/inside").mkdir()
    (root / "docs/inside/result.md").write_text("x\n")
    (root / "docs/alias").symlink_to("inside")
    (root / "docs/verification.d/7.md").write_text(row.format("alias"))
    assert run(root, "check", capsys) == (0, "1 row, 1 fragment: ok\n")
    # a `.git` that is a link to a directory of the checkout: git tracks no path through one
    (root / "docs/sub2").mkdir()
    (root / "docs/sub2/.git").symlink_to("../inside")
    (root / "docs/verification.d/7.md").write_text(row.format("sub2/.git"))
    assert run(root, "check", capsys)[1].startswith("refused: docs/verification.d/7.md:1: a link")
    # into a nested repository's .git, which GitHub serves no file of (Codex round 3 on #1395)
    (root / "docs/sub/.git").mkdir(parents=True)
    (root / "docs/sub/.git/result.md").write_text("x\n")
    (root / "docs/git").symlink_to("sub/.git")
    (root / "docs/verification.d/7.md").write_text(row.format("git"))
    assert run(root, "check", capsys)[1].startswith("refused: docs/verification.d/7.md:1: a link")


def test_links_that_are_taken_and_code_that_holds_one(tmp_path, capsys):
    """#1384: a real code span holding `[a](b)` is no link; a root-relative link to a file of
    the checkout is taken (item 8: `/…` read from the root, not docs/); so is a link to a file of
    docs/."""
    (tmp_path / "workshop").mkdir()
    (tmp_path / "workshop/README.md").write_text("w\n")
    row = "| 2026-12-07 | `[a](b)` | [w](/workshop/README.md) | [d](DECISIONS.md) | x | y |\n"
    assert run(tree(tmp_path, n7=row), "check", capsys) == (0, "1 row, 1 fragment: ok\n")


def test_in_ci_a_refused_link_is_not_named(tmp_path, capsys, monkeypatch):
    """#1384, item 3: run in CI, a link's refusal names the file, its line and why, never the
    target, which is the fragment's text, as `export.py --check` names none there; run locally,
    it names it."""
    root = tree(tmp_path, n7="| 2026-12-07 | [s](secret-name.md) | b | c | d | e |\n")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    code, out = run(root, "check", capsys)
    assert code == 1 and "secret-name" not in out
    assert out.startswith("refused: docs/verification.d/7.md:1: a link, which isn't there from")
    monkeypatch.delenv("GITHUB_ACTIONS")
    assert "a link to secret-name.md, which" in run(root, "check", capsys)[1]


def test_a_pipe_after_a_backslash_is_escaped_whatever_comes_before(tmp_path, capsys):
    """#1384, item 5: cmark-gfm takes `\\|` for an escaped pipe whatever is before the
    backslash: GitHub renders `| 2026-12-07 | a | b\\\\|c | d | e | f |` with six cells, `b\\|c`
    in one (checked with `gh api markdown`), so `cells` counts six."""
    assert len(vt.cells("| 2026-12-07 | a | b\\\\|c | d | e | f |")) == 6
    row = "| 2026-12-07 | a | b\\\\|c | d | e | f |\n"
    assert run(tree(tmp_path, n7=row), "check", capsys)[0] == 0  # six, as the log's


def test_one_row_is_said_so_and_the_files_mode_is_kept(tmp_path, capsys):
    """#1384, item 8: `assemble`'s line for one row and one fragment, and DECISIONS.md's mode,
    which its rewrite keeps."""
    root = tree(tmp_path, n7="| 2026-12-07 | a | b | c | d | e |\n")
    os.chmod(root / "docs/DECISIONS.md", 0o640)
    assert run(root, "assemble", capsys) == (
        0, "docs/DECISIONS.md: 1 row added to the log; deleted: 1 fragment\n"
    )  # fmt: skip
    assert (root / "docs/DECISIONS.md").stat().st_mode & 0o777 == 0o640


def git(root, *args):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "-C", str(root), *ident, *args], check=True, env=env,  # noqa: S603, S607
                   capture_output=True)  # fmt: skip


NEW = "| 2026-12-07 | §1 | a new row | x | y | z |"
RELEASED = "# Changelog\n\n## 0.2.27\n\n## 0.2.26\n"
REFUSED = "refused: docs/DECISIONS.md:10: a row added to the log's table itself"


@pytest.mark.parametrize(
    ("row", "changelog", "ci", "expected"),
    [
        (NEW, None, False, f"{REFUSED}, | 2026-12-07 | §1 | a new row"),
        # Codex round 1 on #1395: a row the table has already, given twice, is added once; an
        # example in a line's middle is no release; in CI, no text of the row's
        (OLD, None, False, f"{REFUSED}, | 2026-12-05 | §9 | An old row"),
        (NEW, "# Changelog\n\nUse `## 0.2.27` as an example.\n\n## 0.2.26\n", False, REFUSED),
        (NEW, None, True, f"{REFUSED}: it conflicts with every sibling's"),
        (NEW, RELEASED, False, None),
        # Codex round 4 on #1395: a row with no outer pipes, which GFM reads as one all the same
        (NEW.strip("| "), None, False, f"{REFUSED}, 2026-12-07 | §1 | a new row"),
    ],
    ids=["added", "twice", "an example", "in CI", "a release", "no outer pipes"],
)
def test_a_row_added_to_the_table_itself_is_refused_but_in_a_version_pr(
    tmp_path, capsys, monkeypatch, row, changelog, ci, expected
):
    """#1384, item 7: with `--base`, as CI's `changelog` job runs it, a row added to the log's
    table itself, which conflicts with every sibling's, is refused, naming its line and, off
    CI, the row; a row amended in place is no addition; a version PR, which adds a release to
    CHANGELOG.md, adds them."""
    root = tree(tmp_path)
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## 0.2.26\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    amended = DECISIONS.replace(OLD, OLD.replace("x | y", "x, amended | y"))
    (root / "docs/DECISIONS.md").write_text(amended)
    assert vt.main(["--root", str(root), "check", "--base", "HEAD"]) == 0
    (root / "docs/DECISIONS.md").write_text(DECISIONS.replace(f"{OLD}\n", f"{OLD}\n{row}\n"))
    if changelog:
        (root / "CHANGELOG.md").write_text(changelog)
    if ci:
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
    capsys.readouterr()
    code = vt.main(["--root", str(root), "check", "--base", "HEAD"])
    err = capsys.readouterr().err
    if expected is None:
        assert code == 0, err
    else:
        assert code == 1 and err.startswith(expected), err
        assert not ci or "2026-12-07" not in err


def test_a_row_added_as_another_is_deleted_is_refused(tmp_path, capsys):
    """Codex round 3 on #1395: rows A, B to B, C keep the count, but C is added at the table's
    end, where siblings conflict: refused, naming it. A, B to A', B amends A in place."""
    second = "| 2026-12-06 | §2 | A second row | x | y | z |"
    two = DECISIONS.replace(f"{OLD}\n", f"{OLD}\n{second}\n")
    root = tree(tmp_path, two)
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## 0.2.26\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    (root / "docs/DECISIONS.md").write_text(two.replace(OLD, OLD.replace("x | y", "x, b | y")))
    assert vt.main(["--root", str(root), "check", "--base", "HEAD"]) == 0
    (root / "docs/DECISIONS.md").write_text(two.replace(f"{OLD}\n", "").replace(
        f"{second}\n", f"{second}\n{NEW}\n"))  # fmt: skip
    capsys.readouterr()
    assert vt.main(["--root", str(root), "check", "--base", "HEAD"]) == 1
    assert capsys.readouterr().err.startswith(f"{REFUSED}, {NEW[:20]}")  # line 10, after B
    # A, B to A', C, B: a run of two rows for one, the second added
    amended = OLD.replace("x | y", "x, b | y")
    (root / "docs/DECISIONS.md").write_text(two.replace(f"{OLD}\n", f"{amended}\n{NEW}\n"))
    assert vt.main(["--root", str(root), "check", "--base", "HEAD"]) == 1
    assert capsys.readouterr().err.startswith(f"{REFUSED}, {NEW[:20]}")


SECOND = "| 2026-12-06 | §2 | A second row | x | y | z |"
THIRD = "| 2026-12-07 | §3 | A third row | x | y | z |"


def log(*rows, after=""):
    """DECISIONS with the log's table holding `rows`, and the lines `after` right after it."""
    return DECISIONS.replace(f"{OLD}\n", "".join(f"{row}\n" for row in rows) + after)


def based(tmp_path, decisions=DECISIONS):
    """A checkout committed with `decisions`, and a function that writes DECISIONS.md anew and
    runs `check --base HEAD` on it, for its exit status and its error."""
    root = tree(tmp_path, decisions)
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## 0.2.26\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")

    def check(text, capsys):
        (root / "docs/DECISIONS.md").write_text(text)
        capsys.readouterr()
        code = vt.main(["--root", str(root), "check", "--base", "HEAD"])
        return code, capsys.readouterr().err

    return check


def test_a_row_moved_or_two_swapped_is_no_row_added(tmp_path, capsys):
    """#1415, item 4: a row inserted as it was deleted elsewhere is moved, not added, wherever
    it goes, with a row amended in place or not; a row deleted is none either. Where `difflib`
    pairs the moved row with the amended one instead, the move is refused still (`rows_added`)."""
    check = based(tmp_path, log(OLD, SECOND, THIRD))
    amended = OLD.replace("x | y", "x, b | y")
    for rows in [
        (OLD, THIRD, SECOND),  # the last row moved up, or the last two swapped
        (SECOND, OLD, THIRD),  # the first two swapped
        (THIRD, OLD, SECOND),  # the last row moved to the top
        (SECOND, THIRD, OLD),  # the first moved to the end
        (THIRD, SECOND, OLD),  # all reversed
        (amended, THIRD, SECOND),  # two swapped, another amended in place
        (OLD, THIRD),
    ]:
        assert check(log(*rows), capsys) == (0, ""), rows

    # Codex round 2 on #1579: A, B, C to B, A, C', where `difflib` reads B amended into C' and
    # C deleted, so that the B inserted matches no row deleted: a false refusal, the safe way,
    # which names C' and says it may be amended beside rows moved (#1585, item 2)
    def amid(line, row):
        return REFUSED.replace(":10:", f":{line}:") + f", or one amended beside rows moved, {row}"

    code, err = check(log(SECOND, OLD, THIRD.replace("x | y", "x, b | y")), capsys)
    assert code == 1 and err.startswith(amid(11, THIRD[:20])), err
    # A' amended, B and C swapped and D added: the same words, naming D, which the table gained
    code, err = check(log(amended, THIRD, SECOND, NEW), capsys)
    assert code == 1 and err.startswith(amid(12, NEW[:20])), err
    # Codex round 1 on #1614: A and C swapped around B' amended in place, where C excuses C but
    # B' reads inserted; and A moved below C with D' amended, where `difflib` pairs D with A
    code, err = check(log(THIRD, SECOND.replace("x | y", "x, b | y"), OLD), capsys)
    assert code == 1 and err.startswith(amid(10, SECOND[:20])), err
    four = based(tmp_path / "four", log(OLD, SECOND, THIRD, FOURTH))
    code, err = four(log(SECOND, THIRD, OLD, FOURTH.replace("x | y", "x, b | y")), capsys)
    assert code == 1 and err.startswith(amid(12, FOURTH[:20])), err


FOURTH = "| 2026-12-08 | §4 | A fourth row | x | y | z |"


def test_a_table_of_rows_it_had_and_blanks_at_a_lines_ends_add_no_row(tmp_path, capsys):
    """#1585, items 1 and 3: rows A, B, C, D to B, A, D, C, where `difflib` pairs B with D as
    amended in place, pass, as any table of rows it had alone, as often or less, does; and a
    row moved with a blank added at either end of its line, which GitHub shows the same, is
    moved (each checked with `gh api markdown`), but not one with a no-break space before its
    first `|`, which GitHub shows in a cell of its own."""
    check = based(tmp_path / "four", log(OLD, SECOND, THIRD, FOURTH))
    assert check(log(SECOND, OLD, FOURTH, THIRD), capsys) == (0, "")
    check = based(tmp_path / "three", log(OLD, SECOND, THIRD))
    for moved in (f" {OLD}", f"   {OLD}", f"{OLD} ", f"{OLD}\t "):
        assert check(log(SECOND, THIRD, moved), capsys) == (0, ""), moved
    code, err = check(log(SECOND, THIRD, f"\u00a0{OLD}"), capsys)
    assert code == 1 and err.startswith(f"{REFUSED.replace(':10:', ':11:')}, \u00a0{OLD[:20]}")
    # matched as written, then compared as shown: A, A to N, A and a blank is two rows amended
    # in place, as before; matched as shown, it would read N inserted before A, and refuse it
    check = based(tmp_path / "twice", log(OLD, OLD))
    assert check(log(NEW, f"{OLD} "), capsys) == (0, "")


@pytest.mark.parametrize(
    ("rows", "line"),
    [
        ((OLD, NEW, SECOND, THIRD), 10),  # inserted mid-table
        ((OLD, SECOND.replace("x | y", "x, b | y"), NEW, THIRD), 11),  # a row split in two
        ((SECOND, THIRD, OLD, NEW), 12),  # one moved, one added
        # two swapped, one added: `difflib` pairs NEW with THIRD, as amended in place, and reads
        # the moved THIRD added; the table has every row it had, and NEW, which is named (#1585)
        ((OLD, THIRD, SECOND, NEW), 12),
        # amended in place, its old text added at the end: the table has OLD as often as at the
        # base, so that counting rows alone would take it for a move. It has every row it had,
        # and the amended one, which is named: the same table as OLD moved and OLD' added
        ((OLD.replace("x | y", "x, b | y"), SECOND, THIRD, OLD), 9),
        ((SECOND, THIRD, OLD, OLD), 12),  # moved, then given twice
        # one added, a later one amended in place: the one read as added is named (#1446)
        ((OLD, NEW, SECOND, THIRD.replace("x | y", "x, b | y")), 10),
        ((SECOND, THIRD, OLD.replace("x | y", "x, b | y")), 11),  # moved and amended
        ((OLD, SECOND, THIRD, NEW, "<!-- A comment. -->"), 12),  # before an HTML block
        # a line GitHub keeps in the table, though it starts with a tag, and a row after it
        ((OLD, SECOND, THIRD, "<b>x</b> | y"), 12),
        ((OLD, SECOND, THIRD, '<a title="x>', NEW), 13),
    ],
    ids=(
        "inserted split moved+added swapped+added amended+old moved+twice added+amended"
        " moved+amended before-html inline-tag after-a-tag"
    ).split(),
)
def test_a_row_added_with_rows_moved_or_tags_after_is_still_refused(tmp_path, capsys, rows, line):
    """#1415, item 4: each a row added to the table itself, as `check --base` refused it before
    moves passed and before HTML blocks ended the table; refused still, naming a line. A table
    with more rows than at the base always has one added: each deleted row excuses one row."""
    code, err = based(tmp_path, log(OLD, SECOND, THIRD))(log(*rows), capsys)
    said = REFUSED.replace(":10:", f":{line}:") + f", {rows[line - 9][:40]}…: it conflicts"
    assert code == 1 and err.startswith(said), err


#: Lines right after the table that end it on GitHub (each checked with `gh api markdown`, in
#: both modes): a block (Codex at `d6b4843e`), and an HTML block's start of each of
#: CommonMark's types 1 to 7 (#1415).
ENDS = [
    "## Follow-up", "- an item", "> a quote", "    code", "***",
    "<!-- Follow-up evidence is recorded below. -->", "<!--\nA note.\n-->",
    "<script>", "<PRE", "<style>x | y", "<textarea x", "<?x | y ?>", "<!DOCTYPE html>",
    "<![CDATA[ x | y ]]>", "<details>\n<summary>More</summary>", "</details>", "<div | y",
    '   <DIV class="x">', "<source/>", "<span>", '<span x="a|b">', "</span>",
    "<img src='y' />", "<a\tb=c/>",
]  # fmt: skip
#: Lines that start with `<` and that GitHub keeps in the table as rows, all the same.
ROWS = [
    "<b>x</b> | y", '<a title="x>', "<!doctype x", "<search x | y", "<span> | y",
    "<span></span>", "<a b='c'd>", "<a @x>", "</span x>", "<divx | y", "<div/ | y",
    "</script | y", "<prex | y", "<!x | y", "<! x", "<![CDATA x", "<a b=c<d>", "<a .x>",
    # Codex round 1 on #1579: a tag's name is ASCII's, in any of its cases, and no more
    "<d\u0130v | y", "<\u017fcript> | y", "<\u017ftyle x", "<l\u0130 x",
]  # fmt: skip


def test_a_block_after_the_table_is_no_row(tmp_path, capsys):
    """Codex at `d6b4843e` and on `0ab151ee` (#1415, item 4): a heading, a list item, a quote,
    indented code, a break or an HTML block right after the last row ends the table on GitHub:
    no row added, though a line with no outer pipes is one, and so is a line that starts with a
    tag but starts no HTML block, which no blank line works around any longer."""
    check = based(tmp_path)
    for after in ENDS:
        assert check(log(OLD, after=f"{after}\n"), capsys) == (0, ""), after
    for row in ROWS:
        assert not vt.ENDS_TABLE.match(row), row
    assert check(log(OLD, after=f"{ROWS[0]}\n"), capsys)[0] == 1
    assert check(log(OLD, after=f"{ROWS[-3]}\n{NEW}\n"), capsys)[0] == 1  # a row after it


def test_anything_but_a_fragment_in_the_directory_is_refused(tmp_path, capsys):
    root = tree(tmp_path)
    (root / "docs/verification.d/notes.txt").write_text("x\n")
    (root / "docs/verification.d/7.md").symlink_to(root / "docs/DECISIONS.md")
    assert run(root, "check", capsys) == (
        1, "refused: docs/verification.d/7.md, docs/verification.d/notes.txt: not a fragment, "
        "which is a file docs/verification.d/<issue or slug>.md\n",
    )  # fmt: skip


def test_the_checkout_itself_passes():
    assert vt.main(["check"]) == 0

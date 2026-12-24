"""`tools/changelog.py`: the CHANGELOG's fragments, checked, shown and assembled (#1274)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

spec = spec_from_file_location("changelog_tool", Path(__file__).parents[2] / "tools/changelog.py")
cl = module_from_spec(spec)
spec.loader.exec_module(cl)

BRIDGE = "The bridge, on the participants' VMs and your own machines"
CHANGELOG = """# Changelog

## Unreleased

**Docs**

- An older docs entry.

**The admin server**

- An admin entry, wrapped
  as CHANGELOG wraps it.

**Docs**

- A second docs entry, under a heading given twice.

## 0.2.26

**Changes since 0.2.25**

**Docs**

- Shipped.
"""

ASSEMBLED = """# Changelog

## 0.2.27

**Changes since 0.2.26**

**The admin server**

- An admin entry, wrapped
  as CHANGELOG wraps it.

**The bridge, on the participants' VMs and your own machines**

- A bridge entry, with a hard break:\x20\x20
  kept, as written.

**Docs**

- An older docs entry.
- A second docs entry, under a heading given twice.
- A fragment's docs entry.
- A later docs entry.

**Tests and CI**

- A test entry, wrapped
  and kept.

## 0.2.26

**Changes since 0.2.25**

**Docs**

- Shipped.
"""


def tree(tmp_path: Path, changelog: str = CHANGELOG, **frags: str) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "CHANGELOG.md").write_text(changelog)
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "changelog.d/README.md").write_text("Not a fragment.\n")
    for name, text in frags.items():
        (tmp_path / "changelog.d" / f"{name.removeprefix('n')}.md").write_text(text)
    return tmp_path


def run(root: Path, *args: str) -> int:
    return cl.main(["--root", str(root), *args])


def test_assemble_orders_sections_folds_unreleased_and_deletes_the_fragments(tmp_path, capsys):
    """The sections in CHANGELOG's order, whatever the fragments' names; `## Unreleased`'s
    entries first, a heading given twice merged; then the fragments, issue numbers in numeric
    order, each line as written; README.md kept."""
    root = tree(
        tmp_path,
        n1300="Tests and CI\n\n- A test entry, wrapped\n  and kept.\n",
        n99="Docs\n- A fragment's docs entry.\n",
        n1301="Docs\n\n- A later docs entry.\n\n",
        bridge=f"{BRIDGE}\n- A bridge entry, with a hard break:  \n  kept, as written.\n",
    )
    assert run(root, "assemble", "0.2.27") == 0
    assert (root / "CHANGELOG.md").read_text() == ASSEMBLED
    assert [p.name for p in (root / "changelog.d").iterdir()] == ["README.md"]
    assert capsys.readouterr().out == "CHANGELOG.md: ## 0.2.27; deleted: 4 fragments\n"


def test_without_unreleased_the_section_goes_above_the_last_release(tmp_path):
    """Once `## Unreleased` is gone, the fragments alone make the section, above the newest."""
    shipped = CHANGELOG.split("## 0.2.26", 1)[1]
    root = tree(tmp_path, "# Changelog\n\n## 0.2.26" + shipped, n7="Deploying\n- New.\n")
    assert run(root, "assemble", "0.2.27") == 0
    assert (root / "CHANGELOG.md").read_text() == (
        "# Changelog\n\n## 0.2.27\n\n**Changes since 0.2.26**\n\n**Deploying**\n\n- New.\n\n"
        "## 0.2.26" + shipped
    )


def test_show_prints_what_assemble_writes_and_changes_nothing(tmp_path, capsys):
    root = tree(tmp_path, n5="Docs\n- Five.\n")
    (root / "CHANGELOG.md").chmod(0o640)  # kept by assemble's replacement
    assert run(root, "show", "0.2.27") == 0
    shown = capsys.readouterr()
    assert shown.err == "would delete changelog.d/5.md\n"
    assert (root / "CHANGELOG.md").read_text() == CHANGELOG
    assert (root / "changelog.d/5.md").exists()
    assert run(root, "show", "0.2.26") == 1  # as assemble refuses it
    assert capsys.readouterr().err == "refused: CHANGELOG.md already has ## 0.2.26\n"
    assert run(root, "assemble", "0.2.27") == 0
    assert shown.out in (root / "CHANGELOG.md").read_text()
    assert sorted(p.name for p in root.iterdir()) == ["CHANGELOG.md", "changelog.d"]  # no temporary
    assert (root / "CHANGELOG.md").stat().st_mode & 0o777 == 0o640
    capsys.readouterr()
    assert run(tree(tmp_path / "b", n5="Docs\n- Five.\n"), "show") == 0
    assert capsys.readouterr().out.startswith("## Unreleased\n\n**Changes since 0.2.26**\n")


def test_check_passes_good_fragments_and_a_long_line_in_a_fenced_block(tmp_path, capsys):
    """A fence closes only on a line of its own character (a ``` line leaves a ~~~ block
    open), at least as long (CHANGELOG 0.2.9 quotes a ```text block inside a ````text one), with
    nothing after it (a ````sh line leaves a ```` block open). A fence may open on the bullet's
    own line, and ``` followed by a backtick on its line is inline code, no fence."""
    long = "x" * (cl.WIDTH + 1)
    nested = "Docs\n- Nested:\n  ````text\n  ```sh\n  ```\n  " + long + "\n  ````\n"
    root = tree(
        tmp_path,
        n1="Docs\n- One:\n\n  ```sh\n  " + long + "\n  ```\n",
        n2=nested,
        n3="Docs\n- ~~~sh\n  " + long + "\n  ~~~\n",
        n4="Docs\n- Tilde:\n  ~~~\n  ```\n  " + long + "\n  ~~~\n",
        n5="Docs\n- Info:\n  ````\n  ````sh\n  " + long + "\n  ````\n",
        n6="Docs\n- ``` ``!btw …`` ``` at the bullet's start is inline code.\n",
    )
    assert run(root, "check") == 0
    assert capsys.readouterr().out == "6 fragments: ok\n"
    (root / "changelog.d/2.md").write_text(nested + "  " + long + "\n")  # after the fence
    assert run(root, "check") == 1
    assert capsys.readouterr().err.startswith("refused: changelog.d/2.md:8: 103 characters")
    assert run(tmp_path / "none", "check") == 0  # no changelog.d: nothing to check


def test_a_fence_is_indented_at_most_three_spaces_past_its_items_text(tmp_path, capsys):
    """#1285 (Codex round 8 on #1275, P3): as CommonMark reads a fence, it is indented at most
    three spaces past the text of the list item it is in, which starts after the item's marker
    and the spaces after it: two past a `- `. A `~~~` line six spaces in, after a blank line, is
    an indented code block's text in the entry's item (`n1`): no fence, so a long line after it
    is still refused (`n2`), and one such line doesn't close a fence either (`n3`). In a nested
    item whose text starts four spaces in, seven is a fence (`n4`); in a nested `1. ` item, whose
    text starts five in, six is (`n5`, Codex round 1 on #1292), and in a `10)  ` one, after a
    blank line, whose text starts seven in, ten is (`n6`) and eleven isn't (`n7`)."""
    long = "x" * (cl.WIDTH + 1)
    good = {
        "n1": "Docs\n- Indented code:\n\n      ~~~\n",
        "n4": "Docs\n- Outer:\n  - Inner:\n\n       ~~~\n       " + long + "\n       ~~~\n",
        "n5": "Docs\n- Outer:\n  1. Inner:\n\n      ~~~\n      " + long + "\n      ~~~\n",
        "n6": "Docs\n- Outer:\n\n  10)  Inner:\n\n          ~~~\n          "
        + long
        + "\n          ~~~\n",
        "n7": "Docs\n- Outer:\n\n  10)  Inner:\n\n           ~~~\n",
    }
    assert run(tree(tmp_path / "good", **good), "check") == 0
    assert capsys.readouterr().out == "5 fragments: ok\n"
    assert run(tree(tmp_path / "long", n2=good["n1"] + "  " + long + "\n"), "check") == 1
    assert capsys.readouterr().err.startswith("refused: changelog.d/2.md:5: 103 characters")
    open_ = "Docs\n- Open:\n  ~~~\n  x\n      ~~~\n"
    assert run(tree(tmp_path / "open", n3=open_), "check") == 1
    assert capsys.readouterr().err.startswith("refused: changelog.d/3.md: its fence ~~~ is never")


LONG = "x" * (cl.WIDTH + 1)


@pytest.mark.parametrize(
    ("entry", "ok"),
    [
        ("-   item\n\n  ~~~\n  test\n  ~~~\n", False),  # the item's text at 4: refused (B1)
        ("- Example\n\n      1. ~~~\n", True),  # four past the item's text: indented code
        ("- Example\n\n  1.     ~~~\n", True),  # five spaces after the marker: indented code
        ("- - nested\n\n      ~~~\n      " + LONG + "\n      ~~~\n", True),  # two items' text at 4
        ("- Item:\n  2. ~~~\n", True),  # a `2.` can't interrupt a paragraph: its text
        ("- Item:\n  1. ~~~\n", False),  # a `1.` can: a fence never closed
        ("- Item:\n  - ~~~\n    code\n  text\n", True),  # its item's end ends the fence
        ("- Outer\n  - ~~~\n  \t" + LONG + "\n    ~~~\n", True),  # a tab to column 4: code
        ("- Outer\n\n  9. First\n  10. Second\n\n         ~~~\n         " + LONG
         + "\n         ~~~\n", True),  # a sibling `10.` goes on with the list: its text at 6
        ("- Outer\n  -\tInner\n\n      ~~~\n      " + LONG + "\n      ~~~\n", True),  # text at 4
        ("- ## Examples\n  2. Sample\n\n      ~~~\n      " + LONG + "\n      ~~~\n", True),
    ],
    ids=["dedented", "code marker", "padded marker", "two markers", "2.", "1.", "item's end",
         "tab", "sibling", "tab marker", "heading"],
)  # fmt: skip
def test_the_fences_codex_found_are_read_as_commonmark_reads_them(tmp_path, capsys, entry, ok):
    """Codex round 2 on #1292, and what a fuzz of random entries against markdown-it-py's
    CommonMark reading found then: each case as CommonMark reads it, where the round before
    crashed (`dedented`) or refused it (all but `1.`)."""
    assert run(tree(tmp_path, n1="Docs\n" + entry), "check") == (0 if ok else 1)
    out = capsys.readouterr()
    refusal = "starts right after its `- `" if entry.startswith("-   ") else "is never closed"
    assert out.out == "1 fragment: ok\n" if ok else refusal in out.err


FENCED = "\n\n      ~~~\n      " + LONG + "\n      ~~~\n"  # a `2. `'s fence, six spaces in


@pytest.mark.parametrize(
    ("entry", "ok"),
    [
        ("- Examples\n  ========\n  2. Sample" + FENCED, True),  # a Setext heading's underline
        ("- Examples\n  --------\n  2. Sample" + FENCED, True),
        ("- Examples\n  -\n  2. Sample" + FENCED, True),  # one `-` is an underline too
        ("- Examples\n  - \n  2. Sample" + FENCED, True),  # and with a space after it
        ("- - Examples\n  ---\n  2. Sample" + FENCED, True),  # lazy: a break, then a list
        ("- Examples\n      ---\n  2. Sample" + FENCED, False),  # four in: the paragraph's text
        ("- Examples\n  * * *\n  2. Sample" + FENCED, True),  # a break ends the paragraph
        ("- Examples\n  - - -\n  2. Sample" + FENCED, True),  # a break, not three items
        ("- Examples\n\n  1.   \n      ~~~\n      " + LONG + "\n      ~~~\n", True),  # text at 5
    ],
    ids=["=", "-", "one -", "- and a space", "lazy", "four in", "* * *", "- - -", "empty 1."],
)  # fmt: skip
def test_setext_headings_breaks_and_empty_items_are_read_as_commonmark_reads_them(
    tmp_path, capsys, entry, ok
):
    """#1299 (Codex round 5 on #1292, and at its `e3d0f08d`): a Setext heading's underline, `=`s
    or `-`s within three columns of its paragraph's item, ends the paragraph, so a `2.` after it
    starts a list; a thematic break ends one too, and is no list item. An item that starts blank
    has its text one column past its marker, whatever spaces follow it. Each as markdown-it-py
    reads it, a dependency: the fence holds the long line, or the paragraph does (`four in`)."""
    from markdown_it import MarkdownIt

    fences = [t for t in MarkdownIt("commonmark").parse(entry) if t.type == "fence"]
    assert any(LONG in t.content for t in fences) == ok
    assert run(tree(tmp_path, n1="Docs\n" + entry), "check") == (0 if ok else 1)
    out = capsys.readouterr()
    assert out.out == "1 fragment: ok\n" if ok else f"{len(LONG) + 6} characters" in out.err


#: #1299's fuzz, after fu3-fuzz.py (#1292's developer) and the review of #1292's spill probe: a
#: fragment's lines, from markers, bodies and indents that its corner cases came from, with the
#: review's `- - -` and `***` (its N1), Setext underlines and empty items. Its `<div>` and `> `
#: left it when a fragment could no longer hold them (#1331, `UNREAD`).
FUZZ_MARKERS = ["- ", "* ", "1. ", "2. ", "10) ", "-  ", "1.   ", "- - ", "-     ", "9. ", "-\t",
                "1.\t", "## "]  # fmt: skip
FUZZ_BODIES = ["text", "~~~", "~~~", "```", "````", "~~~~", LONG, "`` `x` ``", "- - -", "***",
               "---", "===", "-", "* * *", ""]  # fmt: skip
FUZZ_FIRST = ["- Item:", "- ~~~", "- - x", "- ***", "- ## h", "-  x"]
FUZZ_INDENTS = [" " * n for n in (2, 2, 3, 4, 4, 5, 6, 7, 8, 10, 11)] + ["  \t", "   \t", "    \t"]


def _fuzz_fragment(rng) -> list[str]:
    lines = [rng.choice(FUZZ_FIRST)]
    for _ in range(rng.randint(1, 7)):
        r, indent = rng.random(), rng.choice(FUZZ_INDENTS)
        if r < 0.3:
            lines.append(indent + rng.choice(FUZZ_MARKERS) + rng.choice(FUZZ_BODIES))
        elif r < 0.4:
            lines.append("")
        elif r < 0.45:
            lines.append(rng.choice(FUZZ_FIRST))
        else:
            lines.append(indent + rng.choice(FUZZ_BODIES))
    return lines


def _commonmark_verdict(md, lines: list[str]) -> str:
    """markdown-it-py's reading of a fragment's entry alone: a fence open to its end, a line over
    `WIDTH` outside a fence, or neither."""
    inside: set[int] = set()
    last = max((i for i, s in enumerate(lines) if s.strip()), default=0)
    for t in md.parse("\n".join(lines) + "\n"):
        if t.type == "fence":
            start, end = t.map
            inside.update(range(start, end))
            if t.content.count("\n") != end - start - 2 and end > last:
                return "unclosed"
    long = any(len(s) > cl.WIDTH and i not in inside for i, s in enumerate(lines))
    return "long" if long else "ok"


def test_random_fragments_are_read_as_markdown_it_reads_them_and_never_spill(tmp_path):
    """#1299, the acceptance fuzz in small (its PR gives the full runs): 1,500 random fragments,
    a fixed seed. Each one `parse` accepts, assembled with an entry after it, a section and an
    older release, leaves no line past its entry in a code block (the review of #1292's spill
    probe): every line at column 0 starts an entry, so CommonMark never leaves the entries' list
    within a fragment. And `parse` and markdown-it-py's CommonMark never differ on accepting a
    fragment: where they did, it held an HTML block or a block quote, which a fragment no longer
    holds (#1331). A rule of CHANGELOG's own (a line at column 0, an empty `- `) is no
    disagreement. 0.2 s here: the cases come one in a few hundred."""
    import random

    from markdown_it import MarkdownIt

    md, rng, path = MarkdownIt("commonmark"), random.Random(1299), tmp_path / "1.md"  # noqa: S311
    accepted, differ = 0, []
    for _ in range(1500):
        lines = _fuzz_fragment(rng)
        path.write_text("Docs\n" + "\n".join(lines) + "\n")
        try:
            cl.parse(path)
            ours = "ok"
        except cl.Refused as e:
            if "never closed" not in str(e) and "characters" not in str(e):
                continue  # CHANGELOG's own rule
            ours = "refused"
        if ours == "ok":
            accepted += 1
            doc = "**Docs**\n\n" + "\n".join(lines) + "\n- NEXT\n\n**Tests and CI**\n\n- more\n\n"
            code = "".join(t.content for t in md.parse(doc + "## 0.2.27\n\nOLDER\n")
                           if t.type in ("fence", "code_block"))  # fmt: skip
            assert "NEXT" not in code and "OLDER" not in code, lines
        if (_commonmark_verdict(md, lines) == "ok") != (ours == "ok"):
            differ.append(lines)
    assert accepted > 500
    assert not differ, differ


@pytest.mark.parametrize(
    ("entry", "verdict"),
    [
        ("- Outer\n    1. Inner\n      10) ~~~\n        ````\n", "unclosed"),  # a lazy line
        ("- Outer\n\n  -\n\n      ~~~\n", "ok"),  # an empty item ends at a blank line: code
        ("- a\n  - b\n  ***\n      ~~~\n", "ok"),  # a break ends `- b`: indented code
        ("- a\n  " + "=" * 99 + "\n", "long"),  # a Setext underline is wrapped too
        ("- a\n  " + "* " * 50 + "\n", "long"),  # and a break
        ("- ~~~\n  ~~~\u00a0\n", "unclosed"),  # a no-break space after it: no closing fence
        ("- x\n  \u00a0~~~\n  " + LONG + "\n  \u00a0~~~\n", "long"),  # nor indents an opener
    ],
    ids=["item goes on with it", "empty item", "break ends items", "long underline",
         "long break", "nbsp closer", "nbsp opener"],
)  # fmt: skip
def test_lines_under_a_paragraph_and_after_an_empty_item_are_read_as_markdown_it_reads_them(
    tmp_path, capsys, entry, verdict
):
    """#1299's fuzz: a line less indented than its paragraph's item, and four columns into the
    item it reaches, goes on with the paragraph unless it would end it there, as a fence does:
    then it is indented code. A list item does only further out than the item around the
    paragraph's, as markdown-it reads it. And an item that starts blank holds nothing after a
    blank line. An ATX heading four columns into the item it reaches ends the paragraph, and a
    break ends the items it isn't in; and a Setext underline, a break and a lazy line's break
    are wrapped, as any line outside a fence (#1331: the review of #1318, N3). A fence's
    blanks are spaces and tabs, never a no-break space (Codex round 3 on #1345)."""
    from markdown_it import MarkdownIt

    assert _commonmark_verdict(MarkdownIt("commonmark"), entry.splitlines()) == verdict
    assert run(tree(tmp_path, n1="Docs\n" + entry), "check") == (verdict != "ok")
    out = capsys.readouterr()
    said = {"unclosed": "is never closed", "long": "characters; CHANGELOG wraps"}
    assert out.out == "1 fragment: ok\n" if verdict == "ok" else said[verdict] in out.err


@pytest.mark.parametrize(
    ("entry", "verdict"),
    [
        ("- Outer\n  1.   Inner\n      ```\n       ~~~\n", "ok"),
        ("- a\n  1.    b\n      # h\n        ===\n        2. y\n           ~~~\n           " + LONG
         + "\n           ~~~\n", "long"),
        ("- a\n  1.    b\n      " + "-" * 95 + "\n", "long"),
    ],
    ids=["a fence's line", "an ATX heading", "a lazy line's break"],
)  # fmt: skip
def test_lines_markdown_it_and_github_read_apart_are_refused(tmp_path, capsys, entry, verdict):
    """#1299's fuzz read these as markdown-it does: the third line, less indented than `b`'s
    text and four columns into the outer item, would end the paragraph there, and is indented
    code. cmark-gfm, GitHub's, reads it as a lazy line of the paragraph, and the lines after it
    too (checked with `gh api markdown`: `Inner<br>` then the backticks, an `<h1>` of `b` and
    `# h`, a paragraph's dashes). Read apart, such a line is refused, naming it (Codex rounds 3
    and 4 on #1392)."""
    from markdown_it import MarkdownIt

    assert _commonmark_verdict(MarkdownIt("commonmark"), entry.splitlines()) == verdict
    assert run(tree(tmp_path, n1="Docs\n" + entry), "check") == 1
    assert capsys.readouterr().err.startswith(
        "refused: changelog.d/1.md:4: a line less indented than its item's text, which GitHub"
    )


def _nested(n: int, path: Path) -> Path:
    """Codex at #1292's `e3d0f08d`: n nested items opened by one line, a fence, n blank lines
    in it, and the next entry, which ends both."""
    path.write_text("Docs\n- Entry\n  " + "- " * n + "~~~\n" + "\n" * n + "- Next entry\n")
    return path


@pytest.mark.timing
def test_check_is_linear_in_blank_lines_under_nested_items(tmp_path, cpu_ratio_below):
    """#1299 (Codex at #1292's `e3d0f08d`, P3): each line finds the item its indent reaches by a
    bisection of the open items' widths, which rise, and a break after a line's markers is
    looked for only at its end, so that `check` takes time linear in a fragment's size. 8,000
    nested items against 2,000 four times: the scan per line took 0.04 and 0.64 s for 2,000 and
    8,000 here, 16 times, and fails the bound of 2 (`cpu_ratio_below`, tests/conftest.py)."""
    small, large = _nested(2_000, tmp_path / "1.md"), _nested(8_000, tmp_path / "2.md")
    assert cl.parse(large)[0] == "Docs"
    cpu_ratio_below(cl.parse, small, large, 2, repeat=4)


#: A fence that a line before it, read as a paragraph's, makes text: its long line is refused.
DEFINE = "  2. Example\n      ~~~\n      " + LONG + "\n      ~~~\n"
#: The refusal of a bare URL that holds a backtick, a bracket or a backslash (#1420).
BARE = "a bare URL with a backtick, a bracket or a backslash in it"
UNCLOSED = "a backtick string that nothing as long closes"
#: #1331: fragments holding what `check` refuses on any line (`cl.UNREAD`), with the refused
#: line and the start of why. Every link reference definition has its `]:`, so the review of
#: #1318's N1 and its Codex round 4's three (`file:`, the next line's destination, a no-break
#: space) and a control character are refused alike, as are N2's open comment and item 5's
#: HTML block before a `===`.
UNHELD = {
    "definition": ("- See [a].\n  [a]: /evil\n", "3: a link reference definition's `]:`"),
    "first line": ("- [a]: /evil\n  text\n", "2: a link reference definition's"),
    "two-line label": ("- [a\n  b]: /c\n", "3: a link reference definition's"),
    "footnote": ("- A note.[^1]\n  [^1]: its text\n", "3: a link reference definition's"),
    "in a fence": ("- x\n  ~~~\n  [a]: /b\n  ~~~\n", "4: a link reference definition's"),
    "in code": ("- `x[1]: y`\n", "2: a link reference definition's"),
    "file:": ("- [guide]: file:///tmp/guide\n" + DEFINE, "2: a link reference definition's"),
    "next line": ("- [guide]:\n    /docs\n  ===\n" + DEFINE, "2: a link reference"),
    "no-break space": ("- [guide]: /some\u00a0path\n  ===\n" + DEFINE, "2: a link reference"),
    "control": ("- [g]: /a\x01b\n" + DEFINE, "2: a control character, U+0001"),
    "comment": ("- a\n  <!--\n  b\n", "3: an HTML comment's start"),
    "closed comment": ("- a <!-- b -->\n", "2: an HTML comment's start"),
    "HTML, then ===": ("- Q\n  <div>\n  ===\n" + DEFINE, "3: an HTML block"),
    "table": ("- a\n  <table>\n", "3: an HTML block"),
    "a tag alone": ('- a\n\n  <span class="x">\n', "4: an HTML block"),
    "after markers": ("- a\n  1. <pre>\n", "3: an HTML block"),
    "HTML in a fence": ("- x\n  ~~~\n  <div>\n  ~~~\n", "4: an HTML block"),
    "quote": ("- a\n  > q\n", "3: a block quote"),
    "quote's fence": ("- > q\n  10) ~~~\n", "2: a block quote"),
    # #1345's review: B1, the two closing tags after which GitHub shows nothing more
    "</body> inline": ("- A page now ends with </body> as it should.\n", "2: a closing `</body>`"),
    "</HTML > inline": ("- a\n  and </HTML > too\n", "3: a closing `</html>`"),
    "</body at the end": ("- a page ends </body\n  >\n", "2: a closing `</body>`"),
    # N3: the block kinds no case held, and N4: GitHub's `source`
    "processing": ("- a\n  <?php x\n", "3: an HTML block"),
    "declaration": ("- a\n  <!DOCTYPE html>\n", "3: an HTML block"),
    "open pre": ('- a\n  <pre class="x"\n', "3: an HTML block"),
    "summary": ("- a\n  <summary> and text\n", "3: an HTML block"),
    "source": ("- x\n  <source> and text\n  ~~~\n  " + LONG + "\n  ~~~\n", "3: an HTML block"),
    # #1355, item 1: raw HTML outside code, which GitHub drops or lets move the rest of the page
    "</ul> inline": ("- Fixed handling of </ul> tags.\n", "2: raw HTML, `</ul>`"),
    "<table> inline": ("- A row\n  now holds a <table> of its own.\n", "3: raw HTML, `<table>`"),
    "an unknown tag": ('- "reset at <time>". More.\n', "2: raw HTML, `<time>`"),
    "inline spans": ('- <span class="status">Fixed</span>, and <b>so</b>.\n', "2: raw HTML"),
    "a declaration": ("- <![cdata[example, an unclosed declaration\n", "2: raw HTML, `<!["),
    "a processing instruction": ("- a <?x y ?> here\n", "2: raw HTML, `<?x y ?>`"),
    "an unclosed code span": ("- `x and </ul>\n", "2: raw HTML, `</ul>`"),
    "an escaped backtick": ("- \\`<b>` is no code\n", "2: raw HTML, `<b>`"),
    "a code span, then a tag": ("- `x` <b>\n  `y`\n", "2: raw HTML, `<b>`"),
    "in a heading": ("- x\n  ## a <b> heading\n", "3: raw HTML, `<b>`"),
    "after a list item's marker": ("- x\n  - <i>y</i>\n", "3: raw HTML, `<i>`"),
    # item 5: the controls GitHub's renderer reads as blanks in a tag, and a NUL
    "a form feed after a tag's name": ("- <div\fid=x>\n", "2: a control character, U+000C"),
    "a vertical tab": ("- x\n  <pre\v>\n", "3: a control character, U+000B"),
    "a form feed between attributes": ("- <span\fclass=x>\n", "2: a control character"),
    "a NUL": ("- a\x00b\n", "2: a control character, U+0000"),
    "DEL": ("- a\x7fb\n", "2: a control character, U+007F"),
    # Codex round 1 on #1392: a backtick in a link's destination is the URL's; a table's cells
    # are read apart
    "a backtick in a destination": (
        "- See [guide](rev`1), then <time> and `end.\n",
        "2: raw HTML, `<time>`",
    ),
    "across a table's cells": (
        "- A table:\n  | a | b |\n  |---|---|\n  | `x | <time> y` |\n",
        "5: raw HTML, `<time>`",
    ),
    # Codex round 2 on #1392: a destination's nested parentheses; a code span opened before a
    # link, closed in its destination (GitHub shows the tag in both, checked)
    "nested parentheses": (
        "- See [guide](docs/a(b(c))v`1), then <time> and `end.\n",
        "2: raw HTML, `<time>`",
    ),
    "a span into a destination": ("- [a`b](x`y) <time> `z`\n", "2: raw HTML, `<time>`"),
    # Codex rounds 3 and 4 on #1392: GitHub reads the six-space lines as lazy lines of the
    # paragraph, and shows the tag (checked), where markdown-it reads indented code: refused
    "a lazy line": (
        "- 100. item\n      # <time>\n",
        "3: a line less indented than its item's text",
    ),
    "lazy lines": (
        "- 100. item\n      # next\n      reset at <time>.\n",
        "3: a line less indented than its item's text",
    ),
    # a title's backslash before a letter is its own, and its backtick the title's (checked)
    "a title's backslash": (
        '- See [docs](url "C:\\bin`v") <time> `end`\n',
        "2: raw HTML, `<time>`",
    ),
    "in a parenthesized title": (
        "- See [docs](url (C:\\bin`v)) <time> `end`\n",
        "2: raw HTML, `<time>`",
    ),
    # #1392's review, B1 (Codex at `06daa817` first): GFM's bare URL takes a backtick in, so a
    # code span opened there is none, and GitHub drops the tag or opens the table (checked).
    # #1420: refused as a bare URL that holds a backtick or a bracket, before any tag
    "a bare URL's backtick": (
        "- See https://example.org/`<slug>`/files.\n",
        f"2: {BARE}, `https://example.org/``",
    ),
    "a www. URL's backtick": (
        "- See www.example.org/`<table>` here.\n",
        f"2: {BARE}, `www.example.org/``",
    ),
    "a URL's brackets": ("- www.example.org[a](<time>)\n", f"2: {BARE}, `www.example.org[a](`"),
    # Codex at `f52757a6`: no domain, or a letter before the scheme, and GitHub makes no link,
    # so the backtick opens a span and the tag after it is raw (checked)
    "a URL with no host": ("- See https:///`a b` <time> `c`.\n", f"2: {BARE}, `https:///`a`"),
    "a URL mid-word": ("- See xhttps://a.b/`a b` <time> `c`.\n", f"2: {BARE}, `https://a.b/`a`"),
    "through a no-break space": (
        "- See https://example.org/\u00a0`<slug>` here.\n",
        f"2: {BARE}, `https://example.org/\u00a0``",
    ),
    # Codex at `a72720e0` and #1392's re-review (#1420): GitHub decides each URL on its own, so
    # a linked one and one it doesn't link drop the tag that both readings hid (checked)
    "two URLs, one linked": ("- https://a.org/x` https:///y` z` <time> q`\n", f"2: {BARE}"),
    "the second mid-word": ("- See https://a.org/`p xhttps://b.org/`q r` <t> `s.\n", f"2: {BARE}"),
    "the second with no host": ("- See https://a.org/`p https:///`q r` <t> `s.\n", f"2: {BARE}"),
    "two www. URLs": ("- See www.a.org/`p xwww.b.org/`q r` <t> `s.\n", f"2: {BARE}"),
    "the second on the next line": (
        "- See https://a.org/`p\n  xhttps://b.org/`q r` <t> `s.\n",
        f"2: {BARE}, `https://a.org/`p`",
    ),
    # #1420: a backslash ending an unlinked URL escapes the `<` after it, so what follows reads
    # one way linked and another not; GitHub drops `<t>` here (checked)
    "a URL's backslash": ("- See https:///\\<https:///`x> `y <t> `\n", f"2: {BARE}, `https:///\\`"),
    # #1392's review, N2: a closer as long as the opener, and none here is; an image's `![`,
    # which opens an image after a link, as a link's `[` doesn't; a link 32 parentheses deep
    "no closer as long": ("- ``a <b> ` x\n", "2: raw HTML, `<b>`"),
    "an image's opener": ("- ![a [b](c) ](d`e) <time> `f`\n", "2: raw HTML, `<time>`"),
    "32 parentheses deep": (
        "- [a](((((((((((((((((((((((((((((((((x`))))))))))))))))))))))))))))))))) <b> `c`\n",
        "2: raw HTML, `<b>`",
    ),
    # Codex at `3834b514`: a blank ends a bare destination whatever its parentheses' depth, and
    # GitHub links it, the backtick the URL's (checked)
    "an open parenthesis": (
        "- See [guide](a(b`c ) then <time> and `end`.\n",
        "2: raw HTML, `<time>`",
    ),
    # #1574: after a string that nothing as long closes, GitHub opens no span at the last ` here,
    # though one follows: it drops `<t>`, shows an image, closes the list (checked); and a string
    # of 81 opens none, though 81 follow (80 do: checked)
    **{
        f"no span after an unclosed string, {tag}": (
            f"- See `` x `b` y ` {tag} `.\n",
            f"2: {UNCLOSED}, then `{tag}`… on line 2",
        )
        for tag in ("<t>", "<img src=q>", "</ul>")
    },
    **{
        f"no span of 81 backticks, {tag}": (
            f"- x {'`' * 81}\n  a {tag} b\n  z {'`' * 81} y\n",
            f"2: a string of 81 backticks, more than the 80 a code span may open with on GitHub, "
            f"then `{tag}`… on line 3",
        )
        for tag in ("<t>", "<img src=q>", "</ul>")
    },
}
#: Their look-alikes, which a fragment may hold: brackets, `<` and `>` in text, a tag in code
#: (as CHANGELOG.md's own `<repo> <share|all>` line, at a line's start), an autolink, and a tag
#: with text after it on its line, which is inline (Codex round 1 on #1345).
HELD = [
    "- See [a] and [b](/c), and `d[1]`: e.\n",
    "- When a < b and\n  c > d, or a -> b, <3.\n",
    "- `<div>`, `<pre>` and `</table>` in code.\n",
    "- `zab share --revoke\n  <repo> <share|all>`, then more.\n",
    "- See\n  <https://example.org/x>\n",
    "- A Kelvin sign is no tag's letter:\n  <\u212a>\n",  # CommonMark's names are ASCII
    "- Fixed parsing of `</html-widget>` and `</body2>`.\n",  # other elements' names
    # #1355: a tag in code, across a line's end too; an e-mail autolink; an escaped `<`; a tab
    "- `cat </body.txt` now works.\n",
    "- Fixed `</ul>`, `<table>`\n  and `` `<b>` `` in code, <a@example.org>, \\<b>, a\tb.\n",
    "- A fenced tag:\n\n  ~~~\n  a <div> and a </ul>\n  ~~~\n",
    "- ~~~\n  a <time> in a fence opened after the marker\n  ~~~\n",  # (Codex round 1 on #1392)
    "- See [a](x`y) and `<b>` in code.\n",  # a destination's backtick, then a real span
    # Codex round 2 on #1392: no tag in indented code, in a Setext heading's code span, or in a
    # code span of what isn't a table, its rows' cells differing
    "- Example:\n\n      reset at <time>\n",
    "- Use `a|<time>`\n  ---\n",
    "- x\n  | a | b |\n  |---|\n  | `x | <time> y` |\n",
    # #1392's review, B1: a URL in code, in a link's text, an e-mail address, a URL then a blank
    "- See `https://example.org/<slug>` here.\n",
    "- See [docs at www.a.b/`<x>`](y)\n",
    "- Mail a@example.org`<x>` now.\n",
    "- See https://example.org and `<b>` here.\n",
    # #1420: what its refusal asks for instead, a blank before the backtick or the bracket (or
    # the backslash), or the whole URL in code
    "- See https://example.org/ `<ws>`/files, www.a.b [x](y) or `https://a.b/\\<x>`.\n",
    # #1392's review, N2: no link opens in a link's text after a link (`no_link_openers`); a `<…>`
    # destination; 33 parentheses deep is no link, its backtick a span's (all checked)
    "- [a [b](c) ](d`e) <time> `f`\n",
    "- See [x](<a `b>) and `<b>`.\n",
    "- [a]((((((((((((((((((((((((((((((((((x`)))))))))))))))))))))))))))))))))) <b> `c`\n",
    # #1574: a span of 80 backticks; a tag in code before a string that opens no span (checked)
    f"- x {'`' * 80}\n  a <t> b\n  z {'`' * 80} y\n",
    "- See x `b` y ` <t> `, then a lone ``.\n",
    f"- `<t>` {'`' * 81}\n",
]
#: The tags #1345's review found moving or hiding the rest of the page when GitHub renders one
#: mid-line in an entry (`gh api markdown`, its sweep script `rev-sfu-ghsweep.py`, which #1355
#: names): 14 of 297.
SWEEP = ["<div>", "<table>", "<tbody>", "<td>", "<tfoot>", "<th>", "<thead>", "<tr>", "</body>",
         "</html>", "</ul>", "</BODY>", "</Body >", "</html\t>"]  # fmt: skip


@pytest.mark.parametrize("case", list(UNHELD))
def test_what_a_fragment_may_not_hold_is_refused(tmp_path, capsys, case):
    """#1331: a link reference definition, whose label applies to all of CHANGELOG.md, the first
    one given winning, so that `[a]: /evil` turns `[a]` in every other entry into a link (the
    review of #1318, N1); an HTML comment's start, which left open hides every older release on
    GitHub (N2); an HTML block and a block quote, which `parse` doesn't read. Each is refused on
    any line, in code too; `assemble` writes nothing."""
    entry, refusal = UNHELD[case]
    root = tree(tmp_path, n1="Docs\n" + entry, n2="Tests and CI\n- A sibling's entry.\n")
    assert run(root, "check") == 1
    err = capsys.readouterr().err
    assert err.startswith(f"refused: changelog.d/1.md:{refusal}")
    assert err.endswith("(changelog.d/README.md)\n")  # with what to write instead (N5)
    if BARE in refusal:  # what to write instead, for each of the three characters (#1420)
        assert err.endswith(", the bracket or the backslash (changelog.d/README.md)\n")
    assert run(root, "assemble", "0.2.27") == 1
    assert (root / "CHANGELOG.md").read_text() == CHANGELOG


def test_the_sweeps_tags_are_refused_mid_line(tmp_path, capsys):
    """#1355: each tag of #1345's sweep that changed the rest of the page, mid-line as the sweep
    sent it, is refused; in inline code it is taken, but for a closing `</body>` or `</html>`,
    refused even there (#1345)."""
    for k, tag in enumerate(SWEEP):
        root = tree(tmp_path / str(k), n1=f"Docs\n- an entry with {tag} inline\n")
        assert run(root, "check") == 1, tag
        root = tree(tmp_path / f"{k}c", n1=f"Docs\n- an entry with `{tag}` inline\n")
        assert run(root, "check") == tag.lower().startswith(("</body", "</html")), tag
    capsys.readouterr()


@pytest.mark.parametrize(
    ("line", "said"),
    [
        ("- reset at <time>.", "raw HTML, `<time>`"),
        ("- see [a].", None),
        ("[a]: /evil", "a link reference definition's `]:`"),
        ("  a <!-- b", "an HTML comment's start"),
        ("- ends </body>", "a closing `</body>`"),
        ("- a\fb", "a control character, U+000C"),
        ("- `<time>` in code, and <https://example.org>", None),
        ("  ~~~\n  <div>\n  ~~~", None),  # in a fence
        # Codex round 1 on #1392: an opener after a list item's marker, then a tag after it
        ("- ~~~\n  ~~~\n- Fixed <time> output.", "raw HTML, `<time>`"),
        ("- See [guide](rev`1), then <time> and `end.", "raw HTML, `<time>`"),
        ("| a | b |\n|---|---|\n| `x | <time> y` |", "raw HTML, `<time>`"),
        # Codex round 2 on #1392: CHANGELOG.md's blocks read as a fragment's: a fence ends with
        # its item; indented code, a Setext heading and a table whose rows' cells differ hold
        # no tag; a destination's parentheses nest
        ("- ~~~\n  example\n- Reset at <time>.", "raw HTML, `<time>`"),
        ("- Example:\n\n      reset at <time>", None),
        ("- Use `a|<time>`\n  ---", None),
        ("- x\n  | a | b |\n  |---|\n  | `x | <time> y` |", None),
        ("- See [guide](docs/a(b(c))v`1), then <time> and `end.", "raw HTML, `<time>`"),
        ("- [a`b](x`y) <time> `z`", "raw HTML, `<time>`"),
        ("  > <time>", "a block quote"),
        # Codex round 3 on #1392: an HTML block's start ends a paragraph, a code span with it
        # (GitHub shows the `<div>`, checked); a less indented `# <time>` under `- 100. item` is
        # a lazy line of its paragraph on GitHub, where markdown-it reads indented code
        ("- Use `example\n  <div>\n  end`", "raw HTML, `<div>`"),
        ("- 100. item\n      # <time>", "a line less indented than its item's text"),
        # Codex round 4 on #1392: the lines after such a line are lazy too, on GitHub; a title's
        # backslash before a letter
        (
            "- 100. item\n      # next\n      reset at <time>.",
            "a line less indented than its item's text",
        ),
        ('- See [docs](url "C:\\bin`v") <time> `end`', "raw HTML, `<time>`"),
        ("- See [guide](a(b`c ) then <time> and `end`.", "raw HTML, `<time>`"),
        # #1392's review, B1: a bare URL's backtick, in CHANGELOG.md's own text too, refused as
        # such (#1420); and a backslash in one
        ("- See https://example.org/`<slug>`/files.", BARE),
        ("- See https:///`a b` <time> `c`.", BARE),
        ("- See https:///\\<https:///`x> `y <time> `", BARE),
    ],
)
def test_changelog_md_is_held_to_the_fragments_rules(tmp_path, capsys, line, said):
    """#1355, item 3: CHANGELOG.md's own text, the version PR's written by hand, is held to the
    fragments' rules: `check` and `assemble` refuse what a fragment may not hold, naming the
    line, and write nothing."""
    text = CHANGELOG.replace("- Shipped.\n", f"- Shipped.\n{line}\n")
    root = tree(tmp_path, text, n5="Docs\n- Five.\n")
    n = text.split("\n").index(line.split("\n")[0]) + 1
    marks = ("<time>", "<div>", "# ")  # the line refused: a tag's, or a lazy heading's
    n += next((k for k, part in enumerate(line.split("\n")) if any(m in part for m in marks)), 0)
    if said is None:
        assert run(root, "check") == 0
        return
    assert run(root, "check") == 1
    assert capsys.readouterr().err.startswith(f"refused: CHANGELOG.md:{n}: {said}")
    assert run(root, "assemble", "0.2.27") == 1
    assert (root / "CHANGELOG.md").read_text() == text and (root / "changelog.d/5.md").exists()


def test_a_title_left_open_is_read_in_linear_time():
    """Codex at `3834b514`: a link's title of backslashes and no closing delimiter took the
    title pattern's backtracking exponential time, 61 ms for 30 and 1.6 times more for each one
    more: 90, which a fragment's line holds, would have hung the `changelog` job. 5,000, which
    CHANGELOG.md's own lines may hold, in each of the three title forms, through the fragment
    check's reading and CHANGELOG.md's, take milliseconds now: an absolute bound with room."""
    start = time.process_time()
    for quote in "\"'(":
        for n in (90, 5_000):
            assert cl.raw_tag(f"[a](b {quote}" + "\\" * n) is None
            assert cl.TITLE.match(quote + "\\" * n) is None
        cl.scan(f"# Changelog\n\n- [a](b {quote}" + "\\" * 5_000 + "\n")
    # #1392's review, N1: a table's delimiter row of 64,000 blanks and no end, under its header
    cl.scan("# Changelog\n\n- A table:\n  | a |\n  |-" + " " * 64_000 + "x\n")
    assert cl.DELIMITER.fullmatch("|-" + " " * 64_000 + "x") is None
    # and bare URLs, each read once (#1392's review, B1)
    assert cl.raw_tag("www." * 64_000) is None
    assert cl.raw_tag("https://a" * 20_000 + " `x`") is None
    assert cl.raw_tag("x" + "www." * 64_000 + "`") == 1  # one that holds a backtick (#1420)
    assert time.process_time() - start < 1


@pytest.mark.parametrize(
    ("entry", "said"),
    [
        # the string's line and the tag's, and what to write instead
        ("- See `` x\n  `b` y ` <t> `.\n", f"2: {UNCLOSED}, then `<t>`… on line 3, "),
        (f"- x {'`' * 90}\n  a <t> b\n  z {'`' * 90}\n", "2: a string of 90 backticks, "),
        ("- See `` x <t> y.\n", "2: raw HTML, `<t>`"),  # raw here too: refused as before
        # what the refusal asks for: the string closed, or its backticks escaped
        ("- See `` x `b` y ` <t> ` ``.\n", None),
        ("- See \\`\\` x `b` y ` <t> `.\n", None),
    ],
)
def test_a_tag_after_a_string_github_may_open_no_span_at_is_refused(tmp_path, capsys, entry, said):
    """#1574: at a backtick string that GitHub may open no code span at, one that nothing as
    long closes or one of more than 80, with a tag after it in code or not, the refusal names
    the string and the tag's line, and says what to write instead; a tag outside code anyway is
    refused as raw HTML, as before; and what the refusal asks for is taken."""
    root = tree(tmp_path, n1="Docs\n" + entry)
    if said is None:
        assert run(root, "check") == 0, capsys.readouterr().err
        return
    assert run(root, "check") == 1
    err = capsys.readouterr().err
    assert err.startswith(f"refused: changelog.d/1.md:{said}"), err
    fix = (
        "close it with one as long, or put a backslash before each of its backticks, `` \\` ``"
        if UNCLOSED in said
        else "write one of 80 or fewer"
        if "backticks" in said
        else "name a tag in inline code, as `` `<div>` ``"
    )
    assert err.endswith(f"{fix} (changelog.d/README.md)\n"), err


def test_backtick_strings_of_many_lengths_are_read_in_linear_time():
    """#1574: paragraphs of over 60,000 characters in backtick strings, of every length up to
    350 each with no closer, of each length up to 80 in turn each closed, or of many lengths in
    turn, closed or not, the shapes that would work a reading keeping cmark-gfm's cache of
    lengths, are read in milliseconds; with a tag after a string that GitHub may open no span
    at, each is refused. An absolute bound with room, as the test above."""
    start = time.process_time()
    unclosed = "".join("`" * k + " x " for k in range(1, 351))
    closed = "".join("`" * (k % 80 + 1) + " <t> " + "`" * (k % 80 + 1) + " " for k in range(750))
    turns = " ".join("`" * (k * 7919 % 97 + 1) for k in range(1_300))
    assert len(unclosed) > 60_000 and len(closed) > 60_000 and len(turns) > 60_000
    assert cl.raw_tag(unclosed) is None and cl.raw_tag(closed) is None
    span = "`" * 351 + " <t> " + "`" * 351  # in code here, after the strings with no closer
    assert cl.raw_tag(unclosed + span) == 0 and cl.raw_tag(closed + "`` x ` <t> `") == len(closed)
    assert cl.raw_tag(turns) is None and cl.raw_tag(turns + " <t>") is not None
    cl.scan(f"# Changelog\n\n- {unclosed}\n- {closed}\n- {turns}\n")
    assert time.process_time() - start < 1


def test_a_carriage_return_in_changelog_md_is_refused(tmp_path, capsys):
    """Codex round 1 on #1392: CHANGELOG.md is read as bytes, so that a carriage return isn't
    taken for a line's end and dropped by the next `assemble`."""
    root = tree(tmp_path, n5="Docs\n- Five.\n")
    (root / "CHANGELOG.md").write_bytes(CHANGELOG.replace("- Shipped.", "- Shipped.\r").encode())
    assert run(root, "check") == 1
    err = capsys.readouterr().err
    assert err.startswith("refused: CHANGELOG.md:") and "a carriage return" in err


def test_what_check_takes_it_still_takes_once_assembled(tmp_path, capsys):
    """Codex round 1 on #1392: every fragment `check` takes, assembled into CHANGELOG.md, is
    taken there too by the scan of CHANGELOG.md: its fences, code spans and links read alike."""
    root = tree(tmp_path, **{f"n{k}": "Docs\n" + entry for k, entry in enumerate(HELD)})
    assert run(root, "assemble", "0.2.27") == 0
    assert run(root, "check") == 0, capsys.readouterr().err


def test_what_a_fragment_may_hold_is_taken(tmp_path, capsys):
    """#1331: brackets, `<` and `>`, tags in code and an autolink are no definition, comment,
    HTML block or quote."""
    root = tree(tmp_path, **{f"n{k}": "Docs\n" + entry for k, entry in enumerate(HELD)})
    assert run(root, "check") == 0
    assert capsys.readouterr().out == f"{len(HELD)} fragments: ok\n"


#: The review of #1318's stricter oracle (`rev-cl-mangle.py`), in small: an entry before and one
#: after each fragment, whose text a definition would turn into links, and what follows a section.
PREV = ["- PREV entry with [a] and [guide] and [g] and [foo] in it", "  and a second line."]
NEXT = ["- NEXT entry with [a] and [guide] and [g] and [foo] in it", "  and a second line."]
AFTER = ["", "**Tests and CI**", "", "- more", "", "## 0.2.27", "", "OLDER notes", ""]
ORACLE_FIRST = ["- x", "- - x", "- 1. x", "- ***", "- * * *", "- ___", "- ## h", "- ~~~",
                "- ```", "- Item", "- ===", "- -", "- 2. x", "- <div>", "- > q", "- [a]: /b",
                "- <!-- c"]  # fmt: skip
ORACLE_MARKERS = ["- ", "* ", "+ ", "1. ", "2. ", "1) ", "10) ", "-  ", "1.   ", "- - ",
                  "-     ", "-\t", "1.\t", "## ", "-", "1.", "* * ", "- 1. "]  # fmt: skip
ORACLE_BODIES = ["text", "~~~", "~~~", "```", "````", "~~~~", LONG, "`` `x` ``", "- - -", "***",
                 "* * *", "___", "_ _ _", "---", "===", "-", "=", "--", "", "# h", "#", "- x",
                 "1. x", "2. x", "    x", "[a]", "a <b> c", "~~~\u00a0"]  # fmt: skip
ORACLE_UNHELD = ["<div>", "</div>", "<!--", "<pre>", "<?x", "> q", "> ~~~", "[a]: /b", "[a]:",
                 "[guide]: /docs(", "[g]: file:///x", "[foo]: <x> 't'"]  # fmt: skip
ORACLE_INDENTS = [" " * n for n in (2, 2, 2, 3, 4, 4, 5, 6, 6, 7, 8, 9, 10, 11, 12)] + [
    "  \t", "   \t", "    \t"]  # fmt: skip


def _oracle_fragment(rng) -> list[str]:
    lines = [rng.choice(ORACLE_FIRST)]
    for _ in range(rng.randint(1, 8)):
        r = rng.random()
        body = rng.choice(ORACLE_UNHELD if rng.random() < 0.03 else ORACLE_BODIES)
        if r < 0.3:
            lines.append(rng.choice(ORACLE_INDENTS) + rng.choice(ORACLE_MARKERS) + body)
        elif r < 0.42:
            lines.append("")
        elif r < 0.5:
            lines.append(rng.choice(ORACLE_FIRST[:13]))
        else:
            lines.append(rng.choice(ORACLE_INDENTS) + body)
    return lines


def _tokens(tokens) -> list:
    """Each token as the oracle compares it, its inline children included, and last whether it
    is hidden: a tight list's paragraphs are (Codex round 1 on #1345)."""

    def one(t, kids=None):
        attrs = tuple(sorted((t.attrs or {}).items()))
        return (t.type, t.tag, t.nesting, t.content, t.markup, t.info, t.level, attrs, kids,
                t.hidden)  # fmt: skip

    return [one(t, tuple(one(c) for c in t.children or ())) for t in tokens]


def _shown(items: list[list]) -> list[list]:
    """The items' tokens but for whether a top-level item's own paragraph is hidden: the
    tightness of the section's list, which is the whole list's, not an entry's. A nested list's
    paragraphs, and every other token, are compared whole (Codex round 2 on #1345)."""
    own = ("paragraph_open", "paragraph_close")
    return [[t[:-1] if t[0] in own and t[6] == 2 else t for t in item] for item in items]


def _items(md, lines: list[str]) -> tuple[list[list], list, dict]:
    """The Docs section's top-level items, each its tokens; the tokens after its list; and
    markdown-it's env, which holds the document's link reference definitions."""
    env: dict = {}
    tokens = _tokens(md.parse("\n".join(["**Docs**", "", *lines, *AFTER]), env))
    assert tokens[3][:2] == ("bullet_list_open", "ul") and tokens[3][6] == 0
    items, end = [], 4
    for end in range(4, len(tokens)):
        if tokens[end][0] == "bullet_list_close" and tokens[end][6] == 0:
            break
        if tokens[end][0] == "list_item_open" and tokens[end][6] == 1:
            start = end
        if tokens[end][0] == "list_item_close" and tokens[end][6] == 1:
            items.append(tokens[start : end + 1])
    return items, tokens[end + 1 :], env


def test_no_accepted_fragment_changes_how_its_own_or_another_entry_reads(tmp_path):
    """#1331, the review of #1318's stricter oracle in small (its full runs: 360,000 fragments,
    0 changed, in the PR): each fragment `check` takes, assembled between two other entries and
    before another section and an older release, gives each of the three entries the tokens it
    has alone, inline ones included (markdown-it-py's CommonMark), and leaves what follows the
    section as it was. The other entries hold `[a]`, `[guide]`, `[g]` and `[foo]`, which a
    definition anywhere would make links. And the oracle sees what the rules refuse: among the
    fragments refused, some would have changed another entry. 0.5 s here.

    One difference is allowed, and only where the section's list is loose: a blank line between
    two blocks of one entry, `- one` / `` / `  two`, loosens the whole list, so markdown-it shows
    every entry of the section as a paragraph (each paragraph token's `hidden`). That is
    CommonMark's, which `assemble` can't change, and CHANGELOG.md's own entries of more than one
    paragraph loosen 14 of its lists already (Codex round 1 on #1345)."""
    import random

    from markdown_it import MarkdownIt

    md, rng, path = MarkdownIt("commonmark"), random.Random(1331), tmp_path / "1.md"  # noqa: S311
    (prev,), after, _ = _items(md, PREV)
    (nxt,), _, _ = _items(md, NEXT)
    accepted, caught, loose = 0, 0, 0
    for _ in range(1500):
        lines = _oracle_fragment(rng)
        path.write_text("Docs\n" + "\n".join(lines) + "\n")
        try:
            body = cl.parse(path)[1]
        except cl.Refused:
            got, rest, env = _items(md, PREV + lines + NEXT)
            caught += bool(env.get("references")) and (got[0] != prev or got[-1] != nxt)
            continue
        accepted += 1
        own, _, _ = _items(md, body)
        got, rest, env = _items(md, PREV + body + NEXT)
        assert (rest, env) == (after, {}), lines
        if got != [prev, *own, nxt]:  # loose: a paragraph of a top-level item shown
            loose += 1
            assert _shown(got) == _shown([prev, *own, nxt]), lines
            assert any(t[0] == "paragraph_open" and t[6] == 2 and not t[-1] for t in got[0])
    assert accepted > 500 and caught > 20 and loose > 20, (accepted, caught, loose)


def test_a_blank_line_in_an_entry_loosens_its_sections_list_and_nothing_else():
    """Codex round 1 on #1345: `- one` / `` / `  two` makes the section's list loose, as
    CommonMark has it, so `PREV` is shown as a paragraph beside it; its tokens are otherwise
    those it has alone, and so are the fragment's."""
    from markdown_it import MarkdownIt

    md = MarkdownIt("commonmark")
    (prev,), _, _ = _items(md, PREV)
    own, _, _ = _items(md, ["- one", "", "  two"])
    got, _, env = _items(md, [*PREV, "- one", "", "  two"])
    assert got[0] != prev and _shown(got) == _shown([prev, *own]) and env == {}
    assert md.render("\n".join([*PREV, "- one", "", "  two"])).startswith("<ul>\n<li>\n<p>PREV")


#: The review of #1292's B1: fragments whose line CommonMark reads at the document's level (a
#: thematic break, or an item's text past column 2, which an HTML block or a block quote then
#: ends), where a fence `parse` placed in an item runs to the end of CHANGELOG.md.
ESCAPES = {
    "- - -": ("- - -\n  ~~~\n- z, an entry\n", "2: a thematic break"),
    "- --": ("- --\n  ~~~\n- z, an entry\n", "2: a thematic break"),
    "***": ("-  x\n  ***\n   ~~~\n- z, an entry\n", "2: an entry's text starts right after"),
    "<div>": ("-  x\n  <div>\n\n   ~~~\n- z, an entry\n", "2: an entry's text starts right"),
    "> q": ("-  x\n  > q\n\n   ~~~\n- z, an entry\n", "2: an entry's text starts right after"),
    "closer at 5": ("- - -\n  ~~~\n     ~~~\n", "2: a thematic break"),
}


@pytest.mark.parametrize("case", list(ESCAPES))
def test_no_fragment_line_is_read_at_the_documents_level(tmp_path, capsys, case):
    """The review of #1292, B1: each fragment is refused, at the line CommonMark would read at
    the document's level, where the base refused it as never closed; `assemble` writes nothing."""
    entry, refusal = ESCAPES[case]
    root = tree(tmp_path, n1="Docs\n" + entry, n2="Tests and CI\n- A sibling's entry.\n")
    assert run(root, "check") == 1
    assert capsys.readouterr().err.startswith(f"refused: changelog.d/1.md:{refusal}")
    assert run(root, "assemble", "0.2.27") == 1
    assert (root / "CHANGELOG.md").read_text() == CHANGELOG


def test_an_assembled_fence_never_runs_past_its_entry(tmp_path, capsys):
    """The review of #1292, B1: fragments whose fences `parse` closes at their item's end, an
    open one included, assembled between other entries and before `## 0.2.26`: as CommonMark
    reads CHANGELOG.md (markdown-it-py, a dependency), no code block holds a line of the next
    entry, of the next section or of the release before."""
    from markdown_it import MarkdownIt

    fences = {
        "n1": "Docs\n- An item's fence, open:\n  ~~~\n  code\n- And the entry after it.\n",
        "n2": "Docs\n- A nested one:\n  - ~~~\n    code\n  text after it\n",
        "n3": "Docs\n- A break inside:\n  ***\n  ~~~\n  code\n- z, an entry\n",
        "n4": "Tests and CI\n- A sibling's entry.\n",
    }
    root = tree(tmp_path, **fences)
    assert run(root, "check") == 0
    assert run(root, "assemble", "0.2.27") == 0
    capsys.readouterr()
    text = (root / "CHANGELOG.md").read_text()
    assert text.count("~~~") == 3
    code = "".join(
        t.content for t in MarkdownIt("commonmark").parse(text) if t.type in ("fence", "code_block")
    )
    for after in ("And the entry after it.", "text after it", "z, an entry", "A sibling's entry.",
                  "An older docs entry.", "Tests and CI", "0.2.26", "Shipped."):  # fmt: skip
        assert after not in code, after


@pytest.mark.parametrize(
    ("name", "content", "refusal"),
    [
        ("1.md", "Doc\n- Typo.\n", "changelog.d/1.md:1: unknown section 'Doc': the first line"),
        ("1.md", "**Docs**\n- Bold.\n", "changelog.d/1.md:1: unknown section '**Docs**'"),
        ("1.md", "Docs\n\n\n", "changelog.d/1.md: no entry after its section line"),
        ("1.md", "Docs\n\nNo bullet.\n", "changelog.d/1.md:3: an entry starts with `- `"),
        ("1.md", "Docs\n-  \n  Text.\n", "changelog.d/1.md:2: an entry starts with `- ` and its"),
        ("1.md", "Docs\n- One\n one space.\n", "changelog.d/1.md:3: a line of an entry starts"),
        (
            "1.md",
            "Docs\n- Open:\n  ~~~text\n  x\n",
            "changelog.d/1.md: its fence ~~~ is never closed",
        ),
        ("1.md", "Docs\n- One.\n- \n", "changelog.d/1.md:3: an entry starts with `- ` and"),
        ("1.md", "Docs\n- ``` `x` ```\n  " + "z" * 99 + "\n", "changelog.d/1.md:3: 101 chara"),
        ("1.md", "Docs\n- One\nflush left.\n", "changelog.d/1.md:3: a line of an entry starts"),
        ("1.md", "Docs\n- " + "y" * 99 + "\n", "changelog.d/1.md:2: 101 characters; CHANGELOG"),
        ("1.md", "Docs\r\n- CRLF.\r\n", "changelog.d/1.md: a carriage return"),
        ("1.md", b"Docs\n- \xff\n", "changelog.d/1.md: not UTF-8"),
        ("notes.txt", "Docs\n- Not .md.\n", "changelog.d/notes.txt: not a fragment"),
        (".hidden.md", "Docs\n- Hidden.\n", "changelog.d/.hidden.md: not a fragment"),
    ],
)
def test_check_refuses_a_bad_fragment_and_assemble_writes_nothing(
    tmp_path, capsys, name, content, refusal
):
    root = tree(tmp_path, n2="Docs\n- Good.\n")
    path = root / "changelog.d" / name
    path.write_bytes(content if isinstance(content, bytes) else content.encode())
    for args in (["check"], ["show"], ["assemble", "0.2.27"]):
        assert run(root, *args) == 1
        assert capsys.readouterr().err.startswith(f"refused: {refusal}")
    assert (root / "CHANGELOG.md").read_text() == CHANGELOG
    assert path.exists() and (root / "changelog.d/2.md").exists()


def test_a_directory_or_a_link_in_changelog_d_is_refused(tmp_path, capsys):
    """A link could make CI read, or `assemble` delete, a file outside the checkout."""
    root = tree(tmp_path)
    (root / "changelog.d/sub.md").mkdir()
    (tmp_path / "outside").write_text("Docs\n- Outside.\n")
    (root / "changelog.d/link.md").symlink_to(tmp_path / "outside")
    assert run(root, "check") == 1
    assert "changelog.d/link.md, changelog.d/sub.md: not a fragment" in capsys.readouterr().err
    other = tree(tmp_path / "other")
    shutil.rmtree(other / "changelog.d")
    (other / "changelog.d").symlink_to(root / "changelog.d")
    assert run(other, "check") == 1
    assert "changelog.d is a symbolic link" in capsys.readouterr().err
    (other / "changelog.d").unlink()
    (other / "changelog.d").mkdir()
    (other / "CHANGELOG.md").unlink()
    (other / "CHANGELOG.md").symlink_to(root / "CHANGELOG.md")
    assert run(other, "assemble", "0.2.27") == 1
    assert capsys.readouterr().err == "refused: CHANGELOG.md is not a regular file\n"
    assert (other / "CHANGELOG.md").is_symlink() and (
        root / "CHANGELOG.md"
    ).read_text() == CHANGELOG


ARABIC = "\u0660.2.27"  # an Arabic-Indic zero, which `\\d` would take
BOLD = "# Changelog\n\n## Unreleased\n\n**Docs**\n\n- Docs.\n\n{}\n\n- Moved.\n"


@pytest.mark.parametrize(
    ("version", "changelog", "refusal"),
    [
        ("0.2.27rc1", CHANGELOG, "'0.2.27rc1' is no release version X.Y.Z"),
        ("Unreleased", CHANGELOG, "'Unreleased' is no release version X.Y.Z"),
        ("0.2.26", CHANGELOG, "CHANGELOG.md already has ## 0.2.26"),
        ("0.2.27", "# Changelog\n\n## 0.2.26\n", "nothing to assemble"),
        ("0.2.27", "# Changelog\n\n## Unreleased\n\n- Loose.\n", "CHANGELOG.md:5: text under"),
        ("0.2.27", "# Changelog\n\n## Unreleased\n\n**Upgrade notes.**\n", "CHANGELOG.md:5: ##"),
        (ARABIC, CHANGELOG, f"{ARABIC!r} is no release version X.Y.Z"),
        ("0.2.27", BOLD.format("**The files host**, later"), "CHANGELOG.md:9: ## Unreleased has"),
        ("0.2.27", BOLD.format("**Tests and CI** "), "CHANGELOG.md:9: ## Unreleased has '**Tests"),
    ],
)
def test_assemble_refusals(tmp_path, capsys, version, changelog, refusal):
    """A bold line under `## Unreleased` that isn't exactly a section's heading would fold its
    entries into the section above; a version takes ASCII digits alone."""
    root = tree(tmp_path, changelog)
    assert run(root, "assemble", version) == 1
    assert capsys.readouterr().err.startswith(f"refused: {refusal}")
    assert (root / "CHANGELOG.md").read_text() == changelog


def test_a_fragment_left_beside_a_new_release_section_is_refused(tmp_path, capsys):
    """CI's `check --base HEAD^1`: a fragment merged after the version PR ran `assemble` stays
    beside the new `## X.Y.Z`, which would ship without it. A tree that adds no release section
    keeps its fragments, and a base git can't read refuses."""
    root = tree(tmp_path, n5="Docs\n- Five.\n")
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.org"]
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    for args in (["init", "-q"], ["add", "CHANGELOG.md"], ["commit", "--no-gpg-sign", "-qm", "b"]):
        subprocess.run([*git, *args], check=True, env=env)  # noqa: S603 - git, an argv
    assert run(root, "check", "--base", "HEAD") == 0
    (root / "CHANGELOG.md").rename(root / "kept.md")
    (root / "CHANGELOG.md").symlink_to(root / "kept.md")
    assert run(root, "check", "--base", "HEAD") == 1
    assert capsys.readouterr().err == "refused: CHANGELOG.md is not a regular file\n"
    (root / "CHANGELOG.md").unlink()
    (root / "kept.md").rename(root / "CHANGELOG.md")
    assert run(root, "check", "--base", "nonesuch") == 1
    assert "can't read CHANGELOG.md at nonesuch" in capsys.readouterr().err
    (root / "CHANGELOG.md").write_text(CHANGELOG.replace("## 0.2.26", "## 0.2.27\n\n## 0.2.26"))
    assert run(root, "check", "--base", "HEAD") == 1
    assert capsys.readouterr().err.startswith(
        "refused: changelog.d/5.md: left when ## 0.2.27 was assembled"
    )
    (root / "changelog.d/5.md").unlink()
    assert run(root, "check", "--base", "HEAD") == 0


def test_a_fragment_assemble_cannot_delete_is_named(tmp_path, capsys, monkeypatch):
    root = tree(tmp_path, n5="Docs\n- Five.\n", n6="Docs\n- Six.\n")

    def unlink(path: Path) -> None:
        raise PermissionError(f"denied: {path.name}")

    monkeypatch.setattr(Path, "unlink", unlink)
    assert run(root, "assemble", "0.2.27") == 1
    assert capsys.readouterr().err == (
        "refused: ## 0.2.27 written, but denied: 5.md: delete by hand: "
        "changelog.d/5.md changelog.d/6.md\n"
    )
    assert "- Six." in (root / "CHANGELOG.md").read_text()


def test_the_files_are_utf_8_whatever_the_locale(tmp_path):
    """Under `LC_ALL=C` without UTF-8 mode, Python's default encoding is ASCII: git's output,
    CHANGELOG.md, what `show` prints and what `assemble` writes are still UTF-8."""
    root = tree(tmp_path, CHANGELOG.replace("Shipped.", "Shipped — §1."), n5="Docs\n- Five §.\n")
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.org"]
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    env |= {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
    tool = [sys.executable, str(Path(cl.__file__)), "--root", str(root)]
    for argv in (
        [*git, "init", "-q"],
        [*git, "add", "CHANGELOG.md"],
        [*git, "commit", "--no-gpg-sign", "-qm", "b"],
        [*tool, "check", "--base", "HEAD"],
        [*tool, "show", "0.2.27"],
        [*tool, "assemble", "0.2.27"],
    ):
        done = subprocess.run(argv, check=True, env=env, capture_output=True)  # noqa: S603
        if "show" in argv:
            shown = done.stdout.decode()
    assert "- Five §." in shown and shown in (root / "CHANGELOG.md").read_text(encoding="utf-8")


def test_an_unreadable_file_is_refused_without_a_traceback(tmp_path, capsys):
    root = tree(tmp_path, n5="Docs\n- Five.\n")
    (root / "CHANGELOG.md").write_bytes(b"# Changelog\n\n\xff\n")
    assert run(root, "show", "0.2.27") == 1
    assert capsys.readouterr().err.startswith("refused: CHANGELOG.md: not UTF-8 (invalid start")
    if os.geteuid() != 0:  # root reads it anyway
        (root / "changelog.d/5.md").chmod(0)
        assert run(root, "check") == 1
        assert capsys.readouterr().err.startswith("refused: [Errno 13] Permission denied: ")

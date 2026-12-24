#!/usr/bin/env python3
"""The CHANGELOG's fragments (#1274; changelog.d/README.md).

    python3 tools/changelog.py check [--base REV]
    python3 tools/changelog.py show [X.Y.Z]
    python3 tools/changelog.py assemble X.Y.Z

Each pull request adds its entry as a fragment, `changelog.d/<issue or slug>.md`, rather than
under `CHANGELOG.md`'s headings, so that sibling pull requests don't conflict there. A fragment's
first line names its section, one of `SECTIONS`; the rest is the entry, as CHANGELOG writes it.

- `check` refuses a fragment with an unknown section, no entry, or lines that aren't wrapped as
  CHANGELOG's are: a bullet, `- `, then indented lines, each at most `WIDTH` characters outside a
  fenced block; and one that holds, on any line, what would change how the rest of CHANGELOG.md
  reads, or what `check` doesn't read (`UNREAD`): a link reference definition's `]:`, an HTML
  comment's start, a closing `</body>` or `</html>`, an HTML block, a block quote, a control
  character (`CONTROL`), raw HTML outside code (`RAW`; code as `raw_tag` reads it), a `RAW`
  in code or not after a backtick string that GitHub may open no code span at (#1574), a bare
  URL that holds a backtick, a bracket or a backslash (`WEB_HELD`). It holds CHANGELOG.md to the
  same (`scan`), so that the version PR's hand-written text is covered too (#1355). With `--base`,
  the commit before (CI's `changelog` job: the merge's first parent), it also refuses any
  fragment left when this tree adds a release's `## X.Y.Z`: one merged after the version PR ran
  `assemble` would miss that release's notes.

  What `check` reads of Markdown it reads by hand, where GitHub reads it with cmark-gfm, and
  the two can read an entry apart: attacks with GitHub's renderer as the judge found such
  shapes three times (#1420, #1574, #1578). So `check` catches raw HTML written by accident, as
  a placeholder like `<ws>` left outside code, which GitHub drops; it is no proof against an
  entry crafted to pass it. changelog.d/README.md names the shapes known to pass with a tag
  that GitHub shows raw. A fragment is still reviewed before it merges, as every change is, and
  a change from a pull request on the public repository is reviewed and merged by the
  maintainer (CONTRIBUTING.md).
- `show` prints the release section that `assemble` would write, and names the fragments it would
  delete.
- `assemble X.Y.Z`, in the version PR, writes `## X.Y.Z` into CHANGELOG.md: `**Changes since
  <previous>**`, then each section in `SECTIONS` order, the entries still under `## Unreleased`
  first, which it replaces, then the fragments, by name. It deletes the fragments. The summary
  and the upgrade notes are written above `**Changes since …**` by hand.

The standard library, and git for `--base`. Exit status 1 on any refusal, with nothing written,
but for a fragment `assemble` couldn't delete once it wrote CHANGELOG.md, which it names.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from bisect import bisect_right
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: CHANGELOG's sub-headings, in a release section's order.
SECTIONS = (
    "The admin server",
    "The files host",
    "The bridge, on the participants' VMs and your own machines",
    "Workshop scripts and the admin bot",
    "Deploying",
    "Images",
    "Docs",
    "Tests and CI",
    "Known limits",
)
WIDTH = 100  # pyproject.toml's line-length, which CHANGELOG wraps at
FRAGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.md")
HEADING = re.compile(r"\*\*(.+)\*\*")
RELEASE = re.compile(r"## ([0-9]+\.[0-9]+\.[0-9]+)(?![0-9])")
#: A fence's marker, after spaces and tabs only: a no-break space is no indent, nor a blank
#: after a closing fence (Codex round 3 on #1345).
FENCE = re.compile(r"[ \t]*(`{3,}|~{3,})")
#: A list item's marker, at the start of a line's text, then the spaces before its own text,
#: as CommonMark reads one: a bullet, or an ordered item's number (Codex round 1 on #1292).
#: `parse` reads lists, fences, Setext headings and thematic breaks as markdown-it-py's
#: CommonMark does, on each of 180,000 random entries of #1292's fuzz (#1299). What it doesn't
#: read, it refuses (`UNREAD`, #1331): a link reference definition, an HTML block or comment, a
#: block quote.
MARKER = re.compile(r"([-+*]|[0-9]{1,9}[.)])(?=[ \t]|$)")
#: A line's indent and list markers, before its text (`_unread`).
MARKERS = re.compile(r"(?:[ \t]*(?:[-+*]|[0-9]{1,9}[.)])(?=[ \t]|$))*[ \t]*")
#: An HTML block's first line, after its indent and markers, as CommonMark starts one: its
#: seven kinds, the seventh, a complete open or closing tag alone on its line, taken wherever it
#: is, where CommonMark takes it only where it doesn't go on with a paragraph. A tag with text
#: after it on its line, as `<span class="x">Fixed</span>`, is inline (Codex round 1 on #1345).
#: The sixth kind's names are CommonMark 0.31's, markdown-it-py's, with `source` from 0.29's,
#: which GitHub's renderer follows (#1345's review, N4).
HTML_BLOCK = re.compile(
    r"<(?:script|pre|style|textarea)(?:[ \t>]|$)|<!--|<\?|<![A-Za-z]|(?-i:<!\[CDATA\[)"
    r"|</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd"
    r"|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset"
    r"|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol"
    r"|optgroup|option|p|param|search|section|source|summary|table|tbody|td|tfoot|th|thead|title|tr"
    r"|track|ul)(?:[ \t]|/?>|$)"
    r"|(?:<[A-Za-z][A-Za-z0-9-]*(?:[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*"
    r"(?:[ \t]*=[ \t]*(?:[^ \t\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*[ \t]*/?>"
    r"|</[A-Za-z][A-Za-z0-9-]*[ \t]*>)[ \t]*$",
    re.IGNORECASE | re.ASCII,  # a Kelvin sign is no `k` (Codex round 2 on #1345)
)
#: What a fragment may not hold anywhere, a fence's text included, with why (#1331; the review of
#: #1318, N1 and N2): what would change how CHANGELOG.md reads past the fragment's own entry. A
#: link reference definition's label applies to the whole document, the first one given winning,
#: so that `[a]: /x` in one entry turns `[a]` in every other into a link; every definition, a
#: footnote's too, has its `]:`. An HTML comment left open hides the rest of the page on GitHub,
#: every older release with it, and so does a closing `</body>` or `</html>` anywhere in a line,
#: in any case (#1345's review, B1: of 142 element names sent through GitHub's renderer, only
#: these two). `_unread` refuses an HTML block and a block quote too, which `parse` doesn't read:
#: a `~~~` in a `<div>` block is no fence, and a fence after a `>` can stay open to the entry's
#: end, so that what follows the fragment changes it. Each with why, and what to write instead.
UNREAD = (
    (re.compile(r"\]:"), "a link reference definition's `]:`, whose label would apply to all of "
     "CHANGELOG.md", "write a link inline, `[text](url)`, and in code put a blank before the "
     "colon"),
    (re.compile(r"<!--"), "an HTML comment's start, which left open hides the rest of "
     "CHANGELOG.md on GitHub", "describe the comment in words"),
    # the whole tag name, then what may follow it in a tag: `</html-widget>` is another
    # element (Codex on #1345's review round), and `cat </body.txt` none (#1355, item 5)
    (re.compile(r"</body(?=[ \t/>]|$)"), "a closing `</body>`, after which GitHub shows nothing "
     "more of CHANGELOG.md", "describe the tag in words"),
    (re.compile(r"</html(?=[ \t/>]|$)"), "a closing `</html>`, after which GitHub shows nothing "
     "more of CHANGELOG.md", "describe the tag in words"),
)  # fmt: skip
#: Every C0 control character but the tab, and DEL (#1355, item 5): GitHub's renderer takes a
#: form feed or a vertical tab for a blank in a tag, so that `<div\fid=x>` starts an HTML block
#: that `_unread`, which knows blanks and tabs, doesn't see; typed on purpose, none shows in a
#: diff. A carriage return has a refusal of its own.
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
#: A raw HTML tag's start, outside code (#1355, item 1): `<` then a letter (an open tag), `/` (a
#: closing tag), `!` (a comment or a declaration) or `?` (a processing instruction). Of 142
#: element names sent through GitHub's renderer mid-line (#1345's review), the table's tags, an
#: unclosed `<div>` and `</ul>` move the rest of the page into the entry's item or out of its
#: list, and GitHub drops an unknown tag such as `<time>` from what it shows: none is allowed.
RAW = re.compile(r"<[A-Za-z/!?]")
#: An autolink, which is no tag (CommonMark): a URI's, its scheme 2 to 32 characters, or an
#: e-mail address's.
AUTOLINK = re.compile(
    r"<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\x00-\x20<>]*>"
    r"|<[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*>"
)
#: GFM's extended autolink: a bare `http://`, `https://`, `ftp://` or `www.` URL, which runs to
#: the next blank or `<`, a no-break space and U+2028 included, and takes a backtick or a bracket
#: in it as the URL's: GitHub links `https://x.org/` and a backtick, so that a code span opened
#: there is none and a tag in it is raw (Codex at `06daa817`; #1392's review, B1). It is read
#: only where no `[` or `![` is open: inside one, cmark-gfm makes no autolink while it reads
#: code spans, escapes and links, so that a backtick in such a URL opens a span as in any text. In a
#: file GitHub does link a URL after a `[` that nothing closes, but only once code spans and
#: escapes are read, so that the link changes none of them: of 30 such entries rendered (#1578,
#: from the review of #1577), none showed a tag raw. It is read wherever it starts, mid-word
#: too, where GitHub links none, and one that holds what `WEB_HELD` matches is refused
#: (`raw_tag`). An e-mail address ends before a backtick.
WEB = re.compile(r"(?:(?:https?|ftp)://|www\.)[^ \t\n<]*", re.IGNORECASE)
#: What a bare URL may not hold, because it reads one way when GitHub links the URL and another
#: when it doesn't (#1420): a backtick, which opens a code span only in a URL left unlinked; a
#: bracket, which opens or closes a link only there; and a backslash, which only there escapes
#: what follows it, as the `<` that ends the URL (`https:///\<…`, checked).
WEB_HELD = re.compile(r"[`\[\]\\]")
#: A backtick string, and the longest that opens a code span on GitHub, cmark-gfm's
#: `MAXBACKTICKS`: one of 81 or more is text, though one as long follows it (#1574, checked).
TICKS, SPAN_TICKS = re.compile(r"`+"), 80
#: A GFM table's delimiter row, under its header: cells of `-`, `:` aligned, between pipes.
#: The last cell's blanks and the closing `|`'s are one group, so that no two repetitions read
#: the same run of blanks: `\|?[ \t]*` after the cell's own `[ \t]*` split it every way, and
#: a run of n blanks took n squared steps (Codex at `06daa817`; #1392's review, N1).
DELIMITER = re.compile(r" {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*(?:\|[ \t]*)?")
#: The characters a backslash escapes (CommonMark: ASCII punctuation).
PUNCT = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
#: An ATX heading's start, which a paragraph doesn't go on past (Codex round 4 on #1292).
ATX = re.compile(r"#{1,6}(?:[ \t]|$)")
#: A thematic break of `-`s, which CommonMark reads before a list item: at column 0 it ends the
#: list of entries (the review of #1292, B1).
BREAK = re.compile(r"(?:-[ \t]*){3,}")
#: Any thematic break, in an item: it ends a paragraph, and is no list item (#1299).
THEMATIC = re.compile(r"([-*_])[ \t]*(?:\1[ \t]*){2,}")
#: A Setext heading's underline, under a paragraph's line in the same item: it makes that
#: paragraph a heading, and ends it (Codex round 5 on #1292; #1299).
SETEXT = re.compile(r"(?:=+|-+)[ \t]*")


class Refused(Exception):
    pass


def fragments(root: Path) -> list[Path]:
    """The fragments, by name, issue numbers in numeric order; anything else in the directory
    but README.md is refused."""
    folder = root / "changelog.d"
    if folder.is_symlink():  # never read or delete through a link (Codex round 3)
        raise Refused("changelog.d is a symbolic link, not a directory of fragments")
    if not folder.is_dir():
        return []
    found, wrong = [], []
    for path in folder.iterdir():
        if path.name == "README.md":
            continue
        good = not path.is_symlink() and path.is_file() and FRAGMENT.fullmatch(path.name)
        (found if good else wrong).append(path)
    if wrong:
        names = ", ".join(sorted(f"changelog.d/{p.name}" for p in wrong))
        raise Refused(f"{names}: not a fragment, which is a file changelog.d/<issue or slug>.md")
    number = re.compile(r"[0-9]+")

    def key(path: Path) -> tuple[int, int, str]:
        m = number.match(path.name)
        return (0, int(m.group()), path.name) if m else (1, 0, path.name)

    return sorted(found, key=key)


def _width(item: tuple[int, str]) -> int:
    return item[0]


def _spaces(text: str, at: int) -> int:
    """Past the blanks and line ends at `at` (cmark's `scan_spacechars`)."""
    while at < len(text) and text[at] in " \t\n":
        at += 1
    return at


#: A link's title, as cmark-gfm's `scan_link_title` reads one: in `"…"`, `'…'` or `(…)`, a
#: backslash escaping punctuation, and before anything else a backslash of its own, as in
#: `"C:\bin"` (Codex round 4 on #1392). Its language, `(\p|c)*` with `c` any character but the
#: delimiters, is written with no two ways to read a backslash: a backslash before punctuation
#: but the delimiters is two of `c` already. Two ways backtracked exponentially on a title of
#: backslashes left open (Codex at `3834b514`).
TITLE = re.compile(
    r'"(?:\\"|[^"\x00])*"'
    r"|'(?:\\'|[^'\x00])*'"
    r"|\((?:\\[()]|[^()\x00])*\)"
)


def _inline_link(text: str, at: int) -> int | None:
    """Past the `)` of the inline link's `(destination "title")` whose `(` is at `at`, as
    cmark-gfm's `handle_close_bracket` reads one; None for none, and then it is text. A bare
    destination's parentheses balance, 32 deep at most, and a backslash escapes punctuation; one
    in `<>` holds no line end and no `<` (Codex rounds 1 and 2 on #1392)."""
    n, i = len(text), _spaces(text, at + 1)
    if i < n and text[i] == "<":
        i += 1
        while i < n and text[i] != ">":
            if text[i] in "\n<":
                return None
            i += 2 if text[i] == "\\" else 1
        i += 1  # past the `>`
        if i >= n:
            return None
    else:
        depth = 0
        while i < n:
            c = text[i]
            if c == "\\" and i + 1 < n and text[i + 1] in PUNCT:
                i += 2
            elif c == "(":
                depth += 1
                i += 1
                if depth > 32:
                    return None
            elif c == ")":
                if not depth:
                    break
                depth -= 1
                i += 1
            elif c in " \t\n":
                break
            else:
                i += 1
        if i >= n:  # a blank ends it whatever its depth, as cmark-gfm's scan does: GitHub
            return None  # links `[g](a(b`c )` (Codex at `3834b514`)
    title = _spaces(text, i)
    if title > i and (m := TITLE.match(text, title)):
        title = m.end()
    end = _spaces(text, title)
    return end + 1 if end < n and text[end] == ")" else None


def raw_tag(text: str) -> int | None:
    """Where the first raw HTML tag starts (`RAW`) in `text`, an inline block's (a paragraph's
    lines joined, or a heading's): outside its code spans, a backslash's escapes, autolinks and
    links' destinations, read by cmark-gfm's rules as this knows them (how far that holds: the
    module's docstring and changelog.d/README.md), left to right, up to a backtick string that
    GitHub may open no code span at (below); or, if one comes first, where a bare URL starts that
    holds a backtick, a bracket or a backslash (`WEB_HELD`); or, if neither, where the first such
    backtick string starts, if a `RAW` follows it, in code or not; None for none.

    A code span runs from a backtick string to the next one as long, across the paragraph's
    lines (`zab share --revoke` / `<repo> <share|all>` in one, as CHANGELOG.md has it), its
    closer found by bisection; one with none is text. At a `]` with a `[` open before it, an
    inline link's `(…)` is read (`_inline_link`), and a backtick in it is the URL's or the
    title's: it opens no span, and no tag is read there, as on GitHub a tag in a destination
    or a title is the link's text (`[a](x<b>)` links `x%3Cb%3E`; #1392's review, N4). A span
    opened before the link may close in it, as cmark-gfm finds a closer before it reads any
    link. After a link, its earlier `[`s make none, until a new one (`no_link_openers`; Codex
    rounds 1 and 2 on #1392). A bare URL outside a link's brackets is GFM's autolink (`WEB`),
    which no span or link opens in (#1392's review, B1).

    Two of cmark-gfm's backtick rules are refused rather than read (#1574). On GitHub a string of
    more than `SPAN_TICKS` backticks opens no span, and after a string with no closer as long, a
    later string may open none though one as long follows it: cmark-gfm's cache of where its
    scans last saw each length can say "none" wrongly once a scan has found no closer. Up to the
    first string of either kind, every string read has a closer, the first as long, as on
    GitHub; from it on, what is code here may not be there. So if a `RAW` follows that string,
    anywhere, in code or not, the string is refused, whether GitHub would show the tag raw or
    not. GitHub's renderer showed both rules, and on #1574's fuzz no entry that this reading
    takes rendered with a tag raw.

    Whether GitHub links a bare URL takes rules `WEB` doesn't read: a domain after the scheme,
    a blank or `*_~(` before it. `https:///` and `xhttps://a.b/` are no links, and their
    backtick opens a span (checked), and GitHub decides each URL on a line on its own (Codex at
    `a72720e0`). A URL that holds none of `WEB_HELD` reads the same linked or not, so that this
    one reading, every such URL a link, stands for each way GitHub may link them. One that holds
    any is refused, whether or not GitHub would show a tag after it (#1420). As to bare URLs,
    then, the check is meant to refuse more than GitHub would, never less: a design, which is no
    proof against an entry crafted to pass it (the module's docstring)."""
    runs: dict[int, list[int]] = {}
    for m in TICKS.finditer(text):
        runs.setdefault(m.end() - m.start(), []).append(m.start())
    last = max((m.start() for m in RAW.finditer(text)), default=-1)  # a tag's, in code or not
    parted: int | None = None  # the first string GitHub may open no span at, a tag after it
    brackets: list[bool] = []  # the open `[`s, each whether an image's, `![`
    linked = False  # cmark-gfm's `no_link_openers`
    at, n = 0, len(text)
    while at < n:
        c = text[at]
        if c == "\\" and at + 1 < n and text[at + 1] in PUNCT:
            at += 2
        elif c == "`":
            end = at
            while end < n and text[end] == "`":
                end += 1
            same = runs.get(end - at, [])
            k = bisect_right(same, end - 1)
            if parted is None and (k == len(same) or end - at > SPAN_TICKS) and last >= end:
                parted = at  # from here GitHub's spans may not be these: refused (`_raw`)
            at = same[k] + end - at if k < len(same) else end  # past its closer, or its string
        elif c in "hHfFwW" and not brackets and (link := WEB.match(text, at)):
            if WEB_HELD.search(text, at, link.end()):
                return at  # read one way linked and another not: refused (`_raw`)
            at = link.end()  # a bare URL, GFM's autolink: no code span or link opens in it
        elif c == "<" and (link := AUTOLINK.match(text, at)):
            at = link.end()
        elif c == "<" and RAW.match(text, at):
            return at
        elif c == "[" or (c == "!" and text.startswith("[", at + 1)):
            brackets.append(c == "!")
            linked = linked and c == "!"
            at += 1 if c == "[" else 2
        elif c == "]" and brackets:
            image = brackets.pop()
            past = None if not image and linked else text.startswith("(", at + 1)
            if past and (past := _inline_link(text, at + 1)) is not None:
                at, linked = past, linked or not image
            else:
                at += 1
        else:
            at += 1
    return parted


def _cells(row: str) -> int:
    """How many cells a table's row has, as GFM splits one: at each `|` no backslash escapes, an
    outer `|` at either end no cell's."""
    row = row.strip(" \t")
    row = row[1:] if row.startswith("|") else row
    row = row[:-1] if row.endswith("|") and not row.endswith("\\|") else row
    return len(re.split(r"(?<!\\)\|", row))


def _raw(name: str, blocks: list[tuple[int, list[str]]]) -> None:
    """Refuses the first raw HTML tag outside code in `blocks`, each its first line's number
    and its lines' text (#1355, item 1), naming its line: code as `raw_tag` reads it, in the
    pieces read below."""
    for first, texts in blocks:
        # A GFM table's rows, as this finds a table: from the first line that holds a `|` and
        # whose next line is a delimiter row with as many cells (`DELIMITER`, `_cells`) to the
        # block's end, each cell read alone, as GitHub reads a table's, code spans never crossing
        # a `|` that no backslash escapes (Codex round 1 on #1392); the lines above, a paragraph.
        # cmark-gfm finds its tables otherwise in three shapes known so far, which let a tag
        # that GitHub shows raw pass as code here: a header row with no `|`, a first delimiter
        # row whose cells don't match the line above it, and a delimiter row that is a lazy
        # continuation line, which `_blocks` doesn't mark (#1578; changelog.d/README.md lists
        # them)
        top = next(
            (
                i - 1
                for i in range(1, len(texts))
                if "|" in texts[i - 1]
                and DELIMITER.fullmatch(texts[i])
                and _cells(texts[i - 1]) == _cells(texts[i])
            ),
            len(texts),
        )  # fmt: skip (as many cells, or no table: Codex round 2 on #1392)
        pieces = [(first, "\n".join(texts[:top]))] if top else []
        for i, row in enumerate(texts[top:], start=first + top):
            pieces += [(i, cell) for cell in re.split(r"(?<!\\)\|", row)]
        for start, text in pieces:
            if (at := raw_tag(text)) is None:
                continue
            n = start + text.count("\n", 0, at)
            if text[at] == "`":  # a string GitHub may open no span at, a tag after it (#1574)
                size, tag = TICKS.match(text, at).end() - at, RAW.search(text, at)
                why, fix = (
                    (f"a string of {size} backticks, more than the {SPAN_TICKS} a code span may "
                     f"open with on GitHub", f"write one of {SPAN_TICKS} or fewer")
                    if size > SPAN_TICKS
                    else ("a backtick string that nothing as long closes", "close it with one as "
                          "long, or put a backslash before each of its backticks, `` \\` ``")
                )  # fmt: skip
                said = re.match(r"<[^<>\n]{0,40}>?", text[tag.start() :])[0]
                line = start + text.count("\n", 0, tag.start())
                raise Refused(f"{name}:{n}: {why}, then `{said}`… on line {line}, which GitHub "
                              f"may then read as raw HTML, in code or not: {fix} "
                              "(changelog.d/README.md)")  # fmt: skip
            if text[at] != "<":  # a bare URL that holds `WEB_HELD` (`raw_tag`)
                url = WEB.match(text, at)[0][:40]
                raise Refused(f"{name}:{n}: a bare URL with a backtick, a bracket or a backslash "
                              f"in it, `{url}`…, which GitHub's autolink may take into the URL or "
                              "not: put the URL in inline code, or a blank before the backtick, "
                              "the bracket or the backslash (changelog.d/README.md)")  # fmt: skip
            tag = re.match(r"<[^<>\n]{0,40}>?", text[at:])[0]  # the tag, or its start
            raise Refused(f"{name}:{n}: raw HTML, `{tag}`…, which GitHub's renderer drops or "
                          "lets change how the rest of CHANGELOG.md reads: name a tag in inline "
                          "code, as `` `<div>` `` (changelog.d/README.md)")  # fmt: skip


def _control(name: str, lines: list[str], first: int = 1) -> None:
    """Refuses a line holding a control character (`CONTROL`), naming it."""
    for n, line in enumerate(lines, start=first):
        if m := CONTROL.search(line):
            raise Refused(f"{name}:{n}: a control character, U+{ord(m.group()):04X}, which "
                          "GitHub's renderer may read as a blank: none but the tab is held "
                          "(changelog.d/README.md)")  # fmt: skip


def scan(text: str, name: str = "CHANGELOG.md") -> None:
    """Refuses a CHANGELOG.md holding what no fragment may on any line (`UNREAD`, `CONTROL`), or
    raw HTML outside code (#1355, item 3), naming the line: the version PR's own text, written
    by hand, is held to what fragments are. Its blocks are read as a fragment's (`_blocks`)."""
    lines = text.split("\n")
    _control(name, lines)
    for n, line in enumerate(lines, start=1):
        lower = line.lower()
        for held, why, _ in UNREAD:
            if held.search(lower):
                raise Refused(f"{name}:{n}: {why}")
        if line[MARKERS.match(line).end() :].startswith(">"):  # `_blocks` reads none
            raise Refused(f"{name}:{n}: a block quote, which this check doesn't read: none "
                          "is held, as in a fragment (changelog.d/README.md)")  # fmt: skip
    _raw(name, _blocks(name, lines, 1, fragment=False))  # as a fragment's (Codex round 2)


def _interrupts(content: str, lists: bool) -> bool:
    """Whether a line whose text is `content` would end a paragraph in the paragraph's own item:
    a fence, a thematic break, an ATX heading, or, where `lists`, a list item (an HTML block's
    start and a block quote, which no fragment holds, aside: `_unread`)."""
    m = FENCE.match(content)
    if m and not (m.group(1)[0] == "`" and "`" in content[m.end() :]):
        return True
    starts = THEMATIC.fullmatch(content) or ATX.match(content) or (lists and MARKER.match(content))
    return bool(starts)


def _tail(content: str) -> int:
    """Where the longest end of `content` of one of `-*_` and blanks starts: a thematic break
    after a line's list markers starts there or later, so that `THEMATIC` is tried at no marker
    before it (one try per marker was quadratic in a line of markers)."""
    end = content.rstrip(" \t")
    if not end or end[-1] not in "-*_":
        return len(content) + 1
    return len(end.rstrip(end[-1] + " \t"))


def _unread(name: str, n: int, line: str) -> None:
    """Refuses a line that holds what no fragment may (`UNREAD`), or that starts an HTML block or
    a block quote, which `parse` doesn't read: whether `parse` reads the line in a fence or not,
    so that no reading of the fences that isn't CommonMark's could let one through. Each
    refusal says what to write instead, and where the rules are (#1345's review, N5)."""
    lower = line.lower()  # `</BODY >` too: the letters' case is HTML's own
    for held, why, instead in UNREAD:
        if held.search(lower):
            raise Refused(f"{name}:{n}: {why}: a fragment holds none, even in code; {instead} "
                          "(changelog.d/README.md)")  # fmt: skip
    text = line[MARKERS.match(line).end() :]
    if text.startswith(">"):
        raise Refused(f"{name}:{n}: a block quote, which this check doesn't read: a fragment "
                      "holds none, even in code; quote a message inline, in quotation marks, "
                      "and in code put a word before the `>` (changelog.d/README.md)")  # fmt: skip
    if HTML_BLOCK.match(text):
        raise Refused(f"{name}:{n}: an HTML block, which this check doesn't read: a fragment "
                      "holds none, even in code; name a tag in inline code in the middle of a "
                      "line (changelog.d/README.md)")  # fmt: skip


def _wrapped(name: str, n: int, line: str, fragment: bool = True) -> None:
    if fragment and len(line) > WIDTH:
        raise Refused(f"{name}:{n}: {len(line)} characters; CHANGELOG wraps at {WIDTH}")


def indent(line: str) -> tuple[int, str]:
    """`line`'s indent, its column with a tab to the next multiple of 4, and its text after it."""
    column = 0
    for at, c in enumerate(line):
        if c not in " \t":
            return column, line[at:]
        column = column + 1 if c == " " else column + 4 - column % 4
    return column, ""


def _blocks(
    name: str, lines: list[str], first: int, fragment: bool = True
) -> list[tuple[int, list[str]]]:
    """The inline blocks of `lines`, the first `first`, for `_raw`: each its first line's number
    and its lines' text, a paragraph's or a heading's, read as CommonMark reads lists, fences,
    indented code, Setext headings and thematic breaks; a fragment's (`fragment`), refusing what
    no fragment may hold, or CHANGELOG.md's (`scan`), which reads every line alike, so that what a
    fragment is checked for is what its lines are checked for once assembled (Codex round 2 on
    #1392). A paragraph's lazy continuation lines join its block unmarked, so that `_raw` can't
    tell them, where GitHub makes no table of a delimiter row that is one (#1578's third shape,
    changelog.d/README.md)."""
    fence = ""  # the open fence: closed by its own character, at least as long, alone
    at = 0  # the indent of the text of the list item the open fence is in
    items: list[tuple[int, str]] = []  # each open list item's text indent and its list's kind
    para = False  # the line before is a paragraph's
    empty = False  # the line before opened an item and left it blank
    blocks: list[tuple[int, list[str]]] = []  # the inline blocks' lines, for `_raw` (#1355)
    joining = False  # the line before is a paragraph's, its block the last
    for n, line in enumerate(lines, start=first):
        joined, joining = joining, False
        if fragment and line and not line.startswith(("- ", "  ")):
            raise Refused(f"{name}:{n}: a line of an entry starts with `- ` or two spaces")
        # Every line at column 0 starts an entry whose text is at column 2, and none is a
        # thematic break, so that CommonMark never reads a line of a fragment at the document's
        # level: a fence left open there would run to the end of CHANGELOG.md, past the item
        # ends `parse` closes it at (the review of #1292, B1). An empty one is refused below.
        if fragment and line.startswith("-") and line[2:].strip():
            if BREAK.fullmatch(line):
                raise Refused(f"{name}:{n}: a thematic break, which ends the list of entries")
            if line[2] in " \t":
                raise Refused(f"{name}:{n}: an entry's text starts right after its `- `")
        if fragment:
            _unread(name, n, line)
        lead, content = indent(line)  # its text's column, tabs to 4 (Codex round 3 on #1292)
        # The lines read as CommonMark reads them (Codex round 8 on #1275, rounds 1 and 2 on
        # #1292). A fence is indented at most three spaces past the text of the item it is in:
        # the innermost open item whose text its indent reaches, or the document. A `~~~` six
        # spaces into the entry's own item is no fence, but an indented code block's text, or
        # a paragraph's. A line its item doesn't hold ends that item, and its fence with it.
        if fence and content and lead < at:
            fence = ""
        if empty and not content:  # an item that starts blank holds no more after a blank line
            items.pop()
        empty = False
        # The items' widths rise, so the innermost one this line's indent reaches is a bisection
        # away: a scan per line was quadratic, as for blank lines in a fence under many nested
        # items (Codex at #1292's `e3d0f08d`; #1299). And they are whole numbers from 2, so the
        # first `lead` of them hold every one it can reach: a blank line costs no search at all
        reached = bisect_right(items, lead, hi=min(len(items), lead), key=_width)
        width = items[reached - 1][0] if reached else 0
        inside = lead - width
        own = reached == len(items)  # in the innermost open item: a paragraph's own, if any
        if para and not fence and inside <= 3 and own and SETEXT.fullmatch(content):
            # A Setext heading's underline: in the paragraph's own item, never a lazy line
            # (#1299). It ends the paragraph, so that a `2.` after it starts a list.
            _wrapped(name, n, line, fragment)
            para = False
            continue
        # Less indented than the paragraph's item, four columns or more into the item it
        # reaches, and what would end the paragraph in its own item: markdown-it ends the
        # paragraph there, and reads indented code (#1299's fuzz), where cmark-gfm, GitHub's,
        # reads a lazy line of the paragraph, and the lines after it too, as `- 100. x` over a
        # six-space `# next`. Read apart, such a line is refused, in CHANGELOG.md too: what the
        # check reads is then what GitHub shows (Codex rounds 3 and 4 on #1392). A list item
        # four columns into the item around the paragraph's goes on with it in both
        lists = reached < len(items) - 1
        if para and not fence and inside > 3 and not own and _interrupts(content, lists):
            raise Refused(f"{name}:{n}: a line less indented than its item's text, which GitHub "
                          "reads as its paragraph's and other renderers as a block of its own: "
                          "indent it as the item's text, or put a blank line before it "
                          "(changelog.d/README.md)")  # fmt: skip
        if fragment and not fence and content.startswith("- ") and not content[2:].strip():
            raise Refused(f"{name}:{n}: an entry starts with `- ` and its text")
        at_text, pos = lead, 0  # where the text after the markers starts, `- - x` included
        tail = _tail(content)  # a break ends the markers: `- * * *` is an item, and a break
        while (not fence and inside <= 3 and not (pos >= tail and THEMATIC.fullmatch(content, pos))
               and (item := MARKER.match(content, pos))):  # fmt: skip
            mark, end = item.group(1), item.end()
            column = at_text + len(mark)  # the spaces and tabs after it, a tab to 4 (round 4)
            while end < len(content) and content[end] in " \t":
                column = column + 1 if content[end] == " " else column + 4 - column % 4
                end += 1
            pad, kind = column - at_text - len(mark), mark[-1] if mark[-1] in ".)" else mark
            blank = end == len(content)  # an item that starts blank: its text one column past
            if para and (blank or (kind in ".)" and int(mark[:-1]) != 1)):
                # In the paragraph's own item, it goes on with the paragraph: no new list but
                # a `1.` or a bullet's, with text. Less indented, the item the line reaches is a
                # list item's, not the paragraph, and any item starts there (#1299's fuzz)
                if not items or items[-1][0] <= at_text:  # the document's, in CHANGELOG.md
                    break
            para = False
            pad = pad if not blank else 1  # whatever spaces follow it (Codex round 5 on #1292)
            width = at_text + len(mark) + (pad if 1 <= pad <= 4 else 1)  # more: indented code
            while items and items[-1][0] > at_text:
                items.pop()
            items.append((width, kind))
            pos, inside, empty = end, pad - 1 if pad > 4 else 0, blank
            at_text = width + inside
        content = content[pos:]
        if not fence and inside <= 3 and THEMATIC.fullmatch(content):
            # A thematic break, in an item or after its markers: no paragraph, no list item, and
            # the items it isn't in end (#1299)
            _wrapped(name, n, line, fragment)
            para = False
            while items and items[-1][0] > at_text:
                items.pop()
            continue
        if not content:
            para = False
        m = FENCE.match(content)
        if m and m.group(1)[0] == "`" and "`" in content[m.end() :]:
            m = None  # inline code, as ``` `x` ```: a backtick fence's info has no backtick
        if m and not fence and inside <= 3:
            fence, at, para = m.group(1), width, False
            while items and items[-1][0] > width:  # a fence ends the items it isn't in
                items.pop()
        elif fence:
            mark = m.group(1) if m else ""
            alone = content.strip(" \t") == mark and lead - at <= 3
            if mark[:1] == fence[0] and len(mark) >= len(fence) and alone:
                fence = ""
        elif fragment and len(line) > WIDTH:
            raise Refused(f"{name}:{n}: {len(line)} characters; CHANGELOG wraps at {WIDTH}")
        elif content:
            heading = inside <= 3 and ATX.match(content) is not None  # never a paragraph's
            if not para or heading:  # no paragraph to go on lazily: the items it isn't in end
                while items and items[-1][0] > at_text:
                    items.pop()
            # An HTML block's start ends a paragraph: in CHANGELOG.md, where `_unread` reads no
            # line, its tag starts a block of its own, which `_raw` refuses (Codex round 3)
            html = not fragment and inside <= 3 and HTML_BLOCK.match(content) is not None
            if heading or para or inside <= 3:  # inline text: a heading's, or a paragraph's
                if joined and para and not heading and not html:
                    blocks[-1][1].append(content)
                else:
                    blocks.append((n, [content]))
                joining = not heading
            para = not heading and (para or inside <= 3)  # four in: code
    if fence and fragment:  # left open, it would make the rest of CHANGELOG.md a code block
        raise Refused(f"{name}: its fence {fence} is never closed")
    return blocks


def parse(path: Path) -> tuple[str, list[str]]:
    """A fragment's section and its entry's lines, or `Refused` naming the line."""
    name = f"changelog.d/{path.name}"
    raw = path.read_bytes()
    try:
        text = raw.decode()
    except UnicodeDecodeError as e:
        raise Refused(f"{name}: not UTF-8 ({e.reason} at byte {e.start})") from None
    if "\r" in text:
        raise Refused(f"{name}: a carriage return; CHANGELOG's line ends are LF alone")
    lines = text.split("\n")
    _control(name, lines)
    section = lines[0].strip()
    if section not in SECTIONS:
        known = "; ".join(SECTIONS)
        raise Refused(f"{name}:1: unknown section {section!r}: the first line is one of: {known}")
    kept = [i for i in range(1, len(lines)) if lines[i].strip()]
    if not kept:
        raise Refused(f"{name}: no entry after its section line")
    body = lines[kept[0] : kept[-1] + 1]
    if not body[0].startswith("- "):
        raise Refused(f"{name}:{kept[0] + 1}: an entry starts with `- ` and its text")
    _raw(name, _blocks(name, body, kept[0] + 1))
    return section, body


def unreleased(lines: list[str]) -> tuple[int, int, dict[str, list[str]]]:
    """Where `## Unreleased` starts and ends in CHANGELOG.md, and its entries by section, a
    heading given twice merged; with no such section, both are where `## X.Y.Z` goes."""
    starts = [i for i, line in enumerate(lines) if line == "## Unreleased"]
    if not starts:
        at = next((i for i, line in enumerate(lines) if line.startswith("## ")), len(lines))
        return at, at, {}
    start = starts[0]
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    blocks: list[tuple[str, list[str]]] = []
    for i in range(start + 1, end):
        if lines[i].startswith("**"):  # a heading exactly, or its entries would fold above
            m = HEADING.fullmatch(lines[i])
            if not m or m.group(1) not in SECTIONS:
                raise Refused(f"CHANGELOG.md:{i + 1}: ## Unreleased has {lines[i]!r}, which is "
                              "no section's heading: move its entries by hand first")  # fmt: skip
            blocks.append((m.group(1), []))
        elif blocks:
            blocks[-1][1].append(lines[i])
        elif lines[i].strip():
            raise Refused(f"CHANGELOG.md:{i + 1}: text under ## Unreleased before a section")
    entries: dict[str, list[str]] = {}
    for name, block in blocks:
        kept = [i for i, line in enumerate(block) if line.strip()]
        entries.setdefault(name, []).extend(block[kept[0] : kept[-1] + 1] if kept else [])
    return start, end, entries


def changelog(root: Path) -> str:
    """CHANGELOG.md's text, from a regular file: never through a link (Codex round 4)."""
    path = root / "CHANGELOG.md"
    if path.is_symlink() or not path.is_file():
        raise Refused("CHANGELOG.md is not a regular file")
    try:  # its bytes as they are: `read_text` would turn a carriage return into a line's end
        text = path.read_bytes().decode()  # (Codex round 1 on #1392)
    except UnicodeDecodeError as e:
        raise Refused(f"CHANGELOG.md: not UTF-8 ({e.reason} at byte {e.start})") from None
    if "\r" in text:
        n = text.count("\n", 0, text.index("\r")) + 1
        raise Refused(f"CHANGELOG.md:{n}: a carriage return; CHANGELOG's line ends are LF alone")
    return text


def releases(text: str) -> set[str]:
    return {m.group(1) for line in text.split("\n") if (m := RELEASE.match(line))}


def check(root: Path, base: str | None) -> list[Path]:
    """Every fragment parsed; with `base`, none left if this tree adds a release section."""
    paths = fragments(root)
    for path in paths:
        parse(path)
    if (root / "CHANGELOG.md").is_file():  # the version PR's text, written by hand (#1355)
        scan(changelog(root))
    if base is not None and paths:
        argv = ["git", "-C", str(root), "show", f"{base}:CHANGELOG.md"]
        shown = subprocess.run(argv, capture_output=True, encoding="utf-8")  # noqa: S603 - an argv
        if shown.returncode:
            raise Refused(f"can't read CHANGELOG.md at {base}: {shown.stderr.strip()}")
        added = sorted(releases(changelog(root)) - releases(shown.stdout))
        if added:
            names = ", ".join(f"changelog.d/{p.name}" for p in paths)
            raise Refused(f"{names}: left when ## {added[0]} was assembled, as a pull request "
                          f"merged after `assemble` leaves it: move it into ## {added[0]} by "
                          "hand and delete it")  # fmt: skip
    return paths


def section(root: Path, version: str) -> tuple[list[str], list[Path], int, int, list[str]]:
    """The release section's lines, the fragments, where it goes, and CHANGELOG's lines."""
    paths = fragments(root)
    parsed = [parse(p) for p in paths]
    text = changelog(root)
    scan(text)
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    start, end, entries = unreleased(lines)
    for name, body in parsed:
        entries.setdefault(name, []).extend(body)
    if not any(entries.values()):
        raise Refused("nothing to assemble: no fragment, and no entry under ## Unreleased")
    out = [f"## {version}", ""]
    previous = next((m.group(1) for line in lines[end:] if (m := RELEASE.match(line))), None)
    if previous:
        out += [f"**Changes since {previous}**", ""]
    for name in SECTIONS:
        if entries.get(name):
            out += [f"**{name}**", "", *entries[name], ""]
    return out, paths, start, end, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=ROOT, help="the checkout (default: this)")
    sub = parser.add_subparsers(dest="command", required=True)
    checking = sub.add_parser("check", help="validate every fragment")
    checking.add_argument("--base", help="the commit before: refuse fragments left by a release")
    show = sub.add_parser("show", help="print what assemble would write")
    show.add_argument("version", nargs="?", default="Unreleased")
    assemble = sub.add_parser("assemble", help="write ## X.Y.Z and delete the fragments")
    assemble.add_argument("version")
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            paths = check(args.root, args.base)
            print(f"{len(paths)} fragment{'s'[: len(paths) != 1]}: ok")
            return 0
        version = args.version
        shown = args.command == "show" and version == "Unreleased"
        if not shown and not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            raise Refused(f"{version!r} is no release version X.Y.Z")
        out, paths, start, end, lines = section(args.root, version)
        if version in releases("\n".join(lines)):
            raise Refused(f"CHANGELOG.md already has ## {version}")
        if args.command == "show":
            sys.stdout.flush()  # UTF-8 whatever the locale, as CHANGELOG.md is (Codex round 6)
            sys.stdout.buffer.write(("\n".join(out) + "\n").encode())
            sys.stdout.buffer.flush()
            for path in paths:
                print(f"would delete changelog.d/{path.name}", file=sys.stderr)
            return 0
        target = args.root / "CHANGELOG.md"
        text = "\n".join([*lines[:start], *out, *lines[end:]]) + "\n"
        handle, temporary = tempfile.mkstemp(dir=args.root, prefix=".CHANGELOG.md.")
        try:  # replaced whole, or not at all; the temporary file is this run's own
            with os.fdopen(handle, "w", encoding="utf-8") as f:
                f.write(text)
            os.chmod(temporary, target.stat().st_mode & 0o7777)
            os.replace(temporary, target)
        except OSError:
            Path(temporary).unlink(missing_ok=True)
            raise
        for n, path in enumerate(paths):
            try:
                path.unlink()
            except OSError as e:
                left = " ".join(f"changelog.d/{p.name}" for p in paths[n:])
                raise Refused(f"## {version} written, but {e}: delete by hand: {left}") from None
        print(f"CHANGELOG.md: ## {version}; deleted: {len(paths)} fragment{'s'[: len(paths) != 1]}")
        return 0
    except (Refused, OSError) as e:  # an unreadable file too, named, with no traceback
        print(f"refused: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

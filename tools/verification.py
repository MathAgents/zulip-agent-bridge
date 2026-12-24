#!/usr/bin/env python3
"""The verification log's fragments (#1330; docs/verification.d/README.md).

    python3 tools/verification.py check
    python3 tools/verification.py assemble

Each pull request that resolves a VERIFY item adds its row of `docs/DECISIONS.md`'s verification
log as a fragment, `docs/verification.d/<issue or slug>.md`, rather than at the end of the
table, so that sibling pull requests don't conflict there, as `changelog.d/` does for the
CHANGELOG (#1274). A fragment holds rows of the table, one per line, as the table writes them.

- `check` refuses a fragment whose line isn't a row of the table: `| ` to ` |`, as many cells
  as the table's header, as GitHub splits them (a `|` in a cell, even in code, is `\\|`), a date
  `YYYY-MM-DD` first; with a closing `</body>` or `</html>` tag, after which GitHub shows nothing
  (#1331); with a `<table>` or `</table>` tag, which ends the log's table or nests the rest of
  DECISIONS.md in it (#1368's review, B1); with a link to a path that isn't there from
  `docs/DECISIONS.md`, where the row goes, or that is outside the checkout or in its `.git`, or
  to a fragment; or the same as a row the table has, or as another fragment's: a fragment that a
  merge brought back after `assemble` deleted it (#1285) would give the table its row twice.
  With `--base`, the commit before (CI's `changelog` job), it also refuses a row added to the
  table itself, which conflicts with every sibling's, but in a version PR, which adds a release
  to CHANGELOG.md (#1384).
- `assemble`, in the version PR, appends the fragments' rows at the end of the table, by date,
  then by fragment, issue numbers in numeric order, each fragment's in its order, and deletes the
  fragments. Every other line of DECISIONS.md stays as it was.

The standard library alone. Exit status 1 on any refusal, with nothing written, but for a
fragment `assemble` couldn't delete once it wrote DECISIONS.md, which it names.
"""

from __future__ import annotations

import argparse
import datetime
import difflib
import os
import re
import subprocess
import sys
import tempfile
from bisect import bisect_right
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
FOLDER, DECISIONS, LOG = "docs/verification.d", "docs/DECISIONS.md", "## Verification log"
FRAGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.md")
HIDES = re.compile(r"</(?:body|html)\b", re.IGNORECASE)
#: A raw <table> or </table>, anywhere in a row: GitHub closes the log's table at the one and
#: nests the rest of DECISIONS.md in the other (review of #1368, B1).
TABLE_TAG = re.compile(r"</?table\b", re.IGNORECASE)
#: An inline link's destination, bare or in `<>`, in a row's text outside its code spans.
LINK = re.compile(r"\]\(\s*(?:<([^<>\n]*)>|([^\s)]+))")
#: The characters a backslash escapes (CommonMark: ASCII punctuation).
PUNCT = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
#: A release's heading in CHANGELOG.md, which only a version PR adds (`tools/changelog.py`).
RELEASE = re.compile(r"## ([0-9]+\.[0-9]+\.[0-9]+)(?![0-9])")


class Refused(Exception):
    pass


def read(path: Path, name: str) -> str:
    """A regular file's UTF-8 text, LF line ends alone: never read through a link."""
    if path.is_symlink() or not path.is_file():
        raise Refused(f"{name} is not a regular file")
    try:
        text = path.read_bytes().decode()
    except UnicodeDecodeError as e:
        raise Refused(f"{name}: not UTF-8 ({e.reason} at byte {e.start})") from None
    if "\r" in text:
        raise Refused(f"{name}: a carriage return; DECISIONS.md's line ends are LF alone")
    return text


def fragments(root: Path) -> list[Path]:
    """The fragments, by name, issue numbers in numeric order; anything else but README.md is
    refused."""
    folder = root / FOLDER
    if folder.is_symlink():
        raise Refused(f"{FOLDER} is a symbolic link, not a directory of fragments")
    if not folder.is_dir():
        return []
    found, wrong = [], []
    for path in folder.iterdir():
        if path.name != "README.md":
            good = not path.is_symlink() and path.is_file() and FRAGMENT.fullmatch(path.name)
            (found if good else wrong).append(path)
    if wrong:
        names = ", ".join(sorted(f"{FOLDER}/{p.name}" for p in wrong))
        raise Refused(f"{names}: not a fragment, which is a file {FOLDER}/<issue or slug>.md")

    def key(path: Path) -> tuple[int, int, str]:
        m = re.match(r"[0-9]+", path.name)
        return (0, int(m.group()), path.name) if m else (1, 0, path.name)

    return sorted(found, key=key)


def cells(row: str) -> list[str]:
    """`row`'s cells as GitHub's tables split them: at each `|` right after no `\\`. cmark-gfm
    takes `\\|` for an escaped pipe whatever is before the backslash, so that `a\\\\|b` is one
    cell, shown `a\\|b` (#1368's review, N2; checked with GitHub's renderer)."""
    out, cell, escaped = [], "", False
    for c in row:
        if c == "|" and not escaped:
            out.append(cell)
            cell = ""
        else:
            cell += c
        escaped = c == "\\"
    return [*out, cell][1:-1]  # the text before the first `|` and after the last: none


def table(lines: list[str]) -> tuple[int, int]:
    """The log's table in DECISIONS.md's `lines`: its number of columns, and the index of the
    line after its last row."""
    at = lines.index(LOG) + 1 if LOG in lines else len(lines)
    while at + 1 < len(lines) and not lines[at].startswith("#"):
        if lines[at].startswith("| ") and lines[at + 1].startswith("|-"):  # a header, its rule
            end = at + 2
            while end < len(lines) and lines[end].startswith("|"):
                end += 1
            return len(cells(lines[at])), end
        at += 1
    raise Refused(f"{DECISIONS}: no table under a line {LOG!r}")


def unspanned(row: str) -> str:
    """`row` less its code spans, as CommonMark reads them: from a run of backticks to the next
    run as long; a run with none is text, and so is a backtick after a backslash, which opens
    nothing (Codex round 5 on #1368; #1384). Each run's closer found by bisection: a regex's
    backtracking was cubic."""
    alike: dict[int, list[int]] = {}
    for m in re.finditer(r"`+", row):
        alike.setdefault(m.end() - m.start(), []).append(m.start())
    out, at, kept, n = [], 0, 0, len(row)
    while at < n:
        if row[at] == "\\" and at + 1 < n and row[at + 1] in PUNCT:
            at += 2
        elif row[at] == "`":
            end = at
            while end < n and row[end] == "`":
                end += 1
            same = alike.get(end - at, [])
            k = bisect_right(same, end - 1)
            if k < len(same):  # closed: the span goes, the text after the closer goes on
                out.append(row[kept:at])
                at = kept = same[k] + end - at
            else:
                at = end
        else:
            at += 1
    return "".join(out) + row[kept:]


def date(cell: str) -> bool:
    """Whether `cell` is a day, `YYYY-MM-DD`."""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", cell):
        return False
    try:
        datetime.date.fromisoformat(cell)
    except ValueError:
        return False
    return True


def broken(fragment: Path, target: str) -> bool:
    """Whether a link of `fragment`'s to `target`, read from DECISIONS.md, where the row goes,
    would be broken there: a path that isn't there, or a fragment, which `assemble` deletes
    (Codex rounds 1 and 2 on #1368). A URL and a link within the
    page aside; a query and an anchor are no part of the path. A path from the root is the
    checkout's, as GitHub reads it (Codex round 3)."""
    try:  # `https://[x]/…`: a host no URL can have, its error quoting it (Codex round 3)
        part = urlsplit(target)
    except ValueError:
        return True
    local = unquote(part.path)
    if part.scheme or part.netloc or not local:
        return False
    root = fragment.parents[2]
    base = root if local.startswith("/") else fragment.parents[1]  # or docs/
    # read as written, a `..` at a time, as a browser resolves it against the page's URL: one
    # that climbs above the checkout, even to come back into it by its directory's name, or
    # that goes into its .git, is no page of the repository's (Codex round 5 on #1368, item 2;
    # Codex round 2 on #1395)
    where = list(base.relative_to(root).parts)
    for step in local.lstrip("/").split("/"):
        if step == ".." and not where:
            return True
        if step == "..":
            where.pop()
        elif step not in ("", "."):
            where.append(step)
    if ".git" in where:
        return True
    try:  # a name too long, a NUL, a loop: no page either, refused as one (Codex round 2)
        found, real = (base / local.lstrip("/")).resolve(), root.resolve()
        # and through a link, as the runner's files have it: a symbolic link out of the
        # checkout, or into its .git, leads to no page GitHub serves (Codex round 2 on #1395)
        if not found.is_relative_to(real) or ".git" in found.relative_to(real).parts:
            return True  # a `.git` anywhere, a nested repository's too (Codex round 3)
        # the CHANGELOG's fragments too: the version PR deletes them first (Codex round 4)
        fragments = (fragment.parent.resolve(), (real / "changelog.d"))
        return not found.exists() or (found.parent in fragments and found.name != "README.md")
    except (OSError, ValueError, RuntimeError):
        return True


def parse(path: Path, columns: int, have: set[str]) -> list[str]:
    """A fragment's rows, or `Refused` naming the line; `have`, DECISIONS.md's lines and the
    rows of the fragments before, to which this one's are added (Codex round 1 on #1368)."""
    name = f"{FOLDER}/{path.name}"
    text = read(path, name).strip("\n")
    if not text:
        raise Refused(f"{name}: no row")
    rows = text.split("\n")
    for n, row in enumerate(rows, start=1):
        split = cells(row)
        if not row.startswith("| ") or not row.endswith(" |") or len(split) != columns:
            raise Refused(f"{name}:{n}: not a row of {columns} cells, `| … |`: a blank line, or "
                          "a `|` in a cell, even in code, that isn't written `\\|`")  # fmt: skip
        if not date(split[0].strip()):
            raise Refused(f"{name}:{n}: the first cell is no date YYYY-MM-DD")
        if HIDES.search(row):
            raise Refused(f"{name}:{n}: a closing </body> or </html>: describe the tag in words")
        if TABLE_TAG.search(row):
            raise Refused(f"{name}:{n}: a <table> or </table> tag, which ends or nests the "
                          "log's table on GitHub: describe it in words")  # fmt: skip
        links = [link for cell in split for link in LINK.findall(unspanned(cell))]  # per cell
        for angled, bare in links:  # as GitHub reads a table: a cell's code spans its own
            if broken(path, target := angled or bare):
                # in CI, no target: it is the fragment's text, which the export's scan may refuse,
                # and `export.py --check` names none there either (Codex round 5 on #1368)
                link = "a link" if in_ci() else f"a link to {target}"
                where = "isn't there from docs/DECISIONS.md, where the row goes, or is outside"
                raise Refused(f"{name}:{n}: {link}, which {where} the checkout, in its .git or a "
                              "fragment: write it as from there")  # fmt: skip
        if row in have:
            raise Refused(f"{name}:{n}: {DECISIONS} or a fragment before has this row already")
        have.add(row)
    return rows


def collect(root: Path) -> tuple[list[str], int, list[str], list[Path]]:
    """DECISIONS.md's lines, where the rows go, the fragments' rows in order, the fragments."""
    lines = read(root / DECISIONS, DECISIONS).split("\n")
    columns, end = table(lines)
    paths, have = fragments(root), set(lines)
    keyed = []
    for i, path in enumerate(paths):
        for j, row in enumerate(parse(path, columns, have)):
            keyed.append((cells(row)[0].strip(), i, j, row))
    return lines, end, [row for *_, row in sorted(keyed)], paths


def in_ci() -> bool:
    """Whether this runs in GitHub's Actions, whose log is public: then a refusal names no text
    of the fragment's or the row's, only the file, the line and why."""
    return os.environ.get("GITHUB_ACTIONS") == "true"


def shown(root: Path, base: str, path: str) -> str:
    """`path`'s text at the commit `base`."""
    argv = ["git", "-C", str(root), "show", f"{base}:{path}"]
    done = subprocess.run(argv, capture_output=True, encoding="utf-8")  # noqa: S603 - an argv
    if done.returncode:
        raise Refused(f"can't read {path} at {base}: {done.stderr.strip()}")
    return done.stdout


def releases(text: str) -> set[str]:
    """CHANGELOG.md's releases, each a line's `## X.Y.Z`, as `tools/changelog.py` reads them:
    never an example in a line's middle (Codex round 1 on #1395)."""
    return {m[1] for line in text.split("\n") if (m := RELEASE.match(line))}


#: The tag names that start an HTML block of CommonMark's type 6 on GitHub: 0.29's list, with
#: `source` and without 0.31's `search` (each checked with `gh api markdown`, #1415).
BLOCK_TAGS = (
    "address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details"
    "|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head"
    "|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p"
    "|param|section|source|summary|table|tbody|td|tfoot|th|thead|title|tr|track|ul"
)
#: An attribute of an open tag, as CommonMark's grammar has it, with spaces and tabs for blanks,
#: and with no C0 control or DEL in an unquoted value, where of those CommonMark excludes only
#: its whitespace: `<a b=\x01>` is read as a row where GitHub ends the table, the safe side
#: (#1585).
ATTRIBUTE = (
    r"[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*"
    r"""(?:[ \t]*=[ \t]*(?:[^\x00-\x20"'=<>`\x7f]+|'[^'\x00]*'|"[^"\x00]*"))?"""
)
#: A line that ends a GFM table, as GitHub's renderer reads one after its rows (checked with
#: `gh api markdown`): a blank line, indented code, an ATX heading, a block quote, a list item,
#: a fence, a thematic break, or an HTML block's start (#1415): `<script`, `<pre`, `<style` or
#: `<textarea`, `<!--`, `<?`, `<!` and a capital, `<![CDATA[`, a block tag open or closing, or a
#: whole tag alone on its line, as `<span x="a|b">` is. Only what GitHub ends the table at:
#: `<b>x</b> | y` (Codex at `d6b4843e`), `<a b="x>`, `<!doctype x` and `<search x` are rows, and
#: so is `<d\u0130v | y`: a tag's name in ASCII's cases alone, where `(?i)` alone would take
#: U+0130 for `i` and U+017F, the long s, for `s` (Codex round 1 on #1579). A vertical tab or a
#: form feed, which GitHub takes for a blank in a tag, and a form feed after a whole tag, are
#: none here: `<div\v | y`, `<a\fb>` and `<a>\f` are read as rows where GitHub ends the table,
#: the safe side (#1585, item 5).
ENDS_TABLE = re.compile(
    r"[ \t]*$| {0,3}\t| {4}"
    r"| {0,3}(?:#{1,6}(?:[ \t]|$)|>|[-+*](?:[ \t]|$)|[0-9]{1,9}[.)](?:[ \t]|$)|`{3}|~{3}"
    r"|([-*_])[ \t]*(?:\1[ \t]*){2,}$"
    r"|<(?:(?ai:script|pre|style|textarea)(?:[ \t>]|$)|!--|\?|![A-Z]|!\[(?ai:cdata)\["
    rf"|/?(?ai:{BLOCK_TAGS})(?:[ \t>]|/>|$)"
    rf"|[A-Za-z][A-Za-z0-9-]*(?:{ATTRIBUTE})*[ \t]*/?>[ \t]*$"
    r"|/[A-Za-z][A-Za-z0-9-]*[ \t]*>[ \t]*$))"
)


def rows_added(root: Path, base: str, lines: list[str]) -> tuple[list[tuple[int, str]], bool]:
    """The rows this tree adds to the log's table since `base`, with their line numbers, a
    version PR's aside (#1384), and whether the last, the one a refusal names, is surely one
    added: the table's rows then and now matched in order (`difflib`), a row inserted, or one
    more in a run of replaced rows than it replaces, is added, wherever it is and whatever else
    was deleted (Codex round 3 on #1395); one row given twice is added once (Codex round 1). A
    row amended in place is no addition, nor one inserted as it was deleted elsewhere: a row
    moved, or two swapped (#1415); nor is any row where the table holds only rows it had, as
    often or less, however they moved, as for A, B, C, D to B, A, D, C, where `difflib` pairs
    B with D (#1585). Rows are compared without the spaces and tabs at their line's ends, which
    GitHub doesn't show (checked with `gh api markdown`). That is not "a row the table has more
    often than at `base`": a row amended in place, its old text appended, is added. A move
    beside a row amended is refused still, on the safe side, where `difflib` pairs the moved
    row with that one: A, B, C to B, A, C', where it pairs B with C' and deletes C (Codex round
    2 on #1579). The row named is one the table has more often than at `base`: the last read as
    added, if any, else the last such (#1585). It is surely one added if the table has every
    row it had, or if it is read as added and no row moved; else it is added, or amended beside
    rows moved (Codex round 1 on #1614). There are none where CHANGELOG.md gains a release, as
    only `assemble`'s version PR does."""
    before = shown(root, base, DECISIONS).split("\n")

    def rows(text: list[str]) -> tuple[int, list[str]]:
        start = next(i for i in range(text.index(LOG), len(text)) if text[i].startswith("| "))
        end = table(text)[1]
        while end < len(text) and not ENDS_TABLE.match(text[end]):  # GFM's rows, their outer
            end += 1  # pipes optional: `2026-12-07 | …` is one too (Codex round 4)
        return start + 2, text[start + 2 : end]

    (_, old), (first, new) = rows(before), rows(lines)
    opcodes = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
    # matched as written, as before, then compared as shown, so that each refusal is one that
    # comparing them as written makes too (#1585)
    old, new = [row.strip(" \t") for row in old], [row.strip(" \t") for row in new]
    inserted, deleted, gone, came = [], Counter(), Counter(), Counter()
    for tag, i1, i2, j1, j2 in opcodes:
        if tag != "equal":  # a run's rows past those it amends in place: added, or deleted
            inserted += [(first + 1 + j, new[j]) for j in range(j1 + (i2 - i1), j2)]
            deleted.update(old[i1 + (j2 - j1) : i2])
            gone.update(old[i1:i2])
            came.update(new[j1:j2])
    found = []
    for n, row in inserted:  # a row inserted as it was deleted elsewhere is moved (#1415)
        if deleted[row]:
            deleted[row] -= 1
        else:
            found.append((n, row))
    # a row unmatched both then and now, which no run of `difflib`'s holds on both sides, is
    # moved, whether it excused an insertion or was paired in place (Codex round 1 on #1614)
    moved = gone & came
    gained, lost = Counter(new) - Counter(old), Counter(old) - Counter(new)
    if not found or not gained:
        return [], True
    now = read(root / "CHANGELOG.md", "CHANGELOG.md")
    if releases(now) - releases(shown(root, base, "CHANGELOG.md")):
        return [], True
    told = [(n, row) for n, row in found if gained[row]]
    rest = [(first + 1 + j, row) for j, row in enumerate(new) if gained[row]]
    return told or rest, not lost or (bool(told) and not moved)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=ROOT, help="the checkout (default: this)")
    sub = parser.add_subparsers(dest="command", required=True)
    checking = sub.add_parser("check", help="validate every fragment")
    checking.add_argument("--base", help="the commit before: refuse rows added to the table")
    sub.add_parser("assemble", help="append their rows to the log and delete the fragments")
    args = parser.parse_args(argv)
    try:
        lines, end, rows, paths = collect(args.root)
        check = args.command == "check"
        new, sure = rows_added(args.root, args.base, lines) if check and args.base else ([], True)
        if new:
            n, row = new[-1]  # in CI, no text of the row's (Codex round 1 on #1395)
            shown_ = "" if in_ci() else f", {row[:40]}…"
            fix = f"put it in {FOLDER}/<issue or slug>.md, which the version PR moves there"
            raise Refused(
                f"{DECISIONS}:{n}: a row added to the log's table itself{shown_}: it conflicts "
                f"with every sibling's; {fix} (docs/verification.d/README.md)"
                if sure
                else f"{DECISIONS}:{n}: a row added to the log's table itself, or one amended "
                f"beside rows moved{shown_}: a row added conflicts with every sibling's, so "
                f"{fix}; an amendment, in a pull request apart from the moves "
                "(docs/verification.d/README.md)"
            )
        if check:
            print(f"{len(rows)} row{'s'[: len(rows) != 1]}, {len(paths)} fragment"
                  f"{'s'[: len(paths) != 1]}: ok")  # fmt: skip
            return 0
        if not rows:  # a release with no row is common: nothing to do, and no refusal
            print(f"no fragment in {FOLDER}: {DECISIONS} unchanged")
            return 0
        target = args.root / DECISIONS
        handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".DECISIONS.md.")
        try:  # replaced whole, or not at all; the temporary file is this run's own
            with os.fdopen(handle, "w", encoding="utf-8") as f:
                f.write("\n".join([*lines[:end], *rows, *lines[end:]]))
            os.chmod(temporary, target.stat().st_mode & 0o7777)
            os.replace(temporary, target)
        except OSError:
            Path(temporary).unlink(missing_ok=True)
            raise
        for n, path in enumerate(paths):
            try:
                path.unlink()
            except OSError as e:
                left = " ".join(f"{FOLDER}/{p.name}" for p in paths[n:])
                raise Refused(
                    f"{len(rows)} row{'s'[: len(rows) != 1]} written, but {e}: delete by "
                    f"hand: {left}"
                ) from None
        added = f"{len(rows)} row{'s'[: len(rows) != 1]}"
        gone = f"{len(paths)} fragment{'s'[: len(paths) != 1]}"
        print(f"{DECISIONS}: {added} added to the log; deleted: {gone}")
        return 0
    except (Refused, OSError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

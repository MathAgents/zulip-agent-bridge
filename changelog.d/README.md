# Changelog fragments

Each pull request adds its `CHANGELOG.md` entry here, as a file of its own, `changelog.d/<issue or slug>.md`, rather than under `CHANGELOG.md`'s headings, so that sibling pull requests don't conflict there (#1274). A release's version PR assembles the fragments into its section of `CHANGELOG.md` and deletes them.

A fragment's first line names its section, exactly one of: `The admin server`, `The files host`, `The bridge, on the participants' VMs and your own machines`, `Workshop scripts and the admin bot`, `Deploying`, `Images`, `Docs`, `Tests and CI`, `Known limits`. The rest is the entry, as `CHANGELOG.md` writes one: a bullet, `- `, its lines indented two spaces and wrapped at 100 characters. A change for two sections takes two fragments, such as `1274.md` and `1274-docs.md`. This pull request's own:

```markdown
Tests and CI

- Each pull request adds its CHANGELOG entry as a fragment, `changelog.d/<issue or slug>.md`, …
```

A fragment may not hold these, on any line, not even in code (#1331):

- `]:`, which every link reference definition has (`[label]: url`, a footnote's `[^1]:` too): its label would apply to all of `CHANGELOG.md`, so that the same `[label]` in every other entry would become its link. Write a link inline, `[text](url)`, and in code put a blank before the colon (`` `lines[0] :` ``).
- `<!--`, an HTML comment's start: one left open hides the rest of `CHANGELOG.md` on GitHub, every older release with it. Describe the comment in words.
- A closing `</body>` or `</html>`, in any case, anywhere in a line, its name followed by a blank, `/`, `>` or the line's end: GitHub shows nothing of `CHANGELOG.md` after it. Describe the tag in words. (`` `cat </body.txt` `` is no such tag.)
- A control character, any but the tab, and DEL: GitHub's renderer reads a form feed or a vertical tab as a blank in a tag, where `check` wouldn't see the tag, and none shows in a diff (#1355).
- Under a paragraph in a nested item, a line less indented than that item's text but four columns or more into the item around it, which starts a heading, a fence, a break or a list item. GitHub reads it as a line of the paragraph, and other renderers as a block of its own. Indent it as the item's text, or put a blank line before it.
- An HTML block: a line whose text, after its indent and list markers, starts with a block-level tag (`<div>`, `<pre>`, `<table>`, `<details>`, …), `<!`, `<?`, or a tag alone on its line.
- A block quote: a line whose text, after its indent and list markers, starts with `>`. Quote a message inline, in quotation marks; in code, put a word before the `>`.

The last two `check` doesn't read as CommonMark does, so it can't tell where they end. Name a tag in inline code, as `` `<div>` ``, in the middle of a line.

Outside inline code and fenced blocks, a fragment holds no raw HTML either: no `<` followed by a letter, `/`, `!` or `?` (an open or closing tag, a comment, a declaration, a processing instruction), anywhere in a line (#1355). GitHub's renderer drops a tag it doesn't know, so that `"reset at <time>"` shows as `"reset at "`. A table's tags, an unclosed `<div>` or a `</ul>` change how the rest of the page reads. Put a tag, or a placeholder written like one (`<ws>`), in inline code: `` `<ws>` ``. A code span may run over a line's end, as `` `zab share --revoke` `` and its `<repo>` do in `CHANGELOG.md`. Two of GitHub's rules for backticks can show a tag in code as raw HTML: a string of more than 80 backticks opens no code span, and after a backtick string that nothing as long closes, a later code span may not open (#1574). So after such a string, anywhere in its paragraph, or in its cell where `check` reads a table's row (below), `check` refuses any `<` followed by a letter, `/`, `!` or `?`, in code or not, an autolink's and an escaped `\<` too: close the string with one as long, or put a backslash before each of its backticks (`` \` ``), and keep a string to 80 backticks. A bare URL (`https://…`, `www.…`) holds no backtick, bracket or backslash. GitHub takes them into a URL it links, and reads them as markdown in one it doesn't link, by rules `check` doesn't read: inline code right after a URL may then be none, and the tag in it shows as raw HTML (#1420). Put the whole URL in the code, `` `https://example.org/<ws>/files` ``, or a blank before the backtick, the bracket or the backslash. An autolink, `<https://example.org>`, and `a < b` are fine; so is `\<`, a `<` that a backslash escapes.

A table, GitHub's `| a | b |` with its `|---|` line, is fine. `check` takes a table to start at the first of a paragraph's lines that holds a `|` and has under it a `|---|` line of as many cells, and from there to the paragraph's end reads each cell of each line alone, as GitHub reads a table's cells; the lines above it are read as a paragraph of their own. GitHub finds its tables otherwise in the three shapes known so far, listed below. The blank line usually put before one loosens the section's list, as any blank line in an entry does; without it, GitHub still reads the table, and the list stays tight if the table has a body row. A header and its `|---|` line alone loosen the list all the same.

`check` holds `CHANGELOG.md` itself to the same rules as a fragment: no `]:`, `<!--`, closing `</body>` or `</html>`, control character, carriage return, block quote, raw HTML outside code, or bare URL that holds a backtick, a bracket or a backslash, its fences, indented code, tables and links read as a fragment's are. The version PR's text, written by hand above `**Changes since …**`, is checked too, and `assemble` refuses to write into a `CHANGELOG.md` that breaks them, naming the line.

**What `check` is for.** It catches raw HTML written by accident, such as a placeholder like `<ws>` left outside code, which GitHub drops silently, and the other slips listed above. It is no proof against an entry crafted to pass it: `check` reads Markdown by hand, GitHub reads it with cmark-gfm, and attacks with GitHub's renderer as the judge have found shapes the two read apart three times (#1420, #1574, #1578). A fragment is still reviewed before it merges, as every change is, and a change that comes from a pull request on the public repository is reviewed and merged by the maintainer (`CONTRIBUTING.md`).

These entries pass `check`, with `<t>` or `<img src=q>` alike, and GitHub's renderer showed each, as written here, with its tag raw (#1578). Write none of them; a shape found later goes in this list.

1. **A table's header row with no `|`.** GitHub reads a table whose header, `s` and its backtick, has no `|`, and renders the `<img src=q>` in its body as an image element. `check` takes a header only from a line that holds a `|`, so it sees no table, and reads a code span from the first backtick to the last.

   ```markdown
   - s `
     |---|
     <img src=q>`
   ```

2. **A first `|---|` line whose cells don't match the line above it.** GitHub then makes no table of that paragraph, and drops the `<t>`. `check` takes the later `` c | `d `` and `|---|---|` for a table, and reads `` `<t>` `` as a cell's code.

   ```markdown
   - a | b
     |---|
     c | `d
     |---|---|
     `<t>` |
   ```

3. **A `|---|` line that is a lazy continuation line,** less indented than the text of its paragraph's item. GitHub makes no table there, and renders the `<img src=q>` as an image element. `check` takes `` a | `b `` and `|---|---|` for a table, and reads `` `<img src=q>` `` as a cell's code.

   ```markdown
   - s
     - a | `b
     |---|---|
     `<img src=q>` | c
   ```

`python3 tools/changelog.py check` checks every fragment, as CI does, and `python3 tools/changelog.py show` prints the section they make.

"""The VMs table of a workshop's page, sorted by a column (#1515; docs/ADMIN.md §4.2,
`zab.admin.pages.COLUMNS`): each column by its value, in both directions, a row without one
last either way, ties in the default order; the page without a sort as it was."""

from __future__ import annotations

import hashlib
import html
import itertools
import json
import math
import re

from zab.admin import pages

from .test_admin_pages import UNKNOWN

T = 1_800_000_000.0  # 2027-01-15T08:00:00Z
NOW = T + 120
G = 2**30
#: main's page of `section()` at 6e6f09b8, before #1515 (`default`), and its headings, which
#: are now links: the only bytes the page without a sort changes.
MAIN = "bf50a83f2a7e6171b9d51f1c503cba975f851fd3ca6e89ccbe68f8db3b25e28c"
MAIN_HEADINGS = (
    "<tr><th>VM</th><th>State</th><th>zab</th><th>Signed in</th><th>Doctor</th><th>Sentinel</th>"
    "<th>Last activity</th><th>CPU</th><th>Memory</th><th>Disk</th><th>Idle stop</th>"
    "<th>Waker</th><th>Cost (month)</th><th>Read</th></tr>"
)


def hour(**backends: tuple) -> dict:
    """A read's `tokens_last_hour` (#1108): each backend's turns, input and output."""
    keys = ("turns", "input_tokens", "output_tokens")
    return {b: dict(zip(keys, backends.get(b, (0, 0, 0)), strict=True)) | {
        "cache_read_tokens": None, "cache_write_tokens": None} for b in ("claude", "codex")
    }  # fmt: skip


def fleet() -> list[dict]:
    """Seven rows, in no order: running VMs and stopped ones, one unreachable, a row without a
    VM, a spare, an unlisted VM whose tag no route takes (`Zed`), zab 0.2.9 to 0.2.27 with a
    release candidate and a version that is no release, and in each column a row or more
    without a value and two that tie."""
    return [
        {"slug": "alice", "kind": "participant", "state": "running",
         "launched_at": "2027-01-15T05:00:00Z", "cost": {"month": 3.0},
         "waker": {"opted_in": True, "last_wake": "2027-01-15T06:00:00Z"},
         "status": {"at": T - 300, "bridge": "active", "zab_version": "0.2.25",
                    "codex_login": "ok", "claude_login": "ok", "doctor_failures": [],
                    "sentinel": "ok", "last_activity": "2027-01-15T07:30:00Z",
                    "load": {"load1": 4.0, "cpus": 8},
                    "memory": {"used_bytes": 8 * G, "total_bytes": 32 * G},
                    "disk_percent": 42, "idle_stop": {"enabled": True, "minutes": 60},
                    "tokens_last_hour": hour(claude=(25, 3_400_000, 12_345))}},
        {"slug": "bob", "kind": "participant", "state": "stopped",
         "launched_at": "2027-01-13T08:00:00Z", "cost": {"month": 1.5},
         "waker": {"opted_in": False},
         "status": {"at": T - 86400, "zab_version": "0.2.9", "codex_login": "ok",
                    "claude_login": "FAIL", "doctor_failures": ["claude: not signed in"],
                    "sentinel": "down", "last_activity": "2027-01-14T07:00:00Z",
                    "load": {"load1": 0.1, "cpus": 8},
                    "memory": {"used_bytes": 2 * G, "total_bytes": 32 * G},
                    "disk_percent": 8, "idle_stop": {"enabled": False},
                    "tokens_last_hour": hour(claude=(9, 9, 9))}},  # read a day ago: no value
        {"slug": "carol", "kind": "participant", "state": "no VM",  # its last read: of no VM
         "status": {"at": T - 60, "zab_version": "0.2.26", "codex_login": "ok",
                    "claude_login": "ok", "disk_percent": 50}},
        {"slug": "dave", "kind": "participant", "state": "running",
         "launched_at": "2027-01-15T07:30:00Z", "cost": {"month": 3.0},
         "waker": {"opted_in": True},
         "status": {"at": T - 60, "zab_version": "0.2.27rc1", "last_activity": "nonsense",
                    "memory": {"used_bytes": 1, "total_bytes": 0}, "disk_percent": 42,
                    "idle_stop": {"enabled": True, "minutes": 120},
                    "tokens_last_hour": hour()}},
        {"slug": "erin", "kind": "participant", "state": "running",
         "launched_at": "2027-01-15T03:00:00Z", "cost": {"month": 12.0},
         "waker": {"opted_in": True, "last_wake": "2027-01-15T07:59:00Z"},
         "status": {"at": T - 120, "bridge": "unreachable", "zab_version": "0.2.27",
                    "codex_login": "FAIL", "claude_login": "ok",
                    "doctor_failures": ["codex: not signed in", "git: push fails"],
                    "sentinel": "stale, no mark", "last_activity": "2027-01-15T07:50:00Z",
                    "load": {"load1": 12.0, "cpus": 8},
                    "memory": {"used_bytes": 30 * G, "total_bytes": 32 * G},
                    "disk_percent": 95, "idle_stop": {"enabled": True},
                    "tokens_last_hour": hour(claude=(2, None, 7), codex=(3, 120_000, 0))}},
        {"slug": "zab-spare-1", "kind": "spare", "state": "running",
         "launched_at": "2027-01-15T07:50:00Z", "cost": {"month": 0.5},
         "waker": {"opted_in": False}, "status": None},
        {"slug": "Zed", "kind": "unlisted", "state": "stopped",
         "launched_at": "2027-01-14T08:00:00Z",
         "status": {"at": T - 90000, "zab_version": "0.3.0.dev1", "codex_login": "FAIL",
                    "claude_login": "FAIL", "doctor_failures": ["Zulip: unreachable"],
                    "last_activity": "2027-01-15T07:00:00Z", "load": {"load1": 2.0, "cpus": 4}}},
    ]  # fmt: skip


def section() -> dict:
    """The workshop's section: `fleet`, with an open plan, a cost line and an EC2 read, all of
    this file's own, so that the default page's digest rests on nothing else."""
    return {
        "region": "us-west-2", "site": "https://zulip.example.com", "channels": [42],
        "ec2": {"at": "2027-01-15T08:00:00Z", "error": None},
        "cost": {"month": 20.0, "projected": 64.0, "running": 3, "vms": 6, "spares": 1,
                 "spares_running": 1, "hours_today": 9.5, "unpriced": []},
        "plans": [{"plan": "P-7", "verb": "stop", "targets": ["bob"], "state": "pending",
                   "approvals": 0, "needed": 1, "requester": "Olga Organizer",
                   "expires_at": "2027-01-15T08:08:05Z"}],
        "vms": fleet(),
    }  # fmt: skip


def records() -> list[dict]:
    return [
        {"seq": 1, "ts": "2027-01-15T07:00:00Z", "event": "apply_end", "workshop": "harvard-2026",
         "plan": "P-1", "verb": "stop", "exit": 0, "outcome": "done", "slugs": ["bob"],
         "people": [{"id": 103, "name": "Olga Organizer", "as": "requester"}]},
    ]  # fmt: skip


def default(ws: dict) -> str:
    return pages.workshop("harvard-2026", ws, records(), NOW, user="Olga Organizer")


def sorted_page(name: str, descending: bool) -> str:
    sort = (pages.SORTS[name], descending)
    return pages.workshop("harvard-2026", section(), records(), NOW, user="Olga Organizer",
                          sort=sort)  # fmt: skip


def parts(page: str) -> tuple[str, str, list[str]]:
    """The page outside its VMs table, the table's headings, and its rows, in sorted order."""
    before, rest = page.split('<table class="fleet"><thead>', 1)
    head, rest = rest.split("</thead>", 1)
    body, after = rest.split("</table>", 1)
    return before + after, head, sorted(re.findall(r"<tr>.*?</tr>\n", body))


def slugs(page: str) -> list[str]:
    """The VMs table's rows, by their first cell's slug, linked or not."""
    table = page.split('<table class="fleet">', 1)[1].split("</table>", 1)[0]
    return re.findall(r"<tr><td>(?:<a [^>]*>|<span [^>]*>)([^<]*)<", table)


#: Each column's order of `fleet` ascending, then descending; the default order is erin, Zed,
#: bob, alice, dave, zab-spare-1, carol (`rank`), which ties and the rows without a value keep.
EXPECTED = {
    "vm":            ("alice bob carol dave erin zab-spare-1 Zed",
                      "Zed zab-spare-1 erin dave carol bob alice"),
    "state":         ("carol alice dave zab-spare-1 Zed bob erin",
                      "Zed bob zab-spare-1 dave alice carol erin"),
    "zab":           ("bob alice dave erin Zed zab-spare-1 carol",
                      "erin dave alice bob Zed zab-spare-1 carol"),
    "signed-in":     ("alice erin bob Zed dave zab-spare-1 carol",
                      "Zed bob erin alice dave zab-spare-1 carol"),
    "doctor":        ("bob erin Zed alice dave zab-spare-1 carol",
                      "Zed erin bob alice dave zab-spare-1 carol"),
    "sentinel":      ("bob alice erin Zed dave zab-spare-1 carol",
                      "erin alice bob Zed dave zab-spare-1 carol"),
    "last-activity": ("bob Zed alice erin dave zab-spare-1 carol",
                      "erin alice Zed bob dave zab-spare-1 carol"),
    "cpu":           ("bob Zed alice erin dave zab-spare-1 carol",
                      "erin Zed alice bob dave zab-spare-1 carol"),
    "memory":        ("bob alice erin Zed dave zab-spare-1 carol",
                      "erin alice bob Zed dave zab-spare-1 carol"),
    "disk":          ("bob alice dave erin Zed zab-spare-1 carol",
                      "erin alice dave bob Zed zab-spare-1 carol"),
    "tokens":        ("dave erin alice Zed bob zab-spare-1 carol",
                      "alice erin dave Zed bob zab-spare-1 carol"),
    "idle-stop":     ("bob alice dave erin Zed zab-spare-1 carol",
                      "erin dave alice bob Zed zab-spare-1 carol"),
    "waker":         ("bob zab-spare-1 dave alice erin Zed carol",
                      "erin alice dave bob zab-spare-1 Zed carol"),
    "cost":          ("zab-spare-1 bob alice dave erin Zed carol",
                      "erin alice dave bob zab-spare-1 Zed carol"),
    "read":          ("Zed bob alice erin dave zab-spare-1 carol",
                      "dave erin alice bob Zed zab-spare-1 carol"),
}  # fmt: skip


def test_each_column_sorts_by_its_value_both_ways():
    """Criteria 3 and 6: each column in both directions, by its value: CPU's 2.0 of 4 ties
    alice's 4.0 of 8, the disk's 8% comes before 42%, idle stop's `off` before 60 and 120 min
    and `on`, a cost of $12 after $3, text with case aside (`Zed`, `Claude only`), versions in
    release order; ties and the rows without a value (last) in the default order. Only the
    rows' order changes: the rest of the page, and each row, are the default page's."""
    assert [column.name for column in pages.COLUMNS] == list(EXPECTED)
    outside, _, rows = parts(default(section()))
    assert slugs(default(section())) == "erin Zed bob alice dave zab-spare-1 carol".split()
    for name, ways in EXPECTED.items():
        for descending, want in zip((False, True), ways, strict=True):
            page = sorted_page(name, descending)
            assert slugs(page) == want.split(), (name, descending)
            assert (parts(page)[0], parts(page)[2]) == (outside, rows), (name, descending)


def test_a_row_without_a_value_is_one_whose_cell_shows_none():
    """Criterion 3's rows without a value, which sort last, are those whose cell shows `?`,
    `never`, `unknown` or nothing; in State, `unreachable` (no uptime, nor EC2's state); in
    zab, a version that names no release (`0.3.0.dev1`), shown but in no release's place."""
    body = default(section()).split('<table class="fleet">', 1)[1].split("</thead>", 1)[1]
    by_slug = {vm["slug"]: pages.current(vm, NOW) for vm in fleet()}
    seen = 0
    for row in re.findall(r"<tr>(.*?)</tr>", body.split("</table>", 1)[0]):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<td>(.*?)</td>", row)]  # fmt: skip
        vm = by_slug[cells[0].split()[0]]
        for column, cell in zip(pages.COLUMNS, cells, strict=True):
            none = cell in ("?", "never", "unknown", "") or (column.name, cell) in {
                ("state", "unreachable"), ("zab", "0.3.0.dev1")
            }  # fmt: skip
            assert (column.key(vm) is None) == none, (vm["slug"], column.name, cell)
            seen += none
    assert seen == 41  # every column's rows without a value, as EXPECTED puts them last


def test_a_sentinel_that_reads_unknown_has_no_value():
    """Codex round 1: a sentinel that reads `unknown` alone (the doctor couldn't ask systemd)
    comes after `ok` and `down` in both directions; a join with a state keeps that state."""
    vms = [{"slug": slug, "kind": "participant", "state": "running", "status": {"sentinel": said}}
           for slug, said in (("alice", "unknown"), ("bob", "ok"), ("carol", "down"),
                              ("dave", "unknown, stale"))]  # fmt: skip
    sort = pages.SORTS["sentinel"]
    for descending, want in ((False, "carol bob dave alice"), (True, "dave bob carol alice")):
        page = pages.workshop("w", {"vms": vms}, [], NOW, user="O", sort=(sort, descending))
        assert slugs(page) == want.split(), descending
    assert "<td>unknown</td>" in page


def test_versions_in_deploy_shs_order():
    """Criterion 3: zab's column in `tagcheck.vkey`'s order, deploy.sh's: a release candidate
    before its release, `0.2.9` before `0.2.25`; any other text has no place."""

    def key(version):
        return pages._version_key({"state": "running", "status": {"zab_version": version}})

    order = ["0.2.9", "0.2.25", "0.2.27rc1", "0.2.27rc10", "0.2.27", "0.10.0"]
    assert sorted(reversed(order), key=key) == order
    for odd in ("0.3.0.dev1", "v0.2.6", "", "0.02.6", "0.2.6 ", None, 26, ["0.2.6"]):
        assert key(odd) is None, odd


def test_the_headings_link_each_column_and_mark_the_sorted_one():
    """Criteria 1 and 5: each heading is a link, built from `COLUMNS` alone, to the page sorted
    by its column, ascending; the sorted one's goes the other way, and it alone has its arrow,
    as text, and `aria-sort`."""
    plain = parts(default(section()))[1]
    links = re.findall(r'<th><a href="\?sort=([a-z-]+)&amp;dir=asc">([^<]+)</a></th>', plain)
    assert links == [(column.name, column.heading) for column in pages.COLUMNS]
    assert "aria-sort" not in plain
    for column in pages.COLUMNS:
        mine = f'<th><a href="?sort={column.name}&amp;dir=asc">{column.heading}</a></th>'
        for descending, word, arrow, way in ((False, "ascending", "▲", "desc"),
                                             (True, "descending", "▼", "asc")):  # fmt: skip
            head = parts(sorted_page(column.name, descending))[1]
            cell = (
                f'<th aria-sort="{word}"><a href="?sort={column.name}&amp;dir={way}">'
                f'{column.heading}</a> <span aria-hidden="true">{arrow}</span></th>'
            )
            assert head == plain.replace(mine, cell), (column.name, descending)


def test_the_page_without_a_sort_is_mains_but_for_its_headings():
    """Criterion 4, read with criterion 1, whose links the headings must be: the page without
    a sort is main's of the same data byte for byte, once its headings are main's again
    (`MAIN`, taken at 6e6f09b8 from this file's `default(section())`), its note on unlisted
    VMs, whose words #1408 changed, and without #1108's column and note."""
    was = "An unlisted VM's participant tag is no row of the roster and no spare: "
    now = (
        "An unlisted VM is no row's VM and no spare, though its participant tag may still name "
        "a row: "
    )
    page = default(section())
    assert page.count(now) == 1
    page = page.replace(now, was)
    tokens = f'<p class="note">{html.escape(pages.TOKENS_NOTE)}</p>\n'
    assert page.count(tokens) == 1
    page = page.replace(tokens, "")
    at = place("tokens")
    column = re.compile(rf"(<tr>(?:<td>(?:(?!</td>).)*</td>){{{at}}})<td>(?:(?!</td>).)*</td>")
    before, table = page.split('<table class="fleet">', 1)
    table, cut = column.subn(r"\1", table, count=len(fleet()))
    assert cut == len(fleet())
    page = before + '<table class="fleet">' + table
    head = parts(page)[1]
    assert head.startswith('<tr><th><a href="?sort=vm&amp;dir=asc">') and page.count(head) == 1
    assert hashlib.sha256(page.replace(head, MAIN_HEADINGS).encode()).hexdigest() == MAIN


# ------------------------------------------ #1525: a time that is no finite number; two keys


def cells(page: str) -> dict[str, list[str]]:
    """The VMs table's cells as text, by the row's slug, in the page's order."""
    body = page.split('<table class="fleet">', 1)[1].split("</thead>", 1)[1]
    found = {}
    for row in re.findall(r"<tr>(.*?)</tr>", body.split("</table>", 1)[0]):
        texts = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<td>(.*?)</td>", row)]  # fmt: skip
        found[texts[0].split()[0]] = texts
    return found


def place(name: str) -> int:
    """The column's place among the VMs table's cells."""
    return [column.name for column in pages.COLUMNS].index(name)


def sort(vms: list[dict], name: str, descending: bool) -> str:
    return pages.workshop("w", {"vms": vms}, [], NOW, user="O",
                          sort=(pages.SORTS[name], descending))  # fmt: skip


#: The four columns whose keys read a time (N1 of #1525): a running VM's row that holds `t` there.
TIMES = {
    "state": lambda t: {"state": "running", "launched_at": t},
    "waker": lambda t: {"state": "running", "waker": {"opted_in": True, "last_wake": t}},
    "last-activity": lambda t: {"state": "running", "status": {"at": T, "last_activity": t}},
    "read": lambda t: {"state": "running", "status": {"at": t}},
}
#: Rows a to d at T-60, a time not finite, T-7200 and T-3600 (the review's): the cell of b, the
#: one not finite, and the rows' order ascending, then descending. In State b's start is
#: unknown, and in Waker its last wake, to the key as to the cell: it sorts as a running VM with
#: no start known does, or one opted in with no wake known, before those with one ascending and
#: after them descending. In Last activity and Read it has no value, `?`: last both ways.
NOT_FINITE = {
    "state": ("running", "b c d a", "a d c b"),
    "waker": ("on, woke ?", "b c d a", "a d c b"),
    "last-activity": ("?", "c d a b", "a d c b"),
    "read": ("?", "c d a b", "a d c b"),
}


def test_a_time_that_is_no_finite_number_is_unknown_to_its_cell_and_its_key():
    """N1 of #1525: `NaN`, `Infinity` and `-Infinity`, as `json.loads` reads them (the console's
    `_json`), in each column whose key reads a time. At fd9bd02c a `NaN` misordered the other
    rows (Last activity ascending gave a b c d); in Last activity, Read and Waker it and
    `Infinity` showed as `just now` and `-Infinity` raised (`age`), in State as `running 0 min`
    and `running inf days`; the VM's page raised on any of them in Last activity (`_utc`). Now
    each is a time unknown (`_epoch`): `NOT_FINITE`'s cell and place, both ways. So is a time
    past `time_t`, and an int too large for a float (#1582; `UNKNOWN`)."""
    for (name, make), literal in itertools.product(TIMES.items(), UNKNOWN):
        cell, *ways = NOT_FINITE[name]
        times = json.loads(f"[{T - 60}, {literal}, {T - 7200}, {T - 3600}]")
        vms = [{"slug": slug, "kind": "participant", **make(t)}
               for slug, t in zip("abcd", times, strict=True)]  # fmt: skip
        for descending, want in zip((False, True), ways, strict=True):
            page = sort(vms, name, descending)
            assert slugs(page) == want.split(), (name, literal, descending)
            assert cells(page)["b"][place(name)] == cell, (name, literal)
        shown = pages.vm("w", {"vms": vms}, "b", NOW, user="O")
        assert shown is not None and "<tr><td>Last activity</td><td>? (?)</td></tr>" in shown


def in_order(rows: list[dict], out: list[dict], column: pages.Column, descending: bool) -> None:
    """`ordered`'s promise: `out` is `rows`, which are in the default order, with the rows that
    have a key first, then those without one. Any two keys compare (a `NaN` compares with none),
    every pair of rows with a key is in its order, not only the rows next to each other (a `NaN`
    misorders rows it isn't next to), and ties and the rows without a key keep the default
    order."""
    at = {id(vm): i for i, vm in enumerate(rows)}
    assert sorted(at[id(vm)] for vm in out) == list(range(len(rows)))
    keys = [column.key(vm) for vm in out]
    have = sum(key is not None for key in keys)
    assert all(key is None for key in keys[have:]), keys
    for i, j in itertools.combinations(range(have), 2):
        a, b = keys[i], keys[j]
        assert [a < b, a == b, b < a].count(True) == 1, (a, b)
        assert not (a < b if descending else b < a), (keys, descending)
        assert a != b or at[id(out[i])] < at[id(out[j])], keys
    last = [at[id(vm)] for vm in out[have:]]
    assert last == sorted(last), last


def test_no_time_misorders_the_other_rows():
    """N1 of #1525, a small exhaustive check: every table of four rows whose time, in all four
    of `TIMES`'s fields at once, is one of two finite ones, `NaN`, `Infinity`, `-Infinity` or
    none (1,296 tables, ties among them) renders, and each of the four columns sorts it in order
    both ways (`in_order`). The review's fuzz found 505 pages misordered of 88,984, each with a
    `NaN`. About 0.2 s on two threads here, for the 10,368 orders."""
    times = (T - 7200, T - 60, math.nan, math.inf, -math.inf, None)
    for chosen in itertools.product(times, repeat=4):
        vms = [{"slug": slug, "kind": "participant", "state": "running", "launched_at": t,
                "waker": {"opted_in": True, "last_wake": t},
                "status": {"at": t, "last_activity": t}}
               for slug, t in zip("abcd", chosen, strict=True)]  # fmt: skip
        assert slugs(pages.workshop("w", {"vms": vms}, [], NOW, user="O")) == list("abcd")
        for name, descending in itertools.product(TIMES, (False, True)):
            column = pages.SORTS[name]
            in_order(vms, pages.ordered(vms, (column, descending)), column, descending)


def test_memory_sorts_by_the_share_used():
    """N2 of #1525: Memory sorts by used ÷ total, as its bar shows it, not by the bytes used:
    8 of 32 GB (25%) before 3 of 4 GB (75%) ascending. Every total in `fleet` is 32 GiB, where
    the two orders agree."""
    vms = [{"slug": slug, "kind": "participant", "state": "running",
            "status": {"memory": {"used_bytes": used * G, "total_bytes": total * G}}}
           for slug, used, total in (("alice", 3, 4), ("bob", 8, 32))]  # fmt: skip
    for descending, want in ((False, "bob alice"), (True, "alice bob")):
        page = sort(vms, "memory", descending)
        assert slugs(page) == want.split(), descending
    shown = {slug: row[place("memory")] for slug, row in cells(page).items()}
    assert shown == {"alice": "3.0 of 4 GB", "bob": "8.0 of 32 GB"}


def test_a_row_without_a_vm_has_no_sentinel_whatever_its_last_read_said():
    """N2 of #1525: a row without a VM sorts by `_status(vm)`, as its cell shows it, which keeps
    nothing of its last read, that of a VM it no longer has: `?`, last both ways. Its read's
    own `down` would sort bob first ascending, and `stale` carol first descending. Carol's read
    in `fleet` has no `sentinel`, where the two keys agree."""
    vms = [{"slug": slug, "kind": "participant", "state": state, "status": {"sentinel": said}}
           for slug, state, said in (("alice", "running", "ok"), ("bob", "no VM", "down"),
                                     ("carol", "no VM", "stale"))]  # fmt: skip
    for descending in (False, True):
        page = sort(vms, "sentinel", descending)
        assert slugs(page) == ["alice", "bob", "carol"], descending
        assert [row[place("sentinel")] for row in cells(page).values()] == ["ok", "?", "?"]

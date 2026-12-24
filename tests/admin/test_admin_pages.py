"""The console's pages (docs/ADMIN.md §4.2, §4.3; `zab.admin.pages`), rendered from the
collector's golden snapshot: escaped, with no inline script or style, problems first."""

import copy
import json
import re
import tracemalloc
from pathlib import Path

import pytest

from zab.admin import collector, pages

GOLDEN = Path(__file__).parent / "golden" / "collector-snapshot.json"
CSS = Path(pages.__file__).parent / "static" / "console.css"
NOW = 1_800_000_000.0 + 120  # two minutes after the snapshot
#: Numbers `json.loads` reads that are no time: not finite, past `pages.LATEST` (`time.gmtime`
#: raises OSError on 1e17 and OverflowError on 1e20; it takes 67768036191676792, on which
#: `time.strftime` raises, and the int 67768036191676799, but not the float it rounds to: Codex
#: on #1619), or an int too large for a float.
UNKNOWN = ("NaN", "Infinity", "-Infinity", "1e400", "1e17", "-1e17", "1e20",
           "67768036191676792", "67768036191676799", "1" + "0" * 400)  # fmt: skip
EVIL = '<script>alert(1)</script>"><img src=x onerror=alert(2)>'


@pytest.fixture
def snapshot():
    return json.loads(GOLDEN.read_text())


def harvard(snapshot):
    return snapshot["workshops"]["harvard-2026"]


def records(n=3, workshop="harvard-2026"):
    return [
        {"seq": i, "ts": f"2027-01-15T07:{i % 60:02d}:00Z", "event": "apply_end",
         "workshop": workshop, "plan": f"P-{i}", "verb": "stop", "exit": 0, "outcome": "done",
         "slugs": ["bob"], "people": [{"id": 103, "name": "Olga Organizer", "as": "requester"}]}
        for i in range(1, n + 1)
    ]  # fmt: skip


def every_page(snapshot):
    ws = harvard(snapshot)
    yield pages.index(snapshot, ["harvard-2026", "zab-test"], NOW, user="Drew")
    yield pages.workshop("harvard-2026", ws, records(), NOW, user="Drew")
    sort = (pages.SORTS["last-activity"], True)  # #1515
    yield pages.workshop("harvard-2026", ws, records(), NOW, user="Drew", sort=sort)
    for row in ws["vms"]:
        yield pages.vm("harvard-2026", ws, row["slug"], NOW, user="Drew")
    yield pages.actions("harvard-2026", records(), NOW, user="Drew")
    yield pages.login("That link was used already.")
    yield pages.message("Not found", "No such page.")


def test_no_inline_script_or_style_anywhere(snapshot):
    """§4.3: the policy allows `/static/console.css` and `/static/login.js` only."""
    for html in every_page(snapshot):
        assert html.startswith("<!doctype html>")
        assert '<link rel="stylesheet" href="/static/console.css">' in html
        assert not re.search(r"\sstyle\s*=", html, re.I)
        assert not re.search(r"<style", html, re.I)
        assert not re.search(r"\son[a-z]+\s*=", html, re.I)  # no event handler attribute
        for tag in re.findall(r"<script\b[^>]*>", html, re.I):
            assert tag == '<script src="/static/login.js">'
        assert "javascript:" not in html.lower()


def test_the_fleet_pages_refresh_and_the_sign_in_page_does_not(snapshot):
    *fleet, login, message = every_page(snapshot)
    assert all('<meta http-equiv="refresh" content="60">' in html for html in fleet)
    assert "http-equiv" not in login and "http-equiv" not in message
    assert '<script src="/static/login.js"></script>' in login
    assert '<form id="login" method="post" action="/login">' in login
    assert '<input type="hidden" name="token" id="token" value="">' in login
    assert "That link was used already." in login


def test_every_value_is_escaped(snapshot):
    ws = harvard(snapshot)
    alice = ws["vms"][0]
    alice["status"] |= {"doctor_failures": [EVIL], "last_error": EVIL, "zab_version": EVIL}
    alice["status"]["idle_stop"]["last_verdict"] = EVIL
    ws["plans"][0]["requester"] = EVIL
    ws["site"] = 'https://zulip.example.com/"><script>'
    shown = [
        pages.workshop("harvard-2026", ws, records(), NOW, user=EVIL),
        pages.vm("harvard-2026", ws, "alice", NOW, user=EVIL),
        pages.actions(
            "harvard-2026",
            [
                {
                    **records(1)[0],
                    "reason": EVIL,
                    "people": [{"id": 1, "name": EVIL, "as": "sender"}],
                }
            ],
            NOW,
            user=EVIL,
        ),
        pages.message(EVIL, EVIL),
    ]
    for html in shown:
        assert "<script>" not in html and "<img" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;&quot;&gt;&lt;img" in html


def test_problems_first(snapshot):
    ws = harvard(snapshot)
    by_slug = {row["slug"]: row for row in ws["vms"]}
    by_slug["zed"]["status"] = {"strained": ["mem"]}
    by_slug["zab-spare-1"]["status"] = {"bridge": "unreachable"}  # running, can't be reached
    by_slug["alice"]["status"]["doctor_failures"] = ["claude: not signed in"]
    order = [row["slug"] for row in sorted(ws["vms"], key=pages.rank)]
    assert order == ["zab-spare-1", "alice", "zed", "bob", "carol"]
    html = pages.workshop("harvard-2026", ws, [], NOW, user="Drew")
    shown = re.findall(r'href="/w/harvard-2026/vm/([^"]+)"', html)
    assert shown == order
    assert '<a class="problem" href="/w/harvard-2026/vm/zab-spare-1">' in html
    assert '<a class="strain" href="/w/harvard-2026/vm/zed">' in html


def test_bars_in_the_colours_of_vm():
    """#204's thresholds, on the whole percent: green below 70, yellow below 80, orange below
    90, red from 90; any use above zero fills a cell."""
    for fraction, cls in ((0, "w0 green"), (0.001, "w1 green"), (0.694, "w7 green"),
                          (0.695, "w7 yellow"), (0.8, "w8 orange"), (0.9, "w9 red"),
                          (1.7, "w10 red")):  # fmt: skip
        assert f'class="fill {cls}"' in pages.bar(fraction, "x"), fraction
    cpu, mem, disk = pages.resources(harvard(json.loads(GOLDEN.read_text()))["vms"][0])
    assert "0.5 of 8" in cpu and "w1 green" in cpu
    assert "8.0 of 32 GB" in mem and "w3 green" in mem
    assert '"num">40 of 97 GB (42%)</span>' in disk and "w4 green" in disk  # binary, #552
    assert pages.resources({"status": {"load": {"load1": 1, "cpus": 0}}}) == ("?", "?", "?")
    ws = harvard(json.loads(GOLDEN.read_text()))  # the fleet's row and the VM's page (#552)
    assert disk in pages.workshop("harvard-2026", ws, [], NOW, user="Drew")
    assert disk in pages.vm("harvard-2026", ws, "alice", NOW, user="Drew")


def disk_of(**status) -> str:
    return pages.resources({"state": "running", "status": status})[2]


def test_the_disk_is_its_use_of_its_size_in_binary_gb():
    """#552: `152 of 194 GB (78%)`, in binary GB as `df -h` gives the sizes (rounded up), with
    `df`'s own percentage and its bar. A read without the sizes (one made before #552), or with
    sizes that aren't `df`'s, shows the percentage alone, as before. The fleet's 200 GiB root:
    203056560 KiB, 193.6 GiB."""
    disk = {"size_bytes": 203_056_560 * 1024, "used_bytes": 151 * 2**30 + 1,
            "available_bytes": 32 * 2**30}  # fmt: skip
    shown = disk_of(disk_percent=78, disk=disk)
    assert shown.endswith('<span class="num">152 of 194 GB (78%)</span>') and "w8 yellow" in shown
    small = {"size_bytes": 83 * 2**30 // 10, "used_bytes": 2**30 - 1, "available_bytes": 7 * 2**30}
    assert disk_of(disk_percent=12, disk=small).endswith('"num">1.0 of 8.3 GB (12%)</span>')
    alone = disk_of(disk_percent=78)
    assert alone.endswith('<span class="num">78%</span>') and "w8 yellow" in alone
    for odd in (None, "194 GB", [1, 2, 3], {}, {**disk, "size_bytes": 0},
                {**disk, "used_bytes": disk["size_bytes"] + 1}, {**disk, "available_bytes": -1},
                {**disk, "used_bytes": 1.5e11}, {**disk, "size_bytes": True}):  # fmt: skip
        assert disk_of(disk_percent=78, disk=odd) == alone, odd
    assert disk_of(disk=disk) == "?"  # no percentage: no bar, as before
    page = pages.vm("w", {"vms": [{"slug": "alice", "state": "running",
                                   "status": {"disk_percent": 78, "disk": disk}}]},
                    "alice", NOW, user="Olga")  # fmt: skip
    assert "<td>Disk</td><td>" in page and "152 of 194 GB (78%)" in page


def test_the_fleet_totals(snapshot):
    ws = harvard(snapshot)
    ws["vms"][1]["status"] = {"codex_login": "ok", "claude_login": "ok", "zab_version": "0.2.5",
                              "idle_stop": {"enabled": False}}  # fmt: skip
    found = dict(pages.totals(ws["vms"]))
    assert found["VMs"] == "1 no VM, 2 running, 1 stopped"
    assert found["Spares"] == "1 running"  # #715: apart, as the cost line counts them
    assert found["Signed in"] == "1 Codex only, 1 both, 2 unknown"
    assert found["zab versions"] == "1 0.2.5, 1 0.2.6"
    assert found["Doctor failures"] == "1"  # alice; carol has no VM, whatever her last read
    assert found["Idle stop on"] == "1" and found["Waker opted in"] == "1"


def test_a_vms_page_and_its_commands(snapshot):
    ws = harvard(snapshot)
    html = pages.vm("harvard-2026", ws, "alice", NOW, user="Olga")
    assert "<code>!status alice</code>" in html and "<code>!stop alice</code>" in html
    assert '<a href="https://zulip.example.com/#narrow/channel/42">' in html
    assert "i-a · m7a.2xlarge" in html and "Termination protection</td><td>on" in html
    assert "busy: 1 session" in html and "7 min ago by !status" in html
    bob = pages.vm("harvard-2026", ws, "bob", NOW, user="Olga")
    assert "<code>!start bob</code>" in bob and "!stop bob" not in bob
    assert "<code>!launch carol</code>" in pages.vm("harvard-2026", ws, "carol", NOW, user="O")
    assert pages.vm("harvard-2026", ws, "nobody", NOW, user="Olga") is None
    zed = pages.vm("harvard-2026", ws, "zed", NOW, user="Olga")  # unlisted (Codex on #495)
    assert "it is no row's VM and no spare" in zed and "may still name a row" in zed  # #1627
    assert "<code>!" not in zed and "No command can name this VM" in zed
    spare = pages.vm("harvard-2026", ws, "zab-spare-1", NOW, user="Olga")
    assert "<code>!start zab-spare-1</code>" in spare and "!status zab-spare-1" not in spare
    del ws["site"]
    assert "the workshop's organizers channel" in pages.vm("harvard-2026", ws, "alice", NOW,
                                                           user="Olga")  # fmt: skip


def test_the_sentinel_of_each_vm(snapshot):
    """#588: status.py's `sentinel`, in the fleet's table and on the VM's page; a value it
    doesn't write (the VM's own text, or none from a read before #588) is `?`."""
    ws = harvard(snapshot)
    status = ws["vms"][0]["status"]
    assert status["sentinel"] == "ok"
    row = re.search(r"<tr><td>Sentinel</td><td>([^<]*)</td></tr>",
                    pages.vm("harvard-2026", ws, "alice", NOW, user="O"))  # fmt: skip
    assert row and row[1] == "ok"
    assert re.search(  # its heading a link since #1515
        r">Doctor</a></th><th><a [^>]*>Sentinel</a></th><th><a [^>]*>Last activity</a></th>",
        pages.workshop("harvard-2026", ws, records(), NOW, user="O"),
    )
    down = " (DM !restart is unavailable, and the bridge answers DM !vm itself)"
    for value, shown in (
        ("stale, no mark", "stale, no mark" + down),
        ("down", "down" + down),
        ("unknown", "unknown"),  # the read couldn't ask systemd: nothing known to be down
        ("warn", "warn"),
        ("unknown, stale", "unknown, stale" + down),
        (EVIL, "?"),
        ("ok, down", "?"),
        (None, "?"),
    ):
        status["sentinel"] = value
        html = pages.vm("harvard-2026", ws, "alice", NOW, user="O")
        assert f"<tr><td>Sentinel</td><td>{shown}</td></tr>" in html, value
    del status["sentinel"]
    assert pages.sentinel(status) == "?"


@pytest.mark.parametrize("tail", ["", "x"])
def test_a_long_sentinel_value_costs_bounded_memory(tail):
    """#833: the VM's text is matched against the states; their greedy repeat kept a frame of
    `re` per state, 25 MB on a megabyte. It is possessive now."""
    value = "down" + ", down" * 170_000 + tail
    tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        shown = pages.sentinel({"sentinel": value})
        peak = tracemalloc.get_traced_memory()[1] - base
    finally:
        tracemalloc.stop()
    assert shown == (value if not tail else "?")
    assert peak < 16_000_000, f"{peak / 1e6:.0f} MB"


def test_the_admin_side_knows_every_state_the_sentinel_has():
    """#588's review: the console's copy of the sentinel's states (`zab.admin.pages` doesn't
    import `zab.tools.sentinel`) is the sentinel's, and status.py's `warn`; each, and a join of
    two, shows as it is, and those in which no sentinel answers say so."""
    from zab.commands import doctor
    from zab.tools import sentinel

    assert pages.SENTINEL_STATES == (*sentinel.UNHEALTHY, "warn")
    assert pages.SENTINEL_DOWN_STATES == sentinel.DOWN
    for state in pages.SENTINEL_STATES:
        for value in (state, f"{state}, stale", f"down, {state}"):
            assert pages.sentinel({"sentinel": value}) == value
    assert [s for s in pages.SENTINEL_STATES if pages.sentinel_down(s)] == list(sentinel.DOWN)
    assert pages.SENTINEL_DOWN == doctor.SENTINEL_DOWN  # the doctor's words


def test_the_index_and_the_actions(snapshot):
    html = pages.index(snapshot, ["harvard-2026"], NOW, user="Olga")
    assert '<a href="/w/harvard-2026/">harvard-2026</a>' in html and "zab-test" not in html
    assert "<td>2 of 3 · spares 1 of 1</td>" in html  # running, of the VMs (carol has none)
    every = records(60) + records(5, workshop="zab-test")
    shown = pages.actions("harvard-2026", every, NOW, user="Olga")
    plans = re.findall(r"<td>(P-\d+)</td>", shown)
    assert plans == [f"P-{n}" for n in range(60, 10, -1)]  # the last 50, newest first
    page = pages.workshop("harvard-2026", harvard(snapshot), every, NOW, user="Olga")
    assert re.findall(r"<td>(P-\d+)</td>", page)[:11] == ["P-7"] + [
        f"P-{n}" for n in range(60, 50, -1)
    ]  # the open plan, then the last 10 actions


def test_cost_is_shown_as_estimates(snapshot):
    ws = harvard(snapshot)
    html = pages.workshop("harvard-2026", ws, [], NOW, user="Drew")
    said = "$5 this month, $33 projected (estimates) · 2 of 3 running · spares: 1 of 1 running"
    assert said in html  # the spares apart (#715), as !status's cost line has them
    ws["cost"]["unpriced"] = ["x9.huge"]
    shown = pages.workshop("harvard-2026", ws, [], NOW, user="Drew")
    assert "the dollars leave out every VM that ran as, or is now, x9.huge (no price)" in shown
    # #499: a region without prices, as the collector writes it: no dollars, the region named
    ws["cost"] |= {"month": None, "projected": None, "unpriced": [], "unpriced_region": "eu-west-1"}
    shown = pages.workshop("harvard-2026", ws, [], NOW, user="Drew")
    assert "? this month, ? projected (estimates) · 2 of 3 running · spares: 1 of 1" in shown
    assert "running hours today · no prices for eu-west-1</p>" in shown


def test_ages():
    assert pages.age(NOW - 30, NOW) == "just now"
    assert pages.age("2027-01-15T07:55:00Z", NOW) == "7 min ago"
    assert pages.age(NOW - 5 * 3600, NOW) == "5 h ago"
    assert pages.age(NOW - 3 * 86400, NOW) == "3 days ago"
    assert pages.age(None, NOW) == pages.age("nonsense", NOW) == "?"


def test_the_furthest_time_is_written_and_the_next_is_unknown():
    assert pages.LATEST == collector.LARGEST
    assert pages._utc(2**53) == "285428751-11-12 07:36 UTC"
    assert pages._utc(-(2**53)).endswith("-02-20 16:23 UTC")  # a year before 0, as libc pads it
    for value in (2**53 + 2, float(2**53 + 2), -(2**53) - 2):
        assert pages._utc(value) == pages.age(value, NOW) == "?", value


@pytest.mark.parametrize("literal", UNKNOWN, ids=lambda literal: literal[:17])
def test_a_time_that_is_no_finite_number_is_unknown_on_every_page(snapshot, literal):
    """#1525: a damaged snapshot's `NaN` or `±Infinity`, which `json.loads` reads, is no time on
    any page, as a missing one is (`pages._epoch`): `?`, the warnings of a snapshot and an EC2
    read not known, a read taken as of the VM's boot. At fd9bd02c some showed as `just now`,
    `_utc` raised on each and `age` on `-Infinity`, and a `NaN` boot hid an unreachable read.
    #1582: nor is an int too large for a float (`_number` raised) or a time past `time_t`
    (`_utc` raised)."""
    t = json.loads(literal)
    ws = harvard(snapshot)
    snapshot["at"] = ws["ec2"]["at"] = ws["plans"][0]["expires_at"] = t
    for row in ws["vms"]:
        row["launched_at"] = t
        if row["status"]:
            row["status"] |= {"at": t, "last_activity": t}
    ws["vms"][0]["waker"]["last_wake"] = t  # alice's, opted in
    assert all(isinstance(page, str) for page in every_page(snapshot))
    index = pages.index(snapshot, ["harvard-2026"], NOW, user="D")
    assert "The snapshot&#x27;s time is unknown: the collector may be down." in index
    page = pages.workshop("harvard-2026", ws, [r | {"ts": t} for r in records()], NOW, user="D")
    assert "EC2 hasn&#x27;t been read yet" in page and "just now" not in page
    assert page.count("<tr><td>?</td><td>apply_end</td>") == 3  # the records' times
    assert "<td>running</td>" in page and "on, woke ?" in page  # no uptime, no wake known
    alice = pages.vm("harvard-2026", ws, "alice", NOW, user="D")
    assert "<tr><td>Last activity</td><td>? (?)</td></tr>" in alice
    ws["vms"][0]["status"]["bridge"] = "unreachable"
    assert pages.rank(ws["vms"][0])[0] == 0  # its boot unknown: the read counts


def test_every_class_the_pages_use_is_in_the_stylesheet(snapshot):
    css = CSS.read_text()
    used = set()
    for html in every_page(copy.deepcopy(snapshot)):
        for value in re.findall(r'class="([^"]*)"', html):
            used.update(value.split())
    used.update(f"w{n}" for n in range(11))
    missing = sorted(c for c in used if not re.search(rf"\.{c}\b", css))
    assert missing == []


@pytest.mark.parametrize("tag", ["Jane Doe", "../actions", "Zed", "a" * 70])
def test_a_slug_no_route_takes_is_shown_unlinked(snapshot, tag):
    """The review of #495: an unlisted VM's slug is its raw EC2 tag; a link to it would 404, or
    name another page."""
    ws = harvard(snapshot)
    ws["vms"][3]["slug"] = tag  # zed, unlisted
    html = pages.workshop("harvard-2026", ws, [], NOW, user="Drew")
    escaped = pages._e(tag)
    assert f"/vm/{escaped}" not in html and f'<span class="">{escaped}</span>' in html
    assert "no command can name it" in html
    assert '<a class="" href="/w/harvard-2026/vm/zab-spare-1">' in html  # a spare, linked


@pytest.mark.parametrize("last", [False, True], ids=["unlisted first", "unlisted last"])
@pytest.mark.parametrize("gone", [False, True], ids=["with a VM", "no VM"])
def test_a_vms_page_is_the_rows_own_not_an_unlisted_ones(snapshot, last, gone):
    """#1408, item 3: an old VM still tagged `alice` is unlisted, in either listing order: her
    page shows her row's VM, or `no VM`, and the old one's line links to no page. An unlisted VM
    whose slug nothing else has keeps its page."""
    ws = harvard(snapshot)
    alice = ws["vms"].pop(0)
    if gone:
        alice = {"slug": "alice", "kind": "participant", "state": "no VM", "status": None}
    old = {"slug": "alice", "kind": "unlisted", "instance": "i-old", "state": "stopped"}
    ws["vms"] += [alice, old] if last else [old, alice]
    html = pages.vm("harvard-2026", ws, "alice", NOW, user="Drew")
    assert "i-old" not in html and "No command can name this VM" not in html
    assert ("!launch alice" in html) if gone else (alice["instance"] in html)
    table = pages.workshop("harvard-2026", ws, [], NOW, user="Drew")
    assert table.count('href="/w/harvard-2026/vm/alice"') == 1
    assert '<span class="">alice</span> <span class="kind">unlisted</span>' in table
    assert 'href="/w/harvard-2026/vm/zed"' in table
    assert "No command can name this VM" in pages.vm("harvard-2026", ws, "zed", NOW, user="Drew")


@pytest.mark.parametrize("sort", [None, ("state", False), ("state", True)])
def test_of_two_vms_with_one_slug_the_link_is_to_the_one_its_page_shows(snapshot, sort):
    """Codex round 2 on #1654: two VMs that carry alice's tag, neither at her row's address: the
    first in the snapshot is her page's, and the one the table links, whatever the table's
    order: the other, unreachable, ranks above it."""
    ws = harvard(snapshot)
    alice = ws["vms"][0]
    first = {"slug": "alice", "kind": "participant", "instance": "i-1st", "state": "stopped"}
    alice["status"] |= {"bridge": "unreachable", "at": NOW}
    ws["vms"].insert(0, first)
    assert pages.rank(alice) < pages.rank(first)
    assert "i-1st" in pages.vm("harvard-2026", ws, "alice", NOW, user="Drew")
    by = sort and (pages.SORTS[sort[0]], sort[1])
    table = pages.workshop("harvard-2026", ws, [], NOW, user="Drew", sort=by)
    (line,) = [r for r in table.split("<tr>") if 'href="/w/harvard-2026/vm/alice"' in r]
    assert "stopped" in line and "unreachable" not in line


def test_a_read_before_the_boot_ranks_nothing(snapshot):
    """The review of #495: a read that found the VM unreachable, or strained, before its
    current boot doesn't rank it as unreachable or strained, or count it so in the totals;
    what a boot keeps (doctor failures, sign-ins, version) still counts (round 2)."""
    ws = harvard(snapshot)
    alice = ws["vms"][0]  # running since 07:00
    alice["status"] |= {"bridge": "unreachable", "strained": ["mem"], "doctor_failures": [],
                        "at": 1_800_000_000.0 - 3 * 86400}  # fmt: skip
    assert pages.rank(alice)[0] == 3
    found = dict(pages.totals(ws["vms"]))
    assert found["Unreachable"] == "0" and found["Under strain"] == "0"
    assert "before its last start: its reachability and strain" in pages.vm(
        "harvard-2026", ws, "alice", NOW, user="D"
    )
    alice["status"]["doctor_failures"] = ["claude: not signed in"]  # a boot keeps it
    assert pages.rank(alice)[0] == 1 and dict(pages.totals(ws["vms"]))["Doctor failures"] == "1"
    alice["status"]["doctor_failures"] = []
    alice["status"]["at"] = 1_800_000_000.0 - 60  # since the boot: it counts
    assert pages.rank(alice)[0] == 0
    alice["status"]["tried"] = {"at": 1_800_000_000.0 - 3 * 86400, "bridge": "unreachable"}
    alice["status"]["bridge"] = "active"
    assert pages.rank(alice)[0] == 2  # an old try counts no more than an old read


MALFORMED = [
    {"vms": "x"}, {"vms": [1, "x", None]}, {"cost": "x"}, {"ec2": "x"}, {"plans": "x"},
    {"plans": [{"targets": "abc"}]}, {"site": 3, "channels": "x"},
    {"vms": [{"slug": "alice", "state": "running", "status": [1], "waker": "x", "cost": "x"}]},
    {"vms": [{"slug": "alice", "state": "running", "status": {"tried": "x", "idle_stop": 3,
              "load": "x", "memory": [], "doctor_failures": "x"}}]},
    {"vms": [{"state": "running"}]}, "not a section", None,
]  # fmt: skip


@pytest.mark.parametrize("section", MALFORMED)
def test_a_malformed_section_degrades(section):
    """The review of #495: whatever the snapshot holds, the pages render."""
    records = [1, "x", {"workshop": "harvard-2026", "people": "x", "slugs": "abc", "seq": 1}]
    for html in (
        pages.workshop("harvard-2026", section, records, NOW, user="Drew"),
        pages.actions("harvard-2026", records, NOW, user="Drew"),
        pages.index({"workshops": {"harvard-2026": section}}, ["harvard-2026"], NOW, user="D"),
        pages.vm("harvard-2026", section, "alice", NOW, user="Drew") or "",
    ):
        assert isinstance(html, str)


def every_field(value, put):
    """Calls `put(container, key)` for every field of a JSON value, nested ones included."""
    for key, item in list(value.items() if isinstance(value, dict) else enumerate(value)):
        put(value, key)
        if isinstance(item, dict | list):
            every_field(item, put)


def test_no_number_in_any_field_fails_a_page(snapshot):
    """#1582, the review of #1580's fuzz made exhaustive over the golden snapshot and a record:
    each field alone, set to an int too large for a float, to a time past `time_t` (both of
    `time.gmtime`'s errors), or to a list, renders on every page and sorts by every column. At
    fbbbc438 each raised (a list, on the VM's page, as `protected` or a sign-in)."""
    values = [json.loads(literal) for literal in ("1e17", "1e20", UNKNOWN[-1], "[]")]
    ws = harvard(snapshot)
    record = records(1)
    snapshot["workshops"] = {"harvard-2026": ws}

    def render(container, key):
        kept = container[key]
        for value in values:
            container[key] = value
            pages.index(snapshot, ["harvard-2026"], NOW, user="D")
            found = snapshot["workshops"]
            found = found.get("harvard-2026") if isinstance(found, dict) else None
            pages.workshop("harvard-2026", found, record, NOW, user="D")
            pages.actions("harvard-2026", record, NOW, user="D")
            rows = found.get("vms") if isinstance(found, dict) else None
            rows = [vm for vm in rows if isinstance(vm, dict)] if isinstance(rows, list) else []
            for column in pages.COLUMNS:
                pages.ordered(rows, (column, True))
            pages.vm("harvard-2026", found, "alice", NOW, user="D")
        container[key] = kept

    every_field(snapshot, render)
    every_field(record, render)


@pytest.mark.parametrize("site", ["javascript:alert(1)//", "http://zulip.example.com",
                                  "https://zulip.example.com/x", "https://a b"])  # fmt: skip
def test_only_an_https_site_is_linked(snapshot, site):
    """The review of #495: the collector writes only https sites; the page checks again."""
    ws = harvard(snapshot) | {"site": site}
    html = pages.vm("harvard-2026", ws, "alice", NOW, user="Drew")
    assert "#narrow/channel" not in html and "javascript:" not in html.lower()
    assert "the workshop's organizers channel" in html


def test_an_old_ec2_read_is_a_warning(snapshot):
    """The review of #495: the collector reads EC2 every minute; an old read, or none, is said
    at the top of the page, and a missing or old snapshot on the index."""
    ws = harvard(snapshot)
    fresh = pages.workshop("harvard-2026", ws, [], NOW, user="Drew")
    assert 'class="warn"' not in fresh
    later = NOW + pages.STALE + 60
    old = pages.workshop("harvard-2026", ws, [], later, user="Drew")
    assert '<p class="warn">EC2 was last read 8 min ago: the states below may be' in old
    ws["ec2"] = {"at": None, "error": "UnauthorizedOperation"}
    never = pages.workshop("harvard-2026", ws, [], NOW, user="Drew")
    assert "EC2 hasn&#x27;t been read yet (the last read failed: UnauthorizedOperation)" in never
    assert 'class="warn"' not in pages.index(snapshot, ["harvard-2026"], NOW, user="D")
    assert "There is no snapshot yet" in pages.index({}, ["harvard-2026"], NOW, user="D")
    assert "The snapshot is from" in pages.index(snapshot, ["harvard-2026"], later, user="D")


# ------------------------------------------------------------ #1108: the tokens of a VM's turns


@pytest.mark.parametrize("n, said", [(0, "0"), (999, "999"), (1000, "1k"), (12_345, "12.3k"),
                                     (999_949, "999.9k"), (999_950, "1M"), (3_440_000, "3.4M"),
                                     (999_999_999, "1B"), (10**12, "1000B")])  # fmt: skip
def test_a_count_is_short(n, said):
    assert pages.short_count(n) == said


def counts(turns=1, used=0, made=0, read=None, write=None):
    return {"turns": turns, "input_tokens": used, "cache_read_tokens": read,
            "cache_write_tokens": write, "output_tokens": made}  # fmt: skip


@pytest.mark.parametrize("found, cell, lines", [
    (None, "?", []),  # a zab before 0.2.27, or a read of more than an hour ago
    ({"claude": counts(0), "codex": counts(0)}, "0",
     ["Claude: no turn counted", "Codex: no turn counted"]),
    ({"claude": counts(1, 90, 9), "codex": counts(0)}, "Claude 99",
     ["Claude: 1 turn, input 90, output 9", "Codex: no turn counted"]),
    ({"claude": counts(2, None, 9), "codex": counts(3, 1000, 500, 900)}, "Claude ?, Codex 1.5k",
     ["Claude: 2 turns, input ?, output 9",
      "Codex: 3 turns, input 1k (cache read 900), output 500"]),
    ({"claude": None, "codex": EVIL}, "?",
     [f"{name}: ? turns, input ?, output ?" for name in ("Claude", "Codex")]),
    ({"claude": dict.fromkeys(counts(), EVIL), "codex": counts(1, 10**12 + 1, -1, 1.5, True)}, "?",
     ["Claude: ? turns, input ?, output ?", "Codex: 1 turn, input ?, output ?"]),
    ({"claude": counts(None, 10, 10), "codex": counts(0)}, "?",
     ["Claude: ? turns, input 10, output 10", "Codex: no turn counted"]),
    ([EVIL], "?", []),
])  # fmt: skip
def test_the_tokens_a_vm_reports(snapshot, found, cell, lines):
    """#1108: what a read reports, whatever it is: numbers and the page's own words alone, the
    other rows as they were, and the sort's value there exactly where the cell has one."""
    ws = harvard(snapshot)
    before = pages.workshop("harvard-2026", ws, [], NOW, user="D")
    alice = ws["vms"][0]
    alice["status"]["tokens_last_hour"] = found
    assert pages.tokens_cell(alice["status"]) == cell
    assert pages.token_lines(alice["status"]) == lines
    assert (pages.SORTS["tokens"].key(alice) is None) == (cell == "?")
    page = pages.vm("harvard-2026", ws, "alice", NOW, user="D")
    assert f"<td>Tokens {pages.TOKENS_ARE}</td><td>{'<br>'.join(lines) or '?'}</td>" in page
    table = pages.workshop("harvard-2026", ws, [], NOW, user="D")
    assert "<img" not in page + table and f"<td>{cell}</td>" in table

    def others(text):
        return [row for row in re.findall(r"<tr>.*?</tr>", text) if "/vm/alice" not in row]

    assert others(table) == others(before) and len(others(table)) > 3
    alice["status"]["at"] = None  # read at no known time: of no known hour
    assert pages.tokens_cell(pages.current(alice, NOW)["status"]) == "?"

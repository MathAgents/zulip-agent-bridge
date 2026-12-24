"""A22's helpers, offline (#627): the plan's added row, the set-aside script's refusals, and the
rig's channel for it; the rows a list plan names, and the second row's script (#1433), which
`tests/workshop/test_roster_sync.py` also runs against the real `roster_sync.py`; and which of
its two paths A22 takes, by e2e's roster, and the row `!roster add` adds (#1534), which that
file pins to the script's own lines too."""

from __future__ import annotations

import subprocess
import sys

import pytest

from e2e.admin.harness import rig as rigs
from e2e.admin.test_scenarios_5_roster_sync import (
    APPEND,
    EXTRA,
    RENAMED,
    SET_ASIDE,
    added,
    added_by,
    edited,
    left_out_line,
    vm_elsewhere,
)
from e2e.admin.test_scenarios_8_the_kept_fleet import EXCLUDE
from zab.admin.grammar import Roster

PLAN = """**P-12** · zab-admin-e2e2 · `!roster sync` · requested by …
roster sync from #zab-dev-participants-2 (channel 36): 2 subscribers; "zab-tester" (user 11), …
roster sync: 1 added, 0 renamed, 0 removed, 0 left the channel, 0 excluded, 0 unchanged, …
+ zab-tester2  (Zulip user 12)  "zab-tester2"  "user12@zulip.example"
"""


#: A plan of `!roster remove` of two rows (#1428), its dry run as the bot shows it (#1433)
LIST_PLAN = """**P-14** · zab-admin-e2e2 · `!roster remove zab-tester2 zab-test-sync2` · requested …
**Dry run**, every step:
```text
── admin/roster_sync.py
roster remove: zab-tester2 ("zab-tester2"): excluded: !roster sync won't add it again, …
roster remove: zab-test-sync2 ("A22 second row"): excluded: !roster sync won't add it again, …
dry run: nothing written
── admin/roster_sync.py exited 0
```
"""


def test_the_rows_of_a_list_plan_are_read_in_its_order():
    assert edited(LIST_PLAN, "remove") == ["zab-tester2", "zab-test-sync2"]
    assert edited(LIST_PLAN, "restore") == []
    assert edited(LIST_PLAN.replace("roster remove: ", "roster restore: "), "restore") == [
        "zab-tester2", "zab-test-sync2",
    ]  # fmt: skip


def test_the_second_row_is_one_no_command_selects_by_mistake():
    """#1433: A22's `EXTRA` is a slug the grammar takes, never provisioned (as `RENAMED`), and
    `APPEND` writes e2e2's roster alone, that row alone."""
    assert EXTRA != RENAMED and Roster((EXTRA, RENAMED)).slugs == (EXTRA, RENAMED)
    assert APPEND.count("/var/lib/zab-admin/ws/zab-admin-e2e2/roster.csv") == 1
    assert 'if slug != "zab-test-sync2":\n    sys.exit(2)' in APPEND
    assert "example.invalid" in APPEND and "zulip_user_id" not in APPEND


@pytest.mark.parametrize(
    ("script", "ws", "args"),
    [(APPEND, "zab-admin-e2e2", (EXTRA,)), (EXCLUDE, "zab-admin-e2e", ("zab-test-b", "yes"))],
    ids=["A22-APPEND", "A37-EXCLUDE"],
)
def test_a_write_that_fails_leaves_the_roster_and_no_temporary_file(tmp_path, script, ws, args):
    """#1433 item 7: A22's `APPEND` and A37's `EXCLUDE` remove their temporary file when the
    write fails, here on a row with more cells than the header, which `DictWriter` refuses."""
    roster = tmp_path / "roster.csv"
    text = "slug,name,email\nzab-test-b,B,b@example.com,one cell too many\n"
    roster.write_text(text)
    literal = f'"/var/lib/zab-admin/ws/{ws}/roster.csv"'
    assert script.count(literal) == 1
    argv = [sys.executable, "-I", "-c", script.replace(literal, repr(str(roster))), *args]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60)  # noqa: S603
    assert done.returncode == 1 and "fields not in fieldnames" in done.stderr, done.stderr
    assert [p.name for p in tmp_path.iterdir()] == ["roster.csv"]
    assert roster.read_text() == text


def test_the_added_row_is_read_from_the_plan():
    assert added(PLAN, 12) == "zab-tester2"
    with pytest.raises(AssertionError, match="adds no row for user 11"):
        added(PLAN, 11)


@pytest.mark.parametrize("word", ["", "x", "away; rm -rf /", "../back"])
def test_the_set_aside_script_takes_away_or_back_alone(word):
    argv = ["/usr/bin/bash", "-c", SET_ASIDE, "bash", word]  # a fixed script, as the server runs it
    done = subprocess.run(argv, capture_output=True, check=False)  # noqa: S603
    assert done.returncode == 2


def test_away_refuses_an_earlier_set_aside_rather_than_overwrite_it():
    """Review of #641 (6): a run cut short leaves `roster.csv.a22`, e2e2's own roster; the next
    `away` exits 3, never `mv -f` over it."""
    assert "mv -f" not in SET_ASIDE.split("back)")[0]
    assert 'if [ -e "$d/$f.a22" ]; then' in SET_ASIDE and "exit 3" in SET_ASIDE


def test_e2e2_alone_has_a_participants_channel():
    assert rigs.E2E2.participants == "zab-dev-participants-2" and not rigs.E2E.participants


# --------------------------------------------------- A22's two paths (#1534), offline

#: e2e's roster as A4 and A5 leave it: `zab-test-b` bound to zab-tester2 (12), with a VM
E2E_ROWS = [
    {"slug": "zab-test-a", "zulip_user_id": "11", "ip": "", "instance": "i-0123456789abcdef0"},
    {"slug": "zab-test-b", "zulip_user_id": "12", "ip": "", "instance": "i-0123456789abcdef1"},
]


@pytest.mark.parametrize(
    ("change", "path"),
    [
        ({}, "zab-test-b"),  # A4 and A5 before A22: the left-out path
        ({"instance": "", "ip": "198.51.100.2"}, "zab-test-b"),  # a VM at its address
        ({"instance": ""}, ""),  # torn down (A9), or never launched: the sync adds the row
        ({"excluded": "yes"}, ""),
        ({"zulip_user_id": ""}, ""),  # not bound yet (no A5)
    ],
)
def test_a22_takes_the_left_out_path_where_e2e_records_a_vm_for_tester2(change, path):
    rows = [E2E_ROWS[0], {**E2E_ROWS[1], **change}]
    assert vm_elsewhere(rows, 12) == path
    assert vm_elsewhere(rows, 13) == ""


#: The plan of `!roster add zab-test-b` on e2e2, as roster_sync.py's `--add` prints it
ADD_PLAN = """**P-13** · zab-admin-e2e2 · `!roster add zab-test-b` · requested by …
roster add: + zab-tester2  (Zulip user 12)  "zab-tester2"  "user12@zulip.example"; their VM in \
zab-admin-e2e (zab-test-b) stays theirs
next, for the new rows: !launch, then !provision zulip, …
"""


def test_the_added_row_is_read_from_the_add_plan():
    assert added_by(ADD_PLAN, 12, "zab-test-b") == "zab-tester2"
    for user, there in ((11, "zab-test-b"), (12, "zab-test-a")):
        with pytest.raises(AssertionError, match=f"adds no row for user {user}"):
            added_by(ADD_PLAN, user, there)
    assert left_out_line("zab-test-b", 12) == "o zab-test-b  (Zulip user 12)  "

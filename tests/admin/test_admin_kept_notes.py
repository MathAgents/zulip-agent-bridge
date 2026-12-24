"""A rollout plan's notes on the five settings it writes (#1147, criterion 2; `kept.notes`): every
value that would change on a row, old and new and why, or that none does; the rows with no record;
the values a rollout that didn't end done gave; and what a rollout from before #1147 put back."""

import dataclasses
from pathlib import Path

import pytest

from zab.admin import kept
from zab.admin.actions import Live, build, digests, plan_hash
from zab.admin.fleet import Ledger
from zab.admin.fleetwide import build_fleetwide

from .botkit import fake_wheel
from .test_admin_actions import FLEET, OTHER, command, layout
from .test_admin_fleetwide import every
from .test_admin_kept import DEFAULTS, OLD, WS, both, fleet_of

__all__ = ["layout"]  # the fixture, used by name

ROWS = ["alice", "bob", "carol"]
HEAD = "**Settings** (kept since 0.2.24, #1147): "
UNSURE = kept.UNSURE
ALL_DEFAULTS = (
    "Each row has the release's defaults: `steer=on`, `multi-party=on`, `raw-log=off`, "
    "`unmentioned=last`, `claude-effort=medium`."
)


def notes(ledger, given=None, rows=ROWS, defaults=DEFAULTS):
    state = ledger.workshop(WS)
    workshop = kept.named(state.rollout or ()) or {}
    got = kept.resolve(given or {}, rows, state.kept, workshop)
    return kept.notes(given or {}, got, state.kept, state.lost, defaults)


def test_a_fleet_on_the_defaults_reads_no_change():
    """The line the runbook compares: every row on record, none changing."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all"], ROWS)
    assert notes(ledger) == [f"{HEAD}no change on any row from the record. {ALL_DEFAULTS}"]


def test_a_named_value_kept_reads_no_change_and_names_it():
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "multi-party=off"], ROWS)
    both(ledger, "P-2", ["v0.2.23", "bob", "multi-party=off", "raw-log=meta"], ["bob"])
    assert notes(ledger) == [
        f"{HEAD}no change on any row from the record. Named: `multi-party=off` on every row; "
        "`raw-log=meta` on bob. Every other is the release's default: `steer=on`, `raw-log=off`, "
        "`unmentioned=last`, `claude-effort=medium`."
    ]


def test_each_change_says_old_new_and_why():
    """Named now, or the release's default changed since the row's last rollout (carol's, by a
    v0.2.22 server: `unmentioned` all and Claude's effort high)."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.22", "all"], ROWS, server=OLD)
    both(ledger, "P-2", ["v0.2.23", "alice", "bob"], ["alice", "bob"])
    got = notes(ledger, {"multi-party": "off"})
    assert got[0].startswith(
        f"{HEAD}from the record, 3 of 3 rows change, below. Named: `multi-party=off` on "
    )
    assert got[1] == (
        "**Changes:** `multi-party` on → off on every row (named now); `unmentioned` all → last "
        "on carol (the release's default changed); `claude-effort` high → medium on carol (the "
        "release's default changed)."
    )
    assert len(got) == 2


def test_a_row_with_no_record_is_named():
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "steer=off"], ["alice", "bob"])
    got = notes(ledger)
    assert got[0].startswith(
        f"{HEAD}from the record, 1 has no readable record, below. Named: `steer=off` on every row."
    )
    assert got[1] == (
        "**No readable rollout on record** for carol: each gets the values above, whatever its VM "
        "has now."
    )


def test_a_value_from_a_rollout_that_didnt_end_done_is_not_confirmed():
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all"], ROWS)
    rows = {row: {"raw-log": "meta"} for row in ROWS}
    both(ledger, "P-2", ["v0.2.24", "all", "raw-log=meta"], ROWS, exit=1, settings=rows)
    got = notes(ledger)
    assert got[0].startswith(
        f"{HEAD}from the record, 3 not confirmed, below."
    )  # never `no change` (round 2)
    assert got[1] == (
        f"{UNSURE}alice `raw-log=meta` (P-2); bob `raw-log=meta` (P-2); carol "
        "`raw-log=meta` (P-2). Its VM may have others."
    )


def test_what_an_old_rollout_put_back_is_shown_unless_named_now():
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "multi-party=off", "steer=off"], ROWS)
    both(ledger, "P-2", ["v0.2.23", "carol"], ["carol"])  # a rerun without the words
    got = notes(ledger)
    # counted in the head, so that it alone shows a stop (review of #1157)
    assert got[0].startswith(f"{HEAD}from the record, 1 set back before 0.2.24, below.")
    assert got[-1] == (
        "**Set back before 0.2.24:** `steer=off` on carol (recorded for this row by P-1; P-2 "
        "recorded the default); `multi-party=off` on carol (recorded for this row by P-1; P-2 "
        "recorded the default)"
        f"{kept.BACK}"
    )
    assert "`multi-party=off` on carol" not in notes(ledger, {"multi-party": "off"})[-1]


def test_the_plan_puts_them_first_with_the_releases_defaults(layout):
    """Through `build`: the settings' notes come first, with the defaults of the release rolled
    out (v0.2.2, which has no `bridge.unmentioned`: the bridge's own `all`)."""
    fake_wheel(Path(layout.wheels) / "zulip_agent_bridge-0.2.2-py3-none-any.whl", faithful=True)
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all"], ["alice", "bob", "carol", "dave"])
    action = build(command("!rollout v0.2.2 all"), fleet_of(ledger), layout=layout)
    assert action.notes[0] == (
        f"{HEAD}no change on any row from the record. {ALL_DEFAULTS}".replace(
            "unmentioned=last", "unmentioned=all"
        )
    ).replace("no change on any row from the record", "from the record, 3 of 3 rows change, below")
    assert action.notes[1].startswith("**Changes:** `unmentioned` last → all on every row")


def test_adopt_spare_says_what_the_spare_gets(layout):
    fake_wheel(Path(layout.wheels) / "zulip_agent_bridge-0.2.2-py3-none-any.whl", faithful=True)
    fleet = dataclasses.replace(FLEET, settings=("multi-party=off", "idle-stop=30"))
    action = build(command("!adopt-spare carol zab-spare-1", fleet), fleet, layout=layout)
    assert action.notes[0] == (
        f"{HEAD}the workshop's, the row's own from now on. Named: `multi-party=off`. Every other "
        "is the release's default: `steer=on`, `raw-log=off`, `unmentioned=all`, "
        "`claude-effort=medium`."
    )
    assert kept.spare_note({}, DEFAULTS) == (
        f"{HEAD}the workshop's, the row's own from now on. It gets the release's defaults: "
        "`steer=on`, `multi-party=on`, `raw-log=off`, `unmentioned=last`, `claude-effort=medium`."
    )


def test_an_unconfirmed_value_is_said_when_the_rollout_changes_it():
    """Codex round 1 on #1157: the old value is the unconfirmed one, changed or not."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "steer=on"], ROWS)
    both(ledger, "P-2", ["v0.2.24", "alice", "steer=off"], ["alice"], exit=1,
         settings={"alice": {"steer": "off"}})  # fmt: skip
    got = notes(ledger, {"steer": "on"})
    # a possible change, not a certain one (Codex round 3 on #1157): counted as not confirmed
    assert got[0].startswith(f"{HEAD}from the record, 1 not confirmed, below.")
    assert "`steer` off → on on alice (named now; its VM may have the new one already)" in got[1]
    assert got[2] == f"{UNSURE}alice `steer=off` (P-2). Its VM may have others."


def test_the_note_is_hashed_so_a_changed_record_makes_the_plan_stale(layout):
    """Codex round 1 on #1157: a plan that said `no change` must not apply once the record has
    changed under it, though its lists and dry run are the same."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "steer=on"], ["alice", "bob", "carol", "dave"])
    live = Live(dry_run="dry", tmpdir="/var/lib/zab-admin/tmp/P-1")

    def hashed():
        action = build(command("!rollout v0.2.2 alice steer=on"), fleet_of(ledger), layout=layout)
        return action, plan_hash(action, release="v1", digests=digests(action), live=live)

    first, before = hashed()
    assert first.noted and "`steer=on` on alice" in first.noted[0]
    both(ledger, "P-2", ["v0.2.24", "alice", "steer=off"], ["alice"],
         settings={"alice": {"steer": "off"}})  # fmt: skip
    again, after = hashed()
    assert again.steps == first.steps and after != before
    assert build(command("!status all"), fleet_of(ledger), layout=layout).noted == ()


def test_each_workshop_of_a_plan_of_every_workshop_has_its_own(layout):
    """Codex round 1 on #1157: never one line for two workshops' rows, whatever their words."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "alice", "steer=off"], ["alice"])
    harvard = dataclasses.replace(fleet_of(ledger), rows=FLEET.rows[:1])
    other = dataclasses.replace(
        OTHER,
        kept={"erin": harvard.kept["alice"]},
        ws_kept={},
        release_pattern=FLEET.release_pattern,
    )
    action = build_fleetwide(every("!rollout v0.2.2 every-workshop steer=on"), [harvard, other],
                             layout=layout, bot=900)  # fmt: skip
    assert not any(note.startswith(HEAD) for note in action.notes)
    said = " ".join(action.notes)
    for ws in ("harvard-2026", "zab-test"):
        assert f"**{ws}:** {HEAD}from the record, 1 of 1 rows change, below." in said, said
    assert action.noted and all(note in action.notes for note in action.noted)
    # first, as in a workshop's own plan, where a cut keeps them (Codex round 2 on #1157)
    assert action.notes[: len(action.noted)] == action.noted


def test_a_row_counts_as_shown_only_for_a_key_the_command_leaves_out(layout):
    """Codex round 2 on #1157: a `Lost` whose setting the command names isn't in the note, so
    its row isn't recorded as shown; the ledger clears that key all the same, as named."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "steer=off", "raw-log=meta"], ["alice", "bob"])
    both(ledger, "P-2", ["v0.2.23", "alice", "raw-log=meta"], ["alice"])  # steer set back
    both(ledger, "P-3", ["v0.2.23", "bob"], ["bob"])  # both set back
    action = build(command("!rollout v0.2.2 alice bob steer=on"), fleet_of(ledger), layout=layout)
    assert action.settings["lost"] == ["bob"]  # alice's only `Lost` is steer, named now
    assert "on bob" in action.noted[-1] and "on alice" not in action.noted[-1]


def test_a_vm_torn_down_leaves_its_rows_values_wanted_but_not_confirmed():
    """Codex round 3 on #1157: a `!teardown` or `!retire` removes the VM the values were
    written on: the row keeps them, as wanted, and the next plan says they aren't confirmed."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "raw-log=meta"], ROWS)
    both(ledger, "P-2", ["alice"], ["alice"], verb="teardown")
    got = notes(ledger)
    assert got[0].startswith(
        f"{HEAD}from the record, 1 not confirmed, below. Named: `raw-log=meta` on every row."
    )
    assert "alice `steer=on` (P-1)" in got[1] and "bob" not in got[1]
    ledger.observe({"event": "apply_end", "workshop": WS, "plan": "P-3", "verb": "retire",
                    "args": ["carol"], "targets": ["carol"], "exit": 0,
                    "rows": {"carol": {"cells": {"bots": "ok"}, "retired": True}}})  # fmt: skip
    assert not ledger.workshop(WS).kept["carol"]["raw-log"].sure


def test_a_default_is_listed_only_where_some_row_has_it():
    """Codex round 5 on #1157: alice `claude-effort=low`, bob `high`: no row has `medium`."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "alice", "claude-effort=low"], ["alice"])
    both(ledger, "P-2", ["v0.2.23", "bob", "claude-effort=high"], ["bob"])
    head = notes(ledger, rows=["alice", "bob"])[0]
    assert "`claude-effort=low` on alice; `claude-effort=high` on bob." in head
    assert "claude-effort=medium" not in head


@pytest.mark.parametrize("verb", ["teardown", "retire"])
def test_a_teardown_or_retire_unconfirms_from_its_start_whatever_its_end(verb):
    """Codex round 4 on #1157: a teardown can remove a VM and then fail, and a retire stop after
    its teardown at its bots: from its `apply_start` on, its rows' values aren't confirmed."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "raw-log=meta"], ROWS)
    both(ledger, "P-2", ["bob"], ["bob"], verb=verb, exit=1)
    assert not ledger.workshop(WS).kept["bob"]["raw-log"].sure
    assert ledger.workshop(WS).kept["alice"]["raw-log"].sure


def test_a_value_an_old_release_ignored_is_said_as_its_outcome():
    """Codex round 11 on #1157: P-2 named `raw-log=meta` too, but v0.1.0 ignored it: the line
    says what the record holds, back at the default after P-2, never that P-2 left it out."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "carol", "raw-log=meta"], ["carol"])
    both(ledger, "P-2", ["v0.1.0", "carol", "raw-log=meta"], ["carol"])
    assert notes(ledger)[-1] == (
        "**Set back before 0.2.24:** `raw-log=meta` on carol (recorded for this row by P-1; P-2 "
        f"recorded the default){kept.BACK}"
    )


def test_an_adoption_that_replayed_a_value_is_said_to_have_recorded_it():
    """#1166 (Codex on #1157): before 0.2.24, P-1 named `multi-party=off` for every row,
    P-2's adoption of a spare for bob replayed it, and P-3 rolled out bob without it: the
    entry says P-2 recorded the value for bob, never that P-2 named it."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "multi-party=off"], ROWS)
    both(ledger, "P-2", ["bob", "zab-spare-1"], ["bob", "zab-spare-1"], verb="adopt-spare")
    both(ledger, "P-3", ["v0.2.23", "bob"], ["bob"])
    assert notes(ledger)[-1] == (
        "**Set back before 0.2.24:** `multi-party=off` on bob (recorded for this row by P-2; P-3 "
        f"recorded the default){kept.BACK}"
    )
    ledger = Ledger()  # several rows: these
    both(ledger, "P-1", ["v0.2.23", "all", "multi-party=off"], ROWS)
    both(ledger, "P-2", ["v0.2.23", "bob", "carol"], ["bob", "carol"])
    assert notes(ledger)[-1] == (
        "**Set back before 0.2.24:** `multi-party=off` on bob, carol (recorded for these rows by "
        f"P-1; P-2 recorded the default){kept.BACK}"
    )


def test_the_entry_names_the_rollout_that_recorded_the_default():
    """Codex round 14 on #1157: P-2 recorded the default but was cut short, P-3 wrote it: the
    entry says which recorded it, never that P-2 put it on the VM."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "carol", "raw-log=meta"], ["carol"])
    both(ledger, "P-2", ["v0.2.23", "carol"], ["carol"], exit=1)
    both(ledger, "P-3", ["v0.2.23", "carol"], ["carol"])
    assert notes(ledger)[-1] == (
        "**Set back before 0.2.24:** `raw-log=meta` on carol (recorded for this row by P-1; P-2 "
        f"recorded the default){kept.BACK}"
    )

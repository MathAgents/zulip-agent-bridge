"""`!retire` (#559): one plan that ends named rows, each in turn, through the separate verbs'
scripts; a row stops at its first failure, the others go on; the ledger records each row's
uninstall and sync as the separate verbs would, and the rows retired, which `all` leaves out.

The grammar and the action against `test_admin_actions`' fleet; the apply through the bots of
`botkit` with the real `Runner` and fake scripts, as `test_admin_runner`'s; the ledger from
records alone."""

import dataclasses
import json
import re
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from zab.admin import actions, approvals, monthend, planning
from zab.admin import runner as runner_mod
from zab.admin.actions import (
    BACK,
    EXPORT_ROW_S,
    EXPORT_ROWS,
    REACH_VM,
    RETIRE,
    RETIRE_FLOOR_S,
    RETIRE_ROW_S,
    VERBS,
    ActionError,
    Layout,
    Live,
    Protection,
    Row,
    build,
    plan_hash,
)
from zab.admin.approvals import DESTRUCTIVE, requirement
from zab.admin.fleet import ApplyEnd, Ledger, RowEnd, retire_rows
from zab.admin.grammar import SPECS, Command, Rejected, parse
from zab.admin.planning import NOTE_CHARS, Planning
from zab.admin.plans import DONE, FAILED, PENDING, REFUSED, STALE, Requirement
from zab.admin.runner import Runner, limit, stopped_row

from .botkit import DREW, OLGA, OSCAR, ZULIP_ITALIC, make_site
from .test_admin_actions import CONFIG, FLEET, OUT, PY, TAG, R, command, context
from .test_admin_runner import approve, calls, fake, posts, records, request, settle, status

LATE = 10**6

# ------------------------------------------------------------------------- the grammar


@pytest.mark.parametrize(
    "message, why",
    [
        ("!retire all", "name the rows that end, never `all`"),
        ("!retire all unsynced", "name the rows that end, never `all`"),
        ("!retire", "no selection: name the rows that end"),
        ("!retire spares", "not an option of !retire"),
        ("!retire zab-spare-1", "no spares here"),
        ("!retire bob bob", "given twice"),
        ("!retire bob export export", "given twice"),
    ],
)
def test_the_grammar_takes_named_rows_only(message, why):
    parsed = parse(message, context(FLEET))
    assert isinstance(parsed, Rejected) and why in parsed.reason, parsed


def test_the_grammar_reads_the_keywords():
    parsed = parse("!retire dave bob unsynced export", context(FLEET))
    assert isinstance(parsed, Command) and parsed.verb == "retire"
    assert parsed.tokens() == ("bob", "dave", "export", "unsynced")


# -------------------------------------------------------------------------- the action


def make(message, fleet=FLEET, layout=None):
    return build(command(message, fleet), fleet, layout=layout or Layout())


def cells(action):
    return [(s.row, s.stage, s.tolerated, s.vm, s.gone) for s in action.steps if s.row]


def test_each_row_runs_the_separate_verbs_steps_alone():
    action = make("!retire bob dave")
    read, prelude, *rows = action.steps
    teardown = f"{PY}/aws/teardown.py {R} {TAG} --region us-west-2"  # --roster: #604
    teardown += f" --spares-file {OUT}/spares.json"  # #607
    assert read.plan_only and read.argv == read.dry_run
    assert " ".join(read.argv) == f"{teardown} --dry-run --only bob --only dave"
    assert action.dry_runs == (read.dry_run,) and action.applied == tuple(action.steps[1:])
    assert " ".join(prelude.argv).endswith("--start --only bob --only dave")  # no --wait
    assert prelude.tolerated and not prelude.row
    stages = ["start", "idle-stop", "waker", "uninstall", "final-sync", "protect", "teardown",
              "bots"]  # fmt: skip
    # without `unsynced`, nothing is tolerated: a failed protection stops its row too
    assert cells(action) == [
        (row, stage, False, stage not in ("waker", "teardown", "bots"), False)
        for row in ("bob", "dave") for stage in stages
    ]  # fmt: skip
    bob = {s.stage: " ".join(s.argv) for s in rows if s.row == "bob"}
    assert bob["start"].endswith("--start --wait --only bob")
    assert bob["idle-stop"].endswith("--idle-stop 0 --only bob")
    assert bob["waker"].endswith("--remove --only bob --apply")
    assert bob["uninstall"].endswith("--uninstall --only bob")
    assert bob["final-sync"].endswith(f"--out-dir {OUT} --strict --only bob")
    # --roster: never lifted for a VM a row outside the run names, its teardown refusing it (#1404)
    assert bob["protect"] == f"{PY}/aws/protect.py {TAG} --region us-west-2 --off {R} --only bob"
    assert bob["teardown"] == f"{teardown} --yes --strict --only bob"
    assert bob["bots"].endswith("--deactivate --only bob")
    # the sync alone gets the token: it looks up the row's repository first (#714)
    assert {s.stage: s.env for s in rows if s.row == "bob"} == {
        stage: ("GH_TOKEN",) if stage == "final-sync" else () for stage in stages
    }
    assert all(s.dry_run is None for s in rows)
    assert action.targets == ("bob", "dave") and action.hashed == RETIRE
    assert action.timeout == RETIRE_FLOOR_S  # 60 minutes at least (review of #564)
    assert f"{OUT}/bob/claude.zuliprc" in action.inputs  # the bots' identities, as !deactivate-bots
    assert action.status is not None and action.status[-4:] == ("--only", "bob", "--only", "dave")


def test_unsynced_tolerates_the_work_saving_steps_and_takes_a_row_never_launched():
    with pytest.raises(ActionError, match=r"^carol never launched, or torn down already \(no ip"):
        make("!retire bob carol")
    action = make("!retire bob carol unsynced")
    tolerated = {(row, stage) for row, stage, tol, _, _ in cells(action) if tol}
    gone = {(row, stage) for row, stage, _, vm, gone in cells(action) if gone}
    for row in ("bob", "carol"):
        assert {(row, s) for s in ("start", "idle-stop", "uninstall", "final-sync")} \
            == {(r, s) for r, s in tolerated if r == row}  # fmt: skip
        assert {(row, s) for s in ("start", "idle-stop", "uninstall", "final-sync", "protect")} \
            == {(r, s) for r, s in gone if r == row}  # fmt: skip
    assert "**`unsynced`** covers every row of this plan" in "\n".join(action.notes)
    assert "covers every row" not in "\n".join(make("!retire bob").notes)
    assert " ".join(action.steps[1].argv).endswith("--start --only bob")  # carol has no ip
    notes = "\n".join(action.notes)
    assert "- carol: no ip in the roster; no bots; no VM to sync: torn down unsynced" in notes
    assert "- bob: VM at 198.51.100.2; no bots; synced, then torn down (unsynced if" in notes


def test_export_adds_a_step_and_its_time_and_takes_a_few_rows():
    action = make("!retire bob export")
    export = [s for s in action.steps if s.stage == "export"]
    assert len(export) == 1 and " ".join(export[0].argv).endswith(
        f"--out-dir {OUT}/exports --only bob"
    )
    stages = [s.stage for s in action.steps if s.row]
    assert stages.index("final-sync") < stages.index("export") < stages.index("protect")
    # where each reaches the VM: the lookup's flags, as every script that connects (#917; the
    # review of #1322, N3)
    for stage in ("final-sync", "export"):
        (argv,) = [list(s.argv) for s in action.steps if s.stage == stage]
        assert {"--known-hosts", "--region", "--scope-tag"} <= set(argv), (stage, argv)
    assert action.timeout == RETIRE_FLOOR_S + EXPORT_ROW_S and EXPORT_ROWS == 3
    rows = replace(FLEET, rows=tuple(replace(r, ip=r.ip or "198.51.100.3") for r in FLEET.rows))
    with pytest.raises(ActionError, match="`export` takes at most 3 rows"):
        make("!retire alice bob carol dave export", rows)
    three = make("!retire alice bob carol export", rows).timeout
    assert three == 3 * RETIRE_ROW_S + 3 * EXPORT_ROW_S


def test_the_protection_wait_refuses_it_as_a_teardown():
    """#378: within 5 minutes of a protection change, as `!teardown` (the guard's own tests)."""
    at = 1_800_000_000.0
    recent = replace(FLEET, protection=Protection("P-41", "protect", at), read_at=at + 60)
    with pytest.raises(ActionError, match="no !teardown or !retire for 5 minutes"):
        make("!retire bob", recent)
    later = replace(recent, read_at=at + 302)
    assert make("!retire bob", later).steps


def test_the_class_and_the_phrase():
    assert approvals.DESTRUCTIVE_VERBS == {
        "teardown", "deactivate-bots", "retire", "month-end schedule"
    }  # fmt: skip
    for message, phrase in [
        ("!retire bob", ("retire", "1")),
        ("!retire bob dave", ("retire", "2")),
        ("!retire bob carol unsynced", ("retire", "2", "unsynced")),
        ("!retire dave export", ("retire", "1")),
    ]:
        needs = requirement(make(message), FLEET, CONFIG)
        assert needs == Requirement(DESTRUCTIVE, CONFIG.destructive_approvals, phrase), message


def test_the_hash_covers_each_rows_vms_and_the_teardowns_dry_run():
    action = make("!retire bob dave")
    dry = "terminate i-2 ws-bob (running, participant bob)\nrelease eipalloc-2 198.51.100.2"
    live = Live(vms={"bob": "i-2", "dave": "i-4"}, dry_run=dry, tmpdir="/var/lib/zab-admin/tmp/P-1")

    def digest(**kw):
        return plan_hash(action, release="v1", digests=dict.fromkeys(action.inputs, ""),
                         live=replace(live, **kw))  # fmt: skip

    same = digest()
    assert digest(dry_run=dry.replace("running", "stopped")) == same  # idle stop: no change
    assert digest(dry_run="\n".join(reversed(dry.split("\n")))) == same  # EC2's order
    assert digest(vms={"bob": "i-2"}) != same  # dave's VM gone
    assert digest(vms={"bob": "i-2", "dave": "i-9"}) != same
    assert digest(dry_run=dry.replace("terminate", "keep")) != same  # protected since


# ---------------------------------------------------------------------- the ledger


def end_record(rows, *, exit=1, plan="P-50", targets=("alice", "bob"), ts="2026-10-29T14:02:11Z"):
    ends = {row: RowEnd(tuple(cells.items()), retired) for row, (cells, retired) in rows.items()}
    end = ApplyEnd("harvard-2026", plan, "retire", targets, exit, targets, ends)
    return {"event": "apply_end", "ts": ts, **end.fields()}


ALICE_DONE = dict.fromkeys(("start", "idle-stop", "waker", "uninstall", "final-sync", "protect",
                            "teardown", "bots"), "ok")  # fmt: skip
BOB_STOPPED = {**ALICE_DONE, "final-sync": "failed: exit 1", "protect": "not run",
               "teardown": "not run", "bots": "not run"}  # fmt: skip


def test_the_ledger_records_each_rows_steps_whatever_the_plans_exit():
    ledger = Ledger()
    start = {"event": "apply_start", "workshop": "harvard-2026", "plan": "P-50", "verb": "retire",
             "args": ["alice", "bob"], "targets": ["alice", "bob"]}  # fmt: skip
    synced = end_record({}, exit=0, plan="P-40", targets=("alice", "bob"))
    synced |= {"verb": "final-sync", "rows": None}
    del synced["rows"]
    ledger.observe({**synced, "event": "apply_end"})
    ledger.observe(start)  # a !retire forgets the syncs, as every TOUCH verb does
    assert ledger.workshop("harvard-2026").synced == {}
    ledger.observe(end_record({"alice": (ALICE_DONE, True), "bob": (BOB_STOPPED, False)}))
    state = ledger.workshop("harvard-2026")
    when = "P-50 at 2026-10-29 14:02 UTC"
    assert state.down == {"alice": when, "bob": when}
    assert state.synced == {"alice": (when, when)}  # after its uninstall: it counts
    assert state.retired == {"alice": when}
    ending = state.ending()
    assert ending["alice"].counts and not ending["bob"].counts


@pytest.mark.parametrize(
    "rows",
    [
        "alice",
        {"alice": {"cells": {"uninstall": "ok"}}},  # no `retired`
        {"alice": {"cells": {"uninstall": "ok"}, "retired": "yes"}},
        {"alice": {"cells": {"uninstall": 0}, "retired": True}},
        {"alice": {"cells": ["uninstall"], "retired": True}},
        {"erin": {"cells": {"uninstall": "ok"}, "retired": True}},  # not a target
        {"alice": {"cells": {"uninstall": "ok"}, "retired": True, "seconds": "60"}},
    ],
)
def test_rows_that_dont_read_back_exactly_mark_nothing(rows):
    record = end_record({}) | {"rows": rows}
    assert retire_rows(record, ("alice", "bob")) is None
    ledger = Ledger()
    ledger.observe(record)
    state = ledger.workshop("harvard-2026")
    assert (state.down, state.synced, state.retired) == ({}, {}, {})


@pytest.mark.parametrize("verb", ["launch", "adopt-spare"])
def test_a_launch_of_a_retired_row_puts_it_back_in_service_from_its_start(verb):
    """Review of #565, N1: from its `apply_start`, whatever its outcome: a launch that failed
    may have left a VM, which `all` must reach. A record without its targets puts every row
    back (it fails closed); a launch of another row puts none back."""
    ledger = Ledger()
    ledger.observe(end_record({"alice": (ALICE_DONE, True), "bob": (ALICE_DONE, True)}))
    start = {"event": "apply_start", "workshop": "harvard-2026", "plan": "P-51", "verb": verb,
             "args": ["carol"], "targets": ["carol"]}  # fmt: skip
    ledger.observe(start)
    assert set(ledger.workshop("harvard-2026").retired) == {"alice", "bob"}
    ledger.observe({**start, "args": ["alice"], "targets": ["alice"]})  # it may fail after
    assert set(ledger.workshop("harvard-2026").retired) == {"bob"}
    ledger.observe({k: v for k, v in start.items() if k != "targets"})
    assert ledger.workshop("harvard-2026").retired == {}


@pytest.mark.parametrize(
    "message, refused",
    [
        ("!start bob", True), ("!stop bob", True), ("!rollout v0.2.2 bob", True),
        ("!idle-stop 0 bob", True), ("!uninstall bob", True), ("!final-sync bob", True),
        ("!export bob", True), ("!protect off bob", True), ("!provision repos bob", True),
        ("!waker on bob", True), ("!grow-disk bob 300GB", True), ("!trust-fix bob", True),
        ("!roster retag bob", True),
        ("!waker off bob", False), ("!status bob", False),
        ("!retire bob unsynced", False), ("!teardown bob unsynced", False),
        ("!deactivate-bots bob", False), ("!provision zulip bob", False),
    ],
)  # fmt: skip
def test_a_retired_row_named_is_refused_by_the_verbs_that_reach_its_vm(message, refused, wheels):
    """Review of #565, N3: its Elastic IP was released, and the address may be another VM's by
    now; only the verbs that bring it back, end it, read it or don't reach its VM name it."""
    retired = replace(FLEET, retired={"bob": "P-50 at 2026-10-29 14:02 UTC"})
    if not refused:
        assert make(message, retired, wheels).targets == ("bob",), message
        return
    why = r"^bob retired \(P-50 at 2026-10-29 14:02 UTC\): its VM is gone, .* To bring it back, "
    why += "a deployer, as zab-admin on the server, clears its host, ip and instance"
    with pytest.raises(ActionError, match=why):
        make(message, retired, wheels)


#: The verbs that may still name a retired row, each with why (#565): every other verb of
#: `actions.VERBS` reaches its VM, by its roster address or its tag, and is in `REACH_VM`.
NAME_A_RETIRED_ROW = {
    "launch": "brings it back, once a deployer cleared its host and ip (BACK)",
    "adopt-spare": "brings it back, likewise",
    "retire": "ends it again: its plan says `retired already`",
    "teardown": "finds VMs by their tag only, so a stray left with it goes too",
    "status": "a read",
    "deactivate-bots": "Zulip only",
    "provision zulip": "Zulip only",
    "roster import": "the roster only: it names no row",
    # #627: the roster only; the script refuses a row with a VM, bots or a sandbox
    "roster sync": "the roster only: it names no row, and keeps a row with anything provisioned",
    "roster add": "the roster only: it names no row of this roster, and adds one (#1534)",
    "roster remove": "the roster only: refused for a row with anything provisioned",
    "roster restore": "the roster only: its mark",
    "roster rename": "the roster only: refused for a row with anything provisioned",
    "new-workshop": "the server's: a new workshop has no row",
    "set-workshop": "the server's: a workshop's entry names no row (#1043)",
    "upgrade-server": "the server's: an upgrade of the server names no row (#569)",
    "upgrade-files": "the server's: the files host's update names no row (#993)",
    "set-server": "the server's: a key of admin.toml's own names no row (#1142)",
    # #570: a kept VM's end, and the schedule of the rows in service
    "keep-until": "the roster only: a date is refused by its own check, `none` clears it",
    "month-end schedule": "names no row: it takes the rows in service (`actions._targets`)",
    "waker": "`off` only: `on` looks each VM up by its address (`actions._reaches_vm`)",
}


def test_every_verb_is_classified_for_a_retired_row():
    """The review of #565: a verb added later (as `!grow-disk` was, after #565's review) fails
    here until it is classified: in `REACH_VM`, refused for a retired row named, or allowed
    above with its reason. The grammar's verbs without an action are reads and approvals,
    which plan nothing."""
    assert REACH_VM.isdisjoint(NAME_A_RETIRED_ROW), REACH_VM & NAME_A_RETIRED_ROW.keys()
    unclassified = set(VERBS) - REACH_VM - NAME_A_RETIRED_ROW.keys()
    assert not unclassified, f"classify for a retired row (#565): {sorted(unclassified)}"
    assert not (REACH_VM | NAME_A_RETIRED_ROW.keys()) - set(VERBS)  # no stale entry
    assert {SPECS[verb].kind for verb in set(SPECS) - set(VERBS)} <= {"read", "approval"}


@pytest.mark.parametrize("message", ["!launch bob", "!adopt-spare bob zab-spare-1"])
def test_a_retired_row_comes_back_only_once_its_host_and_ip_are_cleared(message, wheels):
    """Review round 2 of #565: a retired row keeps its `host` and `ip` in the roster, with which
    launch.py leaves it alone (exit 0, no VM) and adopt_spare.py refuses it; its `apply_start`
    would have put it back in `all` with a released address. Refused until a deployer clears
    both; then it comes back."""
    when = "P-50 at 2026-10-29 14:02 UTC"
    for row in (Row("bob", "198.51.100.2"), Row("bob", host="ws-bob")):
        rows = tuple(row if r.slug == "bob" else r for r in FLEET.rows)
        kept = replace(FLEET, rows=rows, retired={"bob": when})
        why = (
            r"^bob retired \(P-50 at 2026-10-29 14:02 UTC\), and its row keeps a host, ip or "
            r"instance, which launch.py leaves alone and adopt_spare.py refuses. To bring it "
            r"back, a deployer, as zab-admin on the server, clears its host, ip and instance in "
            r"roster.csv"
        )
        with pytest.raises(ActionError, match=why):
            make(message, kept, wheels)
    cleared = tuple(Row("bob") if r.slug == "bob" else r for r in FLEET.rows)
    back = make(message, replace(FLEET, rows=cleared, retired={"bob": when}), wheels)
    assert back.targets[0] == "bob"
    assert make("!launch all", replace(FLEET, retired={"bob": when}), wheels).targets == (
        "alice", "carol", "dave",
    )  # fmt: skip


def test_the_longest_refusals_of_retired_rows_fit_a_plans_note(wheels):
    """#567: `BACK` says who runs the roster command, and (#762) that the bots come back only
    when their owner, the provisioner, or an organization administrator reactivates them; the
    refusal of more rows than `_some` names, with the longest slugs and plan ID, still fits
    `NOTE_CHARS` whole, as `Planning._apply`'s STALE too."""
    slugs = [str(n) * 32 for n in range(1, 8)]  # grammar.SLUG_RE's longest
    rows = tuple(Row(s, f"198.51.100.{n}", host=f"ws-{s}") for n, s in enumerate(slugs, 1))
    when = "P-999999999 at 2026-10-29 14:02 UTC"
    fleet = replace(FLEET, rows=rows, retired=dict.fromkeys(slugs, when))
    for verb in ("!launch", "!stop"):  # `BACK`, then the verbs that reach a VM
        with pytest.raises(ActionError) as refused:
            make(f"{verb} {' '.join(slugs)}", fleet, wheels)
        note = f"it no longer builds: {refused.value}"
        assert "and 2 more retired" in note and note.endswith(BACK)
        assert len(note) <= NOTE_CHARS, len(note)
    assert "a deployer, as zab-admin on the server, clears its host, ip and instance" in BACK
    assert "reactivates its bots with the provisioner's key (only their owner or a Zulip " in BACK
    assert "administrator can; ADMIN §3.3); then !launch or !adopt-spare it" in BACK


def test_all_leaves_the_retired_rows_out_and_they_never_count_in_the_fleet():
    retired = replace(FLEET, retired={"bob": "P-50 at 2026-10-29 14:02 UTC"})
    assert make("!stop all", retired).targets == ("alice", "dave")  # carol has no VM (#1550)
    # power.py's `--all` would take bob, whose row keeps its ip: the rows are named instead,
    # those with an ip (carol has none, which `--all` skipped), then the spares (Codex on #565)
    for message, named in [
        ("!stop all", "--stop --only alice --only dave"),
        ("!start all spares", "--start --only alice --only dave --only zab-spare-1 "
                              "--only zab-spare-2"),
    ]:  # fmt: skip
        step = make(message, retired).steps[0]
        assert " ".join(step.argv).endswith(named) and "--all" not in step.argv, message
        assert step.dry_run == (*step.argv, "--dry-run")
    assert make("!stop all").steps[0].argv[-2:] == ("--stop", "--all")  # none retired: as before
    assert make("!uninstall all", retired).targets == ("alice", "dave")  # the rows with a VM
    assert make("!status bob", retired).targets == ("bob",)  # named: still served
    # the fleet is alice and dave now: both of them is above half, as `all` is
    needs = requirement(make("!stop alice dave", retired), retired, CONFIG)
    assert needs.phrase == ("stop", "2")
    assert requirement(make("!stop alice", retired), retired, CONFIG).phrase == ()
    gone = replace(FLEET, retired=dict.fromkeys(FLEET.slugs, "P-50 at …"))
    with pytest.raises(ActionError, match="`all` names no row with a VM"):  # #1550's words
        make("!stop all", gone)
    assert "retired already, P-50 at" in "\n".join(make("!retire bob unsynced", retired).notes)


def test_retires_plan_names_a_vm_by_its_instance_never_by_a_stale_address():
    """The review of #1311 (N2) and of #1327 (N4): the plan finds a row's VM by its instance,
    and its line says so, with the address it was last read at; a row named by its Elastic IP,
    launched before #917, at that address, as before."""
    iid = "i-0123456789abcdef0"
    rows = tuple(replace(r, instance=iid) if r.slug == "bob" else r for r in FLEET.rows)
    notes = "\n".join(make("!retire bob", replace(FLEET, rows=rows)).notes)
    assert f"- bob: VM {iid} (last at 198.51.100.2); no bots; synced, then torn down" in notes
    rows = tuple(replace(r, instance=iid, ip="") if r.slug == "bob" else r for r in FLEET.rows)
    notes = "\n".join(make("!retire bob", replace(FLEET, rows=rows)).notes)
    assert f"- bob: VM {iid}; no bots" in notes


def test_a_row_named_by_its_instance_alone_has_a_vm():
    """#917 (Codex round 3 on #1311): a row whose roster has an `instance` and no `ip` has a VM:
    `all` names it for the verbs that act on VMs (`!protect`, `!waker on`), and `!retire` syncs
    it rather than asking for `unsynced`."""
    rows = tuple(replace(r, ip="", instance="i-0123456789abcdef0") if r.slug == "bob" else r
                 for r in FLEET.rows)  # fmt: skip
    fleet = replace(FLEET, rows=rows)
    assert "bob" in make("!protect on all", fleet).targets
    assert "bob" in make("!retire bob", fleet).targets


@pytest.mark.parametrize(
    ("ip", "instance"), [("198.51.100.2", ""), ("", ""), ("", "i-0123456789abcdef0")]
)
def test_all_names_the_rows_only_while_a_retired_row_keeps_an_ip(ip, instance):
    """The combined admin run of Oct 23 (#606): bob retired, his `ip` cleared by his teardown
    and his `host` kept (#604). `!stop all` and `!start all` pass power.py's `--all`, which
    takes only the rows with an ip or an instance (tests/workshop/test_power.py), so it leaves
    bob out by itself. While he keeps an ip (his VM gone by hand and retired `unsynced`, or
    retired before #604), or an instance alone (#917; Codex on #1311), the rows are named
    instead (Codex on #565). Either way no plan reaches him."""
    rows = tuple(
        replace(r, ip=ip, host="ws-bob", instance=instance) if r.slug == "bob" else r
        for r in FLEET.rows
    )
    retired = replace(FLEET, rows=rows, retired={"bob": "P-50 at 2026-10-29 14:02 UTC"})
    for message, flag in (("!stop all", "--stop"), ("!start all", "--start")):
        action = make(message, retired)
        argv = " ".join(action.steps[0].argv)
        assert "bob" not in action.targets and "bob" not in argv.split(), (message, argv)
        named = ip or instance
        assert argv.endswith(f"{flag} --only alice --only dave" if named else f"{flag} --all")


def test_status_all_names_the_rows_it_leaves_out():
    retired = replace(FLEET, retired={"bob": "P-50 at 2026-10-29 14:02 UTC", "gone": "P-1"})
    line = planning.left_out(retired)
    assert line == "*Retired, so left out: bob (P-50 at 2026-10-29 14:02 UTC).*"
    many = replace(FLEET, retired={s: "P-50" for s in FLEET.slugs})
    assert planning.left_out(replace(FLEET)) == ""
    assert planning.left_out(many).count("(P-50)") == 4


def test_the_fleet_checks_its_retired_rows():
    with pytest.raises(ActionError, match="each retired row"):
        dataclasses.replace(FLEET, retired={"bob": 1})


# ------------------------------------------------------------------- through the bot


#: Fakes of the scripts a `!retire` runs, each one line per call; final_sync.py fails for a row
#: named in `fail-sync`, teardown.py --strict for a VM still protected (`protected`), and
#: teardown.py --roster and protect.py --off --roster for a row whose VM a row outside its
#: `--only` names (`claimed`: lines of `<slug> <other>`; `claimed-late`, the apply's runs alone;
#: `claimed-teardown`, the apply's teardown alone, a row written after its protection off), as
#: the real ones refuse it (#917, #1404), with their exits: teardown.py's `NOTHING_ENDED` when it
#: ended no VM, protect.py's `NAMED`.
FAKES = {
    "aws/teardown.py": """\
        only = [sys.argv[i + 1] for i, a in enumerate(sys.argv) if a == "--only"]
        named = [pathlib.Path({claimed!r})]
        named += [] if DRY else [pathlib.Path({claimed!r} + w) for w in ("-late", "-teardown")]
        for line in [x for p in named if p.exists() for x in p.read_text().splitlines()]:
            slug, other = line.split()
            if "--roster" in sys.argv and slug in only and other not in only:
                print(f"refused: i-{{slug}} (participant {{slug}}) is named in the roster by "
                      f"{{slug}} (its instance i-{{slug}}); {{other}} (its ip 198.51.100.9), a "
                      "row outside this run among them: never terminated while two rows name it")
                print("nothing terminated, released or written")
                sys.exit(3)
        prot = pathlib.Path({prot!r})
        for slug in only:
            if slug in ("alice", "bob"):
                if prot.exists() and slug in prot.read_text().split():
                    print(f"keep i-{{slug}} ws-{{slug}}: termination protection is on")
                    if "--strict" in sys.argv and not DRY:
                        print(f"refused i-{{slug}} ws-{{slug}} (participant {{slug}}): protected")
                        sys.exit(3)
                    continue
                print(f"terminate i-{{slug}} ws-{{slug}} (running, participant {{slug}})")
        if not DRY:
            print("terminating; waiting")
    """,
    "aws/protect.py": """\
        prot = pathlib.Path({prot!r})
        slug = sys.argv[sys.argv.index("--only") + 1]
        named = [pathlib.Path({claimed!r})]
        named += [] if DRY else [pathlib.Path({claimed!r} + "-late")]
        for line in [x for p in named if p.exists() for x in p.read_text().splitlines()]:
            if "--off" in sys.argv and "--roster" in sys.argv and line.split()[0] == slug:
                print(f"refused: i-{{slug}} (participant {{slug}}) is named in the roster by "
                      f"{{slug}} (its instance i-{{slug}}); {{line.split()[1]}} (its ip "
                      "198.51.100.9), a row outside this run among them: its termination "
                      "protection is never lifted while two rows name it")
                print("nothing changed")
                sys.exit(3)
        if prot.exists():
            prot.write_text(" ".join(s for s in prot.read_text().split() if s != slug))
        print(f"{{slug}}: termination protection off: set; EC2 shows it now")
    """,
    "aws/power.py": 'print("started" if "--wait" in sys.argv else "start requested")',
    "admin/push_config.py": 'print("idle off" if "--idle-stop" in sys.argv else "uninstalled")',
    "admin/push_waker.py": 'print("removed from the waker")',
    "admin/final_sync.py": """\
        slug = sys.argv[sys.argv.index("--only") + 1]
        fail = pathlib.Path({fail!r})
        if fail.exists() and slug in fail.read_text().split():
            print(f"{{slug}}: not synced"); sys.exit(1)
        gone = pathlib.Path({gone!r})
        if gone.exists() and slug in gone.read_text().split():
            print(f"MathAgents/{{slug}} no longer exists here: the participant deleted or "
                  "transferred it"); sys.exit(4)
        print(f"{{slug}}: synced; report: no problems")
    """,
    "admin/collect_exports.py": """\
        slug = sys.argv[sys.argv.index("--only") + 1]
        out = pathlib.Path(sys.argv[sys.argv.index("--out-dir") + 1])
        if not DRY:
            out.mkdir(parents=True, exist_ok=True)
            (out / f"export-{slug}.tar.gz").write_bytes(b"an archive")
        print("archives: 1; no problems")
    """,
    "admin/zulip_provision.py": 'print("codex: deactivated, claude: deactivated")',
    "admin/status.py": 'print(json.dumps({"schema": 1, "vms": [], "summary": {}}))',
}


@pytest.fixture
def site(tmp_path, monkeypatch):
    site = make_site(tmp_path)
    layout = replace(site.paths.layout, release=str(tmp_path / "release"), python=sys.executable)
    site.paths = replace(site.paths, layout=layout)
    for name, value in (("PROGRESS", 0.05), ("GRACE", 0.3), ("STOP_GRACE", 0.3), ("DRAIN", 1.0)):
        monkeypatch.setattr(runner_mod, name, value)
    marks = {"prot": str(tmp_path / "protected"), "fail": str(tmp_path / "fail-sync"),
             "gone": str(tmp_path / "gone-sync"),
             "claimed": str(tmp_path / "claimed")}  # fmt: skip
    for name, body in FAKES.items():
        fake(site, name, body.format(**marks) if "!r}" in body else body)
    site.vms = {"alice": "i-1", "bob": "i-2"}
    site.tagged = None  # the VMs tagged with each slug exactly: the same as `vms`, unless set
    return site


@pytest.fixture
async def server(site):
    srv = site.server()

    def lookup(which):
        def found(fleet_, names):
            vms = getattr(site, which) if getattr(site, which) is not None else site.vms
            return {n: vms[n] for n in names if n in vms}

        return found

    srv.planner = Planning(Runner(srv, vms=lookup("vms"), tagged=lookup("tagged")))
    await srv.start()
    yield srv
    await srv.close()


def ran(site, slug):
    """The scripts that ran for `slug` alone, in order: not the plan's reads, nor the start
    of every row's VM before the rows (`power.py` without `--wait`)."""
    out = []
    for c in calls(site):
        only = [c["argv"][i + 1] for i, a in enumerate(c["argv"]) if a == "--only"]
        prelude = c["script"] == "aws/power.py" and "--wait" not in c["argv"]
        if not c["dry"] and only == [slug] and c["script"] != "admin/status.py" and not prelude:
            out.append(c["script"])
    return out


EVERY = ["aws/power.py", "admin/push_config.py", "admin/push_waker.py", "admin/push_config.py",
         "admin/final_sync.py", "aws/protect.py", "aws/teardown.py",
         "admin/zulip_provision.py"]  # fmt: skip


async def retire(srv, text, phrase, sender=DREW, mid=5000):
    plan = await request(srv, text, mid=mid)
    assert plan.state == PENDING, plan.note
    await approve(srv, plan, sender=sender, phrase=phrase, mid=LATE + mid)
    await settle(srv)
    return srv.store.get(plan.id)


async def test_a_vm_a_row_outside_the_plan_names_is_refused_at_plan_time_and_again(site, server):
    """#917 (Codex on #1311 at 2aa93bbf): alice's VM is named by bob's row too. The plan's read
    of the teardown (`--roster`, never `--handed-over`) refuses it, naming bob, so `!retire alice
    unsynced` is refused at plan time; a conflict that appears after the approval is refused
    again by the row's protection off, before anything is lifted (#1404), and the row stops
    there."""
    claimed = site.tmp / "claimed"
    claimed.write_text("alice bob\n")
    plan = await request(server, "!retire alice unsynced")
    assert plan.state == REFUSED and plan.note == "the dry run failed: aws/teardown.py exited 3"
    assert "is named in the roster by alice" in posts(site)[-1] and "bob (its ip" in posts(site)[-1]
    read = next(c for c in calls(site, "aws/teardown.py") if c["dry"])
    assert "--roster" in read["argv"] and "--handed-over" not in read["argv"]
    assert [c for c in calls(site) if not c["dry"] and c["script"] != "admin/status.py"] == []
    claimed.unlink()
    plan = await request(server, "!retire alice unsynced", mid=5001)
    assert plan.state == PENDING, plan.note
    claimed.write_text("alice bob\n")  # the roster changed since the plan: stale at approval
    await approve(server, plan, sender=DREW, phrase="retire 1 unsynced", mid=LATE + 5001)
    await settle(server)
    assert server.store.get(plan.id).state == STALE
    assert [c for c in calls(site) if not c["dry"] and c["script"] != "admin/status.py"] == []
    claimed.unlink()
    plan = await request(server, "!retire alice unsynced", mid=5002)
    (site.tmp / "claimed-late").write_text("alice bob\n")  # during the apply: its runs'
    await approve(server, plan, sender=DREW, phrase="retire 1 unsynced", mid=LATE + 5002)
    await settle(server)
    assert server.store.get(plan.id).state == FAILED
    assert ran(site, "alice") == EVERY[:-2]  # its protection off refused: no teardown, no bots
    assert not [c for c in calls(site, "aws/teardown.py") if not c["dry"]]
    (lifted,) = [c for c in calls(site, "aws/protect.py") if not c["dry"]]
    assert "--roster" in lifted["argv"] and "--handed-over" not in lifted["argv"]


@pytest.mark.parametrize("when", ["before its protection off", "after it"])
async def test_a_row_another_row_comes_to_name_keeps_its_protection_or_says_so(site, server, when):
    """#1404, item 1: alice's VM is kept (protected), and bob's row comes to name it during the
    `!retire`'s apply, by a hand edit. Before her protection off, `protect.py --off --roster`
    refuses it: nothing lifted, her row stops at protect, and its line says that her VM runs,
    which row to fix, and no `unsynced`, which the same refusal would stop; no word of a
    protection off, which never ran. After it, her teardown ends nothing, and her line says that
    her VM is still there, then the one sentence on its protection off, with `!protect on alice`
    (#1484)."""
    (site.tmp / "protected").write_text("alice")
    late = site.tmp / ("claimed-late" if when.startswith("before") else "claimed-teardown")
    plan = await request(server, "!retire alice")
    late.write_text("alice bob\n")
    await approve(server, plan, sender=DREW, phrase="retire 1", mid=LATE)
    await settle(server)
    assert server.store.get(plan.id).state == FAILED
    cells = records(site, "apply_end")[-1]["rows"]["alice"]["cells"]
    line = next(x for x in posts(site)[-1].split("\n") if x.startswith("- alice stopped at "))
    if when.startswith("before"):
        assert (site.tmp / "protected").read_text().split() == ["alice"]  # never lifted
        assert (cells["protect"], cells["teardown"], ran(site, "alice")) == (
            "failed: another row names its VM", "not run", EVERY[:-2])  # fmt: skip
        assert line == (
            "- alice stopped at protect: another row of the roster names its VM, so nothing was "
            "lifted or torn down: its VM runs, with idle stop off, the waker off, its bridge "
            "uninstalled. Fix the roster, then send `!retire alice` again: its output says which "
            "row is likely wrong, by the VM's `participant` tag, as a rule one whose `ip` is "
            "stale (ORGANIZERS §7.2)."
        )
        return
    assert (site.tmp / "protected").read_text() == ""  # lifted, then the teardown refused it
    assert (cells["protect"], cells["teardown"], cells["bots"]) == (
        "ok", "failed: nothing terminated", "not run")  # fmt: skip
    # what the protection is now isn't known to the bot: its protection off ran (Codex round 4)
    assert line == (
        "- alice stopped at teardown: nothing was terminated, so its VM is still there. Fix the "
        "cause its output gives, then send `!retire alice` again. When another row names its VM, "
        "its output says which row is likely wrong, by the VM's `participant` tag, as a rule one "
        f"whose `ip` is stale (ORGANIZERS §7.2). {RAN} The VM it was approved for: `i-1`."
    )


@pytest.mark.parametrize("stage", ["protect", "teardown"])
def test_a_refusal_whose_record_may_be_lost_keeps_its_line(stage):
    """Codex round 1 on #1424, point 3: a step whose `retire_step` record couldn't be written
    keeps its cell with the audit log's note (`unrecorded`); its line is still the one its exit
    says, matched by its prefix, as `GONE_CELL`'s is."""
    exit_ = {"protect": runner_mod.NAMED_CELL, "teardown": runner_mod.KEPT_CELL}[stage]
    cells = {s: "ok" for s in STAGES[: STAGES.index(stage)] if s != "export"}
    cells[stage] = runner_mod.unrecorded(f"failed: {exit_}")
    assert cells[stage] == f"failed: {exit_}, may not be on the audit log"
    line = stopped_row(None, "alice", cells)
    said = {"protect": "nothing was lifted or torn down", "teardown": "nothing was terminated"}
    assert said[stage] in line and "may be gone" not in line, line


def when_done(monkeypatch, stage: str, change) -> None:
    """`change()` once bob's `stage` has ended, before anything else runs."""
    real = Runner._stepped

    async def stepped(self, plan, step, rows):
        await real(self, plan, step, rows)
        if (step.row, step.stage) == ("bob", stage):
            change()

    monkeypatch.setattr(Runner, "_stepped", stepped)


@pytest.mark.parametrize("before", ["protect", "teardown"])
@pytest.mark.parametrize("now", ["i-9", "i-2,i-9", "", None])
async def test_a_row_whose_tag_moved_is_neither_unprotected_nor_torn_down(
    site, server, monkeypatch, before, now
):
    """#1484, items 24 and 26: during `!retire bob alice`'s apply, bob's tag moves off the
    approved VM to another, a second VM takes it, no VM has it, or EC2 can't be read. Before his
    protection off, nothing is lifted; before his teardown, nothing is torn down (it ended what
    had the tag by then, or found nothing, exit 0, and his row went on as torn down). His row
    stops there, on record, and alice's goes on. Once his protection off ran, its record names the
    VM it was approved for, and so does his line."""

    def change():
        site.tagged = {"alice": "i-1"} | ({"bob": now} if now else {})
        if now is None:
            real = server.planner.runner.tagged

            def tagged(fleet_, names):
                if "bob" in names:
                    raise OSError("EC2 can't be read")
                return real(fleet_, names)

            server.planner.runner.tagged = tagged

    when_done(monkeypatch, "final-sync" if before == "protect" else "protect", change)
    plan = await retire(server, "!retire bob alice", "retire 2")
    assert plan.state == FAILED
    assert ran(site, "alice") == EVERY
    assert ran(site, "bob") == EVERY[: 5 if before == "protect" else 6]
    cell = f"stopped: its VM changed (i-2 → {now or 'none'})"
    if now is None:
        cell = "stopped: its VMs can't be read"
    mine = [r for r in records(site, "retire_step") if r["row"] == "bob"]
    assert (mine[-1]["stage"], mine[-1]["cell"]) == (before, cell)
    lifted = [r.get("vm") for r in mine if (r["stage"], r["cell"]) == ("protect", "ok")]
    assert lifted == ([] if before == "protect" else ["i-2"])
    assert all("vm" not in r for r in mine if r["stage"] != "protect")
    line = next(x for x in posts(site)[-1].split("\n") if x.startswith("- bob "))
    note = f" {RAN} The VM it was approved for: `i-2`." if before == "teardown" else ""
    assert line == (
        f"- bob stopped before {before}, which didn't run: {cell.removeprefix('stopped: ')}. "
        f"Check the row, then `!retire bob`.{note}"
    )


async def test_a_vm_that_takes_the_tag_of_a_row_with_none_is_not_ended(site, server, monkeypatch):
    """#1484, item 26, under `unsynced`: bob had no VM at the recheck, and one takes his tag
    before his teardown, which would have ended it, unsynced and unseen by any approver."""
    site.vms = {"alice": "i-1"}
    when_done(monkeypatch, "waker", lambda: setattr(site, "tagged", {"bob": "i-9"}))
    plan = await retire(server, "!retire bob unsynced", "retire 1 unsynced")
    assert plan.state == FAILED and "aws/teardown.py" not in ran(site, "bob")
    assert (
        "- bob stopped before teardown, which didn't run: its VM changed (none → i-9). Check the "
        "row, then `!retire bob unsynced`."
    ) in posts(site)[-1].split("\n")


def test_a_guards_stop_whose_record_may_be_lost_is_never_said_to_have_failed():
    """#1484: a row its guard stopped before its protection off, the record of that stop not
    written: the step never began, so no "may have run", and its line is still the stop's."""
    cell = runner_mod.unrecorded("stopped: its VM changed (i-2 → i-9)")
    cells = {**dict.fromkeys(STAGES[:5], "ok"), "protect": cell, "teardown": "not run"}
    assert after(cells) == (
        "- bob stopped before protect, which didn't run: its VM changed (i-2 → i-9), may not be "
        "on the audit log. Check the row, then `!retire bob`."
    )


def test_an_archive_that_cant_be_read_is_never_a_new_one(tmp_path):
    """Codex round 1 on #1631: only an archive read after the export, and known not to be the one
    from before, counts. A file that went, or can't be read after it, was taken for a new one; so
    was an old one that couldn't be read before it (collect_exports.py mends the directory's
    mode before it skips the row)."""
    step = actions.Step(("x", "--out-dir", str(tmp_path)), row="bob", stage="export")
    old = tmp_path / "export-bob.tar.gz"
    assert runner_mod.archive_id(step) == ()
    old.write_bytes(b"old")
    here = runner_mod.archive_id(step)
    unread = replace(step, argv=("x", "--out-dir", str(old)))  # ENOTDIR: not "no such file"
    assert here and runner_mod.archive_id(unread) is None
    new = runner_mod.stored_new
    assert new((), here) and new((1, 2), here)
    assert not any(new(*pair) for pair in ((here, here), (here, ()), (here, None), (None, here),
                                           ((), ()), ((), None), (None, None)))  # fmt: skip


@pytest.mark.parametrize("words, state", [("", FAILED), (" unsynced", DONE)])
@pytest.mark.parametrize("earlier", [False, True])
async def test_a_row_with_nothing_to_export_is_never_said_to_have_an_archive(
    site, server, words, state, earlier
):
    """#1484, item 17: collect_exports.py skips bob's row, not provisioned, and exits 0, so his
    `export` cell was `ok` and the result named an archive that isn't there, or an earlier one's.
    His export failed: it stops his row, or is tolerated and said under `unsynced`."""
    fake(site, "admin/collect_exports.py", 'print("skipped: not provisioned")')
    if earlier:
        exports = site.tmp / "ws" / "harvard-2026" / "out" / "exports"
        exports.mkdir(parents=True, exist_ok=True)
        (exports / "export-bob.tar.gz").write_bytes(b"last week's")
    plan = await retire(server, f"!retire bob export{words}", f"retire 1{words}")
    result = posts(site)[-1]
    assert plan.state == state and "bob's archive" not in result, result
    cells = records(site, "apply_end")[-1]["rows"]["bob"]["cells"]
    assert cells["export"] == runner_mod.NO_ARCHIVE == "failed: no archive"
    if words:
        assert "; torn down unsynced: bob (export failed)" in result.split("\n", 1)[0]
    else:
        assert "- bob stopped at export (`failed: no archive`)" in result
        assert "aws/protect.py" not in ran(site, "bob")


async def test_a_failed_sync_spares_its_row_and_the_others_go_on(site, server):
    (site.tmp / "fail-sync").write_text("bob")
    plan = await retire(server, "!retire alice bob", "retire 2")
    assert plan.state == FAILED
    assert ran(site, "alice") == EVERY
    assert ran(site, "bob") == EVERY[:5]  # up to its failed sync: no teardown, no bots
    prelude = next(c for c in calls(site, "aws/power.py") if not c["dry"])
    assert prelude["argv"][-4:] == ["--only", "alice", "--only", "bob"]  # boots them together
    assert "--wait" not in prelude["argv"]
    result = posts(site)[-1]
    head = result.split("\n", 1)[0]
    assert head == (
        f"❌ **{plan.name}** · `!retire alice bob`: 1 of 2 rows retired; bob stopped at "
        "final-sync. The other rows went on; send it again for those stopped"
    )
    table = result.split("```text\n", 1)[1].split("\n```", 1)[0].split("\n")
    assert table[0].split() == ["participant", "start", "idle-stop", "waker", "uninstall",
                                "final-sync", "protect", "teardown", "bots", "time",
                                "retired"]  # fmt: skip
    alice, bob = (re.split(r" {2,}", line.strip()) for line in table[2:4])
    assert alice[:-2] == ["alice", *["ok"] * 8] and alice[-1] == "yes"
    assert re.fullmatch(r"\d+ s", alice[-2]), alice  # each row's time (review of #564)
    assert bob[:-2] == ["bob", *["ok"] * 4, "failed: exit 1", *["not run"] * 3]
    assert bob[-1] == "no"
    assert "Remind the participants to revoke their other sessions" in result
    end = records(site, "apply_end")[-1]
    assert end["exit"] == 1 and end["outcome"] == "failed"
    assert end["rows"]["alice"]["retired"] is True and end["rows"]["bob"]["retired"] is False
    assert end["rows"]["bob"]["cells"]["final-sync"] == "failed: exit 1"
    assert all(type(end["rows"][r]["seconds"]) is int for r in ("alice", "bob"))
    state = server.ledger.workshop("harvard-2026")
    assert set(state.retired) == {"alice"} and set(state.down) == {"alice", "bob"}
    assert state.ending()["alice"].counts and not state.ending()["bob"].counts
    # `all` leaves alice out from now on, and `!status all` says so
    stop = await request(server, "!stop all", mid=5001)
    assert stop.targets == ("bob",)  # carol has no ip: the rows with a VM (#1550)
    begin = await request(server, "!start all", mid=5003)  # through the bot (review of #565)
    power = [c for c in calls(site, "aws/power.py") if c["dry"]][-1]["argv"]
    assert begin.targets == ("bob",) and "--all" not in power
    assert power[-3:] == ["--only", "bob", "--dry-run"]
    await status(server, "!status all", mid=5002)
    read = [c for c in calls(site, "admin/status.py")][-1]["argv"]
    assert "alice" not in read and read[-4:] == ["--only", "bob", "--only", "carol"]
    assert re.search(r"\n\*Retired, so left out: alice \(P-\d+ at [-0-9: ]+ UTC\)\.\*\n",
                     posts(site)[-1])  # fmt: skip


async def test_unsynced_retires_a_row_whose_vm_is_gone(site, server):
    """#559: a VM terminated by hand (no live instance) is retired with
    `unsynced`: nothing that needs the VM runs; the waker, the teardown (which finds nothing)
    and the bots do."""
    del site.vms["bob"]
    plan = await retire(server, "!retire bob unsynced", "retire 1 unsynced")
    assert plan.state == DONE, posts(site)[-1][:300]
    assert ran(site, "bob") == ["admin/push_waker.py", "aws/teardown.py",
                                "admin/zulip_provision.py"]  # fmt: skip
    end = records(site, "apply_end")[-1]
    cells = end["rows"]["bob"]["cells"]
    assert [cells[s] for s in ("start", "uninstall", "final-sync", "protect")] == [
        "skipped: no VM"] * 4  # fmt: skip
    assert end["rows"]["bob"]["retired"] is True and end["exit"] == 0
    head = posts(site)[-1].split("\n", 1)[0]
    assert head.startswith(f"✅ **{plan.name}** · `!retire bob unsynced`: done in ")
    assert head.endswith(", 1 of 1 rows retired")
    assert set(server.ledger.workshop("harvard-2026").retired) == {"bob"}
    assert set(server.ledger.workshop("harvard-2026").down) == set()  # never uninstalled


async def test_without_unsynced_a_row_with_no_vm_is_refused_at_plan_time(site, server):
    """Review of #564, N1: a row with an `ip` whose VM the bot doesn't find (terminated by
    hand) is refused before the approval, naming it; the plan says so with `unsynced`."""
    del site.vms["bob"]
    plan = await request(server, "!retire bob")
    assert plan.state == REFUSED and "no VM found in us-west-2 for bob: add `unsynced`" in (
        plan.note
    )
    assert "bob: no VM found" in posts(site)[-1] and ran(site, "bob") == []
    plan = await request(server, "!retire bob unsynced", mid=5001)
    assert plan.state == PENDING
    assert "bob: no VM found: the steps that need one are skipped (`unsynced`)" in posts(site)[-2]


async def test_at_apply_a_row_whose_vm_went_fails_and_nothing_goes(site, server):
    """A VM gone between plan and apply makes the plan STALE (its VMs are hashed)."""
    plan = await request(server, "!retire bob")
    del site.vms["bob"]
    await approve(server, plan, sender=DREW, phrase="retire 1", mid=LATE)
    await settle(server)
    assert server.store.get(plan.id).state == STALE and ran(site, "bob") == []


async def test_a_row_never_launched_needs_unsynced(site, server):
    refused = await request(server, "!retire carol")
    assert refused.state == REFUSED and "carol never launched" in refused.note
    plan = await retire(server, "!retire carol unsynced", "retire 1 unsynced", mid=5001)
    assert plan.state == DONE
    assert ran(site, "carol") == ["admin/push_waker.py", "aws/teardown.py",
                                  "admin/zulip_provision.py"]  # fmt: skip


async def test_a_protected_row_is_unprotected_then_torn_down(site, server):
    (site.tmp / "protected").write_text("alice")
    plan = await request(server, "!retire alice")
    shown = posts(site)[-2]
    assert "keep i-alice ws-alice: termination protection is on" in shown
    assert "A VM the dry run lists `keep` is protected (kept)" in shown
    await approve(server, plan, sender=DREW, phrase="retire 1", mid=LATE)
    await settle(server)
    assert server.store.get(plan.id).state == DONE
    order = ran(site, "alice")
    assert order.index("aws/protect.py") < order.index("aws/teardown.py")
    assert (site.tmp / "protected").read_text() == ""


async def test_a_row_still_protected_after_the_wait_is_not_torn_down(site, server):
    """`teardown.py --strict` fails a VM EC2 still reads as protected: the row stops, its
    bots stay, and it is not retired. Nothing was terminated, which its cell says (#1404)."""
    (site.tmp / "protected").write_text("alice")
    fake(site, "aws/protect.py", 'print("alice: set; EC2 doesn\'t show it yet")')
    plan = await retire(server, "!retire alice", "retire 1")
    assert plan.state == FAILED
    cells = records(site, "apply_end")[-1]["rows"]["alice"]["cells"]
    assert (cells["protect"], cells["teardown"], cells["bots"]) == (
        "ok", "failed: nothing terminated", "not run")  # fmt: skip
    assert not server.ledger.workshop("harvard-2026").retired


async def test_an_organizer_needs_a_second_approver(site, server):
    plan = await request(server, "!retire alice")
    await approve(server, plan, sender=OLGA, phrase="retire 1", mid=LATE)
    await settle(server)
    assert server.store.get(plan.id).state == PENDING
    assert "1 of 2 approvals, from distinct approvers" in posts(site)[-1]
    await approve(server, plan, sender=OSCAR, phrase="retire 1", mid=LATE + 1)
    await settle(server)
    assert server.store.get(plan.id).state == DONE


async def test_a_vm_that_appears_makes_the_plan_stale(site, server):
    plan = await request(server, "!retire carol unsynced")
    site.vms["carol"] = "i-3"  # launched since, by hand
    await approve(server, plan, sender=DREW, phrase="retire 1 unsynced", mid=LATE)
    await settle(server)
    assert server.store.get(plan.id).state == STALE
    assert "carol: no VM → i-3" in posts(site)[-1]
    assert ran(site, "carol") == []


@pytest.mark.parametrize("length", [303, 2 * NOTE_CHARS])
async def test_a_plan_that_no_longer_builds_keeps_its_reason(site, server, monkeypatch, length):
    """#567, item 1: the STALE of a plan that no longer builds at apply (`Planning._apply`)
    keeps `NOTE_CHARS` of its reason, as a refusal does, and not 300: the refusal of one
    retired row by `!launch` (#565's `BACK`) is 303 characters, and comes back that way."""
    plan = await request(server, "!retire alice")
    why = "w" * length

    async def no_longer(bot, plan):
        raise ActionError(why)

    monkeypatch.setattr(server.planner, "rebuild", no_longer)
    await approve(server, plan, sender=DREW, phrase="retire 1", mid=LATE)
    await settle(server)
    note = f"it no longer builds: {why}"[:NOTE_CHARS]
    assert len(note) == min(21 + length, NOTE_CHARS)
    assert server.store.get(plan.id).state == STALE and server.store.get(plan.id).note == note
    assert posts(site)[-1].startswith(f"❌ {plan.name} is stale: {note}. Request again.")
    assert records(site, "stale")[-1]["reason"] == note and ran(site, "alice") == []


async def test_export_names_each_archive(site, server):
    plan = await retire(server, "!retire alice export", "retire 1")
    assert plan.state == DONE
    assert "admin/collect_exports.py" in ran(site, "alice")
    # not the last post: the new `out/exports/` starts a backup, which fails here without `age`
    result = next(p for p in posts(site) if "rows retired" in p)
    assert "- alice's archive: `out/exports/export-alice.tar.gz`, on the server" in result


def test_the_apply_deadline_is_the_actions():
    action = make("!retire bob dave export")
    assert limit(action) == RETIRE_FLOOR_S + 2 * EXPORT_ROW_S
    assert limit(make("!stop bob")) == runner_mod.TIMEOUT
    assert json.dumps(ApplyEnd("w", "P-1", "stop", (), 0).fields())  # no rows: none written
    assert "rows" not in ApplyEnd("w", "P-1", "stop", (), 0).fields()


# --------------------------------------------- the VM synced is the VM torn down (review of #564)


@pytest.mark.parametrize(
    "vms, tagged, shown",
    [
        # a legacy tag in another case (participant=Alice): its scripts reach it, its teardown not
        ({"alice": "i-1"}, {}, "alice: i-1, but tagged participant=alice: none"),
        # a spare handed over by hand, at alice's address and still tagged participant=zab-spare-1
        ({"alice": "i-7"}, {}, "alice: i-7, but tagged participant=alice: none"),
        # the VM tagged alice, and another at her address, which her sync would reach
        (
            {"alice": "i-1,i-7"},
            {"alice": "i-1"},
            "alice: i-1,i-7, but tagged participant=alice: i-1",
        ),
    ],
)
async def test_a_row_whose_vms_differ_from_those_tagged_is_refused(
    site, server, vms, tagged, shown
):
    """B1: the VM its steps sync (by its address, or a tag in any case: `provider.targets`)
    must be the one its protection and teardown end (the tag exactly: `provider.tagged`).
    Refused before anything runs, naming the row and what to fix; bob alone is fine."""
    site.vms, site.tagged = {**vms, "bob": "i-2"}, {**tagged, "bob": "i-2"}
    plan = await request(server, "!retire alice bob")
    assert plan.state == REFUSED, plan.state
    assert plan.note.startswith("alice: its steps reach VMs (by its address, or a tag in another")
    assert plan.note.endswith(
        "`!roster retag alice` tags the VM as the row's (a spare handed over keeps "
        "participant=zab-spare-N), or end it by hand"
    )  # never cut (N5)
    assert shown in posts(site)[-1] and "bob: i-2" in posts(site)[-1]
    assert [c for c in calls(site) if not c["dry"] and c["script"] != "admin/status.py"] == []
    assert (await request(server, "!retire bob", mid=5001)).state == PENDING


async def test_a_row_with_two_vms_tagged_with_its_slug_is_refused(site, server):
    """Codex on #564: two VMs tagged participant=alice: her steps reach the one at her address,
    her teardown would end both, the other's work unsynced. Refused before anything runs."""
    site.vms = site.tagged = {"alice": "i-1,i-2", "bob": "i-2b"}
    plan = await request(server, "!retire alice bob")
    assert plan.state == REFUSED
    assert plan.note.startswith("alice: more than one VM tagged with its slug: its steps sync")
    assert "alice: i-1,i-2: more than one VM" in posts(site)[-1]
    assert [c for c in calls(site) if not c["dry"] and c["script"] != "admin/status.py"] == []


async def test_a_tag_changed_between_plan_and_apply_makes_it_stale(site, server):
    plan = await request(server, "!retire alice")
    site.tagged = {}  # alice's VM is no longer tagged participant=alice
    await approve(server, plan, sender=DREW, phrase="retire 1", mid=LATE)
    await settle(server)
    assert server.store.get(plan.id).state == STALE and ran(site, "alice") == []
    said = posts(site)[-1]
    assert "alice: its steps reach VMs" in said and "or end it by hand. Request again." in said


def test_the_exact_tag_lookup_is_the_teardowns(tmp_path):
    """`provider.tagged` finds a VM by `participant=<slug>` exactly, as protect.py and
    teardown.py select; `provider.targets` also by the address and in any case."""
    from zab.admin import provider, starter
    from zab.admin.fleet import read_fleet

    from .test_admin_runner import FakeEc2Client, _vm

    site = make_site(tmp_path)
    srv = site.server()
    current = read_fleet(srv.config, srv.config.workshop("harvard-2026"))
    scope = {"workshop": "harvard-2026", "zab-scope": "mathagents"}
    instances = [
        _vm("i-a", scope | {"participant": "Alice"}),  # a legacy tag
        _vm("i-s", scope | {"participant": "zab-spare-1"}, ip="198.51.100.2"),  # bob's, by hand
        _vm("i-b", scope | {"participant": "bob"}),
    ]
    names = ("alice", "bob")
    union = provider.targets(current, names, starter.Ec2(FakeEc2Client(list(instances))))
    exact = provider.tagged(current, names, starter.Ec2(FakeEc2Client(list(instances))))
    assert union == {"alice": "i-a", "bob": "i-b,i-s"} and exact == {"bob": "i-b"}
    at = provider.addressed(current, names, starter.Ec2(FakeEc2Client(list(instances))))
    assert at == {"bob": "i-s"}  # alice's VM is not at her address


# ----------------------------------------------------------------- the rows' failures (N6)


async def test_a_row_whose_repository_is_gone_says_so_and_how_to_end_it(site, server):
    """#714: the participant deleted or transferred their repository. The sync says so (its
    exit 4), the row's cell names it, and the note under the table points to `unsynced` and
    says what that loses."""
    (site.tmp / "gone-sync").write_text("bob")
    plan = await retire(server, "!retire alice bob", "retire 2")
    assert plan.state == FAILED and ran(site, "bob") == EVERY[:5]
    end = records(site, "apply_end")[-1]
    assert end["rows"]["bob"]["cells"]["final-sync"] == "failed: repository gone"
    result = posts(site)[-1]
    assert "MathAgents/bob no longer exists here: the participant deleted or transferred it" in (
        result
    )
    assert (
        "- bob stopped at final-sync: `MathAgents/bob` no longer exists here: the participant "
        "deleted or transferred it, so its VM's work can't be pushed there. `!retire bob "
        "unsynced` tears it down all the same, and loses the work that is only on its VM: what "
        "wasn't pushed before the repository went."
    ) in result


async def test_a_start_that_fails_stops_its_row_before_the_uninstall(site, server):
    """N6 (a), with N5: bob's start fails; nothing after it runs for him, alice goes on."""
    fake(
        site,
        "aws/power.py",
        """\
        only = sys.argv[sys.argv.index("--only") + 1]
        if "--wait" in sys.argv and only == "bob":
            print("bob: failed"); sys.exit(1)
        print("started")
    """,
    )
    plan = await retire(server, "!retire alice bob", "retire 2")
    assert plan.state == FAILED and ran(site, "bob") == ["aws/power.py"]
    cells = records(site, "apply_end")[-1]["rows"]["bob"]["cells"]
    assert cells["start"] == "failed: exit 1"
    assert {cells[s] for s in cells if s != "start"} == {"not run"}
    said = "its VM may have been started with the other rows', and is otherwise as it was"
    assert f"- bob stopped at start (`failed: exit 1`): {said}." in posts(site)[-1]


async def test_a_row_stopped_after_idle_stop_says_how_to_put_it_back(site, server):
    """N5: bob stopped at his sync runs with idle stop off and his bridge uninstalled; the
    result says so, how to send him again, and the commands that put him back."""
    (site.tmp / "fail-sync").write_text("bob")
    await retire(server, "!retire bob", "retire 1")
    result = posts(site)[-1]
    said = ("- bob stopped at final-sync (`failed: exit 1`): its VM runs, with idle stop off, "
            "the waker off, its bridge uninstalled. Fix the cause, then send `!retire bob` "
            "again, or `!retire bob unsynced` to tear it down with its work.")  # fmt: skip
    assert said in result
    # no idle-stop minutes recorded: the default's (#704), named, since the retire's step turned
    # bob's off on purpose, which a rollout without them leaves off; and, the fleet's waker not
    # on record as on, the rollout without them too, for a bob never opted in (#1484)
    assert (
        "  To put it back in service instead: `!waker on bob` (if it was opted in), then "
        "`!rollout <release> bob idle-stop=60` (if it wasn't opted in, `!rollout <release> bob`). "
        "A participant who signed the VM out of Codex and Claude (ORGANIZERS §5.2) then sends "
        "`!login` to both bots."
    ) in result


#: A `!retire … export` row's stages, in the order they run (`_build_retire`)
EXPORT_STAGES = ("start", "idle-stop", "waker", "uninstall", "final-sync", "export", "protect",
                 "teardown", "bots")  # fmt: skip


def stopped(stage: str, *tolerated: str) -> dict[str, str]:
    """A `!retire … export` row's cells, stopped at `stage`: `ok` before it, but the failures
    `unsynced` tolerated, `not run` after."""
    at = EXPORT_STAGES.index(stage)
    return {
        s: "failed: exit 1" if n == at or s in tolerated else "ok" if n < at else "not run"
        for n, s in enumerate(EXPORT_STAGES)
    }


@pytest.mark.parametrize(
    ("stage", "said"),
    [
        *((s, ["!retire bob export", "!retire bob export unsynced"])
          for s in ("start", "idle-stop", "waker", "uninstall", "final-sync")),
        ("export", ["!retire bob export", "!retire bob", "!retire bob export"]),
        *((s, ["!retire bob", "!retire bob unsynced"]) for s in ("protect", "teardown", "bots")),
    ],
)  # fmt: skip
def test_a_stopped_export_row_keeps_export_until_its_archive_is_in(stage, said):
    """#820: a row of `!retire bob export` stopped at any step is sent again with `export`
    while its export is still to come; after it, the archive is in, and `!retire bob` ends it.
    The commands are the line's, in order."""
    line = stopped_row(None, "bob", stopped(stage), frozenset({"export"}))
    assert line.startswith(f"- bob stopped at {stage}")
    assert re.findall(r"`(!retire [^`]*)`", line) == said


def test_a_row_stopped_at_its_export_is_told_how_to_let_its_participant_fix_it():
    """#820: stopped at its export, the row is uninstalled and its sync ran. The line says
    how to end it without the archive, and how to put it back in service first, so that its
    participant can change what the export refused (#802, ORGANIZERS §5.6), then retire it
    with `export` again (`_put_back`: the waker, then a rollout that names idle stop)."""
    cells = stopped("export") | {"export": "failed: exit 1"}
    assert stopped_row(None, "bob", cells, frozenset({"export"})) == (
        "- bob stopped at export (`failed: exit 1`): its VM runs, with idle stop off, the waker "
        "off, its bridge uninstalled. Fix the cause, then send `!retire bob export` again, or "
        "`!retire bob` to end it without the archive.\n"
        "  If its participant must change what the export refused (ORGANIZERS §5.6), put it "
        "back in service first: `!waker on bob` (if it was opted in), then `!rollout <release> "
        "bob idle-stop=60` (if it wasn't opted in, `!rollout <release> bob`). A participant who "
        "signed the VM out of Codex and Claude (ORGANIZERS §5.2) then sends `!login` to both "
        "bots, before an agent can change it. Then send `!retire bob export` again."
    )


def test_a_gone_repository_keeps_export_in_the_way_to_end_it():
    """#714's line, for a row of `!retire bob export` (#820): `unsynced` tears it down after its
    export, which may take what the repository never got."""
    cells = stopped("final-sync") | {"final-sync": f"failed: {runner_mod.GONE_CELL}"}
    line = stopped_row(None, "bob", cells, frozenset({"export"}))
    assert re.findall(r"`(!retire [^`]*)`", line) == ["!retire bob export unsynced"]
    assert line.endswith("what wasn't pushed before the repository went, unless its export "
                         "takes it.")  # fmt: skip


def test_under_unsynced_the_row_stopped_where_it_stopped_and_keeps_its_options():
    """#820: under `unsynced`, a failed sync and export are tolerated, and the row stops at its
    protection. It stopped there, not at the first failure, and is sent again as it ran."""
    cells = stopped("protect", "final-sync", "export")
    assert runner_mod.stopped_at(cells) == "protect"
    line = stopped_row(None, "bob", cells, frozenset({"export", "unsynced"}))
    assert line.startswith("- bob stopped at protect (`failed: exit 1`): its VM runs, with ")
    assert re.findall(r"`(!retire [^`]*)`", line) == ["!retire bob export unsynced"]


@pytest.mark.parametrize("cell", ["failed: exit 1", f"failed: {runner_mod.NAMED_CELL}"])
def test_a_row_whose_start_failed_is_never_said_to_run(cell):
    """Codex 7487854258 on #1424, point 2 (#1404, comment 7538783088, 1b): under `unsynced` a
    failed start is tolerated, and so are the steps over SSH after it, while the waker's removal,
    which needs no VM, runs. The VM may be stopped: the line, and the restart report's, name the
    steps that ran, never "its VM runs"."""
    cells = stopped("protect", "start", "idle-stop", "uninstall", "final-sync") | {"protect": cell}
    said = "its VM may be stopped (its start didn't succeed), with the waker off"
    line = stopped_row(None, "bob", cells, frozenset({"unsynced"}))
    assert said in line and "its VM runs" not in line, line
    cells |= {"protect": "not run"}
    left = runner_mod.left_row(None, "bob", cells, list(cells), ["unsynced"])
    assert left.startswith(f"- bob left before protect, the run having stopped: {said}. "), left


def test_a_row_whose_idle_stop_may_be_on_is_never_said_to_run():
    """#1484, item 18: under `unsynced` a failed idle stop off is tolerated, so the VM may have
    stopped on its own since its start: "its VM runs" was untrue, in the line of a row stopped at
    its protection and of one left after it. A record that may be lost is no failure: it ran."""
    said = "its VM ran after its start, and may have stopped since (its idle stop off didn't"
    cells = stopped("protect", "idle-stop")
    line = stopped_row(None, "bob", cells, frozenset({"unsynced"}))
    assert f"{said} succeed), with the waker off, its bridge uninstalled. " in line, line
    cells = stopped("teardown", "idle-stop") | {"teardown": "not run"}
    left = runner_mod.left_row(None, "bob", cells, list(cells), ["unsynced"])
    assert f": {said} succeed), synced. " in left, left
    cells |= {"idle-stop": runner_mod.UNRECORDED}
    assert ": its VM runs, " in runner_mod.left_row(None, "bob", cells, list(cells), [])


def test_a_row_with_no_vm_is_never_said_to_have_one():
    """Codex 7569843821 on #1453 (#1463, item 5): under `unsynced`, a row with no VM at apply has
    each VM step `skipped: no VM`, and its waker's removal runs. Left by a run that stopped
    before its uninstall, its line says that no VM was found and the waker is off, never that
    its VM runs or may be stopped; stopped by its waker's own failure, that no VM was found."""
    cells = {"start": runner_mod.NO_VM, "idle-stop": runner_mod.NO_VM, "waker": "ok",
             **dict.fromkeys(EXPORT_STAGES[3:], "not run")}  # fmt: skip
    left = runner_mod.left_row(None, "bob", cells, list(cells), ["unsynced"])
    said = "- bob left before uninstall, the run having stopped: no VM was found; the waker is off."
    assert left.startswith(f"{said} Send `!retire bob unsynced` again"), left
    assert "its VM" not in left, left
    cells |= {"waker": "failed: exit 1"}
    line = stopped_row(None, "bob", cells, frozenset({"unsynced"}))
    assert line.startswith("- bob stopped at waker (`failed: exit 1`): no VM was found. "), line


@pytest.mark.parametrize(
    ("tolerated", "said"),
    [
        ((), "its VM runs, synced"),
        (
            ("start", "final-sync"),
            "its VM may be stopped (its start didn't succeed), its final sync didn't succeed",
        ),
    ],
)
def test_a_row_left_after_its_protection_off_says_how_its_start_and_sync_went(tolerated, said):
    """#1453's deferred item (Codex 7569843821; re-review 7570149349; #1463, item 5): a row left
    by a run that stopped after its protection off said "its VM runs, synced" without reading
    its `start` and `final-sync` cells, either of which `unsynced` tolerates failed. A failed
    sync is said as such, never "not synced": it may have pushed everything before it failed
    (Codex round 1 on #1474)."""
    cells = stopped("teardown", *tolerated) | {"teardown": "not run"}
    left = runner_mod.left_row(None, "bob", cells, list(cells), ["unsynced"])
    # its protection off: the one sentence the result appends (#1484)
    assert left == (
        f"- bob left before teardown, the run having stopped: {said}. Send `!retire bob unsynced` "
        "again."
    ), left


#: The sentence's two forms (`actions.protection_note`), with no command: what to do is
#: ORGANIZERS §5.3's.
RAN = (
    "Its protection off ran: its VM, if it is still there, may no longer be protected "
    "(ORGANIZERS §5.3)."
)
MAY = (
    "Its protection off may have run: its VM, if it is still there, may no longer be protected "
    "(ORGANIZERS §5.3)."
)
NOTE = {"ran": RAN, "may have run": MAY, None: ""}
_KEPT, _NAMED = f"failed: {runner_mod.KEPT_CELL}", f"failed: {runner_mod.NAMED_CELL}"
#: `monthend`'s states, each of which `RunHooks._held` may write as `stopped: <state>`.
MONTH_END_STATES = (monthend.SCHEDULED, monthend.RUNNING, monthend.DONE, monthend.STOPPED,
                    monthend.DROPPED, monthend.CANCELLED)  # fmt: skip
#: The rule's table (`actions.protection_note`): the values each of its rows stands for, the
#: `protect` cell's;
PROTECT_VALUES = {
    "1 not reached": ["not run", "cancelled", "stopped: its roster can't be read"],
    "2-3 ok": ["ok"],  # this run's, or an earlier run's that a month-end run resumed restores
    "4 unrecorded": [runner_mod.UNRECORDED],
    "5 failed after it may have lifted": [
        "failed: exit 1", "failed: timed out", "failed: exit -15",
        runner_mod.unrecorded("failed: exit 1"),
    ],
    "6 lifted nothing": [_NAMED, runner_mod.unrecorded(_NAMED), "failed: not run"],
    "7 skipped": [runner_mod.NO_VM, runner_mod.unrecorded(runner_mod.NO_VM), "failed: no VM"],
    "8 cut by a restart": ["not run"],  # the restart report's: no record, `cut` the protection
}  # fmt: skip
#: and each of its columns, the `teardown` cell's; the last, a row with no VM at apply. A
#: month-end guard's stop is one column, whatever its reason: the sentence offers no command
#: whose rightness would depend on it (review round 4).
TEARDOWN_VALUES = {
    "a not reached": ["not run"],
    "a2 a month-end guard's stop": [
        "cancelled", "stopped: no longer in the schedule",
        *(f"stopped: {state}" for state in MONTH_END_STATES),
        "stopped: its final sync is not on record for this schedule",
        "stopped: its protection off is not on record",
        "stopped: its VMs can't be read",
        "stopped: its VM changed (i-1 → i-9)", "stopped: its VM changed (i-1 → none)",
        "stopped: its VM changed (i-1 → i-1,i-9)",
        "stopped: its roster can't be read",
        "stopped: no longer in the roster", "stopped: excluded from the roster (`!roster remove`)",
        "stopped: retired already (P-7 at 2026-12-01 15:00 UTC)",
        "stopped: its keep_until changed to 2027-03-01 since the approval",
        "stopped: its keep_until cleared since the approval",
        "stopped: its participant's Zulip ID changed since the approval",
        "stopped: its bots' keys changed since the approval (out/bob/)",
    ],
    "b nothing terminated": [_KEPT, runner_mod.unrecorded(_KEPT)],
    "c ended": ["ok"],
    # an exit 0 whose record wasn't written: a teardown selects by the row's tag when it runs, so
    # the VM it ended may not be the one lifted (Codex on 8dbca59f, review round 7)
    "d may have ended": [
        "failed: exit 1", "failed: timed out", "failed: exit 2", "failed: not run",
        runner_mod.UNRECORDED,
    ],
    "e cut by a restart": ["not run"],  # the restart report's: no record, `cut` the teardown
    "f no VM": ["not run", _KEPT],
}  # fmt: skip
_R, _M = "ran", "may have run"
#: The sentence's form in each of its cells: None for none, "-" for the one cell that can't be
#: (one step at most is cut).
PROTECTION_TABLE = {  # columns: a, a2, b, c, d, e, f
    "1 not reached": (None, None, None, None, None, None, None),
    "2-3 ok": (_R, _R, _R, None, _R, _R, None),
    "4 unrecorded": (_R, _R, _R, None, _R, _R, None),
    "5 failed after it may have lifted": (_M, _M, _M, None, _M, _M, None),
    "6 lifted nothing": (None, None, None, None, None, None, None),
    "7 skipped": (None, None, None, None, None, None, None),
    "8 cut by a restart": (_M, _M, _M, None, _M, "-", None),
}  # fmt: skip


@pytest.mark.parametrize(
    ("row", "column"),
    [(row, column) for row, forms in PROTECTION_TABLE.items()
     for column, form in zip(TEARDOWN_VALUES, forms, strict=True) if form != "-"],
)  # fmt: skip
def test_the_protection_sentence_is_the_tables(row, column):
    """`actions.protection_note`'s rule, cell by cell (#1484): every value a row and a column of
    `PROTECTION_TABLE` stand for. "ran" for a protection off that exited 0, "may have run" for
    one that failed after it may have lifted the protection, or that a restart may have cut;
    none where it lifted nothing, once the teardown is on record as `ok`, or for a row with no
    VM. The sentence never offers a command (review round 4)."""
    form = PROTECTION_TABLE[row][list(TEARDOWN_VALUES).index(column)]
    no_vm = column == "f no VM"
    before = {"start": "ok", "idle-stop": "ok", "waker": "ok", "uninstall": "ok",
              "final-sync": "ok"}  # fmt: skip
    if no_vm:  # under `unsynced`, each step that needs a VM skipped
        before = {s: runner_mod.NO_VM if s != "waker" else "ok" for s in before}
    cut = "protect" if row.startswith("8") else "teardown" if column.startswith("e") else ""
    for protect in PROTECT_VALUES[row]:
        for teardown in TEARDOWN_VALUES[column]:
            cells = {**before, "protect": protect, "teardown": teardown, "bots": "not run"}
            assert runner_mod.protection_note(cells, cut) == NOTE[form], cells


@pytest.mark.parametrize(
    "cells",
    [
        # 3a: a resumed month-end run, its protection off restored, cancelled at its redone start
        # by `_held`, before any read of its VMs (Codex on `8997596b`, 1)
        {"start": "cancelled", **dict.fromkeys(("idle-stop", "waker", "uninstall", "final-sync"),
         "not run"), "protect": "ok", "teardown": "not run", "bots": "not run"},
        {"start": "stopped: no longer in the schedule", "protect": "ok", "teardown": "not run"},
        # 2a2, 3a2: a listed reason, the row's region changed by the same roster edit (Codex on
        # `8997596b`, 2)
        {"start": "ok", "protect": "ok",
         "teardown": "stopped: its keep_until cleared since the approval"},
        # `its VMs can't be read` (Codex 7627235041), and the roster stops (Codex round 5)
        {"start": "ok", "protect": "ok", "teardown": "stopped: its VMs can't be read"},
        {"start": "ok", "protect": "ok", "teardown": "stopped: no longer in the roster"},
        {"start": "ok", "protect": "ok",
         "teardown": "stopped: excluded from the roster (`!roster remove`)"},
        {"start": "ok", "protect": "ok",
         "teardown": "stopped: retired already (P-7 at 2026-12-01 15:00 UTC)"},
        {"start": "ok", "protect": "ok", "teardown": "stopped: its VM changed (i-1 → i-9)"},
    ],
)  # fmt: skip
def test_the_cells_where_an_offered_command_was_wrong_get_the_fact_alone(cells):
    """Review round 4 (#1484): in each cell where Codex found the offered `!protect on bob` wrong
    (reaching another VM with the row's tag, or refused for the row), the line now states the fact
    and offers no command; ORGANIZERS §5.3 says what to do, once."""
    said = runner_mod.protection_note(cells)
    assert said == RAN, cells
    assert "!protect" not in said and "`" not in said


def after(cells: dict[str, str], *, stopped_row_: bool = True) -> str:
    """`Runner._after`'s line for bob, stopped or left part way, from his cells."""
    from types import SimpleNamespace

    job = SimpleNamespace(fleet=None, command=SimpleNamespace(keywords=frozenset()))
    rows = SimpleNamespace(cells={"bob": cells}, stopped={"bob"} if stopped_row_ else set(),
                           order={"bob": list(cells)}, retired=lambda row: False,
                           approved={}, resumed=frozenset())  # fmt: skip
    return Runner._after(job, rows)[0]


@pytest.mark.parametrize(
    "why",
    [
        "cancelled", "stopped: no longer in the schedule", "stopped: its VMs can't be read",
        "stopped: no longer in the roster", "stopped: excluded from the roster (`!roster remove`)",
        "stopped: retired already (P-7 at 2026-12-01 15:00 UTC)",
        "stopped: its VM changed (i-1 → i-9)",
        "stopped: its keep_until cleared since the approval",
        "stopped: its participant's Zulip ID changed since the approval",
    ],
)  # fmt: skip
def test_a_month_end_row_stopped_after_its_protection_off_hears_of_it(why):
    """Codex round 3 on #1495: a month-end run's row whose protection off ran, cancelled, or
    stopped by its guard, before its teardown, got `guard_stop`'s line alone: no word of the
    protection off. The result appends the sentence to it (`actions.protection_note`), the same
    for every reason, and offers no command: whether `!protect on bob` would reach that VM
    depends on the reason (review rounds 1 to 3), and ORGANIZERS §5.3 says what to do (review
    round 4)."""
    cells = {**dict.fromkeys(STAGES[:6], "ok"), "teardown": why, "bots": "not run"}
    line = after(cells).split("\n")[0]  # a cancelled row's way back follows it (#1238)
    assert line.startswith("- bob stopped before teardown"), line
    assert line.endswith(f" {RAN}") and "!protect" not in line, line


def test_the_result_appends_the_sentence_before_the_way_back():
    """#1484, item 10: bob's protection off ran (exit 0), its record not written, so his row
    stopped there; his line said nothing of it. The result ends his first line with the
    sentence (`actions.protection_note`), before the way back into service, which offers no
    `!protect on` itself. Left part way after it, the same, and after a teardown that failed,
    which may have left the VM there with its protection off (the review's B2), or that exited 0
    with its record not written, which may have ended another VM than the one lifted (Codex on
    8dbca59f)."""
    cells = {**dict.fromkeys(STAGES[:5], "ok"), "protect": runner_mod.UNRECORDED,
             "teardown": "not run", "bots": "not run"}  # fmt: skip
    first, back = after(cells).split("\n")
    assert first == (
        "- bob stopped at protect (`failed: may not be on the audit log`): its VM runs, with idle "
        "stop off, the waker off, its bridge uninstalled. Fix the cause, then send `!retire bob` "
        f"again, or `!retire bob unsynced` to tear it down with its work. {RAN}"
    ), first
    assert back.startswith("  To put it back in service instead: `!waker on bob` (if it was "), back
    assert "protect on" not in back, back
    cells["protect"] = "ok"
    assert after(cells, stopped_row_=False) == (
        f"- bob left before teardown, the run having stopped: its VM runs, synced. Send `!retire "
        f"bob` again. {RAN}"
    )
    for teardown in ("failed: exit 1", runner_mod.UNRECORDED):
        cells["teardown"] = teardown
        assert after(cells) == (
            "- bob stopped at teardown: its VM may be gone. Send `!retire bob` again; if its plan "
            f"finds no VM, `!retire bob unsynced`. {RAN}"
        ), teardown


def test_a_row_whose_start_ran_is_never_said_to_be_as_it_was():
    """#1484, item 12: bob's start ran and his idle stop off failed (without `unsynced`), so his
    row stopped there: "its VM is as it was" was not so if the start started it. Codex round 1
    on #1495: `power.py --start --wait` exits 0 for a VM running already, and the failed step
    may have changed something before it failed, so the line says only that the VM ran after
    its start. Left by a run that stopped after his start, the same. After a failed start, the
    one of every row before the rows may have started it (Codex round 1 on #1631)."""
    cells = {"start": "ok", "idle-stop": "failed: exit 1"}
    said = "its VM was running after its start"
    assert stopped_row(None, "bob", cells).startswith(
        f"- bob stopped at idle-stop (`failed: exit 1`): {said}. Fix the cause"
    )
    cells = {"start": "ok", **dict.fromkeys(STAGES[1:], "not run")}
    left = runner_mod.left_row(None, "bob", cells, list(cells), [])
    assert left == (
        f"- bob left before idle-stop, the run having stopped: {said}. Send `!retire bob` again."
    ), left
    cells = {"start": "failed: exit 1"}
    said = "its VM may have been started with the other rows', and is otherwise as it was"
    assert f": {said}." in stopped_row(None, "bob", cells)


def test_a_row_left_after_its_export_is_sent_again_without_it():
    """#1484, item 13: bob's export ran (`ok`, its archive collected) before the run stopped:
    the `!retire` to send again dropped `export` in `stopped_row`'s line, never in `left_row`'s,
    which would export him a second time. One whose export didn't run keeps it."""
    cells = {**stopped("protect"), "protect": "not run"}
    left = runner_mod.left_row(None, "bob", cells, list(cells), ["export"])
    assert re.findall(r"`(!retire [^`]*)`", left) == ["!retire bob"], left
    cells = {**stopped("export"), "export": "not run"}
    left = runner_mod.left_row(None, "bob", cells, list(cells), ["export"])
    assert re.findall(r"`(!retire [^`]*)`", left) == ["!retire bob export"], left


def test_a_row_with_no_vm_is_never_offered_a_way_back():
    """#1484, item 14: under `unsynced`, bob had no VM at apply, and his waker's removal ran
    before the run stopped. His line offered `!waker on bob` to put back in service a VM there
    isn't. None now, from `left_row` or `stopped_row`."""
    cells = {"start": runner_mod.NO_VM, "idle-stop": runner_mod.NO_VM, "waker": "ok",
             **dict.fromkeys(STAGES[3:], "not run")}  # fmt: skip
    left = runner_mod.left_row(None, "bob", cells, list(cells), ["unsynced"])
    assert left == (
        "- bob left before uninstall, the run having stopped: no VM was found; the waker is off. "
        "Send `!retire bob unsynced` again."
    ), left
    unrecorded = runner_mod.unrecorded(runner_mod.NO_VM)  # its record not written (item 9)
    assert runner_mod._put_back(None, "bob", cells | {"start": unrecorded}) == ""


def test_the_restart_report_never_counts_a_skipped_step_as_done():
    """#1484, item 11: under `unsynced`, bob had no VM at apply, so each step that needs one was
    `skipped: no VM`. The restart report counted those as done and said "Its VM is as those
    steps left it"; it says them skipped, and that no VM was found, cut before his uninstall or
    retired."""
    from types import SimpleNamespace

    no = runner_mod.NO_VM
    cut = {"start": no, "idle-stop": no, "waker": "ok", **dict.fromkeys(STAGES[3:], "not run")}
    done = {**dict.fromkeys(STAGES, no), "waker": "ok", "teardown": "ok", "bots": "ok"}
    ends = {"bob": RowEnd(tuple(cut.items()), False), "carol": RowEnd(tuple(done.items()), True)}
    said = Planning._left(SimpleNamespace(command="!retire bob carol unsynced"), ends)
    assert said.splitlines()[1:] == [
        "- bob: done waker; skipped (no VM) start, idle-stop; not done uninstall, final-sync, "
        "protect, teardown, bots. No VM was found: send `!retire bob unsynced` again.",
        "- carol: retired, no VM found (start, idle-stop, uninstall, final-sync, protect skipped).",
    ]


async def test_a_retire_whose_export_fails_says_how_to_go_on(site, server):
    """#820, through the bot: `!retire bob export` whose export fails stops at it, and the
    line under the table keeps `export`, with the way back into service first."""
    fake(site, "admin/collect_exports.py", 'print("bob: refused"); sys.exit(1)')
    plan = await retire(server, "!retire bob export", "retire 1")
    assert plan.state == FAILED and ran(site, "bob") == [*EVERY[:5], "admin/collect_exports.py"]
    result = posts(site)[-1]
    assert "; bob stopped at export." in result.split("\n", 1)[0]
    assert ("- bob stopped at export (`failed: exit 1`): its VM runs, with idle stop off, the "
            "waker off, its bridge uninstalled. Fix the cause, then send `!retire bob export` "
            "again, or `!retire bob` to end it without the archive.") in result  # fmt: skip
    assert "  If its participant must change what the export refused (ORGANIZERS §5.6), put" in (
        result
    )
    login = "sends `!login` to both bots, before an agent can change it. Then send `!retire bob "
    assert login + "export` again." in result


def test_a_row_the_deadline_stopped_before_its_export_keeps_export():
    """#827's review, B1: on a timeout the steps stop at once, so the row's cells end at the
    one that timed out, with no `export` cell: whether the plan exports is the plan's."""
    cells = {s: "ok" for s in EXPORT_STAGES[:4]} | {"final-sync": "failed: timed out"}
    line = stopped_row(None, "bob", cells, frozenset({"export"}))
    assert line.startswith("- bob stopped at final-sync (`failed: timed out`): its VM runs, ")
    assert re.findall(r"`(!retire [^`]*)`", line) == ["!retire bob export",
                                                     "!retire bob export unsynced"]  # fmt: skip
    assert stopped_row(None, "bob", cells).count("export") == 0  # a plan without it


@pytest.mark.parametrize(
    ("stage", "rollout"), [("waker", False), ("uninstall", False), ("final-sync", True)]
)
def test_every_way_back_says_to_sign_in_again(stage, rollout):
    """#827's review, N1, and #808: the participants sign their VM out before the `!retire`
    (ORGANIZERS §5.2), whether or not it then uninstalled the bridge, so every way back into
    service ends with `!login` to both bots: a rollout's after the uninstall, the waker's and
    idle stop's before it."""
    line = stopped_row(None, "bob", stopped(stage), frozenset({"export"}))
    back = line.split("\n")[1]
    assert back.startswith("  To put it back in service instead: ")
    assert back.endswith("sends `!login` to both bots.") and ("!rollout" in back) is rollout


@pytest.mark.parametrize("stage", ["teardown", "bots"])
def test_a_row_whose_vm_may_be_gone_is_sent_again_with_its_plans_words(stage):
    """#827's review, N3: under `unsynced`, the row is sent again with it, and the `unsynced`
    alternative is not offered twice. A teardown that failed after its protection off may have
    ended its VM, or left it there with its protection off: the sentence states that the
    protection off ran, as #1404 did "if it is still there" (`actions.protection_note`; the review's
    B2). One stopped at its bots, after a teardown on record as `ok`, gets none."""
    line = stopped_row(None, "bob", stopped(stage), frozenset({"export", "unsynced"}))
    assert (
        line == f"- bob stopped at {stage}: its VM may be gone. Send `!retire bob unsynced` again."
    )
    said = RAN if stage == "teardown" else ""
    assert runner_mod.protection_note(stopped(stage)) == said
    line = stopped_row(None, "bob", stopped(stage), frozenset({"export"}))
    assert re.findall(r"`(!retire [^`]*)`", line) == ["!retire bob", "!retire bob unsynced"]


async def test_the_deadline_before_an_export_keeps_export_in_the_advice(site, server, monkeypatch):
    """#827's review, B1, through the bot: `!retire bob export` whose sync hangs until the
    apply's deadline is sent again with `export`."""

    monkeypatch.setattr(actions, "RETIRE_FLOOR_S", 3.0)
    monkeypatch.setattr(actions, "RETIRE_ROW_S", 1.0)
    monkeypatch.setattr(actions, "EXPORT_ROW_S", 0.0)
    fake(site, "admin/final_sync.py", "time.sleep(30)")
    plan = await retire(server, "!retire bob export", "retire 1")
    assert plan.state == FAILED
    assert "admin/collect_exports.py" not in ran(site, "bob")
    result = posts(site)[-1]
    assert ("- bob stopped at final-sync (`failed: timed out`): its VM runs, with idle stop "
            "off, the waker off, its bridge uninstalled. Fix the cause, then send `!retire bob "
            "export` again, or `!retire bob export unsynced` to tear it down with its "
            "work.") in result  # fmt: skip


async def test_the_deadline_in_a_row_stops_every_row_after_it(site, server, monkeypatch):
    """N6 (b): the deadline passes in alice's sync: `timed out`; bob's steps never run and
    nothing is marked for him; alice's uninstall, which exited 0, is."""

    monkeypatch.setattr(actions, "RETIRE_FLOOR_S", 3.0)
    monkeypatch.setattr(actions, "RETIRE_ROW_S", 1.0)
    fake(site, "admin/final_sync.py", "time.sleep(30)")
    plan = await retire(server, "!retire alice bob", "retire 2")
    assert plan.state == FAILED
    end = records(site, "apply_end")[-1]
    assert end["outcome"] == "timed out" and end["rows"]["alice"]["cells"]["final-sync"] == (
        "failed: timed out"
    )
    assert set(end["rows"]["bob"]["cells"].values()) == {"not run"} and ran(site, "bob") == []
    assert posts(site)[-1].startswith(f"⏱ **{plan.name}** · `!retire alice bob`: timed out after ")
    state = server.ledger.workshop("harvard-2026")
    assert set(state.down) == {"alice"} and state.synced == {}


async def test_unsynced_tears_down_a_row_whose_sync_failed_and_says_so(site, server):
    """N6 (c), with N3: torn down, the ledger never marks it synced, the headline names it."""
    (site.tmp / "fail-sync").write_text("bob")
    plan = await retire(server, "!retire bob unsynced", "retire 1 unsynced")
    assert plan.state == DONE and "aws/teardown.py" in ran(site, "bob")
    head = posts(site)[-1].split("\n", 1)[0]
    assert head.endswith(", 1 of 1 rows retired; torn down unsynced: bob (final-sync failed)")
    state = server.ledger.workshop("harvard-2026")
    assert "bob" in state.down and "bob" not in state.synced


async def test_one_plan_mixes_a_row_through_a_failed_sync_and_a_row_with_no_vm(site, server):
    """N6 (d): alice through, bob's sync failing, carol with no VM, under `unsynced`."""
    (site.tmp / "fail-sync").write_text("bob")
    plan = await retire(server, "!retire alice bob carol unsynced", "retire 3 unsynced")
    assert plan.state == DONE
    rows = records(site, "apply_end")[-1]["rows"]
    assert all(rows[r]["retired"] for r in ("alice", "bob", "carol"))
    assert rows["alice"]["cells"]["final-sync"] == "ok"
    assert rows["bob"]["cells"]["final-sync"] == "failed: exit 1"
    assert rows["carol"]["cells"]["final-sync"] == "skipped: no VM"
    head = posts(site)[-1].split("\n", 1)[0]
    assert head.endswith("3 of 3 rows retired; torn down unsynced: bob (final-sync failed)")
    state = server.ledger.workshop("harvard-2026")
    assert set(state.synced) == {"alice"}


async def test_a_failed_protection_stops_its_row(site, server):
    """N6 (e), B1 (b): protect.py exits 1 for a row with a VM: its row stops there, nothing is
    torn down, and its bots stay, `unsynced` or not."""
    fake(site, "aws/protect.py", 'print("alice: FAILED: UnauthorizedOperation"); sys.exit(1)')
    for n, text in enumerate(("!retire alice", "!retire alice unsynced")):
        plan = await retire(server, text, "retire 1" + " unsynced" * n, mid=5000 + n)
        assert plan.state == FAILED
        cells = records(site, "apply_end")[-1]["rows"]["alice"]["cells"]
        stopped = (cells["protect"], cells["teardown"], cells["bots"])
        assert stopped == ("failed: exit 1", "not run", "not run"), cells
    assert "aws/teardown.py" not in ran(site, "alice")


async def test_each_step_names_its_row_in_the_output_and_the_record(site, server):
    """N7: `apply.txt` frames each run with its row, and `apply_end`'s steps name it."""
    plan = await retire(server, "!retire alice", "retire 1")
    end = records(site, "apply_end")[-1]
    prelude = {k: v for k, v in end["steps"][0].items() if k not in ("at", "s")}  # times: #570
    assert prelude == {"script": "aws/power.py", "exit": 0, "ended": ""}  # the prelude
    assert {s.get("row") for s in end["steps"][1:]} == {"alice"}
    saved = (Path(site.paths.state) / end["output"]).read_text()
    assert "── aws/teardown.py for alice\n" in saved
    assert "── aws/teardown.py for alice exited 0\n" in saved
    assert plan.state == DONE


async def test_a_result_too_long_to_show_is_attached_whole(site, server, monkeypatch):
    """N9: a result past Zulip's limit keeps its headline, the reminder and the footer, and
    attaches the whole of it, its table included."""
    monkeypatch.setattr(runner_mod, "RESULT_ROOM", 9990)
    await retire(server, "!retire alice", "retire 1")
    result = posts(site)[-1]
    assert "*Too long to show here: the whole result, its table included: [P-" in result
    (note,) = [line for line in result.split("\n") if line.startswith("*Too long to show here")]
    assert ZULIP_ITALIC.fullmatch(note), note  # #651: Zulip's italics, its link inside
    assert "Remind the participants to revoke their other sessions" in result
    whole = [v.decode() for k, v in site.realm.uploads.items() if k.endswith("-result.txt")]
    assert len(whole) == 1 and "participant  start" in whole[0]


# ------------------------------------------------- the commands that put a row back (round 2)


def test_the_put_back_commands_are_the_fleets_own():
    """Review round 2 of #564: the `!rollout` replays the fleet's `lean-shared`, but none of the
    five a rollout keeps per row, which then keep the row's own (#1147; Codex round 3 on #1153;
    N2 was the fleet's settings whole); the minutes are the ledger's, or the rollout's default,
    60 (N3; #704), named all the same, since the default leaves an idle stop turned off on
    purpose off; the waker is put back for the row, plainly if the fleet's was on, else if it
    was opted in (N4). Then the rollout is given without the minutes too, for a row that wasn't:
    named, they turn idle stop on for a VM that no message wakes (#1484; Codex round 5 on
    #1631). No `!idle-stop` follows a rollout, which leaves a VM it had to start stopped, where
    `!idle-stop` can't connect (Codex round 3 on #1725)."""
    from zab.admin.runner import _put_back

    cells = dict.fromkeys(("start", "idle-stop", "waker", "uninstall"), "ok")
    words = ("steer=off", "multi-party=off", "lean-shared", "idle-stop=45")
    held = replace(FLEET, release="v0.2.2", waker=True, settings=words)
    assert _put_back(held, "bob", cells) == (
        "`!waker on bob`, then `!rollout v0.2.2 bob lean-shared idle-stop=45`"
    )
    assert _put_back(held, "bob", cells | {"uninstall": "not run"}) == (
        "`!waker on bob`, then `!idle-stop 45 bob`"
    )
    opted = "(if it was opted in)"
    # alone, since the waker's own step failed: bob may have been opted out by name (#1725's N1)
    alone = cells | {"waker": "failed: exit 1", "uninstall": "not run"}
    assert _put_back(held, "bob", alone) == f"`!idle-stop 45 bob` {opted}"
    for settings, minutes in ((("steer=off",), 60), (("idle-stop=45",), 45)):
        alone = replace(held, waker=False, settings=settings)
        assert _put_back(alone, "bob", cells) == (
            f"`!waker on bob` {opted}, then `!rollout v0.2.2 bob idle-stop={minutes}` (if it "
            "wasn't opted in, `!rollout v0.2.2 bob`)"
        )
        assert _put_back(alone, "bob", cells | {"uninstall": "not run"}) == (
            f"`!waker on bob` {opted}, then `!idle-stop {minutes} bob` {opted}"
        )
    none = replace(held, waker=False, settings=("idle-stop=0",))
    assert _put_back(none, "bob", cells) == f"`!waker on bob` {opted}, then `!rollout v0.2.2 bob`"
    off = replace(held, settings=("idle-stop=0",))
    assert _put_back(off, "bob", cells) == "`!waker on bob`, then `!rollout v0.2.2 bob`"


def test_the_put_back_rollout_is_at_the_rows_own_release(tmp_path):
    """#1221 (Codex on #1153): the fleet's last rollout of `all` is v0.2.18, and a later one
    gives alice v0.2.23 with `unmentioned=last`, a value v0.2.18's wheel doesn't act on. A
    `!retire` of alice that stops after her uninstall suggested `!rollout v0.2.18 alice`, whose
    plan the row's own setting refuses. It names her own last release, whose plan builds;
    bob, still on the fleet's, is put back at it."""
    from zab.admin.fleet import read_fleet
    from zab.admin.runner import _put_back

    from .botkit import fake_wheel
    from .test_admin_actions import HARVARD
    from .test_admin_kept import WS, both

    wheels = tmp_path / "wheels"
    wheels.mkdir()
    for version in ("0.2.18", "0.2.23"):
        fake_wheel(wheels / f"zulip_agent_bridge-{version}-py3-none-any.whl", faithful=True)
    layout = Layout(wheels=str(wheels), retired=str(tmp_path / "retired-slugs.txt"))
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.18", "all"], ["alice", "bob"], settings={"alice": {}, "bob": {}})
    both(ledger, "P-2", ["v0.2.23", "alice", "unmentioned=last"], ["alice"],
         settings={"alice": {"unmentioned": "last"}})  # fmt: skip
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,ip\nalice,198.51.100.1\nbob,198.51.100.2\n")
    ws = replace(HARVARD, roster=str(roster), out_dir=str(tmp_path))
    config = replace(CONFIG, workshops=(ws, *CONFIG.workshops[1:]))
    ledger.observe({"event": "apply_end", **ApplyEnd(WS, "P-0", "provision zulip", ("all",), 0,
                                                     ("alice", "bob")).fields()})  # fmt: skip
    fleet = replace(read_fleet(config, ws, ledger), waker=True)  # idle stop in the rollout
    assert fleet.release == "v0.2.18"
    cells = {"start": "ok", "idle-stop": "ok", "waker": "ok", "uninstall": "ok",
             "final-sync": "failed: exit 1"}  # fmt: skip
    back = _put_back(fleet, "alice", cells)
    assert back.endswith("then `!rollout v0.2.23 alice idle-stop=60`"), back
    rollout = back.rsplit("`", 2)[-2]
    assert build(command(rollout, fleet), fleet, layout=layout).settings["rows"] == {
        "alice": {"unmentioned": "last"}
    }
    refused = r"v0\.2\.18 can.t give `unmentioned=last` \(named, or kept for alice\)"
    with pytest.raises(ActionError, match=refused):  # what it suggested before
        build(command("!rollout v0.2.18 alice idle-stop=60", fleet), fleet, layout=layout)
    assert _put_back(fleet, "bob", cells).endswith("then `!rollout v0.2.18 bob idle-stop=60`")
    unknown = replace(fleet, releases={})  # no row's release on record: the fleet's, as before
    assert _put_back(unknown, "alice", cells).endswith("`!rollout v0.2.18 alice idle-stop=60`")


async def test_a_vm_away_from_its_address_is_flagged_in_the_plan(site, server):
    """Review round 2 of #564, N1: bob's one VM, tagged exactly, isn't at his roster address:
    the plan says its steps can't reach it (shown, not refused: they would fail, and stop him
    before his teardown)."""
    server.planner.runner.addressed = lambda fleet_, names: {"alice": "i-1"}
    plan = await request(server, "!retire alice bob")
    assert plan.state == PENDING
    shown = posts(site)[-2]
    assert "\nalice: i-1\n" in shown
    assert "\nbob: i-2, not at its roster address 198.51.100.2: its steps can't reach it\n" in shown


async def test_status_all_with_every_row_retired_says_so(site, server):
    """Review of #565, N2: a kept fleet at its month end: no 'nothing selected'."""
    plan = await retire(server, "!retire alice bob carol unsynced", "retire 3 unsynced")
    assert plan.state == DONE
    await status(server, "!status all", mid=5002)
    answer = posts(site)[-1]
    assert answer.startswith("Every row is retired: nothing to read.\n\n*Retired, so left out: ")
    assert all(f"{r} (P-" in answer for r in ("alice", "bob", "carol"))


# ---------------------------------------------- #837: each retire step on the audit log

#: A `!retire`'s row's chain, without `export`.
STAGES = ("start", "idle-stop", "waker", "uninstall", "final-sync", "protect", "teardown", "bots")


def started(site):
    """A server of `site`, as a restart makes one."""
    srv = site.server()

    def found(fleet_, names):
        return {n: site.vms[n] for n in names if n in site.vms}

    srv.planner = Planning(Runner(srv, vms=found, tagged=found))
    return srv


def held(site, script: str, slug: str) -> None:
    """`script`, as the site fakes it, held for a minute for `slug` (not its dry run)."""
    import textwrap

    body = textwrap.dedent(FAKES[script]).format(
        prot=str(site.tmp / "protected"), claimed=str(site.tmp / "claimed")
    )
    hold = f'if not DRY and "{slug}" in sys.argv:\n    time.sleep(60)  # cut here\n'
    fake(site, script, hold + body)


async def until_running(site, slug: str, script: str) -> None:
    import asyncio

    for _ in range(600):
        if script in ran(site, slug):
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{script} never ran for {slug}: {ran(site, slug)}")


async def cut_by_hand(srv, rows: dict[str, int], command: str):
    """A `!retire` as a restart leaves it, its records by hand as the runner writes them: its
    `apply_start` with its rows' chains, then each row's first `rows[row]` steps, `ok`."""
    from zab.admin.plans import APPLYING

    plan = await request(srv, command, mid=5000)
    srv.store.move(plan.id, (PENDING,), APPLYING)
    head = dict(workshop="harvard-2026", plan=plan.name, bot=plan.bot, verb="retire")
    await srv.audit("apply_start", **head, args=list(rows), hash="", targets=list(rows),
                    chains={row: list(STAGES) for row in rows})  # fmt: skip
    for row, n in rows.items():
        for stage in STAGES[:n]:
            await srv.audit("retire_step", **head, row=row, stage=stage, cell="ok")
    return plan


async def test_a_hard_stop_mid_retire_keeps_what_its_rows_did(site, monkeypatch):
    """#837: `!retire alice bob` cut by a hard stop after alice's bots and bob's protection
    off, while bob's teardown runs: its `apply_end` is never written (the process killed:
    `Runner._end` never runs). Each step was on the audit log as it ended (`retire_step`):
    the ledger has alice retired and bob uninstalled and synced, from those records, in this
    process and read back at each start; and the message at the next start says what was
    done to each row and what is left, from the same records."""
    held(site, "aws/teardown.py", "bob")

    async def killed(self, *args, **kwargs):  # the process gone: no `apply_end`, no result
        return False

    srv = started(site)
    await srv.start()
    try:
        plan = await request(srv, "!retire alice bob", mid=5000)
        assert plan.state == PENDING, plan.note
        monkeypatch.setattr(Runner, "_end", killed)
        await approve(srv, plan, sender=DREW, phrase="retire 2", mid=LATE + 5000)
        await until_running(site, "bob", "aws/teardown.py")
        state = srv.ledger.workshop("harvard-2026")
        assert "alice" in state.retired and state.ending()["bob"].counts  # in place, at once
    finally:
        await srv.close()
    monkeypatch.undo()
    assert not [r for r in records(site, "apply_end") if r["plan"] == plan.name]
    steps = [(r["row"], r["stage"], r["cell"]) for r in records(site, "retire_step")]
    assert steps == [("alice", s, "ok") for s in STAGES] + [("bob", s, "ok") for s in STAGES[:6]]
    for _ in range(2):  # the next start, then one after it: the same, said once
        srv = started(site)
        await srv.start()
        try:
            state = srv.ledger.workshop("harvard-2026")
            assert "alice" in state.retired and "bob" not in state.retired
            assert state.ending()["bob"].counts  # his sync, from his own steps
            said = [p for p in posts(site) if p.startswith(f"⏹ {plan.name} was interrupted")]
            assert len(said) == 1, said
            assert "- alice: retired, every step done." in said[0], said[0]
            assert (
                "- bob: done start, idle-stop, waker, uninstall, final-sync, protect; not done "
                "teardown, bots. Its VM may be gone: send `!retire bob` again; if its plan "
                f"finds no VM, `!retire bob unsynced`. {RAN} The VM it was approved for: `i-2`."
            ) in said[0], said[0]  # the VM from the plan's own material (#1484, item 24)
        finally:
            await srv.close()
    assert len([r for r in records(site, "interrupted") if r["plan"] == plan.name]) == 1


async def test_a_stop_of_the_service_after_a_teardown_says_what_ends_the_bots(site, monkeypatch):
    """Codex round 4 on #849: a stop of the service (its `apply_end` written, `interrupted`)
    after bob's teardown, while his bots step runs. At the next start the message gives
    `!retire bob unsynced`, his VM being gone, and the ledger has him uninstalled and synced,
    not retired."""
    held(site, "admin/zulip_provision.py", "bob")
    srv = started(site)
    await srv.start()
    try:
        plan = await request(srv, "!retire bob", mid=5000)
        await approve(srv, plan, sender=DREW, phrase="retire 1", mid=LATE + 5000)
        await until_running(site, "bob", "admin/zulip_provision.py")
    finally:
        await srv.close()  # as `systemctl stop`: the run writes its `apply_end`
    (end,) = [r for r in records(site, "apply_end") if r["plan"] == plan.name]
    assert end["outcome"] == "interrupted"
    srv = started(site)
    await srv.start()
    try:
        state = srv.ledger.workshop("harvard-2026")
        assert "bob" not in state.retired and state.ending()["bob"].counts
        said = next(p for p in posts(site) if p.startswith(f"⏹ {plan.name} was interrupted"))
        assert (
            "- bob: done start, idle-stop, waker, uninstall, final-sync, protect, teardown; not "
            "done bots. Its VM is gone: `!retire bob unsynced` ends its bots."
        ) in said, said
    finally:
        await srv.close()


def test_an_interrupted_retire_says_what_is_left_of_each_row():
    """#837's message: a row retired; one whose teardown ran, its VM gone, for `!retire …
    unsynced`; one stopped before it, for the same `!retire` again, with the plan's words; one
    cut or failed at its teardown, whose VM may be gone, after a failure `unsynced` tolerated
    too, with the sentence that its protection off ran, where #1404 gave "if it is still there"
    (`actions.protection_note`; the review's B2); one retired `unsynced` after a failed sync, as
    the result says it; one with no VM found; one whose archive is in, sent again without
    `export` (#820), whose protection off the restart may have cut: "may have run"; and one
    whose teardown exited 0 with its record not written, which may have ended another VM than
    the one lifted (Codex on 8dbca59f)."""
    from types import SimpleNamespace

    def end(cells, retired=False):
        return RowEnd(tuple(cells.items()), retired)

    def chain(stages, *done, **cells):
        out = {s: "ok" if s in done else "not run" for s in stages}
        return out | {s.replace("_", "-"): c for s, c in cells.items()}

    ends = {
        "alice": end(dict.fromkeys(STAGES, "ok"), True),
        "bob": end(chain(STAGES, *STAGES[:7])),
        "carol": end(chain(STAGES, *STAGES[:2])),
        "dave": end(chain(STAGES, *STAGES[:6], teardown="failed: exit 1")),
        "erin": end({**dict.fromkeys(STAGES, "ok"), "final-sync": "failed: exit 1"}, True),
        "frank": end(chain(STAGES, *STAGES[:4], "protect", final_sync="failed: exit 1")),
        "gail": end(chain(STAGES, start="failed: no VM")),
        "hank": end(chain(EXPORT_STAGES, *EXPORT_STAGES[:6])),
        "ivan": end(chain(STAGES, *STAGES[:6], teardown=runner_mod.UNRECORDED)),
    }
    said = Planning._left(SimpleNamespace(command="!retire alice bob carol export"), ends)
    assert said.splitlines() == [
        "What it did to each row:",
        "- alice: retired, every step done.",
        "- bob: done start, idle-stop, waker, uninstall, final-sync, protect, teardown; not done "
        "bots. Its VM is gone: `!retire bob unsynced` ends its bots.",
        "- carol: done start, idle-stop; not done waker, uninstall, final-sync, protect, "
        "teardown, bots. Its VM is as those steps left it: send `!retire carol export` again.",
        "- dave: done start, idle-stop, waker, uninstall, final-sync, protect; failed teardown; "
        "not done bots. Its VM may be gone: send `!retire dave export` again; if its plan finds "
        f"no VM, `!retire dave unsynced`. {RAN}",
        "- erin: retired, torn down unsynced (final-sync failed).",
        "- frank: done start, idle-stop, waker, uninstall, protect; failed final-sync; not done "
        "teardown, bots. Its VM may be gone: send `!retire frank export` again; if its plan "
        f"finds no VM, `!retire frank unsynced`. {RAN}",
        "- gail: done nothing; failed start; not done idle-stop, waker, uninstall, final-sync, "
        "protect, teardown, bots. Its VM may be gone: send `!retire gail export` again; if "
        "its plan finds no VM, `!retire gail unsynced`.",
        "- hank: done start, idle-stop, waker, uninstall, final-sync, export; not done protect, "
        f"teardown, bots. Its VM is as those steps left it: send `!retire hank` again. {MAY}",
        "- ivan: done start, idle-stop, waker, uninstall, final-sync, protect; failed teardown; "
        "not done bots. Its VM may be gone: send `!retire ivan export` again; if its plan finds "
        f"no VM, `!retire ivan unsynced`. {RAN}",
    ]


@pytest.mark.parametrize(
    ("sync", "said"), [("failed: timed out", ""), ("failed: exit 1", f" {MAY}")]
)
def test_the_restart_report_never_says_a_step_after_a_timeout_may_have_run(sync, said):
    """Codex round 4 on #1495: under `unsynced`, bob's sync is on record `failed: timed out`
    when a restart cuts the run before its `apply_end`. A timeout stops the whole apply
    (`Runner._steps` breaks on `ran.ended`), so his protection off never started: no "may have
    run". A failure `unsynced` tolerates goes on to it, which the restart may have cut."""
    from types import SimpleNamespace

    cells = {**dict.fromkeys(STAGES[:4], "ok"), "final-sync": sync,
             **dict.fromkeys(STAGES[5:], "not run")}  # fmt: skip
    ends = {"bob": RowEnd(tuple(cells.items()), False)}
    lines = Planning._left(SimpleNamespace(command="!retire bob unsynced"), ends).splitlines()
    assert lines[1] == (
        f"- bob: done start, idle-stop, waker, uninstall; failed final-sync; not done protect, "
        f"teardown, bots. Its VM is as those steps left it: send `!retire bob unsynced` again."
        f"{said}"
    ), lines[1]


def test_the_restart_report_says_where_a_guard_stopped_a_row():
    """#1484: bob's guard stopped him before his teardown, on record, before a restart cut the
    run at another row: his teardown is said stopped, neither done nor failed. Carol's, before
    her protection off, never counts it as one the restart may have cut."""
    from types import SimpleNamespace

    halt = "stopped: its VM changed (i-2 → none)"
    ends = {row: RowEnd(tuple({**dict.fromkeys(STAGES[:n], "ok"), STAGES[n]: halt,
                               **dict.fromkeys(STAGES[n + 1:], "not run")}.items()), False)
            for row, n in (("bob", 6), ("carol", 5))}  # fmt: skip
    vms = {"bob": "i-2", "carol": "i-3"}
    said = Planning._left(SimpleNamespace(command="!retire bob carol"), ends, vms).splitlines()
    assert said[1:] == [
        "- bob: done start, idle-stop, waker, uninstall, final-sync, protect; stopped before "
        "teardown (its VM changed (i-2 → none)); not done bots. Its VM may be gone: send "
        "`!retire bob` again; if its plan finds no VM, `!retire bob unsynced`. "
        f"{RAN} The VM it was approved for: `i-2`.",
        "- carol: done start, idle-stop, waker, uninstall, final-sync; stopped before protect "
        "(its VM changed (i-2 → none)); not done teardown, bots. Its VM is as those steps left "
        "it: send `!retire carol` again.",
    ]


@pytest.mark.parametrize("material", [None, "", "[]", "{}", '{"tagged": []}'])
def test_a_plan_whose_approved_vms_cant_be_read_names_none(material):
    """#1484, item 24: no table, no JSON, or none of the plan's: the restart report still says
    what the steps did, and names no VM."""
    import sqlite3

    db = sqlite3.connect(":memory:")
    if material is not None:
        db.executescript(runner_mod._MATERIAL)
        db.execute("INSERT INTO plan_material (plan, material) VALUES (7, ?)", (material,))
    assert planning.approved_vms(db, 7) == {} and planning.noted_vm(RAN, "") == RAN
    assert planning.noted_vm("", "i-2") == ""
    db.close()


def test_the_restart_report_keeps_a_recorded_teardown_refusal():
    """Codex round 3 on #1424, point 2: alice's teardown was refused before any termination, on
    record (`failed: nothing terminated`), before a restart cut the run at bob's: her line says
    that her VM is still there, never "may be gone", nor `unsynced`, then the one sentence on her
    protection off, with `!protect on` (#1484). Bob's, whose protection off
    never ran (no VM), has none."""
    from types import SimpleNamespace

    kept = f"failed: {runner_mod.KEPT_CELL}"
    ends = {
        "alice": RowEnd(tuple({**dict.fromkeys(STAGES[:6], "ok"), "teardown": kept,
                               "bots": "not run"}.items()), False),
        "bob": RowEnd(tuple({**dict.fromkeys(STAGES[:5], "ok"), "protect": "skipped: no VM",
                             "teardown": kept, "bots": "not run"}.items()), False),
    }  # fmt: skip
    said = Planning._left(SimpleNamespace(command="!retire alice bob"), ends).splitlines()
    assert said[1] == (
        "- alice: done start, idle-stop, waker, uninstall, final-sync, protect; failed teardown; "
        "not done bots. Nothing was terminated, so its VM is still there: fix the cause, then "
        f"send `!retire alice` again. {RAN}"
    )
    assert said[2].endswith(
        "Nothing was terminated, so its VM is still there: fix the cause, then send `!retire bob` "
        "again."
    ), said[2]


async def test_a_cut_retire_whose_interrupted_record_fails_is_right_in_the_ledger(
    site, monkeypatch
):
    """Codex round 1 on #849, against this design: the `interrupted` record of a cut `!retire`
    fails at the start that marks it. Its rows' facts are on the log already, its steps' own:
    alice is retired there and at the next start, and the message is posted once, at the
    first."""
    srv = started(site)
    await srv.start()
    try:
        plan = await cut_by_hand(srv, {"alice": 8, "bob": 6}, "!retire alice bob")
    finally:
        await srv.close()
    srv = started(site)
    real = srv.audit

    async def refused(event, **fields):
        if event == "interrupted":
            raise OSError("no space left on the device")
        return await real(event, **fields)

    monkeypatch.setattr(srv, "audit", refused)
    await srv.start()  # the record can't be written: the start goes on
    monkeypatch.undo()
    try:
        assert "alice" in srv.ledger.workshop("harvard-2026").retired
        said = [p for p in posts(site) if p.startswith(f"⏹ {plan.name} was interrupted")]
        assert len(said) == 1 and "- alice: retired, every step done." in said[0], said
    finally:
        await srv.close()
    srv = started(site)
    await srv.start()
    try:
        state = srv.ledger.workshop("harvard-2026")
        assert "alice" in state.retired and "bob" not in state.retired
        assert len([p for p in posts(site) if p.startswith(f"⏹ {plan.name}")]) == 1
    finally:
        await srv.close()


async def test_later_plans_win_over_a_cut_retire_by_the_logs_order(site):
    """Codex round 2 on #849 and its reviewer's probe, against this design: a cut `!retire
    alice bob` (alice every step done, bob through his protection off); then a `!launch` of
    alice and a `!rollout` naming bob. Their records come after the steps': alice is in
    service, and bob has no uninstall or sync, so a plain `!teardown bob` would be refused;
    and the same read back from the log."""
    srv = started(site)
    await srv.start()
    try:
        plan = await cut_by_hand(srv, {"alice": 8, "bob": 6}, "!retire alice bob")
    finally:
        await srv.close()
    srv = started(site)
    await srv.start()
    try:
        for n, (verb, rows) in enumerate((("launch", ["alice"]), ("rollout", ["bob"]))):
            later = dict(workshop="harvard-2026", plan=f"P-{90 + n}", bot=plan.bot, verb=verb,
                         args=rows, targets=rows)  # fmt: skip
            await srv.audit("apply_start", **later, hash="")
            await srv.audit("apply_end", **later, exit=0, outcome="done")
        state = srv.ledger.workshop("harvard-2026")
        assert "alice" not in state.retired and "bob" not in state.ending()
    finally:
        await srv.close()
    srv = started(site)
    await srv.start()
    try:
        state = srv.ledger.workshop("harvard-2026")
        assert "alice" not in state.retired and "bob" not in state.ending()
    finally:
        await srv.close()


async def test_a_retire_whose_end_could_not_be_written_keeps_what_it_did(site, server, monkeypatch):
    """Codex round 3 on #849, against this design: `!retire alice` runs every step, but its
    `apply_end` can't be written. Its steps were on the log as they ended: alice is retired
    at once, and at the next start, with no message of an interruption, since none came."""
    real, failing = server.audit, [True]

    async def audit(event, **fields):
        if event == "apply_end" and fields.get("verb") == "retire" and failing[0]:
            failing[0] = False
            raise OSError("no space left on the device")
        return await real(event, **fields)

    monkeypatch.setattr(server, "audit", audit)
    plan = await retire(server, "!retire alice", "retire 1")
    assert plan.state == DONE
    assert "alice" in server.ledger.workshop("harvard-2026").retired
    await server.close()
    srv = started(site)
    await srv.start()
    try:
        assert "alice" in srv.ledger.workshop("harvard-2026").retired
        assert not [p for p in posts(site) if p.startswith(f"⏹ {plan.name}")]
    finally:
        await srv.close()


async def test_a_step_whose_record_cant_be_written_stops_the_retire(site, server, monkeypatch):
    """#837: a `retire_step` record that can't be written stops the apply, as an
    `apply_start` that can't does: nothing more runs without its record."""
    real = server.audit

    async def audit(event, **fields):
        if event == "retire_step" and fields.get("stage") == "uninstall":
            raise OSError("no space left on the device")
        return await real(event, **fields)

    monkeypatch.setattr(server, "audit", audit)
    plan = await retire(server, "!retire alice", "retire 1")
    assert plan.state == FAILED
    assert ran(site, "alice") == EVERY[:4]  # its uninstall ran; nothing after it
    result = next(p for p in posts(site) if p.startswith(f"❌ **{plan.name}**"))
    assert "a step's record can't be written to the audit log" in result, result


async def test_a_long_interrupted_retire_attaches_what_it_did_to_each_row(site):
    """Codex round 1 on #849's rework: a cut `!retire` of 100 rows, 60 of them three steps
    in and 40 never reached. Its message would be past Zulip's 10,000 characters, which would
    cut whole rows' lines for good: it says how many rows are retired and which are left,
    keeps its footer, and attaches the whole report, the 40 rows never reached on one line."""
    rows = [f"r{n:02d}" for n in range(100)]
    srv = started(site)
    await srv.start()
    try:
        plan = await cut_by_hand(srv, {}, "!retire alice bob")
        head = dict(workshop="harvard-2026", plan=plan.name, bot=plan.bot, verb="retire")
        await srv.audit("apply_start", **head, args=rows, hash="", targets=rows,
                        chains={row: list(STAGES) for row in rows})  # fmt: skip
        for row in rows[:60]:
            for stage in STAGES[:3]:
                await srv.audit("retire_step", **head, row=row, stage=stage, cell="ok")
    finally:
        await srv.close()
    srv = started(site)
    await srv.start()
    try:
        said = next(p for p in posts(site) if p.startswith(f"⏹ {plan.name} was interrupted"))
        assert len(said) < 10000 - runner_mod.RESULT_ROOM, len(said)
        assert said.splitlines()[:2] == [
            f"⏹ {plan.name} was interrupted by a restart of the bots: nothing resumes on its own.",
            "0 of 100 rows retired; left: r00, r01, r02, r03, r04 and 95 more.",
        ], said[:300]
        assert f"too long to show here: [{plan.name}-interrupted.txt](" in said
        assert said.splitlines()[-1].startswith("`audit #")  # its footer kept
        (whole,) = [v.decode() for k, v in site.realm.uploads.items()
                    if k.endswith(f"{plan.name}-interrupted.txt")]  # fmt: skip
        assert len(whole) > 10000 - planning.REPORT_ROOM  # past what one message keeps
        assert all(f"- {row}: done start, idle-stop, waker; not done uninstall" in whole
                   for row in rows[:60])  # fmt: skip
        assert f"- not started: {', '.join(rows[60:])}. Send `!retire {' '.join(rows[60:])}` " \
               "again." in whole  # fmt: skip
    finally:
        await srv.close()


async def test_a_log_that_breaks_mid_retire_counts_what_is_on_record(site, server, monkeypatch):
    """#849's review of the rework, N1 and N2: the audit log breaks at bob's bots step, so
    neither its `retire_step` record nor the `apply_end` is written. The result counts what
    is on record, as the ledger has it: bob is not retired, and his line gives `!retire bob
    unsynced` for once the log is fixed."""
    real, broken = server.audit, [False]

    async def audit(event, **fields):
        if event == "retire_step" and (fields.get("row"), fields.get("stage")) == ("bob", "bots"):
            broken[0] = True
        if broken[0]:
            raise OSError("no space left on the device")
        return await real(event, **fields)

    monkeypatch.setattr(server, "audit", audit)
    plan = await retire(server, "!retire alice bob", "retire 2")
    assert plan.state == FAILED
    held = server.ledger.workshop("harvard-2026")
    assert "alice" in held.retired and "bob" not in held.retired
    result = next(p for p in posts(site) if p.startswith(f"❌ **{plan.name}**"))
    assert "; 1 of 2 rows retired; bob stopped at bots" in result.split("\n")[0], result[:200]
    assert "`!retire bob unsynced`" in result, result
    assert "failed: may not be on the audit log" in result  # it may have landed (#855)
    assert "⚠ `apply_end` was not written to the audit log" in result


async def test_a_retire_stopped_by_its_log_says_what_to_send_for_the_rows_left(
    site, server, monkeypatch
):
    """N2: a step record that can't be written at alice's uninstall stops `!retire alice
    bob` before bob: the result says to send it again for him."""
    real = server.audit

    async def audit(event, **fields):
        if event == "retire_step" and fields.get("stage") == "uninstall":
            raise OSError("no space left on the device")
        return await real(event, **fields)

    monkeypatch.setattr(server, "audit", audit)
    plan = await retire(server, "!retire alice bob", "retire 2")
    assert not ran(site, "bob")
    result = next(p for p in posts(site) if p.startswith(f"❌ **{plan.name}**"))
    assert "- not reached: bob. Send `!retire bob` again." in result, result


def test_a_step_that_ran_unrecorded_counts_as_run_in_its_line():
    """#855, from #849's review: bob's uninstall ran, but its record may not be on the log.
    His line counts it as run: his VM runs with his bridge uninstalled, and the way back into
    service begins with the `!rollout` that puts it back."""
    cells = {"start": "ok", "idle-stop": "ok", "waker": "ok",
             "uninstall": runner_mod.UNRECORDED, "final-sync": "not run", "protect": "not run",
             "teardown": "not run", "bots": "not run"}  # fmt: skip
    line = stopped_row(None, "bob", cells)
    assert line.startswith(
        "- bob stopped at uninstall (`failed: may not be on the audit log`): its VM runs, with "
        "idle stop off, the waker off, its bridge uninstalled"
    ), line
    assert "`!rollout <release> bob" in line, line


async def test_a_long_report_whose_attachment_fails_keeps_its_summary(site, monkeypatch):
    """#855, from #849's review: the long report's attachment fails: the message keeps how
    many rows are retired and which are left, then the whole lines that fit."""
    rows = [f"r{n:02d}" for n in range(100)]
    srv = started(site)
    await srv.start()
    try:
        plan = await cut_by_hand(srv, {}, "!retire alice bob")
        head = dict(workshop="harvard-2026", plan=plan.name, bot=plan.bot, verb="retire")
        await srv.audit("apply_start", **head, args=rows, hash="", targets=rows,
                        chains={row: list(STAGES) for row in rows})  # fmt: skip
        for row in rows:
            for stage in STAGES[:3]:
                await srv.audit("retire_step", **head, row=row, stage=stage, cell="ok")
    finally:
        await srv.close()

    async def failed(self, bot, name, text):
        return None

    monkeypatch.setattr(Planning, "_attach", failed)
    srv = started(site)
    await srv.start()
    try:
        said = next(p for p in posts(site) if p.startswith(f"⏹ {plan.name} was interrupted"))
        lines = said.splitlines()
        assert lines[1] == "0 of 100 rows retired; left: r00, r01, r02, r03, r04 and 95 more."
        assert lines[2].startswith("- r00: done start, idle-stop, waker; not done uninstall")
        assert lines[-2].endswith("more lines: the attachment failed.*"), lines[-2]
        assert len(said) < 10000
    finally:
        await srv.close()


@pytest.mark.parametrize("outcome", ["exited 0", "failed"])
async def test_an_unrecorded_step_counts_as_run_only_when_it_exited_0(
    site, server, monkeypatch, outcome
):
    """Codex round 1 on #860: bob's waker step's record can't be written. If the step exited
    0, it ran: his line says the waker is off, and his way back puts it on; if it failed, it
    changed nothing: his line says neither, and keeps its own failure."""
    if outcome == "failed":
        fake(site, "admin/push_waker.py", 'import sys\nprint("refused")\nsys.exit(1)\n')
    real = server.audit

    async def audit(event, **fields):
        if event == "retire_step" and fields.get("stage") == "waker":
            raise OSError("no space left on the device")
        return await real(event, **fields)

    monkeypatch.setattr(server, "audit", audit)
    plan = await retire(server, "!retire bob", "retire 1")
    result = next(p for p in posts(site) if p.startswith(f"❌ **{plan.name}**"))
    lines = result.splitlines()
    at = next(n for n, x in enumerate(lines) if x.startswith("- bob stopped at waker"))
    line = " ".join(lines[at : at + 2])  # and its way back into service, under it
    if outcome == "exited 0":
        assert "(`failed: may not be on the audit log`): its VM runs, with idle stop off, the " \
               "waker off" in line, line  # fmt: skip
        assert "`!waker on bob`" in line, line
    else:
        assert "(`failed: exit 1, may not be on the audit log`): its VM runs, with idle stop " \
               "off." in line, line  # fmt: skip
        assert "waker off" not in line and "`!waker on bob`" not in line, line
    assert runner_mod.unrecorded("skipped: no VM") == (
        "failed: skipped: no VM, may not be on the audit log"
    )


def test_a_gone_repository_keeps_its_line_when_its_record_may_be_lost():
    """#860's review, N4: final_sync.py's repository-gone outcome keeps its own line under the
    result when the step's record may not be on the audit log."""
    cells = {**dict.fromkeys(STAGES[:4], "ok"),
             "final-sync": runner_mod.unrecorded(f"failed: {runner_mod.GONE_CELL}"),
             **dict.fromkeys(STAGES[5:], "not run")}  # fmt: skip
    line = stopped_row(None, "bob", cells)
    assert "no longer exists here: the participant deleted or transferred it" in line, line


#: A fake `aws` for ADMIN.md §3.3's stray-VM block, answering as EC2 does (#1412's review, N3).
#: `describe-instances` for the instance ID (`--query …InstanceId`) gives the instance passed when
#: the stray's tags (`FAKE_W`, `FAKE_XP`) meet every tag filter given, as EC2 reads one: a comma
#: list of values, each matched whole, with `*` and `?` wildcards; a tag with no filter matches
#: anything. It doesn't refuse a malformed instance ID, as EC2 would: the block's own check is
#: what stops one. An unknown instance (`FAKE_XP` unset) is EC2's error. The other query gives
#: the stray's address. Every change is logged.
FAKE_AWS = r"""#!/bin/sh
set -f
matches() {  # a value, then a filter's values: EC2's comma list of patterns
  value=$1 old=$IFS IFS=,
  for pattern in $2; do
    IFS=$old
    case "$value" in $pattern) return 0 ;; esac
  done
  IFS=$old
  return 1
}
case "$2" in
  describe-instances)
    if [ -z "${FAKE_XP+set}" ]; then
      echo "An error occurred (InvalidInstanceID.NotFound) when calling the DescribeInstances" \
        "operation" >&2
      exit 254
    fi
    case "$*" in
      *InstanceId*)
        id= w= p= hw= hp=
        while [ $# -gt 0 ]; do
          case "$1" in
            --instance-ids) id=$2; shift ;;
            Name=tag:workshop,Values=*) w=${1#Name=tag:workshop,Values=}; hw=1 ;;
            Name=tag:participant,Values=*) p=${1#Name=tag:participant,Values=}; hp=1 ;;
          esac
          shift
        done
        if { [ -z "$hw" ] || matches "$FAKE_W" "$w"; } \
           && { [ -z "$hp" ] || matches "$FAKE_XP" "$p"; }; then
          printf '%s\n' "$id"
        fi ;;
      *) printf '%s\n' "$FAKE_XIP" ;;
    esac ;;
  describe-instance-attribute) echo False ;;
  modify-instance-attribute) echo "unprotect" >> "$FAKE_LOG" ;;
  terminate-instances) echo "terminate" >> "$FAKE_LOG"; echo shutting-down ;;
  wait) ;;
esac
"""


#: The first line of that block, which the deployer fills in with the row's slug (#1412).
SLUG_LINE = "SLUG=<the row's slug, exactly as !roster show <slug> prints it>"


def stray_block(slug: str) -> str:
    """ADMIN.md §3.3, "A row with two VMs": the block that ends the stray, as a deployer pastes
    it, with `slug` in place of its `SLUG` line's placeholder."""
    text = (Path(__file__).parents[2] / "docs/ADMIN.md").read_text()
    start = text.index(f"     ```sh\n     {SLUG_LINE}\n")
    end = text.index("     ```\n", start + 10)
    lines = [line[5:] for line in text[start:end].splitlines()[1:]]
    assert lines[0] == SLUG_LINE
    return "\n".join([f"SLUG='{slug}'", *lines[1:]]) + "\n"


@pytest.mark.parametrize(
    ("slug", "inst", "xp", "xip", "ends", "more"),
    [
        # not the row's instance: its address plays no part
        ("alice", "i-0a0a0a0a", "alice", "198.51.100.9", True, {}),
        ("alice", "i-0b0b0b0b", "alice", "198.51.100.9", False, {}),  # the row's own, at a new ip
        ("alice", "", "alice", "203.0.113.4", False, {}),  # no instance: X at the row's address
        ("alice", "", "alice", "198.51.100.9", True, {}),  # no instance: elsewhere, the stray
        ("alice", "i-0a0a0a0a", "bob", "198.51.100.9", False, {}),  # X another participant's
        # tags EC2's filter matches whole, which a shell's read of text would cut (Codex rounds 1
        # to 3): a blank, a tab, a trailing newline
        ("alice", "i-0a0a0a0a", "alice backup", "198.51.100.9", False, {}),
        ("alice", "i-0a0a0a0a", "alice\tbackup", "198.51.100.9", False, {}),
        ("alice", "i-0a0a0a0a", "alice\n", "198.51.100.9", False, {}),
        ("alice", "i-0a0a0a0a", None, "198.51.100.9", False, {}),  # X no VM: EC2's error
        ("alice", "i-0a0a0a0", "alice", "198.51.100.9", False, {}),  # INST mistyped: no instance ID
        ("a*", "i-0a0a0a0a", "alice", "198.51.100.9", False, {}),  # a wildcard SLUG: no lookup
        ("", "i-0a0a0a0a", "", "198.51.100.9", False, {}),  # SLUG left empty
        # each stops only by one check of the block (#1412's review, N3): X another workshop's VM
        # (the workshop filter), a wildcard W (its name check), an X in capitals (its ID check)
        ("alice", "i-0a0a0a0a", "alice", "198.51.100.9", False, {"FAKE_W": "w2"}),
        ("alice", "i-0a0a0a0a", "alice", "198.51.100.9", False, {"W": "'*'"}),
        ("alice", "i-0a0a0a0a", "alice", "198.51.100.9", False, {"X": "i-0B0B0B0B"}),
        # #1463, item 7: the row's own VM's ID in capitals as `INST` is refused by its form, also
        # in a shell with `nocasematch` on, which the block turns off; and a digit that a UTF-8
        # locale's `[0-9]` takes, by the set spelled out (Codex on #1451, 7570251555)
        ("alice", "I-0B0B0B0B", "alice", "198.51.100.9", False, {}),
        ("alice", "I-0B0B0B0B", "alice", "198.51.100.9", False, {"shopt": "nocasematch"}),
        ("alice", "i-0b0b0b0²", "alice", "198.51.100.9", False, {"LC_ALL": "en_US.UTF-8"}),
    ],
)
def test_the_stray_vm_block_never_ends_the_rows_own_vm(tmp_path, slug, inst, xp, xip, ends, more):
    """The review of #1311 (N5) and of #1327: once a row is named by its instance (#917), its
    VM's address changes at each start, and `XIP != IP` alone could let a mistyped `X` end it.
    The block of ADMIN.md §3.3 checks `X` against the row's `instance` when it has one, and
    against its address only for a row without one; run here, as pasted, with a fake `aws`.
    It also requires `X` to be a VM of the workshop tagged with the row's slug, which the block
    sets itself, by EC2's exact filters (`SLUG` and `W` names, `X` and `INST` instance IDs), so
    that a slip can't end another participant's VM or let the row's own pass for the stray
    (#1412, item 3; the form chosen after Codex's round 3). The deployer's shell may have
    `nocasematch` on, or a UTF-8 locale (#1463, item 7)."""
    import subprocess

    if "LC_ALL" in more and not _widens(more["LC_ALL"]):
        pytest.skip(f"bash's [0-9] takes no other digit under {more['LC_ALL']} here")

    # the row's cells from `!roster show <slug>`, whose table has them too (#1408), and the
    # address fallback for a row without one alone (Codex round 9 on #1327)
    text = (Path(__file__).parents[2] / "docs/ADMIN.md").read_text()
    recipe = text[text.index("  3. **A row with two VMs**") : text.index(SLUG_LINE)]
    assert "`INST` and `IP` the row's `instance` and `ip` as `!roster show <slug>` prints" in recipe
    assert "Leave `INST` empty only when that row has no `instance`" in recipe
    assert "`!roster show`'s table has the `instance` column too" in recipe
    assert "INST=<the row's instance, from !roster show <slug>" in recipe
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "aws").write_text(FAKE_AWS)
    (bin_dir / "aws").chmod(0o755)
    log = tmp_path / "aws.log"
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "FAKE_W": more.get("FAKE_W", "w"),
           "FAKE_XIP": xip, "FAKE_LOG": str(log)}  # fmt: skip
    env |= {"FAKE_XP": xp} if xp is not None else {}
    env |= {"LC_ALL": more["LC_ALL"]} if "LC_ALL" in more else {}
    w, x = more.get("W", "w"), more.get("X", "i-0b0b0b0b")
    head = f"shopt -s {more['shopt']}\n" if "shopt" in more else ""
    head += f"P=p R=r W={w} X={x} INST={inst} IP=203.0.113.4 ST='completed 100%'\n"
    script = head + stray_block(slug)
    done = subprocess.run(["bash", "-c", script], env=env, capture_output=True,  # noqa: S603, S607
                          text=True, timeout=30, check=False)  # fmt: skip
    assert done.returncode == 0, done.stderr
    changed = log.read_text().split() if log.exists() else []
    if ends:
        assert changed == ["unprotect", "terminate"] and "terminated" in done.stdout
    else:
        assert not changed and done.stdout.startswith("stop, nothing done:"), done.stdout


def _widens(locale: str) -> bool:
    """Whether bash's `[0-9]` takes `²` under `locale` on this machine: the premise of the
    stray block's case in that locale (#1463, item 7)."""
    import subprocess

    done = subprocess.run(["bash", "-c", "[[ ² =~ ^[0-9]$ ]]"], capture_output=True,  # noqa: S607
                          env={"PATH": "/usr/bin:/bin", "LC_ALL": locale}, check=False)  # fmt: skip
    return done.returncode == 0


def test_the_stray_vm_blocks_sets_are_spelled_out_and_case_exact():
    """#1463, item 7 (Codex on #1451, 7570251555): under a UTF-8 locale bash's `[0-9a-f]` takes
    `²` and its `[a-z0-9-]` takes `é`, and `nocasematch` would let an upper-case `INST` pass for
    an instance ID. So the block's sets are spelled out, as BOOTSTRAP §13.3's spares block has
    them, and it turns `nocasematch` off before its first check. Read from the block, so in any
    locale; the cases above run it."""
    lines = stray_block("alice").splitlines()
    forms = {
        name: value.split()[0]
        for line in lines
        for name, _, value in [line.partition("=")]
        if name in ("NAMEFORM", "IDFORM")
    }
    assert forms == {
        "NAMEFORM": "'^[abcdefghijklmnopqrstuvwxyz0123456789-]+$'",
        "IDFORM": "'^i-[0123456789abcdef]{8}([0123456789abcdef]{9})?$'",
    }
    first = next(n for n, line in enumerate(lines) if "[[" in line)
    assert "shopt -u nocasematch" in [line.partition("#")[0].strip() for line in lines[:first]]

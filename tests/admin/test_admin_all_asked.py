"""What a rollout of `all` records as the workshop's settings (#1559, option BE of the case table
of Dec 23, comment 7987619190): a setting it leaves unnamed, which every row it reached has alike,
is the workshop's as before where `all` left no row out; where it left one out, only if the last
rollout of `all` to name that setting asked for that value, and the workshop's is never cleared.
And what its plan then says of the values so held back (`kept.not_passed_on`; the maintainer's
answer of Dec 23, comment 7995956098).

`TABLE` has the case table's rows, by its numbers, each played through the real `actions.build`
and the runner's own fields into the ledger, twice: as today's runner records them, and without
`left_out`, as the runner before #1559 did, which must read as it always has. Then the rows that
matter most through the real `Runner` on the fakes."""

import contextlib
import dataclasses
import re
from pathlib import Path

import pytest

from zab.admin import kept
from zab.admin.actions import ActionError, Live, Row, adoption_check, build, digests, plan_hash
from zab.admin.fleet import ApplyEnd, Ledger
from zab.admin.fleetwide import build_fleetwide
from zab.admin.plans import DONE, FAILED
from zab.admin.runner import _left_out, _new_vms, _settings

from .botkit import ADMINS_CH, DREW, GLOBAL, fake_wheel
from .test_admin_actions import FLEET, OTHER, command, layout
from .test_admin_fleetwide import STATUS, ask, by_workshop, every
from .test_admin_kept import WS, both, fleet_of
from .test_admin_kept_runner import rolled, wheel
from .test_admin_runner import approve, fake, posts, records, server, settle, site, status

__all__ = ["layout", "server", "site"]  # fixtures, used by name

ABC = {"alice": "vm", "bob": "vm", "carol": "vm"}
NEW = {"new": "none"}  # a row never rolled out, with no VM
OFF, META = "multi-party=off", "raw-log=meta"
FAILED_OFF = f"fail: all {OFF}"

#: The table's row: its rows and their states; what happens; the workshop's record on a log from
#: before #1559 (None: no rollout of `all` done), and with BE; then, where it isn't the
#: workshop's, what another row gets by its next bare rollout, `row value`.
TABLE = {
    "1-every-row-on-the-defaults": (ABC | NEW, ["all"], "", ""),
    "2-all-names-it": (ABC | NEW, [f"all {OFF}"], OFF, OFF),
    "3-rows-differ": (ABC | NEW, [f"alice {META}", "all"], "", ""),
    "4-if-idle-skipped-rows-count": (
        ABC | NEW, ["all", f"alice {META}", "all if-idle"], "", ""),
    "5-all-names-it-if-idle": (ABC | NEW, [f"all {OFF} if-idle"], OFF, OFF),
    "6-all-fails": (ABC | NEW, [FAILED_OFF], None, None),
    "7-a-bare-retry-every-row-with-a-vm": (ABC, [FAILED_OFF, "all"], OFF, OFF),
    "8-a-bare-retry-a-row-without-a-vm": (ABC | NEW, [FAILED_OFF, "all"], OFF, OFF),
    "9-a-bare-retry-of-one-row": (ABC | NEW, [FAILED_OFF, "bob"], None, None),
    "10-the-rig-a-row-excluded": (
        {"alice": "vm", "bob": "vm"} | NEW,
        ["alice steer=on", "exclude: bob", "all", "restore: bob"], "steer=on", ""),
    "11-a-canary": ({"alice": "vm", "bob": "none"} | NEW, [f"alice {META}", "all"], META, ""),
    "12-a-workshop-of-one-row": ({"alice": "vm"}, [f"alice {META}", "all"], META, META),
    "13-batches-by-name-every-row-with-a-vm": (
        ABC, [f"alice bob {OFF}", f"carol {OFF}", "all"], OFF, OFF),
    "14-the-cost-batches-by-name-a-row-without-a-vm": (
        ABC | NEW, [f"alice bob {OFF}", f"carol {OFF}", "all"], OFF, ""),
    "15-a-switch-never-cleared-by-a-row-left-out-of-it": (
        {"alice": "vm", "carol": "vm"} | NEW,
        ["carol", "exclude: carol", f"all {OFF}", "exclude: alice", "restore: carol", "all"],
        "", OFF),
    "16-a-list-of-every-row": (ABC | NEW, [f"alice bob carol {OFF}"], None, None),
    "17-all-names-one-rows-differ-in-another": (
        ABC | NEW, ["alice multi-party=on", f"bob {OFF}", "all raw-log=off"],
        "raw-log=off", "raw-log=off"),
    "18-launched-again-after-all": (
        {"alice": "vm", "bob": "vm"} | NEW,
        ["all", "teardown: bob", f"all {OFF}", "launch: bob"], OFF, OFF),
    "19-launched-again-after-a-bare-all": (
        {"alice": "vm", "bob": "vm"} | NEW,
        ["all", f"alice {META}", "teardown: bob", "all", "launch: bob"], META, ""),
    "20-rows-that-differ-after-a-canary": (
        {"alice": "vm", "bob": "none"},
        [f"alice {META}", "all", "launch: bob", "bob raw-log=off", "all"], META, ""),
    "21-the-cost-undone-by-name": (
        ABC | NEW, [f"all {META}", "alice bob carol raw-log=off", "all"], "raw-log=off", META),
    "24-every-row-named-on-after-a-failed-off": (
        ABC | NEW, [FAILED_OFF, "alice bob carol multi-party=on", "all"], "multi-party=on", ""),
}  # fmt: skip


#: What the plan of each table row's last rollout of `all` says it doesn't pass on, `key=value`
#: and what a VM launched later gets instead; no line in the other rows.
HELD = {
    "10": ("steer=on", "the release's default, now `on` too"),
    "11": (META, "the release's default, `off`"),
    "14": (OFF, "the release's default, `on`"),
    "15": ("multi-party=on", "the workshop's, `off`"),
    "19": (META, "the release's default, `off`"),
    "21": ("raw-log=off", "the workshop's, `meta`"),
    "24": ("multi-party=on", "the release's default, now `on` too"),
}


def held(action):
    """Its plan's line on what it doesn't pass on, "" without one: the second of its notes."""
    lines = [note for note in action.notes if note.startswith("**Not passed on** ")]
    assert not lines or action.notes[1:2] == action.noted[1:2] == tuple(lines)
    return "".join(lines)


class Workshop:
    """A workshop's rows, each with a VM (`vm`), without (`none`) or excluded with one
    (`excluded`), and the ledger its commands are recorded in; `before`: without `left_out`, as
    a runner before #1559 records a rollout."""

    def __init__(self, rows, layout, *, before=False):
        self.rows, self.layout, self.before = dict(rows), layout, before
        self.ledger, self.log = Ledger(), []

    def fleet(self):
        fleet = fleet_of(self.ledger) if WS in self.ledger.workshops else FLEET
        rows = tuple(
            Row(slug, "" if state == "none" else f"198.51.100.{n}", excluded=state == "excluded")
            for n, (slug, state) in enumerate(self.rows.items(), 1)
        )
        return dataclasses.replace(fleet, rows=rows, spares=())

    def record(self, action, exit=0):
        """The records of `action` that the ledger reads, as the runner writes them."""
        plan, live = f"P-{len(self.log) // 2 + 1}", Live()
        extra = _settings(action) | ({} if self.before else _left_out(action))
        head = {"event": "apply_start", "workshop": WS, "plan": plan, "verb": action.verb,
                "args": list(action.args), "server": "v0.2.27+0123456789ab"}  # fmt: skip
        head |= ApplyEnd.start_fields(action.targets) | _new_vms(action, live) | extra
        end = ApplyEnd(WS, plan, action.verb, action.args, exit, action.targets).fields()
        for record in (head, {"event": "apply_end", **end, **extra}):
            self.log.append(record)
            self.ledger.observe(record)

    def does(self, what):
        kind, _, words = what.rpartition(": ")
        if kind in ("exclude", "restore"):
            self.rows[words] = "excluded" if kind == "exclude" else "vm"
        elif kind == "teardown":
            self.ledger.observe({"event": "apply_start", "workshop": WS, "plan": "P-99",
                                 "verb": kind, "args": [words], "targets": [words]})  # fmt: skip
            self.rows[words] = "none"
        elif kind == "launch":
            fleet = self.fleet()
            self.record(build(command(f"!launch {words}", fleet), fleet, layout=self.layout))
            self.rows[words] = "vm"
        else:
            self.record(self.plan(words), exit=int(kind == "fail"))

    def plan(self, words):
        fleet = self.fleet()
        return build(command(f"!rollout v0.2.27 {words}", fleet), fleet, layout=self.layout)

    def gets(self, row):
        """What `row`, with a VM, gets by a bare rollout naming it alone."""
        fleet = self.fleet()
        rows = [r for r in fleet.rows if r.slug != row]
        fleet = dataclasses.replace(fleet, rows=(*rows, Row(row, "198.51.100.99")))
        action = build(command(f"!rollout v0.2.27 {row}", fleet), fleet, layout=self.layout)
        return " ".join(f"{k}={v}" for k, v in action.settings["rows"][row].items())


@pytest.fixture
def at_0227(layout):
    """`layout` with the wheel of a release that has each of the five settings."""
    fake_wheel(Path(layout.wheels) / "zulip_agent_bridge-0.2.27-py3-none-any.whl", faithful=True)
    return layout


@pytest.mark.parametrize("before", [False, True], ids=["now", "a-log-from-before"])
@pytest.mark.parametrize("name", TABLE)
def test_the_case_table(at_0227, name, before):
    """Each row's record of the workshop, what a new row then gets, and `!status all`'s line
    **A spare gets**. On a log from before #1559 the values are those that release gave (rows 22
    and 23 are rows 11 and 8 so): no workshop's changes at the upgrade."""
    rows, steps, old, now = TABLE[name]
    ws = Workshop(rows, at_0227, before=before)
    for step in steps:
        ws.does(step)
    want = old if before else now
    state = ws.ledger.workshop(WS)
    assert state.rollout == (None if want is None else tuple(want.split()))
    assert ws.gets("new") == (want or "")
    line = kept.recorded(list(rows), state.kept, kept.named(state.rollout or ()))[-1]
    said = f"`{want}`" if want else "none named"
    assert line == f"**A spare gets** the workshop's: {said}; every other its release's default."
    if name.startswith(("18", "19")):  # launched again: the workshop's too
        assert ws.gets("bob") == want


def named(ledger):
    return kept.named(ledger.workshop(WS).rollout or ())


@pytest.mark.parametrize("name", TABLE)
def test_a_plan_names_exactly_what_its_rollout_holds_back(at_0227, name):
    """In each row of the table, at each rollout that ends done: the values its plan says aren't
    passed on are those that the rule before #1559 would have recorded and this one doesn't, less
    any that a later VM gets all the same; each command it gives, sent instead, records its value;
    and the last one's line is `HELD`'s."""
    rows, steps, _, _ = TABLE[name]
    ws, last = Workshop(rows, at_0227), ""
    for step in steps:
        if ": " in step:  # no rollout, or a failed one, which records nothing for the workshop
            ws.does(step)
            continue
        action, before = ws.plan(step), ws.ledger.copy_of(WS)
        last = held(action)
        ws.does(step)
        for record in ws.log[-2:]:
            before.observe({k: v for k, v in record.items() if k != "left_out"})
        now, then = named(ws.ledger), named(before)
        lost = {k: then.get(k, kept.DEFAULTS[k]) for k in kept.KEYS if then.get(k) != now.get(k)}
        lost = {k: v for k, v in lost.items() if v != now.get(k)}
        assert [w.split("=") for w in re.findall(r"[:;] `([a-z-]+=[a-z]+)`", last)] == [
            [key, value] for key, value in lost.items()
        ], step
        for text in re.findall(r"`!rollout v0\.2\.27 (all [^`]*)`", last):
            other = Workshop(ws.rows, at_0227)
            other.ledger = ws.ledger.copy_of(WS)
            other.does(text)
            key, _, value = text.split()[-1].partition("=")
            assert named(other.ledger)[key] == value and not held(other.plan("all"))
    want = HELD.get(name.split("-")[0])
    assert bool(last) == bool(want)
    if want is not None:
        assert f": `{want[0]}`{', the default' * (name[:2] == '15')} (such a VM gets" in last
        assert f"(such a VM gets {want[1]}). To pass it on, name it with `all`, " in last


def test_the_plan_of_a_kill_switch_given_by_names_says_it_isnt_passed_on(at_0227):
    """The case that matters most: `multi-party=off` given to each row by name, then a bare `all`,
    with carol not launched. The plan says, second among its notes, that her VM won't get it, and
    how to pass it on; that command does. ORGANIZERS §3.5 quotes the line. The command is the
    plan's own with the setting; the line counts in the plan's hash, so a record that changes it
    makes the plan STALE."""
    ws = Workshop({"alice": "vm", "bob": "vm", "carol": "none"}, at_0227)
    ws.does(f"alice bob {OFF}")
    action = ws.plan("all")
    assert held(action) == (
        "**Not passed on** (#1559): `all` leaves out carol, so this setting, which every row it "
        "names has, isn't passed on to a VM launched or adopted later: `multi-party=off` (such a "
        "VM gets the release's default, `on`). To pass it on, name it with `all`, to the "
        "workshop's own bot: `!rollout v0.2.27 all multi-party=off`."
    )
    guide = (Path(__file__).parents[2] / "docs" / "ORGANIZERS.md").read_text(encoding="utf-8")
    assert f"``{held(action)}``".replace("v0.2.27", "v0.2.15") in guide
    other = ws.plan(f"all {META} if-idle")
    assert other.noted[2].startswith("**Changes:** ")  # after it, where a cut takes it first
    assert f"`!rollout v0.2.27 all if-idle {META} multi-party=off`" in held(other)

    def hashed():
        action, live = ws.plan("all"), Live(dry_run="dry", tmpdir="/var/lib/zab-admin/tmp/P-1")
        return plan_hash(action, release="v1", digests=digests(action), live=live), action.steps

    first = hashed()
    ws.does(f"fail: all {OFF}")
    assert held(ws.plan("all")) == "" and hashed()[0] != first[0] and hashed()[1] == first[1]
    ws.does("all")
    assert ws.gets("carol") == OFF


@pytest.mark.parametrize(
    ("given", "release", "keeps"),
    [
        ("unmentioned=last", "v0.2.15", "`unmentioned=last`"),
        ("steer=on unmentioned=all", "v0.1.5", "`steer=on` and `unmentioned=all`"),
        (f"{OFF} unmentioned=last", "v0.2.15", "`unmentioned=last`"),  # and `on` isn't passed on
        (OFF, "v0.2.15", ""),  # which it can give
        ("unmentioned=last", "v0.2.27", ""),
    ],
)
def test_a_plan_says_that_its_release_refuses_a_later_vm(at_0227, given, release, keeps):
    """Codex round 1: `all` back to a release without a setting that the workshop has, reaching
    alice on the defaults and leaving out bob. The workshop's stays, where main cleared it, and
    each later VM is refused that release: the plan says so, and `!adopt-spare`'s check agrees."""
    fake_wheel(Path(at_0227.wheels) / f"zulip_agent_bridge-{release[1:]}-py3-none-any.whl",
               faithful=True)  # fmt: skip
    ws = Workshop({"alice": "vm", "bob": "vm"}, at_0227)
    for step in ("alice", "exclude: alice", f"all {given}", "restore: alice", "exclude: bob"):
        ws.does(step)
    fleet = ws.fleet()
    action = build(command(f"!rollout {release} all", fleet), fleet, layout=at_0227)
    said = [note for note in action.noted if note.startswith("**A later VM is refused ")]
    assert said == [
        f"**A later VM is refused {release}** (#1559): `all` leaves out bob, so the workshop keeps "
        f"{keeps}, which {release} doesn't act on, and `!adopt-spare`, or a bare `!rollout` of a "
        "VM launched later, is refused. To end that, roll out to `all` a release that does."
    ] * bool(keeps)
    # the line before it, where another value isn't passed on, with the command that also ends this
    default = {"multi-party=off": "`multi-party=on`, the default (such a VM gets the workshop's, "
               "`off`)", "steer=on": "`steer=off`, the default (such a VM gets none: v0.1.5 "
               "refuses the workshop's, `on`)"}.get(given.split()[0], "")  # fmt: skip
    assert default in held(action) and bool(default) == bool(held(action))
    ws.record(action)
    state = ws.ledger.workshop(WS)
    assert state.rollout == tuple(given.split())
    after = dataclasses.replace(ws.fleet(), held=True, release=release, settings=state.settings)
    why, _ = adoption_check(after, at_0227.wheels)
    assert bool(why) == bool(keeps), why
    ws.rows["carol"] = "vm"
    after = ws.fleet()
    with pytest.raises(ActionError) if keeps else contextlib.nullcontext():
        build(command(f"!rollout {release} carol", after), after, layout=at_0227)


@pytest.mark.parametrize("how", ["named", "a-failed-one-at-that-release", "a-failed-one"])
def test_all_steer_off_at_a_release_without_steering_is_the_workshops(at_0227, how):
    """Codex round 2: the way out of the workshop's `steer=on` there. That release takes `off`,
    which says what it does; `all` having named it, itself or in a failed rollout that it retries
    bare, it is the workshop's with bob left out too, and no line says otherwise."""
    fake_wheel(Path(at_0227.wheels) / "zulip_agent_bridge-0.1.5-py3-none-any.whl", faithful=True)
    ws = Workshop({"alice": "vm", "bob": "vm"}, at_0227)

    def rollout(words, exit=0):
        fleet = ws.fleet()
        action = build(command(f"!rollout {words}", fleet), fleet, layout=at_0227)
        ws.record(action, exit=exit)
        return [note for note in action.noted if "(#1559)" in note]

    assert not rollout("v0.2.27 all steer=on")
    ws.does("exclude: bob")
    if how != "named":
        rollout(f"v0.{'1.5' if how.endswith('release') else '2.27'} all steer=off", exit=1)
        assert ws.ledger.workshop(WS).rollout == ("steer=on",)
    assert not rollout("v0.1.5 all" + " steer=off" * (how == "named"))
    assert ws.ledger.workshop(WS).rollout == ("steer=off",)


def test_two_values_held_back_are_named_each_with_its_command(at_0227):
    """Never one command for both: one may be a switch to keep, here `multi-party=off`, which the
    workshop has and alice, who missed it, hasn't. Her default is said though the last `all` to
    name the setting, a failed one, asked for that value: the default never clears the switch."""
    ws = Workshop({"alice": "vm", "bob": "vm"}, at_0227)
    for step in (f"alice {META}", "exclude: alice", f"all {OFF}", "fail: all multi-party=on",
                 "restore: alice", "exclude: bob"):  # fmt: skip
        ws.does(step)
    line = held(ws.plan("all"))
    assert "so these settings, which every row it names has, aren't passed on" in line
    assert "later: `multi-party=on`, the default (such a VM gets the workshop's, `off`); " in line
    assert "; `raw-log=meta` (such a VM gets the release's default, `off`). To pass one on" in line
    assert line.endswith(
        ": `!rollout v0.2.27 all multi-party=on`, `!rollout v0.2.27 all raw-log=meta`."
    )


def test_no_line_where_nothing_is_held_back(at_0227):
    """No row left out, a rollout of rows by name, rows that differ, a value the workshop has
    already, the command's own."""
    ws = Workshop({"alice": "vm", "bob": "vm", "carol": "none"}, at_0227)
    ws.does(f"alice bob {OFF}")
    assert held(ws.plan("all")) and not held(ws.plan("alice bob"))
    assert not held(ws.plan(f"all {OFF}")) and not held(ws.plan("all multi-party=on"))
    ws.rows["carol"] = "vm"
    for step in (f"carol {OFF}", "all", "teardown: carol"):  # nobody left out: the workshop's now
        ws.does(step)
    assert ws.ledger.workshop(WS).asked == {}
    assert not held(ws.plan("all"))
    ws.does("alice multi-party=on")
    assert not held(ws.plan("all"))
    got = kept.resolve({}, ["alice"], ws.ledger.workshop(WS).kept, {})
    whl = f"{at_0227.wheels}/zulip_agent_bridge-0.2.27-py3-none-any.whl"
    unread = kept.not_passed_on(
        {}, got, kept.DEFAULTS, None, {}, "carol", "!rollout v0.2.27 all", whl
    )
    assert "`multi-party=on` (such a VM gets none: the workshop's record doesn't" in unread[0]


def test_each_workshops_part_names_its_own(at_0227):
    """In a plan of every workshop, under the workshop's name, second among its lines: only the
    workshop's own bot takes the command it gives."""
    ws = Workshop({"alice": "vm", "bob": "none"}, at_0227)
    ws.does(f"alice {OFF}")
    other = dataclasses.replace(OTHER, release_pattern=FLEET.release_pattern)
    action = build_fleetwide(every("!rollout v0.2.27 every-workshop"), [ws.fleet(), other],
                             layout=at_0227, bot=900)  # fmt: skip
    lines = [note for note in action.notes if "**Not passed on** " in note]
    assert lines == [f"**{WS}:** {held(ws.plan('all'))}"] == [action.noted[1]]
    assert lines[0].endswith("the workshop's own bot: `!rollout v0.2.27 all multi-party=off`.")


def test_only_a_rollout_of_all_says_whom_it_left_out(at_0227):
    """A row with no VM, and an excluded one that has a VM. Not an excluded row without one, nor
    a retired one, or a kept fleet would never be complete; and none of a named rollout's, or of
    another verb's `all`."""
    rows = (Row("alice", "198.51.100.1"), Row("bob"), Row("carol", "198.51.100.3", excluded=True),
            Row("dave", instance="i-0123456789abcdef0", excluded=True),
            Row("erin", excluded=True), Row("frank"), Row("gina", "198.51.100.7"))  # fmt: skip
    gone = dict.fromkeys(("frank", "gina"), "P-1 at 2026-12-01 10:00 UTC")
    fleet = dataclasses.replace(FLEET, rows=rows, spares=(), retired=gone)

    def left(text):
        return _left_out(build(command(text, fleet), fleet, layout=at_0227))

    assert left("!rollout v0.2.27 all") == {"left_out": ["bob", "carol", "dave"]}
    assert left("!rollout v0.2.27 alice") == left("!idle-stop 30 all") == {}


def test_what_all_asked_for_is_its_last_word_on_each_setting(at_0227):
    """However each rollout ended; never a value its release didn't act on, nor words that don't
    read back; and a reader's copy of the ledger has its own."""
    ws = Workshop(ABC | NEW, at_0227)
    for step in (f"fail: all {OFF} {META}", "all raw-log=off", f"alice {META}", "all"):
        ws.does(step)
    state = ws.ledger.workshop(WS)
    assert state.asked == {"multi-party": "off", "raw-log": "off"}
    assert ws.ledger.copy_of(WS).workshop(WS).asked == state.asked
    assert ws.ledger.copy_of(WS).workshop(WS).asked is not state.asked
    both(ws.ledger, "P-7", ["v0.1.0", "all", META], ["alice"])  # which ignored it
    assert state.asked == {"multi-party": "off"}
    both(ws.ledger, "P-8", ["v0.2.23", "all", "steer=maybe"], ["alice"])
    assert state.asked == {}
    both(ws.ledger, "P-9", ["v0.2.23", "all", OFF], ["alice"])
    assert state.asked == {"multi-party": "off"}
    both(ws.ledger, "P-10", ["0.2.23", "all", META], ["alice"])  # no version (Codex round 1)
    assert state.asked == {}


def test_a_switch_no_all_had_named_isnt_cleared_either(at_0227):
    """The fresh review of #1703, N1: alice's `off`, which a bare `all` from before #1559 made
    the workshop's, no `all` having named it. A bare `all` that then reaches carol alone, on the
    defaults, leaves it, and its plan says that she has another value than a later VM gets."""
    ws = Workshop({"alice": "vm", "carol": "vm"}, at_0227, before=True)
    for step in ("carol", "exclude: carol", f"alice {OFF}", "all"):
        ws.does(step)
    assert ws.ledger.workshop(WS).rollout == (OFF,) and ws.ledger.workshop(WS).asked == {}
    ws.before = False
    ws.rows = {"alice": "excluded", "carol": "vm"}
    assert "`multi-party=on`, the default (such a VM gets the workshop's, `off`)" in held(
        ws.plan("all")
    )
    ws.does("all")
    assert ws.ledger.workshop(WS).rollout == (OFF,)


@pytest.mark.parametrize("field", [None, "carol", [7], {}])
def test_a_left_out_that_doesnt_read_back_counts_as_a_row_left_out(at_0227, field):
    """It fails closed: the workshop's switch isn't cleared, nor another value given."""
    ws = Workshop(ABC, at_0227)
    ws.does(f"all {OFF}")
    ws.does("alice bob carol multi-party=on")
    seen = len(ws.log)
    ws.before = True
    ws.does("all")
    first, second = Ledger(), Ledger()
    for record in ws.log:
        first.observe(record)
        second.observe(record | ({"left_out": field} if record in ws.log[seen:] else {}))
    assert first.workshop(WS).rollout == ("multi-party=on",)
    assert second.workshop(WS).rollout == (OFF,)


# ------------------------------------------------------------------------- through the runner


def exclude(site, slug):
    """`slug`'s `excluded` cell set in harvard-2026's roster, its VM kept."""
    roster = site.tmp / "ws" / WS / "roster.csv"
    head, *lines = roster.read_text().splitlines()
    marked = [f"{line},{'yes' if line.startswith(f'{slug},') else ''}" for line in lines]
    roster.write_text("\n".join([f"{head},excluded", *marked]) + "\n")


async def spare_gets(srv, site, mid):
    """`!status all`'s line **A spare gets**, once a held provisioning is on record."""
    await status(srv, "!status all", mid=mid)
    return next(x for x in posts(site)[-1].split("\n") if x.startswith("**A spare gets**"))


async def test_a_canarys_value_stays_its_own_through_the_runner(site, server):
    """Rows 10 and 11: alice has a raw log of her own, bob is excluded, his VM kept, and carol
    has none. A bare `all` that reaches alice alone gives the workshop nothing, and both of its
    records name the two it left out, outside `settings`; the ledger replayed from the log, as a
    restart does, has the same. Its plan, as posted, says so before the approval. Over a second
    on a runner: two rollouts, with their plans."""
    wheel(site)
    fake(site, "admin/push_config.py", "sys.exit(0)")
    fake(site, "admin/status.py", STATUS)
    both(server.ledger, "P-0", ["hold", "all"], ["alice", "bob"], verb="provision zulip")
    assert (await rolled(server, f"!rollout v0.2.5 alice {META}", 5000)).state == DONE
    assert "left_out" not in records(site, "apply_start")[-1]
    exclude(site, "bob")
    plan = await rolled(server, "!rollout v0.2.5 all", 5001)
    assert plan.state == DONE
    (said,) = [p for p in posts(site) if "**Not passed on** " in p]
    assert said.startswith(f"**{plan.name}** · ") and f"`!approve {plan.name} " in said
    assert "`all` leaves out bob, carol, so this setting," in said
    assert "`!rollout v0.2.5 all raw-log=meta`" in said
    for event in ("apply_start", "apply_end"):
        record = records(site, event)[-1]
        assert record["targets"] == ["alice"] and record["left_out"] == ["bob", "carol"], event
        assert set(record["settings"]) == {"defaults", "rows"}
        assert record["settings"]["rows"] == {"alice": {"raw-log": "meta"}}
    assert server.ledger.workshop(WS).rollout == ()
    again = Ledger()
    for record in records(site):
        again.observe(record)
    assert again.workshop(WS).rollout == () and again.workshop(WS).asked == {}
    line = await spare_gets(server, site, 5002)
    assert line.startswith("**A spare gets** the workshop's: none named; ")


async def test_a_failed_kill_switch_retried_bare_reaches_a_later_vm(site, server):
    """Row 8: `all multi-party=off` fails, and a bare retry gives the workshop `off` though carol
    has no VM. Over a second on a runner: two rollouts, with their plans."""
    wheel(site)
    fake(site, "admin/status.py", STATUS)
    both(server.ledger, "P-0", ["hold", "all"], ["alice", "bob"], verb="provision zulip")
    fake(site, "admin/push_config.py", "sys.exit(int(not DRY))")
    text, phrase = "!rollout v0.2.5 all", "rollout 2"
    assert (await rolled(server, f"{text} {OFF}", 5000, phrase=phrase)).state == FAILED
    assert server.ledger.workshop(WS).rollout is None
    fake(site, "admin/push_config.py", "sys.exit(0)")
    assert (await rolled(server, text, 5001, phrase=phrase)).state == DONE
    assert records(site, "apply_end")[-1]["left_out"] == ["carol"]
    assert server.ledger.workshop(WS).rollout == (OFF,)
    assert not any("**Not passed on** " in post for post in posts(site))  # it was asked for
    line = await spare_gets(server, site, 5002)
    assert line.startswith(f"**A spare gets** the workshop's: `{OFF}`; ")


async def test_each_part_of_a_rollout_of_every_workshop_says_whom_it_left_out(site, server):
    """Its records are written apart from a workshop's own. Over a second on a runner: two
    rollouts, one of two parts, with their plans."""
    wheel(site)
    fake(site, "admin/push_config.py", "sys.exit(0)")
    fake(site, "admin/status.py", STATUS)
    named = f"!rollout v0.2.5 alice bob {META}"
    assert (await rolled(server, named, 5000, phrase="rollout 2")).state == DONE
    plan = await ask(server, "!rollout v0.2.5 every-workshop", mid=5001)
    await approve(server, plan, sender=DREW, bot=GLOBAL, stream=ADMINS_CH, phrase="rollout 3")
    await settle(server)
    for event in ("apply_start", "apply_end"):
        parts = {ws: record["left_out"] for ws, record in by_workshop(site, event).items()
                 if "part" in record}  # fmt: skip
        assert parts == {"harvard-2026": ["carol"], "zab-test": []}, event
    assert server.ledger.workshop(WS).rollout == ()

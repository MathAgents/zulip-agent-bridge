"""What the VMs run with, beside the record (#1163, second PR; `kept.compared`, `overwritten`):
`!status`'s lines and a rollout plan's, from the five settings each VM reports, read as the
VM's own text, which may be anything. The reads are `status.py`'s own `fleet_json`."""

import json
import re

import pytest

from zab.admin import kept, planning
from zab.admin.actions import Live, build, plan_hash
from zab.admin.fleet import Ledger
from zab.admin.fleetwide import build_fleetwide
from zab.admin.planning import Planning
from zab.backends.claude import raw_log_mode

from .botkit import HARVARD, HARVARD_CH, OLGA, incoming, make_site
from .test_admin_actions import FLEET, OTHER, command, layout
from .test_admin_fleetwide import every
from .test_admin_kept import both, fleet_of
from .test_admin_plan_fit import STATUS, ScriptRunner, fleet_files, plan_of
from .test_admin_plan_fit import site as fit_site
from .test_admin_status_reply import Reads, down, read

__all__ = ["fit_site", "layout"]  # fixtures, used by name
ROWS = ["alice", "bob", "carol"]
NOW, PLAN = (
    "**On the VMs** (read now, #1163): ",
    ("**On the VMs** (read for this plan, not hashed, #1163): this rollout "),
)


def vm(slug, *, bridge="active", file=None, chosen=None, settings=..., **running):
    """A row as status.py has it of a VM that runs with today's defaults, but for `running`."""
    row = STATUS.VmStatus(slug=slug, host="198.51.100.9", bridge=bridge)
    row.zab_version = "0.2.27"
    ran = {**kept.DEFAULTS, **{k.replace("_", "-"): v for k, v in running.items()}}
    config = {**ran, **{k.replace("_", "-"): v for k, v in (file or {}).items()}}
    said = {"running": ran, "ready_at": 1_800_000_000, "chosen": {"unmentioned": chosen},
            "file": config}  # fmt: skip
    row.settings = STATUS.settings_json(said if settings is ... else settings)
    return row


def seen(*vms, rows=None):
    return kept.on_vms(json.loads(read(*vms)), rows or [v.slug for v in vms])


@pytest.fixture
def ledger():
    """alice, bob and carol, rolled out with the release's defaults."""
    out = Ledger()
    both(out, "P-1", ["v0.2.27", "all"], ROWS, settings={row: {} for row in ROWS})
    return out


def compared(ledger, *vms, rows=None):
    return kept.compared(seen(*vms, rows=rows), fleet_of(ledger).kept)


# ------------------------------------------------------------------------------- !status


def test_vms_that_agree_are_said_to(ledger):
    assert compared(ledger, *map(vm, ROWS)) == [
        f"{NOW}the 3 rows read with a record have what the record says."
    ]
    assert compared(ledger, vm("alice")) == [f"{NOW}alice has what the record says."]


def test_a_vm_that_differs_is_named_with_both_values(ledger):
    """The harm to prevent: a kill switch believed on for a VM where it is not."""
    both(ledger, "P-2", ["v0.2.27", "bob", "multi-party=off"], ["bob"],
         settings={"bob": {"multi-party": "off"}})  # fmt: skip
    assert compared(ledger, vm("alice"), vm("bob"), vm("carol", claude_effort="high")) == [
        f"{NOW}2 of the 3 rows read differ from the record: `multi-party=on` (recorded `off`) on "
        "bob; `claude-effort=high` (recorded `medium`) on carol."
    ]
    assert compared(ledger, vm("bob"))[0].startswith(f"{NOW}the row read differs from the ")
    content = compared(ledger, vm("alice", raw_log="content"))  # by hand alone: shown as it is
    assert "`raw-log=content` (recorded `off`) on alice" in content[0]


@pytest.mark.parametrize("state", ["stopped", "stopping", "starting", "unreachable"])
def test_a_vm_not_read_is_never_taken_to_match(ledger, state):
    assert compared(ledger, vm("alice"), down("bob", state)) == [
        f"{NOW}alice has what the record says.",
        f"**Not compared** (each may differ): bob (not read, {state}).",
    ]


def test_a_vm_that_reports_none_is_not_compared(ledger):
    """An older zab; a bridge that isn't active, whose recorded values are its last start's; a
    zab newer than the bridge still running; no answer for the row, or no answer at all."""
    vms = [vm("alice", settings=None), vm("bob", bridge="failed", steer="off"),
           vm("carol", settings={"running": None, "file": dict(kept.DEFAULTS)})]  # fmt: skip
    assert compared(ledger, *vms, rows=[*ROWS, "dave"]) == [
        "**Not compared** (each may differ): alice (no report of its settings, which zab gives "
        "from 0.2.27 on); bob (its bridge not active); carol (its running bridge reports none); "
        "dave (not read)."
    ]
    for answer in (None, [], {}, {"vms": None}):
        assert kept.on_vms(answer, ["alice"]) == {"alice": kept.OnVm("not read")}


def test_a_config_edited_and_a_participants_choice_are_said_apart(ledger):
    lines = compared(ledger, vm("alice", file={"multi_party": "off"}), vm("bob", chosen="all"))
    assert lines == [
        f"{NOW}the 2 rows read with a record have what the record says.",
        "**In the config, not in effect yet:** `multi-party=off` on alice (its bridge runs with "
        "`on`). A restart of the bridge puts it in effect; for `raw-log`, `zab service install`, "
        "as a rollout runs it.",
        f"{CHOSE}`unmentioned=all` on bob.",
    ]


def test_an_active_bridge_is_compared_whatever_its_doctor_says(ledger):
    """status.py's `active, doctor FAIL` and its like; `activating` isn't one of them."""
    said = compared(ledger, vm("alice", bridge="active, doctor FAIL", steer="off"),
                    vm("bob", bridge="activating", steer="off"))  # fmt: skip
    assert said == [
        f"{NOW}the row read differs from the record: `steer=off` (recorded `on`) on alice.",
        "**Not compared** (each may differ): bob (its bridge not active).",
    ]


def test_a_config_that_doesnt_read_and_a_choice_beside_unreadable_settings(ledger):
    """A null in the config is no edit; a choice reads whether or not the five do."""
    nulls = dict.fromkeys(kept.KEYS)
    settings = {"running": dict(kept.DEFAULTS), "file": nulls}
    assert compared(ledger, vm("bob", settings=settings)) == [f"{NOW}bob has what the record says."]
    settings = {"running": nulls, "file": nulls, "chosen": {"unmentioned": "all"}}
    assert compared(ledger, vm("bob", settings=settings)) == [
        "**Not compared** (each may differ): bob (its settings unreadable).",
        f"{CHOSE}`unmentioned=all` on bob.",
    ]


def test_a_setting_that_doesnt_read_is_no_difference(ledger, layout):
    """Codex round 2, SPEC §13.1: a null says nothing, as `steer` and `claude-effort` without a
    Claude backend; nor does a value that isn't the setting's. The others are compared."""
    nulls = {"steer": None, "claude_effort": None}
    unread = "`steer`, `claude-effort` on bob."
    assert compared(ledger, vm("alice"), vm("bob", **nulls, file={"steer": "on"})) == [
        f"{NOW}the 2 rows read with a record have what the record says in the settings that read.",
        f"**Unreadable, so not compared** (each may differ): {unread}",
    ]
    bob = vm("bob", **nulls, multi_party="off", unmentioned="everyone")
    lines = compared(ledger, bob)
    assert lines == [
        f"{NOW}the row read differs from the record: `multi-party=off` (recorded `on`) on bob.",
        "**Unreadable, so not compared** (each may differ): `steer`, `unmentioned`, "
        "`claude-effort` on bob.",
    ]
    assert plan_lines(ledger, "!rollout v0.2.2 bob", layout, vm("bob", **nulls)) == [
        f"{PLAN}overwrites nothing on the row read beyond the changes from the record in the "
        "settings that read.",
        "**Unreadable, so not compared** (each may differ; this rollout writes its values on each "
        f"that it reaches): {unread}",
    ]


def test_a_row_without_a_record_shows_what_its_vm_runs_with(ledger):
    """#1559: a row launched again has no record until its first rollout."""
    assert compared(ledger, vm("alice"), vm("dave", steer="off"), vm("erin"))[1:] == [
        "**On the VMs without a record,** dave, erin: `steer=off` on dave, `steer=on` on "
        "erin, `multi-party=on`, `raw-log=off`, `unmentioned=last`, `claude-effort=medium`."
    ]
    # nor is it among the rows a difference is counted of
    (line, _) = compared(ledger, vm("alice", steer="off"), vm("dave"))
    assert line.startswith(f"{NOW}the row read with a record differs from the record: `steer=off` ")
    (line, _) = compared(ledger, vm("alice", steer="off"), vm("bob"), vm("dave"))
    assert line.startswith(f"{NOW}1 of the 2 rows read with a record differs from the record: ")


HOSTILE = ["**on**", "`on`", "@**all**", "on\nx", "", "ON", "x" * 5000, "everyone", 1, True, None,
           1e999, [], ["on"], {}, {"on": 1}, "$(id)"]  # fmt: skip


@pytest.mark.parametrize("value", HOSTILE, ids=lambda v: repr(v)[:12])
def test_a_vms_own_text_is_never_shown_nor_breaks_the_others(ledger, value):
    """The VM is the participant's machine: past status.py's own bounds too, a value that isn't
    the setting's is `unreadable`, and a shape that isn't zab's leaves its row not compared."""
    ours = json.loads(read(vm("carol", steer="off")))["vms"][0]
    maps = {"running": dict.fromkeys(kept.KEYS, value), "file": dict.fromkeys(kept.KEYS, value),
            "chosen": {"unmentioned": value}}  # fmt: skip
    vms = [{"slug": "alice", "bridge": "active", "settings": maps},
           {"slug": "bob", "bridge": value, "settings": maps},
           {"slug": "bob", "bridge": "active", "settings": {k: value for k in maps}},
           {"slug": value, "bridge": "active", "settings": value}, value, ours]  # fmt: skip
    found = kept.on_vms({"vms": vms}, ROWS)
    assert found["alice"] == kept.OnVm("its settings unreadable")
    assert found["bob"].why in ("its bridge's state not read", "its bridge not active")
    fleet = fleet_of(ledger)
    lines = kept.compared(found, fleet.kept) + kept.overwritten(
        found, fleet.kept, {"rows": {}, "defaults": kept.DEFAULTS}, release="v0.2.27"
    )
    text = "\n".join(lines)
    assert "alice (its settings unreadable)" in text
    assert "`steer=off` (recorded `on`) on carol" in text
    # every code span is one of ours: a setting, its value, a command
    for words in re.findall(r"`([^`]*)`", text):
        key, eq, val = words.rpartition(" ")[2].partition("=")
        assert not eq or kept.valid(key, val) or (key, val) == ("raw-log", "content"), words
    for sent in ("everyone", "@**", "$(", "xxxx", "**on**"):
        assert sent not in text
    assert kept.on_vm({"bridge": "active", "settings": {"running": value}}).why or isinstance(
        value, dict
    )


def test_the_values_set_by_hand_are_the_backends():
    """`raw-log`: what the bridge runs with where a VM's owner sets it, `kept.VALUES` or not."""
    ran = {raw_log_mode({"ZAB_CLAUDE_RAW_LOG": v}) or "off" for v in ("off", "1", "content")}
    assert ran == {*kept.VALUES["raw-log"], *kept.BY_HAND["raw-log"]}
    assert set(kept.BY_HAND) <= set(kept.KEYS)
    assert {*STATUS.EC2_LABELS.values(), "unreachable"} == set(kept._DOWN)


async def answer(site, vms, slugs):
    fleet_files(site, "harvard-2026", slugs, "us-east-2")
    server = site.server(planner=Planning(Reads(read(*vms))))
    await server.start()
    harvard = next(b for b in server.bots if b.user_id == HARVARD)
    try:
        both(server.ledger, "P-1", ["v0.2.27", "all"], slugs, settings={s: {} for s in slugs})
        await harvard.on_message(incoming(OLGA, "!status all", mid=5000))
        while server.planner.tasks:
            await next(iter(server.planner.tasks))
    finally:
        await server.close()
    return site.realm.posts(HARVARD)[-1]["content"]


async def test_status_says_it_before_the_record(tmp_path):
    text = await answer(make_site(tmp_path), [vm("alice"), vm("bob", steer="off")],
                        ["alice", "bob"])  # fmt: skip
    ours = f"{NOW}1 of the 2 rows read differs from the record: `steer=off` (recorded `on`) on bob."
    assert f"\n\n{ours}\n\n**Settings** on record (#1147): " in text


async def test_eighty_rows_keep_what_differs_and_cut_the_record_first(tmp_path):
    """Zulip's limit: a full workshop whose every VM differs in one setting is named whole, and
    the record's lines are cut; differing in three, its count is kept, the rest attached."""
    slugs = [f"participant-{n:02d}" for n in range(80)]
    site = make_site(tmp_path)
    text = await answer(site, [vm(s, multi_party="off") for s in slugs], slugs)
    assert len(text) <= 10000 and text.split("\n")[-1].startswith("`audit #")
    head = f"{NOW}80 of the 80 rows read differ from the record: "
    (line,) = [line for line in text.split("\n") if line.startswith(head)]
    assert line.endswith("participant-79.")
    (tmp_path / "three").mkdir()
    site = make_site(tmp_path / "three")
    vms = [vm(s, multi_party="off", steer="off", raw_log="meta") for s in slugs]
    text = await answer(site, vms, slugs)
    assert len(text) <= 10000 and text.split("\n")[-1].startswith("`audit #")
    (line,) = [line for line in text.split("\n") if line.startswith(head)]
    assert line.endswith(" …") and "**Settings** on record" not in text
    assert "*The settings, cut to fit; the whole of them: [settings.txt](" in text
    (whole,) = [v.decode() for k, v in site.realm.uploads.items() if k.endswith("settings.txt")]
    assert whole.count("participant-79") == 3 and "**Settings** on record" in whole


# --------------------------------------------------------------------------- a rollout's plan


def plan_lines(ledger, text, layout, *vms):
    """The plan's notes on what its VMs run with, as the planner adds them to the action."""
    fleet = fleet_of(ledger)
    before = build(command(text, fleet), fleet, layout=layout)
    cmd = command(text, fleet)
    after = planning.compare_settings(
        before, {fleet.workshop.name: fleet}, read(*vms), release=cmd.version,
        if_idle="if-idle" in cmd.keywords,
    )  # fmt: skip
    assert after.steps == before.steps and after.settings == before.settings
    assert after.noted == before.noted and after.notes[0] == before.noted[0]
    hashed = {"release": "r", "live": Live(dry_run="x", tmpdir="/t"),
              "digests": dict.fromkeys(before.inputs, "x")}  # fmt: skip
    assert plan_hash(after, **hashed) == plan_hash(before, **hashed)
    added = [n for n in after.notes if n not in before.notes]
    assert list(after.notes[1 : 1 + len(added)]) == added  # first, where a cut keeps them
    return added


def test_a_plan_says_what_it_overwrites_that_the_record_doesnt(ledger, layout):
    """A setting changed on a VM behind the record, which the note calls no change."""
    vms = [vm("alice"), vm("bob", multi_party="off"), vm("dave", steer="off")]
    assert plan_lines(ledger, "!rollout v0.2.2 all", layout, *vms) == [
        f"{PLAN}also overwrites, on 2 of the 3 rows read: `multi-party` off → on on bob (recorded "
        "`on`); `steer` off → on on dave (no record). To keep a VM's own value, name it for its "
        "row after this rollout: `!rollout v0.2.2 bob multi-party=off`."
    ]


def test_a_plan_with_nothing_to_overwrite_says_so(ledger, layout):
    """None differs; the VM has already what the rollout gives; or a change the note has."""
    none = f"{PLAN}overwrites nothing on the row read beyond the changes from the record."
    assert plan_lines(ledger, "!rollout v0.2.2 bob", layout, vm("bob")) == [none]
    given = "!rollout v0.2.2 bob multi-party=off"
    assert plan_lines(ledger, given, layout, vm("bob", multi_party="off")) == [none]
    assert plan_lines(ledger, given, layout, vm("bob")) == [none]


def test_a_plan_says_which_vms_it_writes_unread(ledger, layout):
    text = "!rollout v0.2.2 alice bob if-idle"
    lines = plan_lines(ledger, text, layout, vm("alice", file={"steer": "off"}),
                       down("bob", "stopped"))  # fmt: skip
    assert lines == [
        f"{PLAN}overwrites nothing on the row read beyond the changes from the record. A VM that "
        "`if-idle` skips keeps what it has.",
        "**Not compared** (each may differ; this rollout writes its values on each that it "
        "reaches): bob (not read, stopped).",
        "**In the config, not in effect yet:** `steer=off` on alice (its bridge runs with `on`). "
        "This rollout writes its own values there.",
    ]


def test_no_command_keeps_a_value_no_rollout_gives(ledger, layout):
    (line,) = plan_lines(ledger, "!rollout v0.2.2 bob", layout, vm("bob", raw_log="content"))
    assert line.endswith("`raw-log` content → off on bob (recorded `off`).")


def test_the_command_that_keeps_a_value_is_one_the_bot_takes(ledger):
    """Codex round 1: with this rollout's `if-idle`, which spares a VM at work; and none for a
    value the release rolled out refuses (`kept.record`), but the next that it takes."""
    fleet, settings = fleet_of(ledger), {"rows": {}, "defaults": kept.DEFAULTS}

    def line(release, *vms, **more):
        return kept.overwritten(seen(*vms), fleet.kept, settings, release=release, **more)[0]

    assert "rollout: `!rollout v0.2.27 bob steer=off if-idle`. A VM that `if-idle` " in line(
        "v0.2.27", vm("bob", steer="off"), if_idle=True
    )
    old = vm("bob", unmentioned="all")
    assert "`!rollout v0.2.19 bob unmentioned=all`" in line("v0.2.19", old)
    assert "!rollout" not in line("v0.2.18", old)
    assert "`!rollout v0.2.18 alice steer=off`" in line("v0.2.18", old, vm("alice", steer="off"))


CHOSE = ("**Chosen by the participant** (their DM `!unmentioned`, which no rollout rewrites, and "
         "which zab from 0.2.19 on uses while `multi-party` is on): ")  # fmt: skip


def test_a_plan_of_a_release_without_unmentioned_claims_no_effect(ledger):
    """Codex round 6: a release before `kept.ABSENT`'s leaves the choice in the VM's store and
    doesn't read it, so the line names the first that does, and says no more than that."""
    assert "zab from {}.{}.{} on uses".format(*kept.ABSENT["unmentioned"]) in CHOSE
    mine = vm("bob", file={"unmentioned": "all"}, chosen="last")
    given = {"rows": {}, "defaults": kept.defaults_of(None, "v0.2.18")}
    _, waits, chose = kept.overwritten(seen(mine), fleet_of(ledger).kept, given, release="v0.2.18")
    assert chose == f"{CHOSE}`unmentioned=last` on bob."
    assert waits.endswith("is only the default: the participant has a choice of their own, below.")


def test_a_vm_whose_bridges_state_is_empty_is_not_called_unread(ledger):
    """Codex round 5: `systemctl is-active` printed nothing and `zab status` answered. The row is
    not compared, for that reason, and its choice isn't named: no line says there is none."""
    assert compared(ledger, vm("bob", bridge="?", chosen="all")) == [
        "**Not compared** (each may differ): bob (its bridge's state not read)."
    ]


def test_every_choice_is_named_the_defaults_own_value_too(ledger, layout):
    """Decided on #1701, after Codex rounds 1, 3 and 4: whatever the default
    is, or a rollout makes it, the participant keeps what they chose."""
    mine, line = vm("bob", chosen="last"), f"{CHOSE}`unmentioned=last` on bob."
    assert compared(ledger, mine) == [f"{NOW}bob has what the record says.", line]
    for words in ("", " unmentioned=last"):
        lines = plan_lines(ledger, f"!rollout v0.2.2 bob{words}", layout, mine)
        assert lines[1:] == [line]
    given = {"rows": {"bob": {"unmentioned": "all"}}, "defaults": kept.DEFAULTS}  # round 1
    assert kept.overwritten(seen(mine), fleet_of(ledger).kept, given)[1:] == [line]


def test_a_restart_is_never_said_to_change_a_participants_choice(ledger, layout):
    """Codex round 4: the default and the choice both `last`, the config edited to `all`. alice,
    who chose nothing, gets the edit at the restart."""
    vms = [
        vm(s, file={"unmentioned": "all"}, chosen=c) for s, c in (("alice", None), ("bob", "last"))
    ]
    stays = (" On bob, `unmentioned` is only the default: the participant has a choice of their "
             "own, below.")  # fmt: skip
    _, waits, chose = compared(ledger, *vms)
    assert waits == (
        "**In the config, not in effect yet:** `unmentioned=all` on alice, bob (its bridge runs "
        "with `last`). A restart of the bridge puts it in effect; for `raw-log`, `zab service "
        f"install`, as a rollout runs it.{stays}"
    )
    assert chose == f"{CHOSE}`unmentioned=last` on bob."
    _, waits, chose = plan_lines(ledger, "!rollout v0.2.2 alice bob", layout, *vms)
    assert waits.endswith(f"This rollout writes its own values there.{stays}")
    assert chose == f"{CHOSE}`unmentioned=last` on bob."
    # an edit of another setting says nothing of the choice
    _, waits, _ = compared(ledger, vm("bob", file={"steer": "off"}, chosen="last"))
    assert waits.endswith("as a rollout runs it.")


def test_a_choice_is_named_where_the_rest_cant_be_compared(ledger, layout):
    """Codex round 3: the choice is the store's, whatever the bridge does, and holds once it
    starts; the row stays not compared."""
    off = [vm("alice", bridge="failed", chosen="all"), vm("bob", bridge="failed", chosen="last"),
           vm("carol", settings={"running": None, "chosen": {"unmentioned": "all"}})]  # fmt: skip
    said, chose = compared(ledger, *off)
    assert said == ("**Not compared** (each may differ): alice, bob (its bridge not active); carol "
                    "(its running bridge reports none).")  # fmt: skip
    assert chose == f"{CHOSE}`unmentioned=all` on alice, carol; `unmentioned=last` on bob."
    said, chose = plan_lines(ledger, "!rollout v0.2.2 alice bob", layout, *off[:2])
    assert said.startswith("**Not compared** ") and said.endswith(" alice, bob (its bridge not "
                                                                  "active).")  # fmt: skip
    assert chose == f"{CHOSE}`unmentioned=all` on alice; `unmentioned=last` on bob."


def test_a_plan_of_every_workshop_says_each_ones(layout):
    """#1031: each workshop's read beside its own record, under its own Settings line."""
    action = build_fleetwide(every("!rollout v0.2.2 every-workshop"), [FLEET, OTHER],
                             layout=layout, bot=1)  # fmt: skip
    text = "".join(f"{planning.PART}{name}\n{read(*vms)}" for name, vms in (
        ("harvard-2026", [vm("alice", steer="off")]), ("zab-test", [vm("erin")])))  # fmt: skip
    of = {f.workshop.name: f for f in (FLEET, OTHER)}
    notes = planning.compare_settings(action, of, text, release="v0.2.2", if_idle=False).notes
    at = [n for n, note in enumerate(notes) if "**On the VMs**" in note]
    assert [notes[n - 1].split("** ")[0] for n in at] == ["**harvard-2026:", "**zab-test:"]
    assert all("**Settings** (kept" in notes[n - 1] for n in at)
    assert "`steer` off → on on alice (no record)." in notes[at[0]]
    assert "!rollout" not in notes[at[0]]  # the server's bot takes no command for one row
    assert notes[at[1]].startswith(f"**zab-test:** {PLAN}overwrites nothing on the row read ")


async def test_the_planner_posts_it_under_the_settings_line(fit_site, monkeypatch):
    """Through the bot: the plan message, from the status read its preparation made."""
    rows = [vm(s, steer="off") if s == "bob" else vm(s) for s in ("alice", "bob")]
    fleet_files(fit_site, "harvard-2026", ["alice", "bob"], "us-east-2")
    prepare = ScriptRunner.prepare

    async def read_too(self, plan, action, fleet):
        got = await prepare(self, plan, action, fleet)
        return planning.dataclasses.replace(got, status=read(*rows))

    monkeypatch.setattr(ScriptRunner, "prepare", read_too)
    _, message, _ = await plan_of(fit_site, ScriptRunner(), "!rollout v0.2.4 bob if-idle",
                                  sender=OLGA, bot=HARVARD, stream=HARVARD_CH)  # fmt: skip
    lines = message.split("\n")
    at = next(n for n, line in enumerate(lines) if line.startswith("**Settings** (kept"))
    assert lines[at + 1].startswith(f"{PLAN}also overwrites, on the row read: `steer` off → on ")
    assert "this rollout: `!rollout v0.2.4 bob steer=off if-idle`." in lines[at + 1]

"""The scenarios' chain of prerequisites (`conftest.requires`), offline (issue #356): what runs
and what skips, and why, while Q9's provisioning key is still Drew's to give."""

from __future__ import annotations

import asyncio
import datetime as dt
import inspect
import itertools
import json
import re
from types import SimpleNamespace

import pytest

from e2e.admin import conftest
from e2e.admin import test_scenarios_1_server as server
from e2e.admin import test_scenarios_1_upgrade as in_band
from e2e.admin import test_scenarios_2_bot as bot
from e2e.admin import test_scenarios_2_deploy_plans as deploy_plans
from e2e.admin import test_scenarios_2_hold as holds
from e2e.admin import test_scenarios_3_defaults as defaults
from e2e.admin import test_scenarios_3_late_joiner as joiner
from e2e.admin import test_scenarios_4_grow_disk as grow
from e2e.admin import test_scenarios_4_grow_disk_auto as grow_auto
from e2e.admin import test_scenarios_4_trust_fix as trust
from e2e.admin import test_scenarios_4_waking_rollout as waking
from e2e.admin import test_scenarios_4_without_interrupting as if_idle
from e2e.admin import test_scenarios_5_on_the_vms as on_the_vms
from e2e.admin import test_scenarios_8_console as console
from e2e.admin import test_scenarios_8_later as later
from e2e.admin import test_scenarios_8_set_workshop as set_workshop
from e2e.admin import test_scenarios_8_the_end as end
from e2e.admin import test_scenarios_8_the_end_of_month as month
from e2e.admin import test_scenarios_8_the_kept_fleet as kept
from e2e.admin import test_scenarios_9_checks as checks
from e2e.admin.fakes import FakeEc2
from e2e.admin.harness import rig as rigs
from e2e.admin.harness.aws_rig import AwsRig
from e2e.admin.harness.gate import Aws, ReadOnly
from e2e.harness import cleanup, limit

#: The scenario parts, in the order pytest runs them (file, then definition order).
PARTS = [
    fn
    for module in (
        server,
        in_band,
        bot,
        deploy_plans,
        holds,
        defaults,
        joiner,
        grow,
        grow_auto,
        trust,
        waking,
        if_idle,
        on_the_vms,
        later,
        end,
        month,
        kept,
        checks,
    )
    for name, fn in vars(module).items()
    if name.startswith("test_") and callable(fn)
]
#: The parts that skip themselves while the provisioning key is a placeholder (Q9).
Q9_GATED = (
    bot.test_a5_provision_zulip,
    end.test_a9_the_throwaway_rows_bots,
    kept.test_a18_the_bots_move_to_the_provisioner,
    later.test_a16_new_workshop,
    joiner.test_a20_a_late_joiner_gets_a_spare_with_the_waker,  # and the GitHub token
)


def test_the_parts_run_in_their_files_order():
    """Pytest runs the files in name order (conftest): A10b after A10, on the release it
    deployed; A23 after the bot scenarios (A8's waker among them) and before A20, whose idle
    stop it must not find on its VM; A20 before A9, which finds the fleet as A20 leaves it; A26
    after A21, so that A21 never meets a volume it grew (#998); A27 after A16 and before A9
    (#1043), on e2e2's entry alone; A9 after A16; A17 after A9,
    which ends the first workshop's VMs, and before A18, so that each runs at most three
    instances; then the checks that sweep what they did (A12, A13)."""
    modules = (server, in_band, bot, deploy_plans, holds, defaults, joiner, grow, grow_auto,
               trust, waking, if_idle, on_the_vms, later, set_workshop, end, month, kept,
               checks)  # fmt: skip
    assert sorted(m.__name__ for m in modules) == [m.__name__ for m in modules]


def reads(fn) -> set[str]:
    """What a part reads of the earlier ones' records (`DONE[...]`, not an assignment)."""
    return set(re.findall(r'DONE\["(\w+)"\](?!\s*=[^=])', inspect.getsource(fn)))


def establishes(fn) -> set[str]:
    """What a part records for the later ones when it passes (`DONE[...] = …`)."""
    return set(re.findall(r'DONE\["(\w+)"\]\s*=', inspect.getsource(fn)))


def walk(*, q9_answered: bool) -> dict[str, bool]:
    """Each part's name → whether it runs, every part that runs passing. A5's provisioning, A9's
    throwaway bots and A18's move skip themselves while the provisioning key is a placeholder
    (Q9), so they establish nothing then."""
    done: set[str] = set()
    ran = {}
    for fn in PARTS:
        runs = set(getattr(fn, "requires", ())) <= done
        if fn in Q9_GATED and not q9_answered:
            runs = False
        ran[fn.__name__] = runs
        if runs:
            done |= establishes(fn)
    return ran


#: Every part, and whether it runs while Q9 is open (its own skips, such as A14's `age` or a
#: later stage's hook, aside): a new part must say where it belongs (reviewer on #368).
WHILE_Q9_IS_OPEN = {
    "test_deploy_gate": True,
    "test_version_reads_the_github_tokens_expiry": True,  # A10's: the rig's token, or none (#1238)
    "test_upgrade_server_in_band": True,  # A10b, after A10: its test release repository aside
    "test_a2_the_first_import": True,
    "test_a3_binding": True,
    "test_a4_launch_and_protect": True,
    "test_a14_the_deployer_has_backups": True,
    "test_a2_a_duplicate_and_a_rename_are_refused": True,
    "test_a5_provision_zulip": False,
    "test_a5_provision_repos": False,
    "test_a5_invites_only_twice": False,  # #708: after the full runs, which need A5's bots
    "test_a5_invites_only_raises_a_test_login_to_admin": False,
    "test_a2_e_mail_changes": False,
    "test_a1_a_stranger_is_refused_once": True,
    "test_a1_a_glued_mention_is_told_the_space": True,  # the bot alone (#1560)
    "test_a1_a_command_sent_as_code_gets_the_hint": True,  # needs nothing but the bot (#546)
    "test_a1_a_participant_bot_is_never_obeyed": False,
    "test_a6_rollout": False,
    "test_a6_a_full_disk_names_its_free_space": True,  # A4's VMs only: status.py's read (#552)
    "test_a7_the_stop_plan_lists_no_running_turn": False,
    "test_a7_stop_and_start": True,
    "test_a15_two_workshops": True,
    "test_a8_a_start_that_cant_be_checked_alerts": True,  # zab-test-a is never bound
    "test_a8_a_start_with_no_message_alerts": False,  # the bots' keys and zulip_user_id: A5
    "test_a8_the_waker": False,
    "test_a8_the_waker_comes_up_after_a_busy_topic": False,  # #717: the same, and A5's bots
    # A10's part with a plan applying (#989): A4's VMs alone, for a `!protect on` it holds
    "test_a10_a_deploy_refuses_while_a_plan_applies": True,
    # A10's hold parts (#1337): A4's VMs alone, as the plans part
    "test_a10_a_hand_restart_holds_through_an_apply": True,
    "test_a10_a_granted_hold_refuses_a_second_restart": True,
    "test_a10_section_16_installs_a_secret_under_its_hold": True,
    # A23 (#704): A5's bots, for the waker and the rollout
    "test_a23_a_rollout_without_the_words_applies_the_defaults": False,
    # A20: A5's bots and A6's rollout first; its last part undoes what the others did, if any
    "test_a20_the_fleet_gets_the_waker_then_idle_stop": False,
    "test_a20_a_spare_stops_by_itself_after_its_warm_up": False,
    "test_a20_a_late_joiner_gets_a_spare_with_the_waker": False,
    "test_a20_the_fleet_as_a9_finds_it": True,
    # A21 (#553): a launched fleet is all it needs, and it leaves it as A20 does
    "test_a21_a_size_that_doesnt_grow_is_refused": True,
    "test_a21_a_running_vm_grows_online": True,
    "test_a21_a_stopped_vm_grows_at_its_next_boot": True,
    # A26 (#998): after A21, on zab-test-b rolled out by A6, with A5's bots (its DM)
    "test_a26_a_filling_disk_grows_by_itself_online": False,
    # A24 (#992): A4's VMs alone, as A21; it leaves them as A21 does
    "test_a24_the_trust_fix_as_a_plan": True,
    # A25 (#995): A4's VMs as A24 leaves them, and A5's bots for the rollout; it leaves them so
    "test_a25_a_rollout_starts_a_stopped_vm_and_stops_it_again": False,
    # A30 (#996): after A25, on A6's rollout, with A5's bots; it leaves the VMs as it finds them
    "test_a30_an_idle_vm_is_rolled_out_under_its_gate": False,
    "test_a30_a_busy_vm_is_skipped_and_left_alone": False,
    "test_a30_a_change_to_the_daemons_inputs_is_skipped": False,
    # A34 (#1163): after A30, on the same VMs and rollout; it leaves them as A30 does
    "test_a34_a_setting_changed_on_a_vm_is_said": False,
    "test_a16_new_workshop": False,  # the provisioner's key makes its bot and channels
    # A9: the provisioner's key makes the throwaway row's bots, which !deactivate-bots ends; the
    # final sync runs its --strict refusal of a row without a repository, then skips (Q9)
    "test_a9_two_approvers": True,
    "test_a9_the_throwaway_row": True,
    "test_a9_the_throwaway_rows_bots": False,
    "test_a9_the_throwaway_rows_start_here": False,  # its bots post it (#709)
    "test_a9_a_spare_comes_and_goes": True,
    "test_a9_uninstall": True,
    "test_a9_final_sync": True,
    "test_a9_export": True,
    "test_a9_teardown_refuses_an_unsynced_row": True,
    "test_a9_a_protected_vm_is_kept_and_a_stale_plan_refused": True,
    "test_a9_teardown_all_unsynced": True,
    "test_a9_retire": True,  # the happy path waits for the token; the rest runs (#559)
    "test_a9_deactivate_bots": False,
    "test_a9_a_rebind_is_not_offered_yet": True,
    "test_a9_the_rig_config_again": True,
    # A17 (#570): its own rows; without Q9 it checks what runs, and notes what it can't
    "test_a17_month_end": True,
    # A18: only the move needs the test provisioner's key; the rest, the development machine's and
    # the bot's
    "test_a18_a_vm_launched_without_the_servers_key": True,
    "test_a18_a_slug_of_another_workshop_is_refused": True,
    "test_a18_the_stage_lands_on_the_server": True,
    "test_a18_the_vm_joins_over_the_break_glass_key": True,
    "test_a18_a_rollout_through_the_bot": True,
    "test_a18_the_bots_move_to_the_provisioner": False,
    # A37 (#1031), in A18's module, before its wake: the rollout of every workshop needs A5's
    # bots for zab-admin-e2e's rows, and its `if-idle` part that rollout's release; the trust
    # fix needs no provisioning, as A24's doesn't
    "test_a37_one_rollout_of_every_workshop": False,
    "test_a37_if_idle_skips_the_busy_vm_and_goes_on": False,
    "test_a37_one_trust_fix_of_every_workshop": True,
    # A36 (#917), in A18's module, after A37 and before its wake: zab-test-c, joined; no bots
    "test_a36_a_kept_vm_named_by_its_elastic_ip": True,
    "test_a36_rekey_copies_the_pin_under_the_instance": True,
    "test_a36_status_and_a_rollout_reach_it_by_its_instance": True,
    "test_a36_a_rekeyed_vm_keeps_its_elastic_ip": True,
    "test_a36_its_elastic_ip_released_while_stopped": True,
    "test_a36_launch_leaves_the_rekeyed_row_alone": True,
    "test_a36_a_row_whose_elastic_ip_went_without_rekey_fails_launch": True,
    "test_a18_the_waker_wakes_it": True,
    "test_a18_the_servers_key_comes_off": True,
    "test_a18_its_bots_are_deactivated": True,
    "test_role_confinement": True,
    "test_role_sees_only_the_fleet": True,
    "test_imds_only_for_the_key_holders": True,
    "test_no_secret_anywhere": True,
    "test_no_secret_in_the_run_files": True,
}


def test_while_q9_is_open_the_power_parts_run_and_the_rest_skip():
    assert walk(q9_answered=False) == WHILE_Q9_IS_OPEN


def test_each_part_requires_what_it_reads():
    """A part that reads an earlier part's record (`DONE["roster"]`) declares it, so it skips,
    naming it, instead of failing on a KeyError (reviewer on #368)."""
    for fn in PARTS:
        missing = reads(fn) - set(getattr(fn, "requires", ()))
        assert not missing, f"{fn.__name__} reads {sorted(missing)} without requiring it"
    assert reads(bot.test_a2_e_mail_changes) == {"roster"}  # the check reads what it should


def test_once_q9_is_answered_every_part_runs():
    assert all(walk(q9_answered=True).values())


def test_the_rollout_is_what_the_turns_check_and_the_waker_wait_for():
    assert "rolled_out" in establishes(bot.test_a6_rollout)
    assert "rolled_out" in bot.test_a7_the_stop_plan_lists_no_running_turn.requires
    assert "rolled_out" in bot.test_a8_the_waker.requires
    assert bot.test_a7_stop_and_start.requires == ("launched",)


@pytest.fixture
def done(monkeypatch):
    state: dict = {}
    monkeypatch.setattr(conftest, "DONE", state)
    return state


def test_the_skips_name_their_reason(done):
    done.update(roster=True, launched=True, participants=["i-a", "i-b"])
    with pytest.raises(pytest.skip.Exception, match="rolled_out"):
        asyncio.run(bot.test_a7_the_stop_plan_lists_no_running_turn(
            scenario=None, tester=None, rigged=None, nonce="x"))  # fmt: skip
    with pytest.raises(pytest.skip.Exception, match="provisioned, rolled_out"):
        asyncio.run(bot.test_a8_the_waker(scenario=None, tester=None, tester2=None, rigged=None,
                                          server=None, aws=None, nonce="x"))  # fmt: skip
    with pytest.raises(pytest.skip.Exception, match="Q9"):
        asyncio.run(bot.test_a5_provision_zulip(
            scenario=None, tester=None, tester2=None,
            rigged=SimpleNamespace(provisioner=False), nonce="x"))  # fmt: skip
    with pytest.raises(pytest.skip.Exception, match="throwaway_bots"):
        asyncio.run(end.test_a9_deactivate_bots(scenario=None, rigged=None, server=None,
                                                tester=None, tester2=None, nonce="x"))  # fmt: skip
    done.update(throwaway="zab-test-tmp-1")
    with pytest.raises(pytest.skip.Exception, match="Q9"):
        asyncio.run(end.test_a9_the_throwaway_rows_bots(
            scenario=None, rigged=SimpleNamespace(provisioner=False), server=None, tester=None,
            nonce="x"))  # fmt: skip
    with pytest.raises(pytest.skip.Exception, match="kept_rolled_out"):
        asyncio.run(kept.test_a18_the_waker_wakes_it(scenario=None, tester2=None, rigged=None,
                                                    server=None, aws=None, nonce="x"))  # fmt: skip
    done.update(kept_bots={"codex": "c@x", "claude": "k@x"})
    with pytest.raises(pytest.skip.Exception, match="Q9"):
        asyncio.run(kept.test_a18_the_bots_move_to_the_provisioner(
            scenario=None, admin_rig=None, tester=None, tester2=None, laptop=None,
            rigged=SimpleNamespace(provisioner=False)))  # fmt: skip


def test_a9_needs_two_approvers_where_it_tears_down():
    """Every A9 part that approves a destructive plan waits for the two-approver admin.toml,
    and nothing in A9 reads it back: its last part puts the rig's back whatever came before."""
    destructive = (end.test_a9_a_spare_comes_and_goes, end.test_a9_teardown_all_unsynced,
                   end.test_a9_a_protected_vm_is_kept_and_a_stale_plan_refused,
                   end.test_a9_retire, end.test_a9_deactivate_bots)  # fmt: skip
    assert all("two_approvers" in fn.requires for fn in destructive)
    assert "two_approvers" in establishes(end.test_a9_two_approvers)
    assert not hasattr(end.test_a9_the_rig_config_again, "requires")
    assert [fn.__name__ for fn in PARTS if fn.__module__ == end.__name__][-1] == (
        "test_a9_the_rig_config_again"
    )


def vm(slug: str, state: str, workshop: str = "zab-admin-e2e") -> dict:
    tags = {"participant": slug, "workshop": workshop, "zab-role": "test"}
    tags = [{"Key": k, "Value": v} for k, v in tags.items()]
    return {"InstanceId": f"i-{slug}-{workshop}", "State": {"Name": state}, "Tags": tags}


def seen(*vms: dict) -> AwsRig:
    """The rig's read-only AWS view, on an EC2 that shows `vms` and never changes."""
    ec2, ticks = FakeEc2(), itertools.count(0, 60)
    ec2.instances = list(vms)
    return AwsRig(Aws(ReadOnly(), ec2, None), None, sleep=lambda s: None,
                  clock=lambda: next(ticks))  # fmt: skip


def test_a18_skips_naming_what_is_up_when_more_would_run(monkeypatch):
    """§7: at most three instances run; A18 comes after A9, or A7's stop."""
    aws = seen(vm("zab-test-a", "running"), vm("zab-test-b", "pending"))
    with pytest.raises(pytest.skip.Exception, match=r"; 2 admin scenario VMs up$"):
        asyncio.run(kept.test_a18_a_vm_launched_without_the_servers_key(
            scenario=None, admin_rig=None, rigged=None, aws=aws, tester=None, tester2=None,
            laptop=None))  # fmt: skip


def test_a17_skips_naming_what_is_up_when_more_would_run():
    """§7 (review of #839, N8): A17 runs two instances of its own beside the server, so any
    other one of the rig's skips it, named; so does one of its own names, still up: a launch
    leaves none out of the count (#1625). A stopped one doesn't count."""
    aws = seen(vm("zab-test-r", "running"), vm("zab-test-a", "stopped"))
    with pytest.raises(pytest.skip.Exception, match=r": 1 admin scenario VM up besides the server"):
        asyncio.run(month.test_a17_month_end(
            scenario=None, admin_rig=None, rigged=None, server=None, aws=aws, tester=None,
            tester2=None, nonce="x"))  # fmt: skip
    assert seen(vm("zab-test-a", "stopped")).crowd(launching=2) == ""


def test_a4_skips_beside_a_files_host_started_since_the_runs_start(monkeypatch):
    """#1444: the runner refuses the selection; a host started by hand after that is met here,
    before A4 launches two VMs beside it and the server. From Jan 4, 2027: until then a host that
    the run doesn't name is the participant side's (#1711)."""
    monkeypatch.setattr(limit, "utcnow", lambda: dt.datetime(2027, 1, 4, tzinfo=dt.UTC))
    host = vm("x", "pending", "none")
    host["Tags"] = [{"Key": "Name", "Value": "zab-test-files-cold"}, host["Tags"][-1]]
    with pytest.raises(pytest.skip.Exception, match=r": 1 test files host up besides the server"):
        asyncio.run(bot.test_a4_launch_and_protect.__wrapped__(
            scenario=None, tester=None, rigged=None, server=None, aws=seen(host),
            nonce="x"))  # fmt: skip


async def test_a17s_waits_match_what_the_bot_says(tmp_path):
    """Codex round 2 on #839: each pattern A17 waits for, and each text it looks for in what
    comes, against the text the bot builds with its own functions, so that one that can't
    match fails here, not at the end of a live wait."""
    import dataclasses
    import re
    import sqlite3

    from zab.admin import monthend, planning
    from zab.admin.grammar import keep_until_end

    r, n, schedule = month.R, month.N, "P-60"
    entry = monthend.Entry(
        workshop="zab-admin-e2e", slug=r, plan=60, keep_until="2026-11-30T15:10",
        ends=keep_until_end("2026-11-30T15:10"), vms="i-1", tagged="i-1", bots=(),
        zulip_user_id="2002", warned=(), state=monthend.SCHEDULED, note="", changed=0.0,
    )  # fmt: skip
    notice = monthend.notice(entry, "zab-admin-e2e", "MathAgents/zab-test-r")
    assert re.search(month.NOTICE_RE, notice) and month.bots_named(r) in notice, notice[:200]
    heard = {f"{monthend.NOTICE} {monthend.SENT}": [r], f"{monthend.NOTICE} {monthend.NO_ID}": [n]}
    line = monthend.look_line(schedule, heard)
    assert re.search(month.looked(schedule), line), line
    assert not re.search(month.dropped_out(schedule), line), line
    assert month.warned(r) in line and month.unreached(n) in line, line
    later = "2026-12-01T15:10"
    fleet = SimpleNamespace(rows=[SimpleNamespace(slug=n, excluded=False, keep_until=later)],
                            present=lambda slug: True, retired={})  # fmt: skip
    why = monthend.changed(dataclasses.replace(entry, slug=n), fleet, {})
    line = monthend.look_line(schedule, {"dropped": [f"{n} ({why})"]})  # as `month_end` puts it
    assert re.search(month.dropped_out(schedule), line), line
    assert month.dropped_why(n, later) in line, line
    line = monthend.look_line(schedule, {f"{monthend.NOTICE} {monthend.REFUSED}": [n]})  # #883
    assert re.search(month.refused_out(schedule), line) and month.stopped_by(n) in line, line
    assert f"`!retire {n}`" in monthend.refused_note(n, monthend.NOTICE)
    assert month.TRIES == monthend.TRIES and month.NO_SUCH_USER.isdigit()
    assert f": {monthend.counted(2)} scheduled" == month.SCHEDULED
    assert planning.NONE.startswith("**Commands:** none")
    assert set(month.ENDED) == {monthend.STOPPED, monthend.DONE, monthend.DROPPED,
                                monthend.CANCELLED}  # fmt: skip

    @dataclasses.dataclass(frozen=True)
    class Planned:  # the fields of an `Action` that `Planning._noted` reads
        workshop: str
        targets: tuple[str, ...]
        notes: tuple[str, ...] = ()

    roster = tmp_path / "roster.csv"
    roster.write_text(f"slug,zulip_user_id\n{r},2002\n{n},\n")
    db = sqlite3.connect(":memory:")
    monthend.setup(db)
    planner = SimpleNamespace(server=SimpleNamespace(store=SimpleNamespace(db=db)))
    noted = await planning.Planning._noted(
        planner, Planned("zab-admin-e2e", (r, n)), SimpleNamespace(workshop=SimpleNamespace(
            roster=str(roster))),
    )  # fmt: skip
    assert any(month.unwarned(n) in note for note in noted.notes), noted.notes


def test_a17_reads_a_missing_roster_as_empty():
    """Live run 1: the rig's setup leaves no `roster.csv`, which A17 alone reads as none; any
    other failure to read it fails A17."""
    from e2e.harness.vm import Result

    def server(result):
        return SimpleNamespace(run=lambda argv, **kw: result)

    missing = Result(1, "", "cat: /var/lib/zab-admin/ws/zab-admin-e2e/roster.csv: No such file "
                            "or directory\n")  # fmt: skip
    assert month.roster_text(server(missing)) == ""
    assert month.roster_text(server(Result(0, "slug,email\n", ""))) == "slug,email\n"
    with pytest.raises(AssertionError, match="Permission denied"):
        month.roster_text(server(Result(1, "", "cat: roster.csv: Permission denied")))
    # the review of live run 1: only cat's own word for the roster's path, with its exit 1
    warning = "Warning: Identity file /home/x/.ssh/k not accessible: No such file or directory"
    for refused in (Result(255, "", warning), Result(1, "", warning),
                    Result(2, "", missing.stderr),
                    Result(1, "", "cat: /tmp/other.csv: No such file or directory")):  # fmt: skip
        with pytest.raises(AssertionError, match=r"roster\.csv can.t be read"):
            month.roster_text(server(refused))
    assert month.roster_text(server(Result(1, "", f"{warning}\n{missing.stderr}"))) == ""


def test_a17_alone_imports_its_two_rows_into_no_roster(monkeypatch):
    """Live run 1, through A17 itself with fakes: with no roster on the server and no other
    VM running, it gets as far as its import, of its two rows alone."""
    from e2e.admin.fakes import fake_ids
    from e2e.harness.vm import Result

    imported = []

    class Imported(Exception):
        pass

    async def import_roster(t, rows, name):
        imported.extend(rows)
        raise Imported

    monkeypatch.setattr(month, "import_roster", import_roster)
    missing = Result(1, "", f"cat: {month.WS}/roster.csv: No such file or directory\n")
    server = SimpleNamespace(run=lambda argv, **kw: missing)
    with pytest.raises(Imported):
        asyncio.run(month.test_a17_month_end(
            scenario=None, admin_rig=SimpleNamespace(region="us-east-1"),
            rigged=SimpleNamespace(ids=fake_ids), server=server,
            aws=seen(), tester=SimpleNamespace(), tester2=None,
            nonce="x"))  # fmt: skip
    assert [row["slug"] for row in imported] == [month.R, month.N]


def test_a17_binds_zab_test_r_with_no_other_row_holding_its_id():
    """The full run after A9: `zab-test-b` holds zab-tester2's Zulip ID. A17's set-up gives it
    to `zab-test-r` and clears it from `zab-test-b`, so that no two rows share one, which
    `keep_until.py` refuses; a row with none, or another, keeps what it has."""
    fields = ["slug", "email", "zulip_user_id"]
    rows = [
        {"slug": "zab-test-a", "email": "a@example.com", "zulip_user_id": ""},
        {"slug": "zab-test-b", "email": "b@example.com", "zulip_user_id": "1207965"},
        {"slug": "zab-test-c", "email": "c@example.com", "zulip_user_id": "1234567"},
        {"slug": month.R, "email": "r@example.com", "zulip_user_id": ""},
    ]
    assert month.rebound(fields, rows, month.R, "1207965") == ["zab-test-b"]
    ids = {r["slug"]: r["zulip_user_id"] for r in rows}
    assert ids == {"zab-test-a": "", "zab-test-b": "", "zab-test-c": "1234567",
                   month.R: "1207965"}  # fmt: skip
    alone = [{"slug": month.R, "email": "r@example.com"}]  # no column yet: A17 alone
    names = ["slug", "email"]
    assert month.rebound(names, alone, month.R, "1207965") == [] and "zulip_user_id" in names
    assert "def rebound(" in month.EDIT and "rebound(fields, rows, slug, uid[0])" in month.EDIT


def test_a17s_edit_script_runs_as_on_the_server(tmp_path):
    """`EDIT` itself, as zab-admin runs it on the server, against a roster of the full run
    after A9: it binds `zab-test-r`, clears `zab-test-b`, and says so. A write that fails, here
    on a row with more cells than the header, leaves the roster and no temporary file (#1433)."""
    import csv
    import json
    import subprocess
    import sys

    roster = tmp_path / "roster.csv"
    roster.write_text(
        f"slug,email,zulip_user_id\nzab-test-b,b@example.com,1207965\n{month.R},r@example.com,\n"
    )
    script = month.EDIT.replace('"/var/lib/zab-admin/ws/zab-admin-e2e/"', repr(f"{tmp_path}/"))
    done = subprocess.run(  # noqa: S603 - this interpreter, A17's own script
        [sys.executable, "-I", "-c", script, str(roster), month.R, "1207965"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(done.stdout) == {"cleared": ["zab-test-b"]}
    with roster.open(newline="") as f:
        ids = {r["slug"]: r["zulip_user_id"] for r in csv.DictReader(f)}
    assert ids == {"zab-test-b": "", month.R: "1207965"}
    roster.write_text(f"slug,host,ip\n{month.R},ws-r,198.51.100.9\n")  # the other edit
    done = subprocess.run(  # noqa: S603 - this interpreter, A17's own script
        [sys.executable, "-I", "-c", script, str(roster), month.R],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(done.stdout) == {"cleared": []}
    assert roster.read_text().splitlines()[1] == f"{month.R},,"
    text = f"slug,host,ip\n{month.R},ws-r,198.51.100.9,one cell too many\n"
    roster.write_text(text)
    done = subprocess.run(  # noqa: S603 - this interpreter, A17's own script
        [sys.executable, "-I", "-c", script, str(roster), month.R],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 1 and "fields not in fieldnames" in done.stderr, done.stderr
    assert [p.name for p in tmp_path.iterdir()] == ["roster.csv"] and roster.read_text() == text


def test_every_scenario_that_uses_a_scenario_vm_is_among_those_that_need_them():
    """#1444: `rigs.NEEDS_VMS`, which no run has while a files host is up, against the parts
    themselves: every scenario with a part that needs a VM, but the three that run without
    their VM parts too; and no VM is launched but by a scenario of the list (A3 only plans one)."""
    needs, vms = set(), {"launched", "kept_launched"}
    for _ in PARTS:  # what follows from a VM needs one, however long the chain
        for fn in PARTS:
            if vms & set(getattr(fn, "requires", ())):
                vms |= establishes(fn)
    for fn in (*PARTS, *(f for n, f in vars(console).items() if n.startswith("test_a"))):
        (mark,) = [m for m in fn.pytestmark if m.name == "admin_scenario"]
        number = rigs.LABELS[mark.args[0].lower()]
        launches = re.search(r'\.run\(f?"!launch|laptop\.launch\(', inspect.getsource(fn))
        if launches or vms & set(getattr(fn, "requires", ())):
            needs.add(number)
    without = {rigs.LABELS[label] for label in ("a1", "a2", "a10")}
    assert needs == set(rigs.NEEDS_VMS) | without


def test_a18_runs_beside_one_other_vm():
    """The boundary (review of #381): A8 leaves zab-test-b running, A7 stopped the rest; with
    the server and zab-test-c, that is three, which §7 allows."""
    for fleet in ([], [vm("zab-test-b", "running"), vm("zab-test-a", "stopped")],
                  [vm("zab-test-a", "stopping"), vm("zab-test-b", "stopped")]):  # fmt: skip
        assert seen(*fleet).crowd(launching=1) == ""
    two = [vm("zab-test-a", "pending"), vm("zab-test-b", "running")]
    assert seen(*two).crowd(launching=1) == "2 admin scenario VMs"
    # one other scenario VM, and nothing else (Codex round 2 on #1625)
    build = vm("x", "running", "zab-test")
    build["Tags"].append({"Key": "role", "Value": "ami-build"})
    assert seen(build).crowd(launching=1) == "1 image build instance"


def test_a37_runs_in_a18s_module_from_its_rollout_to_its_wake():
    """#1031 item 7: only from A18's rollout of zab-test-c to its key's removal does the second
    workshop have a VM the server reaches; A37's parts come before the wake, which stops a
    running zab-test-c first, and its `if-idle` part after the rollout that gave every VM the
    release with the gate."""
    names = [fn.__name__ for fn in PARTS if fn.__module__ == kept.__name__]
    a37 = [name for name in names if name.startswith("test_a37_")]
    at = names.index(a37[0])
    assert names[at : at + 3] == a37, names
    assert a37 == ["test_a37_one_rollout_of_every_workshop",
                   "test_a37_if_idle_skips_the_busy_vm_and_goes_on",
                   "test_a37_one_trust_fix_of_every_workshop"]  # fmt: skip
    assert names.index("test_a18_a_rollout_through_the_bot") < at
    a36 = [name for name in names if name.startswith("test_a36_")]  # after A37 (below)
    assert names[at + 3 + len(a36)] == "test_a18_the_waker_wakes_it"
    assert names.index("test_a18_the_servers_key_comes_off") > at + 3
    rollout, if_idle, trust_fix = (getattr(kept, name) for name in a37)
    assert set(rollout.requires) == {"launched", "provisioned", "kept_rolled_out"}
    assert establishes(rollout) == {"every_workshop"} and if_idle.requires == ("every_workshop",)
    assert set(trust_fix.requires) == {"launched", "kept_joined"}  # no bots: as A24's


def test_a36_runs_in_a18s_module_after_a37_and_before_its_wake():
    """#917: A36 rehearses a kept VM's move off its Elastic IP on zab-test-c, which only A18's
    join makes a VM the server reaches; after A37, whose trust fix stops it, and before A18's
    wake, which wants the row named by its instance and the VM stopped by the bot. Each part
    needs the one before it: the row named by its address, then by its instance, then the pin
    at the address gone, then the address released."""
    names = [fn.__name__ for fn in PARTS if fn.__module__ == kept.__name__]
    a36 = [name for name in names if name.startswith("test_a36_")]
    at = names.index(a36[0])
    assert names[at : at + len(a36)] == a36 and len(a36) == 7, names
    assert names[at - 1] == "test_a37_one_trust_fix_of_every_workshop"
    assert names[at + len(a36)] == "test_a18_the_waker_wakes_it"
    parts = [getattr(kept, name) for name in a36]
    assert parts[0].requires == ("kept_joined",) and establishes(parts[0]) == {"a36_kept"}
    assert establishes(parts[1]) == {"a36_rekeyed"} and establishes(parts[2]) == {"a36_by_instance"}
    assert "a36_rekeyed" in parts[2].requires and "a36_by_instance" in parts[4].requires
    assert establishes(parts[4]) == {"a36_released"}
    assert all("a36_released" in fn.requires for fn in parts[5:])


async def test_a37_skips_where_a9_ended_the_first_workshops_vms(done, monkeypatch):
    """A full run: A9 terminates zab-test-a and zab-test-b before A18 (by file name); A37 then
    skips, naming the selection that runs it. Gone without A9's teardown, it fails (Codex
    round 4): A4 launched them in this run."""
    monkeypatch.setattr(kept, "DONE", done)  # the module's own name for it
    done.update(launched=True, provisioned={}, kept_rolled_out=True, kept_joined=True)
    aws = SimpleNamespace(participants=lambda: [vm("zab-test-c", "stopped", "zab-admin-e2e2")])
    args = dict(scenario=None, tester=None, tester2=None, rigged=None, admin_rig=None,
                server=None, aws=aws, nonce="x")  # fmt: skip
    parts = (kept.test_a37_one_rollout_of_every_workshop,
             kept.test_a37_one_trust_fix_of_every_workshop)  # fmt: skip
    for part in parts:
        with pytest.raises(pytest.fail.Exception, match=r"zab-test-a, zab-test-b gone from EC2"):
            await part(**args)
    done.update(torn_down=True)  # A9's step 6
    for part in parts:
        with pytest.raises(pytest.skip.Exception, match=r"zab-test-a, zab-test-b are gone"):
            await part(**args)
    assert "`--scenarios A2,A4-A7,A18,A37`" in kept.first_workshop_gone(aws)
    there = [vm("zab-test-a", "stopped"), vm("zab-test-b", "stopped")]
    assert kept.first_workshop_gone(SimpleNamespace(participants=lambda: there)) == ""


class Marks:
    """`admin_json` for A37's `EXCLUDE`: each call, in order with `log`'s other events, as the
    script answers it, the mark read back; a server named `down` fails, and one named `stuck`
    reads the mark back `yes` whatever it was set to."""

    def __init__(self, log: list) -> None:
        self.log = log

    def __call__(self, server, script, *args):
        assert script == kept.EXCLUDE
        self.log.append(("mark", *args))
        if server == "down":
            raise AssertionError("as zab-admin: exit 255")
        return {args[0]: "yes" if server == "stuck" else args[1]}


async def test_a37_leaves_its_vms_stopped_each_tried_whatever_the_others_do(monkeypatch):
    """zab-test-b's mark cleared first, by the script (Codex rounds 1 and 2), and read back
    empty, in the notes (#1342); then, through its own workshop's bot, each VM still running (or
    starting) is stopped. One step that fails, a mark read back set, or an earlier step's
    problem (the job's, #1342), is a `Leftover` naming it, a run problem, and the others are
    done all the same (`cleanup.left`)."""
    from e2e.harness.cleanup import Leftover

    states = {"zab-test-a": "running", "zab-test-b": "stopped", "zab-test-c": "pending"}
    log: list = []

    async def until_state(aws, slug, wanted):
        states[slug] = wanted  # EC2 gets there

    monkeypatch.setattr(kept, "state_of", lambda aws, slug: states[slug])
    monkeypatch.setattr(kept, "until_state", until_state)
    monkeypatch.setattr(kept, "admin_json", Marks(log))
    t, t2, notes = Bot(), Bot(), []
    await kept.every_stopped(t, t2, None, "server", notes)
    assert (t.sent, t2.sent) == (["!stop zab-test-a"], ["!stop zab-test-c"])
    assert set(states.values()) == {"stopped"} and log == [("mark", "zab-test-b", "")]
    assert notes == ["zab-test-b's `excluded` cell, read back: empty"]
    states.update({"zab-test-a": "running", "zab-test-c": "running"})
    t, t2 = Bot(fails=True), Bot()
    with pytest.raises(Leftover, match=r"zab-test-a: AssertionError: !stop zab-test-a: the bot"):
        await kept.every_stopped(t, t2, None, "server", [])
    assert t2.sent == ["!stop zab-test-c"] and states["zab-test-c"] == "stopped"
    states.update({"zab-test-a": "running"})
    t = Bot()
    with pytest.raises(Leftover, match=r"zab-test-b's mark: AssertionError: as zab-admin"):
        await kept.every_stopped(t, Bot(), None, "down", [])
    assert t.sent == ["!stop zab-test-a"]  # the stops tried all the same
    notes = []
    with pytest.raises(Leftover, match=r"zab-test-b's mark read back: \{'zab-test-b': 'yes'\}"):
        await kept.every_stopped(Bot(), Bot(), None, "stuck", notes)
    assert notes == ["zab-test-b's `excluded` cell, read back: 'yes'"]
    job = ["e2e-a37-hold on zab-test-a: AssertionError: x"]
    with pytest.raises(Leftover, match=r"\(e2e-a37-hold on zab-test-a: AssertionError: x\)$"):
        await kept.every_stopped(Bot(), Bot(), None, "server", [], job)
    assert job == ["e2e-a37-hold on zab-test-a: AssertionError: x"]  # the caller's, unchanged


class Busy:
    """A `Talk` whose rollout fails, as a part's own failure; its other commands recorded."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def run(self, command: str, phrase: bool = True):
        self.sent.append(command)
        if command.startswith("!rollout"):
            raise AssertionError("the part's own failure")

    async def request(self, command: str):
        return await self.run(command)


def a_held_job(monkeypatch, module, stops: bool = False) -> list[tuple]:
    """The busy VM of A30's or A37's `if-idle` part, its job started on it, as `module` reaches
    it: its SSH answers, `zab job start` prints the job's id, the read finds the job running;
    `zab job stop` fails, a connection that never came, unless it `stops`. Each command sent to
    the VM, in order."""
    sent: list[tuple] = []

    async def nothing(*args, **kwargs):
        return None

    def on_vm(server, ip, *argv):
        sent.append(argv)
        if argv in (tuple(if_idle.JOB_STOP), tuple(kept.JOB_STOP)) and not stops:
            raise AssertionError("ssh: connect timed out")
        said = "Started background job (id 0a1b2c3d4e5f).\n"
        return SimpleNamespace(ok=True, returncode=0, stdout=said, stderr="")

    def read(server, ip):
        return {"jobs": ["zab-job-0a1b2c3d4e5f.service"]}

    for where in (module, if_idle):  # the part's own, and `job_gone`'s (A30's)
        monkeypatch.setattr(where, "on_vm", on_vm)
        monkeypatch.setattr(where, "read", read)
    monkeypatch.setattr(module, "ip_of", lambda server, slug: "i-0a@198.51.100.7")
    monkeypatch.setattr(trust, "ssh_answers", nothing)
    monkeypatch.setattr(if_idle, "ssh_answers", nothing)
    monkeypatch.setattr(if_idle, "room_for", nothing)
    return sent


async def test_a_parts_own_failure_outlives_its_jobs_clean_up(done, monkeypatch):
    """Codex round 6 on #1316: A37's `if-idle` part, and A30's busy part whose code it copied,
    fail; then the job's stop fails too. The VMs' clean-up runs all the same, and the `Leftover`
    names the job, the part's own failure its `after`, which the report's row keeps
    (`conftest.left_behind`, #1171), never replaced by the clean-up's."""
    from e2e.harness.cleanup import Leftover

    done.update(launched=True, provisioned={}, rolled_out=True, every_workshop=True)
    scenario = SimpleNamespace(notes=[], timing=lambda *args, **kwargs: None)
    sent = a_held_job(monkeypatch, kept)

    async def every_room(*args, **kwargs):
        return None

    monkeypatch.setattr(kept, "every_room", every_room)
    monkeypatch.setattr(kept, "ec2_now", lambda aws: "none")
    monkeypatch.setattr(kept, "state_of", lambda aws, slug: "stopped")
    monkeypatch.setattr(kept, "admin_json", Marks([]))
    admins = Busy()
    monkeypatch.setattr(kept, "talks", lambda *args: (Bot(), Bot(), admins))
    rigged = SimpleNamespace(release="v0.2.27rc46")
    with pytest.raises(Leftover) as found:
        await kept.test_a37_if_idle_skips_the_busy_vm_and_goes_on(
            scenario=scenario, tester=None, tester2=None, rigged=rigged, admin_rig=None,
            server="server", aws=None, nonce="x")  # fmt: skip
    assert found.value.after == "AssertionError: the part's own failure"
    assert "zab-job-0a1b2c3d4e5f.service on zab-test-a: AssertionError: ssh" in str(found.value)
    assert sent[-1] == tuple(kept.JOB_STOP)
    assert scenario.notes[-1] == "zab-test-b's `excluded` cell, read back: empty"  # it ran on
    # A30's busy part: found stopped, so stopped again after the job's stop failed
    sent = a_held_job(monkeypatch, if_idle)
    states = iter(["stopped", "running"])
    stops: list[str] = []

    async def wait_state(aws, slug, state):
        stops.append(f"{slug} {state}")

    monkeypatch.setattr(if_idle, "vm_state", lambda aws, slug: next(states))
    monkeypatch.setattr(if_idle, "wait_state", wait_state)
    bot_ = Busy()
    monkeypatch.setattr(if_idle, "talk", lambda *args: bot_)
    with pytest.raises(Leftover) as found:
        await if_idle.test_a30_a_busy_vm_is_skipped_and_left_alone(
            scenario=scenario, tester=None, rigged=rigged, server="server", aws=None, nonce="x"
        )
    assert found.value.after == "AssertionError: the part's own failure"
    assert "zab-job-0a1b2c3d4e5f.service on zab-test-a: AssertionError: ssh" in str(found.value)
    assert sent[-1] == tuple(if_idle.JOB_STOP)
    assert bot_.sent[-1] == "!stop zab-test-a" and stops == ["zab-test-a stopped"]


async def cancelled(part, waiting: asyncio.Event) -> BaseException:
    """`part` run until it waits, cancelled there once, as an interrupt cancels a scenario
    (`asyncio.Runner`, which raises KeyboardInterrupt if the cancel comes out): what came out."""
    task = asyncio.ensure_future(part)
    async with asyncio.timeout(10):
        await waiting.wait()
        task.cancel()
        with pytest.raises((asyncio.CancelledError, cleanup.Leftover)) as out:
            await task
    return out.value


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("step", ["A30's job", "A30's raw-log=off", "A37's job", "A37's VM"])
async def test_an_interrupt_in_a_parts_clean_up_still_stops_its_vms(done, monkeypatch, step, fails):
    """#1430 (Codex round 5 on #1419): an interrupt cancels the wait of one clean-up step, the
    job's, the record's or a VM's; every later VM's stop is still sent and waited for. Where a
    step before or after `fails`, the `Leftover` in the cancel's place ends the run (Codex
    round 1 on #1745), or pytest would go on to the next scenario."""
    done.update(launched=True, provisioned={}, rolled_out=True, every_workshop=True)
    states = dict.fromkeys(("zab-test-a", "zab-test-b", "zab-test-c"), "stopped")
    waiting, sent = asyncio.Event(), []

    async def unanswered(*args, **kwargs):
        waiting.set()
        await asyncio.sleep(30)  # cancelled at once

    async def nothing(*args, **kwargs):
        return None

    async def reached(aws, slug, state):
        if step == "A37's VM" and slug == "zab-test-a" and state == "stopped":
            await unanswered()
        states[slug] = state

    class Talks(Busy):
        async def run(self, command: str, phrase: bool = True):
            sent.append(command)
            if command.endswith("raw-log=off"):
                await unanswered()
            if command.startswith("!rollout"):
                states.update(dict.fromkeys(states, "running"))  # the VMs the part started
                raise AssertionError("the part's own failure")
            if fails and command == stops[-1]:
                raise AssertionError("no answer")

    module = kept if step.startswith("A37") else if_idle
    a_held_job(monkeypatch, module, stops=not fails or step.endswith("job"))
    # `job_gone`'s wait
    monkeypatch.setattr(if_idle, "until", unanswered if step.endswith("job") else nothing)
    monkeypatch.setattr(kept, "every_room", nothing)
    monkeypatch.setattr(kept, "ec2_now", lambda aws: "none")
    monkeypatch.setattr(kept, "state_of", lambda aws, slug: states[slug])
    monkeypatch.setattr(kept, "until_state", reached)
    monkeypatch.setattr(kept, "admin_json", Marks([]))
    monkeypatch.setattr(kept, "talks", lambda *args: (Talks(), Talks(), Talks()))
    monkeypatch.setattr(if_idle, "vm_state", lambda aws, slug: states[slug])
    monkeypatch.setattr(if_idle, "wait_state", reached)
    monkeypatch.setattr(if_idle, "talk", lambda *args: Talks())
    monkeypatch.setattr(if_idle, "quiet", nothing)
    monkeypatch.setattr(if_idle, "daemon_of", lambda *args: None)
    args = dict(scenario=SimpleNamespace(notes=[], timing=lambda *args, **kwargs: None),
                rigged=SimpleNamespace(release="v0.2.27rc46"), tester=None, server="server",
                aws=None, nonce="x")  # fmt: skip
    if module is kept:
        part = kept.test_a37_if_idle_skips_the_busy_vm_and_goes_on(
            **args, tester2=None, admin_rig=None
        )
        stops = [f"!stop {slug}" for slug in states]
    elif step == "A30's job":
        part = if_idle.test_a30_a_busy_vm_is_skipped_and_left_alone(**args)
        stops = ["!stop zab-test-a"]
    else:
        part = if_idle.test_a30_a_change_to_the_daemons_inputs_is_skipped(**args)
        stops = ["!stop zab-test-b"]
    out = await cancelled(part, waiting)
    assert [command for command in sent if command.startswith("!stop")] == stops
    left = {"zab-test-a"} if step == "A37's VM" else set()  # its own wait, cancelled
    if fails:
        left.add(stops[-1].split()[1])
        assert isinstance(out, cleanup.Leftover) and out.stops and "no answer" in str(out), out
        assert out.after == "CancelledError"
    else:
        assert isinstance(out, asyncio.CancelledError)
    assert {c.split()[1] for c in stops if states[c.split()[1]] != "stopped"} == left


async def test_a37_makes_room_then_leaves_each_workshop_one_row(monkeypatch):
    """§7, even when the use check fails (Codex rounds 1 and 2): zab-test-c is stopped through
    its own workshop's bot, then zab-admin-e2e's VMs but the one a part runs (`room_for`), and
    only then is zab-test-b marked excluded, once stopped: a change verb naming it is refused
    after."""
    states, log = {"zab-test-c": "running"}, []

    async def in_state(aws, wanted):
        states["zab-test-c"] = wanted

    async def room_for(t, aws, *, running, stopped=()):
        log.append(("room", states["zab-test-c"], running, stopped))

    monkeypatch.setattr(kept, "state", lambda aws: states["zab-test-c"])
    monkeypatch.setattr(kept, "in_state", in_state)
    monkeypatch.setattr(kept, "room_for", room_for)
    monkeypatch.setattr(kept, "admin_json", Marks(log))
    t2 = Bot()
    await kept.every_room(Bot(), t2, None, "server", running=("zab-test-a",))
    assert t2.sent == ["!stop zab-test-c"]
    assert log == [("room", "stopped", ("zab-test-a",), ("zab-test-b",)),
                   ("mark", "zab-test-b", "yes")]  # fmt: skip
    await kept.every_room(Bot(), t2, None, "server")
    assert t2.sent == ["!stop zab-test-c"]  # stopped already: no second stop
    assert log[-2:] == [("room", "stopped", (), ("zab-test-a", "zab-test-b")),
                        ("mark", "zab-test-b", "yes")]  # fmt: skip
    assert kept.EVERY == {"zab-admin-e2e": ("zab-test-a",), "zab-admin-e2e2": ("zab-test-c",)}


def test_a18s_vm_is_its_own_workshops_alone():
    """A `participant=zab-test-c` of another workshop is never taken for A18's VM."""
    other, mine = vm("zab-test-c", "running"), vm("zab-test-c", "running", "zab-admin-e2e2")
    assert kept.vm_of(SimpleNamespace(participants=lambda: [other])) is None
    assert kept.vm_of(SimpleNamespace(participants=lambda: [other, mine])) is mine


class Bot:
    """A `Talk` whose `run` records each command, and fails when told to."""

    def __init__(self, fails: bool = False) -> None:
        self.sent: list[str] = []
        self.fails = fails

    async def run(self, command: str):
        self.sent.append(command)
        if self.fails:
            raise AssertionError(f"{command}: the bot refused")


async def test_the_waker_entry_never_outlives_a18_or_a8():
    """`!waker off` in a finally (review of #381): after the body, and after a failure, whose
    error is the one reported; a failed `off` after a passed body is a failure."""
    bot_ = Bot()
    async with bot.waker_on(bot_, "zab-test-c"):
        pass
    assert bot_.sent == ["!waker off zab-test-c"]
    for fails in (False, True):
        bot_ = Bot(fails=fails)
        with pytest.raises(TimeoutError, match="no !login"):
            async with bot.waker_on(bot_, "zab-test-b"):
                raise TimeoutError("no !login")
        assert bot_.sent == ["!waker off zab-test-b"]
    with pytest.raises(AssertionError, match="refused"):
        async with bot.waker_on(Bot(fails=True), "zab-test-c"):
            pass
    assert "waker_on(t2, SLUG)" in inspect.getsource(kept.test_a18_the_waker_wakes_it)
    assert "waker_on(t, B)" in inspect.getsource(bot.test_a8_the_waker)


async def test_a8_leaves_zab_test_a_stopped(monkeypatch):
    """The pre-Q9 part (#359) stops zab-test-a before its direct start and again after it, as
    A7 leaves it; after a failure, the failure is the error reported."""
    states = {"zab-test-a": "running"}

    async def wait_state(aws, slug, state, within=600):
        states[slug] = state  # EC2 gets there

    monkeypatch.setattr(bot, "vm_state", lambda aws, slug: states[slug])
    monkeypatch.setattr(bot, "wait_state", wait_state)
    bot_ = Bot()
    async with bot.stopped_after(bot_, None, "zab-test-a"):
        assert bot_.sent == ["!stop zab-test-a"] and states["zab-test-a"] == "stopped"
        states["zab-test-a"] = "pending"  # the starter's start
    assert bot_.sent == ["!stop zab-test-a"] * 2 and states["zab-test-a"] == "stopped"
    bot_ = Bot()
    with pytest.raises(TimeoutError, match="no alert"):
        async with bot.stopped_after(bot_, None, "zab-test-a"):
            states["zab-test-a"] = "running"
            raise TimeoutError("no alert")
    assert bot_.sent == ["!stop zab-test-a"] and states["zab-test-a"] == "stopped"
    source = inspect.getsource(bot.test_a8_a_start_that_cant_be_checked_alerts)
    assert "stopped_after(t, aws, A)" in source


def test_a8_takes_a_held_start_only_with_its_earlier_alert():
    """A rerun within the hour (review of #391): a held direct start must have an alert of the
    same VM, for a start less than an hour before, on record; a "not opted in" one is another
    limit's."""

    def check(instance="i-a", **fields):
        return json.dumps({"seq": 1, "event": "wake_check", "instance": instance, **fields})

    lines = [check(start_t=1000.0, alert=7), check(start_t=2000.0, alert=8, outcome="failed"),
             check(start_t=2500.0, alert=9, outcome="not_opted_in"),
             check("i-b", start_t=4000.0, alert=10)]  # fmt: skip
    server = SimpleNamespace(read=lambda path: "\n".join(lines) + "\n")
    assert bot.earlier_alert(server, {"instance": "i-a", "start_t": 5000.0})["alert"] == 8
    assert bot.earlier_alert(server, {"instance": "i-a", "start_t": 5700.0}) is None
    assert bot.earlier_alert(server, {"instance": "i-b", "start_t": 3000.0}) is None


def test_a12_sweeps_every_channel_of_the_rig():
    """The alerts channels too (review of #381): the waker posts there with participant bots'
    keys, as the bots post plans and results in theirs."""
    swept = inspect.getsource(checks.test_no_secret_anywhere)
    for name in ("E2E.channel", "E2E2.channel", "ADMINS_CHANNEL", "E2E.alerts", "E2E2.alerts"):
        assert name in swept, f"A12 doesn't sweep {name}"


def test_a20_builds_on_the_rollout_and_puts_the_fleet_back_last():
    """A20 (#456) needs A5's bots and A6's rollout; both spare parts need the fleet's waker and
    idle stop from its first; its last part, which undoes what the others did, waits for
    nothing and comes last, as A9's does."""
    first, stops, late, after = (fn for fn in PARTS if fn.__module__ == joiner.__name__)
    assert set(first.requires) == {"launched", "provisioned", "rolled_out"}
    assert establishes(first) == {"waker_then_idle_stop"}
    assert stops.requires == late.requires == ("waker_then_idle_stop",)
    # #715: the late joiner adopts the spare that stopped by itself, when that part passed
    assert establishes(stops) == {"spare_stopped"} and establishes(late) == {"late_joiner"}
    assert 'DONE.get("spare_stopped")' in inspect.getsource(late)
    assert after is joiner.test_a20_the_fleet_as_a9_finds_it
    assert not hasattr(after, "requires")


def test_a20_skips_naming_its_reason(done):
    done.update(waker_then_idle_stop=240)
    with pytest.raises(pytest.skip.Exception, match=r"Q9: .*GitHub token"):
        asyncio.run(joiner.test_a20_a_late_joiner_gets_a_spare_with_the_waker(
            scenario=None, tester=None, rigged=SimpleNamespace(github_token=False), server=None,
            aws=None, admin_rig=None, nonce="x"))  # fmt: skip
    aws = seen(vm("zab-test-b", "running"), vm("zab-test-c", "pending", "zab-admin-e2e2"))
    with pytest.raises(pytest.skip.Exception, match=r": 1 admin scenario VM up besides"):
        asyncio.run(joiner.room_for(Bot(), aws, running=("zab-test-b",), beside=("zab-spare-1",)))


class Listing:
    """`server.run` for `no_bots`: `ls -A` of each directory in `dirs`, failing as `run` does
    (`RemoteError`, check=True) for one that isn't there or in `failing`."""

    def __init__(self, dirs: dict[str, list[str]], failing: tuple[str, ...] = ()) -> None:
        self.dirs, self.failing, self.listed = dirs, failing, []

    def run(self, argv):
        from e2e.harness.vm import RemoteError, Result

        assert argv[:4] == ["sudo", "ls", "-A", "--"], argv
        where = argv[4]
        self.listed.append(where.removeprefix(f"{end.WS}/"))
        if where in self.failing or where not in self.dirs:
            raise RemoteError(argv, Result(2, "", f"ls: cannot access '{where}'"))
        return Result(0, "\n".join(self.dirs[where]) + "\n", "")


def test_no_bots_lists_out_then_each_row_that_has_a_directory():
    """Codex on #566 and the review's N4: a row never provisioned has no `out/<row>/`, which is
    no key; a row's `*.zuliprc` fails the check, and so does any other failure to list."""
    out = f"{end.WS}/out"
    server = Listing({out: ["known_hosts", "zab-test-r"], f"{out}/zab-test-r": ["notes.txt"]})
    end.no_bots(server, ("zab-test-r", "zab-test-tmp-1-r"))
    assert server.listed == ["out", "out/zab-test-r"]  # the row with no directory: not listed
    keyed = Listing({out: ["zab-test-r"], f"{out}/zab-test-r": ["claude.zuliprc", "x.txt"]})
    with pytest.raises(AssertionError, match=r"zab-test-r has bot keys in out/: \['claude"):
        end.no_bots(keyed, ("zab-test-r",))
    from e2e.harness.vm import RemoteError

    for failing in (out, f"{out}/zab-test-r"):  # never read as "no key"
        broken = Listing({out: ["zab-test-r"], f"{out}/zab-test-r": []}, failing=(failing,))
        with pytest.raises(RemoteError):
            end.no_bots(broken, ("zab-test-r",))


def test_a20_changed_nothing_so_its_last_part_does_nothing(monkeypatch):
    monkeypatch.setattr(joiner, "MADE", {})
    scenario = SimpleNamespace(notes=[])
    asyncio.run(joiner.test_a20_the_fleet_as_a9_finds_it(
        scenario=scenario, tester=None, rigged=None, server=None, aws=None, nonce="x"))  # fmt: skip
    assert scenario.notes == ["A20 changed nothing: nothing to put back"]

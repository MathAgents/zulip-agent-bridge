"""The five settings a rollout writes, kept per row (#1147; `zab.admin.kept`, ADMIN §3, action 4):
each row's record in the ledger, from every rollout's and `!adopt-spare`'s `apply_start`; a
rollout that leaves one out gives each row its own; records from before #1147 read as their code
applied them; `!adopt-spare` gives a spare the workshop's."""

import dataclasses
import zipfile
from pathlib import Path

import pytest

from zab.admin import kept
from zab.admin.actions import ActionError, build
from zab.admin.fleet import ApplyEnd, Ledger, read_fleet
from zab.admin.grammar import Command, parse
from zab.admin.kept import Lost, Setting

from .test_admin_actions import CONFIG, FLEET, HARVARD, command, context, layout

__all__ = ["layout"]  # the fixture, used by name

WS = "harvard-2026"
NEW = "v0.2.24+0123456789ab"  # the server's release in a record: the defaults of today
OLD = "v0.2.22+0123456789ab"  # before v0.2.23's defaults (#1098)


def start(plan, args, targets, *, settings=None, verb="rollout", server=NEW, ws=WS, shown=()):
    """A rollout's `apply_start` as the runner writes it; `settings` None: one from before
    #1147, with none."""
    out = {"event": "apply_start", "workshop": ws, "plan": plan, "verb": verb,
           "args": list(args), "targets": list(targets), "server": server}  # fmt: skip
    record = None if settings is None else kept.record(settings, args[0], shown=shown)
    return out | ({} if record is None else {"settings": record})


def end(plan, args, targets, *, exit=0, settings=None, verb="rollout"):
    fields = ApplyEnd(WS, plan, verb, tuple(args), exit, tuple(targets)).fields()
    extra = {} if settings is None else {"settings": kept.record(settings, args[0])}
    return {"event": "apply_end", **fields} | extra


def both(
    ledger, plan, args, targets, *, exit=0, settings=None, verb="rollout", server=NEW, shown=()
):
    ledger.observe(
        start(plan, args, targets, settings=settings, verb=verb, server=server, shown=shown)
    )
    ledger.observe(end(plan, args, targets, exit=exit, settings=settings, verb=verb))


def values(ledger, row):
    return {key: s.value for key, s in ledger.workshop(WS).kept[row].items()}


def fleet_of(ledger):
    """`FLEET` with the ledger's records, as `read_fleet` passes them."""
    state = ledger.workshop(WS)
    return dataclasses.replace(
        FLEET, kept=state.kept, lost=state.lost, ws_kept=kept.named(state.rollout or ())
    )


def push(text, fleet, layout):
    """The rollout's push_config argument list and its records' settings."""
    action = build(command(text, fleet), fleet, layout=layout)
    return action.steps[0].argv, action.settings["rows"]


DEFAULTS = dict(kept.DEFAULTS)


# ------------------------------------------------------------------------------------ kept


def test_the_tables_are_the_grammars():
    """Each key is a setting of `!rollout`, and each value one it takes; the defaults among them."""
    for key, allowed in kept.VALUES.items():
        for value in allowed:
            got = parse(f"!rollout v0.2.2 all {key}={value}", context(FLEET))
            assert isinstance(got, Command), (key, value)
        assert not isinstance(parse(f"!rollout v0.2.2 all {key}=x", context(FLEET)), Command)
        assert DEFAULTS[key] in allowed
    assert set(kept.KEYS) == set(kept.VALUES) == set(DEFAULTS)


@pytest.mark.parametrize(
    ("server", "unmentioned", "effort"),
    [
        (OLD, "all", "high"),
        ("v0.2.23+ca022c00ab9b", "last", "medium"),
        ("v0.2.23rc1+ca022c00ab9b", "all", "high"),  # an rc comes before its release
        ("v0.3.0+ca022c00ab9b", "last", "medium"),
        (None, "last", "medium"),  # not said: today's
    ],
)
def test_the_defaults_are_the_servers_release(server, unmentioned, effort):
    assert kept.defaults_of(server) == DEFAULTS | {
        "unmentioned": unmentioned, "claude-effort": effort,
    }  # fmt: skip


def test_a_release_without_multi_party_refuses_it_named_on(layout):
    """Codex round 4 on #1153: push_config takes `--multi-party` for a release without the key
    and leaves it out, so the plan refuses `multi-party=on`, named now or kept for a row; `off`
    is what that bridge does, and goes."""
    whl = Path(layout.wheels) / "zulip_agent_bridge-0.2.2-py3-none-any.whl"
    with zipfile.ZipFile(whl, "w") as zipped:
        zipped.writestr("zab/config.py", "class BridgeConfig:\n    unmentioned: str = 'all'\n")
    refused = r"v0.2.2 can.t give `multi-party=on` \(named, or kept for alice, bob\)"
    with pytest.raises(ActionError, match=refused):
        build(command("!rollout v0.2.2 alice bob multi-party=on"), FLEET, layout=layout)
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "multi-party=on"], ["alice", "bob"])
    with pytest.raises(ActionError, match="kept for alice"):
        build(command("!rollout v0.2.2 alice"), fleet_of(ledger), layout=layout)
    action = build(command("!rollout v0.2.2 alice multi-party=off"), fleet_of(ledger),
                   layout=layout)  # fmt: skip
    assert action.settings["defaults"]["multi-party"] == "off"
    spare = dataclasses.replace(FLEET, settings=("multi-party=on",))
    with pytest.raises(ActionError, match=r"can.t give `multi-party=on`"):
        build(command("!adopt-spare carol zab-spare-1", spare), spare, layout=layout)


def test_a_release_without_a_key_refuses_its_named_values_before_any_step(tmp_path):
    """Codex round 6 on #1153: steering on and any `unmentioned`, named or kept, on a release
    without the key, which push_config refuses too, but an `!adopt-spare` only once its spare is
    retagged: refused at the plan. Steering off goes, as that bridge does."""
    whl = tmp_path / "old.whl"
    with zipfile.ZipFile(whl, "w") as zipped:
        zipped.writestr("zab/config.py", "class BridgeConfig:\n    multi_party: bool = True\n")
    for named in ({"unmentioned": "last"}, {"unmentioned": "all"}, {"steer": "on"}):
        with pytest.raises(ValueError, match="kept for carol"):
            kept.record({"carol": named}, "v0.2.18", str(whl))
    assert kept.record({"carol": {"steer": "off"}}, "v0.2.18", str(whl))["rows"]
    assert kept.defaults_of(None, "v0.1.0rc6")["multi-party"] == "off"
    assert kept.defaults_of(None, "v0.1.0")["multi-party"] == "on"


def test_adopt_spare_refuses_by_version_when_the_wheel_cant_be_read(layout):
    """Codex round 7 on #1153: `!adopt-spare`'s steps retag the spare before push_config could
    refuse a key its release lacks, so a wheel that can't be read goes by the version; a
    rollout's dry run, push_config's own, refuses first."""
    spare = dataclasses.replace(FLEET, settings=("unmentioned=last",))  # v0.2.2: no such key
    with pytest.raises(ActionError, match=r"v0.2.2 can.t give `unmentioned=last`"):
        build(command("!adopt-spare carol zab-spare-1", spare), spare, layout=layout)
    with pytest.raises(ValueError, match="unmentioned=last"):
        kept.record({"carol": {"unmentioned": "last"}}, "v0.2.2", "/nowhere.whl", steps_first=True)
    assert kept.record({"carol": {"unmentioned": "last"}}, "v0.2.2", "/nowhere.whl")["rows"]


def test_a_release_before_raw_logs_refuses_one_named_or_kept():
    """Codex round 5 on #1153: push_config writes `ZAB_CLAUDE_RAW_LOG`, which a release before
    v0.1.1 doesn't read: `raw-log=meta`, named or kept, is refused there; `off` goes."""
    with pytest.raises(ValueError, match=r"v0.1.0 can.t give `raw-log=meta` .*kept for alice"):
        kept.record({"alice": {"raw-log": "meta"}, "bob": {}}, "v0.1.0")
    with pytest.raises(ValueError, match="raw-log=meta"):
        kept.record({"alice": {"raw-log": "meta"}}, "v0.1.1rc2")  # an rc before its release
    assert kept.record({"alice": {"raw-log": "off"}}, "v0.1.0")["rows"]
    assert kept.record({"alice": {"raw-log": "meta"}}, "v0.1.1")["rows"]


def test_a_setting_given_twice_in_an_old_record_stays_unreadable():
    """Codex round 5 on #1153: the workshop's words keep both, which don't read back (so
    `!adopt-spare` stays refused and a row without a record can't take them), until a rollout
    names that setting again, or gives every row the same value of it (rows that differ here)."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "multi-party=off", "multi-party=on"], ["alice"])
    assert ledger.workshop(WS).rollout == ("multi-party=off", "multi-party=on")
    assert kept.named(ledger.workshop(WS).rollout) is None
    rows = {"alice": {"steer": "off", "multi-party": "off"}, "bob": {"steer": "off"}}
    both(ledger, "P-2", ["v0.2.24", "all", "steer=off"], ["alice", "bob"], settings=rows)
    assert kept.named(ledger.workshop(WS).rollout) is None  # still both, the new one beside
    rows = {"alice": {"steer": "off", "multi-party": "off"}}  # as alice's record has steer
    both(ledger, "P-3", ["v0.2.24", "all", "multi-party=off"], ["alice"], settings=rows)
    assert ledger.workshop(WS).rollout == ("multi-party=off", "steer=off")


def test_a_wheels_own_config_says_which_keys_it_lacks(tmp_path):
    """Codex round 3 on #1153: a new record's defaults are what the wheel installed has, read as
    push_config.py reads it (its config.py's annotated fields); by version only where the wheel
    can't be read: an rc before its release, steering before v0.2.0."""
    config = (Path(__file__).parents[2] / "src" / "zab" / "config.py").read_text()

    def wheel(name, source):
        path = tmp_path / name
        with zipfile.ZipFile(path, "w") as whl:
            whl.writestr("zab/config.py", source)
        return str(path)

    assert kept.lacking(wheel("now.whl", config)) == frozenset()
    old = "class BridgeConfig:\n    machine: str = ''\n"
    assert kept.lacking(wheel("old.whl", old)) == {"multi-party", "steer", "unmentioned"}
    assert kept.record({}, "v0.2.24", wheel("old2.whl", old))["defaults"] == DEFAULTS | {
        "multi-party": "off", "steer": "off", "unmentioned": "all",
    }  # fmt: skip
    assert kept.record({}, "v0.2.2", wheel("now2.whl", config))["defaults"] == DEFAULTS
    (tmp_path / "stub.whl").write_bytes(b"wheel")
    assert kept.lacking(str(tmp_path / "stub.whl")) is None
    assert kept.lacking(str(tmp_path / "missing.whl")) is None
    assert kept.lacking(wheel("bad.whl", "class (")) is None
    assert kept.defaults_of(None, "v0.2.19rc1")["unmentioned"] == "all"
    assert kept.defaults_of(None, "v0.1.2")["steer"] == "off"
    assert kept.defaults_of(None, "v0.2.0")["steer"] == "on"


def test_a_release_without_the_unmentioned_key_has_the_bridges_own():
    """Codex round 2 on #1153: push_config leaves `bridge.unmentioned` out of a release before
    v0.2.19, whose bridge sends to both agents: its record says `all`, old and new alike."""
    assert kept.defaults_of(NEW, "v0.2.18") == DEFAULTS | {"unmentioned": "all"}
    assert kept.defaults_of(NEW, "v0.2.19") == DEFAULTS
    assert kept.record({}, "v0.2.18")["defaults"]["unmentioned"] == "all"
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.18", "all"], ["alice"])  # an old record, a v0.2.23 server's
    assert values(ledger, "alice")["unmentioned"] == "all"
    both(ledger, "P-2", ["v0.2.18", "all"], ["alice"], settings={"alice": {}})
    assert values(ledger, "alice")["unmentioned"] == "all"
    both(ledger, "P-3", ["v0.2.24", "all"], ["alice"], settings={"alice": {}})
    assert ledger.workshop(WS).kept["alice"]["unmentioned"] == Setting("last", False, "P-3")


def test_a_verb_of_another_type_is_ignored():
    """Codex round 2 on #1153: the ledger reads every record at start, and one must never stop
    it: a `verb` that is no string is not looked up in a set, where a list would raise."""
    ledger = Ledger()
    for verb in ([], {}, None, 3):
        ledger.observe(start("P-1", ["v0.2.24", "all"], ["alice"]) | {"verb": verb})
    assert ledger.workshop(WS) is None


def test_named_reads_the_five_alone_and_refuses_a_bad_value():
    words = ["v0.2.2", "all", "lean-shared", "idle-stop=15", "steer=off", "raw-log=meta"]
    assert kept.named(words) == {"steer": "off", "raw-log": "meta"}
    assert kept.named(["steer=maybe"]) is None
    assert kept.named(["steer=on", "steer=off"]) is None
    assert kept.named([3]) is None


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {"rows": {}},
        {"defaults": DEFAULTS, "rows": {}, "more": 1},
        {"defaults": {**DEFAULTS, "steer": 1}, "rows": {}},
        {"defaults": {**DEFAULTS, "steer": "maybe"}, "rows": {}},  # Codex round 1 on #1153
        {"defaults": {"steer": "on"}, "rows": {}},
        {"defaults": DEFAULTS, "rows": {"zoe": {}}},  # not a target
        {"defaults": DEFAULTS, "rows": {"alice": {"steer": "maybe"}}},
        {"defaults": DEFAULTS, "rows": {"alice": {"spares": "2"}}},
        {"defaults": DEFAULTS, "rows": {"alice": ["steer=off"]}},
    ],
)
def test_a_record_of_settings_is_read_exactly(bad):
    with pytest.raises(ValueError):
        kept.read(bad, ["alice", "bob"])
    assert kept.read(kept.record({"alice": {"steer": "off"}}, "v0.2.24"), ["alice"]) == (
        DEFAULTS, {"alice": {"steer": "off"}}, frozenset(),
    )  # fmt: skip
    shown = kept.record({}, "v0.2.24", shown=["alice"])  # Codex round 1 on #1157
    assert kept.read(shown, ["alice"])[2] == {"alice"}
    for bad_shown in ("alice", ["zoe"], [1]):
        with pytest.raises(ValueError):
            kept.read(shown | {"lost": bad_shown}, ["alice"])


# ---------------------------------------------------------------------------------- ledger


def test_records_from_before_1147_read_as_their_code_applied_them():
    """Each setting named given, each other one back to the default of the server's release then:
    what the VMs have. The workshop's are its last rollout of `all` that ended done."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.22", "all", "multi-party=off"], ["alice", "bob"], server=OLD)
    assert values(ledger, "alice") == DEFAULTS | {
        "multi-party": "off", "unmentioned": "all", "claude-effort": "high",
    }  # fmt: skip
    assert ledger.workshop(WS).kept["alice"]["multi-party"] == Setting("off", True, "P-1", True)
    assert ledger.workshop(WS).kept["alice"]["steer"] == Setting("on", False, "P-1", True)
    both(ledger, "P-2", ["v0.2.23", "alice", "raw-log=meta"], ["alice"], server="v0.2.23+c")
    alice = ledger.workshop(WS).kept["alice"]
    assert {k: (s.value, s.named) for k, s in alice.items()} == {
        "steer": ("on", False), "multi-party": ("on", False), "raw-log": ("meta", True),
        "unmentioned": ("last", False), "claude-effort": ("medium", False),
    }  # fmt: skip
    assert values(ledger, "bob")["multi-party"] == "off"  # not named by P-2
    assert ledger.workshop(WS).rollout == ("multi-party=off",)  # a rollout of named rows


def test_a_named_value_an_old_rollout_put_back_is_lost_until_shown():
    """`Lost`: an old rollout that names the setting again clears it, and so does a new one of
    the row whose plan showed it (`kept.notes`), as its record says (`lost`); one whose record
    doesn't say so keeps it (Codex round 1 on #1157)."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "alice", "multi-party=off", "steer=off"], ["alice"])
    both(ledger, "P-2", ["v0.2.23", "alice", "steer=off"], ["alice"])  # a rerun without one
    assert ledger.workshop(WS).lost == {"alice": {"multi-party": Lost("off", "P-1", "P-2")}}
    both(ledger, "P-3", ["v0.2.23", "alice", "multi-party=on"], ["alice"])
    assert ledger.workshop(WS).lost == {"alice": {"steer": Lost("off", "P-1", "P-3")}}
    rows = {"alice": {"multi-party": "on"}}
    both(ledger, "P-4", ["v0.2.24", "alice"], ["alice"], settings=rows)  # shown none
    assert ledger.workshop(WS).lost == {"alice": {"steer": Lost("off", "P-1", "P-3")}}
    both(ledger, "P-5", ["v0.2.24", "alice"], ["alice"], settings=rows, shown=["alice"])
    assert ledger.workshop(WS).lost == {}


def test_a_rollout_counts_from_its_start_and_is_sure_once_done():
    """However it ends: a failed or cut one may have written some rows. Its changes are not
    sure until it, or a later rollout that keeps them, ends done; what it kept stays sure."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.24", "all"], ["alice", "bob"], settings={})
    ledger.observe(
        start(
            "P-2",
            ["v0.2.24", "all", "raw-log=meta"],
            ["alice", "bob"],
            settings={"alice": {"raw-log": "meta"}, "bob": {"raw-log": "meta"}},
        )
    )
    ledger.observe({"event": "interrupted", "workshop": WS, "plan": "P-2"})  # a restart
    alice = ledger.workshop(WS).kept["alice"]
    assert alice["raw-log"] == Setting("meta", True, "P-2", False)
    assert alice["steer"] == Setting("on", False, "P-1", True)  # kept, as it was
    rows = {"alice": {"raw-log": "meta"}, "bob": {"raw-log": "meta"}}
    both(ledger, "P-3", ["v0.2.24", "all"], ["alice", "bob"], exit=1, settings=rows)
    assert ledger.workshop(WS).kept["alice"]["raw-log"].sure is False
    both(ledger, "P-4", ["v0.2.24", "bob"], ["bob"], settings={"bob": {"raw-log": "meta"}})
    assert ledger.workshop(WS).kept["bob"]["raw-log"] == Setting("meta", True, "P-2", True)
    assert ledger.workshop(WS).kept["alice"]["raw-log"].sure is False


def test_an_old_record_of_a_value_its_release_ignored_reads_as_what_it_did():
    """Codex round 11 on #1153: an old rollout of a release that didn't act on a value named
    (raw logs before v0.1.1, steering before v0.2.0) is read as `off`, what its bridge did."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.1.0", "alice", "raw-log=meta", "steer=on"], ["alice"])
    alice = ledger.workshop(WS).kept["alice"]
    assert (alice["raw-log"].value, alice["steer"].value) == ("off", "off")
    # what the bridge did, as its default: never an organizer's named choice (review of #1157)
    assert not alice["raw-log"].named and not alice["steer"].named
    assert kept.effective({"unmentioned": "last", "raw-log": "meta"}, "v0.2.18") == {
        "raw-log": "meta"
    }  # an `unmentioned` it lacks: the bridge's own, as its default reads
    assert kept.effective({"raw-log": "meta"}, None) == {"raw-log": "meta"}


def test_a_value_that_stays_keeps_its_confirmation_whatever_names_it():
    """Codex round 4 on #1157: `raw-log=off`, confirmed as the default, then named `off` by a
    rollout that didn't end done: the VM has `off` either way, so it stays confirmed."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.24", "all"], ["alice"], settings={"alice": {}})
    rows = {"alice": {"raw-log": "off"}}
    both(ledger, "P-2", ["v0.2.24", "alice", "raw-log=off"], ["alice"], exit=1, settings=rows)
    assert ledger.workshop(WS).kept["alice"]["raw-log"] == Setting("off", True, "P-2", True)


def test_the_workshops_keep_what_a_new_rollout_of_all_leaves_out():
    """A record that says its settings keeps the workshop's; one from before #1147 doesn't."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "multi-party=off", "steer=off"], ["alice"])
    assert ledger.workshop(WS).rollout == ("multi-party=off", "steer=off")
    rows = {"alice": {"multi-party": "off", "steer": "on"}}
    both(ledger, "P-2", ["v0.2.24", "all", "steer=on", "idle-stop=30"], ["alice"], settings=rows)
    assert ledger.workshop(WS).rollout == ("steer=on", "multi-party=off")  # as every row has
    both(ledger, "P-3", ["v0.2.24", "all"], ["alice"], exit=1, settings=rows)  # failed
    both(ledger, "P-4", ["v0.2.24", "all", "raw-log=meta"], ["alice"])  # an old one
    assert ledger.workshop(WS).rollout == ("raw-log=meta",)


def test_adopt_spare_gives_the_new_vm_the_workshops_settings():
    """The row is a new VM: its old record, and what was lost on it, go. One from before #1147
    replayed the workshop's words, which the ledger reads as its record."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "multi-party=off"], ["alice", "carol"])
    both(ledger, "P-2", ["v0.2.23", "carol", "raw-log=meta"], ["carol"])
    assert ledger.workshop(WS).lost == {"carol": {"multi-party": Lost("off", "P-1", "P-2")}}
    both(ledger, "P-3", ["carol", "zab-spare-1"], ["carol", "zab-spare-1"], verb="adopt-spare")
    assert values(ledger, "carol") == DEFAULTS | {"multi-party": "off"}
    assert ledger.workshop(WS).lost == {} and "zab-spare-1" not in ledger.workshop(WS).kept
    rows = {"carol": {"multi-party": "off"}}
    both(ledger, "P-4", ["carol", "zab-spare-2"], ["carol", "zab-spare-2"],
         verb="adopt-spare", settings=rows)  # fmt: skip
    assert ledger.workshop(WS).kept["carol"]["multi-party"] == Setting("off", True, "P-4", True)


def test_an_old_adopt_spare_is_read_as_its_code_replayed_it():
    """Codex round 1 on #1153: a server run back to a release from before #1147 replays the last
    successful rollout of `all`'s words alone, not what the new code kept from earlier ones."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "multi-party=off"], ["alice", "carol"])
    both(ledger, "P-2", ["v0.2.24", "all"], ["alice", "carol"],
         settings={"alice": {"multi-party": "off"}, "carol": {"multi-party": "off"}})  # fmt: skip
    assert ledger.workshop(WS).rollout == ("multi-party=off",)  # kept, for a spare now
    both(ledger, "P-3", ["carol", "zab-spare-1"], ["carol", "zab-spare-1"], verb="adopt-spare")
    assert values(ledger, "carol") == DEFAULTS  # what the old code gave it: P-2's words


@pytest.mark.parametrize(
    "bad",
    [
        {"settings": {"defaults": DEFAULTS, "rows": {"zoe": {}}}},
        {"args": ["v0.2.23", "alice", "steer=maybe"]},
        {"args": "v0.2.23 alice"},
    ],
)
def test_a_record_that_doesnt_read_back_forgets_its_rows(bad):
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "multi-party=off"], ["alice", "bob"])
    ledger.observe(start("P-2", ["v0.2.23", "alice"], ["alice"]) | bad)
    assert set(ledger.workshop(WS).kept) == {"bob"}
    no_targets = start("P-3", ["v0.2.23", "bob"], ["bob"]) | {"targets": "bob"}
    ledger.observe(no_targets)  # no targets: nothing known
    assert set(ledger.workshop(WS).kept) == {"bob"}


def test_read_fleet_passes_the_records(tmp_path):
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,ip\nalice,198.51.100.1\nbob,198.51.100.2\n")
    ws = dataclasses.replace(HARVARD, roster=str(roster), out_dir=str(tmp_path))
    config = dataclasses.replace(CONFIG, workshops=(ws, *CONFIG.workshops[1:]))
    ledger = Ledger()
    assert read_fleet(config, ws, ledger).kept == {}
    both(ledger, "P-1", ["v0.2.23", "all", "steer=off"], ["alice", "bob"])
    both(ledger, "P-2", ["v0.2.23", "alice"], ["alice"])
    got = read_fleet(config, ws, ledger)
    assert got.kept == ledger.workshop(WS).kept and got.kept is not ledger.workshop(WS).kept
    assert got.lost == {"alice": {"steer": Lost("off", "P-1", "P-2")}}
    assert got.ws_kept == {"steer": "off"}
    ledger.observe(end("P-3", ["v0.2.23", "all", "steer=maybe"], ["alice", "bob"]))
    assert read_fleet(config, ws, ledger).ws_kept is None  # doesn't read back


# ------------------------------------------------------------------------------ the rollout


def test_a_rollout_gives_each_row_its_own(layout):
    """A named value that every row has as push_config's flag, each row's other named values as
    its own, and the words named now over both; each row's named values go into the records."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "multi-party=off"], ["alice", "bob", "dave"])
    both(ledger, "P-2", ["v0.2.23", "alice", "multi-party=off", "raw-log=meta"], ["alice"])
    both(ledger, "P-3", ["v0.2.23", "bob"], ["bob"])  # back to every default
    fleet = fleet_of(ledger)
    argv, settings = push("!rollout v0.2.2 all", fleet, layout)
    flags = " ".join(argv)
    own = "--row-setting alice:multi-party=off --row-setting alice:raw-log=meta "
    own += "--row-setting carol:multi-party=off --row-setting dave:multi-party=off "
    assert f"--mention-after-s 120 {own}--lean-shared-default" in flags  # bob's: none
    assert settings == {
        "alice": {"multi-party": "off", "raw-log": "meta"},
        "bob": {},
        "carol": {"multi-party": "off"},  # no record of its own: the workshop's
        "dave": {"multi-party": "off"},
    }  # fmt: skip
    argv, settings = push("!rollout v0.2.2 alice bob multi-party=on", fleet, layout)
    flags = " ".join(argv)
    assert "--multi-party --row-setting alice:raw-log=meta --lean-shared-default" in flags
    assert settings == {"alice": {"multi-party": "on", "raw-log": "meta"},
                        "bob": {"multi-party": "on"}}  # fmt: skip
    argv, _ = push("!rollout v0.2.2 dave", fleet, layout)  # every row named: as the flag
    assert "--mention-after-s 120 --no-multi-party --lean-shared-default" in " ".join(argv)


def test_a6s_rows_named_apart_each_get_their_own(layout):
    """A6's premise (Codex round 9 on #1157): after `all raw-log=off` and `alice raw-log=meta`,
    a bare rollout of `all` passes each row's named raw log as its own, `off` too, since they
    differ."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "raw-log=off"], ["alice", "bob", "carol", "dave"])
    both(ledger, "P-2", ["v0.2.23", "alice", "raw-log=meta"], ["alice"])
    argv, settings = push("!rollout v0.2.2 all", fleet_of(ledger), layout)
    flags = " ".join(argv)
    assert "--row-setting alice:raw-log=meta --row-setting bob:raw-log=off " in flags
    assert settings["alice"] == {"raw-log": "meta"} and settings["bob"] == {"raw-log": "off"}


def test_a_named_default_is_named_to_push_config(layout):
    """Codex round 1 on #1153: a value named once, the default's too, goes named, so that a
    release without its key refuses it; one that follows the default goes as no flag, even
    where the workshop named one."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "unmentioned=last"], ["alice", "bob", "dave"])
    both(ledger, "P-2", ["v0.2.23", "bob"], ["bob"])
    fleet = fleet_of(ledger)
    flags = " ".join(push("!rollout v0.2.2 alice dave", fleet, layout)[0])
    assert "--mention-after-s 120 --unmentioned last --lean-shared-default" in flags
    flags = " ".join(push("!rollout v0.2.2 alice bob", fleet, layout)[0])
    assert "--mention-after-s 120 --row-setting alice:unmentioned=last --lean-shared" in flags
    flags = " ".join(push("!rollout v0.2.2 bob", fleet, layout)[0])
    assert "--unmentioned" not in flags and "--row-setting" not in flags


def test_a_fleet_on_the_defaults_rolls_out_as_before(layout):
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all"], ["alice", "bob", "carol", "dave"])
    before = build(command("!rollout v0.2.2 all"), FLEET, layout=layout)
    after = build(command("!rollout v0.2.2 all"), fleet_of(ledger), layout=layout)
    assert after.steps == before.steps
    assert after.settings["rows"] == {row: {} for row in ("alice", "bob", "carol", "dave")}


def test_the_plans_settings_are_what_the_ledger_then_records(layout):
    """No second reckoning: a rollout's records, read back, make the next bare rollout give
    every row what this one gave it."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "steer=off"], ["alice", "bob", "carol", "dave"])
    both(ledger, "P-2", ["v0.2.23", "carol", "unmentioned=all"], ["carol"])
    first = build(command("!rollout v0.2.2 all claude-effort=high"), fleet_of(ledger),
                  layout=layout)  # fmt: skip
    both(ledger, "P-3", first.args, first.targets, settings=first.settings["rows"])
    again = build(command("!rollout v0.2.2 all"), fleet_of(ledger), layout=layout)
    assert again.settings == first.settings
    assert values(ledger, "carol") == DEFAULTS | {"steer": "on", "unmentioned": "all",
                                                  "claude-effort": "high"}  # fmt: skip
    old = {"unmentioned": "all"}  # v0.2.2 has no `bridge.unmentioned`: the bridge's own
    assert values(ledger, "alice") == DEFAULTS | old | {"steer": "off", "claude-effort": "high"}


def test_a_workshop_record_that_doesnt_read_back_refuses_a_row_that_would_take_it(layout):
    fleet = dataclasses.replace(FLEET, ws_kept=None)
    with pytest.raises(ActionError, match="name steer=, multi-party="):
        build(command("!rollout v0.2.2 carol"), fleet, layout=layout)
    named = "steer=on multi-party=on raw-log=off unmentioned=last claude-effort=medium"
    assert build(command(f"!rollout v0.2.2 carol {named}"), fleet, layout=layout).settings


def test_the_records_are_checked(layout):
    good = {key: Setting(DEFAULTS[key], False, "P-1") for key in kept.KEYS}
    for bad in (
        {"kept": {"alice": {"steer": good["steer"]}}},  # not every key
        {"kept": {"alice": good | {"steer": Setting("maybe", True, "P-1")}}},
        {"kept": {"alice": good | {"steer": ("on", True)}}},
        {"lost": {"alice": {"steer": ("off", "P-1", "P-2")}}},
        {"ws_kept": {"steer": "maybe"}},
    ):
        with pytest.raises(ActionError):
            dataclasses.replace(FLEET, **bad)
    assert dataclasses.replace(FLEET, kept={"alice": good}, ws_kept=None).kept


def test_adopt_spare_records_the_workshops_for_its_row(layout):
    fleet = dataclasses.replace(FLEET, settings=("multi-party=off", "idle-stop=15", "lean-shared"))
    action = build(command("!adopt-spare carol zab-spare-1", fleet), fleet, layout=layout)
    rows = {"carol": {"multi-party": "off"}}
    assert action.settings == {"defaults": kept.defaults_of(None, "v0.2.2"), "rows": rows}
    assert "--no-multi-party" in action.steps[-1].argv
    assert build(command("!status all"), fleet, layout=layout).settings is None


# ------------------------------------------------- review of #1153 and #1157: mutations, retry


def test_a_bare_retry_of_a_failed_all_gives_the_workshop_what_every_row_got(layout):
    """Review of #1153 (Codex 15:01Z): `all multi-party=off` fails, a bare retry of `all` ends
    done giving every row `off`: the workshop's values say `off` too, so a row without a record
    of its own and a spare get it, as every VM has it."""
    ledger = Ledger()
    rows = ["alice", "bob", "dave"]
    off = {row: {"multi-party": "off"} for row in rows}
    both(ledger, "P-1", ["v0.2.24", "all", "multi-party=off"], rows, exit=1, settings=off)
    assert ledger.workshop(WS).rollout is None  # not done
    both(ledger, "P-2", ["v0.2.24", "all"], rows, settings=off)
    assert ledger.workshop(WS).rollout == ("multi-party=off",)
    fleet = fleet_of(ledger)
    assert fleet.ws_kept == {"multi-party": "off"}
    action = build(command("!rollout v0.2.2 carol"), fleet, layout=layout)
    assert action.settings["rows"] == {"carol": {"multi-party": "off"}}
    mixed = {"alice": {"multi-party": "on"}, "bob": {"multi-party": "off"}, "dave": {}}
    both(ledger, "P-3", ["v0.2.24", "all"], rows, settings=mixed)  # they differ: kept as was
    assert ledger.workshop(WS).rollout == ("multi-party=off",)


def test_a_done_all_that_gives_every_row_the_default_clears_the_workshops(layout):
    """Codex round 14 on #1153: an old `all raw-log=meta`, an old bare rollout of both rows that
    put it back to `off`, then a bare `all` that ends done giving every row the default: the
    workshop's `raw-log=meta` goes too, so a late joiner and a spare get `off`, as every VM has."""
    ledger = Ledger()
    rows = ["alice", "bob"]
    both(ledger, "P-1", ["v0.2.23", "all", "raw-log=meta"], rows)
    both(ledger, "P-2", ["v0.2.23", "alice", "bob"], rows)  # left out: back to `off`
    assert ledger.workshop(WS).rollout == ("raw-log=meta",)  # a subset: the workshop's stays
    both(ledger, "P-3", ["v0.2.24", "all"], rows, settings={row: {} for row in rows})
    assert ledger.workshop(WS).rollout == ()
    fleet = fleet_of(ledger)
    assert fleet.ws_kept == {}
    action = build(command("!rollout v0.2.2 carol"), fleet, layout=layout)
    assert action.settings["rows"] == {"carol": {}}


def test_a_value_an_old_release_ignored_is_none_of_the_workshops(layout):
    """Codex round 14 on #1153: `all raw-log=meta` at v0.1.0, which ignored it, gives the
    workshop no `raw-log=meta` for a later row without a record or a spare; an old
    `!adopt-spare` still replays the words its code replayed (`last_all`)."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.1.0", "all", "raw-log=meta", "multi-party=off"], ["alice"])
    state = ledger.workshop(WS)
    assert state.rollout == ("multi-party=off",)
    assert state.last_all == ("raw-log=meta", "multi-party=off")
    fleet = fleet_of(ledger)
    assert fleet.ws_kept == {"multi-party": "off"}
    action = build(command("!rollout v0.2.2 carol"), fleet, layout=layout)
    assert action.settings["rows"] == {"carol": {"multi-party": "off"}}


def test_an_ignored_value_is_never_named_and_never_lost(layout):
    """Review of #1157: an old rollout of a release without multi-party, naming it `on`, gives
    the row the default that bridge held, not a named `off` that every later rollout would pass;
    and a rerun that leaves a value out makes no `Lost` whose value is the default."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.1.0rc1", "alice", "multi-party=on"], ["alice"])
    setting = ledger.workshop(WS).kept["alice"]["multi-party"]
    assert (setting.value, setting.named) == ("off", False)
    argv = build(command("!rollout v0.2.2 alice"), fleet_of(ledger), layout=layout).steps[0].argv
    assert "--no-multi-party" not in argv and "--row-setting" not in argv
    both(ledger, "P-2", ["v0.1.0", "alice", "raw-log=meta"], ["alice"])  # v0.1.0 ignores it
    both(ledger, "P-3", ["v0.1.0", "alice"], ["alice"])
    assert ledger.workshop(WS).lost == {}


@pytest.mark.parametrize("verb", ["stop", "retire", "teardown", "uninstall", "start"])
def test_another_verbs_apply_leaves_the_settings_record_alone(verb):
    """Review of #1153: only a rollout's and an `!adopt-spare`'s records write the five; another
    apply naming the row leaves its values, what is named and what was lost as they were."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "alice", "multi-party=off"], ["alice"])
    both(ledger, "P-2", ["v0.2.23", "alice"], ["alice"])  # a Lost
    rows = {"alice": {"raw-log": "meta"}}
    both(ledger, "P-3", ["v0.2.24", "alice", "raw-log=meta"], ["alice"], settings=rows)
    state = ledger.workshop(WS)
    before = ({k: (s.value, s.named) for k, s in state.kept["alice"].items()}, dict(state.lost))
    both(ledger, "P-4", ["alice"], ["alice"], verb=verb)
    after = ({k: (s.value, s.named) for k, s in state.kept["alice"].items()}, dict(state.lost))
    assert after == before


def test_a_done_apply_of_another_verb_confirms_nothing():
    """Review of #1153: a `!stop alice` that ends done wrote no setting: it confirms none."""
    ledger = Ledger()
    rows = {"alice": {"raw-log": "meta"}}
    both(ledger, "P-1", ["v0.2.24", "alice", "raw-log=meta"], ["alice"], exit=1, settings=rows)
    both(ledger, "P-2", ["alice"], ["alice"], verb="stop")
    assert not ledger.workshop(WS).kept["alice"]["raw-log"].sure


def test_read_fleet_takes_the_workshops_kept_words(tmp_path):
    """Review of #1153: `ws_kept` is the workshop's words as rollouts of `all` keep them, never
    the last one's alone: an old `all steer=off`, then a new `all` leaving steer out."""
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,ip\nalice,198.51.100.1\n")
    ws = dataclasses.replace(HARVARD, roster=str(roster), out_dir=str(tmp_path))
    config = dataclasses.replace(CONFIG, workshops=(ws, *CONFIG.workshops[1:]))
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "steer=off"], ["alice"])
    both(ledger, "P-2", ["v0.2.24", "all", "raw-log=meta"], ["alice"],
         settings={"alice": {"steer": "off", "raw-log": "meta"}})  # fmt: skip
    assert read_fleet(config, ws, ledger).ws_kept == {"steer": "off", "raw-log": "meta"}


def test_an_old_adopt_spare_takes_the_fleets_release_for_its_defaults():
    """Review of #1153: an `!adopt-spare` record from before #1147 installed the fleet's release,
    not its first word's (the slug): v0.2.18's bridge holds its own `unmentioned`, `all`."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.18", "all"], ["alice"], server="v0.2.18+c")
    both(ledger, "P-2", ["carol", "zab-spare-1"], ["carol", "zab-spare-1"], verb="adopt-spare")
    assert ledger.workshop(WS).kept["carol"]["unmentioned"].value == "all"


@pytest.mark.parametrize("damage", ["deflate", "crc", "header", "method"])
def test_a_damaged_wheel_is_a_refusal(tmp_path, damage):
    """Codex rounds 21 and 22 on #1153: a wheel whose `zab/config.py` doesn't open or read back,
    a deflate stream that doesn't inflate (`zlib.error`), a bad CRC (`BadZipFile` at its end), a
    local header that doesn't match, a method it can't inflate (`NotImplementedError`), is a
    ValueError naming it, so that `record` refuses the plan, or makes it STALE at its rebuild,
    rather than an exception that leaves it approved and unapplied."""
    wheel = tmp_path / "zulip_agent_bridge-0.2.24-py3-none-any.whl"
    method = zipfile.ZIP_DEFLATED if damage == "deflate" else zipfile.ZIP_STORED
    with zipfile.ZipFile(wheel, "w", method) as whl:
        whl.writestr("zab/config.py", "class BridgeConfig:\n    steer: bool = True\n" * 200)
    data = bytearray(wheel.read_bytes())
    start = data.index(b"zab/config.py") + len("zab/config.py")
    if damage == "deflate":
        data[start + 4 : start + 40] = b"\xff" * 36  # the stream, past its header
    elif damage == "crc":
        at = data.index(b"steer", start)  # one byte of the stored member: its CRC fails
        data[at] = ord("S")
    elif damage == "header":  # its local header's signature (Codex round 22)
        data[0:4] = b"PK\x00\x00"
    else:  # a compression method zipfile has no codec for, in both headers (round 22)
        for at in (0, data.index(b"PK\x01\x02")):
            method = at + (8 if at == 0 else 10)
            data[method : method + 2] = (99).to_bytes(2, "little")
    wheel.write_bytes(bytes(data))
    with pytest.raises(ValueError, match=r"0\.2\.24-py3-none-any\.whl is damaged"):
        kept.lacking(str(wheel))
    with pytest.raises(ValueError, match=r"move it aside, out of /var/lib/zab-admin/"):
        kept.record({"alice": {}}, "v0.2.24", str(wheel))


def test_a_wheel_without_its_config_is_read_by_the_version(tmp_path):
    """Review round 2 on #1153: a real wheel with no `zab/config.py` is none `lacking` can read,
    so `None` (by the version), never an exception: without the member check, `whl.open`'s
    `KeyError` would escape `record` at planning or approval."""
    wheel = tmp_path / "zulip_agent_bridge-0.2.24-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as whl:
        whl.writestr("zab/__init__.py", "")
    assert kept.lacking(str(wheel)) is None
    assert kept.record({"alice": {}}, "v0.2.24", str(wheel))["rows"] == {"alice": {}}


def test_an_old_rollout_that_leaves_out_a_named_default_makes_no_lost():
    """Review round 2 on #1153 (`fleet.py`'s `Lost` branch): an old `alice multi-party=on`, the
    default, then an old rollout of alice without it: the value is the same, so nothing was
    set back, and no `Lost` is made."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "alice", "multi-party=on"], ["alice"])
    assert ledger.workshop(WS).kept["alice"]["multi-party"].named
    both(ledger, "P-2", ["v0.2.23", "alice"], ["alice"])
    assert ledger.workshop(WS).lost.get("alice", {}) == {}
    assert ledger.workshop(WS).kept["alice"]["multi-party"].value == "on"


def test_a_config_over_the_cap_is_refused_as_damaged(tmp_path, monkeypatch):
    """Codex round 23 on #1153: a `zab/config.py` longer than `kept._CONFIG` is refused as
    damaged, never cut and read as lacking the fields past the cut (push_config reads it
    whole); one at the cap is read."""
    monkeypatch.setattr(kept, "_CONFIG", 64)
    wheel = tmp_path / "zulip_agent_bridge-0.2.24-py3-none-any.whl"
    source = "class BridgeConfig:\n    multi_party: bool = True\n"
    with zipfile.ZipFile(wheel, "w") as whl:
        whl.writestr("zab/config.py", "#" * (64 - len(source) - 1) + "\n" + source)
    assert kept.lacking(str(wheel)) == {"steer", "unmentioned"}  # 64 bytes: read whole
    with zipfile.ZipFile(wheel, "w") as whl:
        whl.writestr("zab/config.py", "#" * 64 + "\n" + source)
    with pytest.raises(ValueError, match=r"is damaged \(its zab/config\.py is over 64 bytes\): "):
        kept.lacking(str(wheel))

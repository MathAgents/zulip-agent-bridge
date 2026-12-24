"""The five settings a rollout writes, kept per row (#1147; `zab.admin.kept`, ADMIN §3, action 4):
each row's record in the ledger, from every rollout's and `!adopt-spare`'s `apply_start`; a
rollout that leaves one out gives each row its own; records from before #1147 read as their code
applied them; `!adopt-spare` gives a spare the workshop's."""

import dataclasses
import re
import zipfile
from pathlib import Path

import pytest

from zab.admin import actions, kept
from zab.admin.actions import ActionError, Fleet, Row, build
from zab.admin.fleet import ApplyEnd, Ledger, read_fleet
from zab.admin.grammar import Command, parse
from zab.admin.kept import Lost, Setting
from zab.admin.planning import NOTE_CHARS
from zab.admin.runner import _new_vms

from .botkit import fake_wheel, record_wheel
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
        FLEET, kept=state.kept, lost=state.lost, ws_kept=kept.named(state.rollout or ()),
        asked=dict(state.asked),
    )  # fmt: skip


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
    record_wheel(whl)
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
    record_wheel(whl)
    for named in ({"unmentioned": "last"}, {"unmentioned": "all"}, {"steer": "on"}):
        with pytest.raises(ValueError, match="kept for carol"):
            kept.record({"carol": named}, "v0.2.18", str(whl))
    assert kept.record({"carol": {"steer": "off"}}, "v0.2.18", str(whl))["rows"]
    assert kept.defaults_of(None, "v0.1.0rc6")["multi-party"] == "off"
    assert kept.defaults_of(None, "v0.1.0")["multi-party"] == "on"


def test_adopt_spare_refuses_a_key_its_release_lacks_or_a_wheel_it_cant_read(layout):
    """Codex round 7 on #1153: `!adopt-spare`'s steps retag the spare before push_config could
    refuse a key its release lacks, so its plan refuses it first. A wheel whose
    `zab/config.py` can't be read at all, which push_config refuses past the retag too, is
    refused in push_config's words, never read by the version (#1166): one without it, `cannot
    read …`; one that doesn't open, as damaged, as push_config now refuses it too (#1335)."""
    spare = dataclasses.replace(FLEET, settings=("unmentioned=last",))  # v0.2.2: no such key
    wheel = Path(layout.wheels) / "zulip_agent_bridge-0.2.2-py3-none-any.whl"
    fake_wheel(wheel, lacks=("unmentioned",))  # as v0.2.2's is
    with pytest.raises(ActionError, match=r"v0.2.2 can.t give `unmentioned=last`"):
        build(command("!adopt-spare carol zab-spare-1", spare), spare, layout=layout)
    name = r"zulip_agent_bridge-0\.2\.2-py3-none-any\.whl"
    damaged = rf"{name} is damaged \(BadZipFile opening it\)"
    unread = rf"cannot read zab/config\.py of the wheel {name}"
    for unreadable, said in ((b"", damaged), (b"not a zip", damaged), (None, unread)):
        if unreadable is None:  # no zab/config.py
            with zipfile.ZipFile(wheel, "w") as whl:
                whl.writestr("zab/__init__.py", "")
        else:
            wheel.write_bytes(unreadable)
        record_wheel(wheel)  # placed so: its bytes are deploy.sh's
        with pytest.raises(ActionError, match=rf"^{said}: move it aside"):
            build(command("!adopt-spare carol zab-spare-1", FLEET), FLEET, layout=layout)
    with pytest.raises(ValueError, match="unmentioned=last"):
        kept.record({"carol": {"unmentioned": "last"}}, "v0.2.2", "/nowhere.whl", steps_first=True)
    assert kept.record({"carol": {"unmentioned": "last"}}, "v0.2.2", "/nowhere.whl")["rows"]


def test_adopt_spare_refuses_a_wheel_whose_pins_push_config_refuses(layout):
    """#1218 (review of #1225): push_config refuses a wheel whose `zab/pins.py` is malformed,
    but past the spare's retag. Adoption's check reads it as it reads `zab/config.py`, and its
    plan, and `!status`, refuse first, in push_config's words. A release with no pins, an empty
    file or none, goes: push_config leaves the CLIs as they are."""
    wheel = Path(layout.wheels) / "zulip_agent_bridge-0.2.2-py3-none-any.whl"
    for pins in ("", "  \n", None):
        fake_wheel(wheel)
        if pins is not None:
            with zipfile.ZipFile(wheel, "a") as whl:
                whl.writestr("zab/pins.py", pins)
            record_wheel(wheel)
        assert build(command("!adopt-spare carol zab-spare-1", FLEET), FLEET, layout=layout)
    fake_wheel(wheel)
    with zipfile.ZipFile(wheel, "a") as whl:
        whl.writestr("zab/pins.py", 'CODEX_VERSION = "0.169.1"\n')
    record_wheel(wheel)
    said = r"^the release's zab/pins\.py: has no string CODEX_PACKAGE_SHA256, CLAUDE_VERSION, "
    with pytest.raises(ActionError, match=said):
        build(command("!adopt-spare carol zab-spare-1", FLEET), FLEET, layout=layout)
    assert actions.adoption_check(FLEET, layout.wheels)[0].startswith("the release's zab/pins.py")
    # Codex round 4 on #1250: source too complex to parse, in pins.py or config.py, which
    # raises RecursionError (a long chain) or MemoryError (deep nesting), is no exception out;
    # since #1364 each is the release's refusal, the plan's too, never a read by the version
    for deep in ("x = " + "1+" * 200000 + "1\n", "x = " + "-" * 200000 + "1\n"):
        with zipfile.ZipFile(wheel, "w") as whl:
            whl.writestr("zab/config.py", deep)
        record_wheel(wheel)
        with pytest.raises(ValueError) as refused:
            kept.lacking(str(wheel))
        assert str(refused.value) == "the release's zab/config.py: doesn't parse: too complex: " + (
            "give the fleet a release whose zab/config.py parses"
        )
        fake_wheel(wheel)
        with zipfile.ZipFile(wheel, "a") as whl:
            whl.writestr("zab/pins.py", deep)
        record_wheel(wheel)
        assert kept.pins_refusal(str(wheel)) == "the release's zab/pins.py: doesn't parse: " + (
            "too complex: give the fleet a release whose zab/pins.py parses"
        )
    # Codex round 3 on #1250: a wheel that doesn't open again after `lacking`'s read is refused,
    # never passed unchecked
    gone = str(Path(layout.wheels) / "gone.whl")
    assert kept.pins_refusal(gone) == (
        "gone.whl is damaged (FileNotFoundError opening it): move it aside, out of "
        "/var/lib/zab-admin/releases/wheels/: deploy.sh places no wheel of that name"
    )


@pytest.mark.parametrize("damage", ["crc", "cap", "utf-8", "lzma"])
def test_a_damaged_pins_member_is_refused_as_a_damaged_wheel(layout, damage):
    """Codex on #1250: a bad CRC on `zab/pins.py` raised `BadZipFile`, read as no such file,
    so the plan went on to the retag; and a read cut at the cap in the middle of a character
    failed to decode, read as no pins, before the size was checked; and a file that isn't
    UTF-8, which push_config reads as none but the bridge fails to import (round 2). Each is
    refused before any step, as `lacking` refuses a damaged `zab/config.py`; so is an LZMA
    stream that doesn't decompress (round 3), now for its method, before it is opened (#1258,
    Codex round 1 on #1262). A damaged wheel, but for the file that isn't UTF-8, the release's,
    which another copy of the wheel doesn't change (round 4); and the one over the cap, now
    refused by its listed size before any read, with the remedy for each cause (#1258, Codex
    round 2 on #1262)."""
    wheel = Path(layout.wheels) / "zulip_agent_bridge-0.2.2-py3-none-any.whl"
    fake_wheel(wheel)
    cap = kept._CONFIG  # the read's cut, one byte past it, splits the é
    pins = "#" * cap + "é\n" if damage == "cap" else 'CODEX_VERSION = "0.169.1"\n'
    pins = pins.encode().replace(b"0.169", b"0.\xff69") if damage == "utf-8" else pins
    method = zipfile.ZIP_LZMA if damage == "lzma" else zipfile.ZIP_STORED
    with zipfile.ZipFile(wheel, "a", method) as whl:
        whl.writestr("zab/pins.py", pins * (50 if damage == "lzma" else 1))
    if damage == "lzma":  # its stream, past the member's name: `LZMAError` (Codex round 3)
        data = bytearray(wheel.read_bytes())
        at = data.index(b"zab/pins.py") + len("zab/pins.py")
        data[at + 12 : at + 40] = b"\xff" * 28
        wheel.write_bytes(bytes(data))
    if damage == "crc":
        data = bytearray(wheel.read_bytes())
        at = data.index(b"CODEX_VERSION", data.index(b"zab/pins.py"))
        data[at] = ord("X")
        wheel.write_bytes(bytes(data))
    record_wheel(wheel)
    why = {"crc": "BadZipFile reading its zab/pins.py",
           "cap": f"lists its zab/pins.py at {cap + 3} bytes, over the {cap} the bot reads",
           "utf-8": "the release's zab/pins.py: doesn't parse: ",  # as Python (#1364)
           "lzma": "its zab/pins.py is compressed with lzma, which no release's build uses"
           }[damage]  # fmt: skip
    said = actions.adoption_check(FLEET, layout.wheels)[0]
    theirs = damage == "utf-8"  # the release's to fix (round 4)
    first = "the release's zab/pins.py" if theirs else "zulip_agent_bridge-0.2.2-py3"
    assert said.startswith(first) and why in said, said
    with pytest.raises(ActionError, match=r"zab/pins\.py"):
        build(command("!adopt-spare carol zab-spare-1", FLEET), FLEET, layout=layout)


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
        return str(record_wheel(path))

    assert kept.lacking(wheel("now.whl", config)) == frozenset()
    old = "class BridgeConfig:\n    machine: str = ''\n"
    assert kept.lacking(wheel("old.whl", old)) == {"multi-party", "steer", "unmentioned"}
    assert kept.record({}, "v0.2.24", wheel("old2.whl", old))["defaults"] == DEFAULTS | {
        "multi-party": "off", "steer": "off", "unmentioned": "all",
    }  # fmt: skip
    assert kept.record({}, "v0.2.2", wheel("now2.whl", config))["defaults"] == DEFAULTS
    (tmp_path / "stub.whl").write_bytes(b"wheel")  # damaged: no guess by version (#1335)
    record_wheel(tmp_path / "stub.whl")
    with pytest.raises(ValueError, match=r"^stub\.whl is damaged \(BadZipFile opening it\): "):
        kept.lacking(str(tmp_path / "stub.whl"))
    assert kept.lacking(str(tmp_path / "missing.whl")) is None
    with pytest.raises(ValueError, match=r"^the release's zab/config\.py: doesn't parse: "):
        kept.lacking(wheel("bad.whl", "class ("))  # the release's, never by version (#1364)
    assert kept.defaults_of(None, "v0.2.19rc1")["unmentioned"] == "all"
    assert kept.defaults_of(None, "v0.1.2")["steer"] == "off"
    assert kept.defaults_of(None, "v0.2.0")["steer"] == "on"


def test_a_refused_wheels_command_is_never_cut(tmp_path, monkeypatch):
    """#1462: every refusal that ends with the command placing a wheel again fits a plan's note
    whole (`planning.NOTE_CHARS`), under the longest words put before it (`Planning._apply`'s),
    for a release candidate's name and the largest size a member's zip header lists."""
    name = "zulip_agent_bridge-0.10.99rc99-py3-none-any.whl"
    wheel = fake_wheel(tmp_path / name)
    placed = Path(kept.DEPLOYS).read_text(encoding="utf-8")
    monkeypatch.setattr(kept, "DEPLOYS", str(tmp_path / "deploys.jsonl"))
    (tmp_path / "deploys.jsonl").write_text(placed.replace("sha256", "sum"), encoding="utf-8")
    no_sum = kept.not_as_placed(str(wheel))
    (tmp_path / "deploys.jsonl").unlink()
    unnamed = kept.not_as_placed(str(wheel))
    where = str(tmp_path / "deploys.jsonl")
    said = [*(s.replace(where, "/opt/zab-admin/deploys.jsonl") for s in (no_sum, unnamed)),
            kept.unreadable(name), kept._too_large(name, 2**32),
            kept._damaged(name, "its SHA-256 isn't the one deploy.sh recorded as it placed it"),
            kept._too_long(name, "zab/config.py", 2**32, "settings"),
            kept._too_long(name, "zab/pins.py", 2**32, "pins", ", then adopt")]  # fmt: skip
    assert "holds no SHA-256: " in no_sum and "doesn't name it: " in unnamed
    for one in said:
        assert one.endswith(f": {kept._again(name)}") and one.endswith(" --wheel v0.10.99rc99`")
        assert len(f"it no longer builds: {one}") <= NOTE_CHARS, (len(one), one)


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


def test_an_if_idle_rollout_confirms_no_change():
    """Codex round 5 on #1059: `if-idle` may skip a row, whose VM keeps its values, and its plan
    ends done all the same. What it changed stays unconfirmed, so that the next plan says the
    row's VM may have others, never `no change`; what it kept stays as sure as it was, and the
    fleet's release is recorded as before. A later rollout that ends done confirms them."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.24", "all"], ["alice", "bob"], settings={})
    rows = {"alice": {"multi-party": "off"}, "bob": {"multi-party": "off"}}
    args = ["v0.2.27", "all", "multi-party=off", "if-idle"]
    both(ledger, "P-2", args, ["alice", "bob"], settings=rows)
    alice = ledger.workshop(WS).kept["alice"]
    assert alice["multi-party"] == Setting("off", True, "P-2", False)
    assert alice["steer"] == Setting("on", False, "P-1", True)  # kept, as it was
    assert ledger.workshop(WS).release == "v0.2.27"
    both(ledger, "P-3", ["v0.2.27", "all"], ["alice", "bob"], settings=rows)
    assert ledger.workshop(WS).kept["alice"]["multi-party"].sure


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


def test_each_rows_release_is_its_last_rollouts_or_adoptions(tmp_path):
    """#1221: each row's release, from the `apply_start` of its last rollout or `!adopt-spare`,
    as its record of the five counts (a rollout cut short included): the rollout's version, or
    the fleet's release that the adoption installs. A record whose version or settings don't
    read back forgets both the row's settings and its release (Codex on #1242), so that a row
    without a record is put back with the workshop's values at the workshop's release.
    `read_fleet` passes them, copied, for `runner._put_back`."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.18", "all"], ["alice", "bob"], settings={"alice": {}, "bob": {}})
    both(ledger, "P-2", ["v0.2.23", "alice", "unmentioned=last"], ["alice"], exit=1,
         settings={"alice": {"unmentioned": "last"}})  # fmt: skip
    state = ledger.workshop(WS)
    assert state.release == "v0.2.18" and state.releases == {"alice": "v0.2.23", "bob": "v0.2.18"}
    ledger.observe(start("P-3", ["carol", "zab-spare-1"], ["carol", "zab-spare-1"],
                         settings={"carol": {}}, verb="adopt-spare"))  # fmt: skip
    assert state.releases["carol"] == "v0.2.18"  # the fleet's: an adoption names no version
    ledger.observe(start("P-4", ["v0.2.23", "bob"], ["bob"]) | {"args": [7, "bob"]})
    assert "bob" not in state.releases and "bob" not in state.kept
    both(ledger, "P-4a", ["v0.2.23", "bob"], ["bob"], settings={"bob": {"unmentioned": "last"}})
    ledger.observe(start("P-4b", ["v0.2", "bob", "unmentioned=last"], ["bob"],
                         settings={"bob": {"unmentioned": "last"}}))  # fmt: skip
    assert "bob" not in state.releases and "bob" not in state.kept  # no tag's shape: both go
    unreadable = {"settings": {"defaults": DEFAULTS, "rows": {"zoe": {}}}}
    ledger.observe(start("P-5", ["v0.2.23", "carol"], ["carol"], settings={}) | unreadable)
    assert "carol" not in state.releases and "carol" not in state.kept
    both(ledger, "P-6", ["v0.2.23", "carol"], ["carol"], settings={"carol": {}})
    assert state.releases["carol"] == "v0.2.23" and "carol" in state.kept
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,ip\nalice,198.51.100.1\nbob,198.51.100.2\ncarol,\n")
    ws = dataclasses.replace(HARVARD, roster=str(roster), out_dir=str(tmp_path))
    config = dataclasses.replace(CONFIG, workshops=(ws, *CONFIG.workshops[1:]))
    got = read_fleet(config, ws, ledger)
    assert got.releases == {"alice": "v0.2.23", "carol": "v0.2.23"}
    assert got.releases is not state.releases
    assert ledger.copy_of(WS).workshop(WS).releases is not state.releases


# ------------------------------------------------------------------------------ the rollout


def with_carols_vm(fleet: Fleet) -> Fleet:
    """`fleet` with a VM for carol, whom a rollout of `all` then names (#1559)."""
    rows = (dataclasses.replace(r, ip="198.51.100.3") if r.slug == "carol" else r
            for r in fleet.rows)  # fmt: skip
    return dataclasses.replace(fleet, rows=tuple(rows))


def test_a_rollout_gives_each_row_its_own(layout):
    """A named value that every row has as push_config's flag, each row's other named values as
    its own, and the words named now over both; each row's named values go into the records."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "multi-party=off"], ["alice", "bob", "dave"])
    both(ledger, "P-2", ["v0.2.23", "alice", "multi-party=off", "raw-log=meta"], ["alice"])
    both(ledger, "P-3", ["v0.2.23", "bob"], ["bob"])  # back to every default
    fleet = with_carols_vm(fleet_of(ledger))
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
    assert after.settings["rows"] == {row: {} for row in ("alice", "bob", "dave")}


def test_the_plans_settings_are_what_the_ledger_then_records(layout):
    """No second reckoning: a rollout's records, read back, make the next bare rollout give
    every row what this one gave it."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "steer=off"], ["alice", "bob", "carol", "dave"])
    both(ledger, "P-2", ["v0.2.23", "carol", "unmentioned=all"], ["carol"])
    fleet = with_carols_vm(fleet_of(ledger))
    first = build(command("!rollout v0.2.2 all claude-effort=high"), fleet, layout=layout)
    both(ledger, "P-3", first.args, first.targets, settings=first.settings["rows"])
    fleet = with_carols_vm(fleet_of(ledger))
    again = build(command("!rollout v0.2.2 all"), fleet, layout=layout)
    assert again.settings == first.settings
    assert values(ledger, "carol") == DEFAULTS | {"steer": "on", "unmentioned": "all",
                                                  "claude-effort": "high"}  # fmt: skip
    old = {"unmentioned": "all"}  # v0.2.2 has no `bridge.unmentioned`: the bridge's own
    assert values(ledger, "alice") == DEFAULTS | old | {"steer": "off", "claude-effort": "high"}


def test_a_rollout_of_all_leaves_a_row_without_a_vm_its_record(layout):
    """#1559: `all` names the rows with a VM, so what "every row alike" gives the workshop is what
    those were given. carol, torn down, keeps the record of her last rollout, not confirmed, and
    gets it in the next one that names her; erin, never rolled out, gets the workshop's."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.24", "carol", "raw-log=meta"], ["carol"],
         settings={"carol": {"raw-log": "meta"}})  # fmt: skip
    fleet = dataclasses.replace(fleet_of(ledger), rows=(*FLEET.rows, Row("erin")))
    done = build(command("!rollout v0.2.2 all multi-party=off"), fleet, layout=layout)
    assert done.targets == tuple(done.settings["rows"]) == ("alice", "bob", "dave")
    both(ledger, "P-2", done.args, done.targets, settings=done.settings["rows"])
    assert ledger.workshop(WS).rollout == ("multi-party=off",)
    assert values(ledger, "carol") == DEFAULTS | {"raw-log": "meta"}
    fleet = dataclasses.replace(fleet_of(ledger), rows=(*FLEET.rows, Row("erin")))
    later = build(command("!rollout v0.2.2 carol erin", fleet), fleet, layout=layout)
    assert later.settings["rows"] == {"carol": {"raw-log": "meta"},
                                      "erin": {"multi-party": "off"}}  # fmt: skip


def launched(ledger, fleet, layout, text="!launch carol", *, had=(), exit=0):
    """A `!launch` planned against `fleet` and applied, as the runner records it: `had`, the
    rows that EC2 has a VM of."""
    action = build(command(text, fleet), fleet, layout=layout)
    live = actions.Live(reused=dict.fromkeys(had, "i-1"))
    began = start("P-9", action.args, action.targets, verb="launch") | _new_vms(action, live)
    ledger.observe(began)
    ledger.observe(end("P-9", action.args, action.targets, verb="launch", exit=exit))
    return action


def torn_down():
    """carol rolled out with a raw log of her own, then torn down; `all multi-party=off` since."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.24", "carol", "raw-log=meta"], ["carol"],
         settings={"carol": {"raw-log": "meta"}})  # fmt: skip
    both(ledger, "P-2", ["carol"], ["carol"], verb="teardown")
    rows = ["alice", "bob", "dave"]
    both(ledger, "P-3", ["v0.2.24", "all", "multi-party=off"], rows,
         settings={row: {"multi-party": "off"} for row in rows})  # fmt: skip
    return ledger


@pytest.mark.parametrize("exit", [0, 1])
def test_a_row_launched_again_starts_from_the_workshops_settings(layout, exit):
    """#1559, the maintainer's decision of Dec 22: carol's new VM takes `multi-party=off`, sent
    to `all` while she had none, and not her own raw log; the launch's plan says so. From the
    launch's `apply_start`, whatever its end."""
    ledger = torn_down()
    before = push("!rollout v0.2.2 carol", fleet_of(ledger), layout)[1]
    assert before == {"carol": {"raw-log": "meta"}}
    action = launched(ledger, fleet_of(ledger), layout, exit=exit)
    assert action.new_vms == ("carol",)
    assert action.notes == (
        "**Settings** (#1559): a new VM that this launch gives carol starts from the workshop's, "
        "not from those the row had before; if it finds the row's VM already there instead, the "
        "row keeps its own. To keep one of these either way, name it in the row's first rollout: "
        "carol `raw-log=meta`.",
    )
    state = ledger.workshop(WS)
    assert "carol" not in state.kept and "carol" not in state.releases
    argv, settings = push("!rollout v0.2.2 carol", with_carols_vm(fleet_of(ledger)), layout)
    assert settings == {"carol": {"multi-party": "off"}} and "--no-multi-party" in argv


def test_a_launch_drops_what_was_lost_too(layout):
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "carol", "raw-log=meta"], ["carol"])
    both(ledger, "P-2", ["v0.2.23", "carol"], ["carol"])
    assert "carol" in ledger.workshop(WS).lost
    launched(ledger, fleet_of(ledger), layout)
    assert ledger.workshop(WS).lost == {}


@pytest.mark.parametrize(
    ("row", "had"),
    [
        (Row("carol", ip="198.51.100.3"), ()),
        (Row("carol", instance="i-0123456789abcdef0"), ()),
        (Row("carol", host="ws-carol"), ()),  # launch.py leaves it alone
        (Row("carol"), ("carol",)),  # EC2 has it: launch.py finds it by its tag
    ],
)
def test_a_launch_leaves_a_row_whose_vm_may_be_there_its_settings(layout, row, had):
    """#1559: only a new VM starts afresh. A teardown can leave a protected VM, and `!launch all`
    names every row."""
    ledger = torn_down()
    rows = tuple(row if r.slug == "carol" else r for r in FLEET.rows)
    fleet = dataclasses.replace(fleet_of(ledger), rows=rows)
    before = dict(ledger.workshop(WS).kept)
    action = launched(ledger, fleet, layout, "!launch all", had=had)
    assert ledger.workshop(WS).kept == before and set(before) == {"alice", "bob", "carol", "dave"}
    assert bool(action.notes) == bool(had)


def test_a_launch_goes_stale_when_what_it_says_of_the_settings_changes(layout):
    """Codex round 1 on #1637: carol's raw log is the workshop's when the launch is planned, so
    it isn't listed; a rollout of `all` changes the workshop's before the approval."""
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "raw-log=meta"], ["alice", "carol"])

    def planned():
        action = build(command("!launch carol"), fleet_of(ledger), layout=layout)
        same = dict.fromkeys(action.inputs, "")
        return action.noted, actions.plan_hash(
            action, release="v0.2.2", digests=same, live=actions.Live()
        )

    (before,), first = planned()
    assert "raw-log" not in before and planned()[1] == first
    both(ledger, "P-2", ["v0.2.23", "all", "raw-log=off"], ["alice"])
    (after,), second = planned()
    assert after.endswith("rollout: carol `raw-log=meta`.") and second != first


def test_a_launch_says_nothing_of_a_row_never_rolled_out(layout):
    """No record, so nothing is dropped; and a value that is the workshop's too isn't listed."""
    assert build(command("!launch carol"), FLEET, layout=layout).notes == ()
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "steer=off"], ["alice", "carol"])
    (note,) = build(command("!launch carol"), fleet_of(ledger), layout=layout).notes
    assert note.endswith("already there instead, the row keeps its own.")


@pytest.mark.parametrize("more", [{}, {"new_vms": "carol"}, {"new_vms": [7]}])
def test_a_launch_record_that_names_no_new_vm_drops_nothing(more):
    """One from before #1559, or whose field doesn't read back."""
    ledger = torn_down()
    ledger.observe(start("P-9", ["carol"], ["carol"], verb="launch") | more)
    assert "carol" in ledger.workshop(WS).kept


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
        {"asked": {"steer": "maybe"}},
    ):
        with pytest.raises(ActionError):
            dataclasses.replace(FLEET, **bad)
    assert dataclasses.replace(FLEET, kept={"alice": good}, ws_kept=None).kept


def test_adopt_spare_records_the_workshops_for_its_row(layout):
    fake_wheel(Path(layout.wheels) / "zulip_agent_bridge-0.2.2-py3-none-any.whl", faithful=True)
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
    record_wheel(wheel)
    with pytest.raises(ValueError, match=r"0\.2\.24-py3-none-any\.whl is damaged"):
        kept.lacking(str(wheel))
    with pytest.raises(ValueError, match=re.escape(f"): {kept._again(wheel.name)}")):
        kept.record({"alice": {}}, "v0.2.24", str(wheel))


def test_a_wheel_without_its_config_is_refused_in_push_configs_words(tmp_path):
    """Review round 2 on #1153: a real wheel with no `zab/config.py` never lets `whl.open`'s
    `KeyError` escape `record` at planning or approval. Every release has one, so such a wheel is
    a damaged copy: refused, a ValueError in push_config's words, where it was read by the
    version, and push_config's dry run gave the tag's remedy (#1343's review, B1)."""
    wheel = tmp_path / "zulip_agent_bridge-0.2.24-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as whl:
        whl.writestr("zab/__init__.py", "")
    record_wheel(wheel)
    said = kept.unreadable(str(wheel))
    assert said.startswith(f"cannot read zab/config.py of the wheel {wheel.name}: move it aside")
    for read in (lambda: kept.lacking(str(wheel)),
                 lambda: kept.record({"alice": {}}, "v0.2.24", str(wheel))):  # fmt: skip
        with pytest.raises(ValueError) as refused:
            read()
        assert str(refused.value) == said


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


def test_a_config_over_the_cap_is_refused_by_its_listed_size(tmp_path, monkeypatch):
    """Codex round 23 on #1153: a `zab/config.py` longer than `kept._CONFIG` is refused, never
    cut and read as lacking the fields past the cut (push_config reads it whole); one at the cap
    is read. The refusal names the size the wheel lists, and a remedy for the release's own
    file, which another copy of the wheel doesn't shorten (#1258, as Codex round 5 on #1250
    found of `zab/pins.py`), and one for a damaged copy (round 2 on #1262)."""
    monkeypatch.setattr(kept, "_CONFIG", 64)
    wheel = tmp_path / "zulip_agent_bridge-0.2.24-py3-none-any.whl"
    source = "class BridgeConfig:\n    multi_party: bool = True\n"
    with zipfile.ZipFile(wheel, "w") as whl:
        whl.writestr("zab/config.py", "#" * (64 - len(source) - 1) + "\n" + source)
    record_wheel(wheel)
    assert kept.lacking(str(wheel)) == {"steer", "unmentioned"}  # 64 bytes: read whole
    with zipfile.ZipFile(wheel, "w") as whl:
        whl.writestr("zab/config.py", "#" * 64 + "\n" + source)
    record_wheel(wheel)
    with pytest.raises(ValueError) as refused:
        kept.lacking(str(wheel))
    assert str(refused.value) == over("zab/config.py", 64 + 1 + len(source))


def over(member: str, size: int) -> str:
    """The refusal of a member over the cap, at a cap of 64 bytes (#1258)."""
    what, then = ("pins", ", then adopt") if member == "zab/pins.py" else ("settings", "")
    name = "zulip_agent_bridge-0.2.24-py3-none-any.whl"
    return (
        f"{name} lists its {member} at {size} bytes, over the 64 the bot reads to check its "
        f"{what}. If the release's own src/{member} is that long, give the fleet a release whose "
        f"{member} fits{then}; if not, this copy is damaged: {kept._again(name)}"
    )


#: The two members over the cap, at a cap of 64 bytes, each as its refusal names it (#1258).
OVER = {member: over(member, 1000) for member in ("zab/config.py", "zab/pins.py")}


def unread(wheel: Path, member: str) -> str:
    """What `lacking` (for `zab/config.py`) or `pins_refusal` says of `wheel`, recorded as it is."""
    record_wheel(wheel)
    if member == "zab/pins.py":
        return kept.pins_refusal(str(wheel))
    with pytest.raises(ValueError) as refused:
        kept.lacking(str(wheel))
    return str(refused.value)


@pytest.mark.parametrize(
    "method",
    [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_LZMA],
    ids=["stored", "deflated", "lzma"],
)
def test_a_member_over_the_cap_is_refused_before_it_is_opened(tmp_path, monkeypatch, method):
    """#1258 (Codex round 5 on #1250): zipfile bounds a deflated member's inflation by the read,
    but decompresses each chunk of an LZMA or bzip2 member whole. So `lacking` and
    `pins_refusal` check each member before they open it: a stored or deflated `zab/config.py`
    or `zab/pins.py` over the cap, by the size its header lists, is refused as the release's,
    with a remedy that works (round 4's for a `zab/pins.py` that isn't UTF-8); an LZMA one, as
    a damaged wheel, for its method (Codex round 1 on #1262). Its 1,000 bytes compress to far
    less than the cap, except stored."""
    monkeypatch.setattr(kept, "_CONFIG", 64)
    for member, said in OVER.items():
        wheel = tmp_path / f"{member[4:-3]}" / "zulip_agent_bridge-0.2.24-py3-none-any.whl"
        wheel.parent.mkdir()
        with zipfile.ZipFile(wheel, "w", method) as whl:
            whl.writestr(member, "#" * 999 + "\n")
            assert (whl.getinfo(member).compress_size < 64) == (method != zipfile.ZIP_STORED)
        if method == zipfile.ZIP_LZMA:
            said = damaged(wheel, f"its {member} is compressed with lzma, which no release's")
        with monkeypatch.context() as m:
            m.setattr(zipfile.ZipFile, "open", lambda *a, **k: pytest.fail("opened"))
            assert unread(wheel, member).startswith(said)


def damaged(wheel: Path, why: str) -> str:
    return f"{wheel.name} is damaged ({why}"


def test_a_header_that_understates_the_size_bounds_the_read(tmp_path, monkeypatch):
    """#1258 (Codex round 1 on #1262): a header can list a size within the cap for a member
    that decompresses to far more. A stored or deflated one is read only to the size it lists,
    whose CRC then fails: a damaged wheel, as before (Codex round 1 on #1250). An LZMA or
    bzip2 one, which zipfile would decompress a chunk at a time whole before it cut it to that
    size, is refused for its method, unopened, whatever its sizes say. The compressed size is
    left as it is: it bounds nothing (a valid deflate stream can be many times its output)."""
    monkeypatch.setattr(kept, "_CONFIG", 64)
    methods = {zipfile.ZIP_STORED: "", zipfile.ZIP_DEFLATED: "",
               zipfile.ZIP_LZMA: "lzma", zipfile.ZIP_BZIP2: "bzip2"}  # fmt: skip
    for method, name in methods.items():
        for member in OVER:
            wheel = tmp_path / f"{method}{member[4:-3]}" / "zulip_agent_bridge-0.2.24-py3.whl"
            wheel.parent.mkdir()
            with zipfile.ZipFile(wheel, "w", method) as whl:
                whl.writestr(member, "#" * 999 + "\n")
            data = bytearray(wheel.read_bytes())
            central = data.index(b"PK\x01\x02")
            data[central + 24 : central + 28] = (10).to_bytes(4, "little")  # its listed size
            wheel.write_bytes(bytes(data))
            if not name:
                why = f"BadZipFile reading its {member}): move it aside"
                assert unread(wheel, member).startswith(damaged(wheel, why))
                continue
            with monkeypatch.context() as m:
                m.setattr(zipfile.ZipFile, "open", lambda *a, **k: pytest.fail("opened"))
                why = f"its {member} is compressed with {name}, which no release's build uses)"
                assert unread(wheel, member).startswith(damaged(wheel, why))

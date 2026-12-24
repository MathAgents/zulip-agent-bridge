"""One read of what a workshop's rows have (#1147, criterion 3; `kept.recorded`): `!status`'s lines
on the five settings, from the fleet's record: each row's values, the rows with no record, the
values not confirmed on a VM, and what a spare gets."""

import dataclasses
import re
import zipfile

import pytest

from zab.admin import kept, planning
from zab.admin.fleet import Ledger
from zab.admin.planning import Planning

from .botkit import HARVARD, OLGA, fake_wheel, incoming, make_site, record_wheel
from .test_admin_actions import FLEET
from .test_admin_kept import WS, both, fleet_of
from .test_admin_status_reply import Reads, alice, read

ROWS = ["alice", "bob", "carol"]


def fleet_now(ledger):
    """`fleet_of`, with the ledger's own records for `!adopt-spare` (`planning.adoption`)."""
    state = ledger.workshop(WS)
    return dataclasses.replace(
        fleet_of(ledger), held=state.held, release=state.release, settings=state.settings
    )


def lines(ledger, rows=ROWS):
    state = ledger.workshop(WS)
    return kept.recorded(rows, state.kept, kept.named(state.rollout or ()))


def test_one_read_shows_each_rows_values():
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all", "multi-party=off"], ["alice", "bob"])
    both(ledger, "P-2", ["v0.2.23", "bob", "multi-party=off", "raw-log=meta"], ["bob"])
    assert lines(ledger) == [
        "**Settings** on record (#1147): `steer=on`, `multi-party=off` (named), `raw-log=off` on "
        "alice, `raw-log=meta` (named) on bob, `unmentioned=last`, `claude-effort=medium`.",
        "**No readable rollout on record** for carol: the bot doesn't know its settings until one.",
        "**A spare gets** the workshop's: `multi-party=off`; every other its release's default.",
    ]


def test_values_not_confirmed_are_said_as_a_plan_says_them():
    ledger = Ledger()
    both(ledger, "P-1", ["v0.2.23", "all"], ROWS)
    rows = {row: {"raw-log": "meta"} for row in ROWS}
    both(ledger, "P-2", ["v0.2.24", "all", "raw-log=meta"], ROWS, exit=1, settings=rows)
    assert lines(ledger)[1] == (
        f"{kept.UNSURE}alice `raw-log=meta` (P-2); bob `raw-log=meta` (P-2); carol "
        "`raw-log=meta` (P-2). Its VM may have others."
    )
    state = ledger.workshop(WS)
    # what `!adopt-spare` does, never a spare's settings it refuses to give (review of #1160)
    assert kept.recorded(ROWS, state.kept, None)[-1] == (
        "**A spare gets** nothing yet: the workshop's record of its settings doesn't read "
        "back, so `!adopt-spare` is refused until a rollout of `all` gives readable ones."
    )
    refused, _ = planning.adoption(fleet_now(ledger), "/no")
    assert kept.recorded(ROWS, state.kept, {}, refused)[-1] == (
        "**A spare gets** nothing yet: `!adopt-spare` is refused until the bot has readable "
        "records of a `!provision zulip` and a `!rollout` of `all` that ended done, at a release "
        "this server takes."
    )


async def test_a_fleets_worth_of_settings_is_cut_and_attached_whole(tmp_path, monkeypatch):
    """Codex round 1 on #1160: 100 rows' values not confirmed make a line longer than a message;
    the answer keeps its room and footer, and attaches the settings whole."""

    monkeypatch.setattr(planning, "SETTINGS_ROOM", 300)
    site = make_site(tmp_path)
    server = site.server(planner=Planning(Reads(read(alice()))))
    await server.start()
    harvard = next(b for b in server.bots if b.user_id == HARVARD)
    try:
        rows = {row: {"raw-log": "meta"} for row in ("alice", "bob", "carol")}
        both(server.ledger, "P-1", ["v0.2.24", "all", "raw-log=meta"], list(rows), exit=1,
             settings=rows)  # fmt: skip
        await harvard.on_message(incoming(OLGA, "!status all", mid=5000))
        while server.planner.tasks:
            await next(iter(server.planner.tasks))
        text = site.realm.posts(HARVARD)[-1]["content"]
        assert "*The settings, cut to fit; the whole of them: [settings.txt](" in text
        assert "Its VM may have others." not in text  # the line cut, shown whole attached
        assert text.split("\n")[-1].startswith("`audit #")
        (whole,) = [v for k, v in site.realm.uploads.items() if k.endswith("settings.txt")]
        assert b"carol `steer=on` (P-1)" in whole and b"Its VM may have others." in whole
    finally:
        await server.close()


async def test_status_answers_with_the_settings_on_record(tmp_path):
    """Through the bot's own planner: the table, then the rows' settings from the ledger."""
    site = make_site(tmp_path)
    server = site.server(planner=Planning(Reads(read(alice()))))
    await server.start()
    harvard = next(b for b in server.bots if b.user_id == HARVARD)
    try:
        both(server.ledger, "P-0", ["hold", "all"], ["alice", "bob", "carol"],
             verb="provision zulip")  # fmt: skip
        (tmp_path / "wheels").mkdir(exist_ok=True)  # the wheel `!adopt-spare` would install
        fake_wheel(tmp_path / "wheels" / "zulip_agent_bridge-0.2.5-py3-none-any.whl", faithful=True)
        both(server.ledger, "P-1", ["v0.2.5", "all", "steer=off"], ["alice", "bob"])
        await harvard.on_message(incoming(OLGA, "!status all", mid=5000))
        while server.planner.tasks:
            await next(iter(server.planner.tasks))
        text = site.realm.posts(HARVARD)[-1]["content"]
        assert "\n\n**Settings** on record (#1147): `steer=off` (named), " in text
        assert "\n\n**No readable rollout on record** for carol: " in text
        assert (  # the values adoption writes, each: v0.2.5 lacks `unmentioned` (Codex round 7)
            "\n\n**A spare gets** the workshop's: `steer=off`; every other as `!adopt-spare` "
            "writes it: `multi-party=on`, `raw-log=off`, `unmentioned=all`, "
            "`claude-effort=medium`."
        ) in text
        assert text.split("\n")[-1].startswith("`audit #")
    finally:
        await server.close()


async def test_the_settings_room_follows_the_realms_message_limit(tmp_path):
    """Codex rounds on #1160: on a realm whose messages hold 1,500 characters, the settings get
    at most a fifth of them, never a fixed 2,000: cut, attached whole, and the footer kept."""
    site = make_site(tmp_path)
    server = site.server(planner=Planning(Reads(read(alice()))))
    await server.start()
    harvard = next(b for b in server.bots if b.user_id == HARVARD)
    harvard.client.limits["max_message_length"] = 1500
    try:
        rows = {row: {"raw-log": "meta"} for row in ("alice", "bob", "carol")}
        both(server.ledger, "P-1", ["v0.2.24", "all", "raw-log=meta"], list(rows), exit=1,
             settings=rows)  # fmt: skip
        await harvard.on_message(incoming(OLGA, "!status all", mid=5000))
        while server.planner.tasks:
            await next(iter(server.planner.tasks))
        text = site.realm.posts(HARVARD)[-1]["content"]
        assert len(text) <= 1500 and text.split("\n")[-1].startswith("`audit #")
        assert "*The settings, cut to fit; the whole of them: [settings.txt](" in text
    finally:
        await server.close()


def test_the_spare_line_says_what_adoption_would_refuse(tmp_path):
    """Codex rounds 3 to 5 on #1160: a spare is never promised settings `!adopt-spare` would
    refuse to give; the line says why, in adoption's own words (`actions.adoption_check`,
    which its plan raises): no wheel of the fleet's release here, a setting that release
    doesn't act on (`kept.record`), or the fleet's waker on without an alerts channel; and
    where it gives them, the values it writes for the others (Codex round 7). A wheel whose
    `zab/config.py` it can't read is refused, as push_config refuses it (#1166)."""
    ledger = Ledger()
    both(ledger, "P-0", ["hold", "all"], ROWS, verb="provision zulip")
    both(ledger, "P-1", ["v0.2.23", "all", "unmentioned=all"], ROWS)
    state, wheels = ledger.workshop(WS), str(tmp_path)
    assert planning.adoption(fleet_now(ledger), wheels) == (
        "since no wheel for v0.2.23 on this server: deploy.sh --wheel first",
        {},
    )
    for version in ("0.2.23", "0.2.10"):  # each with its release's fields (`kept.lacking`)
        fake_wheel(tmp_path / f"zulip_agent_bridge-{version}-py3-none-any.whl", faithful=True)
    # today's push_config defaults, not v0.2.23's own (Codex round 7)
    assert planning.adoption(fleet_now(ledger), wheels) == ("", kept.DEFAULTS)
    no_alerts = dataclasses.replace(FLEET.workshop, alerts_channel=None)
    woken = dataclasses.replace(fleet_now(ledger), waker=True, workshop=no_alerts)
    assert planning.adoption(woken, wheels) == (
        "since the fleet's waker is on, and this workshop has no alerts_channel in admin.toml",
        {},
    )
    state.release = "v0.2.10"  # a release without `unmentioned`, however the record got there
    assert planning.adoption(fleet_now(ledger), wheels) == (
        "since v0.2.10 can't give `unmentioned=all` (named, or kept for a spare), which it "
        "doesn't act on: roll out a later release",
        {},
    )
    wheel = tmp_path / "zulip_agent_bridge-0.2.10-py3-none-any.whl"
    damaged = f"{wheel.name} is damaged (BadZipFile opening it)"  # as push_config says (#1335)
    unread = f"cannot read zab/config.py of the wheel {wheel.name}"
    for unreadable, said in ((b"", damaged), (b"not a zip", damaged), (None, unread)):
        if unreadable is None:  # no zab/config.py
            with zipfile.ZipFile(wheel, "w") as whl:
                whl.writestr("zab/__init__.py", "")
        else:
            wheel.write_bytes(unreadable)
        record_wheel(wheel)
        again = f"since {said}: {kept._again(wheel.name)}"
        assert planning.adoption(fleet_now(ledger), wheels) == (again, {})


async def test_the_settings_fit_what_the_other_lines_leave(tmp_path, monkeypatch):
    """Codex round 3 on #1160: on a realm of 1,200 characters, a long line of retired rows leaves
    the settings less than a fifth of it: they get what is left, here not even room for their
    note, so they are left out and the answer stays within the limit with its footer (#767).
    The code before the fix posted 1,200 characters, cut at the end."""
    retired = "*Retired, so left out: " + ", ".join(
        f"zab-row-with-a-long-slug-{n:07d} (2026-11-30 14:{n:02d}:00 UTC)" for n in range(13)
    ) + ".*"  # fmt: skip
    monkeypatch.setattr(planning, "left_out", lambda fleet: retired)
    site = make_site(tmp_path)
    server = site.server(planner=Planning(Reads(read(alice()))))
    await server.start()
    harvard = next(b for b in server.bots if b.user_id == HARVARD)
    harvard.client.limits["max_message_length"] = 1200
    try:
        rows = {row: {"raw-log": "meta"} for row in ("alice", "bob", "carol")}
        both(server.ledger, "P-1", ["v0.2.24", "all", "raw-log=meta"], list(rows), exit=1,
             settings=rows)  # fmt: skip
        await harvard.on_message(incoming(OLGA, "!status all", mid=5000))
        while server.planner.tasks:
            await next(iter(server.planner.tasks))
        text = site.realm.posts(HARVARD)[-1]["content"]
        assert retired in text and len(text) <= 1200, len(text)
        assert "**Settings** on record" not in text and "settings.txt" not in text
        assert text.split("\n")[-1].startswith("`audit #")
    finally:
        await server.close()


async def test_a_small_realm_still_says_where_the_settings_are(tmp_path):
    """Codex round 5 on #1160: on a realm of 800 characters, the settings' lines don't fit
    beside a short table, but their note does: it attaches them whole, and the footer stays."""
    site = make_site(tmp_path)
    server = site.server(planner=Planning(Reads(read(alice()))))
    await server.start()
    harvard = next(b for b in server.bots if b.user_id == HARVARD)
    harvard.client.limits["max_message_length"] = 800
    try:
        rows = {row: {"raw-log": "meta"} for row in ("alice", "bob", "carol")}
        both(server.ledger, "P-1", ["v0.2.24", "all", "raw-log=meta"], list(rows), exit=1,
             settings=rows)  # fmt: skip
        await harvard.on_message(incoming(OLGA, "!status all", mid=5000))
        while server.planner.tasks:
            await next(iter(server.planner.tasks))
        text = site.realm.posts(HARVARD)[-1]["content"]
        assert "*The settings, cut to fit; the whole of them: [settings.txt](" in text
        assert len(text) <= 800 and text.split("\n")[-1].startswith("`audit #"), len(text)
    finally:
        await server.close()


async def test_a_short_table_leaves_room_for_the_settings_note(tmp_path):
    """Codex round 6 on #1160: on a realm of 500 characters, one row's short table leaves room
    for the settings' note beside it, though not for the room a cut table's note takes: the
    note attaches them whole, and the footer stays."""
    site = make_site(tmp_path)
    server = site.server(planner=Planning(Reads(read(alice()))))
    await server.start()
    harvard = next(b for b in server.bots if b.user_id == HARVARD)
    harvard.client.limits["max_message_length"] = 500
    try:
        rows = {"alice": {"raw-log": "meta"}}
        both(server.ledger, "P-1", ["v0.2.24", "alice", "raw-log=meta"], ["alice"], exit=1,
             settings=rows)  # fmt: skip
        await harvard.on_message(incoming(OLGA, "!status alice", mid=5000))
        while server.planner.tasks:
            await next(iter(server.planner.tasks))
        text = site.realm.posts(HARVARD)[-1]["content"]
        assert "*The settings, cut to fit; the whole of them: [settings.txt](" in text
        assert len(text) <= 500 and text.split("\n")[-1].startswith("`audit #"), len(text)
    finally:
        await server.close()


async def test_a_wheel_it_cant_check_leaves_the_answer(tmp_path, monkeypatch):
    """Codex round 6 on #1160: a check of `!adopt-spare` that fails (a damaged wheel) leaves
    the table, the rows' settings and the footer; the spare line says it couldn't check."""

    def damaged(fleet, wheels):
        raise RuntimeError("Error -3 while decompressing data")

    monkeypatch.setattr(planning, "adoption", damaged)
    site = make_site(tmp_path)
    server = site.server(planner=Planning(Reads(read(alice()))))
    await server.start()
    harvard = next(b for b in server.bots if b.user_id == HARVARD)
    try:
        both(server.ledger, "P-1", ["v0.2.23", "all", "steer=off"], ["alice", "bob"])
        await harvard.on_message(incoming(OLGA, "!status all", mid=5000))
        while server.planner.tasks:
            await next(iter(server.planner.tasks))
        text = site.realm.posts(HARVARD)[-1]["content"]
        assert "\n\n**Settings** on record (#1147): `steer=off` (named), " in text
        assert text.split("\n")[-2] == (  # never "its release's default" (#1166)
            "**A spare gets** the workshop's: `steer=off`; the others not known: the bot "
            "couldn't check !adopt-spare."
        )
        assert text.split("\n")[-1].startswith("`audit #")
    finally:
        await server.close()


def test_a_damaged_wheel_is_refused(tmp_path):
    """Codex rounds 6 and 7 on #1160: a wheel whose `zab/config.py` doesn't inflate
    (`zlib.error`) is refused, as a ValueError that names it (`kept.record`'s refusal), so
    that `!adopt-spare` stops before its first step and `!status` says why, never an
    exception that ends the answer, nor a version's guess that push_config would then fail."""
    import zipfile

    wheel = tmp_path / "zulip_agent_bridge-0.2.24-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as whl:
        whl.writestr("zab/config.py", "class BridgeConfig:\n    steer: bool = True\n" * 200)
    data = bytearray(wheel.read_bytes())
    start = data.index(b"zab/config.py") + len("zab/config.py")
    data[start + 4 : start + 40] = b"\xff" * 36  # the deflate stream, past its header
    wheel.write_bytes(bytes(data))
    record_wheel(wheel)
    with pytest.raises(ValueError, match=re.escape("0.2.24-py3-none-any.whl is damaged (error ")):
        kept.lacking(str(wheel))
    ledger = Ledger()
    both(ledger, "P-0", ["hold", "all"], ROWS, verb="provision zulip")
    both(ledger, "P-1", ["v0.2.24", "all"], ROWS)
    refused, _ = planning.adoption(fleet_now(ledger), str(tmp_path))
    assert refused.startswith("since zulip_agent_bridge-0.2.24-py3-none-any.whl is damaged")
    assert refused.endswith(f"): {kept._again(wheel.name)}")


async def test_status_reads_its_answer_once(tmp_path, monkeypatch):
    """Codex round 7 on #1160: `!status` sizes and renders its table from one parse and scrub
    of the read (`planning.status_parts`), however many times it fits the answer."""
    calls = []
    parts = planning.status_parts
    monkeypatch.setattr(planning, "status_parts", lambda *a: calls.append(1) or parts(*a))
    site = make_site(tmp_path)
    server = site.server(planner=Planning(Reads(read(alice()))))
    await server.start()
    harvard = next(b for b in server.bots if b.user_id == HARVARD)
    try:
        await harvard.on_message(incoming(OLGA, "!status all", mid=5000))
        while server.planner.tasks:
            await next(iter(server.planner.tasks))
        assert site.realm.posts(HARVARD)[-1]["content"].split("\n")[-1].startswith("`audit #")
        assert len(calls) == 1
    finally:
        await server.close()

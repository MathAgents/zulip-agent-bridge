import asyncio
import time
from dataclasses import replace

import pytest
from test_bridge import bridge as bridge
from test_bridge import user_message
from test_store import BAD_CURSORS, edit

from zab.core import types as t
from zab.core.catchup import EXPIRED, Catchup

pytestmark = pytest.mark.integration


async def missed(b, fake, text, *, dm=False, topic="new topic", age=0, sender=20):
    result = await b.client.request(
        "POST",
        "messages",
        type="private" if dm else "stream",
        to=[1, sender] if dm else 1,
        topic=topic,
        content=text,
    )
    message = fake.messages[result["id"]]
    message.update(
        sender_id=sender,
        timestamp=time.time() - age,
        flags=["mentioned"],
        display_recipient=[{"id": 1}, {"id": sender}],
    )
    return message


async def settle(b):
    for actor in b.actors.values():
        await actor.inbox.join()
        await asyncio.sleep(0)
        await actor.inbox.join()


async def restart(b, *, first_start=False):
    if not first_start and b.store.get(f"catchup_cursor:{b.bot.name}") is None:
        # These restart probes model a previously established replay boundary.
        b.store.set(f"catchup_cursor:{b.bot.name}", 0)
    # start() is the production path, including pre-existing topic reconciliation.
    await b.start()
    b.listener.cancel()
    with pytest.raises(asyncio.CancelledError):
        await b.listener
    await b.housekeeping  # topic reconciliation follows the replay (#443)
    await settle(b)


@pytest.mark.parametrize("command", ["!help", "!status"])
async def test_restart_new_topic_and_dm_with_live_overlap(bridge, command):
    b, fake, backend = bridge
    topic = await missed(b, fake, "@**Test Bot** start here")
    dm = await missed(b, fake, command, dm=True)
    await restart(b)
    backend.start_turn.assert_awaited_once()
    assert backend.start_turn.call_args.args[1].text.endswith("start here")
    replies = [m for m in fake.messages.values() if m["type"] == "private" and m["sender_id"] == 1]
    assert len(replies) == 1
    for message in (topic, dm):
        await b.handle({"type": "message", "message": message})
    await settle(b)
    assert backend.start_turn.await_count == 1
    assert [
        m for m in fake.messages.values() if m["type"] == "private" and m["sender_id"] == 1
    ] == replies


async def test_topic_reconciliation_cannot_skip_earlier_dm(bridge):
    b, fake, backend = bridge
    await user_message(b, fake, "@**Test Bot** begin")
    await missed(b, fake, "!help", dm=True)
    await missed(b, fake, "follow up", topic="topic")
    await restart(b)
    assert backend.steer.await_count == 1
    assert (
        len([m for m in fake.messages.values() if m["type"] == "private" and m["sender_id"] == 1])
        == 1
    )


@pytest.mark.parametrize("dm", [False, True])
async def test_old_messages_only_get_one_notice_per_conversation(bridge, dm):
    b, fake, backend = bridge
    fake.members.append({"user_id": 20, "is_bot": False, "full_name": "Owner"})
    await b.refresh_users()
    old = [await missed(b, fake, "@**Test Bot** old", dm=dm, age=7201) for _ in range(2)]
    await missed(b, fake, "@**Test Bot** unauthorized", dm=dm, age=7201, sender=99)
    await restart(b)
    backend.start_turn.assert_not_awaited()
    assert len([m for m in fake.messages.values() if m["content"] == b.note(EXPIRED)]) == 1
    await restart(b)
    for message in old:
        await b.handle({"type": "message", "message": message})
    assert len([m for m in fake.messages.values() if m["content"] == b.note(EXPIRED)]) == 1


async def test_old_followup_is_not_executed_by_topic_reconciliation(bridge):
    b, fake, backend = bridge
    await user_message(b, fake, "@**Test Bot** begin")
    await missed(b, fake, "stale follow up", topic="topic", age=7201)
    await restart(b)
    backend.steer.assert_not_awaited()
    assert any(m["content"] == b.note(EXPIRED) for m in fake.messages.values())


async def test_idle_topic_older_than_seven_days_is_recovered(bridge):
    b, fake, backend = bridge
    await user_message(b, fake, "@**Test Bot** begin")
    actor = b.actors["native"]
    await actor.event(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="done"
        )
    )
    b.store.update("sessions", {"id": actor.row["id"]}, updated_at=time.time() - 8 * 86400)
    await missed(b, fake, "resume this", topic="topic")
    await restart(b)
    assert backend.start_turn.await_count == 2


async def test_paging_keeps_flags_and_does_not_repeat_claimed_message(bridge):
    b, fake, backend = bridge
    # Other senders fill the first page without generating 100 replies.
    for _ in range(101):
        await missed(b, fake, "unrelated", sender=99)
    message = await missed(b, fake, "@**Test Bot** after the page boundary")
    # missed() posts through the bot's own budget: a new process starts with it empty, and
    # housekeeping would otherwise wait a real minute for its reserve (#447 review).
    b.client.budget.sent.clear()
    await restart(b)
    assert backend.start_turn.await_count == 1
    pages = [
        p
        for method, path, p in fake.requests
        if method == "GET" and path == "messages" and "narrow" not in p
    ]
    assert any(p["anchor"] == "100" for p in pages)
    await Catchup(b).replay()
    await b.handle({"type": "message", "message": message})
    assert backend.start_turn.await_count == 1


async def test_login_replay_uses_only_cursor_and_never_persists_code(bridge, caplog):
    b, fake, backend = bridge
    codes = []

    async def login(account, send, receive):
        codes.append(await receive(1))
        return True

    backend.login.side_effect = login
    login_message = await missed(b, fake, "!login", dm=True)
    code = await missed(b, fake, "DECOY-private-code", dm=True)
    await restart(b)
    if b.login.task:
        await b.login.task
    await b.handle({"type": "message", "message": login_message})
    await b.handle({"type": "message", "message": code})
    assert backend.login.await_count == 1
    assert codes == ["DECOY-private-code"]
    dump = "\n".join(b.store.db.iterdump())
    assert "DECOY-private-code" not in dump + caplog.text
    assert b.store.rows("inbound", bot=b.bot.name) == []
    assert b.store.get(f"catchup_cursor:{b.bot.name}") == code["id"]


async def test_restart_after_crash_during_topic_reconciliation_keeps_boundary(bridge):
    b, fake, _ = bridge
    await user_message(b, fake, "@**Test Bot** begin")
    dm = await missed(b, fake, "!help", dm=True)
    await missed(b, fake, "follow up", topic="topic")
    interrupted = Catchup(b)
    await b.reconcile_messages(catchup=interrupted)
    assert max(m["message_id"] for m in b.store.rows("inbound")) > dm["id"]
    # The process exits here before combined-feed replay. A new Catchup must
    # recover the persisted boundary, not the newly advanced inbound maximum.
    await Catchup(b).replay()
    assert any(m["type"] == "private" and m["sender_id"] == 1 for m in fake.messages.values())
    assert b.store.get(interrupted.pending_key) is None


async def test_an_expired_mention_of_another_bot_leaves_the_follow_up_to_all(bridge):
    """An expired mention of another bot decides nothing for the recent follow-up without a
    mention, which goes to all of the VM's bots, this one included (#713; before, the expired
    mention made it the other bot's)."""
    b, fake, backend = bridge
    fake.members += [
        {"user_id": 20, "full_name": "Owner", "is_bot": False},
        {"user_id": 4, "full_name": "Claude", "is_bot": True},
    ]
    await b.refresh_users()
    await user_message(b, fake, "@**Test Bot** begin")
    old = await missed(b, fake, "@**Claude** old request", topic="topic", age=7201)
    old["flags"] = []
    follow = await missed(b, fake, "follow up for both", topic="topic")
    await restart(b)
    assert not b.store.get(f"message_audience:bot:{old['id']}")["addressed"]
    texts = [c.args[2].text for c in backend.steer.await_args_list]
    texts += [c.args[1].text for c in backend.start_turn.await_args_list]
    assert any(text.endswith("follow up for both") for text in texts), follow["id"]


@pytest.mark.parametrize(
    "text,topic,guest",
    [
        ("@**Claude** old request", "other topic", False),
        ("just chatting with a colleague", "chat", True),  # multi-party: a mention is needed
        ("// aside", "chat", False),
    ],
)
async def test_expiry_notice_only_for_this_bots_input(bridge, text, topic, guest):
    b, fake, backend = bridge
    fake.members += [
        {"user_id": 20, "full_name": "Owner", "is_bot": False},
        {"user_id": 4, "full_name": "Claude", "is_bot": True},
        {"user_id": 21, "full_name": "Guest", "is_bot": False},
    ]
    if guest:
        fake.subscribers[1].append(21)
    await b.refresh_users()
    old = await missed(b, fake, text, topic=topic, age=7201)
    old["flags"] = []
    await restart(b)
    assert not any(m["content"] == b.note(EXPIRED) for m in fake.messages.values())
    backend.start_turn.assert_not_awaited()
    assert not b.store.pending_deliveries("bot")


async def test_expired_new_topic_without_a_mention_is_both_bots_input(bridge):
    """A new topic's first message without a mention addresses all of the VM's bots in a
    single-human channel (#687, #713): expired, it gets the notice, as a mention would."""
    b, fake, backend = bridge
    fake.members += [
        {"user_id": 20, "full_name": "Owner", "is_bot": False},
        {"user_id": 4, "full_name": "Claude", "is_bot": True},
    ]
    await b.refresh_users()
    old = await missed(b, fake, "just a question", topic="chat", age=7201)
    old["flags"] = []
    await restart(b)
    assert [m["content"] for m in fake.messages.values()].count(b.note(EXPIRED)) == 1
    backend.start_turn.assert_not_awaited()
    assert not b.store.pending_deliveries("bot")


@pytest.mark.parametrize("dm", [False, True])
async def test_first_start_preserves_events_queued_before_newest_lookup(bridge, dm):
    b, fake, backend = bridge
    b.store.delete(f"catchup_cursor:{b.bot.name}")
    b.store.delete(f"catchup_pending:{b.bot.name}")
    b.store.delete(f"catchup_initial:{b.bot.name}")
    await missed(b, fake, "@**Test Bot** old", age=7201)
    await missed(b, fake, "@**Test Bot** historical recent")
    # Register after history, then deliver a message during first-start setup.
    await b.initialize()
    queued = await missed(b, fake, "!help" if dm else "@**Test Bot** live", dm=dm)
    fake.requests.clear()
    await restart(b, first_start=True)
    assert b.store.get(f"catchup_cursor:{b.bot.name}") is None
    pages = [p for method, path, p in fake.requests if method == "GET" and path == "messages"]
    assert len(pages) == 1 and pages[0]["anchor"] == "newest"
    assert not any(m["content"] == b.note(EXPIRED) for m in fake.messages.values())
    backend.start_turn.assert_not_awaited()
    events = await b.client.events(b.registration["queue_id"], b.registration["last_event_id"])
    assert [e["message"]["id"] for e in events if e["type"] == "message"] == [queued["id"]]
    for event in events:
        # missed() rewrites the fake bot POST into human input after event enqueue.
        if event["type"] == "message":
            event["message"] = fake.messages[event["message"]["id"]]
            event["flags"] = event["message"]["flags"]
        await b.handle(event)
    await settle(b)
    if dm:
        assert any(m["type"] == "private" and m["sender_id"] == 1 for m in fake.messages.values())
    else:
        backend.start_turn.assert_awaited_once()


@pytest.mark.parametrize("dm", [False, True])
@pytest.mark.parametrize("history", [False, True])
@pytest.mark.parametrize("quiet_restart", [False, True])
async def test_first_run_boundary_survives_without_handling_messages(
    bridge, dm, history, quiet_restart
):
    b, fake, backend = bridge
    b.store.delete(f"catchup_cursor:{b.bot.name}")
    b.store.delete(f"catchup_pending:{b.bot.name}")
    b.store.delete(f"catchup_initial:{b.bot.name}")
    if history:
        await missed(b, fake, "@**Test Bot** historical")
    first = Catchup(b)
    assert first.first_start
    await first.initialize()
    await first.replay()
    assert b.store.get(first.key) is None
    assert b.store.get(first.initial_key) == first.anchor
    assert b.store.get(first.pending_key) is None
    assert not b.store.rows("inbound")
    if quiet_restart:
        # A second boot with nothing to replay must not forget the first boot.
        quiet = Catchup(b)
        assert not quiet.first_start
        await quiet.initialize()
        await quiet.replay()
    message = await missed(b, fake, "!help" if dm else "@**Test Bot** wake up", dm=dm)
    wake = Catchup(b)
    assert not wake.first_start
    await wake.initialize()
    await wake.replay()
    await settle(b)
    assert b.store.get(wake.key) >= message["id"]
    assert b.store.get(wake.pending_key) is None
    if dm:
        replies = [
            m for m in fake.messages.values() if m["type"] == "private" and m["sender_id"] == 1
        ]
        assert len(replies) == 1
    else:
        backend.start_turn.assert_awaited_once()
        assert backend.start_turn.call_args.args[1].text.endswith("wake up")


async def test_completed_live_login_is_not_replayed_after_newer_handled_input(bridge, caplog):
    b, fake, backend = bridge
    for key in ("catchup_cursor", "catchup_pending", "catchup_initial"):
        b.store.delete(f"{key}:{b.bot.name}")
    await missed(b, fake, "@**Test Bot** historical")
    first = Catchup(b)
    await first.initialize()
    codes = []

    async def login(account, send, receive):
        codes.append(await receive(1))
        return True

    backend.login.side_effect = login
    for text in ("!login", "DECOY-live-login-code"):
        message = await missed(b, fake, text, dm=True)
        await b.handle({"type": "message", "message": message})
    if b.login.task:
        await b.login.task
    assert codes == ["DECOY-live-login-code"]
    await user_message(b, fake, "@**Test Bot** later topic input")
    restarted = Catchup(b)
    await restarted.initialize()
    await restarted.replay()
    if b.login.task:
        await b.login.task
    backend.login.assert_awaited_once()
    assert codes == ["DECOY-live-login-code"]
    assert "DECOY-live-login-code" not in "\n".join(b.store.db.iterdump()) + caplog.text


async def test_turn_finished_before_the_backend_pump_runs_is_settled_once(bridge):
    """End-to-end scenario 2 (Oct 14): the startup catch-up starts a Codex turn, which ends
    before the runtime's pump runs. The pump first handles the backend's `BackendStatus(up)`:
    the reopened session's summary completes the turn (§7.8.1). Then the turn's own queued
    events arrive. Its late `TurnStarted` posted "⏳ Working · via terminal" and failed with
    IntegrityError: one turn shown as two."""
    from dataclasses import replace

    b, fake, backend = bridge
    await missed(b, fake, "@**Test Bot** CATCHUP")
    await restart(b)
    actor = b.actors["native"]
    assert actor.turn and actor.turn["native_turn_id"] == "turn1"
    summary = t.TurnSummary(turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="TOKEN")
    actor.put(replace(backend.create_session.return_value, last_turn=summary))
    actor.put(t.TurnStarted(session_id="native", turn_id="turn1", model="gpt-x", effort="high"))
    actor.put(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="TOKEN"
        )
    )
    await settle(b)
    contents = [m["content"] for m in fake.messages.values() if m["sender_id"] == 1]
    assert contents.count("TOKEN") == 1
    assert not [c for c in contents if "via terminal" in c or c.startswith("⚠️")]
    assert len(b.store.rows("turns", session_id=actor.row["id"])) == 1
    assert actor.turn is None and actor.row["state"] == "idle"


async def test_a_damaged_pending_row_stops_neither_the_start_nor_a_delivery(
    bridge, caplog, monkeypatch
):
    """#1427: with a `pending_delivery` row damaged by hand, the bot starts, delivers the pending
    message beside it and the one sent while it was down, and an accepted input's messages leave
    `held`, though `accept_input` prunes the audience then. The damaged row stays as it was; its
    line names no value."""
    b, fake, backend = bridge
    await user_message(b, fake, "@**Test Bot** begin")
    row = b.actors["native"].row
    await b.actors["native"].event(
        t.TurnCompleted(
            session_id="native", turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="done"
        )
    )
    damaged = (await missed(b, fake, "in the damaged row", topic="topic"))["id"]
    pending = (await missed(b, fake, "in the row beside it", topic="topic"))["id"]
    for mid in (damaged, pending):  # both were claimed: the catch-up reads neither again
        b.store.claim(b.bot.name, mid, row["id"])
    key = f"pending_delivery:{b.bot.name}:"
    edit(b.store, f"{key}{damaged}", '{"text": "private')
    b.store.set(
        f"{key}{pending}",
        dict(message_id=pending, sender_id=20, sender="Owner", text="in the row beside it",
             session_id=row["id"], message=None),
    )  # fmt: skip
    await missed(b, fake, "sent while down", topic="topic")
    for actor in b.actors.values():
        await actor.close()
    b.actors.clear()  # a new process
    await restart(b)
    actor = b.actors["native"]
    assert len(b.store.held(row["id"])) == 2
    accept, accepted = actor.accept_input, []

    def pruning(message_ids):
        actor.peer_boundary = damaged  # as peer context sets it, with a second bot in the topic
        accept(message_ids)
        accepted.extend(message_ids)

    monkeypatch.setattr(actor, "accept_input", pruning)
    actor.put(backend.create_session.return_value)  # the reopen opened the session
    await settle(b)
    said = backend.start_turn.await_args.args[1].text
    assert "in the row beside it" in said and "sent while down" in said
    assert "in the damaged row" not in said  # what the edit loses
    assert len(accepted) == 2 and not b.store.held(row["id"])
    assert b.store.cursor(f"peer_cursor:{row['id']}") == damaged
    assert b.store.has(f"{key}{damaged}")
    assert [r.getMessage() for r in caplog.records if r.name == "zab.store"] == [
        "Stored pending_delivery unreadable (JSONDecodeError): read as absent"
    ]
    assert "private" not in caplog.text


async def test_a_cursor_that_is_no_message_id_drops_no_message(bridge, caplog):
    """#1427: under each damaged `catchup_cursor` the running bridge still takes each message,
    where an `Infinity` made it drop every one, unlogged."""
    b, fake, backend = bridge
    await user_message(b, fake, "@**Test Bot** begin")
    for value, kind in BAD_CURSORS:
        edit(b.store, f"catchup_cursor:{b.bot.name}", value)
        b.store._refused.clear()  # as in a new process
        caplog.clear()
        steered = backend.steer.await_count
        await user_message(b, fake, "live")
        await user_message(b, fake, "live again")
        assert backend.steer.await_count == steered + 2, value
        assert [r.getMessage() for r in caplog.records if r.name == "zab.store"] == [
            f"Stored catchup_cursor unreadable ({kind}): read as absent"
        ]


@pytest.mark.parametrize("claimed", [False, True])
@pytest.mark.parametrize("value", ["Infinity", '"x"', "not json"])
async def test_a_start_with_every_catch_up_row_damaged_answers_what_was_missed(
    bridge, value, claimed
):
    """#1427: no catch-up row that doesn't read stops the start, or makes it a first start, which
    would skip the messages sent while the bridge was down; the replay writes them anew."""
    b, fake, backend = bridge
    if claimed:
        await user_message(b, fake, "@**Test Bot** begin")
    for name in ("cursor", "pending", "initial"):
        edit(b.store, f"catchup_{name}:{b.bot.name}", value)
    edit(b.store, f"catchup_reconcile:{b.bot.name}", f'{{"before": {value}, "anchors": {{}}}}')
    message = await missed(b, fake, "@**Test Bot** missed", topic="another topic")
    assert not Catchup(b).first_start
    for name in ("pending", "reconcile"):  # the probe above wrote these
        edit(b.store, f"catchup_{name}:{b.bot.name}", value)
    await restart(b)
    assert backend.create_session.await_count == 1 + claimed
    assert b.store.rows("inbound", bot=b.bot.name, message_id=message["id"])
    assert b.store.cursor(f"catchup_cursor:{b.bot.name}") >= message["id"]


async def test_a_session_whose_rows_have_another_shape_reopens_and_answers(bridge, caplog):
    """#1628, item 6: JSON of another shape under a session's keys failed the start (such a
    `completion`) or each of its turns (such a `client_ids`). The session reopens, its cut turn's
    answer is delivered, from the backend's summary, and the next message starts a turn."""
    b, fake, backend = bridge
    await user_message(b, fake, "@**Test Bot** begin")
    row, turn = b.actors["native"].row, b.actors["native"].turn["id"]
    damaged = {
        f"completion:{turn}": '{"status": "completed", "private": 1}',
        f"turn_settings:{turn}": '["private"]',
        f"client_ids:{row['id']}": '{"private": 1}',
        f"job_notes:{row['id']}": "5",
        f"job_report_ids:{row['id']}": "5",
        f"job_reports:{row['id']}": '"private"',
        f"waiting:{row['id']}": '"private"',
    }
    for actor in b.actors.values():
        await actor.close()
    b.actors.clear()  # a new process
    for key, value in damaged.items():
        edit(b.store, key, value)
    await restart(b)
    summary = t.TurnSummary(
        turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="the cut answer"
    )
    b.actors["native"].put(replace(backend.create_session.return_value, last_turn=summary))
    await settle(b)
    assert [m["content"] for m in fake.messages.values()].count("the cut answer") == 1
    assert b.store.rows("turns", id=turn)[0]["state"] == "completed"
    await user_message(b, fake, "and then")
    assert backend.start_turn.await_count == 2
    assert backend.start_turn.await_args.args[1].text.endswith("and then")
    assert not b.store.held(row["id"]) and b.actors["native"].row["state"] == "running"
    lines = [r.getMessage() for r in caplog.records if r.name == "zab.store"]
    assert sorted(lines) == sorted(
        f"Stored {key.partition(':')[0]} unreadable (ValueError): read as absent" for key in damaged
    )
    assert "private" not in caplog.text

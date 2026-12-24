"""Settle detached turn records without posting or starting work (SPEC §7.8.1)."""

from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING

from zab.core import types as t
from zab.core.processes import is_bridge_child, reap_claude_turn
from zab.core.recovery import session_spec
from zab.core.session import forget_settled, reopen_failure

if TYPE_CHECKING:
    from zab.core.bridge import BotBridge

#: The states of a turn that hasn't settled: any other is a `TurnStatus`, or `superseded`.
UNSETTLED = ("running", "delivery_pending")


def completed(bridge: BotBridge, event: t.TurnCompleted) -> None:
    """Detached bindings without an actor still observe a live completion."""
    actor = bridge.actors.get(event.session_id)
    for row in bridge.store.rows(
        "sessions",
        bot=bridge.bot.name,
        backend=bridge.bot.backend,
        native_id=event.session_id,
        state="detached",
    ):
        if actor and actor.row["id"] == row["id"]:
            continue  # actor completion also releases its slot and clears pending state
        bridge.store.update(
            "turns",
            {"session_id": row["id"], "native_turn_id": event.turn_id, "state": "running"},
            state=event.status.value,
            ended_at=time.time(),
        )


def forget_undelivered(bridge: BotBridge) -> None:
    """At a start (`BotBridge.prepare_actors`): a turn of a detached session whose answer was
    never delivered keeps its state, as before; what it kept for a retry is deleted
    (`forget_settled`), `completion:{turn}` with it, whose error an earlier release kept whole
    (#1439, #1382). Such a turn is `delivery_pending`, or `running` with its `completion:` row,
    as a bridge stopped while it delivered the answer leaves it, whose state `recover` then
    settles (#1439 item 8). Nothing would read them: an actor is what reads `completion:`, and
    a detached session gets none (`prepare_actors`, `verify_card`); `retry_deliveries` skips it;
    and a re-attach makes a new session row (`attach`), with a status message of its own. The
    undelivered answer is deleted, not delivered, as it was never delivered before either. So
    is its status message's final edit held back for its gap, which the start would otherwise
    resume in the detached topic, and the message's edit counts are forgotten, as a settle
    forgets them: nothing edits it again (item 11). A settled turn of such a session is taken
    too where it still has its `completion:` row, which an earlier release left when `recover`
    settled the turn (item 18), or a held final edit (item 17). A session that this process
    still holds an actor for, detached since, is left to it. A turn's rows go in one
    transaction: one cut after its `completion:` row went would leave a `running` turn's other
    rows for good, as the next start, finding no row, would no longer take it (Codex round 1 on
    #1493). Only the store's own calls run in it, which raise what fails: `EditBounds` logs a
    store's error and goes on, which after SQLite's own rollback of the transaction would let
    the rest commit alone (Codex round 2). `forget_edit_counts` deletes the held edit with the
    counts; this process's copy of the held edit is dropped once they are gone.

    A settled turn of any session loses its `completion_warning:` mark, which releases before
    #1439 never deleted (item 16). The mark alone: `complete()` deletes the rest as the turn
    settles, and one whose real answer comes after a stop's own note is `delivery_pending` then,
    not settled (#1442)."""
    store, bounds = bridge.store, bridge.client.edit_bounds
    finals = {message_id for message_id, _ in store.held_finals(bridge.bot.name)}
    for row in store.rows("sessions", bot=bridge.bot.name):
        actor = bridge.actors.get(row["native_id"])
        held = actor is not None and actor.row["id"] == row["id"]
        if row["state"] == "detached" and not held:  # its late answer goes nowhere (#1442)
            store.delete(f"unconfirmed_turn:{row['id']}")
        for turn_id, state, status in store.turn_states(row["id"]):
            settled = state not in UNSETTLED
            if (
                row["state"] == "detached"
                and not held
                and (
                    state == "delivery_pending"
                    or store.has(f"completion:{turn_id}")
                    or (settled and status in finals)
                )
            ):
                with store.transaction():
                    forget_settled(store, turn_id)
                    if status is not None:
                        store.forget_edit_counts(bridge.bot.name, (status,))
                if status is not None:
                    bounds.release_final(status)
            elif settled and store.has(mark := f"completion_warning:{turn_id}"):
                store.delete(mark)


async def recover(bridge: BotBridge) -> None:
    groups: dict[str, list[dict]] = {}
    for row in bridge.store.rows("sessions", bot=bridge.bot.name, state="detached"):
        if bridge.store.rows("turns", session_id=row["id"], state="running"):
            groups.setdefault(row["native_id"], []).append(row)
    for native_id, rows in groups.items():
        successors = bridge.store.rows("sessions", backend=bridge.bot.backend, native_id=native_id)
        for row in rows:
            for turn in bridge.store.rows("turns", session_id=row["id"], state="running"):
                if any(
                    successor["state"] != "detached"
                    and bridge.store.rows(
                        "turns", session_id=successor["id"], native_turn_id=turn["native_turn_id"]
                    )
                    for successor in successors
                ):
                    # The replacement owns this turn; no backend query is needed to retire
                    # the old binding, even if the new bot has a different git identity.
                    bridge.store.update(
                        "turns",
                        {"id": turn["id"], "state": "running"},
                        state="superseded",
                        ended_at=time.time(),
                    )
        rows = [r for r in rows if bridge.store.rows("turns", session_id=r["id"], state="running")]
        if not rows:
            continue
        actor = bridge.actors.get(native_id)
        owner = next(
            (
                peer.actors[native_id]
                for peer in bridge.peers
                if peer.bot.backend == bridge.bot.backend and native_id in peer.actors
            ),
            actor,
        )
        latest = max(rows, key=lambda row: row["updated_at"])
        try:
            spec = (
                session_spec(owner)
                if owner
                else t.SessionSpec(
                    cwd=latest["workspace"],
                    name=latest["topic"],
                    settings=t.SessionSettings(**json.loads(latest["settings_json"])),
                    git_identity=getattr(bridge, "git_identity", None),
                    bot=bridge.bot.name,
                    session=latest["id"],
                )
            )
            info = await bridge.backend.open_session(native_id, spec)
            if actor is not bridge.actors.get(native_id):
                actor = None  # an attach may have drained and closed it during the query
            if actor and actor.row["state"] == "detached":
                actor.put(info)
                await actor.inbox.join()
            for row in rows:
                if actor and actor.row["id"] == row["id"]:
                    continue
                for turn in bridge.store.rows("turns", session_id=row["id"], state="running"):
                    tid = turn["native_turn_id"]
                    if tid == info.active_turn_id:
                        continue
                    if bridge.config.backends[bridge.bot.backend].kind == "claude" and turn["pgid"]:
                        if is_bridge_child(turn["pgid"]):
                            continue
                        launch, separator, _ = tid.partition(":")
                        await reap_claude_turn(
                            turn["pgid"],
                            launch if separator else native_id,
                            bridge.config.backends[bridge.bot.backend].binary,
                        )
                    status = (
                        info.last_turn.status
                        if info.last_turn and info.last_turn.turn_id == tid
                        else t.TurnStatus.INTERRUPTED
                    )
                    bridge.store.update(
                        "turns",
                        {"id": turn["id"], "state": "running"},
                        state=status.value,
                        ended_at=time.time(),
                    )
        except Exception as exc:
            # Unknown backend state must continue blocking idle stop; try on next reconnect.
            logging.getLogger("zab.recovery").warning(
                "Detached turn recovery failed (%s)",
                reopen_failure(exc),
                extra={"bot": bridge.bot.name, "session": latest["id"]},
            )

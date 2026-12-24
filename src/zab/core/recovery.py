"""Reconcile persisted turns with backend summaries (SPEC §7.8.1)."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import TYPE_CHECKING

from zab.core import types as t

if TYPE_CHECKING:
    from zab.core.session import SessionActor


def session_spec(actor: SessionActor) -> t.SessionSpec:
    from zab.core.creation import context_prompt

    settings = t.SessionSettings(**json.loads(actor.row["settings_json"]))
    if actor.backend.kind == "codex":
        turn = actor.turn or actor.unconfirmed_turn  # which may still run (#1442)
        if turn and json.loads(turn["trigger_msg_ids"]):
            settings.extra["owned_turn_ids"] = [turn["native_turn_id"]]
        settings.extra["client_ids"] = actor.store.get(f"client_ids:{actor.row['id']}", [])
    else:
        # Remove keys persisted by versions that added Codex metadata to Claude cards.
        if {"owned_turn_ids", "client_ids"} & settings.extra.keys():
            settings.extra.pop("owned_turn_ids", None)
            settings.extra.pop("client_ids", None)
            actor.state(settings_json=json.dumps(asdict(settings)))
    return t.SessionSpec(
        cwd=actor.row["workspace"],
        name=actor.row["topic"].removeprefix("✔ "),
        settings=settings,
        git_identity=getattr(actor, "git_identity", None),
        bot=actor.row["bot"],  # ZAB_BOT, for `zab history` (issue #248)
        session=actor.row["id"],  # ZAB_SESSION, for `zab job` (issue #655)
        context_prompt=context_prompt(getattr(actor, "multi_party_enabled", False)),
    )


async def recover(actor: SessionActor, info: t.SessionInfo) -> None:
    """Apply the backend's snapshot (`_reconcile`), then start the `!fork`s that waited for this
    session to reopen (§7.11, #202), on every path out of it that leaves the session ready. That
    includes its early returns, on a reopen inside the process: an answer still undelivered (as
    when a card comes back to a private channel), and a Claude turn still running as this
    bridge's child though the snapshot no longer reports it. Their forks waited for the next
    `BackendStatus(up)` before (#591). Each then runs as a new `!fork` would. Not after a
    failure, which raises (`!status` reopens the session, and starts them), nor for a detached
    session."""
    await _reconcile(actor, info)
    # A turn that runs beside an answer Zulip refused is taken up once that one is out
    actor.look_again = bool(actor.completion and info.active_turn_id)
    # A notice that nothing waits under any more: a 🛑's `!stop` posted it, which a restart
    # doesn't keep, so no held command will strike it out (#1646).
    if actor.ready and not actor.deferred:
        await actor.finish_waiting()
    if getattr(actor, "reopened", None) and actor.ready and actor.row["state"] != "detached":
        actor.reopened()  # BotBridge.pending_forks_soon: a background run, never awaited here


async def _settle(
    actor: SessionActor, tid: str, info: t.SessionInfo, *, queued: bool = True
) -> bool:
    """Whether turn `tid` has ended, by its own `TurnCompleted` in the inbox, which is left to
    settle it (not without `queued`), or by the snapshot, whose answer is delivered here."""
    last = info.last_turn if info.last_turn and info.last_turn.turn_id == tid else None
    if queued and actor.ending(tid):
        # The turn's own `TurnCompleted` waits in the inbox, with its `TurnStarted` and items
        # ahead of it, behind the reopen that took this snapshot: a turn that ended while
        # the reopen waited for its backend call, such as one begun by catch-up that failed
        # at once (#1079). Its events settle it, with the settings and actions that the
        # summary lacks, and that "a late event of a settled turn" would drop (§7.8.1). The
        # summary's final text goes to that completion (`SessionActor.event`): after a Codex
        # reconnect the event's may be an interim message's, or none (Codex on #1208).
        if last and last.final_text:
            actor.summary_texts[tid] = last.final_text
    elif last:
        await actor.complete(
            t.TurnCompleted(
                session_id=info.native_id,
                turn_id=tid,
                status=last.status,
                final_text=last.final_text,
                error=last.error,
                usage=last.usage,  # counted here, or by the turn's own event: once (#1108)
            ),
            drain=False,
        )
    else:
        return False
    return True


async def _reconcile(actor: SessionActor, info: t.SessionInfo) -> None:
    actor.state(settings_json=json.dumps(asdict(info.settings)))
    actor.ready = True
    actor.resume = info.resume_hint
    if actor.completion:
        # a stop's own note leaves its turn unconfirmed, to be settled below (#1442)
        await actor.retry_completion(drain=False)
        if actor.completion:
            return
    if actor.turn:
        tid = actor.turn["native_turn_id"]
        if await _settle(actor, tid, info):
            pass
        elif info.active_turn_id == tid:
            actor.state(state="running")
            await actor.reserve_slot()
            await actor.status()
        else:
            claude = actor.backend.kind == "claude"
            if claude and actor.turn.get("pgid"):
                from zab.core.processes import is_bridge_child, reap_claude_turn

                if is_bridge_child(actor.turn["pgid"]):
                    actor.state(state="running")
                    await actor.reserve_slot()
                    await actor.status()
                    await actor.card()
                    return

                launch_id, separator, _ = tid.partition(":")
                await reap_claude_turn(
                    actor.turn["pgid"],
                    launch_id if separator else info.native_id,
                    actor.backend.config.binary,
                )
            if claude:
                actor.store.set(
                    f"restart_notice:{actor.turn['id']}",
                    "⏹ interrupted by bridge restart; send a message to continue",
                )
            await actor.complete(
                t.TurnCompleted(
                    session_id=info.native_id,
                    turn_id=tid,
                    status=t.TurnStatus.INTERRUPTED,
                    final_text="⏹ interrupted by bridge restart; send a message to continue"
                    if claude
                    else actor.note("The stored turn is no longer active."),  # #677
                ),
                drain=False,
            )
    if actor.row["state"] == "detached":
        # Settle only the turn this binding owned; do not adopt a later terminal turn.
        if not actor.turn:
            actor.release()
        return
    late = actor.unconfirmed_turn
    if late and not actor.turn:
        # A turn whose stop was never confirmed (§7.7) is still owed its answer: from the
        # snapshot, or by its completion in the inbox, until which it stays unconfirmed (#1442).
        # With a turn running, from the snapshot alone: once another is taken up below, a
        # completion of this one would be dropped
        if await _settle(actor, late["native_turn_id"], info, queued=not info.active_turn_id):
            if actor.unconfirmed_turn or actor.turn:  # to come, or refused by Zulip: it waits
                return
    if info.active_turn_id and not actor.turn:
        previous = actor.store.rows(
            "turns", session_id=actor.row["id"], native_turn_id=info.active_turn_id
        )
        if previous:
            await actor.take_up(previous[0])  # a stop timeout is no proof that it stopped
            await actor.status()
        else:
            await actor.event(t.TurnStarted(session_id=info.native_id, turn_id=info.active_turn_id))
            await actor.reserve_slot()
    elif not actor.turn:
        if not actor.waiter:
            # A waiter's slot belongs to the "begin" it queued, which uses or releases it.
            actor.release()
        actor.unconfirmed_turn = None
        if late:
            actor.store.delete(f"unconfirmed_turn:{actor.row['id']}")
        actor.state(state="idle")
        actor.schedule()
    await actor.card()

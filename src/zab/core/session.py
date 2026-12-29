"""Serialized per-session turn lifecycle (SPEC §7)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import shlex
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from zab.backends.codex_rpc import RpcError
from zab.core import admission, jobreport
from zab.core import presentation as view
from zab.core import types as t
from zab.core.attachments import load_attachments
from zab.core.commands import (
    DETACH,
    NO_TURN,
    NO_TURN_NOR_SUBAGENT,
    STOPPED_AGAIN,
    SUBAGENTS_UNCHECKED,
    TURN_ELSEWHERE,
    UNKNOWN,
    has_verb,
    is_new,
    login_required,
    new_with_session,
    run_command,
    status_login_hint,
    stopped_subagents,
)
from zab.core.fork import pending_forks
from zab.core.jobcontrol import (
    ALL,
    NAME_RE,
    NO_JOBS,
    STATUS_WINDOW_S,
    JobControl,
    RunningJob,
    keeps_running,
    none_running,
    status_lines,
    stop_target,
    stopped,
)
from zab.core.peer_context import consume_fork_answers, fork_context, lost_context, peer_context
from zab.core.reason import verified_only
from zab.core.settings import display_setting, effective_settings, reset_fields, with_resets
from zab.core.store import Store, is_message_id
from zab.core.watchdog import end_task
from zab.render.diff import linked_files
from zab.render.markdown import split_message
from zab.render.redact import redact_secrets
from zab.zulip.client import EditRefused, ZulipError, whole
from zab.zulip.poster import ACK, FINAL, Poster

#: A `!stop NAME` or `!stop jobs` message that a bot of the VM acted on (#655): the bots
#: share the store, and the one answering for the topic reads it before it says none ran.
JOB_STOP = "job_stop:"
#: How many of a session's jobs `!stop jobs` stops at once (the machine runs 4 by default)
STOPS_AT_ONCE = 4
#: The `TokenUsage` fields that zab before #1099 restores from `completion:{turn}` with no filter,
#: so a rollback can still start with a completion waiting; the others go in
#: `completion_usage:{turn}` (review of #1101).
STORED_USAGE = ("input_tokens", "output_tokens", "total_tokens", "context_window", "cost_usd")
#: How much of an error's message a failed turn posts, and so the store keeps (`kept_error`)
ERROR_SHOWN = 1000


def kept_error(error: t.ErrorInfo | None) -> t.ErrorInfo | None:
    """What the core keeps of a completion's error, in the actor's copy and in
    `completion:{turn}`, which `complete()` writes before its first post of every completion but
    the stop's own note, an answer that Zulip takes at once included, and which holds the error
    only until the turn settles (#1382; DECISIONS, 2026-12-09; SPEC §1.2, §6.3, §12); the backends'
    own last completed turn, which recovery reads (§7.8.1), is theirs, in memory. Of a sign-in
    failure, its kind alone: the participant is told to send `!login` whatever the error said,
    and its text can hold what a sign-in gives, an account's e-mail or a login URL's code,
    which redaction leaves. Of any other error, its message as a failed turn posts it: NULs
    dropped, redacted, cut (`publish_completion`), and redacted again, since the cut can end a
    line where a key then stands alone (a zuliprc line's rule matches whole lines; Codex round
    1 on #1382), so that the store's files hold no more of it than the topic shows. Never
    `raw`, which no backend sets and the core never reads. Never raises: it runs before
    `complete()`'s cleanup, so a message that isn't a string (a daemon's `null`) becomes
    `view.NO_MESSAGE`."""
    if error is None:
        return None
    if error.kind == t.ErrorKind.AUTH:
        return t.ErrorInfo(kind=error.kind, message="")
    text = error.message if isinstance(error.message, str) else view.NO_MESSAGE
    message = redact_secrets(redact_secrets(text.replace("\x00", ""))[:ERROR_SHOWN])
    return t.ErrorInfo(kind=error.kind, message=message, retry_after_s=error.retry_after_s)


def reopen_failure(exc: Exception) -> str:
    """What the log says of a failed reopen, a session's or a detached turn's
    (`detached.recover`), or a failed status refresh (#1646): the class, and
    of an error Codex's app-server answered, the request's method, the error's code and its
    message, as a failed turn's is kept (`kept_error`), on one line and redacted again, since
    joining lines can make a key's context (§11.6, §14). Only for these: another request's
    error, such as a turn's start, may quote what a person wrote."""
    if not isinstance(exc, RpcError):
        return type(exc).__name__
    # the message as sent, not `str(exc)`: `kept_error` shows none that isn't a string
    kept = kept_error(t.ErrorInfo(kind=t.ErrorKind.OTHER, message=exc.args[0]))
    text = "".join(c if c.isprintable() else " " for c in kept.message) if kept else ""
    message = redact_secrets(" ".join(text.split()))
    code = exc.code if isinstance(exc.code, int) else "none"
    return f"{type(exc).__name__} method={exc.method} code={code}: {message}"


#: What a turn keeps as `<key>:{turn}` in `kv` for a retry until it settles (SPEC §6.3; the
#: three after `login_line` since #1385). `completion_warning`, since #1439: that the "Answer
#: delivery is pending" note went out, so that a retry doesn't post it again. Never
#: `turn_sender`: a re-attach moves it to the turn's new row (`attach`), and `complete()`
#: handles it itself.
SETTLED_KEYS = (
    "completion",
    "completion_usage",
    "restart_notice",
    "diff_overlap",
    "login_line",
    "answer_parts",
    "diff_message",
    "turn_ping",
    "completion_warning",
)


def forget_settled(store: Store, turn_id: int) -> None:
    """A turn's rows kept for a retry, `SETTLED_KEYS`, deleted: by `complete()` as the turn
    settles, and at a start for a detached session's turn, one never delivered or one settled
    that still has such rows (`detached.forget_undelivered`), whose state stays.
    `completion:{turn}` is deleted too, where releases before #1439 set it to `null`, a row per
    turn that stayed for good, and so is `completion_warning:{turn}`, which they never deleted."""
    for key in SETTLED_KEYS:
        store.delete(f"{key}:{turn_id}")


# The notice under messages held before a turn can start (§7.3).
WAITING = "⏳ Waiting for a free slot or backend."
#: Its last edit when only commands waited under it, and they have run (`finish_waiting`, #1089):
#: what it showed, struck out
WAITED = f"~~{WAITING}~~"
#: ... while the admission gate is closed (§7.4.1, #996): an update of zab on this VM
GATED = "⏳ Waiting: zab is being updated on this VM. This runs once it's back, in a minute or so."
#: What to do about a session in `error` (`SessionActor.way_out`), and where its settings in the
#: store don't read, so that each reopen fails, `!status`'s too (#1628)
RETRY = "use !status to retry"
DAMAGED = (
    "its stored settings can't be read, so !status fails each time: !detach, then a mention, "
    "starts a new session here"
)
#: Marked as the bridge's (`SessionActor.note`, #677).
NEEDS_RECOVERY = f"This session needs recovery; {RETRY}."
#: ... and with commands held behind messages whose turn can't start (`SessionActor.frees`, #1646)
START_FAILS = (
    " If a turn still can't start, !queue clear drops every message held here, and the held "
    "commands then run."
)
#: A turn has ended, and Zulip refused its answer or its summary (§7.8.2)
ANSWER_WAITS = f"Answer delivery is pending; {RETRY}."
#: Under a status message's last edit before its summary (`ZulipClient.edit`, #754).
PAUSED = (
    "\n\n⏸ *Updates to this message are paused (its edit limit). `!status` shows the turn's "
    "progress; the summary comes here when the turn ends.*"
)
#: A running turn's periodic refresh (SPEC §4.9, #754): from `FIRST_REFRESH` after it starts,
#: one edit gap (`zab.zulip.client.GAP`), it looks every `LOOK` seconds, and the first look that
#: finds its actions, plan or notes changed edits it once, the early view: most turns end within
#: `edit_interval`, and one early view of what the agent does costs one edit. After it, a
#: refresh at most every `edit_interval`, at the first look that finds a change.
FIRST_REFRESH, LOOK = 60.0, 30.0


@dataclass
class Delivery:
    """`quiet`: a command that reached this bot without naming it, as it reached the VM's other
    bots (SPEC §4.5 rule 6.2, `Route.quiet`): it says nothing where it doesn't act (§4.6).
    `first`: of those with a session in the topic, this bot comes first by full name, and so
    answers for them where none acts (`BotBridge.first_here`, #847); true unless `quiet`.
    `report`: a background job's report prompt, on the job's owner's behalf (`zab.core.
    jobreport`): no person's message, so it neither lifts the cap on report turns nor carries
    the notes that wait (SPEC §7.14)."""

    message_id: int
    sender_id: int
    sender: str
    text: str
    quiet: bool = False
    first: bool = True
    report: bool = False


@dataclass(frozen=True)
class StopTimeout:
    turn_id: str


@dataclass(frozen=True)
class Waited:
    """A command that waited for its session to open (`SessionActor.defer`), now run."""

    command: tuple


@dataclass(frozen=True)
class Early:
    """A command that came before its session was open (`SessionActor.put`), such as one queued
    behind the reopen: the session may be open once it is taken (#1646)."""

    command: tuple


def needs_session(command: str) -> bool:
    """Whether a command calls the backend for its session, which must be open in this process
    for it (#1089): `!model` and `!effort` (`update_settings`: Claude raised `KeyError` for a
    session it hadn't opened, and Codex took a value before its thread's reopen), and `!stop`
    (whether a turn runs is known only after the reopen, and Codex interrupts only a turn it
    tracks)."""
    return command == "!stop" or command.split(maxsplit=1)[:1] in (["!model"], ["!effort"])


@dataclass(eq=False)
class Reopen:
    """Reopen the session from inside its actor: the backend snapshot and recovery are one
    step of the serialized loop, so no turn can start between them (SPEC §7.8.1). The pump
    shares one request per reconnect among the actors of every bot of the backend. Their
    backend calls take turns, as in the pump's own loop before, and the first
    `BackendUnavailable` stops the reopening: the rest are marked backend-down as well.
    Any other failure, such as `SessionRefused`, puts only its own session in `error`.

    The sessions with something to do come first, then the others, each kind in the order it came
    (`turn`, #1788). In one queue, a message caught up at a start waited for the reopen of every
    other open session of its agent: its own came last, after the message's own ⏳."""

    stopped: bool = False
    info: t.SessionInfo | None = None  # the last snapshot taken; `!attach` reads its own
    taken: bool = False
    first: deque[asyncio.Future[None]] = field(default_factory=deque)
    rest: deque[asyncio.Future[None]] = field(default_factory=deque)  # with nothing to do

    @contextlib.asynccontextmanager
    async def turn(self, actor: SessionActor) -> AsyncIterator[None]:
        """The actor's turn in the round, one at a time. Whoever has it gives it to the next
        itself (`pass_on`), so that no other can come between: one with something to do, now or
        once something comes for it (`SessionActor.hurry`), waits for one of `rest` at most, the
        one whose turn it is."""
        if self.taken:
            place = asyncio.get_running_loop().create_future()
            if actor.has_something():
                self.first.append(place)
            else:
                self.rest.append(place)
                actor.aside = (self, place)
            try:
                await place
            except asyncio.CancelledError:  # the actor closes
                if not place.cancelled():  # its turn had just come
                    self.pass_on()
                raise
            finally:
                actor.aside = None
        self.taken = True
        try:
            yield
        finally:
            self.pass_on()

    def pass_on(self) -> None:
        """The turn to the next that waits, or free."""
        for queue in (self.first, self.rest):
            while queue:
                place = queue.popleft()
                if not place.done():  # else its actor has closed
                    place.set_result(None)
                    return
        self.taken = False


class ReadOnlySession(Exception):
    """A card moved to a channel where the bridge must not post."""


@contextlib.asynccontextmanager
async def _open() -> AsyncIterator[bool]:
    """An actor without an admission gate admits every turn."""
    yield True


class SessionActor:
    def __init__(
        self,
        row: dict[str, Any],
        store: Store,
        backend: t.Backend,
        poster: Poster,
        renderer: t.Renderer,
        manager: t.WorkspaceManager,
        context: t.RenderContext,
        slots: asyncio.Semaphore,
        *,
        machine: str,
        resume: str,
        edit_interval: float = 300,
        refserve_url: str = "",
        refserve_owner: str = "MathAgents",
        mention_after: float = 120,
        allowed_senders: frozenset[int] = frozenset(),
        multi_party_enabled: bool = False,
        topic_multi_party: Callable[[int], Awaitable[bool]] | None = None,
        bridge_bot_ids: Callable[[], set[int]] | None = None,
        bot_user_id: int | None = None,
        git_identity: t.GitIdentity | None = None,
        confirm_location: Callable[[str], Awaitable[None]] | None = None,
        reopened: Callable[[], None] | None = None,
        unmentioned_here: Callable[[int, str], Awaitable[str]] | None = None,
        new_topic: Callable[[], t.SessionSettings] | None = None,
        jobs: JobControl = NO_JOBS,
        gate: admission.Gate | None = None,
    ) -> None:
        self.row, self.store, self.backend, self.poster = row, store, backend, poster
        self.gate = gate  # the admission gate (§7.4.1, #996); None: no gate
        self.gate_retry: asyncio.Task | None = None
        self.gated_ids: set[int] = set()  # the held messages the gate's ⏳ is on
        self.jobs = jobs  # the background jobs, for `!stop` and `!stop NAME` (§7.14, #655)
        self.unmentioned_here = unmentioned_here  # BotBridge.unmentioned_here, for !session
        # What a new topic is given, for `!model`, `!effort` and `!session` (#1529)
        self.new_topic = new_topic
        self.confirm_location = confirm_location  # BotBridge.verify_card
        self.reopened = reopened  # BotBridge.pending_forks_soon: forks waiting for it (#202)
        self.renderer, self.manager, self.context, self.slots = renderer, manager, context, slots
        self.machine, self.resume = machine, resume
        self.allowed_senders = allowed_senders
        self.multi_party_enabled = multi_party_enabled
        self.topic_multi_party = topic_multi_party
        self.bridge_bot_ids = bridge_bot_ids
        self.bot_user_id = bot_user_id
        self.git_identity = git_identity
        self.peer_boundary: int | None = None
        self.fork_answers: list[str] = []  # the forks whose answers this input carries (#202)
        self.edit_interval, self.mention_after = edit_interval, mention_after
        # The running turn's id, and when its next periodic refresh may come, once its early
        # view was shown (`tick`, #754)
        self.viewed: tuple[Any, float] | None = None
        # The running turn's id, and when its summary was last tried, or a look last tried its
        # status unasked (`tick`)
        self.retried: tuple[Any, float] | None = None
        # rc6: the central file server and the GitHub owner it serves; "" = off (SPEC §10.7)
        self.refserve_url, self.refserve_owner = refserve_url, refserve_owner
        self.inbox: asyncio.Queue = asyncio.Queue()
        # The native turn ids of the `TurnCompleted` events in the inbox, not yet taken, with
        # their counts: recovery leaves such a turn to its own completion (`ending`, #1079)
        self.queued_ends: dict[str, int] = {}
        # The final text of the snapshot's summary of such a turn, which its completion takes
        self.summary_texts: dict[str, str] = {}
        self.actions: dict[str, t.ItemInfo] = {}
        self.plan: tuple = ()
        self.notes: dict[str, str] = {}  # the agent's interim texts by item id, oldest first
        # The client_id of each steer of the running turn not yet taken in -> its message (#654)
        self.steered: dict[str, int] = {}
        self.turn: dict[str, Any] | None = next(
            iter(
                store.rows("turns", session_id=row["id"], state="delivery_pending")
                + store.rows("turns", session_id=row["id"], state="running")
            ),
            None,
        )
        self.slot_owned = False
        self.unconfirmed_turn: dict[str, Any] | None = self.unconfirmed()
        # A turn ran at the last snapshot, while an answer waited for Zulip (`recovery.recover`)
        self.look_again = False
        self.slot_reservation: asyncio.Task | None = None
        self.waiter: asyncio.Task | None = None
        self.stop_timer: asyncio.Task | None = None
        self.last_status = ""
        payload = store.get(f"completion:{self.turn['id']}", None) if self.turn else None
        self.completion: t.TurnCompleted | None = None
        if payload:
            payload["status"] = t.TurnStatus(payload["status"])
            # what a row of an earlier release kept and `complete()` no longer keeps, rewritten
            # at once: more of the error, a sign-in failure's text (#1382, its Codex round 2),
            # and Codex's `native_diff` (#1439, Codex round 1)
            stale: dict[str, Any] = {}
            if payload.get("native_diff") is not None:
                payload["native_diff"] = stale["native_diff"] = None
            if payload.get("error"):
                payload["error"]["kind"] = t.ErrorKind(payload["error"]["kind"])
                stored = t.ErrorInfo(**payload["error"])
                payload["error"] = kept_error(stored)
                if payload["error"] != stored:
                    stale["error"] = asdict(payload["error"])
            if stale:
                key = f"completion:{self.turn['id']}"
                store.set(key, store.get(key) | stale)
            if payload.get("usage"):
                # with the fields kept apart (`STORED_USAGE`); a later zab's, after a rollback,
                # are dropped
                more = store.get(f"completion_usage:{self.turn['id']}", None) or {}
                usage = payload["usage"] | more
                known = t.TokenUsage.__dataclass_fields__
                payload["usage"] = t.TokenUsage(**{k: v for k, v in usage.items() if k in known})
            self.completion = t.TurnCompleted(**payload)
        self.metric_completion_id = self.turn["id"] if self.turn and self.completion else None
        self.ready = True
        self.asked = 0  # the side questions that wait for the session to open (`btw._session`)
        # Its place among the sessions of a round that have nothing to do (`Reopen.turn`)
        self.aside: tuple[Reopen, asyncio.Future[None]] | None = None
        # The commands waiting for the session to open, in the order they came (`defer`):
        # each (command, delivery[, turn_id]), as the inbox has them.
        # Those of a message are in the store, as held messages are (§7.5): a restart keeps them.
        self.deferred: list[tuple] = self.restored()
        self.waiting_message_id = self.store.get(f"waiting:{row['id']}")
        self.runner = asyncio.create_task(self._run())
        self.timer = asyncio.create_task(self._ticks())

    def unconfirmed(self) -> dict[str, Any] | None:
        """The turn that a stop's note settled before a restart, still owed its real answer
        (§7.7; #1442): by the mark `unconfirmed_turn:{session}`, kept from that note until the
        turn's own completion is in the store, or the backend is idle without one. None where
        the turn waits or runs by its row, which takes it up by itself."""
        key = f"unconfirmed_turn:{self.row['id']}"
        turn_id = self.store.get(key, valid=is_message_id)  # an id of the store's, as a message's
        rows = turn_id and self.store.rows(
            "turns", id=turn_id, session_id=self.row["id"], state="interrupted"
        )
        if rows and not self.turn:
            return rows[0]
        if self.store.has(key):
            self.store.delete(key)
        return None

    def restored(self) -> list[tuple]:
        """The held commands the store keeps (`save_deferred`), each from its named fields and
        only from an allowed sender, as `BotBridge.make_actor` restores a pending delivery: one
        that isn't is dropped, with a log line, never a failed start (review of #1090, N3)."""
        kept: list[tuple] = []
        stored = self.store.get(f"deferred:{self.row['id']}", [])
        entries = stored if isinstance(stored, list) else []
        for d in entries:
            try:
                delivery = Delivery(
                    int(d["message_id"]),
                    int(d["sender_id"]),
                    str(d["sender"]),
                    str(d["text"]),
                    quiet=bool(d.get("quiet", False)),
                    first=bool(d.get("first", True)),
                )
            except (KeyError, TypeError, ValueError) as exc:
                self.log_error("Held command restore", exc)
                continue
            if delivery.sender_id not in self.allowed_senders:
                logging.getLogger("zab.session").warning(
                    "Held command dropped: sender not allowed",
                    extra={"bot": self.row["bot"], "session": self.row["id"]},
                )
                continue
            kept.append((delivery.text, delivery))
        if len(kept) != len(entries) or entries is not stored:
            if kept:
                self.store.set(f"deferred:{self.row['id']}", [asdict(e[1]) for e in kept])
            else:  # as `save_deferred` (review of #1090): never a null read back at each start
                self.store.delete(f"deferred:{self.row['id']}")
        return kept

    def put(self, event: Any) -> None:
        if isinstance(event, t.TurnCompleted):
            self.queued_ends[event.turn_id] = self.queued_ends.get(event.turn_id, 0) + 1
        elif isinstance(event, tuple) and not self.ready:
            event = Early(event)
        self.inbox.put_nowait(event)
        self.hurry()

    def ending(self, turn_id: str) -> bool:
        """Whether a `TurnCompleted` of `turn_id` waits in the inbox (#1079)."""
        return turn_id in self.queued_ends

    def undelivered(self) -> bool:
        """Whether the turn has ended and its answer waits for Zulip (not a stop's own note)."""
        return self.completion is not None and not self.unconfirmed_turn

    def taken(self, event: Any) -> None:
        """`event` left the inbox (`_run`): no longer counted by `ending`."""
        if isinstance(event, t.TurnCompleted) and event.turn_id in self.queued_ends:
            self.queued_ends[event.turn_id] -= 1
            if not self.queued_ends[event.turn_id]:
                del self.queued_ends[event.turn_id]

    def state(self, **values: Any) -> None:
        if self.row["state"] in ("readonly", "detached"):
            values["state"] = self.row["state"]
        # `updated_at` is the session's last activity (§2 "active session"): a write that
        # changes nothing, as every reopen at startup made, must not make it recent.
        if any(self.row.get(name) != value for name, value in values.items()):
            values["updated_at"] = time.time()
        if not values:
            return
        self.row.update(values)
        self.store.update("sessions", {"id": self.row["id"]}, **values)

    async def post(self, content: str, priority: int = FINAL) -> int:
        if self.confirm_location:
            # Never post at a card location this process has not confirmed (SPEC §4.4):
            # a turn the backend reports for a session nothing has reached since start-up.
            await self.confirm_location(self.row["id"])
        if self.row["state"] in ("readonly", "detached"):
            raise ReadOnlySession
        return await self.poster.send(self.row["stream_id"], self.row["topic"], content, priority)

    async def _run(self) -> None:
        while True:
            event = await self.inbox.get()
            self.taken(event)
            try:
                await self.handle(event)
                # then each command that waited for the session to open, as soon as it may run
                # (`due`): after the event that opened it, or began the turn of a prompt sent
                # before it (#1089)
                while (entry := self.due()) is not None:
                    self.deferred.pop(0)
                    self.save_deferred()  # once: a restart while it runs doesn't run it again
                    await self.handle(Waited(entry))
            finally:
                self.inbox.task_done()

    async def handle(self, event: Any) -> None:
        try:
            if isinstance(event, Delivery):
                await self.deliver(event)
            elif isinstance(event, Reopen):
                await self.reopen(event)
            elif isinstance(event, t.SessionInfo):
                from zab.core.recovery import recover

                await recover(self, event)
            elif isinstance(event, t.BackendEvent):
                await self.event(event)
            elif event == "begin":
                await self.begin()
            elif event == "gate":  # the gate's look again (`gated`), never inside a `begin`
                self.schedule()
            elif event == "tick":
                await self.tick()
            elif event == "redeliver":
                # Zulip answers again (BotBridge.listen): the automatic `!status` retry.
                # A turn whose stop was never confirmed keeps waiting for `!status`.
                if self.completion and not self.unconfirmed_turn:
                    await self.complete(self.completion)
            elif (
                isinstance(event, StopTimeout)
                and self.turn
                and event.turn_id == self.turn["native_turn_id"]
                # its completion queued behind: the turn ended, and that settles it (#1227)
                and not self.ending(event.turn_id)
                # or its real completion waits for Zulip, which no note may replace (#1442)
                and not (self.completion and not self.unconfirmed_turn)
            ):
                self.unconfirmed_turn = self.turn
                self.store.set(f"unconfirmed_turn:{self.row['id']}", self.turn["id"])
                self.completion = t.TurnCompleted(
                    session_id=self.row["native_id"],
                    turn_id=self.turn["native_turn_id"],
                    status=t.TurnStatus.INTERRUPTED,
                    final_text=self.note("No stop confirmation after 30 seconds."),
                )
                await self.retry_completion()
            elif isinstance(event, Waited):
                try:
                    await self.command(*event.command, waited=True)
                finally:  # also after one that raised (review of #1090, N6)
                    if not self.deferred:  # the prompts sent after them may start (`begin`)
                        self.schedule()
                        await self.finish_waiting()
            elif isinstance(event, Early):
                await self.command(*event.command, early=True)
            elif isinstance(event, tuple):
                await self.command(*event)
        except ReadOnlySession:
            if self.completion:
                await self.retry_completion()
        except Exception as exc:
            # A failed operation cannot kill the actor or expose request contents.
            self.log_error("Session operation", exc)
            if self.row["state"] not in ("readonly", "detached"):
                self.state(state="error")
            with contextlib.suppress(Exception):
                # a refusal's own words, which hold nothing private, as `!status` gives them
                refused = isinstance(exc, t.SessionRefused)
                text = self.renderer.render_inline(str(exc)) if refused else type(exc).__name__
                text += f"; {self.way_out()}." * (not refused) + self.frees()
                await self.post(self.note(text))

    async def refresh(self) -> None:
        try:
            await self.status()
        except ReadOnlySession:
            raise
        except Exception as exc:
            # A status refresh is cosmetic, and the next tick retries it: Zulip
            # being unreachable is no reason to put the session in error.
            self.log_error("Status refresh", exc)

    def view_changed(self) -> bool:
        """Whether the actions, plan or notes differ from those last shown: the status below
        its first line, whose model, effort and state have edits of their own (#754)."""
        return self.status_text().partition("\n")[2] != self.last_status.partition("\n")[2]

    async def tick(self) -> None:
        """A look at the running turn (`_ticks`; SPEC §4.9, #754): before its early view, a
        refresh at the first look that finds its actions, plan or notes changed; after it, at
        the first such look at least `edit_interval` after the last. A status not yet shown
        (`last_status` empty) or a summary still to deliver is tried again at a look, but at
        most once an edit gap: each try that may have landed counts towards the message's cap,
        and an outage would otherwise spend it at one try a look (review round 2 of #755)."""
        if not self.turn:
            return
        now = self.poster.client.budget.wall()
        key = self.turn["id"]
        viewed = self.viewed if self.viewed and self.viewed[0] == key else None
        changed = self.view_changed()
        if self.last_status and not self.completion:
            if not changed or (viewed and now < viewed[1] - LOOK / 2):
                return
        else:
            retried = self.retried if self.retried and self.retried[0] == key else None
            if retried and now < retried[1] + FIRST_REFRESH:
                return
            self.retried = (key, now)
        await self.refresh()
        if changed:
            self.viewed = (self.turn["id"], now + self.edit_interval)

    def next_refresh(self) -> float | None:
        """When the running turn's next look is due, on the poster's clock (a test's, if set):
        `FIRST_REFRESH` after it started, then every `LOOK` seconds."""
        if not self.turn:
            return None
        first = self.turn["started_at"] + FIRST_REFRESH
        late = self.poster.client.budget.wall() - first
        return first if late < 0 else first + (late // LOOK + 1) * LOOK

    async def _ticks(self) -> None:
        budget, fired = self.poster.client.budget, None
        while True:
            turn, due = self.turn, self.next_refresh()
            if due is None or due == fired or due - budget.wall() > LOOK:
                await budget.sleep(LOOK)
                continue
            await budget.sleep(max(0.0, due - budget.wall()))
            if self.turn is turn:
                self.put("tick")
            fired = due

    async def react(self, message_id: int, name: str) -> None:
        try:
            await self.poster.call(
                lambda: self.poster.client.request(
                    "POST",
                    f"messages/{message_id}/reactions",
                    emoji_name=getattr(self.poster, "emoji_names", {}).get(name, name),
                ),
                ACK,
            )
        except ZulipError as exc:
            # A restart replays held messages that may already carry this reaction.
            if exc.code != "REACTION_ALREADY_EXISTS":
                raise
        else:
            if name == "eyes":
                self.poster.client.metrics.acknowledged(message_id)

    async def mark_read(self, message_id: int) -> None:
        """✅ on a steered message once the agent has taken it in (#654). Cosmetic, like a
        status refresh: a failure is logged and never puts the session in error."""
        try:
            await self.react(message_id, "check")
        except Exception as exc:
            self.log_error("Read mark", exc)

    def new_turn_view(self) -> None:
        """What the status message shows starts afresh with each turn."""
        self.actions.clear()
        self.plan = ()
        self.notes.clear()
        self.steered.clear()

    async def deliver(self, delivery: Delivery) -> None:
        if self.row["state"] in ("detached", "readonly"):
            if delivery.report:  # no turn will take it: it waits as a note, not a turn to come
                jobreport.not_taken(self.store, self.row["bot"], self.row["id"], delivery)
            return
        with self.store.transaction():
            receipt = self.store.rows(
                "inbound", bot=self.row["bot"], message_id=delivery.message_id
            )
            if receipt and receipt[0]["disposition"] == "delivered":
                return  # A restored and an already queued copy may meet after recovery.
            self.store.claim(self.row["bot"], delivery.message_id, self.row["id"])
            self.store.hold(self.row["id"], delivery.message_id, delivery.sender, delivery.text)
            # its sender's id beside the name `held` keeps, for the turn that takes it (`begin`)
            key = f"held_sender:{self.row['id']}:{delivery.message_id}"
            self.store.set(key, delivery.sender_id)
            if not delivery.report:  # a person's message: report turns may follow again (§7.14)
                jobreport.person_spoke(self.store, self.row["id"])
            self.state(last_sender_id=delivery.sender_id)
            self.store.set(f"sender:{self.row['id']}", delivery.sender)
            self.store.update(
                "inbound",
                {"bot": self.row["bot"], "message_id": delivery.message_id},
                disposition="delivered",
                session_id=self.row["id"],
            )
            self.store.delete(f"pending_delivery:{self.row['bot']}:{delivery.message_id}")
        if (
            self.ready
            and self.turn
            and self.row["state"] == "running"
            and self.backend.capabilities.steer
        ):
            try:
                steer = await self.prepare_input(
                    delivery.text, delivery.sender, [delivery.message_id]
                )
                await self.backend.steer(self.row["native_id"], self.turn["native_turn_id"], steer)
                self.accept_input([delivery.message_id])
                # ✅ once the agent takes it in: its ItemCompleted(USER_MESSAGE) (#654)
                self.steered[steer.client_id] = delivery.message_id
                await self.react(delivery.message_id, "arrow_right_hook")
                return
            except t.SteerRejected:
                pass
            except t.BackendUnavailable:
                self.ready = False
                raise
        error = self.row["state"] == "error"  # held until `!status` recovers it (§7.3)
        if self.turn or error or self.slots.locked() or not self.ready:
            await self.wait_notice(delivery.message_id)
        self.schedule()

    async def wait_notice(self, message_id: int, *, notice: bool = True) -> None:
        """⏳ on a message that waits, and the notice under those that wait (§7.3), unless a
        turn's status message says why: what they wait for, or, in error, what unblocks them,
        also while its turn's row is still running, as after a reopen refused while the turn
        ran (review of #854, B1)."""
        await self.react(message_id, "hourglass")
        error = self.row["state"] == "error"
        if notice and (error or not self.turn) and not self.waiting_message_id:
            text = self.note(self.needs_recovery()) if error else WAITING
            self.waiting_notice(await self.post(text, ACK), text)

    def waiting_notice(self, message_id: int | None, text: str | None = None) -> None:
        """The notice under the messages that wait, in the store too, and what it shows, which
        `finish_waiting` strikes out (review of #1090, N6); None once a turn's status message
        took it over, or it was struck out."""
        self.waiting_message_id = message_id
        self.store.set(f"waiting:{self.row['id']}", message_id)
        self.store.set(f"waiting_text:{self.row['id']}", text)

    async def defer(self, entry: tuple) -> None:
        """Hold a command that calls the backend for its session (`needs_session`) while the
        session isn't open in this process (`ready` false: the startup catch-up of the message
        that woke the VM, a backend reconnect), or behind another held so (#1089). It runs once
        the reopen has opened the session (`due`), never before, as a prompt waits (§7.3), with
        the same ⏳ and notice, which a failed reopen edits to say what unblocks it (`reopen`).
        Unmentioned, it posts no notice: it may not be this bot's (§4.6). In `error`, where a
        failed reopen isn't tried again by itself, each command gets the line that says what
        unblocks it, below it, and the notice before it is struck out; unmentioned too, as when
        the reopen fails after the command came (#1646)."""
        self.deferred.append(entry)
        self.save_deferred()
        delivery, error = entry[1], self.row["state"] == "error"
        if delivery is not None:
            await self.wait_notice(delivery.message_id, notice=not (delivery.quiet or error))
        if error:
            earlier = self.waiting_message_id
            text = self.note(self.needs_recovery() + self.frees())
            shown = self.store.get(f"waiting_text:{self.row['id']}") or WAITING
            self.waiting_notice(await self.post(text, ACK), text)
            if earlier is not None:
                await self.strike(earlier, shown)

    def way_out(self) -> str:
        """`RETRY`; or `DAMAGED`, where the session's stored settings don't read, or one is of
        another type, as only a hand edit leaves them (`recovery.session_spec`, `open_session`).
        What a backend keeps in `extra` isn't checked, and counts as read."""
        try:
            values = asdict(t.SessionSettings(**json.loads(self.row["settings_json"])))
        except (ValueError, TypeError, RecursionError):
            return DAMAGED
        read = isinstance(values.pop("extra"), dict)
        return (
            RETRY if read and all(isinstance(v, str | None) for v in values.values()) else DAMAGED
        )

    def needs_recovery(self) -> str:
        """`NEEDS_RECOVERY`, with this session's way out."""
        return NEEDS_RECOVERY.replace(RETRY, self.way_out())

    def frees(self) -> str:
        """In `error`, what frees the commands held behind messages whose turn can't start, where
        there are any: `!status` tries that turn again, and may fail each time (#1646). While the
        session isn't open, `!status` alone does."""
        stuck = self.ready and self.deferred and self.prompts_first(self.deferred[0][1])
        return START_FAILS if stuck else ""

    def save_deferred(self) -> None:
        """The held commands of a message in the store, for a restart (Codex round 1 on #1090):
        its message is claimed, and the catch-up doesn't read it again. A command's delivery
        text is the command. A 🛑's `!stop` has no message, and isn't kept: its turn, which a
        restart ends, would be gone anyway."""
        key = f"deferred:{self.row['id']}"
        if kept := [asdict(entry[1]) for entry in self.deferred if entry[1] is not None]:
            self.store.set(key, kept)
        else:
            self.store.delete(key)

    def due(self) -> tuple | None:
        """The first command held for the session (`defer`), once it may run: the session is
        open, and the prompts sent before it have begun their turn (`begin` takes those alone),
        as they would have before it came, live. Unless a turn runs: they wait for that turn,
        and the command doesn't, as it wouldn't live (it may be that turn's `!stop`)."""
        if not self.deferred or not self.ready or self.prompts_first(self.deferred[0][1]):
            return None
        return self.deferred[0]

    def prompts_first(self, delivery: Delivery | None) -> bool:
        """Whether prompts sent before a command of `delivery` have yet to begin their turn, and
        no turn runs."""
        # a turn whose completion waits in the inbox has ended (`ending`, #1079): the prompts
        # sent before the command begin first, as once it settles (Codex round 2 on #1208)
        running = self.turn is not None and not self.ending(self.turn["native_turn_id"])
        if delivery is None or running:
            return False
        return any(m["message_id"] < delivery.message_id for m in self.store.held(self.row["id"]))

    async def finish_waiting(self) -> None:
        """Once the commands held for the session have run, strike out the notice they waited
        under, as it showed (`waiting_notice`), if no prompt waits under it: no turn's status
        message takes it over, as `begin` makes it a prompt's (#1089). A turn that runs has a
        status message of its own. An ordinary edit, within the message's gap and cap (§4.9;
        review of #1090, N5): held back if the notice was edited less than a gap before."""
        mid = self.waiting_message_id
        if (
            mid is None
            or self.store.held(self.row["id"])
            or self.row["state"] in ("error", "readonly", "detached")
        ):
            return
        text = self.store.get(f"waiting_text:{self.row['id']}") or WAITING
        self.waiting_notice(None)
        await self.strike(mid, text)

    async def strike(self, message_id: int, text: str) -> None:
        """Strike out a waiting notice that showed `text`."""
        try:
            await self.poster.edit(message_id, f"~~{text}~~", ACK)
        except Exception as exc:  # cosmetic, as a status refresh is (`refresh`)
            self.log_error("Waiting notice", exc)

    def user_input(self, text: str, sender: str) -> t.UserInput:
        client_id = str(uuid4())
        key = f"client_ids:{self.row['id']}"
        self.store.set(key, [*self.store.get(key, []), client_id][-10000:])
        return t.UserInput(text=text, client_id=client_id, sender=sender)

    def accept_input(self, message_ids: list[int]) -> None:
        with self.store.transaction():
            self.store.clear_held(self.row["id"], message_ids)
            if self.peer_boundary is not None:
                key = f"peer_cursor:{self.row['id']}"
                cursor = max(self.store.cursor(key), self.peer_boundary)
                self.store.set(key, cursor)
                self.store.prune_audience(
                    self.row["bot"], self.row["stream_id"], self.row["topic"], cursor
                )
            if self.fork_answers:
                consume_fork_answers(self.store, self.row["id"], self.fork_answers)
                self.fork_answers = []

    async def prepare_input(self, text: str, sender: str, message_ids: list[int]) -> t.UserInput:
        peers = sorted(
            {
                name
                for mid in message_ids
                for name in self.store.get(f"addressed_peers:{self.row['bot']}:{mid}", [])
            }
        )
        if peers:
            text = (
                "[Addressed to you and to "
                + ", ".join(peers)
                + " (other AI agents in this topic); answer it yourself.]\n\n"
                + text
            )
        # a report prompt is zab's own text: no attachment of a person's (review of #942)
        files = await load_attachments(
            self, [m for m in message_ids if not jobreport.is_report(self.store, self.row["id"], m)]
        )
        if files:
            text += "\n\nAttachments saved locally:\n" + "\n".join(a.path for a in files)
        user_input = self.user_input(text, sender)
        multi_party = bool(
            self.topic_multi_party and await self.topic_multi_party(self.row["stream_id"])
        )
        preamble, self.peer_boundary = await peer_context(
            self,
            message_ids,
            multi_party=multi_party,
            sender=sender,
            context_id=user_input.client_id,
        )
        forks, self.fork_answers = fork_context(self)
        return replace(user_input, text=preamble + forks + text, attachments=files)

    def lost_line(self) -> str:
        """The running turn's line that it started without the conversation, or none (#1811). By
        the turn's native id: an `!attach` that takes the turn over gives it a new row."""
        assert self.turn
        lost = self.store.has(f"turn_lost:{self.turn['native_turn_id']}")
        return view.lost_line(self.backend.kind) if lost else ""

    def schedule(self) -> None:
        if (
            not self.ready
            or self.row["state"] == "error"
            or self.waiter
            or self.turn
            or not self.store.held(self.row["id"])
        ):
            return

        async def wait() -> None:
            await self.slots.acquire()
            self.slot_owned = True
            self.put("begin")

        self.waiter = asyncio.create_task(wait())

    async def begin(self) -> None:
        self.waiter = None
        # one began while this waited: the slot is that turn's until it ends (#1442), after the
        # note of a stop never confirmed too
        if self.turn or self.unconfirmed_turn:
            if self.completion and not self.unconfirmed_turn:  # it has: its answer waits for Zulip
                self.release()
            return
        if not self.slot_owned:  # such a turn has ended since, and gave the slot back
            self.schedule()
            return
        held = self.store.held(self.row["id"])
        if self.deferred and (first := self.deferred[0][1]) is not None:
            # a command held for the session runs after the prompts sent before it, and
            # before those sent after it (`due`, #1089)
            held = [m for m in held if m["message_id"] < first.message_id]
        if not self.ready or not held or self.row["state"] in ("readonly", "detached", "error"):
            self.release()
            return
        try:  # a gate that can't be read releases the slot this holds (Codex round 5)
            closed = self.gate is not None and self.gate.closed()
        except BaseException:
            self.release()
            raise
        if closed:  # nothing to prepare (§7.4.1)
            await self.gated(held)
            return
        text = (
            held[0]["content"]
            if len(held) == 1
            else (
                f"[{len(held)} messages arrived while you were working; "
                "the newest takes precedence]\n"
                + "\n".join(
                    f"{time.strftime('%H:%M', time.localtime(m['received_at']))} "
                    f"{m['sender']}: {m['content']}"
                    for m in held
                )
                + "\n[end of held messages]"
            )
        )
        # the notes that wait (a lost job's, a report past the cap) head the next turn that a
        # person's message starts, a `!handover` included; never one of report prompts alone
        # (SPEC §7.14)
        ids = [m["message_id"] for m in held]
        notes = (
            jobreport.take_notes(self.store, self.row["id"])
            if any(not jobreport.is_report(self.store, self.row["id"], mid) for mid in ids)
            else []
        )
        if notes:
            text = jobreport.notes_block(notes) + text
        # The turn's sender, whom the mentions at its end name (§4.8): that of its newest message,
        # which takes precedence, not the session's latest sender, who may have written after
        # a command that this turn's messages run before (Codex round 1 on #1425). A message
        # held by a release before #1385 has no id kept: the session's latest sender, as before
        sender_id = self.store.get(f"held_sender:{self.row['id']}:{held[-1]['message_id']}")
        sender = held[-1]["sender"]
        if not isinstance(sender_id, int):
            sender_id = self.row.get("last_sender_id")
            sender = self.store.get(f"sender:{self.row['id']}", "user")
        try:
            snapshot_started = time.time()
            snapshot = await self.manager.snapshot(self.context.workspace)
            turn_input = await self.prepare_input(text, held[-1]["sender"], ids)
            # only then: a session whose first turn never ran has lost nothing (#1811)
            if self.store.completed_turn(self.row["backend"], self.row["native_id"]):
                turn_input = replace(turn_input, if_lost=lost_context(self.row))
            # the gate read, the turn started and its row stored, under the gate's lock: `zab
            # gate close` sees this turn running, or this sees the gate closed (§7.4.1)
            async with self.gate.admit() if self.gate else _open() as admitted:
                if admitted:
                    tid = await self.backend.start_turn(self.row["native_id"], turn_input)
                    try:
                        with self.store.transaction():
                            row_id = self.store.insert(
                                "turns",
                                session_id=self.row["id"],
                                native_turn_id=tid,
                                trigger_msg_ids=json.dumps(ids),
                                state="running",
                                status_message_id=None,
                                start_snapshot=json.dumps(asdict(snapshot)) if snapshot else None,
                                sender_id=sender_id,
                                started_at=snapshot_started,
                            )
                            # the name of the row's `sender_id`, for the mentions at the turn's
                            # end (`turn_mention`, #1385), in the row's own write: a restart
                            # never finds one without the other (Codex round 3 on #1425)
                            if sender_id:
                                self.store.set(f"turn_sender:{row_id}", sender)
                    except BaseException:
                        # a turn the store can't record (a full disk, say): its interrupt is
                        # sent, best effort, while the lock is still held, so that `zab gate
                        # close` doesn't read "no turn" over it unless the interrupt fails too
                        # (Codex round 3 on #1060; SPEC §7.4.1)
                        with contextlib.suppress(Exception):
                            await self.backend.interrupt(self.row["native_id"])
                        raise
            if not admitted:
                await self.gated(held)
                return
            self.gated_ids.clear()  # the gate's ⏳: the next closing starts afresh
            self.turn = self.store.rows("turns", session_id=self.row["id"], native_turn_id=tid)[0]
            jobreport.turn_started(self.store, self.row["id"], ids, notes)  # passed on once
            self.poster.client.metrics.counts["turns_started"] += 1
            self.accept_input([m["message_id"] for m in held])
            self.new_turn_view()
            self.state(state="running")
            mid, content = self.waiting_message_id, self.status_text()
            if mid:
                await self.poster.edit(mid, content, ACK)
                self.waiting_notice(None)
            else:
                mid = await self.post(content, ACK)
            self.last_status = content  # a refresh with nothing new edits nothing (#754)
            self.turn["status_message_id"] = mid
            self.store.update("turns", {"id": self.turn["id"]}, status_message_id=mid)
            for msg in held:
                await self.react(msg["message_id"], "eyes")
            await self.card()
        except BaseException:
            if not self.turn:
                self.release()
            raise

    async def gated(self, held: list[dict[str, Any]]) -> None:
        """Messages the closed admission gate holds back (§7.4.1): they stay held, under one
        note, and the session looks again every `admission.POLL_S`, so they run once the gate
        opens or goes stale, after a restart too (§7.8.1). ⏳ on each, later ones too; the note says
        the gate: one that says anything else is edited to it, once (a `WAITING` one, review of
        #1060, N1, N2; a recovery's, Codex round 4), by the text recorded with it
        (`waiting_notice`), as any waiting notice's is. Each is tried once
        and alone: a ⏳ Zulip refuses (a message deleted since) holds up no other, nor the note
        (Codex round 2 on #1060). Cosmetic: a failure never puts the session in error."""
        self.release()
        for mid in (m["message_id"] for m in held if m["message_id"] not in self.gated_ids):
            self.gated_ids.add(mid)
            try:
                await self.react(mid, "hourglass")
            except Exception as exc:
                self.log_error("Gate note", exc)
        try:
            # by what the notice says now (`waiting_notice`): a `WAITING` one, or one a failed
            # reopen made `NEEDS_RECOVERY` and `!status` since recovered (Codex round 4)
            shown = self.store.get(f"waiting_text:{self.row['id']}")
            if self.waiting_message_id and shown != GATED:
                await self.poster.edit(self.waiting_message_id, GATED, ACK)
                self.waiting_notice(self.waiting_message_id, GATED)
            elif not self.waiting_message_id:
                self.waiting_notice(await self.post(GATED, ACK), GATED)
        except Exception as exc:
            self.log_error("Gate note", exc)
        if not self.gate_retry or self.gate_retry.done():

            async def again() -> None:
                await asyncio.sleep(admission.POLL_S)
                # through the actor's queue: `schedule` called from here could run during a
                # `begin` (between its waiter and its turn) and take a second slot, one lost
                # for good (Codex round 6 on #1060)
                self.put("gate")

            self.gate_retry = asyncio.create_task(again())

    async def reserve_slot(self) -> None:
        """A slot for a turn that `begin` didn't start. Where a held message waits for one, that
        one alone: `begin` leaves it to the turn. Both waited before, and of two slots free at
        once one was never given back (#1442)."""
        waits = self.waiter and not self.waiter.done()  # done: its slot was given back since
        if self.slot_owned or self.slot_reservation or waits:
            return

        async def acquire() -> None:
            await self.slots.acquire()
            self.slot_owned = True

        if not self.slots.locked():
            await acquire()
        else:
            # Do not block the actor from receiving the completion that releases it.
            self.slot_reservation = asyncio.create_task(acquire())

    async def take_up(self, turn: dict[str, Any]) -> None:
        """A turn that a stop's note settled runs on: a stop that timed out is no proof that the
        backend stopped. Its row is used again."""
        self.turn = turn
        again = dict(state="running", ended_at=None, final_message_ids=None)
        self.store.update("turns", {"id": turn["id"]}, **again)
        turn.update(again)
        self.state(state="running")
        await self.reserve_slot()

    def release(self) -> None:
        if self.slot_reservation:
            self.slot_reservation.cancel()
            self.slot_reservation = None
        if self.slot_owned:
            self.slot_owned = False
            self.slots.release()

    async def event(self, event: t.BackendEvent) -> None:
        if isinstance(event, t.SessionChanged):
            if event.new_session_id:
                previous = shlex.quote(self.row["native_id"])
                if self.resume.endswith(previous):
                    self.resume = self.resume[: -len(previous)] + shlex.quote(event.new_session_id)
                self.state(native_id=event.new_session_id)
            if event.settings:
                self.state(settings_json=json.dumps(asdict(event.settings)))
            await self.card()
            return
        if isinstance(event, t.TurnCompleted) and (
            text := self.summary_texts.pop(event.turn_id, None)
        ):
            # the final text of the snapshot that left this turn to its own completion
            # (`recovery._reconcile`, #1079): Codex's `last_text` may predate a reconnect, an
            # interim message or none, where the snapshot read the thread's real answer. Only
            # the backend's notes that end the event's text stay, as a suffix, such as Codex's
            # that sub-agents still run, which the summary may lack; each once, where both
            # texts end with it, as Claude's summary, the completion's own, does (#1227)
            body, own = self.completion_notes(text)
            _, notes = self.completion_notes(event.final_text)
            notes += [note for note in own if note not in notes]
            event = replace(event, final_text="\n\n".join(p for p in (body, *notes) if p))
        if (
            isinstance(event, t.TurnStarted)
            and self.turn
            and event.turn_id == self.turn["native_turn_id"]
        ):
            if event.pgid is not None:
                self.turn["pgid"] = event.pgid
                self.store.update("turns", {"id": self.turn["id"]}, pgid=event.pgid)
            if event.lost:  # here, in a detached session too, whose turn may be attached again
                self.store.set(f"turn_lost:{event.turn_id}", True)
            if event.moved:  # shown at the next edit, never by one of its own (#754, #1941)
                self.store.set(f"turn_moved:{event.turn_id}", event.moved)
                return
        if self.row["state"] in ("readonly", "detached"):
            if isinstance(event, t.TurnCompleted):
                await self.complete(event)
            return
        turn_id = getattr(event, "turn_id", None)
        if (
            not self.turn
            and turn_id
            and not isinstance(event, t.TurnCompleted)  # an unconfirmed stop still settles
            and self.store.rows("turns", session_id=self.row["id"], native_turn_id=turn_id)
        ):
            # A late event of a settled turn. The runtime's pump reopens sessions first when
            # the backend comes up, so the summary can complete a turn whose own queued
            # events follow (§7.8.1; e2e scenario 2). It is no new terminal turn.
            return
        if (
            self.turn
            and getattr(event, "turn_id", self.turn["native_turn_id"])
            != self.turn["native_turn_id"]
        ):
            return
        if isinstance(event, t.TurnStarted) and not self.turn:
            snapshot = await self.manager.snapshot(self.context.workspace)
            self.new_turn_view()
            self.last_status = ""
            mid = await self.post("⏳ **Working** · via terminal", ACK)
            self.store.insert(
                "turns",
                session_id=self.row["id"],
                native_turn_id=event.turn_id,
                pgid=event.pgid,
                trigger_msg_ids="[]",
                state="running",
                status_message_id=mid,
                start_snapshot=json.dumps(asdict(snapshot)) if snapshot else None,
                started_at=time.time(),
            )
            self.turn = self.store.rows(
                "turns", session_id=self.row["id"], native_turn_id=event.turn_id
            )[0]
            self.poster.client.metrics.counts["turns_started"] += 1
            if self.ready or self.row["state"] != "error":  # else still to be reopened (#1799)
                self.state(state="running")
        elif isinstance(event, (t.ItemStarted, t.ItemCompleted)):
            item = event.item
            if item.kind == t.ItemKind.USER_MESSAGE and isinstance(event, t.ItemCompleted):
                if item.client_id is None:
                    for part in await self.renderer.render_agent_text(
                        item.text or "", self.context
                    ):
                        await self.post("💻 *via terminal:*\n" + part)
                elif (mid := self.steered.pop(item.client_id, None)) is not None:
                    await self.mark_read(mid)
            elif item.kind == t.ItemKind.USER_MESSAGE:
                return
            elif item.kind == t.ItemKind.AGENT_MESSAGE:
                # Codex starts each message empty: only a finished, non-empty one is a note.
                if isinstance(event, t.ItemCompleted) and (item.text or "").strip():
                    self.notes.pop(item.item_id, None)
                    self.notes[item.item_id] = item.text or ""
                    for old in list(self.notes)[: -view.NOTES]:
                        del self.notes[old]
            else:
                self.actions[item.item_id] = item
        elif isinstance(event, t.PlanUpdated):
            self.plan = event.steps
        elif isinstance(event, t.UsageUpdated):
            if self.backend.kind != "claude" and event.usage.total_tokens is not None:
                self.store.set(f"session_tokens:{self.row['id']}", event.usage.total_tokens)
        elif isinstance(event, t.TurnCompleted):
            await self.complete(event)
        elif isinstance(event, t.Notice):  # the bridge's, or the agent's program's (#677)
            # redacted, NULs dropped first, before the marker, which would defeat the
            # line-anchored rules (§11.6; reviews of #678)
            note = self.note(redact_secrets(event.message.replace("\x00", "")), event.level)
            for part in await self.renderer.render_agent_text(note, self.context):
                await self.post(part)

        if isinstance(event, t.TurnStarted) and self.turn:
            if any(
                value is not None for value in (event.model, event.effort, event.effort_supported)
            ):
                self.store.set(
                    f"turn_settings:{self.turn['id']}",
                    {
                        "model": event.model,
                        "effort": event.effort,
                        "effort_supported": event.effort_supported,
                    },
                )
                await self.status()

    @staticmethod
    def completion_notes(text: str | None) -> tuple[str, list[str]]:
        """`text` without the notes a backend appended to it (`presentation.COMPLETION_NOTE`:
        Codex's that sub-agents still run, Claude's that a background job was stopped), and
        those notes, in order (#1227). A paragraph that only starts as a bridge note, such as an
        agent's quote of one, is the text's."""
        parts = (text or "").rstrip().split("\n\n")
        notes: list[str] = []
        while parts and view.COMPLETION_NOTE.fullmatch(parts[-1]):
            notes.insert(0, parts.pop())
        return "\n\n".join(parts).rstrip(), notes

    def note(self, text: str, level: str = "warning") -> str:
        """`text` as the bridge's own message in this conversation (SPEC §4.9, issue #677)."""
        return view.bridge_note(self.backend.kind, text, level)

    def mention(self) -> str:
        """The session's latest sender, who may have no message in the turn: only where the
        turn's own sender isn't known (`turn_mention`)."""
        name = self.store.get(f"sender:{self.row['id']}", "user")
        uid = self.row.get("last_sender_id")
        return f"@**{name}|{uid}**" if uid else ""

    def turn_mention(self) -> str:
        """The mention at a turn's end (SPEC §4.8; #1385): the allowed user whose message started
        the turn, by the turn row's `sender_id` and the name kept with it (`turn_sender:`, set
        in `begin`), never someone who wrote during the turn, held or steered. A turn of an
        earlier release, or one started at a terminal, has no name kept: `mention`'s."""
        assert self.turn
        name = self.store.get(f"turn_sender:{self.turn['id']}")
        uid = self.turn.get("sender_id")
        return f"@**{name}|{uid}**" if name and uid else self.mention()

    async def retry_completion(self, drain: bool = True) -> None:
        """Deliver the completion that waits. A stop's own note (`StopTimeout`, §7.7), at its
        first try too, leaves its turn unconfirmed and the session in error, its slot held:
        the turn's real completion, still to come, is then delivered after it, never dropped as
        one of a settled turn (#1442), and `!status` recovers the session once the note is
        out."""
        assert self.completion
        if self.unconfirmed_turn:  # a real completion clears it: this one is the note
            await self.complete(self.completion, drain=False, release_slot=False)
            self.state(state="error")
            if self.row["state"] == "detached":  # nothing asks about it here again (#1442)
                self.release()
        else:
            await self.complete(self.completion, drain)

    async def complete(
        self, event: t.TurnCompleted, drain: bool = True, *, release_slot: bool = True
    ) -> None:
        adopted = False
        if (
            not self.turn
            and self.unconfirmed_turn
            and self.unconfirmed_turn["native_turn_id"] == event.turn_id
        ):
            self.turn = self.unconfirmed_turn
            self.turn["final_message_ids"] = self.turn["ended_at"] = None
            adopted = True
        if not self.turn or self.turn["native_turn_id"] != event.turn_id:
            return
        # before anything keeps it: `self.completion`, then the store (#1382). Never Codex's
        # `native_diff`, which nothing reads, and which can hold what the topic's diff hides,
        # the files the upload denylist refuses (§10.5, §11.4; #1439). Half of a surrogate pair
        # in the text is replaced: no upload or prompt takes it (#1628)
        final = whole(event.final_text) if event.final_text else event.final_text
        event = replace(event, final_text=final, error=kept_error(event.error), native_diff=None)
        if release_slot:
            self.unconfirmed_turn = None
            if self.metric_completion_id != self.turn["id"]:
                self.poster.client.metrics.counts["turns_" + event.status.value] += 1
                self.metric_completion_id = self.turn["id"]
        self.completion = event
        # Its duration as the summary shows it, unchanged by a retry (#754)
        self.turn["ended_at"] = self.turn.get("ended_at") or time.time()
        failed = False
        cancelled = False
        if self.stop_timer:
            self.stop_timer.cancel()
            self.stop_timer = None
        try:
            # Native turn IDs deduplicate replay; Claude's running total resets on reopen.
            self.store.count_turn(self.turn["id"], self.backend.kind, event.usage)
            if release_slot:
                payload = asdict(event)
                usage = payload["usage"] or {}
                more = {k: usage.pop(k) for k in list(usage) if k not in STORED_USAGE}
                with self.store.transaction():
                    if adopted:
                        # its row, settled `interrupted` by the stop's note, waits again: a
                        # restart from here on takes the turn up, and its answer with it (#1442)
                        self.store.update(
                            "turns",
                            {"id": self.turn["id"]},
                            state="delivery_pending",
                            final_message_ids=None,
                            ended_at=self.turn["ended_at"],
                        )
                    self.store.set(f"completion_usage:{self.turn['id']}", more or None)
                    self.store.set(f"completion:{self.turn['id']}", payload)
                    self.store.delete(f"unconfirmed_turn:{self.row['id']}")
            if self.row["state"] not in ("readonly", "detached"):
                # the stop's own note: `release_slot` false (`StopTimeout`) alone
                await self.publish_completion(event, stop_note=not release_slot)
                if release_slot and self.row.get("parent_session_id"):
                    from zab.core.fork import report_fork

                    await report_fork(self, event)  # a fork's first answer, to its parent (#202)
        except asyncio.CancelledError:
            cancelled = True
            raise
        except ReadOnlySession:
            pass
        except Exception as exc:
            failed = True
            self.log_completion_error(exc)
            try:
                # Never pass raw agent output through a failed renderer.
                key = f"completion_warning:{self.turn['id']}"
                if not self.store.get(key, False):
                    await self.post(self.note(ANSWER_WAITS))
                    self.store.set(key, True)
            except asyncio.CancelledError:
                cancelled = True
                raise
            except ReadOnlySession:
                pass
            except Exception as fallback_error:
                self.log_completion_error(fallback_error)
        finally:
            try:
                if not cancelled:
                    self.store.update(
                        "turns",
                        {"id": self.turn["id"]},
                        state="delivery_pending" if failed else event.status.value,
                        ended_at=time.time(),
                    )
                    # one that waits for a `!status` to open it still does (#1799)
                    unopened = self.row["state"] == "error" and not self.ready
                    self.state(state="error" if failed or unopened else "idle")
                    if not failed:
                        forget_settled(self.store, self.turn["id"])
                        # Its status message is edited no more: the store forgets its edits (#757).
                        # Not after a stop that timed out: the backend may still run the turn,
                        # which recovery then takes up again with that message (codex round 1),
                        # and its real completion mentions the turn's sender too
                        if release_slot:
                            self.poster.client.edit_bounds.forget(self.turn["status_message_id"])
                            self.store.delete(f"turn_sender:{self.turn['id']}")
            finally:
                if not failed and not cancelled:
                    self.turn = None
                    self.completion = None
                if release_slot:
                    self.release()
        try:
            await self.card()
        except Exception as exc:
            self.log_completion_error(exc)
        if self.look_again and release_slot and not failed:
            self.put(Reopen())  # before the "begin" of a prompt that waits (`schedule`)
        if drain and not failed:
            self.schedule()

    def log_completion_error(self, exc: Exception) -> None:
        logging.getLogger("zab.session").exception(
            "Turn presentation failed: %s",
            type(exc).__name__,
            exc_info=False,
            extra={"bot": self.row["bot"], "session": self.row["id"]},
        )

    @staticmethod
    def auth_failure(event: t.TurnCompleted) -> bool:
        """Whether a completion is a sign-in failure (SPEC §4.6)."""
        error = event.error
        return (
            event.status == t.TurnStatus.FAILED
            and error is not None
            and error.kind == t.ErrorKind.AUTH
        )

    def completion_text(self, event: t.TurnCompleted, answer: str | None) -> str:
        """What a completion posts as its answer, `answer` being the agent's text or None for
        none: a sign-in failure's text, else the login line alone (#1329; SPEC §4.6); any other
        completion's text, or "(no final message)", then its error as the bridge's note, with
        what to do about it where there is something (`view.failure`, §7.9)."""
        error = event.error
        if self.auth_failure(event):
            return answer if answer is not None else self.note(login_required(self.backend.kind))
        # A backend that is briefly unavailable says so in one plain sentence for the user, such
        # as Claude's lost OAuth refresh race (claude_stream.REFRESH_RACE_MESSAGE, #307 item 2):
        # no "(no final message)" and no raw kind word. The error is the bridge's (#677).
        transient = error is not None and error.kind == t.ErrorKind.BACKEND_UNAVAILABLE
        parts = [answer] if answer is not None else []
        if not parts and not transient:
            parts = ["(no final message)"]
        if error is not None:
            # before the cut and the marker, NULs dropped first (§11.6; reviews of #678)
            message = redact_secrets(error.message.replace("\x00", ""))[:ERROR_SHOWN]
            parts.append(self.note(message if transient else view.failure(error.kind, message)))
        return "\n\n".join(parts)

    async def publish_completion(self, event: t.TurnCompleted, stop_note: bool = False) -> None:
        """Post a completion's answer, then its diff, then its `turn …` ping or, for a sign-in
        failure, the login line (SPEC §4.6, §6.3, §7.4). The answer is rendered once: its
        parts are kept under `answer_parts:{turn}` before the first is posted, and a retry
        (`!status`, `redeliver`, recovery) posts those left, never a new render, which could
        come out longer or shorter, or fail (#1385). The diff, the ping and the line are each
        posted at least once, after every part, and kept by id until the turn settles, so that
        a retry skips each one recorded. `stop_note`: the completion is a stop's own note
        (`StopTimeout`, §7.7), which the turn's real completion supersedes."""
        assert self.turn
        turn_id = self.turn["id"]
        auth_failure = self.auth_failure(event)
        # A sign-in failure posts the agent's own text so far as any answer is posted, then the
        # login line in a message of its own (#1329; SPEC §4.6): a later loop of a Claude turn
        # can fail after earlier ones answered, with steering on or off, and Codex's text is its
        # last agent message. The backends never put the error into `final_text`, and the error
        # is never posted. A backend's note alone, that sub-agents still ran, is no answer. Nor,
        # for any completion, is a text of NULs and blanks: the renderer drops NULs, and Zulip
        # refuses a blank message, on every retry (#1385).
        shown = (event.final_text or "").replace("\x00", "")
        if auth_failure:
            shown = self.completion_notes(shown)[0]
        answer = event.final_text if shown.strip() else None
        text = self.completion_text(event, answer)
        # The parts of this completion (`of`: its status, text and error kind, which a retry and
        # a restart's restore keep as they were, unlike the error's text), rendered once (#1385)
        error_kind = event.error.kind.value if event.error else None
        of = json.dumps([event.status.value, event.final_text, error_kind])
        of = hashlib.sha256(of.encode("utf-8", "surrogatepass")).hexdigest()[:16]
        kept = self.store.get(f"answer_parts:{turn_id}")
        kept = kept if isinstance(kept, dict) and isinstance(kept.get("of"), str) else None
        # Another completion of the turn after a stop's own note (§7.7), whose delivery waits:
        # the real one. It is delivered afresh, after what the note posted: its parts from the
        # first, then its diff and its ping (Codex round 1 on #1425). Only then: any other text
        # for the turn, such as its own `TurnCompleted` after recovery began its delivery from
        # the backend's summary, which can differ (a sub-agent's note, an empty text after a
        # reconnect), takes up the parts kept, rendered once (Codex round 4)
        another = kept is not None and kept["of"] != of and kept.get("stop") is True
        if another:
            with self.store.transaction():
                self.store.update("turns", {"id": turn_id}, final_message_ids=None)
                # with the bots the note's diff named: others may have been active since (#1442)
                for name in (
                    "answer_parts",
                    "diff_message",
                    "diff_overlap",
                    "turn_ping",
                    "login_line",
                ):
                    self.store.delete(f"{name}:{turn_id}")
            self.turn["final_message_ids"] = kept = None
        ids = json.loads(self.turn["final_message_ids"] or "[]")
        # Whether the turn is long, by its own duration, as its summary shows it, decided at
        # this completion's first try, before anything of it is posted, its status included: a
        # retry later, or a restart's, after `complete()` wrote `ended_at` again, doesn't make
        # it so (Codex rounds 1 to 3). Another completion's turn ended now, not at the note's end
        long = kept.get("long") if kept is not None else None
        if not isinstance(long, bool):
            ended = time.time() if another else self.turn.get("ended_at") or time.time()
            long = ended - self.turn["started_at"] >= self.mention_after
        if kept is None:  # this completion's first try: its parts come with its first render
            kept = {"of": of, "long": long, "stop": stop_note}
            self.store.set(f"answer_parts:{turn_id}", kept)
        stop_note = kept.get("stop") is True  # as its first try had it: a retry's is `!status`
        restart_notice = self.store.get(f"restart_notice:{turn_id}", None)
        await self.status(event.status.value, notice=restart_notice)
        if restart_notice:
            return  # The edited status is the restart notice (SPEC §7.8.1).
        self.context.turn_number = len(self.store.rows("turns", session_id=self.row["id"]))
        blank = kept.get("blank") is True and answer is not None
        if not self.usable(kept) or ((kept["fallback"] or blank) and not ids):
            # not rendered yet; one of another shape (a hand edit); or, not posted yet, the
            # fallback of a render that failed: a render now may succeed, and nothing posted must
            # come before it (Codex round 1); or what stands for no answer, of a summary that
            # had none, where this completion has one (#1442). Its `long` stays (Codex round 2)
            kept = None
        line_alone = auth_failure and answer is None  # `text` is the login line itself
        diff_due = bool(self.turn["start_snapshot"])
        # nor after the login line, which an earlier release posted with no diff before (#1442)
        out = ("diff_message", "login_line")
        diff_due = diff_due and all(self.store.get(f"{key}:{turn_id}") is None for key in out)
        # The turn's diff comes first: the answer's file references prefer the files this
        # turn touched (SPEC §11.3, issue #36), and it is posted after the answer.
        diff: t.DiffResult | None = None
        diff_error: Exception | None = None
        if self.turn["start_snapshot"] and (kept is None or diff_due):
            try:
                snap = t.Snapshot(**json.loads(self.turn["start_snapshot"]))
                diff = await self.manager.diff(self.context.workspace, snap)
            except ReadOnlySession:
                raise
            except Exception as exc:
                diff_error = exc
        context = replace(self.context, final_answer=True)  # text uploads: answers only
        if diff is not None:
            context = replace(context, turn_files=frozenset(diff.changed + diff.new_untracked))
        if self.refserve_url:
            # seeded with the files the diff message will link, which comes after the answer:
            # the answer and its diff share one snapshot, which holds both sets (#1596)
            seed = await self.diff_links(diff) if diff_due else []
            context = replace(context, snapshot=self.snapshot_provider(seed))

        fallback = False

        async def render(text: str) -> list[str]:
            """The parts of `text`, those Zulip would refuse (blank) left out (#1385)."""
            nonlocal fallback
            try:
                parts = await self.renderer.render_agent_text(text, context)
            except Exception as exc:
                if ids:
                    # parts posted and none kept: a turn left pending by a release before #1385.
                    # A fallback would have a cursor of its own: the turn stays pending, to retry.
                    raise
                self.log_completion_error(exc)
                fallback = True
                return [self.note("Unable to format this answer. View it in the terminal.")]
            return [part for part in parts if part.strip()]

        if kept is None:
            parts, blank = await render(text), answer is None
            if answer is not None and not parts:
                blank = True
                line_alone = auth_failure  # a render of blanks alone: no answer either (#1385)
                parts = await render(self.completion_text(event, None))
            # `answered`: the parts hold something else than the login line, whatever completion
            # they render. Whether the line follows is the delivered completion's to say: a
            # sign-in failure may take up the parts of recovery's summary, which didn't say
            # `AUTH` (#1442). Before, it was false for those too.
            answered = fallback or not line_alone
            kept = dict(of=of, answered=answered, long=long, fallback=fallback, parts=parts)
            kept["stop"], kept["blank"] = stop_note, blank
            self.store.set(f"answer_parts:{turn_id}", kept)
        parts = kept["parts"]
        # Zulip's limit as the client has it now, which a restart or a new event queue reads
        # again, while an actor's context keeps the one of its start (Codex round 4)
        limits = getattr(self.poster.client, "limits", None)
        server = limits.get("max_message_length") if isinstance(limits, dict) else None
        most = self.context.max_message_length
        most = min(most, server) if isinstance(server, int) and server > 0 else most
        if any(len(part) > most for part in parts[len(ids) :]):
            # Zulip's limit fell since the parts were rendered: a part not posted that it would
            # refuse is split again to it, as the renderer splits (§11.7), and kept so; the
            # parts posted stay (Codex round 3 on #1425)
            limit = most - 200
            left = [p for part in parts[len(ids) :] for p in split_message(part, limit)]
            parts = kept["parts"] = parts[: len(ids)] + left
            self.store.set(f"answer_parts:{turn_id}", kept)
        # A sign-in failure without an answer: its one part is the login line, in `ids` once it
        # is out, and the diff comes before it, never after, also when another completion of the
        # turn takes that part up. Told by its text, since releases before #1442 kept `answered`
        # false for the answer of any other completion too, which the diff follows (#1442)
        line = self.note(login_required(self.backend.kind))
        line_only = not kept["answered"] and parts == [line]
        if line_only and diff_due and not ids:
            await self.post_diff(diff, diff_error, context, None)
        for part in parts[len(ids) :]:
            ids.append(await self.post(part))
            self.turn["final_message_ids"] = json.dumps(ids)
            self.store.update("turns", {"id": turn_id}, final_message_ids=json.dumps(ids))
        if not line_only and diff_due and len(ids) == len(parts):
            await self.post_diff(diff, diff_error, context, ids)
        if auth_failure:
            # One helpful line, last, without raw auth errors or another failure ping
            if kept["answered"]:
                await self.post_login_line()
            return
        ping = f"turn_ping:{turn_id}"
        if (event.status == t.TurnStatus.FAILED or kept["long"]) and self.store.get(ping) is None:
            if mention := self.turn_mention():
                self.store.set(ping, await self.post(mention + " turn " + event.status.value))

    @staticmethod
    def usable(kept: dict[str, Any]) -> bool:
        """Whether `answer_parts:` holds parts as `publish_completion` keeps them: a value of
        another shape, which only a hand edit puts there, is none."""
        parts = kept.get("parts")
        return (
            all(isinstance(kept.get(flag), bool) for flag in ("answered", "long", "fallback"))
            and isinstance(parts, list)
            and all(isinstance(part, str) for part in parts)
        )

    async def post_diff(
        self,
        diff: t.DiffResult | None,
        diff_error: Exception | None,
        context: t.RenderContext,
        ids: list[int] | None,
    ) -> None:
        """The turn's diff message after its answer (SPEC §7.4, §11.8), or the note that none is
        available, or that Zulip refused it, once: what was posted is kept under
        `diff_message:{turn}` (0: no change to show) until the turn settles, and the diff's id in
        `final_message_ids` too, as before (#1385). `ids` None: the login line, the completion's
        one part, is still to come, and the diff's id stays out of `final_message_ids`, which
        counts the parts posted (#1442)."""
        assert self.turn
        turn_id = self.turn["id"]
        posted, content = 0, ""
        try:
            if diff_error is not None:
                raise diff_error
            if diff and not diff.empty:
                key = f"diff_overlap:{turn_id}"
                names = self.store.get(key)
                if names is None:
                    names = [
                        self.store.get(f"bot_name:{bot}", bot)
                        for bot in self.store.overlapping_bots(
                            self.row["id"], self.turn["started_at"], time.time()
                        )
                    ]
                    self.store.set(key, names)
                note = (
                    (
                        "\n\nChanges may also include work from "
                        + ", ".join(view.code(name) for name in names)
                        + ", active in the same folder during this turn."
                    )
                    if names
                    else ""
                )
                diff_context = replace(
                    context, max_message_length=context.max_message_length - len(note)
                )
                content = await self.renderer.render_diff(diff, diff_context) + note
                posted = await self.post(content)
                if ids is not None:
                    ids.append(posted)  # a stop before the key below: `len(ids)` says it went out
                    self.turn["final_message_ids"] = json.dumps(ids)
                    self.store.update("turns", {"id": turn_id}, final_message_ids=json.dumps(ids))
        except ReadOnlySession:
            raise
        except Exception as exc:
            self.log_completion_error(exc)
            text = "No diff available for this turn."
            if content:  # rendered, then refused: not tried again, once this line is out (#1442)
                text = "This turn's diff could not be posted."
                if self.row.get("start_snapshot"):  # else `!diff` has nothing to compare with
                    text += " !diff shows the changes since the session started."
            posted = await self.post(self.note(text))
        self.store.set(f"diff_message:{turn_id}", posted)

    async def post_login_line(self) -> None:
        """The sign-in line after a turn's answer (#1329; SPEC §4.6, §4.8): a message of its own,
        posted at least once, after every part of the answer, a retry's included, and the diff.
        Its id is kept under `login_line:{turn}` until the turn settles: a retry that finds it
        recorded skips it. It carries the turn's one mention of its sender, after the bridge's
        marker, in place of the "turn failed" ping."""
        assert self.turn
        key = f"login_line:{self.turn['id']}"
        if self.store.get(key, None) is not None:
            return
        mention, line = self.turn_mention(), login_required(self.backend.kind)
        self.store.set(key, await self.post(self.note(f"{mention} {line}" if mention else line)))

    def status_text(self, state: str | None = None) -> str:
        assert self.turn
        if state is None and self.completion:
            # The turn ended and only its answer waits for Zulip (§7.8.2): show how it ended,
            # not the session's `error` (scenario 4 on 0bca627: an "error · 12m 20s" heading).
            state = self.completion.status.value
        return view.status(
            state or self.row["state"],
            self.turn["started_at"],
            list(self.actions.values()),
            self.renderer,
            self.context.max_message_length,
            self.plan,
            list(self.notes.values()),
            ended=self.turn.get("ended_at"),
            usage=self.completion.usage if self.completion else None,  # shown once finished
            line=self.lost_line(),
            moved=self.store.get(f"turn_moved:{self.turn['native_turn_id']}", ""),
            **self.store.get(f"turn_settings:{self.turn['id']}", {}),
        )

    async def diff_links(self, diff: t.DiffResult | None) -> list[str]:
        """The canonical paths of the files the turn's diff message links (`linked_files`), the
        turn snapshot's seed (SPEC §10.7, #1596); none without a diff, or when the workspace's
        root can't be read, and then the diff's own message adds them if it publishes first;
        none for an empty diff, which has no message (`render_diff`)."""
        if diff is None or diff.empty:
            return []
        try:
            return list(await linked_files(diff, self.context.workspace))
        except Exception as exc:
            self.log_completion_error(exc)
            return []

    def snapshot_provider(
        self, seed: Sequence[str]
    ) -> Callable[[Sequence[str]], Awaitable[t.PublishedSnapshot | None]]:
        """The turn's snapshot, published on first use and then shared (SPEC §10.7): a turn
        whose answer and diff link no file publishes and pushes nothing, and the answer and its
        diff link one commit, pushed once. It holds what the first message to link a file links
        and `seed`, the diff's files (#1596): the answer, which comes first, and its diff then
        find theirs in it. Never raises."""
        memo: list[t.PublishedSnapshot | None] = []
        lock = asyncio.Lock()
        first = tuple(seed)

        async def provide(linked: Sequence[str]) -> t.PublishedSnapshot | None:
            async with lock:
                if not memo:
                    memo.append(await self.publish_snapshot([*first, *linked]))
                return memo[0]

        return provide

    async def publish_snapshot(self, linked: Sequence[str]) -> t.PublishedSnapshot | None:
        """The turn's snapshot on the central file server (SPEC §10.7) of what `linked` links
        (#1596), or None: rendering then goes on exactly as without it. Never raises."""
        from urllib.parse import quote

        try:
            ref = await self.manager.publish_snapshot(
                self.context.workspace,
                f"{self.row['id']}/{self.turn['id']}",
                github_owner=self.refserve_owner,
                linked=tuple(dict.fromkeys(linked)),
            )
        except Exception as exc:
            self.log_completion_error(exc)
            return None
        if ref is None:
            return None
        base = self.refserve_url.rstrip("/")
        return t.PublishedSnapshot(sha=ref.sha, url=f"{base}/{quote(ref.repo)}/{ref.sha}")

    async def status(self, state: str | None = None, *, notice: str | None = None) -> None:
        if not self.turn or self.row["state"] in ("readonly", "detached"):
            return
        if not self.turn["status_message_id"]:
            self.last_status = ""
            self.turn["status_message_id"] = await self.post("⏳ **Working**", ACK)
            self.store.update(
                "turns", {"id": self.turn["id"]}, status_message_id=self.turn["status_message_id"]
            )
        content = f"{notice}\n{self.lost_line()}".rstrip() if notice else self.status_text(state)
        if content == self.last_status:
            return
        # Final, its last edit: the turn's summary, or the restart notice in its place; not a
        # "stopping" or "backend reconnecting" while an answer waits (review of #755)
        if state is None and self.completion:
            state = self.completion.status.value  # what `status_text` showed
        final = notice is not None or state in view.FINISHED
        if final:  # a look tries it again a gap later at the earliest (`tick`)
            self.retried = (self.turn["id"], self.poster.client.budget.wall())

        def failed() -> None:  # a held edit (codex round 1): the next refresh tries it again
            if self.last_status == content:
                self.last_status = ""

        mid = self.turn["status_message_id"]
        try:
            shown = await self.poster.edit(mid, content, final=final, paused=PAUSED, failed=failed)
            if final and not shown and mid not in self.poster.held:
                # Its edits are spent, the last by a final edit that failed (codex round 2): the
                # summary goes in a new message, as when the old one can't be edited at all. One
                # held is a repeat, which goes out when its gap has passed (#806).
                raise EditRefused(mid)
        except (ZulipError, EditRefused):
            mid = await self.post(content, ACK)
            if final:  # the summary went out with it: a repeat waits for its gap (#806)
                self.poster.client.edit_bounds.sent(mid)
            self.last_status = ""
            self.turn["status_message_id"] = mid
            self.store.update("turns", {"id": self.turn["id"]}, status_message_id=mid)
        self.last_status = content

    def log_error(self, operation: str, exc: Exception, failure: str | None = None) -> None:
        """Log diagnostic metadata only, never exception text or request contents (§14).
        `failure`: in place of the class, a reopen's (`reopen_failure`)."""
        detail = f" code={exc.code} status={exc.status}" if isinstance(exc, ZulipError) else ""
        logging.getLogger("zab.session").error(
            "%s failed: %s%s",
            operation,
            failure or type(exc).__name__,
            detail,
            exc_info=False,
            extra={
                "bot": self.row["bot"],
                "session": self.row["id"],
                "turn": self.turn["id"] if self.turn else None,
            },
        )

    async def card(self) -> None:
        """The anchor is immutable; current details are available through !session."""

    async def command(
        self,
        command: str,
        delivery: Delivery | None = None,
        turn_id: str | None = None,
        *,
        waited: bool = False,
        early: bool = False,
    ) -> None:
        """`turn_id`: the turn a 🛑's `!stop` was for (its status message's). `waited`: one held
        for the session (`defer`), which is now open (`due`). `early`: one that came before the
        session was open, and so is held behind the prompts sent before it, though it is taken
        after the reopen: their turn is about to begin (#1646)."""
        if self.row["state"] in ("readonly", "detached"):
            return
        held = self.deferred or not self.ready or (early and self.prompts_first(delivery))
        if not waited and held and needs_session(command):
            await self.defer((command, delivery, turn_id))
            return
        if await run_command(self, command, delivery):
            return
        quiet = delivery is not None and delivery.quiet

        if command == DETACH:
            note = ""
            shared_worktree = any(
                row["id"] != self.row["id"] and row["state"] != "detached"
                for row in self.store.rows("sessions", repo_root=self.row["repo_root"])
            )
            if self.row["workspace_mode"] == "worktree" and not shared_worktree:
                note += "\nCleanup when finished: " + view.code(
                    "git worktree remove -- " + shlex.quote(self.row["repo_root"])
                )
            await self.post(
                "Detached. The native session and workspace are preserved; "
                "held messages will not run. Mention me to start a new session in this topic."
                + note
            )
            self.state(state="detached")
            self.ready = False
            self.deferred.clear()  # held commands, as held messages, will not run
            self.save_deferred()
            if waited := self.waiter:
                self.waiter.cancel()
                self.waiter = None
            if not self.turn or self.completion:  # or its answer, or its stop's note, waits
                self.release()
            elif waited:  # for the turn that runs, too (`reserve_slot`, #1442)
                await self.reserve_slot()
        elif has_verb(command, "!attach"):
            await self.post("This topic already has a session; use !detach first.")
        elif (target := stop_target(command)) is not None:
            await self.stop_jobs(target, delivery)
        elif (
            command == "!stop"
            and turn_id
            and (
                ((its := self.turn or self.unconfirmed_turn) and turn_id != its["native_turn_id"])
                or self.ending(turn_id)
                or self.undelivered()
            )
        ):
            # a 🛑 on a turn that has ended, held or not: never the stop of the turn that runs
            # now, such as one a prompt held behind it began (review of #1090, N2), nor of one a
            # terminal client runs after a turn whose completion waits in the inbox (`ending`),
            # which Codex's interrupt would reach (Codex round 2 on #1208)
            logging.getLogger("zab.session").info(
                "Stop for an ended turn dropped",
                extra={"bot": self.row["bot"], "session": self.row["id"]},
            )
        elif (
            command == "!stop"
            and self.turn
            # a turn whose completion is queued has ended: a typed `!stop` held over a reopen
            # goes where one with no turn goes, never to an interrupt that Codex gives the
            # thread's active turn, a terminal client's newer one (#1227)
            and not self.ending(self.turn["native_turn_id"])
            # nor one whose answer waits for Zulip (`undelivered`), or whose stop's note does:
            # it may have ended unheard since (`stop_again`)
            and not self.completion
        ):
            await self.backend.interrupt(self.row["native_id"])
            await self.status("stopping")

            if self.stop_timer:
                self.stop_timer.cancel()
            tid = self.turn["native_turn_id"]

            async def timeout() -> None:
                await asyncio.sleep(30)
                self.put(StopTimeout(tid))

            self.stop_timer = asyncio.create_task(timeout())
            if jobs := await self.session_jobs():
                await self.post(keeps_running(jobs))  # the turn only (§7.14, D44)
        elif command == "!stop" and self.unconfirmed_turn:
            await self.stop_again(delivery)
        elif command == "!stop":  # no turn running
            await self.stop_idle(delivery)
        elif is_new(command):
            # a session here already (§4.6, #985): unmentioned, beside the VM's other bots, it
            # says nothing (one without a session starts its own, and else the bridge has one bot
            # answer for the topic, `BotBridge.new_for_topic`, #987); else it says so, and that a
            # prompt wasn't sent
            if not quiet:
                await self.post(new_with_session(self.backend.kind, command))
        elif command.split() == ["!queue", "clear"]:  # its words, as `!login cancel`'s (#1533)
            self.store.clear_held(
                self.row["id"], [m["message_id"] for m in self.store.held(self.row["id"])]
            )
            if not self.deferred:  # nothing waits under the notice now (Codex round 3, #1060)
                self.gated_ids.clear()
                await self.finish_waiting()
            await self.post("Queue cleared.")
        elif command == "!queue":
            await self.post(f"{len(self.store.held(self.row['id']))} messages held.")
        elif command == "!backend-down":
            self.ready = False
            await self.status("backend reconnecting")
        elif command.split(maxsplit=1)[0:1] in (["!model"], ["!effort"]):
            parts = command.split(maxsplit=1)
            field = parts[0][1:]
            previous = t.SessionSettings(**json.loads(self.row["settings_json"]))
            settings = previous
            note = ""
            if len(parts) > 1:
                value = parts[1].strip()
                reset = value == '""'
                candidate = replace(previous, **{field: None if reset else value})
                # A reset is marked until a turn has run on it: the backend clears it (#1588)
                candidate = with_resets(
                    candidate, reset_fields(candidate) | ({field: None} if reset else {})
                )
                try:
                    # unmentioned, a value is this agent's only if its backend can verify it
                    with verified_only(quiet):
                        settings = await self.backend.update_settings(
                            self.row["native_id"], candidate
                        )
                except t.InvalidSetting as exc:
                    if not quiet:  # a value for another of the VM's agents (§4.6)
                        await self.post(view.invalid_setting(exc))
                    return
                self.state(settings_json=json.dumps(asdict(settings)))
                if field == "model" and previous.effort is not None and settings.effort is None:
                    note = (
                        " · effort reset to the new model's default (previous effort unsupported)"
                    )
                await self.card()
            effective = effective_settings(self.backend, self.row["native_id"])
            default = getattr(self.new_topic(), field) if self.new_topic else None
            shown = display_setting(
                field,
                settings,
                effective,
                default,
                kind=self.backend.kind,
                asked=len(parts) == 1,  # the reply to a change names no other default (#1588)
            )
            await self.post(f"{field}: {shown}{note}")
        elif command == "!status":
            await self.report_status()
        else:
            await self.post(UNKNOWN)

    async def stop_again(self, delivery: Delivery | None) -> None:
        """`!stop` after a stop whose turn's end never came (SPEC §7.7, #1805): that turn may still
        run. The backend is asked, as at `!status`. If it is the turn that runs, it is interrupted
        again, and the session stays as it was, in error, until the turn's end or a `!status`.
        Else what the backend told is taken up, and no turn of the session runs."""
        from zab.core.recovery import recover, session_spec

        native_id, late = self.row["native_id"], self.unconfirmed_turn["native_turn_id"]
        info = await self.backend.open_session(native_id, session_spec(self))
        if info.active_turn_id == late:
            # with nothing awaited since that answer: the backend interrupts the turn it named
            await self.backend.interrupt(native_id)
            jobs = await self.session_jobs()  # which run on (§7.14, D44)
            await self.post(STOPPED_AGAIN + ("\n" + keeps_running(jobs) if jobs else ""))
        else:
            await recover(self, info)
            # as if named, since the other bots left it to this one, but not beside another
            # bot's turn that runs, or may: that one's bot answers (§4.6)
            await self.stop_idle(delivery if self.turn_here() else None)

    async def stop_idle(self, delivery: Delivery | None) -> None:
        """`!stop` with no turn of this session running (SPEC §7.7, #847): the backend stops the
        sub-agents its ended turns left running, where it has any (Codex), and the bot says how
        many it stopped, or, unmentioned too, that one may still run: no other bot would say
        so (Codex round 2 on #851), or that a turn started outside Zulip runs there, whose
        sub-agents it leaves alone. Else "No turn is running": from this bot when named, and
        unmentioned only from the bot that answers for the topic (`Delivery.first`), and only
        where no turn of the topic runs (§4.6), which its bot stops."""
        has_subagents = self.backend.capabilities.stop_subagents
        found: t.SubagentStop | None = t.SubagentStop(0)
        answer = ""
        if has_subagents:
            try:
                found = await self.backend.stop_subagents(self.row["native_id"])
            except t.TurnElsewhere:
                answer = TURN_ELSEWHERE
            except Exception as exc:
                self.log_error("Stopping sub-agents", exc)
                found = None  # unknown: never "none ran"
        if answer:
            pass
        elif found is None:
            answer = SUBAGENTS_UNCHECKED
        elif found.stopped:  # only this bot knows it
            answer = stopped_subagents(found.stopped, unseen=found.unseen)
        elif delivery is None or not delivery.quiet or (delivery.first and not self.turn_here()):
            # a zero, with what it can't check (Codex round 3), gated as any zero (review
            # round 3 of #851): beside another bot's running turn, it says nothing
            if found.unseen:
                answer = stopped_subagents(0, unseen=True)
            else:
                answer = NO_TURN_NOR_SUBAGENT if has_subagents else NO_TURN
        # Its jobs run on: `!stop` stops a turn only (§7.14, D44). Only this bot knows them, so
        # it says so even where it would otherwise say nothing (§4.6).
        if jobs := await self.session_jobs():
            answer = (answer + "\n" if answer else "") + keeps_running(jobs)
        if answer:
            # Zulip may have refused the warning that said so, too (#1801)
            await self.post(answer + ("\n" + ANSWER_WAITS if self.undelivered() else ""))

    async def stop_jobs(self, target: str, delivery: Delivery | None) -> None:
        """`!stop NAME` and `!stop jobs` (SPEC §4.6, §7.14): stop the session's running job
        of that name, or all of them, and reply once their units have stopped; that reply is
        their end post, with no report turn. Without such a job, "No background job …":
        unmentioned (`Delivery.quiet`), only where no other bot's session in the topic has one,
        and from the bot that answers for the topic (`Delivery.first`); a bot that has one
        answers for itself.

        The VM's bots handle one unmentioned message each in its own actor, in any order: a
        bot that stops a job records it for the message first (`job_stop:<message id>` in the
        shared store), so that the one answering for the topic, which may come after the stop,
        doesn't then say that none ran (Codex round 1 on #934). It reads the jobs, then the
        record, with no await between them: a job gone from the first read was recorded
        before its stop."""
        mine = await self.session_jobs()
        chosen = [job for job in mine if target == ALL or job.name == target]
        if not chosen:
            if delivery is not None and delivery.quiet:
                fresh = await self.fresh_here()  # read first: the checks below don't await
                if not delivery.first or self.jobs_here(target, fresh):
                    return
                if self.store.get(f"{JOB_STOP}{delivery.message_id}"):
                    return  # another bot of the VM stopped it for this message
            code = f"`{target}`" if NAME_RE.fullmatch(target) else view.code(target)
            await self.post(none_running(target, code))
            return
        if delivery is not None:
            self.store.set(f"{JOB_STOP}{delivery.message_id}", self.row["bot"])
        # Together, a few at a time: a stop waits up to the unit's `TimeoutStopSec` (15 s)
        # for a job that ignores SIGTERM, and the actor waits for them all (#934's N5).
        bound = asyncio.Semaphore(STOPS_AT_ONCE)

        async def stop(job: RunningJob) -> float | None:
            async with bound:
                return await self.jobs.stop(self.row["id"], job)

        results = await asyncio.gather(*(stop(job) for job in chosen), return_exceptions=True)
        done, failed = [], []
        for job, result in zip(chosen, results, strict=True):
            if isinstance(result, BaseException):
                self.log_error("Stopping a background job", result)
            if isinstance(result, float | int) and not isinstance(result, bool):
                done.append((job, float(result)))
            else:
                failed.append(job)  # None, or a stop that raised: each is reported
        await self.post(stopped(done, failed))

    async def session_jobs(self) -> list[RunningJob]:
        """The session's running jobs: the watcher's rows, and those too new to have one
        (`JobControl.unrecorded`), each once."""
        rows = self.jobs.running(self.row["id"])
        known = {job.id for job in rows}
        fresh = [job for job in await self.jobs.unrecorded(self.row["id"]) if job.id not in known]
        return sorted([*rows, *fresh], key=lambda job: job.started_at)

    def others_here(self) -> list[dict[str, Any]]:
        rows = self.store.rows("sessions", stream_id=self.row["stream_id"], topic=self.row["topic"])
        return [r for r in rows if r["id"] != self.row["id"] and r["state"] != "detached"]

    async def fresh_here(self) -> list[RunningJob]:
        """The other bots' sessions' jobs in this topic that have no row yet."""
        found = await asyncio.gather(*(self.jobs.unrecorded(r["id"]) for r in self.others_here()))
        return [job for jobs in found for job in jobs]

    def jobs_here(self, target: str, fresh: Sequence[RunningJob] = ()) -> bool:
        """Whether another bot's session in this topic has a running job `target` names: by the
        watcher's rows, now, or among `fresh`, read just before."""
        return any(
            target == ALL or job.name == target
            for job in [
                *fresh,
                *(job for row in self.others_here() for job in self.jobs.running(row["id"])),
            ]
        )

    def turn_here(self) -> bool:
        """Whether a turn of another bot's session in this topic runs, or may still run after a
        stop that wasn't confirmed: its bot asks again, and answers (`stop_again`)."""
        rows = self.store.rows("sessions", stream_id=self.row["stream_id"], topic=self.row["topic"])
        return any(
            self.store.rows("turns", session_id=row["id"], state="running")
            or self.store.has(f"unconfirmed_turn:{row['id']}")
            for row in rows
            if row["id"] != self.row["id"] and row["state"] != "detached"
        )

    def hurry(self) -> None:
        """Something came for this session: in its round it goes before those that have nothing
        to do (`Reopen.turn`), from this moment on."""
        if self.aside:
            request, place = self.aside
            self.aside = None
            if place in request.rest:  # else its turn has come
                request.rest.remove(place)
                request.first.append(place)

    def has_something(self) -> bool:
        """Whether something waits for this session's reopen: a turn to settle or to track, a
        message or a command, held or still in the inbox, a `!btw`, or a `!fork`
        (`fork.defer_fork`)."""
        here = (self.row["stream_id"], self.row["topic"])
        return bool(
            self.turn
            or self.unconfirmed_turn
            or self.deferred
            or self.asked
            or not self.inbox.empty()
            or self.store.held(self.row["id"])
            or any(
                (fork["stream_id"], fork["subject"]) == here
                for fork in pending_forks(self.store, self.row["bot"])
            )
        )

    async def reopen(self, request: Reopen) -> None:
        """Take the backend's snapshot now and apply it at once (SPEC §7.8.1). A snapshot
        taken outside this loop could predate a turn that `begin()` starts before it is
        applied, and recovery would then interrupt that live turn."""
        from zab.core.recovery import recover, session_spec

        if self.row["state"] in ("readonly", "detached"):
            return
        try:
            async with request.turn(self):
                if request.stopped:
                    raise t.BackendUnavailable("reopening stopped")
                info = await self.backend.open_session(self.row["native_id"], session_spec(self))
        except t.BackendUnavailable:
            request.stopped = True
            self.ready = False
            await self.status("backend reconnecting")
            return
        except Exception as exc:
            self.ready = False
            self.state(state="error")
            logging.getLogger("zab.runtime").warning(
                "Session recovery failed: %s",
                reopen_failure(exc),
                extra={"session": self.row["id"]},
            )
            # A message held before this round, such as one caught up at startup, or a command
            # held for this reopen (`defer`, #1089), waits under "⏳ Waiting…", which no longer
            # ends: say what unblocks it (§7.3). A command held without that notice (unmentioned,
            # or beside a turn) gets it now: it would wait unanswered.
            try:
                text = self.note(self.needs_recovery())
                if self.waiting_message_id and (self.store.held(self.row["id"]) or self.deferred):
                    await self.poster.edit(self.waiting_message_id, text, ACK)
                    self.waiting_notice(self.waiting_message_id, text)
                elif self.deferred:
                    self.waiting_notice(await self.post(text, ACK), text)
            except Exception as edit:
                self.log_error("Waiting notice", edit)
            return
        request.info = info
        await recover(self, info)

    async def report_status(self) -> None:
        """Refresh/recover, then acknowledge !status with one line (SPEC §4.6)."""
        note = await status_login_hint(self.backend)
        reason = "session needs recovery"
        try:
            if self.completion:
                note += " · pending answer delivery retried"
                # a stop's own note, or not open (#1799): the next one asks the backend
                if self.unconfirmed_turn or not self.ready:
                    reason += "; use !status again"
                await self.retry_completion()
            elif self.row["state"] == "error" or not self.ready:
                # Also a session left backend-down by a round that stopped: reopen it now if
                # the backend answers, as its next BackendStatus(up=True) would (§7.8.1).
                from zab.core.recovery import recover, session_spec

                note += " · recovery attempted"
                spec = session_spec(self)
                try:
                    info = await self.backend.open_session(self.row["native_id"], spec)
                except t.BackendUnavailable:
                    if self.row["state"] == "error":
                        raise
                    note += ": backend unavailable"
                else:
                    await recover(self, info)
            await self.card()
            await self.status()
            self.schedule()
        except ReadOnlySession:
            raise
        except Exception as exc:
            self.log_error("Status refresh", exc, reopen_failure(exc))
            self.state(state="error")
            # Exception text may contain private request contents; a refusal's reason never does.
            reason = (
                self.renderer.render_inline(str(exc))
                if isinstance(exc, t.SessionRefused)
                else f"{type(exc).__name__}; {self.way_out()}"  # as `handle` says (#1646)
            )

        state = self.row["state"]
        if state == "error":
            if self.completion:
                reason = "answer delivery pending"
            line = f"⚠️ Error: {reason}"
        elif self.turn:
            elapsed = max(0, int(time.time() - self.turn["started_at"]))
            held = len(self.store.held(self.row["id"]))
            line = (
                f"⏳ Running · {elapsed // 60}m {elapsed % 60:02d}s"
                f" · {len(self.actions)} actions · {held} messages held"
            )
            if mid := self.turn["status_message_id"]:
                url = (
                    f"{self.poster.client.site}/#narrow/channel/{self.row['stream_id']}/near/{mid}"
                )
                line += f" · [status message]({url})"
        else:
            turns = self.store.rows("turns", session_id=self.row["id"])
            line = f"💤 Idle · {len(turns)} turn" + ("" if len(turns) == 1 else "s")
            ended = [turn["ended_at"] for turn in turns if turn["ended_at"] is not None]
            if ended:
                line += (
                    " · last turn <time:"
                    + datetime.fromtimestamp(max(ended), UTC).isoformat()
                    + ">"
                )
        from zab.core.git_identity import display

        text = line + note + display(self.git_identity)
        # the session's background jobs, running or ended in the last day (§7.14)
        rows = self.jobs.jobs_of(self.row["id"], time.time() - STATUS_WINDOW_S)
        known = {row["id"] for row in rows}
        rows += [
            dict(id=j.id, name=j.name, state="running", started_at=j.started_at, ended_at=None,
                 result=None)
            for j in await self.jobs.unrecorded(self.row["id"])
            if j.id not in known
        ]  # fmt: skip
        if rows:
            jobs = await asyncio.to_thread(status_lines, rows, self.jobs.directory)
            text += "\n" + "\n".join(jobs)
        await self.post(text)

    async def close(self) -> None:
        for task in (self.runner, self.timer, self.waiter, self.stop_timer, self.gate_retry):
            if task:
                await end_task(task)
        self.release()

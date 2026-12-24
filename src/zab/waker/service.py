"""Owner-authorized VM starts with per-instance cooldowns (SPEC §13; issue #207)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import re
import sqlite3
import time
import weakref
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import Executor
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from zab.config import BotConfig, allowed_users
from zab.core.addressing import KINDS, typed_kinds, visible_text
from zab.core.store import Store
from zab.waker import queues
from zab.zulip.client import ZulipClient, ZulipError, error_kind, transient

LOG = logging.getLogger("zab.waker")
#: The fleet's `workshop` tag value; the config's `workshop` key overrides it (the test waker's
#: VM is `workshop=zab-test`, issue #263). Only instances carrying the tag are ever started.
WORKSHOP = "nt-agents-2026"
TAG = {"Key": "workshop", "Value": WORKSHOP}
#: Messages kept per VM while they may wait for its wake.
HOLD = 100
#: Messages already acknowledged, remembered so that a late copy, from any bot, adds no ⏰.
DONE = 1024
#: Seconds the acknowledgments wait, after the start request, until all the VM's bots' queues
#: have delivered each channel message (their `mentioned` flags pick the bots).
GRACE = 5.0
STARTING = "⏳ Starting your VM (about 30 seconds)…"
#: Per bot, in the store: its mark, the message up to which it has handled every one (#403).
MARK = "waker_mark:"
#: Starter mode's states snapshots, one per workshop: `STATES` and its name.
STATES = "waker_states:"
#: Starter mode: when each workshop's waker last served, `READY` and its name (#717).
READY = "waker_ready:"
#: The states in which a VM's bridge takes its messages in, or will once it is up (#403).
UP = ("pending", "running")
#: Seconds of Zulip's clock (whole seconds) against this host's, as the wake monitor allows
#: (`wakes.SKEW`): for the catch-up's start without a mark, and the stale-message rule.
SKEW = 30.0
#: Seconds a wake's owner check is tried again for, from its first failure while Zulip is
#: unavailable (`transient`: a 5xx, a 429, a timeout or a connection error; #1022): first after
#: `BACKOFF` seconds, the wait doubled up to a minute, and cut to leave the try after it `ROOM`
#: seconds before the bound; when it can't, the wake is given up instead.
OUTAGE = 300.0
BACKOFF = 5.0
ROOM = 5.0
#: EC2's codes for a start past the account's limit in a region, which other programs' starts
#: (`power.py`'s, a rollout's) share: the start did nothing, and is tried again (#1639).
THROTTLED = ("RequestLimitExceeded", "EC2ThrottledException")
#: EC2's codes for a failure of its own, and botocore's for one that came without a code: its HTTP
#: status. The start may have been made all the same, which the next try's read of the VM shows. No
#: read follows the last: the notices say that no start was confirmed, which is true either way.
FAULTS = (
    "InternalError", "InternalFailure", "ServerInternal", "ServiceUnavailable", "Unavailable",
    "500", "502", "503", "504",
)  # fmt: skip
#: The codes for which a wake's start is tried again, after 60 and 120 s: no capacity, and those.
RETRIED = ("InsufficientInstanceCapacity", *THROTTLED, *FAULTS)
#: After its third such failure, whichever they were: to the participant, a DM; and to the
#: organizers, with the VM and each try's code, one of `RETRIED`, in order (#1639).
FAILED = "Could not confirm that your VM started, after three tries; please contact the organizers."
FAILED_ALERT = "VM {instance}: three starts not confirmed ({codes})."
#: The note on an error of `Waker.refresh`'s read, and what the starter (`starter.admit`), or
#: direct mode, answers when its own before a start fails: EC2, or the starter, gave no answer.
UNREAD = "unread"
#: What the starter, and direct mode (`__main__.Regions`), answer when their own read of the VM
#: refuses a start: `StartInstances` was not called (#1407).
REFUSED = ("refused", "not-stopped")
#: A start to ask for again at the next poll, without a cooldown (#1639). The starter was away, as
#: at a deploy: no socket, one that systemd hadn't given the waker's group yet, or nobody on it. Or
#: it gave no answer, killed (`no-reply`) or hanging (`TimeoutError`, after `START_TIMEOUT`): it may
#: have started the VM, or may still. Or it had recorded a start of the VM under 30 s before, which
#: one killed then may never have made. Asked again, it reads the VM first, refuses one that is up
#: or another's, and calls `StartInstances` once in 30 s a VM at most.
AGAIN = (
    "FileNotFoundError", "PermissionError", "ConnectionRefusedError",
    "no-reply", "TimeoutError", "rate-limited",
)  # fmt: skip
#: After a start that failed otherwise, while its VM stays stopped: to the organizers alone, with
#: the code, such as `UnauthorizedOperation` or the starter's `unlogged`, never AWS's text (#1746).
REFUSED_ALERT = (
    "VM {instance}, which the waker has for `{slug}`, was not started: `{code}`. The waker doesn't "
    "ask again by itself, only at a message that `{slug}` sends a minute or more later. A deployer "
    "needs to look."
)
#: Seconds between two notices that a VM is gone or another's (`Waker.tell_gone`, #1407), and two
#: that its start was refused (`Waker.tell_refused`).
TELL = 86400.0
#: ... to the participant, a DM; and to the organizers, with the instance and the slug.
GONE = (
    "While your VM is stopped, a message to me can't start it: the VM I was set to start is gone "
    "or no longer yours. Please ask the organizers to send `!waker on {slug}`."
)
GONE_ALERT = (
    "VM {instance}, which the waker has for `{slug}`, is gone or no longer theirs: their messages "
    "start nothing. Send `!waker on {slug}`, or `!waker off {slug}` if they have no VM now."
)
#: What a store didn't take (`Waker.save`), kept for the process's life: past a waker built again
#: (`__main__.supervise`), and shared by every workshop's, as their store is.
_UNSAVED: weakref.WeakKeyDictionary[Store, dict[str, Any]] = weakref.WeakKeyDictionary()
#: A spare's `participant` tag (`aws_common.is_spare_name`), which one handed over by hand keeps
#: (ORGANIZERS §7.2): `push_waker` opts it in only for the row that names it.
_SPARE = re.compile(r"zab-spare-[0-9]{1,3}", re.ASCII)


@dataclass
class Target:
    bot: BotConfig
    instance: str
    client: ZulipClient

    @property
    def slug(self) -> str | None:
        """The row's slug, from the bot's name as `push_waker` writes it, `<kind>-<slug>`."""
        return self.bot.name.partition("-")[2] or None if kind_of(self.bot.name) else None


@dataclass
class Waiting:
    """A message that may wait for its VM's wake (SPEC §13.4): its IDs and type, never its
    text, and which of the VM's bots saw it, each with whether it names that bot (`named`).
    Both bots of a VM see a channel message: the copies merge here. For the wake's log line
    (`Waker.fields`, #1017): when Zulip says it was sent (`sent`), whether it came by a
    catch-up (`caught`), and the VM's state in the waker's cache when its first copy came
    (`seen`). `kept`: a wake for it ended with no start asked for, or none answered, so it
    waits for the next poll, within the catch-up's age (`Waker.reconsider`, #1639)."""

    id: int
    sender_id: int
    type: str
    bots: dict[str, tuple[Target, bool]] = field(default_factory=dict)
    sent: float | None = None
    caught: bool = False
    seen: str = "unknown"
    kept: bool = False

    @classmethod
    def of(cls, message: dict, seen: str | None = None) -> Waiting:
        sent = message.get("timestamp")
        return cls(
            message["id"],
            message["sender_id"],
            message["type"],
            sent=float(sent) if type(sent) in (int, float) and math.isfinite(sent) else None,
            caught=isinstance(message.get("typed"), list),  # `queues.kept`'s: no text
            seen=seen or "unknown",
        )


def why(entry: Waiting) -> str:
    """What `entry` is to its VM's bots, for the wake log (#1017): `dm`; `mention`, a channel
    message that names one of them, completed or typed (`named`); or `channel`, one that names
    none of them, which the bridge gives each (SPEC §4.5 rule 6.2). By the copies merged so
    far: a mention reads `channel` until the copy of a bot it names has come."""
    if entry.type == "private":
        return "dm"
    return "mention" if any(named for _, named in entry.bots.values()) else "channel"


def kind_of(name: str) -> str | None:
    """A bot's kind, from its configured name's prefix: `claude-<slug>`, `codex-<slug>`, as
    `push_waker` names them; None for another name, which no typed mention names (#713)."""
    kind = name.partition("-")[0].casefold()
    return kind if kind in KINDS else None


def named(target: Target, message: dict, flags: Iterable[str]) -> bool:
    """Whether `message` names `target`'s bot, as its bridge reads it (SPEC §4.5): Zulip's
    `mentioned` flag, for a completed mention outside quotes (Zulip silences those in a quote),
    or a typed `@claude` or `@codex` of its kind, which Zulip doesn't flag (#713). The text is
    read here and not kept; a caught-up message has none, but the kinds it named (`typed`,
    `queues.kept`)."""
    if "mentioned" in flags:
        return True
    kind, typed = kind_of(target.bot.name), message.get("typed")
    if isinstance(typed, list):  # caught up (#727): no text
        return kind in typed
    text = message.get("content")
    return bool(kind and isinstance(text, str) and kind in typed_kinds(visible_text(text)))


def participant(tags: Iterable[dict]) -> Any:
    return next((t.get("Value") for t in tags if t.get("Key") == "participant"), None)


def theirs(tags: Iterable[dict], slug: str | None, alone: bool = True) -> bool:
    """Whether a VM's `participant` tag is the row's still (#1407): its slug, in any case (a VM
    launched before slugs has the login's), or a spare's. `launch.py` and `adopt_spare.py` give a
    row a VM only once no live one has its tag, so the VM an entry names is, after either, gone
    or tagged otherwise. A spare's tag says nothing of whose it is, so it counts only while one
    row's bots name the VM (`alone`). A bot without a slug is not compared: no config that loads
    names one (`__main__.entry`)."""
    tag = participant(tags)
    return slug is None or (
        isinstance(tag, str)
        and (tag.casefold() == slug.casefold() or (alone and _SPARE.fullmatch(tag) is not None))
    )


def unavailable(exc: BaseException) -> str:
    """How a transient Zulip error reads in the wake log (#1022): its kind (`error_kind`), and
    a Zulip error's HTTP status, never its message."""
    status = f" HTTP {exc.status}" if isinstance(exc, ZulipError) else ""
    return error_kind(exc) + status


def unanswered(exc: Exception) -> bool:
    """Whether `exc` is a read of EC2 that failed (`UNREAD`): no start was made after it."""
    return UNREAD in getattr(exc, "__notes__", ()) or error_code(exc) == UNREAD


def error_code(exc: Exception) -> str:
    """botocore's error code, which the starter's client raises too, else the exception's class
    (`error_kind`: a malformed zuliprc's parse error, #527), whatever an odd exception's
    `response` holds: the supervisor and `wake` must never fail on it (#348)."""
    response = getattr(exc, "response", None)
    error = response.get("Error") if isinstance(response, dict) else None
    code = error.get("Code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else error_kind(exc)


class Waker:
    def __init__(
        self,
        targets: list[Target],
        ec2: Any,
        store: Store,
        organizers: int,
        workshop: str = WORKSHOP,
        states_key: str = "waker_states",
        opted_in: float | None = None,
        pool: Executor | None = None,
    ) -> None:
        """`ec2` is direct mode's (`__main__.Regions`) or the starter's client
        (`zab.waker.starter_client`): both have `describe_instances` and `start_instances`, which
        reads the VM once more and refuses one no longer tagged as named (#1407). One waker
        serves one workshop; on the admin server, one per workshop share a process and a store
        (`states_key`).
        `opted_in` is the config's mtime (`since`); `pool`, the threads that wait for `ec2`
        (`call`), the event loop's own by default."""
        self.targets, self.ec2, self.store, self.organizers = targets, ec2, store, organizers
        self.unsaved = _UNSAVED.setdefault(store, {})
        self.pool = pool
        self.tag = {"Key": "workshop", "Value": workshop}
        self.states_key = states_key
        self.source = queues.BotQueues(targets, self.since, self.settled)
        self.states: dict[str, str] = {}
        self.locks = {t.instance: asyncio.Lock() for t in targets}
        self.refresh_lock = asyncio.Lock()
        self.refreshed = 0.0
        #: `refresh`'s reads, counted: the last one begun, and the last that was answered (#1639).
        self.begun = self.answered = 0
        self.missing: set[str] = set()
        self.rank = {t.bot.name: i for i, t in enumerate(targets)}
        self.bots: dict[str, set[str]] = {}
        for t in targets:
            self.bots.setdefault(t.instance, set()).add(t.bot.name)
        self.tasks: dict[str, asyncio.Task] = {}
        #: Per VM, by message ID: what was seen while the VM was or may have been stopped,
        #: until its wake is issued (each gets its ⏰) or a poll shows the VM up (dropped).
        self.waiting: dict[str, dict[int, Waiting]] = {}
        #: Per VM: the messages being acknowledged, which late copies still join, and the
        #: event that tells `acknowledge` one did.
        self.acking: dict[str, dict[int, Waiting]] = {}
        self.copied: dict[str, asyncio.Event] = {}
        self.done: dict[tuple[str, int], None] = {}
        #: Catch-up (#403). `opted_in`: when the config that lists these bots was written; per
        #: bot, the newest message it delivered (`seen`, at first its stored mark) and the mark
        #: last stored; per VM, the last time it was seen pending or running, or asked to start.
        self.opted_in = opted_in
        self.instance_of = {t.bot.name: t.instance for t in targets}
        self.seen = {n: m for n in self.instance_of if (m := self.stored_mark(n)) is not None}
        self.saved = dict(self.seen)
        self.up = observed(self.stored(states_key))
        #: Per bot, while its catch-up has not settled: the mark it started from, which the
        #: stored mark doesn't pass, so that a next run fetches what this one couldn't.
        self.held: dict[str, int | None] = {}
        #: The outcomes of one-user reads already logged, each with its configured ID (`said`,
        #: #1449): never a read's answer, which `owner` keeps no longer.
        self.said_ids: set[tuple[int, str]] = set()
        #: Per VM, the owner checks' reads that failed since one last passed, each logged once
        #: (`deferred`, #1449).
        self.failing: dict[str, set[str]] = {}
        #: The bots whose VM's tag says another row's (`theirs`), as of the last refresh. Two
        #: rows' entries may name one VM, one of them stale: each bot is judged on its own.
        self.strays: set[str] = set()
        #: Per VM, the `participant` tag that `strays` was judged by: set with it, in one step
        self.tags: dict[str, Any] = {}

    def save(self, key: str, value: Any) -> None:
        """Store `key`, or delete it (None). A write that the store doesn't take, as on a full disk,
        is kept in memory, where `stored` looks first: it stops no start and no alert, and repeats
        none (#1639). It is logged once a key, until one is stored."""
        try:
            self.store.delete(key) if value is None else self.store.set(key, value)
            self.unsaved.pop(key, None)
        except sqlite3.Error as exc:
            if key not in self.unsaved:
                LOG.warning("Waker store not written (%s): %s kept in memory",
                            type(exc).__name__, key)  # fmt: skip
            self.unsaved[key] = value

    def stored(self, key: str) -> Any:
        if key in self.unsaved:
            return self.unsaved[key]
        try:
            return self.store.get(key)
        except ValueError:  # not JSON: damaged
            return None

    def stored_mark(self, name: str) -> int | None:
        key = f"{MARK}{name}"
        if not self.store.rows("kv", key=key):
            return None
        if type(value := self.stored(key)) is int and value >= 0:
            return value
        LOG.warning("Ignoring a damaged catch-up mark for %s", name)
        return None

    def mark(self, name: str) -> int | None:
        """The newest message up to which every one `name` delivered was handled: before the
        oldest that still waits for its VM's wake, or for the next poll; and no further than
        where a catch-up that hasn't settled started (none, if it started without a mark)."""
        mark = self.seen.get(name)
        waiting = self.waiting.get(self.instance_of[name], {})
        if mark is not None and (held := [m for m, e in waiting.items() if name in e.bots]):
            mark = min(held) - 1
        if name in self.held:
            start = self.held[name]
            mark = start if start is None or mark is None else min(mark, start)
        return mark

    def checkpoint(self) -> None:
        """Store each bot's mark that moved. A lost write only makes the next catch-up longer."""
        try:
            for name in self.instance_of:
                if (mark := self.mark(name)) is not None and mark != self.saved.get(name):
                    self.store.set(f"{MARK}{name}", mark)
                    self.saved[name] = mark
        except Exception as exc:
            LOG.warning("Catch-up mark not stored (%s)", type(exc).__name__)

    def since(self, target: Target) -> tuple[int | None, float | None]:
        """Where `target`'s catch-up starts (`queues.catch_up`), at a registration: after its
        mark; else from the config's write, less `SKEW`: for a bot without a mark (newly opted
        in, as `forget` leaves a bot opted in again, or its mark damaged), or whose mark is past
        every message it can see. The stored mark is held there until `settled`."""
        name = target.bot.name
        self.held[name] = mark = self.mark(name)
        return mark, None if self.opted_in is None else self.opted_in - SKEW

    def settled(self, target: Target) -> None:
        """`target`'s catch-up is done, or given up: its mark may move on."""
        self.held.pop(target.bot.name, None)
        self.checkpoint()

    def cooling(self, instance: str) -> bool:
        """Whether a start was asked for less than a minute ago. A time in the future (a clock
        set back since) doesn't count, nor does a damaged one: neither may block every wake."""
        last = self.stored(f"wake:{instance}")
        return type(last) in (int, float) and 0 <= time.time() - last < 60

    async def call(self, ask: Callable[..., Any], **request: Any) -> Any:
        """EC2's answer, or the starter's, waited for in a thread of `pool`. The loop's own pool
        is for name lookups: behind the starts, which take turns of half a second, a new
        connection to Zulip would wait past its timeout (#918)."""
        return await asyncio.get_running_loop().run_in_executor(self.pool, partial(ask, **request))

    async def refresh(self, *, force: bool = False) -> None:
        """Read the VMs' states and tags: with `force`, by a read that began after this call.
        One read serves every caller that waited for it to begin, as wakes at once do (#1639);
        a call never takes the answer of a read under way when it came, which may be older than
        what its caller has just checked. A read that fails is raised, with the note `UNREAD`."""
        asked = self.begun
        async with self.refresh_lock:
            if force and self.answered > asked:
                return
            if not force and time.monotonic() - self.refreshed < 30:
                return
            self.begun += 1
            try:
                response = await self.call(
                    self.ec2.describe_instances,
                    Filters=[
                        {"Name": "tag:workshop", "Values": [self.tag["Value"]]},
                        {"Name": "instance-id", "Values": sorted(self.locks)},
                    ],
                )
            except Exception as exc:
                exc.add_note(UNREAD)
                raise
            slugs: dict[str, set[str | None]] = {}
            for t in self.targets:
                slugs.setdefault(t.instance, set()).add(t.slug)
            found = {
                i["InstanceId"]: i
                for r in response["Reservations"]
                for i in r["Instances"]
                if self.tag in i.get("Tags", [])
            }
            # a VM that is another row's now is started for none of these bots (#1407)
            strays = {
                t.bot.name: t
                for t in self.targets
                if t.instance in found
                and not theirs(found[t.instance]["Tags"], t.slug, len(slugs[t.instance]) == 1)
            }
            for slug, instance in sorted(
                {(str(t.slug), t.instance) for n, t in strays.items() if n not in self.strays}
            ):
                LOG.warning("Configured VM no longer %s's by its participant tag: %s, never "
                            "started for them; `!waker on %s` names the row's VM",
                            slug, instance, slug)  # fmt: skip
            self.strays = set(strays)
            self.tags = {n: participant(i["Tags"]) for n, i in found.items()}
            kept = {t.instance for t in self.targets if t.bot.name not in strays}
            self.states = {n: i["State"]["Name"] for n, i in found.items() if n in kept}
            missing = self.locks.keys() - self.states.keys()
            for instance in sorted(missing - self.missing - found.keys()):
                LOG.warning("Configured VM missing or untagged: %s", instance)
            self.missing = missing
            self.refreshed = time.monotonic()
            now = time.time()
            self.up.update((i, now) for i, state in self.states.items() if state in UP)
            up = {i: t for i, t in self.up.items() if i in self.locks}
            self.save(self.states_key, {"at": now, "states": self.states, "up": up})
            self.answered = self.begun  # one read at a time: the lock's

    def lost(self, target: Target) -> bool:
        """Whether `target`'s VM is gone, or another row's, as of the last refresh (#1407)."""
        gone = self.states.get(target.instance) in (None, "terminated")
        return gone or target.bot.name in self.strays

    async def owner(self, target: Target, uid: int) -> bool:
        """Whether `uid` may wake `target`'s VM, which is its row's (`strays`)."""
        return target.bot.name not in self.strays and await self.allows(target, uid)

    async def allows(self, target: Target, uid: int) -> bool:
        # A messages-only queue cannot invalidate an email lookup on realm_user:
        # resolve again before every proposed wake, including retries. Fail closed.
        ids = target.bot.allow_user_ids
        if ids and not target.bot.allow_emails and uid not in ids:
            return False  # a stranger to an entry that holds the ID: no request (#1449)
        me = await self.read(target, "users/me")
        if me.get("is_bot") is not True:
            return False
        if uid in ids:
            user = await self.known(target, uid)
            return user is not None and user["is_active"] and not user["is_bot"]
        users = (await self.read(target, "users"))["members"]
        user = next((u for u in users if u["user_id"] == uid), None)
        if user is None or uid not in allowed_users(target.bot, me.get("bot_owner_id"), users):
            return False
        if not booleans(user):  # Zulip sends both for every user: never read as active (#1449)
            self.said(uid, "GET /users gives no boolean is_active and is_bot: refused")
            return False
        return user["is_active"] and not user["is_bot"]

    async def read(self, target: Target, path: str) -> dict[str, Any]:
        """`GET path` for an owner check. An error is raised as it came, with the read as its
        last note, for `deferred`."""
        try:
            return await target.client.request("GET", path)
        except Exception as exc:
            exc.add_note(f"GET /{path}")
            raise

    def deferred(self, instance: str, exc: Exception) -> None:
        """An owner check that failed before any wake began: its message waits for the next
        poll. Each read that fails is logged once per VM until a check passes (#1449), by the
        error's kind and status, never its text."""
        read = (getattr(exc, "__notes__", None) or ["its answer"])[-1]
        failing = self.failing.setdefault(instance, set())
        if read not in failing:
            failing.add(read)
            LOG.warning("Owner check deferred to the next poll: %s failed (%s) (workshop=%s vm=%s)",
                        read, unavailable(exc), self.tag["Value"], instance)  # fmt: skip

    async def known(self, target: Target, uid: int) -> dict[str, Any] | None:
        """`uid`, an ID of `target`'s `allow_user_ids`, read from `GET /users/{uid}`: one user, not
        every one of the realm's, which hundreds of checks at once each held (#918), and one whom
        that list leaves out too (#1093, #1449). The read is the owner check's and kept no longer:
        a user deactivated since is refused at the next check. A transient failure (`transient`: a
        timeout, a 429, a 5xx) is raised, for the wake's retries (#1022). Any other, such
        as Zulip's `BAD_REQUEST` for an ID it doesn't know, an answer that isn't that user, or
        one whose `is_active` or `is_bot` isn't a boolean, is None: nobody is obeyed, and a
        missing `is_active` is never read as active. Each outcome is logged
        once per ID, by IDs alone (`said`)."""
        try:
            user = (await self.read(target, f"users/{uid}")).get("user")
        except ZulipError as exc:
            if transient(exc):
                raise
            why = f"{exc.code}, HTTP {exc.status}"
        else:
            if not isinstance(user, dict) or user.get("user_id") != uid:
                why = "another user's answer"
            elif not booleans(user):
                why = "no boolean is_active and is_bot"  # review of #1509, N1: fail closed
            else:
                return user
        self.said(uid, f"GET /users/{uid} ({why}): refused")
        return None

    def said(self, uid: int, outcome: str) -> None:
        """The owner check's line for `uid` and `outcome`, once in the waker's run (#1449), not per
        message, whatever came between (Codex round 1 on #1509: outcomes that alternate)."""
        if (uid, outcome) in self.said_ids:
            return
        self.said_ids.add((uid, outcome))
        LOG.warning("Owner check: user %d: %s (workshop=%s)", uid, outcome, self.tag["Value"])

    async def message(self, target: Target, message: dict, flags: Iterable[str] = ()) -> None:
        """One bot's copy of a message, live or caught up (#403); `flags` are its queue's,
        `mentioned` for that bot. The bot's mark is stored after it, whatever happened."""
        name = target.bot.name
        self.seen[name] = max(self.seen.get(name, message["id"]), message["id"])
        try:
            await self.consider(target, message, flags)
        finally:
            self.checkpoint()

    async def consider(self, target: Target, message: dict, flags: Iterable[str]) -> None:
        instance, mid = target.instance, message["id"]
        if (instance, mid) in self.done:
            if late := self.acking.get(instance, {}).get(mid):  # in time to pick its bot
                late.bots.setdefault(target.bot.name, (target, named(target, message, flags)))
                if copied := self.copied.get(instance):
                    copied.set()
            return
        sent = message.get("timestamp")
        if target.bot.name in self.strays:  # apart from the row whose VM it is
            # before the stale check: the bridge that is up there is another row's (#1407)
            stray = Waiting.of(message)
            stray.bots[target.bot.name] = (target, False)
            await self.tell_gone([stray])
            return
        if type(sent) in (int, float) and sent + 1 + SKEW < self.up.get(instance, -math.inf):
            # Stale (#403): the VM was seen up after it was sent, so its bridge has it. The
            # margin is Zulip's whole second and `SKEW`: a live message never counts as stale.
            return
        waiting = self.waiting.setdefault(instance, {})
        entry = waiting.get(mid)
        first = entry is None
        if entry is None:
            entry = waiting[mid] = Waiting.of(message, self.states.get(instance))
            if len(waiting) > HOLD:
                # Drop the oldest message of the sender with the most, so that another
                # sender's flood never pushes out the owner's.
                counts = Counter(e.sender_id for e in waiting.values())
                noisy = max(counts, key=counts.__getitem__)
                waiting.pop(next(m for m, e in waiting.items() if e.sender_id == noisy))
        entry.bots[target.bot.name] = (target, named(target, message, flags))
        if not first or instance in self.tasks:
            return  # the other bot's copy, or a message that joins the wake in flight
        if self.states.get(instance) not in ("stopped", "stopping"):
            # A shutdown can begin between the cached observation and this event: the
            # message waits for the next poll (`reconsider`).
            return
        try:
            if not await self.trigger(instance, entry):
                waiting.pop(mid, None)
        except Exception as exc:
            self.deferred(instance, exc)

    async def trigger(
        self,
        instance: str,
        entry: Waiting,
        denied: set[tuple[str, int]] | None = None,
        failed: dict[str, Exception] | None = None,
    ) -> bool:
        """Start the VM's wake for `entry` if a bot that saw it allows its sender, the bots
        that answer for it first; False when none does, or not yet. `denied` remembers the
        refusals across calls, and `failed` the bots whose check raised an error, which aren't
        asked again (#1449): another bot's check may pass, a 429 being one bot's own (#1407). When
        none allows the sender and one failed, its error is raised. A copy that merges during a
        check is checked too. The cooldown comes first, without a Zulip call, and unlogged, as an
        owner refusal is: the failed start that began it has its line, and a cooldown that begins
        during the owner check is logged by `wake`, after its own (#1017)."""
        if self.cooling(instance):
            return False
        denied = set() if denied is None else denied
        failed = {} if failed is None else failed
        while True:
            names = [t.bot.name for t in self.candidates(entry)] + self.ranked(entry)
            left = (n for n in names if (n, entry.sender_id) not in denied and n not in failed)
            if (name := next(left, None)) is None:
                if (n := next((n for n in names if n in failed), None)) is not None:
                    raise failed[n]
                return False
            target = entry.bots[name][0]
            try:
                allowed = await self.owner(target, entry.sender_id)
            except Exception as exc:
                failed[name] = exc
                continue
            if allowed:
                self.failing.pop(instance, None)  # Zulip answers: a later failure is said again
                break
            denied.add((name, entry.sender_id))
        # No awaits between this check and the assignment: both bots share one VM.
        if instance not in self.tasks:
            self.tasks[instance] = asyncio.create_task(self.wake(target, entry))
        return True

    def fields(self, instance: str, bot: str, entry: Waiting) -> str:
        """The wake log's fields (#1017), IDs only, never the message's text: the workshop, the
        VM, the bot whose owner check let the message count, the message and its sender; `why`
        it counts (`why`), by the copies the waker had when the line is written: a start
        doesn't wait for the other bot's copy, so a mention of the bot whose copy hadn't come
        reads `channel`; the VM's state in the waker's cache when its first copy came (`seen`:
        `stopped` or `stopping`, the VM was down then; another, the message was kept for a poll
        that showed the VM stopping or stopped, SPEC §13.4.1); `via`, `live` or `catch-up`
        (§13.4.3); and its `age`, by Zulip's send time and this host's clock."""
        age = "?" if entry.sent is None else f"{max(0.0, time.time() - entry.sent):.0f}s"
        return (
            f"workshop={self.tag['Value']} vm={instance} bot={bot} message={entry.id} "
            f"sender={entry.sender_id} why={why(entry)} seen={entry.seen} "
            f"via={'catch-up' if entry.caught else 'live'} age={age}"
        )

    def ranked(self, entry: Waiting) -> list[str]:
        """The bots that saw `entry`, in the configuration's order."""
        return sorted(entry.bots, key=lambda name: (self.rank.get(name, len(self.rank)), name))

    def addressees(self, entry: Waiting) -> list[str]:
        """The bots that saw `entry` and answer for it as the bridge routes it, in the
        configuration's order: the bots it names, by a completed mention or a typed one; else,
        in a channel, each of them, as a message that names no bot goes to each of the VM's
        bots (SPEC §4.5 rule 6.2, #713). A DM without a mention: none."""
        names = self.ranked(entry)
        if mentioned := [name for name in names if entry.bots[name][1]]:
            return mentioned
        return names if entry.type == "stream" else []

    def candidates(self, entry: Waiting) -> list[Target]:
        """Its `addressees`, else every bot that saw it, in the configuration's order. A channel
        message gets a ⏰ from each of its addressees that allows the sender (`acknowledge`); a
        DM, one notice, from the first candidate that does."""
        names = self.addressees(entry) or self.ranked(entry)
        return [entry.bots[name][0] for name in names]

    async def notify(self, target: Target, endpoint: str = "messages", **params: Any) -> bool:
        """Post a notice. False when Zulip refused it: surely not posted. A failure without
        Zulip's answer (`transient`) may have landed."""
        from zab.zulip.poster import Poster

        poster = Poster(target.client)
        try:
            await poster.call(lambda: target.client.request("POST", endpoint, **params))
            return True
        except Exception as exc:
            LOG.warning("Wake notice failed (%s)", type(exc).__name__)
            return not isinstance(exc, ZulipError) or transient(exc)
        finally:
            await poster.close()

    async def ready(self, target: Target, trigger: Waiting, line: Callable[[], str]) -> bool:
        """Whether `target`'s VM may be started for `trigger` now: stopped at a fresh refresh,
        after up to five minutes of `stopping`, and the owner check passed. Else False, the
        reason logged, `Wake not started:`. While Zulip is unavailable (`transient`), the check
        is tried again, from the refresh, until the bound, `OUTAGE` seconds after its first
        failure (#1022). Each wait leaves the try after it at least `ROOM` seconds before the
        bound, and a try's owner check is cut off at the bound. The wake is given up when no
        wait can, when the bot's request budget would hold a try past the bound (a 429's
        `Retry-After`), or at the bound. The messages keep waiting meanwhile, and those that
        come join them, as `self.tasks` holds the wake. A refusal, a 4xx included, still ends
        it at once (SPEC §13.4.1)."""
        until: float | None = None  # the outage's end: its first failure, plus `OUTAGE`
        cause = ""  # its latest error, as the log says it (`unavailable`)

        def gave_up() -> bool:
            LOG.warning("Wake not started: %s (Zulip unavailable: %s)", line(), cause)
            return False

        tries = 0
        while True:
            if until is not None:
                left = until - time.monotonic()
                if left <= 0 or target.client.budget.delay() >= left:
                    return gave_up()
            await self.refresh(force=True)
            # Keep the triggering message while an idle shutdown finishes.
            deadline = time.monotonic() + 300
            while self.states.get(target.instance) == "stopping":
                if time.monotonic() >= deadline:
                    reason = "VM still stopping after five minutes"
                    LOG.warning("Wake not started: %s (%s)", line(), reason)
                    return False
                await asyncio.sleep(10)
                await self.refresh(force=True)
            if self.lost(target):
                LOG.info("Wake not started: %s (VM gone or another's)", line())
                await self.tell_gone([trigger, *self.waiting.get(target.instance, {}).values()])
                return False
            if (state := self.states.get(target.instance)) != "stopped":
                LOG.info("Wake not started: %s (VM %s)", line(), state)
                return False
            bound = asyncio.timeout(None if until is None else until - time.monotonic())
            try:
                async with bound:
                    allowed = await self.owner(target, trigger.sender_id)
            except TimeoutError:
                if not bound.expired():
                    raise  # not the outage's bound
                return gave_up()
            except Exception as exc:
                if not transient(exc):
                    raise
                now, cause = time.monotonic(), unavailable(exc)
                until = now + OUTAGE if until is None else until
                wait = min(60.0, BACKOFF * 2**tries, until - ROOM - now)
                if wait <= 0:  # no room for a try after it
                    return gave_up()
                if not tries:
                    LOG.info("Wake delayed: %s (Zulip unavailable: %s)", line(), cause)
                await asyncio.sleep(wait)
                tries += 1
                continue
            if allowed:
                # The waker's last read: nothing is awaited after it. The start reads the VM
                # again, for itself, and compares the tag (`Regions`, the starter).
                await self.refresh(force=True)
                if self.lost(target) or self.states.get(target.instance) != "stopped":
                    continue  # changed during the check: from the top, which says how
                return True
            LOG.info("Wake not started: %s (owner check refused)", line())
            return False

    async def wake(self, target: Target, trigger: Waiting) -> None:
        """Start `target`'s VM for `trigger`, which `target`'s owner check let count. Each
        start request is logged after it, `Wake start:` with its result (`ok`, or the error
        code of a refusal or a failure), and so is a wake given up before one, `Wake not
        started:` with the reason (#1017); a wait for Zulip (`ready`, #1022), `Wake delayed:`,
        at its first failure."""
        issued = unread = False
        refused = ""  # the code of a start that no try follows, for the organizers
        codes: list[str] = []  # its failed starts', each one of `RETRIED`

        def line() -> str:
            return self.fields(target.instance, target.bot.name, trigger)

        try:
            async with self.locks[target.instance]:
                for attempt in range(3):
                    if attempt:
                        await asyncio.sleep(60 * 2 ** (attempt - 1))
                    if not await self.ready(target, trigger, line):
                        return
                    key = f"wake:{target.instance}"
                    if self.cooling(target.instance):
                        LOG.info("Wake not started: %s (a start under a minute ago)", line())
                        return
                    # Save before the AWS call, including failures, across restarts.
                    self.save(key, time.time())
                    # No awaits since `ready` found the VM theirs: this is the tag it was by.
                    tag = self.tags.get(target.instance)
                    start = partial(self.ec2.start_instances, participant=tag)
                    try:
                        await self.call(start, InstanceIds=[target.instance])
                    except Exception as exc:
                        LOG.info("Wake start: %s result=%s", line(), error_code(exc))
                        if error_code(exc) in AGAIN:
                            self.save(key, None)
                            unread = True  # its messages wait, as when EC2 can't be read
                            return
                        if error_code(exc) in REFUSED or unanswered(exc):
                            # no start was made: no cooldown, which would drop what `drop` keeps
                            self.save(key, None)
                        if error_code(exc) not in RETRIED:
                            # Refused as gone or retagged since the refresh, say: then tell them.
                            await self.refresh(force=True)
                            waiting = self.waiting.get(target.instance, {})
                            await self.tell_gone([trigger, *waiting.values()])
                            if error_code(exc) not in REFUSED and not unanswered(exc):
                                refused = error_code(exc)
                            raise
                        codes.append(error_code(exc))
                        if attempt < 2:
                            continue  # from `ready`, a minute or two later
                        await self.notify(
                            target,
                            type="private",
                            to=[trigger.sender_id],
                            content=FAILED,
                        )
                        await self.notify(
                            target,
                            type="stream",
                            to=self.organizers,
                            topic="VM wake failures",
                            content=FAILED_ALERT.format(
                                instance=target.instance, codes=", ".join(codes)
                            ),
                        )
                        return
                    LOG.info("Wake start: %s result=ok", line())
                    self.states[target.instance] = "pending"
                    self.up[target.instance] = time.time()
                    # No awaits from here to `acking`: a message first seen after this point
                    # waits as for a running VM, and the bridge's 👀 answers it.
                    issued = True
                    batch = self.waiting.pop(target.instance, {})
                    batch.setdefault(trigger.id, trigger)
                    for mid in batch:
                        self.done[(target.instance, mid)] = None
                    while len(self.done) > DONE:
                        self.done.pop(next(iter(self.done)))
                    self.acking[target.instance] = batch
                    await self.acknowledge(target, trigger, batch)
                    return
        except asyncio.CancelledError:
            # The run ends (new config, SIGTERM). Without a cooldown, the next run, which catches up
            # on the message, asks again (#1639): for a start that waited for a thread or between
            # two tries, a first or a next one; for one under way, only if the VM is still stopped.
            if not issued:
                self.save(f"wake:{target.instance}", None)
            raise
        except Exception as exc:  # never Zulip contents: the exception's class and the IDs
            LOG.warning("Wake failed (%s): %s", type(exc).__name__, line())
            unread = unanswered(exc)
        finally:
            self.tasks.pop(target.instance, None)
            self.acking.pop(target.instance, None)
            self.copied.pop(target.instance, None)
            if unread:  # nobody was refused: they wait for the next poll that reads EC2 (#1407)
                for entry in self.waiting.get(target.instance, {}).values():
                    entry.kept = True
            elif not issued:  # no wake: the messages that waited for it are dropped
                self.drop(target)
        if refused:  # once the wake is over, so that the next message's doesn't wait for Zulip
            await self.tell_refused(target, refused)

    def drop(self, target: Target) -> None:
        """Drop the messages that waited for `target`'s wake, which ended without a start; but
        when it ended because the VM is another row's now, not that row's: theirs wait for the
        next poll, as this wake was never for them (#1407)."""
        waiting = self.waiting.pop(target.instance, {})
        if self.lost(target):
            kept = {
                mid: entry
                for mid, entry in waiting.items()
                if any(not self.lost(t) for t, _ in entry.bots.values())
            }
            if kept:
                self.waiting[target.instance] = kept

    async def acknowledge(
        self, target: Target, trigger: Waiting, batch: dict[int, Waiting]
    ) -> None:
        """After the start request: on each channel message that waited for it, a ⏰ from each
        of its `addressees` that allows the sender, as each bot's bridge adds its 👀 (the bots
        it names, else each of them); and one "Starting" DM for the DMs (the trigger's sender
        was checked just before the start). The ⏰s wait up to `GRACE` seconds for every bot's
        copy of the channel messages, whatever order the queues delivered them in; the start
        doesn't wait. Each message is acknowledged once, by distinct bots: no bot adds two ⏰s
        to one message, and a copy that arrives after its ⏰s adds none (`done`)."""
        bots = self.bots.get(target.instance, set()) - self.strays
        copied = self.copied[target.instance] = asyncio.Event()
        deadline = time.monotonic() + GRACE
        while any(not bots <= e.bots.keys() for e in batch.values() if e.type == "stream"):
            if (left := deadline - time.monotonic()) <= 0:
                break
            copied.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(copied.wait(), left)
        allowed = {(target.bot.name, trigger.sender_id): True}
        noticed = False
        for entry in sorted(batch.values(), key=lambda e: e.id):
            # A channel message's `candidates` are its addressees: each answers. A DM gets one
            # notice.
            each = entry.type == "stream"
            chosen: list[Target] = []
            for candidate in self.candidates(entry):
                key = (candidate.bot.name, entry.sender_id)
                if key not in allowed:
                    try:
                        allowed[key] = await self.owner(candidate, entry.sender_id)
                    except Exception as exc:
                        LOG.warning("Wake notice authorization failed (%s)", type(exc).__name__)
                        allowed[key] = False
                if allowed[key]:
                    chosen.append(candidate)
                    if not each:
                        break
            if not chosen:
                continue
            if entry.type == "private":
                if not noticed:
                    noticed = True
                    await self.notify(
                        chosen[0], type="private", to=[entry.sender_id], content=STARTING
                    )
                continue
            for bot in chosen:
                await self.notify(
                    bot,
                    f"messages/{entry.id}/reactions",
                    emoji_name="alarm_clock",
                    emoji_code="23f0",
                    reaction_type="unicode_emoji",
                )

    async def listen(self, target: Target) -> None:
        await self.source.listen(target, self.message)

    async def reconsider(self) -> None:
        """After each poll: a VM that shows stopped or stopping now wakes for the messages that
        waited while the cache said otherwise; for a VM that is up they are dropped. Only the
        messages seen before this pass count: one that arrives while it awaits owner checks
        waits for the next poll, which has seen its VM since. A VM that is gone or another's
        starts for nobody, and its owner is told (`tell_gone`). A bot whose check fails isn't
        asked again in the pass: the VM's other messages would each cost the same requests, to
        fail as well (#1449). A message that a wake left waiting (`kept`) is given up once it is
        older than a catch-up goes back, as a restart would give it up (#1639)."""
        seen = {instance: list(waiting) for instance, waiting in self.waiting.items()}
        for instance, mids in seen.items():
            waiting = self.waiting.get(instance)  # a wake may have taken them meanwhile
            if waiting is None or instance in self.tasks:
                continue  # they join the wake in flight
            await self.tell_gone([e for m in mids if (e := waiting.get(m))])
            if self.waiting.get(instance) is not waiting or instance in self.tasks:
                continue  # a wake began meanwhile
            if self.states.get(instance) not in ("stopped", "stopping"):
                for mid in mids:
                    waiting.pop(mid, None)
                if not waiting:
                    del self.waiting[instance]
                continue
            floor = time.time() - queues.OLDEST
            held = [(m, e) for m in mids if (e := waiting.get(m)) and e.kept]
            late = [m for m, e in held if e.sent is not None and e.sent < floor]
            for mid in late:
                del waiting[mid]
            if late:
                LOG.warning("Wake not started: workshop=%s vm=%s messages=%d (given up: sent over "
                            "%.0f minutes ago)", self.tag["Value"], instance,
                            len(late), queues.OLDEST / 60)  # fmt: skip
            denied: set[tuple[str, int]] = set()
            failed: dict[str, Exception] = {}
            for mid in mids:  # oldest first
                if instance in self.tasks or self.waiting.get(instance) is not waiting:
                    break
                if (entry := waiting.get(mid)) is None:
                    continue
                try:
                    if not await self.trigger(instance, entry, denied, failed):
                        waiting.pop(mid, None)
                except Exception as exc:
                    self.deferred(instance, exc)

    async def tell_gone(self, entries: list[Waiting]) -> None:
        """For the bots of `entries` whose VM is gone or another row's (`lost`, #1407): the
        participant, once they write, is told in a DM what to ask for, and the organizers'
        channel what to send, at most once in `TELL` seconds a row and VM. A sender whom the bot
        doesn't allow is told nothing. Best effort: a check that fails, or both notices refused by
        Zulip, leaves it to the next message."""
        pairs = {
            (t.bot.name, e.sender_id): t for e in entries for t in self.candidates(e)
            if self.lost(t)
        }  # fmt: skip
        for (_, uid), target in pairs.items():
            instance, slug = target.instance, target.slug or "<slug>"
            key = f"gone:{instance}:{slug}"
            if self.told(key):
                continue
            try:
                allowed = await self.allows(target, uid)
            except Exception as exc:
                LOG.warning(
                    "VM %s is not %s's now; not told (%s)", instance, slug, unavailable(exc)
                )
                continue
            if not allowed or self.told(key):  # by the other bot's copy meanwhile
                continue
            self.save(key, time.time())
            told = await self.notify(
                target, type="private", to=[uid], content=GONE.format(slug=slug)
            )
            alerted = await self.notify(
                target, type="stream", to=self.organizers, topic="VM wake failures",
                content=GONE_ALERT.format(instance=instance, slug=slug),
            )  # fmt: skip
            if not told and not alerted:
                self.save(key, None)  # nobody knows yet

    async def tell_refused(self, target: Target, code: str) -> None:
        """`target`'s VM, still stopped and the row's after a start that failed with `code`, which
        no try follows: the organizers' channel is told, at most once in `TELL` seconds a VM
        (#1746). Best effort, as `tell_gone`: recorded first, and again only if Zulip refused it."""
        instance, key = target.instance, f"refused:{target.instance}"
        if self.states.get(instance) != "stopped" or self.lost(target) or self.told(key):
            return
        self.save(key, time.time())
        content = REFUSED_ALERT.format(instance=instance, slug=target.slug or "<slug>", code=code)
        self.tasks[key] = asyncio.current_task()  # the exit's to cancel, and no wake's
        try:
            if not await self.notify(target, type="stream", to=self.organizers,
                                     topic="VM wake failures", content=content):  # fmt: skip
                self.save(key, None)
        finally:
            del self.tasks[key]

    def told(self, key: str) -> bool:
        last = self.stored(key)
        return type(last) in (int, float) and 0 <= time.time() - last < TELL

    async def poll(self) -> None:
        """A poll's read. One that fails is noted in the states snapshot, which any read that works
        replaces: until then `ready_at` stays where it is (`__main__.ready`, #1746). A wake's
        isn't: where a failed poll's next read comes in 30 s, a slow Zulip may hold up the one
        after a wake's for minutes."""
        try:
            await self.refresh(force=True)
        except Exception:
            if isinstance(last := self.stored(self.states_key), dict):
                self.save(self.states_key, last | {UNREAD: True})
            raise

    async def poll_states(self) -> None:
        while True:
            try:
                await self.poll()
                await self.reconsider()
                self.checkpoint()  # the marks the pass moved
            except Exception as exc:
                LOG.warning("Waker state refresh failed (%s)", type(exc).__name__)
            await asyncio.sleep(30)

    async def run(self) -> None:
        try:
            await self.refresh(force=True)
            async with asyncio.TaskGroup() as group:
                group.create_task(self.poll_states())
                group.create_task(self.source.run(self.message))
        finally:
            tasks = list(self.tasks.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for target in self.targets:
                await target.client.close()


def booleans(user: dict[str, Any]) -> bool:
    """Zulip's user object says whether it is active and a bot, in so many words."""
    return type(user.get("is_active")) is bool and type(user.get("is_bot")) is bool


def observed(snapshot: Any) -> dict[str, float]:
    """Per VM, the last time it was seen pending or running, from the states snapshot that
    `Waker.refresh` stores: its `up`, and its `states` at its `at` (a snapshot stored before
    #403 has only those). Anything damaged counts as not seen, and so does a time in the future
    (a clock set back since): as now, it would make every message stale, a VM long stopped
    included, until the VM is seen up again."""
    if not isinstance(snapshot, dict):
        return {}
    now = time.time()

    def when(t: Any) -> float | None:
        return float(t) if type(t) in (int, float) and math.isfinite(t) and t <= now else None

    up = snapshot.get("up")
    seen = (
        {i: t for i, v in up.items() if (t := when(v)) is not None} if isinstance(up, dict) else {}
    )
    states, at = snapshot.get("states"), when(snapshot.get("at"))
    if isinstance(states, dict) and at is not None:
        for instance, state in states.items():
            if state in UP:
                seen[instance] = max(seen.get(instance, at), at)
    return seen


def forget(store: Store, bots: set[str], snapshots: set[str] | None = None) -> None:
    """At the waker's start (`waker run`): drop the catch-up marks of bots its config doesn't
    list, so that a bot opted in again catches up from the config's write, never from its mark
    of before the opt-out, and a bot name used again starts afresh (#403). In starter mode,
    `snapshots` are the states and ready keys of the workshops it lists: the others' go too."""
    keys = [r[0] for r in store.db.execute("SELECT key FROM kv WHERE substr(key, 1, 6) = 'waker_'")]
    with store.transaction():
        for key in keys:
            if key.startswith(MARK) and key.removeprefix(MARK) not in bots:
                store.delete(key)
            elif snapshots is not None and key.startswith((STATES, READY)) and key not in snapshots:
                store.delete(key)

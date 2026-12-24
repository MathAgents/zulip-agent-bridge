"""Where the waker's messages come from (docs/ADMIN.md §11.4).

Today one Zulip event queue per opted-in bot, all long-polled by one process: 36 queues for the
18 kept VMs, and a risk at about 2,000 bots (§11.4, V14). Whatever replaces it (outgoing
webhooks, one queue per workshop) needs to change only this module: the waker takes every
message through `deliver(target, message, flags)`, each bot's copy with that bot's queue flags
(`mentioned` picks the bot that answers, SPEC §13.4).

**Catch-up** (#403). A queue sees only what is sent after its registration, so a waker that
restarts (each config change, a deploy, a reboot) or registers again (Zulip dropped the queue)
would never see what was sent in between. At each registration the waker says (`since`) where
the bot's catch-up starts: after a message ID, or from a time. Then the bot's messages since
then, but for those too old, go through `deliver`, oldest first, as live
ones do. Registration comes first, so nothing falls between the two; a message both fetched and
queued is delivered once. A fetch that fails is tried again between the queue's polls,
`CATCH_UP_TRIES` times in all, `CATCH_UP_RETRY` seconds apart and doubling; then the waker is
told (`settled`), and until then it holds the bot's mark.

**Too old** (#918) is a message sent over `CATCH_UP_AGE` seconds before its bot stopped listening
(this start, or the last poll that Zulip answered), or over `OLDEST` before its catch-up, which the
turns of 1,000 bots (below) put off by minutes. What is left out so is logged, by its count.

**A page at a time** (#717). Fetching each bot's newest `CATCH_UP` messages, all bots at once,
took the waker past 1 GB at a start after two workshop days (Nov 1): Zulip returns each message
with its whole edit history, every earlier version and its HTML, and the bridge edited a turn's
status message every 10 seconds before #754. So the catch-up (`recent`):
- **asks nothing** when the registration's `max_message_id`, the newest message the bot has
  received, is its mark;
- **walks back** from the newest message, `PAGE` at a time, to its mark, or to the first message
  sent before its floor (what is too old, or the time it starts from, without a usable mark:
  none, or one past `max_message_id`), the newest `CATCH_UP` at most;
- **keeps of each page** only what it may deliver, and of each such message only what the waker
  reads (`kept`: `KEPT`, no text, no edit history, and the kinds its typed mentions name,
  `typed`, read from the text before it goes), and lets the page go before it asks for the
  next; then delivers them, oldest first;
- **never fetches the VM's own bots' messages** (`Senders`): the owner check refuses a bot, so
  they wake nothing, and they are the heavy ones. A negated `sender` narrow leaves them out; if
  Zulip refuses it (`BAD_NARROW`), the catch-up asks without it and leaves them out itself.

**A few at a time** (#717). The registrations and catch-ups of every bot of the process, every
workshop's, take turns: at most `AT_ONCE` run at once (`gate`), each catch-up's deliveries
included, each turn, registration and catch-up together, bounded by `TURN` seconds, so that a
request that hangs holds a turn no longer.
Each turn's time is logged, and each workshop's whole start's.

**After a failure** (#918) a bot's next poll takes a turn too, with its deliveries: when Zulip is
back, every queue it kept has its messages at once. That poll asks Zulip not to wait for an event,
so it holds its turn only while it brings some, or for `PROBE` seconds without an answer. While it
fails, a catch-up that is due is tried after it, uncounted: Zulip may answer for messages while it
fails for events, or be away for longer than the counted tries last. Each failure in a row doubles
the wait for the next try, from a second to `RETRY_MAX`, and the log speaks of an outage by
workshop, not by bot or by try (`Outage`).
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING, Any

from zab.core.addressing import typed_kinds, visible_text
from zab.zulip.client import ZulipError, transient

if TYPE_CHECKING:
    from zab.waker.service import Target

LOG = logging.getLogger("zab.waker")
Deliver = Callable[["Target", dict, list[str]], Awaitable[None]]
#: Where a bot's catch-up starts: after a message ID, else from a time; (None, None): none.
Where = tuple[int | None, float | None]
Since = Callable[["Target"], Where]
Settled = Callable[["Target"], None]
#: The catch-up's bounds: messages per bot (no more than the waker holds per VM,
#: `service.HOLD`), and the seconds that make one too old (module doc). The wake monitor matches a
#: start to a message sent up to 10 minutes before it (`zab.admin.wakes.WINDOW`): `OLDEST` leaves
#: a minute of them for the wake. One that takes longer, for a start that EC2 refuses or fails and
#: that is tried again (`service.RETRIED`), a VM still stopping, or its turn among hundreds of
#: starts, alerts as unmatched. Idle stop can't have stopped, that soon, a VM that took the message
#: in for its agents (`workshop/admin/idle_stop.py`, `MIN_MINUTES`).
CATCH_UP, CATCH_UP_AGE, OLDEST = 100, 300.0, 540.0
CATCH_UP_TRIES, CATCH_UP_RETRY = 4, 5.0
#: Messages per request of a catch-up (#717): what one bot holds of Zulip's answer at a time.
PAGE = 10
#: What a caught-up message keeps: what the waker reads of it (`service.Waker.consider`), and
#: `typed` (`kept`).
KEPT = ("id", "sender_id", "type", "stream_id", "subject", "timestamp", "flags")
#: Registrations and catch-ups at once, in the whole process, and seconds each may take (#717).
AT_ONCE, TURN = 8, 30.0
#: Seconds between a bot's tries while Zulip fails them, at most; and for the answer to the first
#: poll after a failure, which asks Zulip not to wait: polls that hang would keep the turns.
RETRY_MAX, PROBE = 30.0, 10.0
_GATES: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    weakref.WeakKeyDictionary()
)


def kept(message: dict) -> dict:
    """What a catch-up keeps of `message`: its `KEPT` fields, and `typed`, the kinds that its
    typed mentions name (`@claude`, `@codex`, which Zulip doesn't flag: `service.named`, #713),
    sorted, read from its text, which goes. At most one short string per kind (`KINDS`, two) a
    message, whatever its text (Codex round 6 on #727, after #713)."""
    out = {key: message[key] for key in KEPT if key in message}
    text = message.get("content")
    named = isinstance(text, str) and "@" in text  # no `@`, no typed mention: no scan
    out["typed"] = sorted(typed_kinds(visible_text(text))) if named else []
    return out


def gate() -> asyncio.Semaphore:
    """The process's turns (module doc): one semaphore per event loop, shared by every
    workshop's bots."""
    loop = asyncio.get_running_loop()
    if (turns := _GATES.get(loop)) is None:
        turns = _GATES[loop] = asyncio.Semaphore(AT_ONCE)
    return turns


class Senders:
    """Whose messages a catch-up leaves out (module doc), by address: Zulip, through a negated
    `sender` narrow, until it refuses one (`narrow` false from then on); else the catch-up."""

    def __init__(self, emails: Iterable[str] = ()) -> None:
        self.emails = sorted(set(emails))
        self.narrow = bool(self.emails)

    def keeps(self, message: dict) -> bool:
        return message.get("sender_email") not in self.emails


class Outage:
    """What the log says of the times that Zulip fails a workshop's bots: each kind of failure
    once, from the first bot that fails until each that failed is answered again, and then that
    they are. It says nothing of a bot whose poll still hangs, which hasn't failed yet: if that
    one times out later, both lines come again (#1639). A refusal is the bot's own, such as its
    key's: it is said for each."""

    def __init__(self) -> None:
        self.failing: set[str] = set()
        self.said: set[str] = set()
        self.refused: dict[str, str] = {}

    def failed(self, target: Target, exc: Exception) -> None:
        name = target.bot.name
        if not isinstance(exc, ZulipError):
            why = f"Waker listener retry ({type(exc).__name__})"
        elif transient(exc) or exc.code == "BAD_EVENT_QUEUE_ID":
            why = f"Waker Zulip error ({exc.code})"
        else:
            why = f"Waker Zulip error ({exc.code}) for {name}"
            if self.refused.get(name) != why:
                LOG.warning("%s: refused, tried again until it passes", why)
            self.passed(name)
            self.refused[name] = why
            return
        self.failing.add(name)
        if why not in self.said:
            LOG.warning("%s: tried again until it passes, said once", why)
            self.said.add(why)

    def passed(self, name: str) -> None:
        """`name` is answered, or refused, which is an answer too."""
        self.refused.pop(name, None)
        if name in self.failing:
            self.failing.discard(name)
            if not self.failing:
                LOG.info("Waker: Zulip answers again each of the workshop's bots that had failed")
                self.said.clear()


class BotQueues:
    """One event queue per bot, registered again when Zulip drops it (#295)."""

    def __init__(
        self, targets: list[Target], since: Since | None = None, settled: Settled | None = None
    ) -> None:
        self.targets, self.since, self.settled = targets, since, settled
        self.began, self.starting = 0.0, set()  # since `run`: the bots not settled yet
        self.outage = Outage()
        #: When the bots stopped listening: this start, before its first read of EC2, or earlier
        #: (`__main__.supervise`).
        self.behind = time.time()

    def senders(self, target: Target) -> list[str]:
        """Whose messages `target`'s catch-up leaves out: its VM's bots, itself included."""
        vm = [t for t in self.targets if t.instance == target.instance]
        return sorted({e for t in vm if isinstance(e := getattr(t.client, "email", None), str)})

    def done(self, target: Target) -> None:
        """`settled`, and once every bot has settled since `run`, the start's time."""
        if self.settled is not None:
            self.settled(target)
        if target.bot.name in self.starting:
            self.starting.discard(target.bot.name)
            if not self.starting:
                took = time.monotonic() - self.began
                LOG.info("Waker start: %d bots caught up in %.1f s", len(self.targets), took)

    async def listen(self, target: Target, deliver: Deliver) -> None:
        senders = Senders(self.senders(target))
        await listen(target, deliver, self.since, self.done, senders, self.outage, self.behind)

    async def run(self, deliver: Deliver) -> None:
        self.began, self.starting = time.monotonic(), {t.bot.name for t in self.targets}
        async with asyncio.TaskGroup() as group:
            for target in self.targets:
                group.create_task(self.listen(target, deliver))


class Feed:
    """One registration: its queue and the newest message the bot had then (`newest`, Zulip's
    `max_message_id`, None if it didn't say); its catch-up while due (`where`), with its tries;
    and the IDs the catch-up delivered, with, until it settles, those the queue delivered."""

    def __init__(self, queue: dict, where: Where) -> None:
        self.id, self.last = queue["queue_id"], queue["last_event_id"]
        newest = queue.get("max_message_id")
        self.newest: int | None = newest if type(newest) is int else None
        self.where: Where | None = None if where == (None, None) else where
        self.caught: set[int] = set()
        self.tries, self.due = 0, 0.0


async def fetch(target: Target, senders: Senders, **params: Any) -> list[dict]:
    """`GET /messages` for `target`, oldest first, without `senders`' messages while Zulip takes
    the narrow; once it refuses it, the whole page."""
    if senders.narrow:
        narrow = [{"operator": "sender", "operand": e, "negated": True} for e in senders.emails]
        try:
            result = await target.client.request(
                "GET", "messages", apply_markdown=False, narrow=narrow, **params
            )
            return sorted(result["messages"], key=lambda m: m["id"])
        except ZulipError as exc:
            if exc.code != "BAD_NARROW":
                raise
            LOG.warning("Waker catch-up narrow refused for %s: filtered here", target.bot.name)
            senders.narrow = False
    result = await target.client.request("GET", "messages", apply_markdown=False, **params)
    return sorted(result["messages"], key=lambda m: m["id"])


async def recent(
    target: Target, senders: Senders, after: int | None, floor: float, start: float = 0.0
) -> list[dict]:
    """What a catch-up delivers (module doc): `target`'s messages after `after` (a mark, or
    None) and sent from `floor` on, not `senders`', the newest `CATCH_UP` at most, each as
    `kept`, oldest first; fetched from the newest back, `PAGE` at a time. Those of its last page
    sent from `start` on that are too old are counted in the log."""
    found: list[dict] = []
    anchor: int | str = "newest"
    fetched, more, old = 0, True, 0
    while more and fetched < CATCH_UP:
        size = min(PAGE, CATCH_UP - fetched)
        params: dict[str, Any] = {"anchor": anchor, "num_before": size, "num_after": 0}
        if anchor != "newest":
            params["include_anchor"] = False
        page = await fetch(target, senders, **params)
        fetched += len(page)
        more = len(page) >= size
        for m in reversed(page):
            sent = m.get("timestamp")
            if after is not None and m["id"] <= after:
                more = False  # the mark: the rest are older still
                break
            if type(sent) not in (int, float):
                continue
            if sent < floor:  # whoever sent it: the rest are older still, and only counted
                more, old = False, old + (sent >= start and senders.keeps(m))
            elif senders.keeps(m):
                found.append(kept(m))
        if page:
            anchor = page[0]["id"]
        del page  # before the next page: one bot holds one page at a time
    if old:
        LOG.warning("Waker catch-up of %s: at least %d message(s) left out, sent over %d minutes "
                    "ago", target.bot.name, old, (time.time() - floor) // 60)  # fmt: skip
    elif more:
        LOG.warning("Waker catch-up of %s: its newest %d messages alone", target.bot.name, fetched)
    return found[::-1]


async def catch_up(
    target: Target,
    deliver: Deliver,
    where: Where,
    caught: set[int],
    newest: int | None = None,
    senders: Senders | Iterable[str] = (),
    behind: float | None = None,
) -> None:
    """`target`'s messages since `where`, within the bounds, not `senders`' and not in `caught`,
    through `deliver`; their IDs go into `caught`. `newest` is the newest message the bot has
    received (the registration's), if known: a mark past it (another realm's, or damaged)
    counts as none, and the catch-up starts from the time. `behind` is when the bot stopped
    listening, now by default."""
    skip = senders if isinstance(senders, Senders) else Senders(senders)
    after, start = where
    if after is not None and newest is not None and after > newest:
        LOG.warning("Catch-up mark of %s is past its newest message: ignored", target.bot.name)
        after = None
    now = time.time()
    behind = now if behind is None else min(behind, now)  # the clock may have been set back
    floor = max(behind - CATCH_UP_AGE, now - OLDEST)
    if after is not None:
        if after == newest:
            return  # nothing since the mark: no request
        start = 0.0
    elif start is None:
        return
    found = await recent(target, skip, after, max(floor, start), start)
    missed = [m for m in found if m["id"] not in caught]
    for message in missed:
        caught.add(message["id"])
        await deliver(target, message, message.get("flags", []))
    if missed:
        LOG.info("Caught up on %d message(s) for %s", len(missed), target.bot.name)


async def resume(
    target: Target,
    deliver: Deliver,
    feed: Feed,
    settled: Settled | None,
    senders: Senders | Iterable[str] = (),
    deadline: float | None = None,
    behind: float | None = None,
) -> None:
    """`feed`'s catch-up, once more, by the event loop's `deadline` (the turn's: `TURN` seconds
    after it began, its registration included), else in `TURN` seconds; settled when it
    succeeds or has had all its tries."""
    try:
        where = feed.where or (None, None)
        end = asyncio.get_running_loop().time() + TURN if deadline is None else deadline
        async with asyncio.timeout_at(end):
            await catch_up(target, deliver, where, feed.caught, feed.newest, senders, behind)
    except Exception as exc:
        feed.tries += 1
        code = exc.code if isinstance(exc, ZulipError) else type(exc).__name__
        if feed.tries < CATCH_UP_TRIES:
            LOG.warning("Waker catch-up failed (%s): trying again", code)
            feed.due = time.monotonic() + CATCH_UP_RETRY * 2 ** (feed.tries - 1)
            return
        LOG.warning("Waker catch-up failed (%s): given up after %d tries", code, feed.tries)
    feed.where = None
    if settled is not None:
        settled(target)


async def listen(
    target: Target,
    deliver: Deliver,
    since: Since | None = None,
    settled: Settled | None = None,
    senders: Senders | Iterable[str] = (),
    outage: Outage | None = None,
    behind: float | None = None,
) -> None:
    skip = senders if isinstance(senders, Senders) else Senders(senders)
    outage = outage or Outage()
    feed: Feed | None = None
    failed = 0  # tries in a row
    #: When Zulip last answered the bot; and until it has caught up, when it stopped listening.
    heard = behind = time.time() if behind is None else behind

    async def poll(**how: bool) -> None:
        """One poll, its messages delivered. Its answer goes with this call: held by `listen`,
        1,000 bots would keep theirs through the next long poll."""
        nonlocal heard
        async with asyncio.timeout(PROBE if how else None):  # its deliveries have the turn's
            events = await target.client.events(feed.id, feed.last, **how)
        heard = time.time()
        for event in events:
            if event["type"] == "message":
                message = event["message"]
                if message["id"] not in feed.caught:
                    if feed.where is not None:  # a catch-up to try again skips it
                        feed.caught.add(message["id"])
                    flags = event.get("flags", message.get("flags", []))
                    await deliver(target, message, flags)
            feed.last = event["id"]

    while True:
        try:
            due = feed is not None and feed.where is not None and time.monotonic() >= feed.due
            if feed is None or failed or due:
                async with gate():  # its turn (#717), of at most TURN seconds in all
                    began = time.monotonic()
                    deadline = asyncio.get_running_loop().time() + TURN
                    if feed is not None and failed:
                        try:
                            async with asyncio.timeout_at(deadline):
                                await poll(dont_block=True)
                        except Exception as exc:
                            if getattr(exc, "code", None) != "BAD_EVENT_QUEUE_ID":
                                if due:
                                    counted, feed.tries = feed.tries, 0
                                    await resume(
                                        target, deliver, feed, settled, skip, deadline, behind
                                    )
                                    feed.tries = counted
                                raise
                            feed = None  # registered again in the same turn
                    if feed is None:
                        async with asyncio.timeout_at(deadline):
                            queue = await target.client.request(
                                "POST",
                                "register",
                                event_types=["message"],
                                fetch_event_types=["realm", "message"],
                                apply_markdown=False,
                            )
                        where = since(target) if since is not None else (None, None)
                        feed = Feed(queue, where)
                        if feed.where is None and settled is not None:
                            settled(target)  # nothing to catch up on
                    heard, failed = time.time(), 0
                    outage.passed(target.bot.name)
                    if feed.where is not None and time.monotonic() >= feed.due:
                        await resume(target, deliver, feed, settled, skip, deadline, behind)
                    if feed.where is None:
                        behind = None
                    took = time.monotonic() - began
                    LOG.info("Waker turn of %s: %.1f s", target.bot.name, took)
            await poll()
        except Exception as exc:
            behind = heard if behind is None else behind
            if isinstance(exc, ZulipError) and exc.code == "BAD_EVENT_QUEUE_ID":
                feed = None
            outage.failed(target, exc)
            wait = min(RETRY_MAX, 2.0 ** min(failed, 5))
            failed += 1
            await asyncio.sleep(max(wait, getattr(exc, "retry_after", 0)))

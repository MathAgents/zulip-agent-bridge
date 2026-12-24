"""Which messages start a VM, however late its bots' turns come (#918; SPEC §13.4.3): each way a
message can be old, played whole on a virtual clock, by the real waker with its polls, queues and
store. EC2 and Zulip are stand-ins. The numbers are the rows of the pull request's case table;
`test_starter_mode.py` has 11, a wake cut short by the exit, and 13, the starter away."""

import asyncio
import base64
import contextlib
import logging
import re
import time
from collections import Counter
from pathlib import Path

import httpx
import pytest

from zab.admin import wakes
from zab.config import BotConfig
from zab.core.store import Store
from zab.waker import queues, service
from zab.zulip.client import ZulipClient

from .test_waker_down import EPOCH, Jump, Loop

pytestmark = pytest.mark.integration
VM, OTHER, OWNER = "i-00000000000000001", "i-00000000000000002", 20
BOTS = {"claude-other": OTHER, "codex-p1": VM, "claude-p1": VM}
ALL = {"events", "messages", "register"}


class World:
    """A participant's VM with its two bots, and another's bot, whose turn comes first and takes
    `late` seconds; so with `AT_ONCE` 1, the two wait that long for theirs."""

    def __init__(self, home):
        self.home, self.messages, self.queues, self.run = home, [], {}, None
        self.late, self.away, self.asked = {}, False, 0
        self.down, self.ahead = set(), 0.0  # the endpoints that fail; what the clock is fast by
        self.fell = Counter()  # by bot and endpoint: how often it failed
        self.state, self.starts = "stopped", []

    async def zulip(self, request):
        user = base64.b64decode(request.headers["Authorization"].split()[1]).decode()
        path, bot = request.url.path.removeprefix("/api/v1/"), user.partition(":")[0]
        self.asked += 1
        await asyncio.sleep(0.2)
        ok = {"result": "success", "messages": [], "id": 1}
        if self.away or path in self.down:
            self.fell[bot, path] += 1
            return httpx.Response(502)
        if path == "register":
            await asyncio.sleep(self.late.get(bot, 0))
            qid = f"{bot}-{len(self.queues)}-{time.time()}"
            self.queues[qid] = []
            newest = self.messages[-1]["id"] if self.messages and bot.endswith("-p1") else -1
            ok |= {"queue_id": qid, "last_event_id": -1, "max_message_id": newest}
        elif path == "events":
            qid, last = (request.url.params[k] for k in ("queue_id", "last_event_id"))
            for _ in range(50):
                if qid not in self.queues:
                    return httpx.Response(400, json={"code": "BAD_EVENT_QUEUE_ID"})
                events = [e for e in self.queues[qid] if e["id"] > int(last)]
                if events or "dont_block" in request.url.params:
                    break
                await asyncio.sleep(1)
                if self.away or path in self.down:
                    return httpx.Response(502)
            ok["events"] = events
        elif path == "messages" and request.method == "GET" and bot.endswith("-p1"):
            ok["messages"] = self.messages
        elif path == "users/me":
            ok["is_bot"] = True
        elif path.startswith("users"):
            ok["user"] = {"user_id": OWNER, "is_active": True, "is_bot": False}
            ok["members"] = [ok["user"]]
        return httpx.Response(200, json=ok)

    def post(self, sender=OWNER):
        """A message in the VM's channel, now: to its bots' queues, if they have one."""
        message = {
            "id": len(self.messages) + 1, "sender_id": sender, "type": "stream",
            "timestamp": int(time.time()), "content": "DECOY", "sender_email": "p@example.test",
        }  # fmt: skip
        self.messages.append(message)
        for qid, events in self.queues.items():
            if "-p1-" in qid:
                events.append({"id": message["id"], "type": "message", "message": message})

    def describe_instances(self, Filters):
        tag = {"Key": "workshop", "Value": "alpha"}
        found = [
            {"InstanceId": vm, "State": {"Name": state},
             "Tags": [tag, {"Key": "participant", "Value": slug}]}
            for vm, state, slug in ((VM, self.state, "p1"), (OTHER, "stopped", "other"))
        ]  # fmt: skip
        return {"Reservations": [{"Instances": found}]}

    def start_instances(self, *, InstanceIds, participant):
        assert self.state == "stopped" and InstanceIds == [VM]
        self.starts.append(time.time() - EPOCH)
        self.state = "running"

    async def waker(self, first=0.0, second=0.0, opted_in=EPOCH, read=0.0):
        """The waker starts, and its first read of EC2 takes `read` seconds; its first turn takes
        `first`, and the VM's second bot's, `second`. It is cut off by `stop`."""
        self.late = {"claude-other": first, "claude-p1": second}
        store, transport = Store(self.home), httpx.MockTransport(self.zulip)
        store.db.execute("PRAGMA synchronous = OFF")
        targets = [
            service.Target(
                BotConfig(name=name, allow_user_ids=[OWNER]), vm,
                ZulipClient("https://zulip.example", name, "decoy", transport=transport),
            ) for name, vm in BOTS.items()
        ]  # fmt: skip
        waker = service.Waker(targets, self, store, 44, "alpha", "waker_states:alpha", opted_in)
        await asyncio.sleep(read)
        await waker.refresh(force=True)
        self.run = asyncio.create_task(waker.run()), store

    async def stop(self):
        task, store = self.run
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        store.close()

    async def settled(self):
        """A waker that has run for a while: its bots listen, and have their marks."""
        await self.waker()
        await asyncio.sleep(60)
        self.post(sender=99)
        await asyncio.sleep(60)


async def restart(w, sent, late, read=0.0):
    """Rows 1 to 4: M is sent `sent` seconds before the waker's start."""
    await w.settled()
    await w.stop()
    w.post()
    await asyncio.sleep(sent)
    await w.waker(late, read=read)


async def outage(w, sent, late=0, drop=False, up=0):
    """Rows 5 to 7: M is sent as Zulip goes away, for `sent` seconds; with `drop`, it drops the
    queues. With `up`, the VM was running then, and was stopped so many seconds later."""
    w.state = "running" if up else "stopped"
    await w.settled()
    w.late["claude-other"], w.away = late, True
    w.post()
    await asyncio.sleep(up)
    w.state = "stopped"
    await asyncio.sleep(sent - up)
    w.away = False
    if drop:
        w.queues.clear()


async def unseen(w, late):
    """Row 8: M comes as the waker is away, the VM answers it, and its owner stops it."""
    w.state = "running"
    await w.settled()
    await w.stop()
    await asyncio.sleep(35)
    w.post()
    await asyncio.sleep(10)
    w.state = "stopped"
    await w.waker(late)


async def acted_on(w, stopped):
    """Row 9: the first bot's copy of M started the VM; the waker is cut off before the second
    bot's turn, and the next one catches up on M. With `stopped`, the VM was stopped meanwhile."""
    await w.settled()
    await w.stop()
    w.post()
    await w.waker(second=200)
    await asyncio.sleep(100)
    assert len(w.starts) == 1
    w.state = "stopped" if stopped else "running"
    await w.stop()
    await asyncio.sleep(10)
    await w.waker()


async def second_copy(w):
    """Row 10: the same in one run: the second bot's turn comes when the VM was stopped again."""
    await w.settled()
    await w.stop()
    w.post()
    await w.waker(second=250)
    await asyncio.sleep(150)
    assert len(w.starts) == 1
    w.state = "stopped"


async def opted_in(w, sent, late):
    """Row 12: no waker before, and no mark: the config was written 35 s before its start."""
    await asyncio.sleep(1000)
    w.post()
    await asyncio.sleep(sent)
    await w.waker(late, opted_in=time.time() - 35)


async def half_away(w, down, minutes, again=False):
    """Row 14: M is sent a minute before the waker's start, whose first fetch fails; then the
    endpoints `down` fail for `minutes`; then, with `again`, one more fetch of each bot's."""
    await w.settled()
    await w.stop()
    w.post()
    await asyncio.sleep(60)
    w.down = {"messages"}
    await w.waker()
    await asyncio.sleep(3)
    w.down = down
    await asyncio.sleep(minutes * 60)
    w.down, before = {"messages"}, w.fell.copy()
    while again and any(w.fell[b, "messages"] == before[b, "messages"] for b in BOTS):  # noqa: ASYNC110
        await asyncio.sleep(0.5)
    w.down = set()


async def set_back(w):
    """Row 15: the clock is an hour fast at the waker's start, and right at its bots' turn."""
    await w.settled()
    await w.stop()
    w.post()
    w.ahead = 3600.0
    await w.waker(first=20)
    await asyncio.sleep(5)
    w.ahead = 0.0


CASES = {
    "1 at once": (restart, dict(sent=290, late=0), 1, None),
    "1 a slow first read": (restart, dict(sent=290, late=0, read=60), 1, None),
    "2 a late turn": (restart, dict(sent=290, late=240), 1, None),
    "3 a turn too late": (restart, dict(sent=290, late=260), 0, 9),
    "4 before the start": (restart, dict(sent=310, late=0), 0, 5),
    "4 before the start, late": (restart, dict(sent=310, late=170), 0, 7),
    "5 kept, at any age": (outage, dict(sent=570), 1, None),
    "6 dropped": (outage, dict(sent=290, late=200, drop=True), 1, None),
    "6 dropped, long": (outage, dict(sent=480, drop=True), 1, None),
    "6 dropped, too old": (outage, dict(sent=480, late=90, drop=True), 0, 9),
    "7 up after it": (outage, dict(sent=200, up=90), 0, None),
    "7 up after it, dropped": (outage, dict(sent=400, up=90, drop=True), 0, None),
    "8 stopped unseen": (unseen, dict(late=0), 1, None),
    "8 stopped unseen, late": (unseen, dict(late=400), 1, None),
    "9 acted on": (acted_on, dict(stopped=False), 1, None),
    "9 acted on, stopped": (acted_on, dict(stopped=True), 1, None),
    "10 the second copy": (second_copy, dict(), 1, None),
    "12 opted in": (opted_in, dict(sent=20, late=400), 1, None),
    "12 before the opt-in": (opted_in, dict(sent=100, late=0), 0, None),
    "14 the polls fail": (half_away, dict(down={"events"}, minutes=10), 1, None),
    "14 all fails": (half_away, dict(down=ALL, minutes=6), 1, None),
    "14 all fails, then a fetch": (half_away, dict(down=ALL, minutes=4, again=True), 1, None),
    "15 the clock set back": (set_back, dict(), 1, None),
}


@pytest.mark.parametrize("case", CASES)
def test_which_old_messages_start_a_vm(tmp_path, monkeypatch, caplog, case):
    """`starts`, however long the waker then runs; `age`, in minutes, in the line that counts what
    was left out, one for each of the VM's bots, and none when nothing was."""
    play, given, starts, age = CASES[case]
    caplog.set_level(logging.INFO, "zab.waker")

    async def call(self, ask, **request):
        return ask(**request)

    async def main():
        await play(world, **given)
        await asyncio.sleep(900)
        await world.stop()
        return world

    loop, world = Loop(Jump()), World(tmp_path)
    asyncio.set_event_loop(loop)
    for name, value in {"AT_ONCE": 1, "TURN": 5000.0}.items():
        monkeypatch.setattr(queues, name, value)
    monkeypatch.setattr(time, "time", lambda: EPOCH + loop.time() + world.ahead)
    monkeypatch.setattr(time, "monotonic", loop.time)
    monkeypatch.setattr(service.Waker, "call", call)
    try:
        world = loop.run_until_complete(main())
    finally:
        monkeypatch.undo()
        loop.close()
        asyncio.set_event_loop(None)
    said = [r.getMessage() for r in caplog.records if "left out" in r.getMessage()]
    assert len(world.starts) == starts, caplog.text
    assert len(said) == (2 if age else 0), said
    assert all(f"sent over {age} minutes ago" in line for line in said)
    assert "DECOY" not in caplog.text


def test_what_bounds_the_oldest_message():
    """The wake monitor must match the start to its message, or it alerts the admins: a minute is
    left for the wake. And idle stop, at its lowest setting, holds for longer a VM that took the
    message in for its agents (row 8)."""
    path = Path(__file__).parents[2] / "workshop/admin/idle_stop.py"
    lowest = re.search(r"^MIN_MINUTES = (\d+)$", path.read_text(), re.M)
    assert queues.OLDEST + 60 <= min(wakes.WINDOW, int(lowest[1]) * 60)

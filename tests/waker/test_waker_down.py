"""Whether a workshop is told that its waker can start nothing, and never without cause (#717,
#1746): the waker's real `serve`, with its polls and queues, and the bots' real `Watch`, through
an hour of a virtual clock. EC2, Zulip and systemd are stand-ins."""

import asyncio
import os
import selectors
import time
from types import SimpleNamespace

import httpx
import pytest

from zab.admin import wakerdown
from zab.core.store import Store
from zab.waker import __main__ as cli
from zab.waker import service
from zab.waker.starter_client import StarterError
from zab.zulip.client import ZulipClient

pytestmark = pytest.mark.integration
EPOCH = 1_800_000_000.0  # a whole minute, as the alert says its times
MINUTE, HOUR = 60, 3600


class Jump(selectors.SelectSelector):
    """No file and no thread is waited for here: the clock jumps to the loop's next timer."""

    now = 0.0

    def select(self, timeout=None):
        self.now += timeout
        return []


class Loop(asyncio.SelectorEventLoop):
    def time(self):
        return self._selector.now


class Server:
    """The admin server: `fails` and `silent` are when EC2's reads fail, and when Zulip answers
    nothing (each a start and a length, in seconds); `once`, a time after which the next read
    alone fails; `steps`, what is done to the waker, when:
    away for so many seconds (a deploy, a reboot), or its config written, `on` or `off` for the
    rows of its `vms`, each a VM `state` (None: gone) and one bot."""

    def __init__(self, home, steps=(), fails=(0, 0), silent=(-1, 0), once=HOUR, vms=("stopped",),
                 alerts=44):  # fmt: skip
        self.once = once
        self.steps, self.fails, self.silent, self.alerts = steps, fails, silent, alerts
        self.vms = {f"i-{n:017x}": state for n, state in enumerate(vms)}
        self.posts, self.shown = [], []
        self.config, self.status = home / "config.toml", home / "waker.json"
        self.home, self.stopped, self.away = home, asyncio.Event(), 0.0

    def now(self):
        return asyncio.get_running_loop().time()

    def during(self, span):
        return span[0] <= self.now() < sum(span)

    def write(self, on):
        rows = [
            f'[[workshop.bots]]\nname = "codex-p{n}"\ninstance_id = "{vm}"\nallow_emails = []\n'
            f'zuliprc = "{self.home}/key"\nallow_user_ids = [20]\n' for n, vm in enumerate(self.vms)
        ]  # fmt: skip
        rows = ['[[workshop]]\nname = "alpha"\norganizers_channel = 44\n', *rows] if on else []
        head = f'starter = "/s"\nstatus_file = "{self.status}"\n'
        self.config.write_text(head + "".join(rows))
        os.utime(self.config, (time.time(), time.time()))

    def describe_instances(self, Filters):
        if self.during(self.fails) or self.now() >= self.once:
            self.once = HOUR
            raise StarterError("RequestLimitExceeded")
        ws = {"Key": "workshop", "Value": "alpha"}
        found = [
            {"InstanceId": vm, "State": {"Name": state},
             "Tags": [ws, {"Key": "participant", "Value": f"p{n}"}]}
            for n, (vm, state) in enumerate(self.vms.items()) if state
        ]  # fmt: skip
        return {"Reservations": [{"Instances": found}]}

    async def zulip(self, request):
        """One message to each bot, just after Zulip falls `silent`; else long polls alone."""
        path, sent = request.url.path, self.silent[0] + 1
        if self.during(self.silent):
            await asyncio.sleep(90)
            raise httpx.ReadTimeout("no answer")
        events = [{"id": 0, "type": "heartbeat"}]
        if path.endswith("/events"):
            wait = sent - self.now()
            await asyncio.sleep(wait if 0 < wait < 55 else 50)
            if 0 < wait < 55:
                message = {"id": 7, "sender_id": 20, "type": "private", "timestamp": EPOCH + sent}
                events = [{"id": 1, "type": "message", "message": message}]
        return httpx.Response(200, json={
            "result": "success", "queue_id": "q", "last_event_id": -1, "events": events,
            "messages": [],
        })  # fmt: skip

    async def waker(self):
        """zab-waker.service, `Restart=always`: `run_fleets`, on the stand-ins."""
        while True:
            config, entries = cli.load(self.config)
            store, fleets = Store(self.home / "state"), config["fleets"]
            store.db.execute("PRAGMA synchronous = OFF")
            kept = {f"{key}{f.name}" for f in fleets for key in (service.STATES, service.READY)}
            service.forget(store, {bot.name for bot, _ in entries}, kept)

            def make(fleet, store=store):
                transport = httpx.MockTransport(self.zulip)
                client = ZulipClient("https://zulip.example", "bot", "decoy", transport=transport)
                targets = [service.Target(bot, vm, client) for bot, vm in fleet.entries]
                key = f"{service.STATES}{fleet.name}"
                return service.Waker(targets, self, store, 44, fleet.name, key)

            makers = [(f.name, lambda f=f: make(f)) for f in fleets]
            run = asyncio.create_task(cli.serve(makers, self.config, config, entries, store))
            stop = asyncio.create_task(self.stopped.wait())
            await asyncio.wait({run, stop}, return_when=asyncio.FIRST_COMPLETED)
            run.cancel()
            stop.cancel()
            await asyncio.gather(run, stop, return_exceptions=True)
            store.close()
            self.stopped.clear()
            await asyncio.sleep(self.away or 5)
            self.away = 0.0

    async def deliver(self, *, content, **_):
        self.posts.append((self.now(), content))
        return len(self.posts), False

    async def audit(self, event, **_):
        pass

    async def bots(self):
        """The bots' watch, and what `!status` would say at each half minute."""
        workshop = SimpleNamespace(name="alpha", alerts_channel=self.alerts, roster="/none")
        paths = SimpleNamespace(
            waker_status=str(self.status), layout=SimpleNamespace(waker=str(self.home))
        )
        watch = asyncio.create_task(wakerdown.Watch(SimpleNamespace(
            paths=paths, bots=[SimpleNamespace(workshop=workshop, deliver=self.deliver)],
            ledger=SimpleNamespace(workshop=lambda name: None), planner=None,
            clock=time.time, audit=self.audit,
        )).run())  # fmt: skip
        while not watch.done():
            line = wakerdown.status_line(str(self.status), str(self.config), "alpha", time.time())
            self.shown += [line] if line and line not in self.shown else []
            await asyncio.sleep(30)

    async def hour(self):
        self.write(True)
        tasks = [asyncio.create_task(self.waker()), asyncio.create_task(self.bots())]
        for at, what in (*self.steps, (HOUR, None)):
            await asyncio.sleep(at - self.now())
            if what in ("on", "off"):
                self.write(what == "on")
            elif what:
                self.away = what
                self.stopped.set()
        assert not any(task.done() for task in tasks)
        left = asyncio.all_tasks() - {asyncio.current_task()}
        for task in left:
            task.cancel()
        await asyncio.gather(*left, return_exceptions=True)


@pytest.fixture
def play(tmp_path, monkeypatch):
    """Play an hour of `Server`'s: what it posted, and what `!status` said."""

    async def inline(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    async def call(self, ask, **request):
        return ask(**request)

    def play(**server):
        with monkeypatch.context() as patch:
            loop = Loop(Jump())
            asyncio.set_event_loop(loop)
            patch.setattr(time, "time", lambda: EPOCH + loop.time())
            patch.setattr(time, "monotonic", loop.time)
            patch.setattr(asyncio, "to_thread", inline)
            patch.setattr(service.Waker, "call", call)
            patch.setattr(cli, "layout", lambda path: True)
            patch.setattr(cli, "shared_file", lambda path: None)
            try:
                played = Server(tmp_path, **server)
                loop.run_until_complete(played.hour())
            finally:
                loop.close()
                asyncio.set_event_loop(None)
        return played.posts, played.shown

    return play


T = 15 * MINUTE  # when each case's fault or step comes


@pytest.mark.parametrize(
    "case",
    [
        dict(steps=[(T, 12)]),  # a deploy
        dict(steps=[(T, "on")]),  # `!waker on`, a rollout: a new config
        dict(steps=[(T, 120)]),  # a reboot of two minutes
        dict(steps=[(T, "off"), (3 * T, "on")]),  # the last row off; on again half an hour later
        dict(vms=(None,)),  # no VM at all
        dict(vms=("running", "stopped")),  # nobody writes, or the VMs are up
        dict(fails=(T, 2 * MINUTE)),  # AWS throttles for two minutes
        dict(fails=(T, 2 * MINUTE), steps=[(T, 12)]),  # ... from a deploy on
        dict(fails=(T, 4 * MINUTE)),
        # EC2 for a minute, then Zulip as each of five stopped VMs gets a message: the owner checks
        # wait for it, one after another, and the polls come eight minutes apart
        dict(fails=(T - 5 * MINUTE, MINUTE), silent=(T, 20 * MINUTE), vms=("stopped",) * 5),
        # ... and the first of those polls fails, alone
        dict(once=T + MINUTE, silent=(T, 20 * MINUTE), vms=("stopped",) * 5),
        # ... and forty bots wait for their turns at Zulip, while it is silent and after it (#918)
        dict(silent=(T, 20 * MINUTE), vms=("running",) * 40),
        dict(silent=(T, 20 * MINUTE), vms=("running",) * 40, steps=[(T + 5 * MINUTE, 12)]),
    ],
    ids=["deploy", "config", "reboot", "off-on", "no-vm", "nobody", "throttled",
         "throttled-deploy", "four-minutes", "zulip", "zulip-once", "turns", "turns-deploy"],
)  # fmt: skip
def test_a_waker_that_serves_posts_nothing(play, case):
    """#1746: what isn't an outage of five minutes is never told as one."""
    assert play(**case) == ([], [])


@pytest.mark.parametrize(
    "steps", [[], [(T + 8 * MINUTE, "on"), (T + 16 * MINUTE, 12)]], ids=["", "restarts"]
)
@pytest.mark.parametrize("alerts", [44, None])
def test_reads_of_ec2_that_fail_are_a_waker_that_is_down(play, alerts, steps):
    """#1746: the waker runs, and EC2 answers none of its reads for half an hour: one alert, 5 to
    6 minutes after the status file last showed it serving, whose minute it names, and one when a
    read works again: at once, or within the ten minutes of `supervise`'s backoff where the waker
    restarted meanwhile, which changes neither. A workshop without an alerts channel has
    `!status`'s line."""
    posts, shown = play(fails=(T, 30 * MINUTE), alerts=alerts, steps=steps)
    since = wakerdown.utc(EPOCH + T - 30)  # the last write before the first read that failed
    assert len(shown) == 1 and shown[0].startswith(f"⚠ waker down since {since}: ")
    if alerts is None:
        assert posts == []
        return
    (down, text), (back, end) = posts
    assert text.startswith(f"⚠ **waker down since {since}:** no stopped VM of alpha wakes")
    assert 5 * MINUTE <= down - (T - 30) <= 6 * MINUTE + 1
    assert end.startswith("✅ **waker back** at ") and f"down since {since}" in end
    assert 0 < back - (T + 30 * MINUTE) <= (12 if steps else 2) * MINUTE

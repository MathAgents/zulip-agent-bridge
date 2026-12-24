"""The waker on the admin server (docs/ADMIN.md §1.2; PR 21): the admin layout, several
workshops, wakes through the real starter on a real Unix socket, the status file, and no AWS
SDK. Direct mode's tests are test_service.py and test_config.py, unchanged."""

import ast
import asyncio
import contextlib
import importlib.util
import json
import logging
import os
import signal
import socket
import sqlite3
import stat
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

from zab.admin import starter
from zab.admin.config import parse_admin_config
from zab.config import BotConfig
from zab.core.store import Store
from zab.testing.fake_zulip import FakeZulip
from zab.waker import __main__ as cli
from zab.waker import queues, service, starter_client
from zab.waker.service import Target, Waker
from zab.waker.starter_client import StarterClient, StarterError
from zab.zulip.client import ZulipClient

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "admin_starter_fakes", ROOT / "tests/admin/test_admin_starter.py"
)
fakes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fakes)
A, B, G = fakes.A, fakes.B, "i-0ccccccccccccccc3"
THREADS = 6  # the waker's, on the server's 2 vCPUs
ZULIPRC = "[api]\nemail=bot@example.test\nkey=DECOY-KEY\nsite=https://zulip.example\n"


@pytest.fixture(autouse=True)
def short_grace(monkeypatch):
    monkeypatch.setattr(service, "GRACE", 0.2)


@pytest.fixture
def admin_ids(monkeypatch):
    """This test's user stands for zab-admin and its group for zab-waker."""
    monkeypatch.setattr(cli.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=os.getuid()))
    monkeypatch.setattr(cli.grp, "getgrnam", lambda name: SimpleNamespace(gr_gid=os.getgid()))


def write(path: Path, text: str, mode: int = 0o640) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)
    return path


def admin_config(home: Path, *, status: Path | None = None, extra: str = "") -> Path:
    """The layout push_waker.py --config-dir writes: two workshops, one VM each."""
    rows = []
    for name, channel, slug, instance in (("alpha", 42, "alice", A), ("beta", 43, "bob", B)):
        rows.append(f'[[workshop]]\nname = "{name}"\norganizers_channel = {channel}\n')
        for kind in ("codex", "claude"):
            key = write(home / name / slug / f"{kind}.zuliprc", ZULIPRC)
            rows.append(
                f'[[workshop.bots]]\nname = "{kind}-{slug}"\ninstance_id = "{instance}"\n'
                f'zuliprc = "{key}"\nallow_user_ids = [20]\nallow_emails = []\n'
            )
    head = f'starter = "/run/zab-admin-starter/start.sock"\nstate_dir = "{home / "state"}"\n'
    if status:
        head += f'status_file = "{status}"\n'
    return write(home / "config.toml", head + extra + "\n".join(rows))


@pytest.mark.parametrize(
    "mode,uid,gid,ok",
    [
        (0o100640, 1, 2, True),
        (0o100640, 0, 2, True),  # root may write it too
        (0o100600, 1, 2, False),
        (0o100644, 1, 2, False),
        (0o100660, 1, 2, False),
        (0o120640, 1, 2, False),  # a symlink
        (0o100640, 3, 2, False),  # another owner
        (0o100640, 1, 3, False),  # another group
    ],
)
def test_the_admin_layouts_file_rule(monkeypatch, mode, uid, gid, ok):
    monkeypatch.setattr(cli.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=1))
    monkeypatch.setattr(cli.grp, "getgrnam", lambda name: SimpleNamespace(gr_gid=2))
    monkeypatch.setattr(
        Path, "lstat", lambda _: SimpleNamespace(st_mode=mode, st_uid=uid, st_gid=gid)
    )
    if ok:
        cli.shared_file(Path("decoy"))
    else:
        with pytest.raises(ValueError, match="zab-admin or root, group zab-waker, mode 0640"):
            cli.shared_file(Path("decoy"))


def test_without_the_admin_users_only_direct_mode_loads(tmp_path, monkeypatch):
    def missing(name):
        raise KeyError(name)

    monkeypatch.setattr(cli.pwd, "getpwnam", missing)
    config = admin_config(tmp_path)
    with pytest.raises(ValueError, match=r"root-owned regular.*no user zab-admin"):
        cli.load(config)


def test_the_admin_layout_loads_every_workshop(tmp_path, admin_ids):
    config, entries = cli.load(admin_config(tmp_path))
    assert [
        (f.name, f.organizers, [(b.name, i) for b, i in f.entries]) for f in config["fleets"]
    ] == [
        ("alpha", 42, [("codex-alice", A), ("claude-alice", A)]),
        ("beta", 43, [("codex-bob", B), ("claude-bob", B)]),
    ]
    assert [b.name for b, _ in entries] == [
        "codex-alice",
        "claude-alice",
        "codex-bob",
        "claude-bob",
    ]
    assert entries[0][0].allow_user_ids == [20]


def test_the_admin_layout_reads_a_bound_entry_as_its_id_alone(tmp_path, admin_ids):
    """#1459, starter mode: an entry that push_waker.py wrote before 0.2.27, the ID and the
    roster e-mail, loads with its ID alone; `bob`'s entry, rewritten as an unbound row's (no ID,
    the e-mail), keeps its e-mail. `!upgrade-server`'s restart of the waker so closes every row
    that had its ID at its last `!waker on`, with no push."""
    path = admin_config(tmp_path)
    text = path.read_text().split("[[workshop]]")
    text[1] = text[1].replace("allow_emails = []", 'allow_emails = ["alice@example.test"]')
    unbound = 'allow_user_ids = []\nallow_emails = ["bob@example.test"]'
    text[2] = text[2].replace("allow_user_ids = [20]\nallow_emails = []", unbound)
    write(path, "[[workshop]]".join(text))
    lists = {b.name: (b.allow_user_ids, b.allow_emails) for b, _ in cli.load(path)[1]}
    assert lists == {
        "codex-alice": ([20], []),
        "claude-alice": ([20], []),
        "codex-bob": ([], ["bob@example.test"]),
        "claude-bob": ([], ["bob@example.test"]),
    }


def test_the_starter_key_and_the_layout_go_together(tmp_path, admin_ids, monkeypatch):
    """A root 0600 config naming a starter, or an admin-layout one without, is refused."""
    path = admin_config(tmp_path)
    path.write_text(path.read_text().replace('starter = "/run/zab-admin-starter/start.sock"', ""))
    with pytest.raises(ValueError, match="`starter` goes with"):
        cli.load(path)
    monkeypatch.setattr(cli, "private_file", lambda _: None)  # as if root's, 0600
    with pytest.raises(ValueError, match="`starter` goes with"):
        cli.load(admin_config(tmp_path))


@pytest.mark.parametrize(
    "edit,error",
    [
        (("state_dir =", "colour = 1\nstate_dir ="), "unknown key colour"),
        (('starter = "/run', 'starter = "run'), "starter must be an absolute path"),
        (('name = "alpha"', 'name = "Alpha"'), "its name in admin.toml"),
        (('name = "beta"', 'name = "alpha"'), "alpha appears twice"),
        (("organizers_channel = 42", "organizers_channel = 0"), "positive channel"),
        (("organizers_channel = 42", "organizers_channel = 42\nregion = 'x'"), "a \\[\\[workshop"),
        (("allow_emails = []", "allow_emails = []\nregion = 'us-east-1'"), "a bot has"),
        (("/alpha/alice/codex.zuliprc", "/alpha/../../codex.zuliprc"), "must lie under"),
        (('instance_id = "' + B, 'instance_id = "' + A), "is in two workshops"),
        (("allow_user_ids = [20]", 'allow_user_ids = ["20"]'), "positive integers"),
        (('name = "codex-bob"', 'name = "codex-alice"'), "unique"),
    ],
    ids=lambda v: v if isinstance(v, str) else v[1][:24],
)
def test_the_admin_config_is_strict(tmp_path, admin_ids, edit, error):
    path = admin_config(tmp_path)
    old, new = edit
    assert old in path.read_text()
    path.write_text(path.read_text().replace(old, new, 1))
    with pytest.raises(ValueError, match=error):
        cli.load(path)


@pytest.mark.parametrize(
    "tables",
    ["workshop = true", "workshop = 7", 'workshop = ["alpha"]',
     *[f'[[workshop]]\nname = "alpha"\norganizers_channel = 42\nbots = {bots}'
       for bots in ("true", "7", '["codex-alice"]')]],
)  # fmt: skip
def test_a_shape_that_is_no_table_is_refused_in_words(tmp_path, admin_ids, tables):
    path = write(tmp_path / "config.toml", f'starter = "/run/x.sock"\n{tables}\n')
    with pytest.raises(ValueError, match=r"\[\[workshop\]\]|a bot has"):
        cli.load(path)


def test_a_zuliprc_outside_the_layout_is_refused(tmp_path, admin_ids):
    path = admin_config(tmp_path / "waker")
    (tmp_path / "waker" / "alpha" / "alice" / "codex.zuliprc").chmod(0o644)
    with pytest.raises(ValueError, match=r"codex\.zuliprc: expected a regular file"):
        cli.load(path)
    elsewhere = write(tmp_path / "elsewhere.zuliprc", ZULIPRC)
    path.write_text(
        path.read_text().replace(str(tmp_path / "waker/alpha/alice/codex.zuliprc"), str(elsewhere))
    )
    with pytest.raises(ValueError, match="must lie under"):
        cli.load(path)
    text = path.read_text()
    start = text.index("organizers_channel = 42\n") + len("organizers_channel = 42\n")
    path.write_text(text[:start] + text[text.index("[[workshop]]", start) :])
    with pytest.raises(ValueError, match="alpha: configure at least one"):
        cli.load(path)


# ------------------------------------------------- wakes through the starter, two workshops


@pytest.fixture
def sockdir():
    """AF_UNIX paths are short: a directory of our own under /tmp."""
    with tempfile.TemporaryDirectory(prefix="zs-", dir="/tmp") as directory:
        yield Path(directory)


@pytest.fixture
async def rig(tmp_path):
    """The real starter on a real socket, with alpha's VM in us-east-1 (scope workshop=alpha and
    zab-role=test) and beta's in us-west-2; a waker per workshop sharing one store and one
    client, as `run_fleets` builds them."""
    east, west = (
        fakes.FakeEc2(fakes.vm(A)),
        fakes.FakeEc2(fakes.vm(B, "beta", "us-west-2b", participant="bob")),
    )
    clock = [1000.0]
    with tempfile.TemporaryDirectory(prefix="zs-", dir="/tmp") as directory:
        path = Path(directory) / "start.sock"
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.listen()
        ec2 = {"us-east-1": starter.Ec2(east), "us-west-2": starter.Ec2(west)}
        config = parse_admin_config(fakes.CONFIG)
        (tmp_path / "starter" / starter.LOG_DIR).mkdir(parents=True)  # tmpfiles.conf's
        service_ = starter.Starter(
            config, ec2, tmp_path / "starter", {os.getuid()}, lambda: clock[0]
        )
        task = asyncio.create_task(service_.serve(listener))
        fake = FakeZulip()
        fake.members += [
            {
                "user_id": 20,
                "full_name": "Owner",
                "email": "o@example.test",
                "is_bot": False,
                "is_active": True,
            }
        ]
        client = ZulipClient("https://zulip.example", "bot", "decoy", transport=fake.transport)
        store = Store(tmp_path / "waker")
        sc = StarterClient(str(path), {A: "alpha", B: "beta"}, timeout=5)
        fleets, wakers = [], {}
        for name, channel, slug, instance in (("alpha", 42, "alice", A), ("beta", 43, "bob", B)):
            target = Target(BotConfig(name=f"codex-{slug}", allow_user_ids=[20]), instance, client)
            fleets.append(cli.Fleet(name, channel, [(target.bot, instance)]))
            wakers[name] = Waker(
                [target], sc, store, channel, name, states_key=f"waker_states:{name}"
            )
            await wakers[name].refresh(force=True)
        yield SimpleNamespace(
            east=east, west=west, clock=clock, fake=fake, store=store, wakers=wakers,
            config={"starter": str(path), "fleets": fleets}, starter=service_, path=path,
        )  # fmt: skip
        for waker in wakers.values():
            await asyncio.gather(*waker.tasks.values())
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await client.close()
        store.close()


async def wake(waker: Waker, message: dict, flags=("mentioned",)) -> None:
    await waker.message(waker.targets[0], message, list(flags))
    await asyncio.gather(*waker.tasks.values())


async def test_each_workshop_wakes_its_own_vm_through_the_starter(rig, caplog):
    caplog.set_level(logging.DEBUG)
    alpha, beta = rig.wakers["alpha"], rig.wakers["beta"]
    assert (alpha.states, beta.states) == ({A: "stopped"}, {B: "stopped"})
    message = rig.fake.post_as(20, "DECOY wake me", "wake")
    await wake(alpha, message)
    assert rig.east.starts() == [[A]] and not rig.west.starts()
    assert rig.fake.messages[message["id"]]["reactions"][0]["emoji_code"] == "23f0"
    dm = rig.fake.post_as(20, "DECOY !status")
    await wake(beta, dm, ())
    assert rig.west.starts() == [[B]]
    assert any(m["content"] == service.STARTING for m in rig.fake.messages.values())
    for waker in (alpha, beta):  # the next poll's snapshot, which the report shows
        await waker.refresh(force=True)
    report = cli.report(rig.config, [], rig.store)
    assert [
        (w["name"], [(b["bot"], b["state"]) for b in w["bots"]]) for w in report["workshops"]
    ] == [
        ("alpha", [("codex-alice", "pending")]),
        ("beta", [("codex-bob", "pending")]),
    ]
    assert all(w["bots"][0]["last_wake_attempt"] for w in report["workshops"])
    kept = caplog.text + "\n".join(rig.store.db.iterdump())
    assert "DECOY" not in kept and "DECOY" not in json.dumps(rig.starter.starts)


async def test_a_running_vm_is_left_alone(rig):
    rig.east.vms[0]["State"]["Name"] = "running"
    await rig.wakers["alpha"].refresh(force=True)
    rig.east.calls.clear()
    await wake(rig.wakers["alpha"], rig.fake.post_as(20, "hi", "wake"))
    assert not rig.east.calls  # not even a describe: the cached state said running


async def test_a_vm_the_starter_does_not_vouch_for_is_missing(rig, caplog):
    """Its participant tag removed: the starter leaves it out, the waker logs it once and never
    asks to start it."""
    rig.east.vms[0]["Tags"] = [t for t in rig.east.vms[0]["Tags"] if t["Key"] != "participant"]
    await rig.wakers["alpha"].refresh(force=True)
    await rig.wakers["alpha"].refresh(force=True)
    assert rig.wakers["alpha"].missing == {A} and caplog.text.count(A) == 1
    await wake(rig.wakers["alpha"], rig.fake.post_as(20, "hi", "wake"))
    assert not rig.east.starts()


async def test_a_wake_for_a_replaced_vm_starts_nothing_and_its_owner_is_told(rig, caplog):
    """#1407: alice's row was relaunched and her entry still names her old VM. While EC2 lists
    that one, retagged as another participant's (a spare adopted since), or once it is gone, a
    message starts neither it nor the new VM. A stranger's changes nothing and is answered
    nothing. Alice is told in a DM what to ask for, alpha's channel what to send, once a day."""
    alpha, new = rig.wakers["alpha"], fakes.vm("i-0ddddddddddddddd4")
    old = rig.east.vms[0]
    next(t for t in old["Tags"] if t["Key"] == "participant")["Value"] = "carol"
    rig.east.vms.append(new)

    async def poll():
        await alpha.refresh(force=True)
        await alpha.reconsider()
        await asyncio.gather(*alpha.tasks.values())

    await poll()
    sent = len(rig.fake.messages)
    await wake(alpha, rig.fake.post_as(99, "DECOY stranger"), ())
    await poll()
    assert len(rig.fake.messages) == sent + 1  # the stranger's own
    await wake(alpha, rig.fake.post_as(20, "DECOY hi"), ())
    await poll()
    rig.east.vms.remove(old)
    await wake(alpha, rig.fake.post_as(20, "DECOY again"), ())
    await poll()
    assert not rig.east.starts() and not alpha.waiting
    told = [m for m in rig.fake.messages.values() if "`!waker on alice`" in m["content"]]
    assert [m["content"] for m in told] == [
        "While your VM is stopped, a message to me can't start it: the VM I was set to start is "
        "gone or no longer yours. Please ask the organizers to send `!waker on alice`.",
        f"VM {A}, which the waker has for `alice`, is gone or no longer theirs: their messages "
        "start nothing. Send `!waker on alice`, or `!waker off alice` if they have no VM now.",
    ]
    assert [m["type"] for m in told] == ["private", "stream"] and told[1]["stream_id"] == 42
    assert caplog.text.count(f"no longer alice's by its participant tag: {A}") == 1
    assert "DECOY" not in caplog.text


async def test_a_wake_in_flight_ends_when_its_vm_became_anothers(rig):
    """#1407: the cache still says alice's VM is stopped; the wake's own refresh, just before its
    start request, reads the tag that changed since. She and the channel are told then: the
    wake drops her message, so no later poll could (Codex round 1)."""
    tags = rig.east.vms[0]["Tags"]
    next(t for t in tags if t["Key"] == "participant")["Value"] = "carol"
    await wake(rig.wakers["alpha"], rig.fake.post_as(20, "hi", "wake"))
    assert not rig.east.starts()
    told = [m["type"] for m in rig.fake.messages.values() if "`!waker on alice`" in m["content"]]
    assert told == ["private", "stream"]


async def test_a_waiting_message_is_told_of_when_its_vm_becomes_another_rows(rig):
    """#1407 (Codex round 3): alice's message waits while the VM runs; the next poll finds it
    stopped and bob's, whose entry names it too. It starts for nobody, and she is told."""
    old, stopped = rig.wakers["alpha"], rig.east.vms[0]
    stopped["State"]["Name"] = "running"
    alice = old.targets[0]
    bob = Target(BotConfig(name="codex-bob", allow_user_ids=[21]), A, alice.client)
    waker = Waker([alice, bob], old.ec2, rig.store, 42, "alpha")
    await waker.refresh(force=True)
    await waker.message(alice, rig.fake.post_as(20, "hi", "wake"), ["mentioned"])
    stopped["State"]["Name"] = "stopped"
    next(t for t in stopped["Tags"] if t["Key"] == "participant")["Value"] = "bob"
    await waker.refresh(force=True)
    await waker.reconsider()
    await asyncio.gather(*waker.tasks.values())
    assert not rig.east.starts() and not waker.waiting.get(A)
    told = [m["type"] for m in rig.fake.messages.values() if "`!waker on alice`" in m["content"]]
    assert told == ["private", "stream"]


@pytest.mark.parametrize("seen", ["a poll", "the last read", "the starter"])
async def test_a_vm_retagged_during_the_wakes_owner_check_is_not_started(
    rig, monkeypatch, caplog, seen
):
    """#1407 (Codex round 2): alice's VM becomes bob's after her wake's refresh. Whether a poll
    during its owner check sees that, whose tag her start must not then name, or the wake's last
    read after it, or, retagged later still, only the starter's own read, which refuses the start
    (item 6), it isn't started, and she and the channel are told."""
    caplog.set_level(logging.INFO, "zab.waker")
    alpha, checks = rig.wakers["alpha"], []
    allows, start = alpha.allows, alpha.ec2.start_instances

    def retag():
        tags = rig.east.vms[0]["Tags"]
        next(t for t in tags if t["Key"] == "participant")["Value"] = "bob"

    def late(**kwargs):
        retag()
        return start(**kwargs)

    if seen == "the starter":
        monkeypatch.setattr(alpha.ec2, "start_instances", late)

    async def retagged(target, uid):
        checks.append(uid)
        if len(checks) == 2 and seen != "the starter":  # the message's own check, then the wake's
            retag()
            if seen == "a poll":
                await alpha.refresh(force=True)
        return await allows(target, uid)

    monkeypatch.setattr(alpha, "allows", retagged)
    await wake(alpha, rig.fake.post_as(20, "hi", "wake"))
    assert len(checks) == 3 and not rig.east.starts()  # the third: `tell_gone`'s
    assert ("result=refused" in caplog.text) == (seen == "the starter")
    told = [m["type"] for m in rig.fake.messages.values() if "`!waker on alice`" in m["content"]]
    assert told == ["private", "stream"]


async def test_wakes_at_once_share_the_wakers_reads(rig, monkeypatch):
    """#1639: twelve participants write in the same moment. Their wakes read EC2 four times
    together, two for the reads before their owner checks and two for those after, not twice
    each; then each start has the starter's own read of its VM. `wake_burst.py` has the times."""
    old, n = rig.wakers["alpha"], 12
    ids = [f"i-{k:017x}" for k in range(n)]
    rig.east.vms[:] = [fakes.vm(i, participant=f"p{k}") for k, i in enumerate(ids)]
    client = StarterClient(str(rig.path), dict.fromkeys(ids, "alpha"), timeout=5)
    zulip = old.targets[0].client
    targets = [
        Target(BotConfig(name=f"codex-p{k}", allow_user_ids=[20]), i, zulip)
        for k, i in enumerate(ids)
    ]
    waker = Waker(targets, client, rig.store, 42, "alpha")
    monkeypatch.setattr(rig.starter.turns["us-east-1"][1], "wait", lambda: 0.0)
    # Two processes on the server, one here: the waker's calls must leave the starter threads.
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(2 * n))
    await waker.refresh(force=True)
    allows, checks, passed = waker.allows, [], asyncio.Event()

    async def together(target, uid):
        allowed = await allows(target, uid)
        checks.append(uid)
        if len(checks) == 2 * n:  # each message's own check, then each wake's
            passed.set()
        if len(checks) > n:
            await passed.wait()
        return allowed

    monkeypatch.setattr(waker, "allows", together)
    rig.east.calls.clear()
    messages = [rig.fake.post_as(20, "hi", "wake") for _ in targets]
    await asyncio.gather(*map(waker.message, targets, messages))
    await asyncio.gather(*waker.tasks.values())
    assert sorted(rig.east.starts()) == [[i] for i in ids]
    reads = [
        next(f["Values"] for f in call["Filters"] if f["Name"] == "instance-id")
        for name, call in rig.east.calls
        if name == "describe_instances"
    ]
    assert sorted(r for r in reads if len(r) == 1) == [[i] for i in ids]  # the starter's own
    # Two each time, not one: the first wake's read is under way when the others ask.
    assert sum(r == ids for r in reads) == 4 and len(reads) == n + 4


@pytest.mark.parametrize("tag", ["bob", "zab-spare-1"])
async def test_two_rows_entries_for_one_vm_each_count_on_their_own(rig, tag):
    """#1407 (Codex round 1): alice's stale entry still names a VM that is bob's now, and bob has
    opted in too. Her message doesn't start it, and she is told; his does, with his bot's ⏰
    alone. While the tag is a spare's, it can't say whose the VM is: it starts for neither."""
    old = rig.wakers["alpha"]
    next(t for t in rig.east.vms[0]["Tags"] if t["Key"] == "participant")["Value"] = tag
    rig.fake.members.append(
        {"user_id": 21, "full_name": "Bob", "email": "b@example.test", "is_bot": False,
         "is_active": True}
    )  # fmt: skip
    alice = old.targets[0]
    bob = Target(BotConfig(name="codex-bob", allow_user_ids=[21]), A, alice.client)
    for order in ([alice, bob], [bob, alice]):  # whichever entry comes last
        waker = Waker(order, old.ec2, rig.store, 42, "alpha")
        await waker.refresh(force=True)
        await waker.message(alice, rig.fake.post_as(20, "hi", "wake"), ["mentioned"])
        await waker.reconsider()
        await asyncio.gather(*waker.tasks.values())
        assert not rig.east.starts()
    message = rig.fake.post_as(21, "hi", "wake")
    for target in (alice, bob):
        await waker.message(target, message, [])
    await waker.reconsider()
    await asyncio.gather(*waker.tasks.values())
    assert rig.east.starts() == ([[A]] if tag == "bob" else [])
    assert len(rig.fake.messages[message["id"]].get("reactions", [])) == (tag == "bob")
    texts = [m["content"] for m in rig.fake.messages.values()]
    assert sum("send `!waker on alice`" in t.replace("Send", "send") for t in texts) == 2
    assert sum("send `!waker on bob`" in t.replace("Send", "send") for t in texts) == (
        0 if tag == "bob" else 2
    )


async def test_a_spare_handed_over_by_hand_starts_by_the_tag_it_was_found_by(rig):
    """#1639, item 3: alice's VM is a spare given to her by hand, whose tag is still the spare's
    (ORGANIZERS §7.2). Her start names that tag, not her slug, which the starter would refuse."""
    tags = rig.east.vms[0]["Tags"]
    next(t for t in tags if t["Key"] == "participant")["Value"] = "zab-spare-1"
    await rig.wakers["alpha"].refresh(force=True)
    message = rig.fake.post_as(20, "hi", "wake")
    await wake(rig.wakers["alpha"], message)
    assert rig.east.starts() == [[A]] and rig.fake.messages[message["id"]]["reactions"]


@pytest.mark.parametrize("seen", ["the waker", "the starter"])
async def test_a_stale_rows_wake_leaves_the_new_owners_message(rig, monkeypatch, seen):
    """#1407, item 1: alice's entry is stale. Her wake finds her VM bob's, by its own read or by
    the starter's refusal of her start, and bob, opted in too, writes while she is being told. Her
    wake ends without a start and drops her message, not his: the next poll starts his VM for it,
    with its ⏰, as a start refused before EC2 was asked begins no cooldown (Codex round 1)."""
    old = rig.wakers["alpha"]
    rig.fake.members.append(
        {"user_id": 21, "full_name": "Bob", "email": "b@example.test", "is_bot": False,
         "is_active": True}
    )  # fmt: skip
    alice = old.targets[0]
    bob = Target(BotConfig(name="codex-bob", allow_user_ids=[21]), A, alice.client)
    waker, posted = Waker([alice, bob], old.ec2, rig.store, 42, "alpha"), []
    await waker.refresh(force=True)
    notify, start = waker.notify, old.ec2.start_instances

    def retag():
        next(t for t in rig.east.vms[0]["Tags"] if t["Key"] == "participant")["Value"] = "bob"

    def late(**kwargs):
        retag()
        return start(**kwargs)

    if seen == "the waker":
        retag()
    else:
        monkeypatch.setattr(old.ec2, "start_instances", late)

    async def meanwhile(target, *args, **params):
        if not posted:
            posted.append(rig.fake.post_as(21, "hi", "wake"))
            await waker.message(bob, posted[0], ["mentioned"])
        return await notify(target, *args, **params)

    monkeypatch.setattr(waker, "notify", meanwhile)
    await waker.message(alice, rig.fake.post_as(20, "hi", "wake"), ["mentioned"])
    await asyncio.gather(*waker.tasks.values())
    assert not rig.east.starts() and list(waker.waiting[A]) == [posted[0]["id"]]
    await waker.refresh(force=True)
    await waker.reconsider()
    await asyncio.gather(*waker.tasks.values())
    assert rig.east.starts() == [[A]] and not waker.waiting
    assert len(rig.fake.messages[posted[0]["id"]]["reactions"]) == 1


async def test_an_answer_without_the_participants_is_no_answer(rig, monkeypatch):
    """#1407: a starter of an earlier release gives states alone: refused as a failed refresh,
    never read as every VM gone, which would tell each participant so."""
    client = rig.wakers["alpha"].ec2
    monkeypatch.setattr(client, "request", lambda payload: {"ok": True, "states": {A: "stopped"}})
    with pytest.raises(StarterError, match="bad-reply"):
        await rig.wakers["alpha"].refresh(force=True)


async def test_a_starter_refusal_is_a_failed_wake(rig, monkeypatch, caplog):
    """Logged with the starter's reason, the workshop and the message (#1017)."""
    caplog.set_level(logging.INFO, "zab.waker")

    def full(*_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(rig.starter, "log_start", full)  # no start without its record
    message = rig.fake.post_as(20, "hi", "wake")
    await wake(rig.wakers["alpha"], message)
    assert "Wake failed (StarterError)" in caplog.text
    assert f"Wake start: workshop=alpha vm={A} bot=codex-alice message={message['id']}" in (
        caplog.text
    )  # fmt: skip
    assert "result=unlogged" in caplog.text and not rig.wakers["alpha"].waiting.get(A)
    assert not rig.east.starts() and not rig.fake.messages[message["id"]].get("reactions")


def refusal(code: str) -> Exception:
    error = Exception()
    error.response = {"Error": {"Code": code}}
    return error


def full(rig, monkeypatch) -> None:
    """The waker's disk is full: its store takes no write, and reads as before."""

    def refuse(*_):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(rig.store, "set", refuse)
    monkeypatch.setattr(rig.store, "delete", refuse)


@pytest.mark.parametrize("code", ["UnauthorizedOperation", "unlogged", "a full disk"])
async def test_a_refused_start_is_told_to_the_organizers_once_a_day(rig, monkeypatch, code):
    """#1746: AWS refuses each start, or the starter can't log one. Alpha's channel is told which,
    once a day a VM, and again if Zulip refused that; alice is answered nothing. So it is too when
    the disk is full, and the waker can't write either (#1639)."""
    if code == "a full disk":
        full(rig, monkeypatch)
        code = "unlogged"
    if code == "unlogged":
        monkeypatch.setattr(starter, "LOG_DIR", "gone")
    for bucket in (rig.starter.bucket, *(b for _, b in rig.starter.turns.values())):
        monkeypatch.setattr(bucket, "wait", lambda: 0.0)  # the starter's pace, a call a second
    rig.east.error = rig.west.error = refusal(code)
    alpha, began = rig.wakers["alpha"], time.time()
    clock = [began]
    monkeypatch.setattr(service, "time", SimpleNamespace(
        time=lambda: clock[0], monotonic=time.monotonic))  # fmt: skip
    notify, sent, lost = alpha.notify, [], [True]

    async def once(target, endpoint="messages", **params):
        sent.append((params["to"], params["topic"], params["content"]))
        return not lost.pop() if lost else await notify(target, endpoint, **params)

    monkeypatch.setattr(alpha, "notify", once)
    text = (
        f"VM {A}, which the waker has for `alice`, was not started: `{code}`. The waker doesn't "
        "ask again by itself, only at a message that `alice` sends a minute or more later. A "
        "deployer needs to look."
    )
    for hours, said in ((0, 1), (1, 2), (2, 2), (24, 2), (26, 3)):  # Zulip refuses the first
        clock[0], rig.clock[0] = began + hours * 3600, 1000 + hours * 3600
        await wake(alpha, rig.fake.post_as(20, "hi"))
        assert sent == [(42, "VM wake failures", text)] * said
    await wake(rig.wakers["beta"], rig.fake.post_as(20, "hi"))  # another VM: its own
    told = [(m["type"], m["content"]) for m in rig.fake.messages.values() if m["content"] != "hi"]
    assert told == [("stream", text)] * 2 + [
        ("stream", text.replace(A, B).replace("`alice`", "`bob`"))
    ]


async def test_a_refused_starts_post_holds_up_no_wake(rig, monkeypatch):
    """#1746 (Codex round 1): while Zulip is slow to take the organizers' post, alice's next
    message, a minute later, isn't dropped with the refused wake: it is asked a start of its own.
    That one, refused too, posts nothing beside the first; and the exit still cancels that."""
    rig.east.error = refusal("UnauthorizedOperation")
    alpha, ahead, sent, held = rig.wakers["alpha"], [0], [], asyncio.Event()
    monkeypatch.setattr(service, "time", SimpleNamespace(
        time=lambda: time.time() + ahead[0], monotonic=time.monotonic))  # fmt: skip

    async def slow(target, endpoint="messages", **params):
        sent.append(params["topic"])
        return await held.wait()

    monkeypatch.setattr(alpha, "notify", slow)
    try:
        for n in (1, 2):
            await alpha.message(alpha.targets[0], rig.fake.post_as(20, "hi"), [])
            async with asyncio.timeout(5):
                while A in alpha.tasks:  # noqa: ASYNC110
                    await asyncio.sleep(0.01)
            assert rig.east.starts() == [[A]] * n and sent == ["VM wake failures"]
            ahead[0], rig.clock[0] = 61, rig.clock[0] + 61
        assert len(alpha.tasks) == 1 and alpha.told(f"refused:{A}")  # an exit now posts no other
    finally:
        held.set()
    await asyncio.gather(*alpha.tasks.values())
    assert not alpha.tasks and alpha.told(f"refused:{A}")


@pytest.mark.parametrize("code", ["unread", "not-stopped", "ReadTimeoutError", "unlogged"])
async def test_a_start_that_is_no_refusal_is_told_to_nobody(rig, monkeypatch, code):
    """#1746: the message of a start whose VM can't be read waits for the next poll; a VM that was
    still stopping, or that a start without an answer started all the same, wasn't refused one.
    A VM that became another row's meanwhile (the last case) has its own notices alone (#1407)."""
    old, vm = rig.wakers["alpha"], rig.east.vms[0]
    bob = Target(BotConfig(name="codex-bob", allow_user_ids=[21]), A, old.targets[0].client)
    waker, starts = Waker([old.targets[0], bob], old.ec2, rig.store, 42, "alpha"), []
    await waker.refresh(force=True)

    async def start(*_):
        starts.append(code)
        if code == "ReadTimeoutError":
            vm["State"]["Name"] = "pending"
        elif code == "unlogged":
            next(t for t in vm["Tags"] if t["Key"] == "participant")["Value"] = "bob"
        return {"ok": False, "error": "aws" if code == "ReadTimeoutError" else code, "code": code}

    monkeypatch.setattr(rig.starter, "start", start)
    await wake(waker, rig.fake.post_as(20, "hi"))
    said = [m["content"] for m in rig.fake.messages.values()]
    assert starts == [code] and said[0] == "hi"
    assert len(said) == (3 if code == "unlogged" else 1)
    assert not any("was not started" in text for text in said)


def capacity() -> Exception:
    error = Exception()
    error.response = {"Error": {"Code": "InsufficientInstanceCapacity"}}
    return error


async def poll(waker: Waker) -> None:
    """One pass of `poll_states`, and the wakes it begins."""
    await waker.refresh(force=True)
    await waker.reconsider()
    await asyncio.gather(*waker.tasks.values())


def away(rig, monkeypatch, how: str):
    """From alpha's next start request on, the starter is away; the function returned brings it
    back. `how`: its socket is gone; systemd has just made it anew, and hasn't given it to the
    waker's group yet; nobody listens on it; or the starter is killed with the request, before it
    recorded a start, once it had recorded one, or after `StartInstances`, which AWS refused for
    capacity or took."""
    client, start = rig.wakers["alpha"].ec2, rig.wakers["alpha"].ec2.start_instances
    kept, dead = rig.path.with_name("kept"), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    served = rig.starter.start

    async def killed(workshop, instance, *rest):
        if how == "recorded":
            rig.starter.starts[instance] = rig.clock[0]
        if how in ("refused", "started"):
            await served(workshop, instance, *rest)
        raise RuntimeError("killed")  # `handle` closes the connection without an answer

    def leaving(**kwargs):
        if how in ("no socket", "nobody") and not kept.exists():
            rig.path.rename(kept)
            if how == "nobody":
                dead.bind(str(rig.path))
        if how == "not the group's":
            rig.path.chmod(0)
        return start(**kwargs)

    def back():
        dead.close()
        if kept.exists():
            kept.replace(rig.path)
        rig.path.chmod(0o600)
        rig.east.error = None
        monkeypatch.setattr(rig.starter, "start", served)
        monkeypatch.setattr(client, "start_instances", start)

    monkeypatch.setattr(client, "start_instances", leaving)
    if how == "refused":
        rig.east.error = capacity()
    if how not in ("no socket", "not the group's", "nobody"):
        monkeypatch.setattr(rig.starter, "start", killed)
    return back


@pytest.mark.parametrize(
    ("how", "result"),
    [
        ("no socket", "FileNotFoundError"),
        pytest.param("not the group's", "PermissionError", marks=pytest.mark.skipif(
            os.geteuid() == 0, reason="root may connect to any socket")),
        ("nobody", "ConnectionRefusedError"),
        ("killed", "no-reply"),
        ("recorded", "no-reply"),
        ("refused", "no-reply"),
        ("started", "no-reply"),
    ],
)  # fmt: skip
async def test_a_start_while_the_starter_is_away_is_asked_for_again(
    rig, monkeypatch, caplog, how, result
):
    """#1639, item 6: a deploy stops the starter while the waker runs. The start that fails leaves
    no cooldown and one line, and its message waits and holds the bot's mark, for the next poll or
    the next run. Then the VM starts, once: a starter killed with its start recorded refuses the
    next one for 30 s, whether AWS had refused it or never got it, and one killed after AWS took
    it finds the VM up."""
    caplog.set_level(logging.INFO, "zab.waker")
    alpha, back = rig.wakers["alpha"], away(rig, monkeypatch, how)
    message = rig.fake.post_as(20, "hi", "wake")
    await wake(alpha, message)
    (record,) = (r for r in caplog.records if r.name == "zab.waker")
    assert record.getMessage().endswith(f"result={result}") and record.exc_info is None
    assert rig.store.get(f"wake:{A}") is None and list(alpha.waiting[A]) == [message["id"]]
    assert alpha.mark("codex-alice") == message["id"] - 1
    back()
    await poll(alpha)
    asked = [[A]] * (how in ("refused", "started"))  # `StartInstances` before the kill
    if how in ("recorded", "refused"):
        assert "result=rate-limited" in caplog.text and rig.east.starts() == asked
        assert rig.store.get(f"wake:{A}") is None and list(alpha.waiting[A]) == [message["id"]]
        rig.clock[0] += starter.INTERVAL
        await poll(alpha)
    await poll(alpha)
    assert rig.east.starts() == [[A]] * (1 + (how == "refused")) and not alpha.waiting.get(A)
    reactions = rig.fake.messages[message["id"]].get("reactions", [])
    assert len(reactions) == (how != "started")  # started unseen: the VM's bridge answers


async def test_a_full_disk_loses_no_wake_and_repeats_no_notice(rig, monkeypatch, caplog):
    """#1639: while the waker's store takes no write, a message whose start finds no starter waits
    for the next poll, which asks again. The minute between two starts holds, for a waker built anew
    in the process too. A VM that became another row's is told of once, and no message for it fails
    its queue, which would give it again."""
    alpha, back = rig.wakers["alpha"], away(rig, monkeypatch, "no socket")
    full(rig, monkeypatch)
    message = rig.fake.post_as(20, "hi", "wake")
    await wake(alpha, message)
    assert list(alpha.waiting[A]) == [message["id"]] and not rig.east.starts()
    back()
    await poll(alpha)
    assert rig.east.starts() == [[A]] and rig.fake.messages[message["id"]]["reactions"]
    rig.east.vms[0]["State"]["Name"] = "stopped"
    anew = Waker(alpha.targets, alpha.ec2, rig.store, 42, "alpha", "waker_states:alpha")
    await anew.refresh(force=True)
    await wake(anew, rig.fake.post_as(20, "hi", "wake"))
    assert rig.east.starts() == [[A]] and rig.store.get(f"wake:{A}") is None
    next(t for t in rig.east.vms[0]["Tags"] if t["Key"] == "participant")["Value"] = "bob"
    await anew.refresh(force=True)
    for _ in range(2):
        await wake(anew, rig.fake.post_as(20, "hi", "wake"))
    said = [m["content"] for m in rig.fake.messages.values() if m["content"] != "hi"]
    assert said == [service.GONE.format(slug="alice"),
                    service.GONE_ALERT.format(instance=A, slug="alice")]  # fmt: skip
    assert caplog.text.count(f"wake:{A} kept in memory") == 1


async def test_with_room_again_the_store_holds_and_memory_lets_go(rig, monkeypatch):
    """#1639: a value kept in memory while the disk was full never stands over the newer one the
    store takes later. An old cooldown that did would hide the new one, and let each message ask."""
    alpha = rig.wakers["alpha"]
    with monkeypatch.context() as while_full:
        full(rig, while_full)
        alpha.save(f"wake:{A}", 1.0)  # long over
        await alpha.refresh(force=True)
    assert alpha.stored(f"wake:{A}") == 1.0 and rig.store.get(f"wake:{A}") is None
    await wake(alpha, rig.fake.post_as(20, "hi", "wake"))
    assert rig.east.starts() == [[A]] and alpha.cooling(A) and not alpha.unsaved
    assert rig.store.get(f"wake:{A}") == alpha.stored(f"wake:{A}") > 1.0


async def test_a_workshops_catch_up_counts_from_before_its_first_reads(monkeypatch):
    """#918: while the first read of EC2 fails, as when the starter isn't up yet, `supervise` makes
    a new waker after each wait, minutes apart in the end. Its bots stopped listening at the first
    try, and after a run that failed, at that run's end."""
    now, seen, fourth = [1000.0], [], asyncio.Event()
    monkeypatch.setattr(cli, "RETRY", 0.0)
    clock = SimpleNamespace(time=lambda: now[0], monotonic=time.monotonic)
    monkeypatch.setattr(cli, "time", clock)

    class Made:
        def __init__(self):
            self.targets, self.source = [], SimpleNamespace(behind=None)

        async def refresh(self, force):
            seen.append(self.source.behind)
            now[0] += 100
            if len(seen) == 4:
                fourth.set()
                await asyncio.sleep(3600)
            if len(seen) < 3:
                raise ConnectionRefusedError

        async def run(self):
            now[0] += 5000
            raise RuntimeError

    task = asyncio.create_task(cli.supervise("alpha", Made))
    await asyncio.wait_for(fourth.wait(), 5)
    task.cancel()
    assert seen == [1000, 1000, 1000, 6300]


async def test_a_start_that_a_hanging_starter_never_answers_is_asked_for_again(
    rig, monkeypatch, caplog
):
    """#1639: the starter reads a start and hangs, past the client's `START_TIMEOUT`. The message
    that asked is over nine minutes old by then, and is given up; one that came meanwhile isn't
    dropped with it, and starts the VM. The first start, which the starter still has, is refused
    when its turn comes, the VM being up."""
    caplog.set_level(logging.INFO, "zab.waker")
    alpha, served, hung = rig.wakers["alpha"], rig.starter.start, asyncio.Event()
    client, ended, refused = alpha.ec2, asyncio.Event(), []
    start = client.start_instances

    async def hang(*args):
        monkeypatch.setattr(rig.starter, "start", served)
        await hung.wait()
        refused.append(await served(*args))
        ended.set()
        return refused[0]

    def short(**kwargs):  # for this start alone: a read of the VMs keeps its own timeout
        monkeypatch.setattr(client, "start_instances", start)
        monkeypatch.setattr(client, "timeout", 0.1)
        try:
            return start(**kwargs)
        finally:
            monkeypatch.setattr(client, "timeout", 5)

    monkeypatch.setattr(starter_client, "START_TIMEOUT", 0.1)
    monkeypatch.setattr(rig.starter, "start", hang)
    monkeypatch.setattr(client, "start_instances", short)
    old, new = (
        rig.fake.post_as(20, text, "wake") | {"timestamp": time.time() - age}
        for text, age in (("hi", 560), ("anyone?", 420))
    )
    try:
        await alpha.message(alpha.targets[0], old, ["mentioned"])
        await wake(alpha, new)  # it joins the wake under way
        assert "result=TimeoutError" in caplog.text and "Wake failed" not in caplog.text
        assert rig.store.get(f"wake:{A}") is None
        assert list(alpha.waiting[A]) == [old["id"], new["id"]]
        await poll(alpha)
        assert "messages=1 (given up: sent over 9 minutes ago)" in caplog.text
        assert rig.east.starts() == [[A]] and not alpha.waiting.get(A)
        marked = [len(rig.fake.messages[m["id"]].get("reactions", [])) for m in (old, new)]
        assert marked == [0, 1]
    finally:  # the starter's end waits for its requests
        hung.set()
    await asyncio.wait_for(ended.wait(), 5)
    assert refused[0]["error"] == "not-stopped" and rig.east.starts() == [[A]]


@pytest.mark.parametrize("change", ["retagged", "retagged late", "up", "gone"])
async def test_a_vm_that_changed_while_the_starter_was_away_is_not_started(
    rig, monkeypatch, caplog, change
):
    """#1634's rule on the retry: between the failed start and the next one, alice's VM becomes
    bob's (seen by the poll, or by the starter alone), comes up, or is terminated."""
    caplog.set_level(logging.INFO, "zab.waker")
    alpha, back = rig.wakers["alpha"], away(rig, monkeypatch, "no socket")
    await wake(alpha, rig.fake.post_as(20, "hi", "wake"))
    back()
    start = alpha.ec2.start_instances

    def retag(**kwargs):
        tags = rig.east.vms[0]["Tags"]
        next(t for t in tags if t["Key"] == "participant")["Value"] = "bob"
        return start(**kwargs) if kwargs else None

    if change == "retagged":
        retag()
    elif change == "retagged late":
        monkeypatch.setattr(alpha.ec2, "start_instances", retag)
    elif change == "up":
        rig.east.vms[0]["State"]["Name"] = "running"
    else:
        rig.east.vms.clear()
    await poll(alpha)
    assert not rig.east.starts() and not alpha.waiting.get(A)
    assert ("result=refused" in caplog.text) == (change == "retagged late")
    told = [m["type"] for m in rig.fake.messages.values() if "`!waker on alice`" in m["content"]]
    assert told == ([] if change == "up" else ["private", "stream"])


@pytest.mark.parametrize(("age", "kept"), [(530, True), (550, True), (550, False), (None, True)])
async def test_a_message_kept_too_long_is_given_up(rig, monkeypatch, caplog, age, kept):
    """#1639, item 8: the starter stays away. Meanwhile each poll fails at its read, and asks for
    nothing. When it is back, a message that a failed start left waiting is given up, in one line,
    once it is older than a catch-up goes back, and Zulip gets nothing; one that waited for another
    reason, or without Zulip's send time, isn't."""
    caplog.set_level(logging.INFO, "zab.waker")
    alpha, back = rig.wakers["alpha"], away(rig, monkeypatch, "no socket")
    message = rig.fake.post_as(20, "hi", "wake") | {"timestamp": time.time()}
    await wake(alpha, message)
    for _ in range(3):
        with pytest.raises(FileNotFoundError):
            await poll(alpha)
    assert len(caplog.records) == 1 and list(alpha.waiting[A]) == [message["id"]]
    entry = alpha.waiting[A][message["id"]]
    assert entry.kept
    entry.sent, entry.kept = age and entry.sent - age, kept
    back()
    await poll(alpha)
    await poll(alpha)
    late = kept and age is not None and age > queues.OLDEST
    assert rig.east.starts() == ([] if late else [[A]]) and not alpha.waiting.get(A)
    said = [r.getMessage() for r in caplog.records if "given up" in r.getMessage()]
    line = f"Wake not started: workshop=alpha vm={A} messages=1 (given up: "
    assert said == [line + "sent over 9 minutes ago)"] * late
    assert not (late and rig.fake.messages[message["id"]].get("reactions"))
    assert not late or list(rig.fake.messages)[-1] == message["id"]


async def test_the_starters_own_read_that_fails_drops_nothing(rig, monkeypatch, caplog):
    """#1407, item 5 (Codex round 2): EC2 doesn't answer the starter's read just before a start.
    The starter says so, `StartInstances` was not called, and the message waits: the next poll
    wakes the VM, with no minute's cooldown."""
    caplog.set_level(logging.INFO)
    alpha, describe, reads = rig.wakers["alpha"], rig.east.describe_instances, []

    def flaky(**kwargs):
        reads.append(kwargs)
        if len(reads) == 3:  # the wake's two reads, then the starter's own
            raise TimeoutError
        return describe(**kwargs)

    monkeypatch.setattr(rig.east, "describe_instances", flaky)
    message = rig.fake.post_as(20, "hi", "wake")
    await wake(alpha, message)
    assert not rig.east.starts() and list(alpha.waiting[A]) == [message["id"]]
    assert "result=unread" in caplog.text
    assert f"Can't start {A}: it can't be read (TimeoutError)" in caplog.text
    await alpha.refresh(force=True)
    await alpha.reconsider()
    await asyncio.gather(*alpha.tasks.values())
    assert rig.east.starts() == [[A]] and not alpha.waiting
    assert len(rig.fake.messages[message["id"]]["reactions"]) == 1


async def test_capacity_failures_retry_through_the_starter(rig, monkeypatch):
    """InsufficientInstanceCapacity three times: the waker's retries after 60 and 120 s pass the
    starter's own limit, then the owner and alpha's organizers channel are told."""
    rig.east.error = capacity()
    monkeypatch.setattr(
        service, "time", SimpleNamespace(time=lambda: rig.clock[0], monotonic=lambda: rig.clock[0])
    )
    sleep = asyncio.sleep

    async def advance(delay):
        rig.clock[0] += delay
        await sleep(0)

    monkeypatch.setattr(service.asyncio, "sleep", advance)
    await wake(rig.wakers["alpha"], rig.fake.post_as(20, "hi", "wake"))
    assert rig.east.starts() == [[A]] * 3
    notices = [
        m for m in rig.fake.messages.values() if "InsufficientInstanceCapacity" in m["content"]
    ]
    assert [(m["stream_id"], m["subject"]) for m in notices] == [(42, "VM wake failures")]
    assert any(service.FAILED == m["content"] for m in rig.fake.messages.values())


async def test_the_queue_source_is_the_wakers_only_input(rig):
    """ADMIN §11.4: replacing `BotQueues` changes where messages come from, nothing else."""
    alpha = rig.wakers["alpha"]
    message = rig.fake.post_as(20, "hi", "wake")

    class Source:
        async def run(self, deliver):
            await deliver(alpha.targets[0], message, ["mentioned"])
            await asyncio.gather(*alpha.tasks.values())
            raise LookupError("delivered")  # ends run(): the TaskGroup cancels the poll

    alpha.source = Source()
    with pytest.raises(ExceptionGroup) as ended:
        await alpha.run()
    assert ended.group_contains(LookupError, match="delivered")
    assert rig.east.starts() == [[A]]


# ------------------------------------------------- one workshop's failure stays its own


async def test_a_workshop_the_starter_does_not_know_leaves_the_others_running(
    rig, monkeypatch, caplog, tmp_path
):
    """Review on #343: gamma is not in admin.toml (retired, or not loaded yet). Its waker logs
    once and retries with a backoff, not in a hot loop; alpha's runs and wakes its VM, and the
    status file shows gamma never checked."""
    monkeypatch.setattr(cli, "PUBLISH", 0.01)
    monkeypatch.setattr(cli, "RETRY", 0.01)
    monkeypatch.setattr(cli, "RETRY_MAX", 0.04)
    rig.fake.poll_timeout = 5.0  # alpha's real queue long-polls, as Zulip does
    client = StarterClient(str(rig.path), {A: "alpha", G: "gamma"}, timeout=5)
    asked, request = [], client.request

    def counting(payload):
        asked.append((payload["workshop"], time.monotonic()))
        return request(payload)

    monkeypatch.setattr(client, "request", counting)
    built, zulips = {}, []

    def maker(name, instance):
        def make():
            zulip = ZulipClient("https://zulip.example", "b", "d", transport=rig.fake.transport)
            zulips.append((name, zulip))
            bot = BotConfig(name="codex-alice", allow_user_ids=[20])
            key = f"waker_states:{name}"
            built[name] = Waker([Target(bot, instance, zulip)], client, rig.store, 42, name, key)
            return built[name]

        return make

    status = tmp_path / "waker.json"
    fleets = [
        cli.Fleet(name, 42, [(BotConfig(name=f"codex-{name}"), instance)])
        for name, instance in (("alpha", A), ("gamma", G))
    ]
    config = {"starter": str(rig.path), "status_file": str(status), "fleets": fleets}
    path = tmp_path / "config.toml"
    path.write_text("unchanged")
    makers = [("alpha", maker("alpha", A)), ("gamma", maker("gamma", G))]
    task = asyncio.create_task(cli.serve(makers, path, config, [], rig.store))
    for _ in range(500):
        if sum(w == "gamma" for w, _ in asked) >= 10 and built.get("alpha") and status.exists():
            break
        await asyncio.sleep(0.01)
    message = rig.fake.post_as(20, "hi", "wake")
    await wake(built["alpha"], message)
    assert rig.east.starts() == [[A]] and not task.done()
    report = json.loads(status.read_text())
    assert [(w["name"], w["checked_at"] is None) for w in report["workshops"]] == [
        ("alpha", False),
        ("gamma", True),
    ]
    assert caplog.text.count("Workshop gamma: no waker (unknown-workshop)") == 1
    gamma = [t for w, t in asked if w == "gamma"]
    assert len(gamma) <= (gamma[-1] - gamma[0]) / 0.04 + 3  # backed off to RETRY_MAX
    closed = [z.http.is_closed for name, z in zulips if name == "gamma"]
    assert all(closed[:-1])  # each failed waker's Zulip clients closed before the next
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_a_failing_waker_is_rebuilt_and_never_stops_another(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(cli, "RETRY", 0.01)
    monkeypatch.setattr(cli, "RETRY_MAX", 0.02)
    builds, running = [], asyncio.Event()

    class Broken:
        targets: ClassVar[list] = []
        source = SimpleNamespace()

        def __init__(self):
            builds.append(self)

        async def refresh(self, force=False):
            pass

        async def run(self):
            raise RuntimeError("down")

    class Healthy(Broken):
        async def run(self):
            running.set()
            await asyncio.Event().wait()

    path = tmp_path / "config.toml"
    path.write_text("unchanged")
    task = asyncio.create_task(cli.serve([("b", Broken), ("h", Healthy)], path, {}, [], None))
    for _ in range(300):
        if sum(type(b) is Broken for b in builds) >= 4:
            break
        await asyncio.sleep(0.01)
    assert running.is_set() and not task.done()
    assert sum(type(b) is Healthy for b in builds) == 1  # never rebuilt: it never failed
    assert caplog.text.count("Workshop b: no waker (RuntimeError)") == 1
    assert caplog.text.count("Workshop h:") == 0  # healthy: nothing to say
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def test_ready_at_moves_only_once_a_waker_has_run_a_minute(tmp_path, monkeypatch):
    """#717: a workshop's `ready_at` is the first start's until its waker has run `UP_AFTER`,
    then moves with each write; a waker killed at every start (Nov 1) never moves it, and the
    store keeps it across restarts. `forget` drops those of workshops opted out."""
    clock = [1000.0]
    monkeypatch.setattr(cli, "time", SimpleNamespace(time=lambda: clock[0]))
    store, names = Store(tmp_path), ["alpha", "beta"]
    cli.ready(store, names, {})  # the first start: no ready_at yet
    assert [store.get(f"{service.READY}{n}") for n in names] == [1000.0, 1000.0]
    clock[0] = 1030.0
    cli.ready(store, names, {"alpha": 1000.0})  # alpha has run 30 s
    assert store.get(f"{service.READY}alpha") == 1000.0
    clock[0] = 1000.0 + cli.UP_AFTER
    cli.ready(store, names, {"alpha": 1000.0})
    assert store.get(f"{service.READY}alpha") == clock[0]
    clock[0] = 5000.0  # beta killed at every start since: each start writes, none moves it
    for _ in range(3):
        cli.ready(store, names, {"beta": clock[0]})
        clock[0] += 15
    assert store.get(f"{service.READY}beta") == 1000.0
    store.set(f"{service.READY}alpha", "damaged")  # damaged: a fresh start's
    cli.ready(store, ["alpha"], {})
    assert store.get(f"{service.READY}alpha") == clock[0]
    fleets = [cli.Fleet(n, 42, []) for n in names]
    report = cli.report({"starter": "s", "fleets": fleets}, [], store)
    assert [(w["name"], w["ready_at"]) for w in report["workshops"]] == [
        ("alpha", clock[0]),
        ("beta", 1000.0),
    ]
    service.forget(store, set(), {f"{k}alpha" for k in (service.STATES, service.READY)})
    assert store.get(f"{service.READY}alpha") == clock[0]
    assert store.get(f"{service.READY}beta") is None
    store.close()


async def test_ready_at_waits_for_a_read_that_works_after_a_poll_that_failed(rig, monkeypatch):
    """#1746: it never moves back (Codex round 1); and a wake's read that fails doesn't hold it, as
    a slow Zulip may keep the next one away for minutes (round 2)."""
    alpha, works, clock = rig.wakers["alpha"], rig.wakers["alpha"].ec2, [1000.0]
    monkeypatch.setattr(cli, "time", SimpleNamespace(time=lambda: clock[0]))

    async def after(read, ec2):
        monkeypatch.setattr(alpha, "ec2", ec2)
        with contextlib.suppress(AttributeError):
            await read()
        clock[0] += 30
        cli.ready(rig.store, ["alpha"], {"alpha": 0.0})
        return rig.store.get(f"{service.READY}alpha")

    def wakes():
        return alpha.refresh(force=True)

    assert await after(alpha.poll, works) == 1030.0
    assert await after(wakes, object()) == 1060.0
    assert await after(alpha.poll, object()) == await after(wakes, object()) == 1060.0
    assert await after(wakes, works) == 1150.0


async def test_the_status_file_shows_a_waker_that_never_stays_up(tmp_path, monkeypatch):
    """#717: the status file is written at once and every `PUBLISH`, a failing waker's too, but
    only the waker that runs moves its workshop's `ready_at`."""
    monkeypatch.setattr(cli, "PUBLISH", 0.01)
    monkeypatch.setattr(cli, "RETRY", 0.01)
    monkeypatch.setattr(cli, "RETRY_MAX", 0.02)
    monkeypatch.setattr(cli, "UP_AFTER", 0.05)

    class Broken:
        targets: ClassVar[list] = []
        source = SimpleNamespace()

        async def refresh(self, force=False):
            pass

        async def run(self):
            await asyncio.sleep(0.01)
            raise MemoryError  # killed before it has run `UP_AFTER`

    class Healthy(Broken):
        async def run(self):
            await asyncio.Event().wait()

    store, status = Store(tmp_path / "state"), tmp_path / "waker.json"
    fleets = [cli.Fleet(n, 42, []) for n in ("b", "h")]
    config = {"starter": "s", "status_file": str(status), "fleets": fleets}
    path = tmp_path / "config.toml"
    path.write_text("unchanged")
    serve = cli.serve([("b", Broken), ("h", Healthy)], path, config, [], store)
    task = asyncio.create_task(serve)
    up: dict = {}
    for _ in range(300):
        await asyncio.sleep(0.01)
        report = json.loads(status.read_text()) if status.exists() else {"workshops": []}
        up = {w["name"]: w["ready_at"] for w in report["workshops"]}
        if up and up["h"] > up["b"] + 0.2:
            break
    assert up["h"] > up["b"] + 0.2 and report["written_at"] > up["b"] + 0.2 and not task.done()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    store.close()


@pytest.mark.parametrize("response", ["odd", None, {"Error": "odd"}, {"Error": {"Code": 7}}])
async def test_an_odd_error_never_escapes_the_supervisor(tmp_path, monkeypatch, caplog, response):
    """#348: an exception whose `response` is not botocore's shape is logged by its class, and
    the other workshop's waker runs on."""
    monkeypatch.setattr(cli, "RETRY", 0.01)
    monkeypatch.setattr(cli, "RETRY_MAX", 0.02)
    running, tries = asyncio.Event(), []

    class Odd(Exception):
        pass

    class Failing:
        targets: ClassVar[list] = []
        source = SimpleNamespace()

        async def refresh(self, force=False):
            tries.append(1)
            error = Odd()
            error.response = response
            raise error

    class Healthy(Failing):
        async def refresh(self, force=False):
            pass

        async def run(self):
            running.set()
            await asyncio.Event().wait()

    path = tmp_path / "config.toml"
    path.write_text("unchanged")
    task = asyncio.create_task(cli.serve([("o", Failing), ("h", Healthy)], path, {}, [], None))
    for _ in range(300):
        if len(tries) >= 3 and running.is_set():
            break
        await asyncio.sleep(0.01)
    assert len(tries) >= 3 and running.is_set() and not task.done()
    assert caplog.text.count("Workshop o: no waker (Odd)") == 1
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert cli.error_code(Odd()) == "Odd"


def test_run_waits_for_a_missing_config(tmp_path, admin_ids, monkeypatch, caplog):
    """A fresh server: `--wait-for-config` (the admin server's unit) waits and logs once; without
    it a missing config fails as it always has."""
    caplog.set_level(logging.INFO)
    path, sleeps, ran = tmp_path / "waker" / "config.toml", [], []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            admin_config(tmp_path / "waker")  # push_waker.py --config-dir writes it

    monkeypatch.setattr(cli.time, "sleep", sleep)
    monkeypatch.setattr(cli, "run_fleets", lambda *args: ran.append(args))
    monkeypatch.setattr(cli, "setup_logging", lambda: None)
    assert cli.main(["run", "--wait-for-config", "--config", str(path)]) == 0
    assert sleeps == [cli.WAIT, cli.WAIT] and len(ran) == 1
    assert caplog.text.count("No config at") == 1
    with pytest.raises(FileNotFoundError):
        cli.main(["run", "--config", str(tmp_path / "missing.toml")])


# ------------------------------------------------- the process: no SDK, status file, restart


def test_starter_mode_runs_without_an_aws_sdk(tmp_path, admin_ids, monkeypatch):
    """boto3 and botocore can't even be imported: starter mode never tries."""
    for name in ("boto3", "botocore", "botocore.config"):
        monkeypatch.setitem(sys.modules, name, None)
    seen = []

    async def serve(fleets, path, config, entries, store):
        for name, make in fleets:
            waker = make()
            seen.append((name, waker.organizers, waker.states_key, type(waker.ec2).__name__))
            assert waker.tag["Value"] == name
            assert waker.opted_in == path.stat().st_mtime  # the catch-up's start (#403)
            for target in waker.targets:
                await target.client.close()

    monkeypatch.setattr(cli, "serve", serve)
    monkeypatch.setattr(cli, "setup_logging", lambda: None)
    path = admin_config(tmp_path)
    assert cli.main(["run", "--config", str(path)]) == 0
    assert seen == [
        ("alpha", 42, "waker_states:alpha", "StarterClient"),
        ("beta", 43, "waker_states:beta", "StarterClient"),
    ]
    with pytest.raises(ImportError):
        import boto3  # noqa: F401


@pytest.mark.parametrize("workshops", [True, False], ids=["two workshops", "none left"])
def test_the_start_forgets_what_is_no_longer_opted_in(tmp_path, admin_ids, monkeypatch, workshops):
    """#403, reviewer on #405: `waker run` drops the catch-up marks of the bots its config doesn't
    list and the snapshots of the workshops it doesn't, after the last opt-out too (the waker
    then idles); the rest of its store stays."""
    path = admin_config(tmp_path)
    if not workshops:
        path.write_text(path.read_text().split("[[workshop]]")[0])
    store = Store(tmp_path / "state")
    for name in ("codex-alice", "claude-bob", "codex-gone"):
        store.set(f"{service.MARK}{name}", 7)
    for name in ("alpha", "gamma"):
        store.set(f"{service.STATES}{name}", {"at": 1.0, "states": {}})
    store.set(f"wake:{A}", 5.0)
    store.close()

    async def serve(fleets, path, config, entries, store):
        pass

    monkeypatch.setattr(cli, "serve", serve)
    monkeypatch.setattr(cli, "setup_logging", lambda: None)
    assert cli.main(["run", "--config", str(path)]) == 0
    store = Store(tmp_path / "state")
    kept = {row["key"] for row in store.rows("kv")}
    store.close()
    listed = {"waker_mark:codex-alice", "waker_mark:claude-bob", "waker_states:alpha"}
    assert kept == {f"wake:{A}"} | (listed if workshops else set())


def test_the_report_follows_the_mode(tmp_path):
    """Direct mode accepts unknown keys: one named `fleets` must not change its report."""
    store = Store(tmp_path)
    entries = [(BotConfig(name="codex-a"), A)]
    assert set(cli.report({"fleets": "stray"}, entries, store)) == {"checked_at", "bots"}
    store.close()


def test_waker_selfcheck_needs_no_config(capsys):
    """deploy.sh's check of a new release (#348): no config, no state, no network."""
    assert cli.main(["selfcheck", "--config", "/nonexistent/config.toml"]) == 0
    assert capsys.readouterr().out == "waker selfcheck: OK, 14 modules\n"


def test_waker_status_by_workshop(tmp_path, admin_ids, capsys):
    path = admin_config(tmp_path)
    store = Store(tmp_path / "state")
    store.set("waker_states:beta", {"at": 5, "states": {B: "stopped"}})
    store.set(f"wake:{B}", 4)
    store.close()
    assert cli.main(["status", "--config", str(path)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [w["name"] for w in report["workshops"]] == ["alpha", "beta"]
    assert report["workshops"][0]["checked_at"] is None
    assert report["workshops"][1]["bots"][1] == {
        "bot": "claude-bob",
        "instance": B,
        "state": "stopped",
        "last_wake_attempt": 4,
    }


async def test_the_status_file_and_the_exit_on_a_new_config(
    tmp_path, admin_ids, monkeypatch, caplog
):
    """The status file is 0640 and takes its setgid directory's group (zab-admin on the server);
    a new config ends the process for systemd to restart it, the wakers cancelled."""
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(cli, "PUBLISH", 0.01)
    status = tmp_path / "status"
    status.mkdir()
    other = [g for g in os.getgroups() if g != os.getegid()]
    if other:
        os.chown(status, -1, other[0])
    status.chmod(0o2750)
    path = admin_config(tmp_path, status=status / "waker.json")
    config, entries = cli.load(path)
    store = Store(tmp_path / "state")
    cancelled = asyncio.Event()

    class Idle:
        targets: ClassVar[list] = []
        source = SimpleNamespace()

        async def refresh(self, force=False):
            pass

        async def run(self):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    fleets = [("alpha", Idle), ("beta", Idle)]
    task = asyncio.create_task(cli.serve(fleets, path, config, entries, store))
    for _ in range(200):
        if (status / "waker.json").exists():
            break
        await asyncio.sleep(0.01)
    info = (status / "waker.json").stat()
    assert stat.S_IMODE(info.st_mode) == 0o640 and info.st_gid == status.stat().st_gid
    assert [w["name"] for w in json.loads((status / "waker.json").read_text())["workshops"]] == [
        "alpha",
        "beta",
    ]
    assert [p.name for p in status.iterdir()] == ["waker.json"]  # no temporary left
    path.write_text(path.read_text() + "\n")
    await asyncio.wait_for(task, 2)
    assert cancelled.is_set() and "Config changed" in caplog.text
    config["status_file"] = str(tmp_path / "missing" / "waker.json")
    path.write_text(path.read_text() + "\n")
    task = asyncio.create_task(cli.serve(fleets[:1], path, config, entries, store))
    await asyncio.sleep(0.05)
    path.write_text(path.read_text() + "\n")
    await asyncio.wait_for(task, 2)
    assert "Status file not written (FileNotFoundError)" in caplog.text
    store.close()


def test_at_most_six_calls_are_out_and_no_name_lookup_waits_for_them(tmp_path, monkeypatch):
    """#1639, item 2: a start's answer is waited for `START_TIMEOUT` seconds, which holds for the
    reads that can be ahead of it, its run's and, after a restart, the last run's (`2 * CALLS - 1`),
    its own and `StartInstances`, 30 s each. That bound is every workshop's together, however many
    CPUs the host has. #918: while the starter answers none of them, and more wait for a thread, a
    name lookup, which every new connection to Zulip needs, is answered at once."""
    assert (2 * starter_client.CALLS - 1 + 2) * 30 < starter_client.START_TIMEOUT
    out, answer, six = [], threading.Event(), threading.Event()

    class Starter(starter_client.StarterClient):
        def describe_instances(self, *, Filters):
            out.append(Filters)
            if len(out) == starter_client.CALLS:
                six.set()
            assert answer.wait(10)
            return {"Reservations": []}

    async def serve(makers, *_):
        reads = [asyncio.create_task(make().refresh(force=True)) for _, make in makers]
        loop = asyncio.get_running_loop()
        assert await loop.run_in_executor(waiting, six.wait, 10)
        assert await asyncio.wait_for(loop.getaddrinfo("127.0.0.1", 443), 5)
        assert len(out) == starter_client.CALLS
        answer.set()
        await asyncio.gather(*reads)

    waiting = ThreadPoolExecutor(1)
    monkeypatch.setattr(starter_client, "StarterClient", Starter)
    monkeypatch.setattr(cli, "serve", serve)
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    fleets = [cli.Fleet(f"ws{n}", 42, []) for n in range(20)]
    path, store = write(tmp_path / "config.toml", ""), Store(tmp_path)
    try:
        cli.run_fleets(path, {"starter": "", "fleets": fleets}, [], store)
    finally:
        answer.set()
        store.close()
    assert len(out) == 20


async def test_a_restart_loses_no_wake_whose_start_waits_for_a_thread(rig, tmp_path, monkeypatch):
    """#1639: five participants write at once, and the waker has two threads. A new config ends its
    run with two starts under way and three waiting for a thread. None leaves a cooldown, so the
    next run, on the same store, catches up on the five messages and asks for the five starts.
    Those that waited are never made by the first run; for the two under way, the starter gets two
    requests each, and starts nothing twice."""
    ids = [f"i-{k:017x}" for k in range(5)]
    rig.east.vms[:] = [fakes.vm(i, participant=f"p{k}") for k, i in enumerate(ids)]
    for bucket in (rig.starter.bucket, rig.starter.turns["us-east-1"][1]):
        monkeypatch.setattr(bucket, "wait", lambda: 0.0)  # their pacing takes seconds
    monkeypatch.setattr(cli, "PUBLISH", 0.01)
    zulip = rig.wakers["alpha"].targets[0].client
    path = write(tmp_path / "waker.toml", "")
    sent = {
        f"codex-p{k}": rig.fake.post_as(20, "hi", "wake") | {"timestamp": time.time()}
        for k in range(5)
    }

    async def recent(target, senders, after, *_):
        message = sent[target.bot.name]
        return [message] if after is None or message["id"] > after else []

    monkeypatch.setattr(queues, "recent", recent)
    began, release, client = [], threading.Event(), StarterClient(str(rig.path), {}, timeout=5)
    client.workshops = dict.fromkeys(ids, "alpha")
    start = client.start_instances

    def slow(**kwargs):
        began.extend(kwargs["InstanceIds"])
        assert release.wait(10)
        return start(**kwargs)

    monkeypatch.setattr(client, "start_instances", slow)
    pool = ThreadPoolExecutor(2)

    class Source(queues.BotQueues):
        """A registration's catch-up, without its queue."""

        async def listen(self, target, deliver):
            where = self.since(target)
            await queues.catch_up(target, deliver, where, set(), 10**6)
            self.done(target)
            await asyncio.Event().wait()

    def make():
        targets = [
            Target(BotConfig(name=f"codex-p{k}", allow_user_ids=[20]), i, zulip)
            for k, i in enumerate(ids)
        ]
        waker = Waker(targets, client, rig.store, 42, "alpha", opted_in=time.time() - 60, pool=pool)
        waker.source = Source(targets, waker.since, waker.settled)
        waker.source.began = time.monotonic()
        return waker

    async def run(until):
        """The waker's run, until `until()`; then its config changes."""
        serving = asyncio.create_task(cli.serve([("alpha", make)], path, {}, [], rig.store))
        for _ in range(500):
            if until():
                break
            await asyncio.sleep(0.01)
        assert until()
        path.write_text(path.read_text() + "#\n")
        await asyncio.wait_for(serving, 5)

    def cooled():
        return [i for i in ids if rig.store.get(f"wake:{i}") is not None]

    monkeypatch.setattr(zulip, "close", lambda: asyncio.sleep(0))  # one client, two runs
    await run(lambda: len(began) == 2 and len(cooled()) == 5)
    first = list(began)
    assert not cooled()
    pool = ThreadPoolExecutor(8)  # `slow` has the first run's two threads still

    def answered():
        if len(began) == 7:  # the second run's five too
            release.set()
        return len(rig.east.starts()) == 5

    await run(answered)
    assert sorted(began) == sorted(ids + first)
    assert sorted(rig.east.starts()) == [[i] for i in ids]


@pytest.mark.parametrize("started", [False, True])
async def test_a_wake_cut_short_between_its_tries_leaves_no_cooldown(rig, monkeypatch, started):
    """#1639: the run ends while a wake waits a minute to try again, AWS having had no capacity:
    without its cooldown, the next run doesn't drop the message, and the starter still holds the
    VM's next start for 30 s. Cut short in its acknowledgments, once the VM was started, a wake
    keeps its cooldown."""
    alpha, reached = rig.wakers["alpha"], asyncio.Event()
    if not started:
        rig.east.error = capacity()

    async def halt(*_):
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(alpha, "acknowledge", halt)
    monkeypatch.setattr(service, "asyncio", SimpleNamespace(**vars(asyncio) | {"sleep": halt}))
    await alpha.message(alpha.targets[0], rig.fake.post_as(20, "hi", "wake"), ["mentioned"])
    await asyncio.wait_for(reached.wait(), 5)
    assert rig.east.starts() == [[A]] and rig.store.get(f"wake:{A}") is not None
    (task,) = alpha.tasks.values()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert (rig.store.get(f"wake:{A}") is not None) == started


def test_a_waker_that_stops_waits_for_no_start(sockdir, tmp_path, monkeypatch):
    """A new config ends the waker while six starts are out and EC2 hangs, more waiting behind
    them. The process waits for its threads, up to `START_TIMEOUT`, and the next run catches up on
    five minutes alone: it ends at once instead. The starter makes the starts it has read
    all the same."""
    ids = [f"i-{k:017x}" for k in range(8)]
    ec2, answer = fakes.FakeEc2(*[fakes.vm(i) for i in ids]), threading.Event()
    describe, reading, six = ec2.describe_instances, [], threading.Event()

    def hung(**kwargs):
        reading.append(kwargs)
        assert answer.wait(30)
        return describe(**kwargs)

    ec2.describe_instances = hung
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(sockdir / "start.sock"))
    listener.listen()
    (tmp_path / starter.LOG_DIR).mkdir()
    regions = {"us-east-1": starter.Ec2(ec2), "us-west-2": starter.Ec2(ec2)}
    running = starter.Starter(parse_admin_config(fakes.CONFIG), regions, tmp_path, {os.getuid()})
    monkeypatch.setattr(running.turns["us-east-1"][1], "wait", lambda: 0.0)
    asked, answered = [], running.answer

    async def counted(request, peer=None):
        asked.append(request["instance"])
        if len(asked) == THREADS:
            six.set()
        return await answered(request, peer)

    running.answer = counted
    loop = asyncio.new_event_loop()
    serving = loop.create_task(running.serve(listener))

    def starter_process():
        with contextlib.suppress(asyncio.CancelledError):
            loop.run_until_complete(serving)
        loop.close()

    process = threading.Thread(target=starter_process)
    process.start()
    clients, client = [], starter_client.StarterClient
    monkeypatch.setattr(
        starter_client, "StarterClient", lambda *a: clients.append(client(*a)) or clients[0]
    )

    waiting = ThreadPoolExecutor(1)

    async def serve(makers, *_):
        """`cli.serve` with eight wakes at their start, when the config changes."""
        ((_, make),), start = makers, clients[0].start_instances
        call = make().call
        wakes = [
            asyncio.create_task(call(start, InstanceIds=[i], participant="alice")) for i in ids
        ]
        assert await asyncio.get_running_loop().run_in_executor(waiting, six.wait, 10)
        for wake in wakes:
            wake.cancel()
        await asyncio.gather(*wakes, return_exceptions=True)

    monkeypatch.setattr(cli, "serve", serve)
    monkeypatch.setattr(cli.ZulipClient, "from_zuliprc", lambda path: None)
    fleet = cli.Fleet("alpha", 42, [(BotConfig(name="codex-alice"), i) for i in ids])
    config = {"starter": str(sockdir / "start.sock"), "fleets": [fleet]}
    late = threading.Timer(10, answer.set)  # EC2 answers then, whatever the waker waits for
    late.start()
    store = Store(tmp_path)
    try:
        cli.run_fleets(write(tmp_path / "config.toml", ""), config, [], store)
        assert not answer.is_set() and not ec2.starts()
        # a seventh, whose thread took it before the exit and sends it only now
        last = next(i for i in ids if i not in asked)
        with pytest.raises(StarterError, match="closed"):
            clients[0].start_instances(InstanceIds=[last], participant="alice")
        assert not answer.is_set()
        answer.set()
        for _ in range(1000):
            if len(ec2.starts()) > THREADS:
                break
            time.sleep(0.01)
        assert sorted(ec2.starts()) == sorted([i] for i in {*asked, last})
        assert len(asked) == THREADS + 1
    finally:
        late.cancel()
        answer.set()
        store.close()
        loop.call_soon_threadsafe(serving.cancel)
        process.join(10)


def test_a_sigterm_ends_the_run_as_a_new_config_does(tmp_path, monkeypatch, caplog):
    """#1639: `systemctl restart` (a deploy, a library update) cancels the run, by which a wake
    cut short takes its cooldown back
    (`test_a_restart_loses_no_wake_whose_start_waits_for_a_thread`), and closes the client, rather
    than kill the process with every cooldown stored."""
    clients, client, cancelled = [], starter_client.StarterClient, []
    monkeypatch.setattr(
        starter_client, "StarterClient", lambda *a: clients.append(client(*a)) or clients[0]
    )

    async def serve(*_):
        os.kill(os.getpid(), signal.SIGTERM)
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.append(clients[0].closed)
            raise

    monkeypatch.setattr(cli, "serve", serve)
    caplog.set_level(logging.INFO)
    before = signal.signal(signal.SIGTERM, lambda *_: None)  # unhandled, it would end pytest
    try:
        config = {"starter": str(tmp_path / "start.sock"), "fleets": []}
        cli.run_fleets(write(tmp_path / "config.toml", ""), config, [], None)
    finally:
        signal.signal(signal.SIGTERM, before)
    assert cancelled == [False] and clients[0].closed
    assert "Stopped by SIGTERM: exiting" in caplog.text


def test_only_direct_mode_imports_the_aws_sdk():
    """Every import of boto3 or botocore in zab.waker is in `main`, after the starter-mode
    branch has returned."""
    found = []
    for path in sorted((ROOT / "src/zab/waker").glob("*.py")):
        tree = ast.parse(path.read_text())
        for function in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)] + [tree]:
            body = function.body if function is not tree else tree.body
            for node in body if function is tree else ast.walk(function):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                if any(n.split(".")[0] in ("boto3", "botocore") for n in names):
                    found.append((path.name, getattr(function, "name", "<module>"), node.lineno))
    assert sorted({(f, fn) for f, fn, _ in found}) == [("__main__.py", "main")]
    source = (ROOT / "src/zab/waker/__main__.py").read_text().splitlines()
    branch = next(i for i, line in enumerate(source, 1) if 'if "starter" in config:' in line)
    assert all(line > branch for _, _, line in found)


def test_the_wakers_import_closure_is_pinned():
    """ADMIN §1.6: once the waker runs on the admin server, its import closure joins the diff
    Drew reviews before he signs a release (and deploy.sh's release paths). A change here is
    deliberate."""
    spec = importlib.util.spec_from_file_location(
        "admin_imports", ROOT / "tests/admin/test_admin_imports.py"
    )
    imports = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(imports)
    modules, third, dynamic = imports.closure(ROOT / "src", "zab.waker")
    assert modules == {
        "zab", "zab.config", "zab.core", "zab.core.metrics", "zab.core.store", "zab.core.types",
        "zab.core.watchdog", "zab.waker", "zab.waker.__main__", "zab.waker.queues",
        "zab.waker.service", "zab.waker.starter_client", "zab.zulip", "zab.zulip.budget",
        "zab.zulip.client", "zab.zulip.poster",
        # #683: how a message addresses bots, the bridge's own reading, and its code protection
        "zab.core.addressing", "zab.render", "zab.render.code",
    }  # fmt: skip
    assert third == {"boto3", "botocore", "httpx"} and dynamic == []

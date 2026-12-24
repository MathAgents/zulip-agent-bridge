import asyncio
import json
import logging
import os
import signal
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from zab.config import BotConfig
from zab.core.store import Store
from zab.waker import __main__ as cli
from zab.waker import service

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    "mode,uid", [(0o100600, 0), (0o100644, 0), (0o100600, 1000), (0o120600, 0)]
)
def test_private_files_require_root_0600_regular(monkeypatch, mode, uid):
    monkeypatch.setattr(Path, "lstat", lambda _: SimpleNamespace(st_mode=mode, st_uid=uid))
    if mode == 0o100600 and uid == 0:
        cli.private_file(Path("decoy"))
    else:
        with pytest.raises(ValueError, match="root-owned regular"):
            cli.private_file(Path("decoy"))


def test_status_uses_saved_state_without_sdk_or_credentials(tmp_path, monkeypatch, capsys):
    config = {"state_dir": str(tmp_path)}
    bot = BotConfig(name="codex-test", zuliprc="never-read")
    monkeypatch.setattr(cli, "load", lambda _: (config, [(bot, "i-01234567")]))
    with_store = Store(tmp_path)
    with_store.set("waker_states", {"at": 123, "states": {"i-01234567": "stopped"}})
    with_store.set("wake:i-01234567", 120)
    with_store.close()
    assert cli.main(["status"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report == {
        "checked_at": 123,
        "bots": [
            {
                "bot": "codex-test",
                "instance": "i-01234567",
                "state": "stopped",
                "last_wake_attempt": 120,
            }
        ],
    }


@pytest.mark.parametrize(
    "name,ok",
    [("codex-alice", True), ("claude-zab-test", True),
     *[(n, False) for n in ("bot", "alice", "codex", "codex-", "gemini-alice")]],
)  # fmt: skip
def test_a_bot_name_without_its_rows_slug_is_refused(name, ok):
    """#1407, item 3: the waker compares a VM's `participant` tag with the slug in the bot's name;
    an entry without one, renamed by hand, would start whichever row's VM it names."""
    row = {"name": name, "instance_id": "i-01234567", "zuliprc": "decoy", "allow_user_ids": [20]}
    if ok:
        assert cli.entry(row, set(), lambda _: None)[0].name == name
    else:
        with pytest.raises(ValueError, match="codex-<slug> or claude-<slug>"):
            cli.entry(row, set(), lambda _: None)


@pytest.mark.parametrize("bots", ["true", "7", '"codex-alice"', '["codex-alice"]', "[1]"])
def test_bots_that_are_no_tables_are_refused(tmp_path, monkeypatch, bots):
    """A hand edit: refused in words, as any other fault of the config, not by a TypeError."""
    monkeypatch.setattr(cli, "private_file", lambda _: None)
    config = tmp_path / "waker.toml"
    config.write_text(f"organizers_channel = 1\nbots = {bots}\n")
    with pytest.raises(ValueError, match=r"expected \[\[bots\]\] entries"):
        cli.load(config)


@pytest.mark.parametrize("ids", ['["20"]', "[true]", "[0]"])
def test_config_refuses_invalid_owner_ids(tmp_path, monkeypatch, ids):
    monkeypatch.setattr(cli, "private_file", lambda _: None)
    config = tmp_path / "waker.toml"
    config.write_text(
        'organizers_channel = 1\n[[bots]]\nname = "codex-test"\n'
        'instance_id = "i-01234567"\nzuliprc = "decoy"\nallow_user_ids = ' + ids
    )
    with pytest.raises(ValueError, match="positive integers"):
        cli.load(config)


@pytest.mark.parametrize(
    "lists,admits",
    [
        # as push_waker.py wrote a bound row before #1459, and as it writes one now
        ('allow_user_ids = [20]\nallow_emails = ["alice@example.test"]\n', ([20], [])),
        ("allow_user_ids = [20]\nallow_emails = []\n", ([20], [])),
        # an unbound row: its e-mail, as before
        ('allow_user_ids = []\nallow_emails = ["alice@example.test"]\n',
         ([], ["alice@example.test"])),
    ],
)  # fmt: skip
def test_direct_mode_reads_a_bound_entry_as_its_id_alone(tmp_path, monkeypatch, lists, admits):
    """#1459, direct mode: an entry with a Zulip ID loads without its e-mails, whichever
    release wrote it, so the address admits nobody beside the ID; one without keeps them."""
    monkeypatch.setattr(cli, "private_file", lambda _: None)
    config = tmp_path / "waker.toml"
    config.write_text(
        'organizers_channel = 1\n[[bots]]\nname = "codex-alice"\ninstance_id = "i-01234567"\n'
        'zuliprc = "decoy"\n' + lists
    )
    ((bot, _),) = cli.load(config)[1]
    assert (bot.allow_user_ids, bot.allow_emails) == admits


@pytest.mark.parametrize("value,ok", [(None, "nt-agents-2026"), ('"zab-test"', "zab-test"),
                                      ('"a b"', None), ("1", None)])  # fmt: skip
def test_config_workshop_tag(tmp_path, monkeypatch, value, ok):
    monkeypatch.setattr(cli, "private_file", lambda _: None)
    config = tmp_path / "waker.toml"
    head = "organizers_channel = 1\n" + (f"workshop = {value}\n" if value else "")
    config.write_text(
        head + '[[bots]]\nname = "codex-test"\ninstance_id = "i-01234567"\nzuliprc = "decoy"\n'
        "allow_user_ids = [20]\n"
    )
    if ok is None:
        with pytest.raises(ValueError, match="workshop"):
            cli.load(config)
    else:
        assert cli.load(config)[0]["workshop"] == ok


def test_regions_route_starts_and_follow_describe_pages(monkeypatch):
    monkeypatch.setattr(cli, "TURN", 0.0)
    from unittest.mock import Mock

    west, east = Mock(), Mock()
    west.describe_instances.side_effect = [
        {"Reservations": ["west1"], "NextToken": "next"},
        {"Reservations": ["west2"]},
    ]
    east.describe_instances.return_value = {"Reservations": ["east"]}
    regions, clients = {"i-west": "west", "i-east": "east"}, {"west": west, "east": east}
    adapter = cli.Regions(regions, clients, "zab-test")
    result = adapter.describe_instances(
        Filters=[{"Name": "instance-id", "Values": ["i-west", "i-east"]}]
    )
    assert result["Reservations"] == ["west1", "west2", "east"]
    assert west.describe_instances.call_args.kwargs["NextToken"] == "next"
    tags = [{"Key": "participant", "Value": "alice"}]
    vm = {"InstanceId": "i-east", "State": {"Name": "stopped"}, "Tags": tags}
    east.describe_instances.return_value = {"Reservations": [{"Instances": [vm]}]}
    adapter.start_instances(InstanceIds=["i-east"], participant="alice")
    assert east.describe_instances.call_args.kwargs["Filters"] == [
        {"Name": "tag:workshop", "Values": ["zab-test"]},
        {"Name": "instance-id", "Values": ["i-east"]},
    ]
    east.start_instances.assert_called_once_with(InstanceIds=["i-east"])
    west.start_instances.assert_not_called()


def test_direct_modes_starts_take_turns(monkeypatch):
    """#1639: six threads ask for starts at once. Each reads its VM and starts it before the next
    one's read: AWS takes 5 starts at once and then 2 a second, and one refused three times is a
    wake lost."""
    monkeypatch.setattr(cli, "TURN", 0.0)
    calls, ids = [], [f"i-{n}" for n in range(6)]
    tags = [{"Key": "participant", "Value": "alice"}]

    class Region:
        def describe_instances(self, Filters):
            vm = {"State": {"Name": "stopped"}, "Tags": tags}
            calls.append(("read", Filters[-1]["Values"][0]))
            time.sleep(0.01)
            return {"Reservations": [{"Instances": [vm]}]}

        def start_instances(self, InstanceIds):
            time.sleep(0.01)
            calls.append(("start", InstanceIds[0]))

    adapter = cli.Regions(dict.fromkeys(ids, "west"), {"west": Region()}, "zab-test")
    with ThreadPoolExecutor(6) as pool:
        for i in ids:
            pool.submit(adapter.start_instances, InstanceIds=[i], participant="alice")
    order = [i for call, i in calls if call == "start"]
    assert sorted(order) == ids and calls == [(c, i) for i in order for c in ("read", "start")]


@pytest.mark.parametrize("takes", [0.0, 0.05, 0.55])
def test_direct_modes_starts_keep_awss_pace(monkeypatch, takes):
    """#1639: 44 wakes at once, against AWS's limit of 5 starts at once and then 2 a second. None
    passes it, however fast EC2 answers, failed starts included, and a turn is no longer than its
    calls when those take half a second. The clock is a stand-in: only a start in its turn moves
    it."""
    ids, tokens, at, refused = [f"i-{n}" for n in range(44)], 5.0, 0.0, []
    clock = SimpleNamespace(now=0.0, monotonic=lambda: clock.now)
    clock.sleep = lambda seconds: setattr(clock, "now", clock.now + seconds)
    monkeypatch.setattr(cli, "time", clock)
    tags = [{"Key": "participant", "Value": "alice"}]

    class Region:
        def describe_instances(self, Filters):
            clock.sleep(takes)
            return {"Reservations": [{"Instances": [{"State": {"Name": "stopped"}, "Tags": tags}]}]}

        def start_instances(self, InstanceIds):
            nonlocal tokens, at
            tokens, at = min(5.0, tokens + 2.0 * (clock.now - at)), clock.now
            if tokens < 1:
                refused.append(InstanceIds[0])
            tokens -= 1
            clock.sleep(takes)
            if ids.index(InstanceIds[0]) % 2:
                raise RuntimeError("no room")

    adapter = cli.Regions(dict.fromkeys(ids, "west"), {"west": Region()}, "zab-test")
    with ThreadPoolExecutor(6) as pool:
        asked = [
            pool.submit(adapter.start_instances, InstanceIds=[i], participant="alice") for i in ids
        ]
    assert [str(a.exception()) for a in asked] == ["None", "no room"] * 22
    assert not refused and clock.now == pytest.approx(44 * max(0.5, 2 * takes))


def test_a_sigterm_ends_direct_modes_run_too(tmp_path, monkeypatch, caplog):
    """#1639: `systemctl restart` cancels direct mode's run, as starter mode's, rather than kill
    the process with the cooldown of every wake whose start still waits for a thread. A start
    under way is waited for, before its client closes and the next run may begin. boto3 is a
    stand-in: no AWS call is made."""
    ended, began = [], threading.Event()

    def start():
        began.set()
        time.sleep(0.2)
        ended.append("started")

    async def run(self):
        assert self.pool is not None  # `main`'s, whose end waits, not the event loop's own
        asking = asyncio.create_task(self.call(start))
        await asyncio.sleep(0)
        assert began.wait(5) and not asking.done()
        os.kill(os.getpid(), signal.SIGTERM)
        try:
            await asyncio.sleep(10)
        finally:
            ended.append("cancelled")

    boto3, config = types.ModuleType("boto3"), types.ModuleType("botocore.config")
    boto3.client = lambda *a, **k: SimpleNamespace(close=lambda: ended.append("closed"))
    config.Config = lambda **kwargs: kwargs
    for name, module in (("boto3", boto3), ("botocore", types.ModuleType("botocore")),
                         ("botocore.config", config)):  # fmt: skip
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(service.Waker, "run", run)
    monkeypatch.setattr(cli, "setup_logging", lambda: None)
    monkeypatch.setattr(cli.ZulipClient, "from_zuliprc", lambda path: None)
    settings = {"organizers_channel": 42, "workshop": "w", "state_dir": str(tmp_path / "state"),
                "bots": [{"instance_id": "i-01234567"}]}  # fmt: skip
    entries = [(BotConfig(name="codex-a", zuliprc="decoy"), "i-01234567")]
    monkeypatch.setattr(cli, "load", lambda _: (settings, entries))
    (path := tmp_path / "config.toml").write_text("")
    caplog.set_level(logging.INFO)
    before = signal.signal(signal.SIGTERM, lambda *_: None)  # unhandled, it would end pytest
    try:
        assert cli.main(["run", "--config", str(path)]) == 0
    finally:
        signal.signal(signal.SIGTERM, before)
    assert (
        ended == ["cancelled", "started", "closed"] and "Stopped by SIGTERM: exiting" in caplog.text
    )

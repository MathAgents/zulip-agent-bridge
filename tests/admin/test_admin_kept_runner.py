"""The five settings kept per row (#1147), through the bots of `botkit` with the real `Runner` and
the fake scripts of `test_admin_runner.py`: a rollout's `apply_start` and `apply_end` say each
row's settings, the ledger takes them, and the next rollout that leaves them out passes them on,
a row's own value with `--row-setting`."""

from __future__ import annotations

from pathlib import Path

import pytest

from zab.admin import kept
from zab.admin.fleet import Recorded
from zab.admin.plans import DONE, FAILED, REFUSED

from .botkit import ADMINS_CH, DREW, GLOBAL, fake_wheel, record_wheel
from .test_admin_fleetwide import STATUS, ask, by_workshop
from .test_admin_runner import (
    approve,
    calls,
    fake,
    posts,
    records,
    request,
    server,
    settle,
    site,
    start,
)

__all__ = ["server", "site"]  # fixtures, used by name

WS = "harvard-2026"


def wheel(site, version: str = "0.2.5") -> None:
    path = Path(site.paths.layout.wheels) / f"zulip_agent_bridge-{version}-py3-none-any.whl"
    path.parent.mkdir(exist_ok=True)
    fake_wheel(path, faithful=True)  # one that opens: `kept.lacking` (#1335)


async def rolled(srv, text, mid, *, phrase=""):
    plan = await request(srv, text, mid=mid)
    assert plan.state == "pending", plan.note
    await approve(srv, plan, mid=10**6 + mid, phrase=phrase)
    await settle(srv)
    return srv.store.get(plan.id)


async def test_a_rows_own_setting_outlives_a_rollout_that_doesnt_name_it(site, server):
    wheel(site)
    fake(site, "admin/push_config.py", "sys.exit(0)")
    one = await rolled(server, "!rollout v0.2.5 alice raw-log=meta", 5000)
    assert one.state == DONE
    start, end = records(site, "apply_start")[-1], records(site, "apply_end")[-1]
    want = {"defaults": kept.defaults_of(None, "v0.2.5"), "rows": {"alice": {"raw-log": "meta"}}}
    assert start["settings"] == end["settings"] == want
    alice = server.ledger.workshop(WS).kept["alice"]["raw-log"]
    assert (alice.value, alice.named, alice.plan, alice.sure) == ("meta", True, one.name, True)
    every = await rolled(server, "!rollout v0.2.5 all", 5001, phrase="rollout 2")
    assert every.state == DONE
    argv = calls(site, "admin/push_config.py", dry=False)[-1]["argv"]
    at = argv.index("--row-setting")
    assert argv[at : at + 2] == ["--row-setting", "alice:raw-log=meta"]
    assert argv.count("--row-setting") == 1  # bob on the defaults, as every flag says
    assert records(site, "apply_end")[-1]["settings"]["rows"] == {
        "alice": {"raw-log": "meta"}, "bob": {},
    }  # carol has no VM (#1559)  # fmt: skip
    assert server.ledger.workshop(WS).rollout == ()  # the workshop's: none named


async def test_a_launch_names_the_rows_that_get_a_new_vm(site, server):
    """#1559: its `apply_start` names them, and the ledger drops their records; the plan says so.
    carol has no VM in the roster or in EC2; bob, launched, isn't one of them."""
    fake(site, "aws/launch.py", "sys.exit(0)")
    fake(site, "admin/scan_hosts.py", "sys.exit(0)")
    state = server.ledger.workshops.setdefault(WS, Recorded())
    for row in ("bob", "carol"):
        state.kept[row] = {
            key: kept.Setting("off" if key == "steer" else value, key == "steer", "P-0")
            for key, value in kept.DEFAULTS.items()
        }
    plan = await rolled(server, "!launch bob carol", 5000)
    assert plan.state == DONE
    assert records(site, "apply_start")[-1]["new_vms"] == ["carol"]
    assert "new_vms" not in records(site, "apply_end")[-1]
    assert set(state.kept) == {"bob"}
    shown = [text for text in posts(site) if "**Settings** (#1559)" in text]
    assert len(shown) == 1 and "rollout: carol `steer=off`." in shown[0]


@pytest.mark.parametrize(("found", "dropped"), [({"carol": "i-3"}, []), ({}, ["carol"])])
async def test_a_launch_replaces_a_vm_that_is_shutting_down(site, found, dropped):
    """Codex round 1 on #1637: the hash's lookup lists carol's VM while it shuts down, but
    launch.py finds none and launches a new one: her record goes. A VM launch.py finds keeps
    it."""
    fake(site, "aws/launch.py", "sys.exit(0)")
    fake(site, "admin/scan_hosts.py", "sys.exit(0)")
    asked = []

    def reused(fleet, names):
        asked.append(names)
        return found

    srv = await start(site, vms=lambda fleet, names: {"carol": "i-3"}, reused=reused)
    try:
        assert (await rolled(srv, "!launch bob carol", 5000)).state == DONE
        assert records(site, "apply_start")[-1]["new_vms"] == dropped
        assert asked == [("carol",)]  # at apply alone
    finally:
        await srv.close()


async def test_each_part_of_a_rollout_of_every_workshop_records_its_settings(site, server):
    """Review of #1153: a part's `apply_start` and `apply_end` say its rows' settings, or the
    ledger would read the release's rollout of every workshop as a record from before #1147 and
    put every row's values back to their defaults."""
    wheel(site)
    fake(site, "admin/push_config.py", "sys.exit(0)")
    fake(site, "admin/status.py", STATUS)
    plan = await ask(server, "!rollout v0.2.5 every-workshop")
    assert plan.state == "pending", plan.note
    await approve(server, plan, sender=DREW, bot=GLOBAL, stream=ADMINS_CH, phrase="rollout 3")
    await settle(server)
    for event in ("apply_start", "apply_end"):
        parts = by_workshop(site, event)
        assert set(parts) == {"harvard-2026", "zab-test"}, event
        for ws, record in parts.items():
            rows = {row: {} for row in record["targets"]}
            assert record["settings"]["rows"] == rows, (event, ws)
    assert server.ledger.workshop("zab-test").kept["erin"]["steer"].named is False


async def test_a_failed_rollouts_settings_count_but_are_not_sure(site, server):
    wheel(site)
    fake(site, "admin/push_config.py", "sys.exit(int(not DRY))")
    plan = await rolled(server, "!rollout v0.2.5 all multi-party=off", 5000, phrase="rollout 2")
    assert plan.state == FAILED
    bob = server.ledger.workshop(WS).kept["bob"]["multi-party"]
    assert (bob.value, bob.named, bob.sure) == ("off", True, False)
    assert server.ledger.workshop(WS).rollout is None  # the workshop's: done rollouts of `all`


async def test_a_rollout_of_a_damaged_wheel_is_refused_at_its_plan(site, server, monkeypatch):
    """#1335 (#1343's review, N4): a `!rollout` whose wheel on the server doesn't open, or opens
    and lists no `zab/config.py`, is refused when it is planned, with the remedy: no dry run of
    push_config, no approval. Before, the plan read the release by its version, and push_config's
    dry run refused it with the tag's remedy, which the organizer can't act on. #1364: so is one
    whose bytes aren't those deploy.sh recorded, and one whose `zab/config.py` doesn't parse,
    the release's, which the plan read by its version too. #1462: and so is a good wheel that
    no line of deploy.sh's record names, one copied there by hand, with the same remedy."""
    import hashlib
    import json
    import zipfile

    path = Path(site.paths.layout.wheels) / "zulip_agent_bridge-0.2.5-py3-none-any.whl"
    path.parent.mkdir(exist_ok=True)
    fake(site, "admin/push_config.py", "sys.exit(0)")
    remedy = f": {kept._again(path.name)}"
    for n, (content, said) in enumerate([
        (b"wheel", f"{path.name} is damaged (BadZipFile opening it)"),
        (None, f"cannot read zab/config.py of the wheel {path.name}"),
    ]):  # fmt: skip
        if content is None:  # a zip of the release's name, without its zab/config.py
            with zipfile.ZipFile(path, "w") as whl:
                whl.writestr("zab/__init__.py", "")
        else:
            path.write_bytes(content)
        record_wheel(path)
        plan = await request(server, "!rollout v0.2.5 alice", mid=5100 + n)
        assert (plan.state, plan.note) == (REFUSED, said + remedy)
    with zipfile.ZipFile(path, "w") as whl:  # the release's own file: no remedy of a copy
        whl.writestr("zab/config.py", "class (\n")
    record_wheel(path)
    plan = await request(server, "!rollout v0.2.5 alice", mid=5110)
    assert plan.state == REFUSED and plan.note.startswith("the release's zab/config.py: doesn't ")
    assert plan.note.endswith(": give the fleet a release whose zab/config.py parses")
    fake_wheel(path)
    sha = hashlib.sha256(b"what deploy.sh placed").hexdigest()  # not this copy's
    placed = json.dumps({"event": "wheel", "wheel": path.name, "sha256": sha}) + "\n"
    Path(site.paths.deploys).parent.mkdir(exist_ok=True)
    Path(site.paths.deploys).write_text(placed)  # noqa: ASYNC240 - a test's setup
    monkeypatch.setattr(kept, "DEPLOYS", site.paths.deploys)
    plan = await request(server, "!rollout v0.2.5 alice", mid=5111)
    why = "its SHA-256 isn't the one deploy.sh recorded as it placed it"
    assert (plan.state, plan.note) == (REFUSED, f"{path.name} is damaged ({why}){remedy}")
    placed = placed.replace("0.2.5", "0.2.4")  # another wheel's record: none names this one
    Path(site.paths.deploys).write_text(placed)  # noqa: ASYNC240
    plan = await request(server, "!rollout v0.2.5 alice", mid=5112)
    why = f"{site.paths.deploys}, deploy.sh's record of the wheels it placed, doesn't name it"
    assert (plan.state, plan.note) == (REFUSED, f"{path.name} can't be checked: {why}{remedy}")
    assert calls(site, "admin/push_config.py") == []

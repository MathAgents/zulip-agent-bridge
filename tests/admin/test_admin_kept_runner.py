"""The five settings kept per row (#1147), through the bots of `botkit` with the real `Runner` and
the fake scripts of `test_admin_runner.py`: a rollout's `apply_start` and `apply_end` say each
row's settings, the ledger takes them, and the next rollout that leaves them out passes them on,
a row's own value with `--row-setting`."""

from __future__ import annotations

from pathlib import Path

from zab.admin import kept
from zab.admin.plans import DONE, FAILED

from .botkit import ADMINS_CH, DREW, GLOBAL
from .test_admin_fleetwide import STATUS, ask, by_workshop
from .test_admin_runner import approve, calls, fake, records, request, server, settle, site

__all__ = ["server", "site"]  # fixtures, used by name

WS = "harvard-2026"


def wheel(site, version: str = "0.2.5") -> None:
    path = Path(site.paths.layout.wheels) / f"zulip_agent_bridge-{version}-py3-none-any.whl"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"wheel")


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
    every = await rolled(server, "!rollout v0.2.5 all", 5001, phrase="rollout 3")
    assert every.state == DONE
    argv = calls(site, "admin/push_config.py", dry=False)[-1]["argv"]
    at = argv.index("--row-setting")
    assert argv[at : at + 2] == ["--row-setting", "alice:raw-log=meta"]
    assert argv.count("--row-setting") == 1  # bob and carol on the defaults, as every flag says
    assert records(site, "apply_end")[-1]["settings"]["rows"] == {
        "alice": {"raw-log": "meta"}, "bob": {}, "carol": {},
    }  # fmt: skip
    assert server.ledger.workshop(WS).rollout == ()  # the workshop's: none named


async def test_each_part_of_a_rollout_of_every_workshop_records_its_settings(site, server):
    """Review of #1153: a part's `apply_start` and `apply_end` say its rows' settings, or the
    ledger would read the release's rollout of every workshop as a record from before #1147 and
    put every row's values back to their defaults."""
    wheel(site)
    fake(site, "admin/push_config.py", "sys.exit(0)")
    fake(site, "admin/status.py", STATUS)
    plan = await ask(server, "!rollout v0.2.5 every-workshop")
    assert plan.state == "pending", plan.note
    await approve(server, plan, sender=DREW, bot=GLOBAL, stream=ADMINS_CH, phrase="rollout 4")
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
    plan = await rolled(server, "!rollout v0.2.5 all multi-party=off", 5000, phrase="rollout 3")
    assert plan.state == FAILED
    bob = server.ledger.workshop(WS).kept["bob"]["multi-party"]
    assert (bob.value, bob.named, bob.sure) == ("off", True, False)
    assert server.ledger.workshop(WS).rollout is None  # the workshop's: done rollouts of `all`

"""The token log (#1108; SPEC §6.2, §13.1): a row of counts per ended turn in `turn_usage`,
each turn once, bounded by age and number, and `zab status --json`'s `tokens_last_hour`, read
from it. The `actor` and `bridge` rigs of `test_session.py` and `test_bridge.py`."""

import json
import sqlite3
import time
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace
from typing import get_args

import pytest
from test_bridge import bridge as bridge
from test_bridge import user_message
from test_completion_delivery import restarted
from test_detached import listed
from test_session import actor as actor
from test_session import refuse_first, send
from test_store import store_757

from zab.commands import status
from zab.commands.run import Runtime
from zab.config import BotConfig
from zab.core import detached, recovery
from zab.core import store as store_module
from zab.core import types as t
from zab.core.bridge import BotBridge
from zab.core.session import StopTimeout
from zab.core.store import USAGE_BACKENDS, USAGE_COUNTS, USAGE_ROWS, Store
from zab.zulip.client import ZulipClient

pytestmark = pytest.mark.integration

NOW = 1_800_000_000.0
USAGE = t.TokenUsage(
    input_tokens=100, cache_read_tokens=70, cache_write_tokens=20, output_tokens=7,
    total_tokens=107, context_window=200000, cost_usd=1.5,
)  # fmt: skip
CODEX = t.TokenUsage(input_tokens=50, cache_read_tokens=30, output_tokens=5, total_tokens=55)
NONE = {"turns": 0, **dict.fromkeys(USAGE_COUNTS, 0)}
ONE = {"turns": 1, "input_tokens": 100, "cache_read_tokens": 70, "cache_write_tokens": 20,
       "output_tokens": 7}  # fmt: skip


def ended(state: str = "completed", usage=USAGE, turn: str = "turn1") -> t.TurnCompleted:
    return t.TurnCompleted(
        session_id="native", turn_id=turn, status=t.TurnStatus(state), final_text="SECRET answer",
        usage=usage,
    )  # fmt: skip


def last_hour(store, now: float | None = None):
    config = SimpleNamespace(bridge=SimpleNamespace(state_dir=str(store.state_dir)))
    return status.tokens_last_hour(config, time.time() if now is None else now)


@pytest.fixture
def clock(monkeypatch):
    """The store's clock, set by hand."""
    at = SimpleNamespace(now=NOW)
    monkeypatch.setattr(store_module, "time", SimpleNamespace(time=lambda: at.now))
    return at


@pytest.fixture
def store(tmp_path, clock):
    opened = Store(tmp_path)
    yield opened
    opened.close()


@pytest.mark.parametrize("state", ["completed", "interrupted", "failed"])
async def test_a_turn_that_ends_is_one_row_of_numbers_and_its_backends_kind(actor, state):
    """However it ends. The row holds the time, the kind and the four counts: nothing of the
    prompt, the answer or the topic, no cost, and no id of the turn or its session."""
    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "SECRET prompt")
    before = time.time()
    await a.complete(ended(state))
    (row,) = a.store.rows("turn_usage")
    assert before <= row.pop("ended_at") <= time.time()
    assert row == {"id": 1, "backend": "claude", **{k: ONE[k] for k in USAGE_COUNTS}}
    assert last_hour(a.store) == {"claude": ONE, "codex": NONE}


async def test_a_turn_with_no_counts_has_no_row(actor):
    """A backend that reported none, as for a turn interrupted by a bridge restart."""
    a, fake, backend = actor
    backend.kind = "codex"
    await send(a, fake, "first")
    await a.complete(ended(usage=None))
    assert a.turn is None and a.store.rows("turn_usage") == []


async def test_a_delivery_retried_after_a_restart_and_a_day_is_counted_once(actor, monkeypatch):
    """The answer waits for Zulip; a retry fails again; then the bridge restarts, more than a day
    later, when the turn's row is gone: the completion the store kept isn't counted again."""
    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    refuse_first(a, "SECRET answer")
    await a.complete(ended())
    assert a.store.rows("turns")[0]["state"] == "delivery_pending"
    assert len(a.store.rows("turn_usage")) == 1  # counted at its end, not at its delivery
    a.store.db.execute("DELETE FROM turn_usage")
    a.store.db.commit()
    again = restarted(a, backend)
    try:
        assert again.completion and again.completion.usage == USAGE
        await again.complete(again.completion)
        assert again.turn is None and a.store.rows("turn_usage") == []
    finally:
        await again.close()


async def test_a_stop_that_timed_out_counts_the_turn_at_its_real_end(actor):
    """§7.7: the stop's own note has no counts; the turn's real completion, later, has."""
    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    a.put(StopTimeout("turn1"))
    await a.inbox.join()
    assert a.store.rows("turn_usage") == []
    await a.complete(ended("interrupted"))
    await a.complete(ended("interrupted"))  # a replay
    assert last_hour(a.store)["claude"] == ONE


async def test_a_turn_settled_from_the_backends_summary_is_counted_once(actor):
    """§7.8.1: the reopen's snapshot ends the turn, with its counts; its own event follows."""
    a, fake, backend = actor
    backend.kind = "claude"
    await send(a, fake, "first")
    summary = t.TurnSummary(
        turn_id="turn1", status=t.TurnStatus.COMPLETED, final_text="x", usage=USAGE
    )
    info = t.SessionInfo(
        native_id="native", cwd="/w", settings=t.SessionSettings(), resume_hint="r",
        last_turn=summary,
    )  # fmt: skip
    await recovery.recover(a, info)
    assert a.turn is None
    await a.event(ended())
    assert last_hour(a.store)["claude"] == ONE


async def test_a_detached_sessions_turn_is_counted_once_by_its_actor(bridge):
    """A session detached while its turn runs keeps its actor until the bridge stops, and the
    actor counts the turn, once, when two events come for it."""
    b, fake, backend = bridge
    backend.kind = "claude"
    await user_message(b, fake, "@**Test Bot** begin")
    await user_message(b, fake, "!detach")
    held = b.actors["native"]
    for _ in range(2):
        detached.completed(b, ended())  # as `Runtime.pump` does, before the actor's
        held.put(ended())
    await held.inbox.join()
    assert held.row["state"] == "detached"
    assert b.store.rows("turns")[0]["state"] == "completed"
    assert last_hour(b.store)["claude"] == ONE


async def test_a_detached_turn_that_a_look_settles_first_is_counted_at_its_end(bridge):
    """The list of the thread's turns can show the end before Codex tells it (#1802, Codex round 1
    on #1804): the look, which has no counts, clears the actor's turn, and the end comes then."""
    b, fake, backend = bridge
    backend.kind = "codex"
    await user_message(b, fake, "@**Test Bot** begin")
    await user_message(b, fake, "!detach")
    listed(backend, last_turn=t.TurnSummary(turn_id="turn1", status=t.TurnStatus.COMPLETED))
    await detached.recover(b, again=True)
    held = b.actors["native"]
    assert held.turn is None and last_hour(b.store)["codex"]["turns"] == 0
    for _ in range(2):
        detached.completed(b, ended())
        held.put(ended())
    await held.inbox.join()
    assert last_hour(b.store)["codex"] == ONE


async def test_a_count_that_fails_beside_a_detached_sessions_actor_is_the_actors(
    bridge, monkeypatch
):
    """The pump counts first (above): the store's error there would end it, and the bridge with it
    (Codex round 2 on #1804). The actor gets the end all the same, and counts the turn."""
    b, fake, backend = bridge
    backend.kind = "codex"
    await user_message(b, fake, "@**Test Bot** begin")
    await user_message(b, fake, "!detach")
    held, real, failed = b.actors["native"], b.store.set, []

    def once(key, value):
        if key.startswith("turn_tokens:") and not failed:
            failed.append(key)
            raise sqlite3.OperationalError("disk I/O error")
        real(key, value)

    monkeypatch.setattr(b.store, "set", once)
    runtime = Runtime.__new__(Runtime)
    runtime.bridges = [b]

    async def events():
        yield ended()

    backend.events = events
    await runtime.pump("codex", backend)
    await held.inbox.join()
    assert failed and b.store.rows("turns")[0]["state"] == "completed"
    assert last_hour(b.store)["codex"] == ONE


async def test_a_turn_that_ends_while_another_bot_attaches_it_is_counted_once(bridge):
    """The other bot buffers the completion for its new binding (`Runtime.pump`), whose turn is a
    copy, while the detached session's actor, the first bot's, takes it at once and counts it."""
    b, fake, backend = bridge
    backend.kind = "claude"
    await user_message(b, fake, "@**Test Bot** begin")
    await user_message(b, fake, "!detach")
    client = ZulipClient("https://zulip.example", "other", "decoy", transport=fake.transport)
    other = BotBridge(
        b.config, BotConfig("other", "unused", "codex", [20]), b.store, backend, b.manager,
        b.renderer, b.slots, client,
    )  # fmt: skip
    b.peers = other.peers = [b, other]
    runtime = Runtime.__new__(Runtime)
    runtime.bridges = [b, other]

    async def events():
        yield ended()

    backend.events = events
    info = backend.create_session.return_value
    calls = 0

    async def opened(*args):
        nonlocal calls
        calls += 1
        if calls == 1:  # the turn runs in this snapshot, and ends before the attach has bound it
            await runtime.pump("codex", backend)
            return replace(info, active_turn_id="turn1")
        return info

    backend.open_session.side_effect = opened
    try:
        await other.start()
        other.listener.cancel()
        await user_message(other, fake, "@**Test Bot** !attach native", topic="destination")
        assert other.actors["native"].turn is None
        assert [r["state"] for r in b.store.rows("turns")] == ["completed", "completed"]
        assert last_hour(b.store)["claude"] == ONE
    finally:
        await other.close()


@pytest.mark.parametrize("error", [sqlite3.OperationalError("disk"), OverflowError()])
async def test_a_failed_write_is_logged_once_and_fails_no_turn(actor, caplog, monkeypatch, error):
    a, fake, backend = actor
    backend.kind = "claude"

    def fail(*args):
        raise error

    monkeypatch.setattr(a.store, "_prune_usage", fail)
    for turn in ("turn1", "turn2"):
        await send(a, fake, "go")
        await a.complete(ended(turn=turn))
        assert a.turn is None
    assert [r["state"] for r in a.store.rows("turns")] == ["completed"] * 2
    assert a.store.get("turn_tokens:2") == 107
    assert a.store.rows("turn_usage") == []  # the insert goes with the failed prune
    said = [r.getMessage() for r in caplog.records if "Token log" in r.getMessage()]
    assert said == [f"Token log not written ({type(error).__name__}): turns go on uncounted"]


@pytest.mark.parametrize("step", ["insert", "commit"])
def test_a_log_write_that_fails_costs_the_turn_only_its_row(store, step):
    """SQLite ends the log's transaction itself, as it can on a full disk, or refuses its commit
    and leaves it open: the turn's total, written before, stays; nothing is raised; and the next
    write is kept (Codex rounds 2 and 4 on #1666)."""
    if step == "insert":
        store.db.execute(
            "CREATE TEMP TRIGGER full AFTER INSERT ON main.turn_usage"
            " BEGIN SELECT RAISE(ROLLBACK, 'full'); END"
        )
    else:
        store.db.execute("CREATE TABLE late (id REFERENCES kv DEFERRABLE INITIALLY DEFERRED)")
        store.db.execute(
            "CREATE TEMP TRIGGER late AFTER INSERT ON main.turn_usage"
            " BEGIN INSERT INTO late VALUES ('none'); END"
        )
    store.count_turn(1, "claude", USAGE)
    assert not store.db.in_transaction
    store.set("next", 1)
    with closing(sqlite3.connect(store.state_dir / "zab.db")) as db:  # what is committed
        kept = db.execute("SELECT key FROM kv ORDER BY key").fetchall()
        assert kept == [("next",), ("turn_tokens:1",)]
        assert db.execute("SELECT count(*) FROM turn_usage").fetchone() == (0,)


def test_the_log_is_bounded_in_rows_and_age(store, clock):
    """10,000 turns, 10 s apart: the newest 1000. A day on, the next turn's row is the only one,
    and an open alone, a bridge's start, deletes what is older than a day. At the bound the rows
    take under 48 KB of the database."""
    with store.transaction():
        for turn in range(1, 10_001):
            clock.now += 10
            store.count_turn(turn, "codex", CODEX)
    rows = store.rows("turn_usage")
    assert [r["id"] for r in rows] == list(range(10_001 - USAGE_ROWS, 10_001))

    def pages() -> int:
        store.db.execute("VACUUM")
        return store.db.execute("PRAGMA page_count").fetchone()[0]

    full = pages()
    clock.now += 86_401
    store.count_turn(10_001, "codex", CODEX)
    assert [r["id"] for r in store.rows("turn_usage")] == [10_001]
    clock.now += 86_401
    Store(store.state_dir).close()
    assert store.rows("turn_usage") == []
    assert (full - pages()) * 4096 < 48 * 1024


def test_only_the_last_hour_is_summed_per_backend(store, clock):
    """Every session of the VM's bots, in one store; Codex reports no cache writes: null."""
    store.count_turn(1, "claude", USAGE)
    clock.now += 3600
    assert last_hour(store, clock.now) == {"claude": NONE, "codex": NONE}  # an hour ago exactly
    for turn, backend, usage in ((2, "claude", USAGE), (3, "codex", CODEX), (4, "claude", USAGE)):
        clock.now += 1
        store.count_turn(turn, backend, usage)
    assert last_hour(store, clock.now) == {
        "claude": {k: 2 * v for k, v in ONE.items()},
        "codex": {"turns": 1, "input_tokens": 50, "cache_read_tokens": 30,
                  "cache_write_tokens": None, "output_tokens": 5},
    }  # fmt: skip


def test_a_clock_set_back_hides_and_then_deletes_the_rows_ahead_of_it(store, clock):
    """A step of seconds, as time synchronization makes, loses nothing."""
    store.count_turn(1, "claude", USAGE)
    clock.now -= 30
    store.count_turn(2, "claude", USAGE)
    assert last_hour(store, clock.now)["claude"]["turns"] == 2
    clock.now -= 7200
    assert last_hour(store, clock.now)["claude"] == NONE
    store.count_turn(3, "claude", USAGE)
    assert last_hour(store, clock.now)["claude"] == ONE
    assert [r["ended_at"] for r in store.rows("turn_usage")] == [clock.now]


def test_no_text_gets_into_the_log_or_out_of_it(store, clock):
    """Counts that a backend gave in another type are NULL; a backend that is no kind has no row;
    a row edited by hand gives no text, and nothing strict JSON refuses."""
    odd = t.TokenUsage(input_tokens="SECRET", cache_read_tokens=True, cache_write_tokens=-1,
                       output_tokens=2**63, total_tokens=5)  # fmt: skip
    store.count_turn(1, "claude", odd)
    store.count_turn(2, "SECRET", USAGE)
    (row,) = store.rows("turn_usage")
    assert [row[k] for k in USAGE_COUNTS] == [None] * 4
    insert = (
        "INSERT INTO turn_usage (ended_at, backend, input_tokens, output_tokens)"
        " VALUES (?, ?, ?, ?)"
    )
    for values in (
        (NOW, "SECRET", 1, 1), (NOW, "claude", "SECRET", b"\xff"), (NOW, "claude", 1e400, 3),
        ("SECRET", "claude", 9, 9), (NOW, b"\xff", 1, 1),
    ):  # fmt: skip
        store.db.execute(insert, values)
    store.db.commit()
    assert last_hour(store, NOW) == {
        "claude": {**dict.fromkeys(ONE), "turns": 3, "output_tokens": 3}, "codex": NONE
    }  # fmt: skip
    assert USAGE_BACKENDS == tuple(sorted(get_args(t.BackendKind)))


def test_the_field_is_absent_with_no_store_or_an_older_bridges(tmp_path, monkeypatch, capsys):
    """... and through a rollback: an older zab keeps the log as it is, and opens the store."""
    config = tmp_path / "config.toml"
    config.write_text(f'[bridge]\nstate_dir = "{tmp_path}"\n')

    def answer() -> dict:
        assert status.main(["--config", str(config), "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    assert "tokens_last_hour" not in answer()
    old = store_757()
    old.Store(tmp_path).close()
    assert "tokens_last_hour" not in answer()
    store = Store(tmp_path)
    assert answer()["tokens_last_hour"] == {"claude": NONE, "codex": NONE}
    store.count_turn(1, "claude", USAGE)
    store.close()
    back = old.Store(tmp_path)
    back.set("turn_tokens:2", 9)
    back.close()
    store = Store(tmp_path)
    assert answer()["tokens_last_hour"]["claude"] == ONE
    store.db.execute("ALTER TABLE turn_usage RENAME COLUMN output_tokens TO gone")
    store.close()
    given = answer()  # a log that doesn't read leaves the rest of the answer
    assert "tokens_last_hour" not in given and given["sessions"] == []

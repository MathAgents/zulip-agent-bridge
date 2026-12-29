import importlib.util
import json
import logging
import pathlib
import sqlite3
from types import SimpleNamespace

import pytest

from zab.core import store as store_module
from zab.core.logging import JsonFormatter
from zab.core.store import BotLock, Store

pytestmark = pytest.mark.contract


def add_session(store, **overrides):
    row = dict(
        id="s",
        bot="b",
        backend="c",
        native_id="native",
        card_message_id=1,
        stream_id=1,
        topic="topic",
        workspace="/workspace",
        workspace_mode="shared",
        repo_root="/workspace",
        settings_json="{}",
        state="idle",
        created_at=0,
        updated_at=0,
    )
    store.insert("sessions", **(row | overrides))


def test_state_survives_restart_and_claims_are_per_bot(tmp_path):
    store = Store(tmp_path)
    add_session(store)
    assert store.claim("b", 10, "s")
    assert not store.claim("b", 10, "s")
    assert store.claim("other-bot", 10)
    store.hold("s", 12, "sender", "second")
    store.hold("s", 11, "sender", "first")
    store.set("last_event_id:b", 34)
    store.close()
    store = Store(tmp_path)
    assert not store.claim("b", 10)
    assert [r["message_id"] for r in store.held("s")] == [11, 12]
    store.clear_held("s", [11])
    assert len(store.held("s")) == 1
    assert store.get("last_event_id:b") == 34
    assert store.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    store.close()


def test_binding_uniqueness_and_detach(tmp_path):
    store = Store(tmp_path)
    add_session(store)
    with pytest.raises(sqlite3.IntegrityError):
        add_session(store, id="other", card_message_id=2, topic="other")
    with pytest.raises(sqlite3.IntegrityError):
        add_session(store, id="other", card_message_id=2, native_id="different")
    store.update("sessions", {"id": "s"}, state="detached")
    add_session(store, id="other", card_message_id=2)
    store.close()


OLD_ROW = (
    "INSERT INTO sessions (id, bot, backend, native_id, card_message_id, stream_id, topic,"
    " workspace, workspace_mode, repo_root, settings_json, state, created_at, updated_at)"
    " VALUES (?, 'b', 'c', ?, ?, 1, ?, '/w', 'shared', '/w', '{}', 'idle', 0, 0)"
)


def test_parent_session_id_is_added_to_an_existing_database(tmp_path):
    """#202: a VM keeps its database across the rollout; the column is added in place, the
    rows kept, and the schema version unchanged, so an older zab still opens it (a rollback)."""
    from zab.core.store import _migration_1

    db = sqlite3.connect(tmp_path / "zab.db")
    _migration_1(db)  # the schema every release so far created
    db.execute(OLD_ROW, ("old", "n", 1, "t"))
    db.commit()
    db.close()
    store = Store(tmp_path)
    (old,) = store.rows("sessions")
    assert old["id"] == "old" and old["parent_session_id"] is None
    add_session(store, id="fork", card_message_id=2, topic="t ⑂ 1", native_id="f")
    store.update("sessions", {"id": "fork"}, parent_session_id="old")
    assert store.rows("sessions", parent_session_id="old")[0]["id"] == "fork"
    assert store.db.execute("PRAGMA user_version").fetchone()[0] == 1
    store.close()
    again = Store(tmp_path)  # opened again: nothing left to add
    assert again.rows("sessions", id="fork")[0]["parent_session_id"] == "old"
    again.close()
    # what an older zab does with it: write and read by column name, unaware of the column
    db = sqlite3.connect(tmp_path / "zab.db")
    db.execute(OLD_ROW, ("older", "o", 3, "u"))
    db.commit()
    assert db.execute("SELECT parent_session_id FROM sessions WHERE id='older'").fetchone() == (
        None,
    )
    db.close()


def test_two_stores_opening_an_old_database_add_the_column_once(tmp_path, monkeypatch):
    """Both past the unlocked check, then one migrates while the other waits for the write
    lock: the second sees the column under the lock and adds nothing (review of #572)."""
    from zab.core import store as module

    db = sqlite3.connect(tmp_path / "zab.db")
    module._migration_1(db)
    db.close()
    check = module._missing_columns
    raced = []

    def racing(connection):
        found = check(connection)
        if found and not raced:  # the first store, past its unlocked check: another one wins
            raced.append(True)
            other = sqlite3.connect(tmp_path / "zab.db")
            module._add_columns(other)
            other.close()
        return found

    monkeypatch.setattr(module, "_missing_columns", racing)
    store = Store(tmp_path)  # would fail with "duplicate column name" without the re-check
    assert raced
    columns = [r[1] for r in store.db.execute("PRAGMA table_info(sessions)")]
    assert columns.count("parent_session_id") == 1
    store.close()


def test_message_edits_is_added_to_a_database_of_the_last_schema(tmp_path):
    """#757: a database as 0.2.18 left it, its rows kept, gets the table of each message's
    edits in place, `user_version` still 1, so that an older zab still opens it (a rollback)."""
    from zab.core.store import _migration_1

    db = sqlite3.connect(tmp_path / "zab.db")
    _migration_1(db)
    db.execute("ALTER TABLE sessions ADD COLUMN parent_session_id TEXT")  # 0.2.18's schema
    db.execute(OLD_ROW, ("old", "n", 1, "t"))
    db.execute("INSERT INTO kv VALUES ('last_event_id:b', '34')")
    db.commit()
    db.close()
    store = Store(tmp_path)
    assert [r["id"] for r in store.rows("sessions")] == ["old"]
    assert store.get("last_event_id:b") == 34 and store.edit_counts("b") == []
    assert store.db.execute("PRAGMA user_version").fetchone()[0] == 1
    store.keep_edit_count("b", 10, 3, 1000.0)
    store.keep_edit_count("b", 11, 1, 900.0)
    store.keep_edit_count("b", 10, 4, 1100.0, final=True)
    store.keep_edit_count("other", 10, 1, 1000.0)
    store.close()
    again = Store(tmp_path)  # opened again: nothing left to add, nothing lost
    assert again.db.total_changes == 0
    least_recent_first = [(11, 1, 900.0, False), (10, 4, 1100.0, True)]
    assert again.edit_counts("b") == least_recent_first
    again.forget_edit_counts("b", (10, 12))
    assert again.edit_counts("b") == [(11, 1, 900.0, False)] and again.edit_counts("other")
    again.close()
    # what an older zab does with it: never names the table
    db = sqlite3.connect(tmp_path / "zab.db")
    db.execute(OLD_ROW, ("older", "o", 3, "u"))
    db.commit()
    assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    db.close()


def store_757():
    """`zab.core.store` as #757 shipped it (PR #795), verbatim: what a rollback to it runs."""
    path = pathlib.Path(__file__).parents[1] / "fixtures" / "store" / "store_757.py"
    spec = importlib.util.spec_from_file_location("store_757", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_rollback_to_757_still_keeps_edit_counts(tmp_path):
    """Codex round 1 on #813: the final marks (#806) are a table of their own. #757's zab writes
    `message_edits` rows by position, four values: a fifth column there failed every edit-count
    write after a rollback, and so every edit. Upgrade, roll back, upgrade again."""
    old = store_757()
    old.Store(tmp_path).close()  # #757's schema
    store = Store(tmp_path)
    columns = [r[1] for r in store.db.execute("PRAGMA table_info(message_edits)")]
    assert columns == ["bot", "message_id", "edits", "edited_at"]  # #757's, untouched
    store.keep_edit_count("b", 10, 20, 1000.0, final=True)
    store.keep_edit_count("b", 11, 3, 1010.0)
    store.close()
    rolled_back = old.Store(tmp_path)
    rolled_back.keep_edit_count("b", 12, 1, 1020.0)  # an edit, as #757's `EditBounds` keeps it
    rolled_back.keep_edit_count("b", 11, 4, 1030.0)
    rolled_back.forget_edit_counts("b", (10,))  # its turn delivered
    assert rolled_back.edit_counts("b") == [(12, 1, 1020.0), (11, 4, 1030.0)]
    rolled_back.close()
    again = Store(tmp_path)  # the final mark #757 left behind is gone
    assert again.edit_counts("b") == [(12, 1, 1020.0, False), (11, 4, 1030.0, False)]
    assert again.rows("message_finals") == []
    again.keep_edit_count("b", 11, 5, 1040.0, final=True)
    assert again.edit_counts("b")[-1] == (11, 5, 1040.0, True)
    again.forget_edit_counts("b", (11,))
    assert again.rows("message_finals") == []
    assert again.db.execute("PRAGMA user_version").fetchone()[0] == 1
    again.close()


def test_lock_exclusion_and_release(tmp_path):
    first = BotLock(tmp_path, "bot")
    with pytest.raises(RuntimeError, match="already running"):
        BotLock(tmp_path, "bot")
    other = BotLock(tmp_path, "other")
    first.close()
    second = BotLock(tmp_path, "bot")
    other.close()
    second.close()


def test_identifiers_are_validated(tmp_path):
    store = Store(tmp_path)
    with pytest.raises(ValueError):
        store.rows("sessions; DROP TABLE sessions")
    with pytest.raises(ValueError):
        store.update("sessions", {}, state="idle")
    store.close()


def test_a_value_that_doesnt_read_is_refused_logged_and_absent(tmp_path, caplog, monkeypatch):
    """#1370: a `kv` value that only a hand edit of the store puts there, TEXT that isn't UTF-8,
    not JSON, a BLOB that no encoding of JSON's decodes, nesting deeper than the parser goes, a
    REAL that isn't finite, a lone surrogate's UTF-8 bytes in TEXT or a BLOB (Codex round 2 on
    #1394), reads as absent, `default`, logged by its key's prefix alone (a key can hold a
    topic). Before, `get` raised `OperationalError`, `JSONDecodeError`, `UnicodeDecodeError` or
    `RecursionError` into the bridge. Every value that read before reads the same, unlogged,
    and a UTF-8 BOM in TEXT now reads too; any other store error is still raised."""
    caplog.set_level(logging.WARNING, "zab.store")
    store = Store(tmp_path)
    key = "topic_addressees:1:a private topic"
    try:
        assert store.get(key, "default") == "default"  # absent
        value = [[5, ["Claude · X"], 1800000000.5]]
        store.set(key, value)
        stored = json.dumps(value).encode()
        for edit, text in [
            (b"[\xff]", True),  # TEXT that isn't UTF-8: `OperationalError`
            ("not json", False),  # `JSONDecodeError`
            (b"[\xff]", False),  # a BLOB: `UnicodeDecodeError`
            (float("inf"), False),  # TEXT `Inf`: `JSONDecodeError`
            (b'["\xed\xa0\x80"]', True),  # a lone surrogate's UTF-8, which read as one
            (b'["\xed\xa0\x80"]', False),  # ... in a BLOB
            ('["\ud800"]'.encode("utf-16", "surrogatepass"), False),  # ... and in UTF-16
        ]:
            with store.transaction():
                store.db.execute(
                    "UPDATE kv SET value = CAST(? AS TEXT) WHERE key = ?"
                    if text
                    else "UPDATE kv SET value = ? WHERE key = ?",
                    (edit, key),
                )
            caplog.clear()
            store._refused.clear()  # as in a new process: one line per key in each (#1427)
            assert store.get(key, "default") == "default", edit
            (record,) = caplog.records
            assert record.getMessage().startswith("Stored topic_addressees unreadable ("), edit
            assert "private" not in caplog.text

        # nesting deeper than the parser goes: how deep that is depends on the C stack (Python
        # 3.14 read 100,000 levels on a CI runner, and not here), so its error stands in for it
        def too_deep(raw):
            raise RecursionError("maximum recursion depth exceeded")

        store.set(key, value)
        with monkeypatch.context() as patch:
            stand_in = SimpleNamespace(loads=too_deep, detect_encoding=json.detect_encoding)
            patch.setattr(store_module, "json", stand_in)
            caplog.clear()
            store._refused.clear()
            assert store.get(key, "default") == "default"
        assert [r.getMessage() for r in caplog.records] == [
            "Stored topic_addressees unreadable (RecursionError): read as absent"
        ]
        bom = b"\xef\xbb\xbf" + stored
        for kept in (stored.decode(), stored, json.dumps(value).encode("utf-16"), bom):
            with store.transaction():
                store.db.execute("UPDATE kv SET value = ? WHERE key = ?", (kept, key))
            caplog.clear()
            assert store.get(key) == value and not caplog.records, kept
        with store.transaction():
            store.db.execute("UPDATE kv SET value = CAST(? AS TEXT) WHERE key = ?", (bom, key))
        assert store.get(key) == value  # a BOM in TEXT, which raised `JSONDecodeError`
        key = "last_event_id:b"  # a key with no shape of its own (`_SHAPES`, #1628)
        store.set(key, ["\ud800"])  # JSON's escape for one still reads, as it did
        assert store.get(key) == ["\ud800"]
        store.set(key, float("inf"))  # `Infinity`, as `set` writes it: it reads (Codex round 3)
        caplog.clear()
        assert store.get(key) == float("inf") and not caplog.records
        store.db.execute("DROP TABLE kv")
        with pytest.raises(sqlite3.OperationalError, match="no such table"):
            store.get(key)
    finally:
        store.close()


#: A cursor's value as only a hand edit writes it (#1427), and the type its refusal logs
BAD_CURSORS = [
    ("Infinity", "ValueError"),
    ("NaN", "ValueError"),
    ("-1", "ValueError"),
    ("5.0", "ValueError"),
    ("true", "ValueError"),
    ('"5"', "ValueError"),
    ("null", "ValueError"),
    (str(2**63), "ValueError"),  # more than SQLite binds, which failed the audience pruning
    ("not json", "JSONDecodeError"),
]


def edit(store, key, value):
    """`value` under `key` as a hand edit puts it there, TEXT even of bytes that aren't UTF-8."""
    with store.transaction():
        store.db.execute("INSERT OR REPLACE INTO kv VALUES (?, CAST(? AS TEXT))", (key, value))


@pytest.mark.parametrize(("value", "kind"), BAD_CURSORS)
def test_a_cursor_that_is_no_message_id_reads_as_absent(tmp_path, caplog, value, kind):
    store = Store(tmp_path)
    assert store.cursor("catchup_cursor:b") == 0 and store.cursor("catchup_cursor:b", 7) == 7
    for good in (0, 5, 2**63 - 1):
        store.set("catchup_cursor:b", good)
        assert store.cursor("catchup_cursor:b", 7) == good
    assert not caplog.records
    edit(store, "catchup_cursor:b", value)
    assert store.cursor("catchup_cursor:b") == 0 and store.cursor("catchup_cursor:b", 7) == 7
    assert [r.getMessage() for r in caplog.records] == [
        f"Stored catchup_cursor unreadable ({kind}): read as absent"
    ]
    store.close()


def test_an_unreadable_value_is_logged_once_per_key_with_its_bot(tmp_path, caplog):
    """#1427: one line per key in a process, however often it is read, whose JSON log line has
    the `bot` of the row, by the bot, the session or the turn in its key. A row of all the VM's
    bots has none, and neither its topic nor a file's path is ever logged."""
    store = Store(tmp_path)
    add_session(store)
    turn = store.insert(
        "turns", session_id="s", trigger_msg_ids="[]", state="completed", started_at=0
    )
    keys = {
        "pending_forks:b": "b",
        "refusal:b:1:private:x": "b",
        "peer_cursor:s": "b",
        "upload:s:/private:name": "b",
        f"turn_tokens:{turn}": "b",
        f"topic_addressees:{turn}:private": None,  # a channel's id, not a turn's
        "unmentioned": None,
    }
    for key in keys:
        edit(store, key, "private, not json")
    for _ in range(3):
        for key in keys:
            assert store.get(key) is None
    lines = [json.loads(JsonFormatter().format(r)) for r in caplog.records]
    assert [(line["msg"], line["bot"]) for line in lines] == [
        (f"Stored {key.partition(':')[0]} unreadable (JSONDecodeError): read as absent", bot)
        for key, bot in keys.items()
    ]
    store.close()


def test_a_damaged_pending_row_or_snapshot_fails_no_read_and_stays(tmp_path, caplog):
    """#1427: `pending_deliveries` leaves out each row that doesn't read or lacks what its
    readers take, logged by the key's prefix, and deletes none; `prune_audience` defers for one as
    for any other pending row, and keeps a snapshot that SQLite doesn't take for JSON text."""
    store = Store(tmp_path)
    prefix = "pending_delivery:b:"
    good = dict(message_id=5, sender_id=20, sender="Owner", text="hi", session_id="s", message=None)
    message = dict(id=4, sender_id=20, stream_id=1, subject="topic", timestamp=5)
    unbound = good | dict(message_id=4, session_id=None, message=message, report=True)
    store.set(f"{prefix}5", good)
    store.set(f"{prefix}4", unbound)
    values = [
        "not json",
        b'{"text": "\xff"}',
        "null",
        "[]",
        json.dumps({k: v for k, v in good.items() if k != "session_id"} | {"message_id": 14}),
    ]
    for change in [
        {"message_id": 5},  # another row's
        {"message_id": "16"},
        {"sender_id": None},
        {"sender": 1},
        {"text": None},
        {"text": "\ud800"},  # which SQLite doesn't bind: holding it put the session in error
        {"session_id": 7},
        {"session_id": None},  # no session, and no message to make one from
    ]:
        values.append(json.dumps(good | {"message_id": 10 + len(values)} | change))
    for change in [
        {"id": 4},  # another row's
        {"sender_id": 21},
        {"stream_id": None},
        {"subject": "\udfff"},
        {"timestamp": "5"},
        {"timestamp": float("nan")},
    ]:
        mid = 10 + len(values)
        values.append(
            json.dumps(unbound | dict(message_id=mid, message=message | dict(id=mid) | change))
        )
    damaged = {f"{prefix}{mid}": value for mid, value in enumerate(values, start=10)}
    for key, value in damaged.items():
        edit(store, key, value)
    assert store.pending_deliveries("b") == [unbound, good]
    assert store.pending_deliveries("b") == [unbound, good]
    assert all(store.get(key) is None for key in damaged)  # to a reader by its key too
    assert len(caplog.records) == len(damaged) == 19
    # a caller's check is beside the key's own, never in its place (Codex round 1 on #1688)
    assert store.get(f"{prefix}5", valid=lambda value: False) is None
    assert store.get(f"{prefix}14", valid=lambda value: True) is None
    assert {r.getMessage().partition(" (")[0] for r in caplog.records} == {
        "Stored pending_delivery unreadable"
    }
    assert {r.bot for r in caplog.records} == {"b"}

    snapshots = [f"message_audience:b:{mid}" for mid in range(1, 151)]
    for key in snapshots:
        store.set(key, dict(addressed=False, stream_id=1, topic="topic"))
    odd = {"message_audience:b:3": "not json", "message_audience:b:4": b"[\xff"}
    # and two that `get` refuses and SQLite may take for JSON: they fail nothing, and age out or
    # stay by its version (Codex round 2 on #1617)
    named = b'"stream_id": 1, "topic": "topic"}'
    for mid, value in ((1, b'{"\xff": 1, ' + named), (2, b"{" + named + b"\0bad")):
        edit(store, f"message_audience:b:{mid}", value)
    for key, value in odd.items():
        edit(store, key, value)
    with store.transaction():
        store.db.execute("INSERT INTO kv VALUES ('message_audience:b:0', X'ff00')")
    store.delete(f"{prefix}4")
    store.delete(f"{prefix}5")
    store.prune_audience("b", 1, "topic", 130)
    assert all(store.has(key) for key in snapshots)  # a repaired row would find them
    for key in damaged:
        assert store.has(key)
        store.delete(key)
    store.prune_audience("b", 1, "topic", 130)
    kept = [key for key in snapshots[2:] if store.has(key)]
    assert kept == [*odd, *snapshots[30:]] and store.has("message_audience:b:0")
    store.close()


def test_the_reads_by_a_keys_prefix_use_its_index_and_take_the_same_rows(tmp_path):
    """#1784: each was `substr(key, 1, n) = prefix`, a read of the whole table. A bot whose name
    begins with another's, and the keys that only a hand edit makes (#1427): not UTF-8, with a
    NUL, a BLOB."""
    store = Store(tmp_path)
    statements = []
    for kind in ("pending_delivery", "message_audience"):
        keys = [f"{kind}{rest}" for rest in (":b", ":b:", ":b:1", ":b:é", ":b:\0", ":b:\U0010ffff")]
        keys += [f"{kind}{rest}" for rest in (":b;", ":b;1", ":b2:1", ":a:1", ":B:1", "", "s:b:1")]
        with store.transaction():
            store.db.executemany("INSERT INTO kv VALUES (?, '{}')", [(key,) for key in keys])
            for odd in (b":b:\xff", b":b:1\xc3", b":b\xff:1"):
                query = "INSERT INTO kv VALUES (CAST(? AS TEXT), '{}')"
                store.db.execute(query, (kind.encode() + odd,))
            store.db.execute("INSERT INTO kv VALUES (?, '{}')", (f"{kind}:b:9".encode(),))
        prefix = f"{kind}:b:"
        by_index = store.db.execute(
            "SELECT rowid FROM kv WHERE key >= ? AND key < ?", store_module._prefix_range(prefix)
        )
        before = store.db.execute(
            "SELECT rowid FROM kv WHERE substr(key, 1, ?) = ?", (len(prefix), prefix)
        )
        taken = {row[0] for row in before}
        assert {row[0] for row in by_index} == taken and len(taken) == 7
    store.db.set_trace_callback(statements.append)
    assert store.pending_deliveries("b") == []
    store.prune_audience("b", 1, "topic", 9)  # looks for a pending row, and finds one
    store.prune_audience("c", 1, "topic", 9)  # finds none, and deletes
    store.db.set_trace_callback(None)
    ranges = [sql for sql in statements if "FROM kv" in sql]
    assert len(ranges) == 4
    for sql in ranges:
        plan = [row["detail"] for row in store.db.execute(f"EXPLAIN QUERY PLAN {sql}")]
        assert any("(key>? AND key<?)" in step for step in plan), plan
        assert not any("SCAN kv" in step for step in plan), plan
    store.close()


COMPLETION = dict(
    session_id="native", turn_id="t", status="failed", final_text="\ud800", native_diff="x",
    error=dict(kind="other", message=None, retry_after_s=None, raw=None),
    usage=dict(input_tokens=1, output_tokens=2, total_tokens=3, context_window=None, cost_usd=0.5),
)  # fmt: skip
FORK = dict(message_id=5, stream_id=1, subject="t", sender_id=20, sender="Owner", text="x")
SETTINGS = dict(model="m", effort=None, approval="never", sandbox=None, account=None, extra={})
SAVED = dict(path="/w/a.txt", mime_type="text/plain", size=3)
#: By key: values as releases have written them (from v0.1.0 on), then values of another shape,
#: each of which failed a reader or made it act wrongly
SHAPES = {
    "addressed_peers:b:1": ([["Peer"]], ["Peer", [1], None]),
    "attach_settings:c:n": (
        [SETTINGS],
        [[], SETTINGS | {"later": 1}, SETTINGS | {"extra": []}, SETTINGS | {"model": ["m"]},
         SETTINGS | {"extra": {"client_ids": [[]]}}],
    ),
    "attachment:s:1:x": (
        [SAVED, {"rejected": True, "notified": False}],
        [[1], {"rejected": True}, SAVED | {"path": 1}, SAVED | {"mime_type": None},
         SAVED | {"later": 1}, {"path": "/w/a"}],
    ),
    "bot_name:b": (["Claude · X"], [1]),
    "client_ids:s": ([["id"]], ["id", [[]]]),
    "completion:1": (
        [COMPLETION, COMPLETION | dict(error=None, usage=None, final_text=None), None],
        [
            [],
            {k: v for k, v in COMPLETION.items() if k != "status"},
            COMPLETION | {"later": 1},
            COMPLETION | {"turn_id": 1},
            COMPLETION | {"status": "running"},
            COMPLETION | {"status": []},
            COMPLETION | {"final_text": 1},
            COMPLETION | {"usage": {}},
            COMPLETION | {"usage": {"input_tokens": "1"}},
            COMPLETION | {"error": {}},
            COMPLETION | {"error": {"kind": "other"}},
            COMPLETION | {"error": {"kind": "no kind", "message": ""}},
        ],
    ),
    "completion_usage:1": (
        [{"cache_read_tokens": 1, "a later one's": "x"}, None],
        [[["cache_read_tokens", 1]], {"cache_read_tokens": "1"}],
    ),
    "diff_overlap:1": ([[], ["Codex · X"]], ["Codex", [1]]),
    "fork_answers:s": (
        [[dict(session_id="f", fork="t", branch=None, status="completed", url=None, answer="",
               truncated=False)]],
        [{}, ["f"], [{"answer": "x"}], [{"session_id": "f", "answer": 1}]],
    ),
    "fork_of_message:1": (["f"], [["f"]]),
    "held_sender:s:1": ([20], [2**63, "20"]),
    "job_notes:s": ([["a note"]], ["a note", {}, 1]),
    "job_report_ids:s": ([[], [5]], [5, [[]]]),
    "job_reports:s": ([0, 1], ["1", None]),
    "message_audience:b:1": (
        [dict(addressed=True, peers=[], stream_id=1, topic="t"), dict(stream_id=None)],
        [[1], "x", {"peers": 1}, {"peers": [[]]}],
    ),
    "pending_forks:b": ([[], [FORK]], [{}, [1], [FORK | {"message_id": "5"}],
                                       [{k: v for k, v in FORK.items() if k != "text"}]]),
    "restart_notice:1": (["stopped"], [1]),
    "sender:s": (["Owner"], [{}, "\ud800"]),
    "session_tokens:s": ([5], ["5", float("nan")]),
    "topic_addressees:1:t": (
        [[], [[5, ["Claude · X"], 1800000000.5]]],
        [{}, [5], [[5, ["x"]]], [["5", ["x"], 1]], [[5, "x", 1]], [[5, ["x"], None]]],
    ),
    "turn_moved:1": (["changed by Codex to ` gpt `"], [["x"], 1]),
    "turn_sender:1": (["Owner"], [["Owner"]]),
    "turn_settings:1": (
        [dict(model="m", effort="high", effort_supported=None)],
        [[], {"later": 1}, {"model": 1}, {"effort": []}],
    ),
    "turn_tokens:1": ([5], [True, -1, []]),
    "upload:s:/w/a:a:x": (["/user_uploads/1/a"], [1]),
    "waiting:s": ([5, None], ["5"]),
    "waiting_text:s": (["⏳", None], [5]),
    "wrong_bot_reply:b:9": ([1800000000.5], ["x", float("inf")]),
}  # fmt: skip


def test_a_value_of_another_shape_than_its_readers_take_is_absent(tmp_path, caplog):
    """#1628, item 6: each key whose value a reader uses unchecked is in `_SHAPES`; what a
    release has written reads as it is, unlogged, and JSON of another shape as absent, logged
    once by the key's prefix, and stays in the store."""
    store = Store(tmp_path)
    assert {key.partition(":")[0] for key in SHAPES} == store_module._SHAPES.keys()
    absent = object()
    for key, (good, bad) in SHAPES.items():
        for value in good:
            store.set(key, value)
            assert store.get(key, absent) == value, (key, value)
        assert not caplog.records, key
        for value in bad:
            store.set(key, value)
            store._refused.clear()  # as in a new process (#1427)
            assert store.get(key, absent) is absent, (key, value)
            assert store.get(key, absent) is absent and store.has(key)
            kind = key.partition(":")[0]
            assert [r.getMessage() for r in caplog.records] == [
                f"Stored {kind} unreadable (ValueError): read as absent"
            ]
            caplog.clear()
    store.close()


@pytest.mark.parametrize("snapshot", [[1], "x", 5, None])
def test_a_snapshot_that_is_no_object_keeps_no_delivered_message_held(tmp_path, snapshot):
    """#1628, item 1: `clear_held` failed on it, in the transaction of an accepted input, and
    the message, delivered already, stayed held."""
    store = Store(tmp_path)
    add_session(store)
    for mid in (10, 11):
        store.hold("s", mid, "owner", "input")
        store.set(f"message_audience:b:{mid}", dict(addressed=True, peers=[]))
    store.set("message_audience:b:10", snapshot)
    store.clear_held("s", [10, 11])
    assert store.held("s") == []
    assert store.has("message_audience:b:10") and not store.has("message_audience:b:11")
    store.close()


def test_an_earlier_releases_null_completion_rows_are_removed_at_open(tmp_path):
    """#1439: a settled turn's `completion:{turn}`, which releases before set to `null` and
    never deleted, goes at the next open; a pending one and every other key stay."""
    store = Store(tmp_path)
    for key, value in [
        ("completion:1", None),
        ("completion:2", {"status": "completed"}),  # a delivery still pending
        ("completion_usage:3", None),
        ("waiting:completion:4", None),
        ("Completion:5", None),
    ]:
        store.set(key, value)
    store.close()
    store = Store(tmp_path)
    keys = {key for (key,) in store.db.execute("SELECT key FROM kv")}
    store.close()
    assert keys == {"completion:2", "completion_usage:3", "waiting:completion:4", "Completion:5"}


def test_what_an_earlier_release_left_of_an_approval_is_settled_at_open(tmp_path):
    """#1520: a request nobody can answer any more counts as answered elsewhere, as idle
    stop reads it (`count_running`); an answered row stays, and `steer_sender:` goes."""
    store = Store(tmp_path)
    add_session(store, id="s", state="running")
    for rid, state in (("open", "pending"), ("done", "declined")):
        store.insert(
            "approvals",
            request_id=rid,
            session_id="s",
            message_id=1,
            kind="command",
            state=state,
            created_at=1.0,
        )
    store.set("steer_sender:s", {"turn": 1, "id": 20, "name": "Alice"})
    store.close()
    store = Store(tmp_path)
    states = {row["request_id"]: row["state"] for row in store.rows("approvals")}
    assert states == {"open": "resolved_elsewhere", "done": "declined"}
    assert not store.has("steer_sender:s")
    store.close()


def test_null_predicates_match_and_update(tmp_path):
    store = Store(tmp_path)
    store.claim("bot", 1)
    assert len(store.rows("inbound", session_id=None)) == 1
    store.update("inbound", {"session_id": None}, disposition="command")
    assert store.rows("inbound", session_id=None)[0]["disposition"] == "command"
    store.close()


def test_an_update_writes_only_a_row_that_differs(tmp_path):
    """#1788: rewriting a `state` writes its indexes, and so the disk, whatever it was. A row that
    holds the values already isn't written, by the count of the rows changed and by the write-ahead
    log's size, which is what a commit flushes; a row that differs in one column of two is."""
    store = Store(tmp_path)
    add_session(store)
    add_session(store, id="other", native_id="n2", card_message_id=2, topic="t2", state="error")
    log = tmp_path / "zab.db-wal"

    def written(where, **values):
        rows, size = store.db.total_changes, log.stat().st_size
        store.update("sessions", where, **values)
        assert (log.stat().st_size > size) == (store.db.total_changes > rows)
        return store.db.total_changes - rows

    assert written({"id": "s"}, state="idle", settings_json="{}") == 0
    assert written({"id": "s"}, last_sender_id=None, updated_at=0) == 0
    assert written({"id": "s"}, state="idle", last_sender_id=20) == 1  # from NULL
    assert written({"id": "s"}, last_sender_id=None) == 1  # and to NULL
    assert written({"bot": "b"}, state="idle") == 1  # of two rows, the one that differs
    assert {row["state"] for row in store.rows("sessions")} == {"idle"}
    store.close()


def test_consumed_or_dropped_messages_release_only_their_peer_keys(tmp_path):
    store = Store(tmp_path)
    add_session(store)
    for mid in (10, 11, 12):
        store.hold("s", mid, "owner", "input")
        store.set(f"addressed_peers:b:{mid}", ["Peer"])
        store.set(f"message_audience:b:{mid}", dict(addressed=True, peers=["Peer"]))
    store.set("addressed_peers:other-bot:10", ["Peer"])
    store.set("pending_delivery:b:12", dict(message_id=12))
    store.clear_held("s", [10, 12])
    assert store.get("addressed_peers:b:10") is None
    assert store.get("message_audience:b:10") is None
    assert store.get("addressed_peers:b:11") == ["Peer"]
    assert store.get("addressed_peers:b:12") == ["Peer"]
    assert store.get("addressed_peers:other-bot:10") == ["Peer"]
    store.close()


def test_audience_pruning_preserves_replay_windows_pending_work_and_legacy(tmp_path):
    store = Store(tmp_path)
    add_session(store)
    for mid in range(1, 151):
        store.set(
            f"message_audience:b:{mid}",
            dict(addressed=False, peers=["Peer"], stream_id=1, topic="topic"),
        )
    store.set("message_audience:b:1000", dict(addressed=False, peers=["Peer"]))  # legacy
    store.set("message_audience:other:1", dict(stream_id=1, topic="topic"))
    store.set("message_audience:b:1001", dict(stream_id=1, topic="different"))
    store.set("pending_delivery:b:15", dict(message_id=15))
    store.prune_audience("b", 1, "topic", 130)
    assert store.get("message_audience:b:1") is not None
    store.delete("pending_delivery:b:15")
    store.hold("s", 15, "Owner", "delayed")
    store.prune_audience("b", 1, "topic", 130)
    assert store.get("message_audience:b:1") is not None
    store.clear_held("s", [15])
    store.close()
    store = Store(tmp_path)
    store.prune_audience("b", 1, "topic", 130)
    for mid in range(1, 151):
        assert (store.get(f"message_audience:b:{mid}") is not None) == (mid > 30)
    for key in ("message_audience:b:1000", "message_audience:other:1", "message_audience:b:1001"):
        assert store.get(key) is not None
    store.close()

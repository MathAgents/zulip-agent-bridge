"""Durable bridge state and process locks (SPEC §6)."""

from __future__ import annotations

import fcntl
import json
import logging
import re
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from functools import partial
from pathlib import Path
from typing import Any

from zab.core.types import (
    Attachment,
    ErrorInfo,
    ErrorKind,
    SessionSettings,
    TokenUsage,
    TurnCompleted,
    TurnStatus,
)

_SCHEMA = """
CREATE TABLE sessions (
 id TEXT PRIMARY KEY, bot TEXT NOT NULL, backend TEXT NOT NULL,
 native_id TEXT NOT NULL, card_message_id INTEGER NOT NULL UNIQUE,
 stream_id INTEGER NOT NULL, topic TEXT NOT NULL, workspace TEXT NOT NULL,
 workspace_mode TEXT NOT NULL, repo_root TEXT NOT NULL, branch TEXT,
 start_snapshot TEXT, settings_json TEXT NOT NULL, state TEXT NOT NULL,
 shared INTEGER NOT NULL DEFAULT 0, last_sender_id INTEGER,
 created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX sessions_native ON sessions(backend, native_id)
 WHERE state != 'detached';
CREATE UNIQUE INDEX sessions_topic ON sessions(bot, stream_id, topic)
 WHERE state != 'detached';
CREATE TABLE turns (
 id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
 native_turn_id TEXT, trigger_msg_ids TEXT NOT NULL, state TEXT NOT NULL,
 status_message_id INTEGER, final_message_ids TEXT, start_snapshot TEXT,
 pgid INTEGER, sender_id INTEGER, started_at REAL NOT NULL, ended_at REAL,
 UNIQUE(session_id, native_turn_id)
);
CREATE TABLE approvals (
 request_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
 message_id INTEGER, kind TEXT NOT NULL, state TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE inbound (
 message_id INTEGER NOT NULL, bot TEXT NOT NULL, session_id TEXT,
 disposition TEXT NOT NULL, handled_at REAL NOT NULL, PRIMARY KEY(message_id, bot)
);
CREATE TABLE held (
 message_id INTEGER NOT NULL, session_id TEXT NOT NULL REFERENCES sessions(id),
 sender TEXT NOT NULL, content TEXT NOT NULL, received_at REAL NOT NULL,
 PRIMARY KEY(message_id, session_id)
);
CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def _migration_1(db: sqlite3.Connection) -> None:
    db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "PRAGMA user_version=1; COMMIT;")


#: Nullable columns added to an existing database where they are missing, without a new
#: `user_version`: a zab that predates them still opens the database (a rollback on a VM,
#: whose state survives it), reading and writing rows by column name. `parent_session_id`
#: is the zab session a `!fork` copied (issue #202), NULL for every other session.
_ADDED_COLUMNS = (("sessions", "parent_session_id", "TEXT"),)


def _missing_columns(db: sqlite3.Connection) -> list[tuple[str, str, str]]:
    return [
        (table, name, kind)
        for table, name, kind in _ADDED_COLUMNS
        if name not in {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
    ]


def _add_columns(db: sqlite3.Connection) -> None:
    if not _missing_columns(db):
        return
    db.execute("BEGIN IMMEDIATE")  # a second process opening the store waits, then finds them
    try:
        for table, name, kind in _missing_columns(db):  # again, under the write lock
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    except BaseException:
        db.rollback()
        raise
    db.commit()


#: Tables created in an existing database where they are missing, again without a new
#: `user_version`: an older zab ignores them. `message_edits` keeps the edits of each message a
#: bot edited, for their bounds (`EditBounds.keep`; SPEC §4.9, §6.2; #757): how many, and when
#: the last went out, on the wall clock, which a reboot doesn't start again. `message_finals`
#: holds a row for each of those whose final edit went out (#806), and in `pending` a repeat of
#: it held back for its gap, until it is sent. A table of its own, not a column of
#: `message_edits`, whose zab (#757) writes its rows by position: with a fifth column there, a
#: rollback to it would fail every edit-count write, and so every edit.
_ADDED_TABLES = {
    "message_edits": """CREATE TABLE IF NOT EXISTS message_edits (
 bot TEXT NOT NULL, message_id INTEGER NOT NULL, edits INTEGER NOT NULL,
 edited_at REAL NOT NULL, PRIMARY KEY (bot, message_id)
)""",
    "message_finals": """CREATE TABLE IF NOT EXISTS message_finals (
 bot TEXT NOT NULL, message_id INTEGER NOT NULL, pending TEXT, PRIMARY KEY (bot, message_id)
)""",
    # the background jobs the bridge has seen (SPEC §6.2, §7.14; #655): its watcher's
    "jobs": """CREATE TABLE IF NOT EXISTS jobs (
 id TEXT PRIMARY KEY, bot TEXT NOT NULL, session_id TEXT, name TEXT NOT NULL,
 state TEXT NOT NULL, started_at REAL NOT NULL, ended_at REAL, result TEXT, handled_at REAL,
 end_message_id INTEGER, report_turn_id INTEGER
)""",
    # ... and each end post being tried, one per session (#940's review round 2): its jobs
    # and its sends, each one's jobs and destination (JSON), its first try, its tries, its
    # next, and whether a send may have landed unseen (`unknown`), so that no restart sends it
    # again unlooked for
    "job_posts": """CREATE TABLE IF NOT EXISTS job_posts (
 id INTEGER PRIMARY KEY, bot TEXT NOT NULL, session_id TEXT NOT NULL, job_ids TEXT NOT NULL,
 sends TEXT NOT NULL, first_at REAL NOT NULL, attempts INTEGER NOT NULL, next_at REAL NOT NULL,
 unknown INTEGER NOT NULL, UNIQUE (bot, session_id)
)""",
    # the token log (SPEC §6.2; #1108): a row per turn that ended with counts, numbers and the
    # backend's kind alone; what `count_turn` keeps and for how long, `_prune_usage`
    "turn_usage": """CREATE TABLE IF NOT EXISTS turn_usage (
 id INTEGER PRIMARY KEY, ended_at REAL NOT NULL, backend TEXT NOT NULL, input_tokens INTEGER,
 cache_read_tokens INTEGER, cache_write_tokens INTEGER, output_tokens INTEGER
)""",
}
#: The token log's counts, each the `TokenUsage` field of its name, and its backends, the kinds
#: (`types.BackendKind`), never a name from the config
USAGE_COUNTS = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")
USAGE_BACKENDS = ("claude", "codex")
#: Its bounds: the newest rows, of one day. A row more than `USAGE_SKEW_S` ahead of the clock was
#: written before the clock was set back: no read counts it, and the next write deletes it.
USAGE_ROWS = 1000
USAGE_AGE_S = 86400.0
USAGE_SKEW_S = 60.0
#: A final mark whose message has no count: one #757's zab forgot after a rollback, which
#: never names `message_finals`. Removed at each start.
_ORPHAN_FINALS = """DELETE FROM message_finals WHERE NOT EXISTS (SELECT 1 FROM message_edits e
 WHERE e.bot=message_finals.bot AND e.message_id=message_finals.message_id)"""
#: A settled turn's `completion:{turn}`, which releases before #1439 set to `null` and never
#: deleted, one per turn; it reads as absent, as `null` did. Removed at each open of a store.
_NULL_COMPLETIONS = "DELETE FROM kv WHERE key GLOB 'completion:*' AND value = 'null'"
#: What a release before #1520 left of a Codex approval: a request still open when its bridge
#: stopped, which nobody can answer now, and the name an approval would have mentioned. At each
#: open. The table stays: older releases write it, and `workshop/admin/idle_stop.py` reads it.
_SETTLED_APPROVALS = "UPDATE approvals SET state='resolved_elsewhere' WHERE state='pending'"
_STEER_SENDERS = "DELETE FROM kv WHERE key GLOB 'steer_sender:*'"
#: The `kv` keys whose second part is a bot's name, and those whose second part is a turn's id,
#: for the `bot` of a refused value's log line (`Store._bot`); most others have a session's id.
_BOT_KEYS = frozenset(
    "addressed_peers bot_name catchup_cursor catchup_initial catchup_pending catchup_reconcile"
    " last_event_id message_audience pending_delivery pending_forks reaction refusal site"
    " wrong_bot_reply".split()
)
_TURN_KEYS = frozenset(
    "answer_parts completion completion_usage completion_warning diff_message diff_overlap"
    " login_line restart_notice turn_ping turn_sender turn_settings turn_tokens".split()
)


def is_message_id(value: Any) -> bool:
    """Whether a stored value is a Zulip message's id, or 0 for none: an int, not a bool, that
    SQLite's INTEGER holds, as the store's own columns of them do (#1427)."""
    return type(value) is int and 0 <= value < 2**63


def token_count(value: Any) -> int | None:
    """A token count as the log keeps it: an int from 0 up to what JSON's readers hold exactly;
    anything else None, not reported."""
    return value if type(value) is int and 0 <= value < 2**53 else None


def _prefix_range(prefix: str) -> tuple[str, str]:
    """The bounds of `key >= ? AND key < ?` for the `kv` keys that begin with `prefix`, which ends
    in an ASCII character such as `:`: the prefix, and it with that character raised by one.
    SQLite finds the range by the key's index, where `substr(key, 1, n) = ?` read the whole table,
    twice a session at each start (#1784). It takes the same rows: the column compares by its
    bytes (BINARY), so a key whose rest isn't UTF-8 is in the range, and a key stored as a BLOB,
    which sorts after every text and equalled none, is out of it, as before."""
    return prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1)


def _is_text(value: Any) -> bool:
    """Whether a stored value is a string SQLite binds: no lone surrogate, as JSON's `\\ud800`."""
    try:
        return isinstance(value, str) and value.encode() is not None
    except UnicodeEncodeError:
        return False


def _is_pending(value: Any, message_id: str) -> bool:
    """Whether a `pending_delivery:{bot}:{message_id}` value holds what its readers take: its
    message's id, sender and text, and its session's id, or, with none yet, the message, of
    that id and sender, with its channel, topic and time (`recover_pending_creations`)."""
    if not (
        isinstance(value, dict)
        and is_message_id(value.get("message_id"))
        and str(value["message_id"]) == message_id
        and is_message_id(value.get("sender_id"))
        and _is_text(value.get("sender"))
        and _is_text(value.get("text"))
    ):
        return False
    if value.get("session_id", "") is not None:
        return _is_text(value.get("session_id")) and value["session_id"] != ""
    message = value.get("message")
    return (
        isinstance(message, dict)
        and is_message_id(message.get("id"))
        and message["id"] == value["message_id"]
        and is_message_id(message.get("sender_id"))
        and message["sender_id"] == value["sender_id"]
        and is_message_id(message.get("stream_id"))
        and _is_text(message.get("subject"))
        and type(message.get("timestamp", 0)) in (int, float)
        and 0 <= message.get("timestamp", 0) < 2**63  # neither NaN nor infinite
    )


def escaped(text: str) -> str:
    """`text` with each lone surrogate as its escape (`\\udcff`), as `jobreport.one_line` writes
    a command line's byte that isn't UTF-8. Up to 0.2.26 a job's report prompt kept the
    surrogate, which neither SQLite nor Claude's stdin takes (#1427; #1628, item 5)."""
    return text.encode("utf-8", "backslashreplace").decode()


def _is_number(value: Any) -> bool:
    """Whether a stored value is a time or a total: neither a bool, negative, NaN nor infinite."""
    return type(value) in (int, float) and 0 <= value < 2**63


def _list_of(valid: Callable[[Any], bool]) -> Callable[[Any], bool]:
    return lambda value: isinstance(value, list) and all(valid(item) for item in value)


def _fields_of(value: Any, cls: type, *needed: str) -> bool:
    """Whether `cls(**value)` takes `value`: an object with the fields `needed` and none that
    `cls` lacks, as a later release's could be after a rollback."""
    fields = cls.__dataclass_fields__  # type: ignore[attr-defined]
    return isinstance(value, dict) and set(needed) <= value.keys() <= fields.keys()


def _is_usage(value: Any) -> bool:
    """A completion's counts, or its later ones (`completion_usage`), each a number or None. A
    field this release lacks is let through: `SessionActor` leaves it out."""
    return isinstance(value, dict) and all(
        value.get(name) is None or type(value[name]) in (int, float)
        for name in TokenUsage.__dataclass_fields__
    )


def _is_completion(value: Any) -> bool:
    """What `SessionActor` makes a turn's completion of. None: a settled turn's, up to 0.2.26."""
    if value is None:
        return True
    if not (
        _fields_of(value, TurnCompleted, "session_id", "turn_id", "status")
        and isinstance(value["turn_id"], str)
        and value["status"] in tuple(TurnStatus)
        and isinstance(value.get("final_text"), str | None)
        and (value.get("usage") is None or (value["usage"] and _is_usage(value["usage"])))
    ):
        return False
    error = value.get("error")
    return error is None or (
        _fields_of(error, ErrorInfo, "kind", "message") and error["kind"] in tuple(ErrorKind)
    )


def _is_attachment(value: Any) -> bool:
    """A message's file as saved, or the mark of one rejected (`attachments`)."""
    if isinstance(value, dict) and value.get("rejected"):
        return "notified" in value
    return _fields_of(value, Attachment, "path", "mime_type", "size") and all(
        _is_text(value[k]) for k in ("path", "mime_type")
    )


def _is_settings(value: Any) -> bool:
    """A listed session's settings (`attach`), each a string or None, beside `extra`, which
    every listing leaves empty."""
    return (
        _fields_of(value, SessionSettings)
        and value.get("extra") in (None, {})
        and all(isinstance(v, str | None) for k, v in value.items() if k != "extra")
    )


def _is_waiting_fork(value: Any) -> bool:
    """A `!fork` that waits for its session (`fork.defer_fork`)."""
    return (
        isinstance(value, dict)
        and all(is_message_id(value.get(k)) for k in ("message_id", "stream_id", "sender_id"))
        and all(_is_text(value.get(k)) for k in ("subject", "sender", "text"))
    )


def _is_fork_answer(value: Any) -> bool:
    """A fork's answer for its parent's next input (`peer_context.fork_context`)."""
    return (
        isinstance(value, dict)
        and isinstance(value.get("session_id"), str)
        and isinstance(value.get("answer"), str | None)
    )


def _is_addressee_entry(value: Any) -> bool:
    """A prompt of a topic's record: its message, the bots it named, when (`unmentioned`)."""
    return (
        isinstance(value, list)
        and len(value) == 3
        and is_message_id(value[0])
        and _is_texts(value[1])
        and _is_number(value[2])
    )


_is_texts = _list_of(_is_text)
#: By a key's prefix, the shape its readers take, for each key whose value a reader uses with no
#: check of its own. Every form a release has written passes, a `null` too where one wrote it; what
#: doesn't, which a hand edit puts there, reads as absent (`Store._read`; #1628, item 6): it failed
#: its reader, so that, for one, no bot of the VM started while a turn to deliver had such a
#: `completion`. A field is checked, however deep, where JSON of another type fails its reader; a
#: value of the right type isn't judged, such as a turn's id that is another's, nor is a field
#: whose reader copes. Not here: the keys read for being there or for their truth alone, those whose
#: reader checks them (`answer_parts`, `deferred`), and those `get` is given a
#: `valid` for.
_SHAPES: dict[str, Callable[[Any], bool]] = {
    "addressed_peers": _is_texts,
    "attach_settings": _is_settings,
    "attachment": _is_attachment,
    "bot_name": _is_text,
    "client_ids": _is_texts,
    "completion": _is_completion,
    "completion_usage": lambda v: v is None or _is_usage(v),
    "diff_overlap": _is_texts,
    "fork_answers": _list_of(_is_fork_answer),
    "fork_of_message": _is_text,
    "held_sender": is_message_id,
    "job_notes": lambda v: isinstance(v, list),  # `take_notes` checks each
    "job_report_ids": _list_of(is_message_id),
    "job_reports": is_message_id,  # a count: the same integers
    "message_audience": lambda v: isinstance(v, dict) and _is_texts(v.get("peers", [])),
    "pending_forks": _list_of(_is_waiting_fork),
    "restart_notice": _is_text,
    "sender": _is_text,
    "session_tokens": _is_number,
    "topic_addressees": _list_of(_is_addressee_entry),
    "turn_moved": _is_text,
    "turn_sender": _is_text,
    "turn_settings": lambda v: (
        isinstance(v, dict)
        and v.keys() <= {"model", "effort", "effort_supported"}
        and all(isinstance(v.get(k), str | None) for k in ("model", "effort"))
    ),
    "turn_tokens": _is_number,
    "upload": _is_text,
    "waiting": lambda v: v is None or is_message_id(v),
    "waiting_text": lambda v: v is None or _is_text(v),
    "wrong_bot_reply": _is_number,
}


def _add_tables(db: sqlite3.Connection) -> None:
    present = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if _ADDED_TABLES.keys() <= present:
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        for schema in _ADDED_TABLES.values():  # IF NOT EXISTS: another store may have made it
            db.execute(schema)
    except BaseException:
        db.rollback()
        raise
    db.commit()


class Store:
    """Small synchronous transactions; callers must never await within one."""

    def __init__(self, state_dir: str | Path) -> None:
        root = self.state_dir = Path(state_dir)
        root.mkdir(parents=True, exist_ok=True)
        self._refused: set[str] = set()  # the keys whose value was logged as unreadable
        self._usage_failed = False  # a failed write of the token log was logged
        self.db = sqlite3.connect(root / "zab.db", timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > 1:
            self.db.close()
            raise ValueError(f"unsupported database schema version {version}")
        if version == 0:
            _migration_1(self.db)
        _add_columns(self.db)
        _add_tables(self.db)
        with self.transaction():
            self.db.execute(_ORPHAN_FINALS)
            self.db.execute(_NULL_COMPLETIONS)
            self.db.execute(_SETTLED_APPROVALS)
            self.db.execute(_STEER_SENDERS)
            self._prune_usage(time.time())
        self._columns = {
            name: {r[1] for r in self.db.execute(f"PRAGMA table_info({name})")}
            for name in ("sessions", "turns", "approvals", "inbound", "held", "kv", *_ADDED_TABLES)
        }

    def close(self) -> None:
        self.db.close()

    def rows(self, table: str, **where: Any) -> list[dict[str, Any]]:
        """Read by exact field equality; identifiers are restricted to the schema."""
        self._validate(table, where)
        clause = " AND ".join(f"{name} IS ?" for name in where) or "1"
        query = f"SELECT * FROM {table} WHERE {clause}"  # noqa: S608
        return [dict(row) for row in self.db.execute(query, tuple(where.values()))]

    def turn_states(self, session_id: str) -> list[tuple[int, str, int | None]]:
        """A session's turns: (id, state, status message's id). Not their `start_snapshot`,
        which `rows` reads too, and which lists the untracked files (#1439)."""
        query = "SELECT id, state, status_message_id FROM turns WHERE session_id=?"
        return [tuple(row) for row in self.db.execute(query, (session_id,))]

    def completed_turn(self, backend: str, native_id: str) -> bool:
        """Whether a turn of the native session completed, in any topic it was attached to."""
        query = """SELECT 1 FROM turns WHERE state='completed' AND session_id IN
            (SELECT id FROM sessions WHERE backend=? AND native_id=?) LIMIT 1"""
        return self.db.execute(query, (backend, native_id)).fetchone() is not None

    def insert(self, table: str, **values: Any) -> int:
        self._validate(table, values)
        columns = ", ".join(values)
        placeholders = ", ".join("?" for _ in values)
        with self.transaction():
            cursor = self.db.execute(
                f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",  # noqa: S608
                tuple(values.values()),
            )
        return cursor.lastrowid or 0

    def update(self, table: str, where: dict[str, Any], **values: Any) -> None:
        """Write `values` in the rows matching `where`, but in none that holds them all already:
        rewriting an indexed column is a flush of the disk, whatever it was, and every session's
        reopen did it (#1788). SQLite compares the stored row, not a caller's copy, so a row whose
        earlier write failed is still written."""
        self._validate(table, where)
        self._validate(table, values)
        if not where or not values:
            raise ValueError("update requires predicates and values")
        assignments = ", ".join(f"{name} = ?" for name in values)
        clause = " AND ".join(f"{name} IS ?" for name in where)
        differs = " OR ".join(f"{name} IS NOT ?" for name in values)
        with self.transaction():
            self.db.execute(
                f"UPDATE {table} SET {assignments} WHERE {clause} AND ({differs})",  # noqa: S608
                (*values.values(), *where.values(), *values.values()),
            )

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Group synchronous mutations atomically; nested store methods join the transaction."""
        # Never await inside this scope: other coroutines would join the transaction.
        outer = not self.db.in_transaction
        if outer:
            self.db.execute("BEGIN")
        try:
            yield
        except BaseException:
            if outer:
                self.db.rollback()
            raise
        else:
            if outer:
                self.db.commit()

    def pending_deliveries(self, bot: str) -> list[dict[str, Any]]:
        """The messages taken in for `bot` and not handed to a session yet, oldest first. A row
        that doesn't read, or lacks what its readers take (`_is_pending`), which only a hand edit
        puts there, is logged and left out, and stays in the store as it is, for a repair: its
        own message isn't delivered, and no other waits for it (#1427). `get` reads it as absent
        too, so that no reader by its key, such as the report cap's count, waits for it. It failed
        this read before, and with it the bot's start (`BotBridge.has_work`)."""
        found = []
        for raw_key, raw in self.db.execute(
            "SELECT CAST(key AS BLOB), CAST(value AS BLOB) FROM kv WHERE key >= ? AND key < ?",
            _prefix_range(f"pending_delivery:{bot}:"),
        ).fetchall():
            value = self._read(raw_key.decode("utf-8", "replace"), raw, None)
            if value is not None:
                found.append(value)
        return sorted(found, key=lambda value: value["message_id"])

    def claim(self, bot: str, message_id: int, session_id: str | None = None) -> bool:
        """Durably claim a message before any side effect; duplicates return False."""
        with self.transaction():
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO inbound VALUES (?, ?, ?, 'ignored', ?)",
                (message_id, bot, session_id, time.time()),
            )
        return cursor.rowcount == 1

    def hold(self, session_id: str, message_id: int, sender: str, content: str) -> None:
        with self.transaction():
            self.db.execute(
                "INSERT OR IGNORE INTO held VALUES (?, ?, ?, ?, ?)",
                (message_id, session_id, sender, content, time.time()),
            )

    def held(self, session_id: str) -> list[dict[str, Any]]:
        return sorted(self.rows("held", session_id=session_id), key=lambda r: r["message_id"])

    def clear_held(self, session_id: str, message_ids: list[int]) -> None:
        """Remove only successfully delivered messages, preserving newer arrivals."""
        with self.transaction():
            self.db.executemany(
                "DELETE FROM held WHERE session_id=? AND message_id=?",
                [(session_id, mid) for mid in message_ids],
            )
            for mid in message_ids:  # its sender's id (`SessionActor.deliver`, #1385)
                self.delete(f"held_sender:{session_id}:{mid}")
            session = self.rows("sessions", id=session_id)
            if session:
                bot = session[0]["bot"]
                for mid in message_ids:
                    if self.has(f"pending_delivery:{bot}:{mid}"):  # a damaged one too (#1427)
                        continue
                    self.delete(f"addressed_peers:{bot}:{mid}")
                    key = f"message_audience:{bot}:{mid}"
                    if self.get(key, {}).get("addressed") is True:
                        self.delete(key)  # Peer history only consumes unaddressed snapshots.

    def prune_audience(self, bot: str, stream_id: int, topic: str, through: int) -> None:
        """Keep 100 consumed snapshots per topic for fresh-session peer context.

        Defer while this bot has held/pending input: an older trigger may still
        need the snapshots before its anchor. Legacy snapshots lack topic data
        and cannot safely be aged out here.

        No damaged pending row or snapshot fails this, which the transaction that takes delivered
        messages off hold runs (`SessionActor.accept_input`; #1427): the pending rows are only
        looked for, so that a damaged one defers as any other does, and a repair of it still
        finds its snapshots; and a snapshot that SQLite doesn't take for JSON text (`json_valid`)
        stays, as a legacy one does. One it takes ages out by its channel and topic like any
        other, even one `get` refuses, such as with bytes that aren't UTF-8: `json_valid` doesn't
        look.
        """
        if (
            self.db.execute(
                "SELECT 1 FROM kv WHERE key >= ? AND key < ? LIMIT 1",
                _prefix_range(f"pending_delivery:{bot}:"),
            ).fetchone()
            or self.db.execute(
                "SELECT 1 FROM held h JOIN sessions s ON s.id=h.session_id WHERE s.bot=? LIMIT 1",
                (bot,),
            ).fetchone()
        ):
            return
        prefix = f"message_audience:{bot}:"
        rest = len(prefix) + 1  # where the message's id starts in the key
        with self.transaction():
            self.db.execute(
                """DELETE FROM kv WHERE key IN (
                    SELECT key FROM kv
                    WHERE key >= ? AND key < ?
                      AND CASE WHEN typeof(value) = 'text' AND json_valid(value) THEN
                        json_extract(value, '$.stream_id') = ?
                        AND json_extract(value, '$.topic') = ? END
                      AND CAST(substr(key, ?) AS INTEGER) <= ?
                    ORDER BY CAST(substr(key, ?) AS INTEGER) DESC
                    LIMIT -1 OFFSET 100
                )""",
                (*_prefix_range(prefix), stream_id, topic, rest, through, rest),
            )

    def overlapping_bots(self, session_id: str, start: float, end: float) -> list[str]:
        """Other sessions whose workspace-wide turn interval overlaps this diff."""
        rows = self.db.execute(
            """SELECT DISTINCT peer.bot FROM turns t
               JOIN sessions peer ON peer.id=t.session_id
               JOIN sessions own ON own.id=?
               WHERE peer.id != own.id AND peer.repo_root=own.repo_root
                 AND t.started_at < ? AND (t.ended_at IS NULL OR t.ended_at > ?)
               ORDER BY peer.bot""",
            (session_id, end, start),
        )
        return [row["bot"] for row in rows]

    def edit_counts(self, bot: str) -> list[tuple[int, int, float, bool]]:
        """The edits kept of `bot`'s messages (`EditBounds.keep`, #757): (message id, edits, when
        the last went out, whether its final edit did), the least recently edited first."""
        rows = self.db.execute(
            "SELECT e.message_id, e.edits, e.edited_at, f.message_id IS NOT NULL"
            " FROM message_edits e LEFT JOIN message_finals f"
            " ON f.bot=e.bot AND f.message_id=e.message_id WHERE e.bot=?"
            " ORDER BY e.edited_at, e.message_id",
            (bot,),
        )
        return [(row[0], row[1], row[2], bool(row[3])) for row in rows]

    def keep_edit_count(
        self,
        bot: str,
        message_id: int,
        edits: int,
        edited_at: float,
        forget: tuple[int, ...] = (),
        *,
        final: bool = False,
    ) -> None:
        """Keep a message's edits and whether its final edit went out, and forget those of the
        messages in `forget`, at once. Columns by name: a later table may have more (#806)."""
        with self.transaction():
            self.db.execute(
                "INSERT INTO message_edits (bot, message_id, edits, edited_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(bot, message_id)"
                " DO UPDATE SET edits=excluded.edits, edited_at=excluded.edited_at",
                (bot, message_id, edits, edited_at),
            )
            self.db.execute(
                "INSERT OR IGNORE INTO message_finals (bot, message_id) VALUES (?, ?)"
                if final
                else "DELETE FROM message_finals WHERE bot=? AND message_id=? AND pending IS NULL",
                (bot, message_id),
            )
            self.forget_edit_counts(bot, forget)

    def hold_final(self, bot: str, message_id: int, content: str) -> None:
        """Keep a repeat of a message's final edit, held back for its gap, until it is sent."""
        with self.transaction():
            self.db.execute(
                "INSERT INTO message_finals (bot, message_id, pending) VALUES (?, ?, ?)"
                " ON CONFLICT(bot, message_id) DO UPDATE SET pending=excluded.pending",
                (bot, message_id, content),
            )

    def release_final(self, bot: str, message_id: int) -> None:
        with self.transaction():
            self.db.execute(
                "UPDATE message_finals SET pending=NULL WHERE bot=? AND message_id=?",
                (bot, message_id),
            )

    def held_finals(self, bot: str) -> list[tuple[int, str]]:
        """`bot`'s final edits held back and not sent yet: (message id, content)."""
        rows = self.db.execute(
            "SELECT message_id, pending FROM message_finals WHERE bot=? AND pending IS NOT NULL"
            " ORDER BY message_id",
            (bot,),
        )
        return [(row[0], row[1]) for row in rows]

    def forget_edit_counts(self, bot: str, message_ids: tuple[int, ...]) -> None:
        with self.transaction():
            for table in ("message_edits", "message_finals"):
                self.db.executemany(
                    f"DELETE FROM {table} WHERE bot=? AND message_id=?",  # noqa: S608
                    [(bot, mid) for mid in message_ids],
                )

    def count_turn(self, turn_id: int, backend: str, usage: TokenUsage | None) -> None:
        """Keep an ended turn's tokens: its total, `turn_tokens:{turn}`, then, the first time
        alone, its row of the token log (SPEC §6.2; #1108). The total, which is never deleted,
        marks the turn as counted, so that no retry or replay of its completion, after a restart
        or a day later, counts it again. Its write raises what fails. The log's, with its prune,
        is a transaction of its own after it, whatever step of which fails, its commit too, is
        undone, logged once and never raised: that turn stays out of the log, as one does when
        the process dies between the two. No caller holds a transaction, which such a failure
        would undo. A count that is no count (`token_count`) is kept as NULL, not reported, so
        no text gets in. Each backend that gives counts gives their total."""
        if usage is None or usage.total_tokens is None:
            return
        key = f"turn_tokens:{turn_id}"
        counted = self.has(key)
        self.set(key, usage.total_tokens)
        if counted or backend not in USAGE_BACKENDS:
            return
        try:
            with self.transaction():
                now = time.time()
                row = self.db.execute(
                    f"INSERT INTO turn_usage (ended_at, backend, {', '.join(USAGE_COUNTS)})"  # noqa: S608
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (now, backend, *(token_count(getattr(usage, name)) for name in USAGE_COUNTS)),
                ).lastrowid
                self._prune_usage(now, (row or 0) - USAGE_ROWS)
        except Exception as exc:
            with suppress(sqlite3.Error):
                self.db.rollback()  # a commit that failed can leave its transaction open
            if not self._usage_failed:
                self._usage_failed = True
                logging.getLogger("zab.store").warning(
                    "Token log not written (%s): turns go on uncounted", type(exc).__name__
                )

    def _prune_usage(self, now: float, through: int = 0) -> None:
        """Delete the token log's rows up to id `through`, those older than `USAGE_AGE_S`, and
        those ahead of the clock (`USAGE_SKEW_S`)."""
        self.db.execute(
            "DELETE FROM turn_usage WHERE id <= ? OR ended_at < ? OR ended_at > ?",
            (through, now - USAGE_AGE_S, now + USAGE_SKEW_S),
        )

    def forget_job_post(self, post_id: int) -> None:
        """A pending end post's row, gone once it went out or ended (§7.14)."""
        with self.transaction():
            self.db.execute("DELETE FROM job_posts WHERE id=?", (post_id,))

    def forget_job(self, job_id: str) -> None:
        """A job's row, gone with its directory (§7.14's retention)."""
        with self.transaction():
            self.db.execute("DELETE FROM jobs WHERE id=?", (job_id,))

    def get(
        self, key: str, default: Any = None, *, valid: Callable[[Any], bool] | None = None
    ) -> Any:
        """The value `set` kept under `key`, else `default`. One that doesn't read, which only a
        hand edit of the store puts there, is refused: logged, by the key's prefix alone (a key
        can hold a topic), and read as absent, `default`, never the caller's error (#1370), which
        failed whatever read it: under a bad rule `unmentioned`, every message without a
        mention was skipped. The value is read as its bytes, decoded as UTF-8, -16 or -32, as
        `json.loads` picks for bytes, by the BOM or the first bytes, but strictly: its own
        decoding passes a lone surrogate's bytes (`surrogatepass`; Codex round 2 on #1394).
        TEXT that isn't UTF-8 then fails there, not in SQLite's decoding (`OperationalError`,
        which a locked store raises too). What Python's JSON parser takes still reads, as it
        did: JSON's `\\ud800` escape, and `NaN` and `Infinity`, which `set` writes for such a
        float (Codex round 3 on #1394). With `valid`, a value it refuses is absent too, logged
        as a `ValueError` (#1427); so is one of another shape than its key's readers take
        (`_SHAPES`; #1628)."""
        row = self.db.execute(
            "SELECT CAST(value AS BLOB) FROM kv WHERE key IS ?", (key,)
        ).fetchone()
        return default if row is None else self._read(key, row[0], default, valid)

    def cursor(self, key: str, default: int = 0) -> int:
        """The message id kept under `key`, up to which messages are done with, else `default`:
        the one reader of the catch-up's and the peer context's cursors. Anything but a message's
        id (`is_message_id`) reads as absent, logged (#1427): an `Infinity` made the bridge drop
        every message, unlogged, and a string failed each."""
        return self.get(key, default, valid=is_message_id)

    def _read(
        self, key: str, raw: bytes, default: Any, valid: Callable[[Any], bool] | None = None
    ) -> Any:
        """`get`'s reading of a value's bytes. A refused one is logged once per key while the
        store is open, for the bridge the process's life (#1427): a damaged row may be read for
        each message. A value's shape is checked here, for every reader (`_SHAPES`), a pending
        delivery's too (`_is_pending`), beside the caller's `valid`. A job's report's text is read
        `escaped`: its row from 0.2.26 or earlier is then delivered, and nothing is rewritten
        here (#1628, item 5). A person's message, which zab never stored so, stays refused."""
        kind, _, rest = key.partition(":")
        shape = _SHAPES.get(kind)
        try:
            value = json.loads(raw.decode(json.detect_encoding(raw)))
            if kind == "pending_delivery":
                if isinstance(value, dict) and value.get("report") is True:
                    if isinstance(value.get("text"), str):
                        value["text"] = escaped(value["text"])
                shape = partial(_is_pending, message_id=rest.rpartition(":")[2])
            if not all(check(value) for check in (shape, valid) if check is not None):
                raise ValueError("not a value of this key")
            return value
        except (ValueError, RecursionError) as exc:
            if key not in self._refused:
                self._refused.add(key)
                logging.getLogger("zab.store").warning(
                    "Stored %s unreadable (%s): read as absent",
                    kind,
                    type(exc).__name__,
                    extra={"bot": self._bot(key)},
                )
            return default

    def _bot(self, key: str) -> str | None:
        """The bot whose row `key` is, by its second part: the bot's name, or its session's or
        turn's id; None for a row of all the VM's bots, such as a topic's addressees."""
        kind, _, rest = key.partition(":")
        owner = rest.partition(":")[0]
        if kind in _BOT_KEYS:
            return owner
        query = "SELECT bot FROM sessions WHERE id = ?"
        if kind in _TURN_KEYS:
            query = "SELECT bot FROM sessions WHERE id = (SELECT session_id FROM turns WHERE id=?)"
        with suppress(sqlite3.Error):  # a damaged session: the line goes out without its bot
            if row := self.db.execute(query, (owner,)).fetchone():
                return row[0]
        return None

    def set(self, key: str, value: Any) -> None:
        with self.transaction():
            self.db.execute(
                "INSERT INTO kv VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )

    def delete(self, key: str) -> None:
        """Remove transient metadata after its durable operation completes."""
        with self.transaction():
            self.db.execute("DELETE FROM kv WHERE key=?", (key,))

    def has(self, key: str) -> bool:
        """Whether `kv` holds `key`, without reading its value, which may not read (`get`)."""
        return self.db.execute("SELECT 1 FROM kv WHERE key IS ?", (key,)).fetchone() is not None

    def _validate(self, table: str, values: dict[str, Any]) -> None:
        if table not in self._columns or not values.keys() <= self._columns[table]:
            raise ValueError("unknown store table or column")


class BotLock:
    """Lifetime flock; never unlink a lock file, which would permit split ownership."""

    def __init__(self, state_dir: str | Path, bot: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", bot):
            raise ValueError("invalid bot lock name")
        root = Path(state_dir)
        root.mkdir(parents=True, exist_ok=True)
        self._file = (root / f"{bot}.lock").open("a")
        try:
            fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._file.close()
            raise RuntimeError(f"bot {bot} is already running") from exc

    def close(self) -> None:
        self._file.close()

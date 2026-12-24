"""Read bridge state without taking bot locks or opening credentials (SPEC §13.1)."""

import argparse
import json
import math
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from zab.backends.claude import raw_log_mode
from zab.config import Config, load_config
from zab.core import unmentioned
from zab.core.store import USAGE_BACKENDS, USAGE_COUNTS, USAGE_ROWS, USAGE_SKEW_S, token_count

#: The five rollout settings (#1163; `zab.admin.kept.KEYS`, which a test holds equal), and the
#: `kv` key under which `zab run` records those it runs with once ready, with the time
SETTINGS = ("steer", "multi-party", "raw-log", "unmentioned", "claude-effort")
SETTINGS_KEY = "settings"
#: ... and those a participant chooses on their VM over the default (`read_settings`' `chosen`)
CHOSEN = ("unmentioned",)

#: The newest activity (epoch seconds), as `workshop/admin/idle_stop.py` counts it: a message
#: taken in for the agents (not `ignored`), one held for a busy session, a turn started or ended.
LAST_ACTIVITY_SQL = (
    "SELECT max(t) FROM ("
    " SELECT max(handled_at) AS t FROM inbound WHERE disposition != 'ignored'"
    " UNION ALL SELECT max(received_at) FROM held"
    " UNION ALL SELECT max(started_at) FROM turns"
    " UNION ALL SELECT max(ended_at) FROM turns)"
)


def _open(path: Path) -> sqlite3.Connection:
    """The store, read-only, each TEXT value decoded with U+FFFD for bytes that aren't UTF-8:
    one edited into the store by hand reads so, never failing the whole read, whose
    `fetchall()` raised `OperationalError` (#1351)."""
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.text_factory = lambda raw: raw.decode("utf-8", "replace")
    return db


def _plain(value: Any) -> Any:
    """A column's value as strict JSON holds it (#1351): a float that isn't finite is None, and
    a BLOB, which SQLite keeps in any column, text with U+FFFD. zab writes neither: only a hand
    edit of the store puts them there."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


def read_status(config: Config) -> dict[str, Any]:
    """The sessions, the running turns and `last_activity`, from the store as it is: a value
    edited into it reads as null or with U+FFFD, never failing the read or printing what strict
    JSON refuses (`_open`, `_plain`; the times as `ready_at`'s, `_time`: #1351). `last_activity`
    is null for no activity at all, and absent, unknown, when the newest is a time no number
    reads: SQLite sorts TEXT and BLOB above every number, so one `handled_at` edited to `'bad'`
    hides a message taken in seconds ago. Absent, a rollout reads it as unknown and leaves the
    VM running (`idle_stop.in_use`, through `zab gate close`), as it read that text before;
    null would let it stop the VM (Codex round 1 on #1354)."""
    path = Path(config.bridge.state_dir) / "zab.db"
    if not path.exists():
        return {"sessions": [], "running_turns": [], "last_activity": None}
    db = _open(path)
    db.row_factory = sqlite3.Row
    try:
        sessions = [
            {k: _plain(v) for k, v in dict(r).items()}
            for r in db.execute(
                "SELECT id, bot, backend, native_id, stream_id, topic, state, card_message_id "
                "FROM sessions ORDER BY updated_at DESC"
            )
        ]
        # each `site:` row as its bytes, TEXT or BLOB, which `json.loads` decodes strictly:
        # UTF-8, -16 or -32, with a BOM or not, as before #1351; a row none of them decodes
        # gives no link, and a site that holds U+FFFD itself keeps its links (Codex rounds 1
        # to 3 on #1354); nor does one with a lone surrogate (`_text`, #1370)
        sites = {
            r["key"]: site
            for r in db.execute(
                "SELECT key, CAST(value AS BLOB) AS value FROM kv WHERE key LIKE 'site:%'"
            )
            if (site := _text(_loaded(r["value"]))) is not None
        }
        for session in sessions:
            site = sites.get("site:" + session["bot"])
            session["topic_url"] = (
                f"{site}/#narrow/channel/{session['stream_id']}/near/{session['card_message_id']}"
                if site
                else None
            )
        turns = [
            {k: _time(v) if k == "started_at" else _plain(v) for k, v in dict(r).items()}
            for r in db.execute(
                "SELECT session_id, native_turn_id, state, started_at, status_message_id "
                "FROM turns WHERE state='running'"
            )
        ]
        newest = db.execute(LAST_ACTIVITY_SQL).fetchone()[0]
        answer: dict[str, Any] = {"sessions": sessions, "running_turns": turns}
        if newest is None or (last := _time(newest)) is not None:
            answer["last_activity"] = None if newest is None else last
        return answer
    finally:
        db.close()


def tokens_last_hour(config: Config, now: float) -> dict[str, dict[str, int | None]] | None:
    """`zab status --json`'s `tokens_last_hour` (#1108): for each kind of backend, both always,
    the `turns` the token log has from the hour before `now` (`Store.count_turn`) and the sums of
    their counts, `input_tokens` holding the cache's reads and writes; a count that none of its
    turns reported is null. Numbers alone, under fixed names. None, and the field absent, with no
    store, one from a bridge before the log, or a log that doesn't read, which never fails the
    rest of the answer. A row edited by hand counts for what of it is a count."""
    path = Path(config.bridge.state_dir) / "zab.db"
    if not path.exists():
        return None
    found: dict[str, list[tuple]] = {kind: [] for kind in USAGE_BACKENDS}
    try:
        db = _open(path)
        try:
            for row in db.execute(
                f"SELECT backend, {', '.join(USAGE_COUNTS)} FROM turn_usage"  # noqa: S608
                " WHERE ended_at > ? AND ended_at <= ? ORDER BY id DESC LIMIT ?",
                (now - 3600, now + USAGE_SKEW_S, USAGE_ROWS),
            ):
                if row[0] in found:
                    found[row[0]].append(row[1:])
        finally:
            db.close()
    except sqlite3.Error:
        return None
    answer: dict[str, dict[str, int | None]] = {}
    for kind, rows in found.items():
        answer[kind] = {"turns": len(rows)}
        for i, name in enumerate(USAGE_COUNTS):
            counts = [n for row in rows if (n := token_count(row[i])) is not None]
            answer[kind][name] = sum(counts) if counts or not rows else None
    return answer


def settings(config: Config, environ: Mapping[str, str]) -> dict[str, str | None]:
    """The five settings (`SETTINGS`) a bridge started with `config` and `environ` runs with,
    each as `config` and `environ` give it: `multi-party` and `unmentioned` from `[bridge]`,
    `unmentioned` its default, which a participant's DM `!unmentioned` overrides on their VM
    (`read_settings`' `chosen`); `steer` and `claude-effort` from the Claude
    backends its bots use, each the value they share, else none (none without one, as for an
    effort none names: Codex round 1 on #1317); `raw-log` from `ZAB_CLAUDE_RAW_LOG` in
    `environ`, as the backend reads it (`raw_log_mode`)."""
    used = {bot.backend for bot in config.bots}
    claude = [c for name, c in config.backends.items() if name in used and c.kind == "claude"]

    def shared(values: set[str | None]) -> str | None:
        return values.pop() if len(values) == 1 else None

    return {
        "steer": shared({"on" if c.steer else "off" for c in claude}),
        "multi-party": "on" if config.bridge.multi_party else "off",
        "raw-log": raw_log_mode(environ) or "off",
        "unmentioned": config.bridge.unmentioned,
        # an empty effort is none, as `ClaudeConfig.from_mapping` reads it (Codex on #1317)
        "claude-effort": shared({c.defaults.get("effort") or None for c in claude}),
    }


def _loaded(value: Any) -> Any:
    """A `kv` value as zab wrote it, JSON; one that doesn't read, or nests deeper than the parser
    goes (`RecursionError`, Codex on #1317), is None, never the read's error. A BLOB, which only
    a hand edit puts there, is read as `json.loads` reads bytes: UTF-8, -16 or -32, by its BOM
    or its first bytes (Codex round 2 on #1354); bytes none of them decode are None."""
    try:
        return json.loads(value) if isinstance(value, (str, bytes)) else None
    except (ValueError, RecursionError):
        return None


def _text(value: Any) -> str | None:
    """A string read from a `kv` value (`_loaded`) when it encodes as UTF-8, else None (#1370).
    JSON's `\\ud800`, or its UTF-8 bytes in a BLOB or a `site:` row, which `json.loads` decodes
    with `surrogatepass`, gives a lone surrogate that no UTF-8 holds: plain `zab status` failed
    printing it, with a traceback, and `--json` printed it as an escape that a strict reader
    refuses (one of I-JSON's rules for strings, RFC 7493 §2.1, which excludes noncharacters
    too; those are kept). zab writes none: only a hand edit puts one there."""
    if not isinstance(value, str):
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


def _time(value: Any) -> float | None:
    """A recorded time, epoch seconds, when it is a finite number a float holds; else None, never
    the read's error (an integer of 309 digits overflows one: Codex on #1317)."""
    if type(value) not in (int, float):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def read_settings(config: Config) -> dict[str, Any]:
    """`zab status --json`'s `settings` (#1163):

    - `running`: the five the bridge recorded at its last start that became ready
      (`zab.commands.run`), the process's own while `zab.service` is active, else the last
      ready one's; None before one of this release. Its `unmentioned` is the default it
      started with (`bridge.unmentioned`), as the record of rollouts has it;
    - `ready_at`: when it recorded them, epoch seconds, else None;
    - `chosen`: what the participant chose on the VM, over the defaults: `unmentioned`, the
      rule their DM `!unmentioned all|last` set for every bot of the VM (the store's, which
      `zab.core.unmentioned.rule` puts before the default), which is what they get where it is
      set and `bridge.multi_party` is on (SPEC §13.1), else None. A rollout doesn't change it;
    - `file`: the five of the config as it is now, `raw-log` from its `service_env`, which
      `zab service install` puts in the units' environment.

    A None value, here or in a map, says nothing: no Claude backend, two that differ, no
    effort configured, no record."""
    recorded = rule = None
    path = Path(config.bridge.state_dir) / "zab.db"
    if path.exists():
        db = _open(path)
        try:
            # the rule as its bytes, which `Store.get` reads (#1370), so that `chosen` is the rule
            # the bridge applies, whatever a hand edit put there (Codex round 1 on #1394)
            rows = dict(
                db.execute(
                    "SELECT key, CASE key WHEN ? THEN CAST(value AS BLOB) ELSE value END"
                    " FROM kv WHERE key IN (?, ?)",
                    (unmentioned.RULE_KEY, SETTINGS_KEY, unmentioned.RULE_KEY),
                ).fetchall()
            )
        finally:
            db.close()
        recorded, rule = _loaded(rows.get(SETTINGS_KEY)), _loaded(rows.get(unmentioned.RULE_KEY))
    record = recorded if isinstance(recorded, dict) else {}
    values, at = record.get("values"), record.get("at")
    # the five alone, each a string or None, as zab records them: a value edited into the store,
    # `1e400` say, would print `Infinity`, which a strict reader refuses (Codex round 5 on #1317),
    # and a lone surrogate an escape that no UTF-8 holds (`_text`, #1370); `chosen` takes a rule
    # alone, `ready_at` a finite time, and `file` comes from the config
    running = {k: _text(values.get(k)) for k in SETTINGS} if isinstance(values, dict) else None
    return {
        "running": running,
        "ready_at": _time(at),
        "chosen": dict.fromkeys(CHOSEN, rule if rule in unmentioned.RULES else None),
        "file": settings(config, config.bridge.service_env),
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="zab status")
    parser.add_argument("--config")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        result = read_status(config)
        result["settings"] = read_settings(config)  # #1163
        if (tokens := tokens_last_hour(config, time.time())) is not None:  # #1108
            result["tokens_last_hour"] = tokens
        # strict JSON (SPEC §13.1): every field is bounded, and a value that slipped past would
        # say so here, as an error, rather than print what a strict reader refuses: `NaN` or
        # `Infinity` (#1351), or a lone surrogate, which the text's ASCII escapes hide and no
        # UTF-8 holds (`UnicodeEncodeError`, #1370)
        text = json.dumps(result, allow_nan=False) if args.json else ""
        if args.json:
            json.dumps(result, ensure_ascii=False).encode("utf-8")
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(json.dumps({"error": type(exc).__name__}))
        return 1
    if args.json:
        print(text)
    else:
        for row in result["sessions"]:
            print(f"{row['bot']} {row['state']}: {row['topic']} ({row['native_id']})")
            if row["topic_url"]:
                print("  " + row["topic_url"])
        print(f"{len(result['running_turns'])} running turns")
    return 0

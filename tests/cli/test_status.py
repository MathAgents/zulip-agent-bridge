import json
import os
import time
from types import SimpleNamespace

import pytest

from zab.commands import gate as gate_cmd
from zab.commands import status
from zab.commands.status import read_status
from zab.config import BackendConfig, BotConfig, BridgeConfig, Config, RenderConfig, load_config
from zab.core import unmentioned
from zab.core.admission import Gate
from zab.core.store import BotLock, Store

pytestmark = pytest.mark.integration

#: A workshop VM's config as push_config.py writes it, with the five settings off its defaults
#: (#1163); the zuliprcs', Codex's home and Claude's account filled in by the test
CONFIG = """
[bridge]
state_dir = "{state}"
multi_party = false
unmentioned = "last"
service_env = {{ VIRTUAL_ENV = "~/venv", ZAB_CLAUDE_RAW_LOG = "meta" }}

[[bots]]
name = "codex"
zuliprc = "{keys}/codex.zuliprc"
backend = "codex"

[[bots]]
name = "claude"
zuliprc = "{keys}/claude.zuliprc"
backend = "claude"

[backends.codex]
kind = "codex"
codex_home = "{codex}"
defaults = {{ effort = "high" }}

[backends.claude]
kind = "claude"
accounts = {{ main = "{claude}" }}
defaults = {{ effort = "xhigh" }}
steer = false
"""


def test_status_json_reports_the_five_settings_without_reading_a_credential(
    tmp_path, monkeypatch, capsys
):
    """#1163: `zab status --json`'s `settings`: `file`, the config's now (`raw-log` from its
    `service_env`); `running`, what `zab run` recorded once ready, and `ready_at`, when, null
    until one has; `chosen`, the participant's own `!unmentioned` over the default (the review
    of #1317, B1), null until they send one. The bots' keys, Codex's `auth.json` and Claude's
    `.credentials.json` are unreadable decoys: no credential is opened (the module's doc)."""
    keys, codex, claude = tmp_path / "keys", tmp_path / "codex", tmp_path / "claude"
    decoys = [keys / "codex.zuliprc", keys / "claude.zuliprc", codex / "auth.json",
              claude / ".credentials.json"]  # fmt: skip
    for decoy in decoys:
        decoy.parent.mkdir(exist_ok=True)
        decoy.write_text("[api]\nkey=secret\n")
        decoy.chmod(0)
    path = tmp_path / "config.toml"
    path.write_text(CONFIG.format(state=tmp_path / "state", keys=keys, codex=codex, claude=claude))
    monkeypatch.delenv("ZAB_CLAUDE_RAW_LOG", raising=False)  # the read's own: never the file's

    def read() -> dict:
        assert status.main(["--config", str(path), "--json"]) == 0
        return json.loads(capsys.readouterr().out)["settings"]

    file = {"steer": "off", "multi-party": "off", "raw-log": "meta", "unmentioned": "last",
            "claude-effort": "xhigh"}  # fmt: skip
    none = {"running": None, "ready_at": None, "chosen": {"unmentioned": None}, "file": file}
    assert read() == none  # no store yet: no bridge has started
    (tmp_path / "state").mkdir()
    store = Store(tmp_path / "state")
    try:
        assert read() == none  # a store, from a bridge before #1163
        running = {**file, "raw-log": "off"}  # the unit's environment before its install
        store.set(status.SETTINGS_KEY, {"at": 1800000000.5, "values": running})
        store.set("unmentioned", "all")  # the participant's DM `!unmentioned all`
        assert read() == {"running": running, "ready_at": 1800000000.5,
                          "chosen": {"unmentioned": "all"}, "file": file}  # fmt: skip
        assert tuple(read()["chosen"]) == status.CHOSEN
        store.set(status.SETTINGS_KEY, "not a record")
        store.set("unmentioned", "both")  # not a rule: `rule()` takes the default
        assert read() == none
        store.set(status.SETTINGS_KEY, {"at": float("inf"), "values": running})
        assert read()["ready_at"] is None
        with store.transaction():  # an integer no float holds (Codex on #1317): plain too
            value = '{"at": 1' + "0" * 309 + ', "values": {}}'
            store.db.execute("UPDATE kv SET value = ? WHERE key = ?", (value, status.SETTINGS_KEY))
        assert read()["ready_at"] is None
        assert (
            status.main(["--config", str(path)]) == 0 and "running turns" in capsys.readouterr().out
        )
        with store.transaction():  # not JSON at all (the review of #1317, N2)
            for key in (status.SETTINGS_KEY, "unmentioned"):
                store.db.execute("UPDATE kv SET value = '{not json' WHERE key = ?", (key,))
        assert read() == none
        # a value no strict JSON holds, edited into the store (Codex round 5 on #1317): the five
        # alone, strings or null, so the answer never prints Infinity or NaN
        edited = '{"at": 1e400, "values": {"steer": 1e400, "raw-log": NaN, "extra": "x", ' \
            '"multi-party": "off"}}'  # fmt: skip
        with store.transaction():
            store.db.execute("UPDATE kv SET value = ? WHERE key = ?", (edited, status.SETTINGS_KEY))
        assert status.main(["--config", str(path), "--json"]) == 0
        out = capsys.readouterr().out
        strict = json.loads(out, parse_constant=lambda c: pytest.fail(f"{c} in {out}"))
        assert strict["settings"]["running"] == dict.fromkeys(status.SETTINGS) | {
            "multi-party": "off"
        }
        assert strict["settings"]["ready_at"] is None
        deep = "[" * 100_000 + "]" * 100_000  # deeper than the parser goes (Codex on #1317)
        with store.transaction():
            for key in (status.SETTINGS_KEY, "unmentioned"):
                store.db.execute("UPDATE kv SET value = ? WHERE key = ?", (deep, key))
        assert read() == none
    finally:
        store.close()


def test_the_five_settings_are_the_admin_servers_keys():
    """#1163: the five keys are the admin server's (`kept.KEYS`); a config without a Claude
    backend has no `steer` nor `claude-effort`, and one that names no effort none; `raw-log`
    reads as the backend reads `ZAB_CLAUDE_RAW_LOG` (`raw_log_mode`)."""
    from zab.admin import kept

    assert status.SETTINGS == kept.KEYS
    codex = Config("c", BridgeConfig(), [BotConfig("c", "x", "codex")],
                   {"codex": BackendConfig(kind="codex")}, [], RenderConfig())  # fmt: skip
    assert status.settings(codex, {}) == {
        "steer": None, "multi-party": "on", "raw-log": "off", "unmentioned": "all",
        "claude-effort": None,
    }  # fmt: skip
    claude = Config("c", BridgeConfig(), [BotConfig("c", "x", "claude")],
                    {"claude": BackendConfig(kind="claude")}, [], RenderConfig())  # fmt: skip
    for value, said in (("", "off"), ("0", "off"), ("meta", "meta"), ("content", "content"),
                        ("yes", "meta")):  # fmt: skip
        got = status.settings(claude, {"ZAB_CLAUDE_RAW_LOG": value})
        assert (got["steer"], got["raw-log"], got["claude-effort"]) == ("on", said, None)
    # an empty effort is the agent's default, as the backend reads it (Codex on #1317)
    claude.backends["claude"].defaults = {"effort": ""}
    assert status.settings(claude, {})["claude-effort"] is None


def test_two_claude_backends_report_what_they_share():
    """Codex round 1 on #1317: with two Claude backends in use, `steer` and `claude-effort` are
    each the value both have, else null, whatever the bots' order; a backend no bot uses
    counts for nothing."""
    backends = {
        "a": BackendConfig(kind="claude", steer=True, defaults={"effort": "high"}),
        "b": BackendConfig(kind="claude", steer=True, defaults={"effort": "medium"}),
        "idle": BackendConfig(kind="claude", steer=False),
    }
    for names in (("a", "b"), ("b", "a")):
        bots = [BotConfig(n, "x", n) for n in names]
        got = status.settings(Config("c", BridgeConfig(), bots, backends, [], RenderConfig()), {})
        assert (got["steer"], got["claude-effort"]) == ("on", None)


def test_any_store_content_gives_strict_json_and_the_rest_of_the_answer(
    tmp_path, monkeypatch, capsys
):
    """#1351 (Codex round 6 on #1317, its review's N1): a value edited into the store by hand
    never fails `zab status` whole, nor makes `--json` anything but strict JSON. Bytes that
    aren't UTF-8 in the `settings`, `unmentioned` and `site:` rows and in a session's topic, a
    BLOB, and infinite or NaN numbers in `last_activity`'s sources, a turn's start and a
    session's IDs: each field it reaches reads null or with U+FFFD, and the sessions, the turns
    and the settings are still there."""
    path = tmp_path / "config.toml"
    keys = tmp_path / "keys"
    path.write_text(CONFIG.format(state=tmp_path / "state", keys=keys, codex=tmp_path / "codex",
                                  claude=tmp_path / "claude"))  # fmt: skip
    (tmp_path / "state").mkdir()
    store = Store(tmp_path / "state")
    try:
        store.set("site:claude", "https://zulip.example")
        store.set(status.SETTINGS_KEY, {"at": 1800000000.5, "values": {"steer": "off"}})
        store.set("unmentioned", "all")
        session = dict(backend="claude", stream_id=1,
                       workspace="/w", workspace_mode="shared", repo_root="/w", settings_json="{}",
                       state="running", created_at=0, updated_at=0)  # fmt: skip
        store.insert("sessions", id="s1", bot="claude", topic="fine", native_id="n1",
                     card_message_id=41, **session)  # fmt: skip
        store.insert("sessions", id="s2", bot="claude", topic="x", native_id="n2",
                     card_message_id=42, **session)  # fmt: skip
        for n, started in ((1, 5), (2, 6)):
            store.insert("turns", session_id=f"s{n}", native_turn_id=f"t{n}",
                         trigger_msg_ids="[]", state="running", started_at=started)  # fmt: skip
        with store.transaction():
            for key in (status.SETTINGS_KEY, "unmentioned", "site:claude"):
                store.db.execute("UPDATE kv SET value = CAST(X'22ff22' AS TEXT) WHERE key = ?",
                                 (key,))  # fmt: skip
            store.db.execute("UPDATE sessions SET topic = CAST(X'41ff42' AS TEXT) WHERE id='s2'")
            store.db.execute("UPDATE sessions SET native_id = X'00ff' WHERE id='s2'")  # a BLOB
            store.db.execute("UPDATE sessions SET stream_id = 1e400 WHERE id='s2'")
            store.db.execute("UPDATE turns SET started_at = 1e400 WHERE session_id='s1'")
            store.db.execute("UPDATE turns SET started_at = -1e400 WHERE session_id='s2'")
        assert status.main(["--config", str(path), "--json"]) == 0
        out = capsys.readouterr().out
        got = json.loads(out, parse_constant=lambda c: pytest.fail(f"{c} in {out}"))
        sessions = {s["id"]: s for s in got["sessions"]}
        assert sessions["s1"]["topic"] == "fine" and sessions["s2"]["topic"] == "A�B"
        assert sessions["s2"]["native_id"] == "\x00�" and sessions["s2"]["stream_id"] is None
        assert {s["topic_url"] for s in sessions.values()} == {None}  # the site doesn't read
        assert [t["started_at"] for t in got["running_turns"]] == [None, None]
        assert "last_activity" not in got  # the newest start is infinite: unknown, not none
        assert got["settings"]["running"] is None and got["settings"]["ready_at"] is None
        assert got["settings"]["chosen"] == {"unmentioned": None}
        assert status.main(["--config", str(path)]) == 0  # the plain form reads too
        assert "2 running turns" in capsys.readouterr().out
    finally:
        store.close()


def test_a_time_no_number_reads_is_unknown_activity_and_a_blob_site_links(tmp_path):
    """Codex round 1 on #1354: SQLite sorts TEXT above every number, so a `handled_at` edited to
    `'bad'` is the newest activity, hiding a message taken in a minute ago. `last_activity` is
    then absent, unknown, and so is `zab gate close`'s `activity`, which a rollout reads as
    unknown, leaving the VM running (`idle_stop.in_use`); null would say no activity ever. A
    `site:` row kept as a BLOB still links its topics in each encoding `json.loads` read before
    #1351 (round 2: UTF-8 with or without a BOM, UTF-16, UTF-32), and none in bytes none reads;
    a site that holds U+FFFD itself keeps its links (round 3)."""
    config = SimpleNamespace(bridge=SimpleNamespace(state_dir=str(tmp_path)))
    store = Store(tmp_path)
    try:
        store.set("site:bot", "https://zulip.example")
        store.insert("sessions", id="s", bot="bot", backend="codex", native_id="n",
                     card_message_id=42, stream_id=1, topic="topic", workspace="/w",
                     workspace_mode="shared", repo_root="/w", settings_json="{}",
                     state="running", created_at=0, updated_at=0)  # fmt: skip
        recent = time.time() - 60
        for message_id, at in ((1, recent), (2, 0)):
            store.insert("inbound", message_id=message_id, bot="bot", session_id="s",
                         disposition="session", handled_at=at)  # fmt: skip
        with store.transaction():
            store.db.execute("UPDATE inbound SET handled_at = 'bad' WHERE message_id = 2")
            store.db.execute("UPDATE kv SET value = CAST(value AS BLOB) WHERE key = 'site:bot'")
        result = read_status(config)
        assert "last_activity" not in result
        assert result["sessions"][0]["topic_url"] == (
            "https://zulip.example/#narrow/channel/1/near/42"
        )
        gate = Gate(tmp_path)
        mark = gate.mark()
        try:
            answer = gate_cmd.close(config)
        finally:
            os.close(mark)
            gate.open()
        assert answer["gate"] == "closed" and "activity" not in answer
        with store.transaction():
            store.db.execute("UPDATE inbound SET handled_at = 7 WHERE message_id = 2")
        assert read_status(config)["last_activity"] == recent  # the message a minute ago
        site = json.dumps("https://zulip.example")
        blobs = [site.encode(c) for c in ("utf-8-sig", "utf-16", "utf-32", "utf-16-le")]
        for blob, linked in [*((b, True) for b in blobs), (b'"\xff"', False)]:
            with store.transaction():
                store.db.execute("UPDATE kv SET value = ? WHERE key = 'site:bot'", (blob,))
            url = read_status(config)["sessions"][0]["topic_url"]
            assert (url == "https://zulip.example/#narrow/channel/1/near/42") is linked, blob
        # a site that holds U+FFFD itself, escaped or as its UTF-8, TEXT or BLOB, keeps its
        # links: only bytes that don't decode lose them (Codex round 3 on #1354)
        held = "https://zulip.example/t\ufffd"
        for stored in (json.dumps(held), json.dumps(held, ensure_ascii=False),
                       json.dumps(held, ensure_ascii=False).encode()):  # fmt: skip
            with store.transaction():
                store.db.execute("UPDATE kv SET value = ? WHERE key = 'site:bot'", (stored,))
            url = read_status(config)["sessions"][0]["topic_url"]
            assert url == held + "/#narrow/channel/1/near/42", stored
    finally:
        store.close()


def strict(out: str):
    """`--json`'s answer, refusing `NaN` and `Infinity`."""
    return json.loads(out, parse_constant=lambda c: pytest.fail(f"{c} in {out}"))


def strings(value):
    """Every string in a loaded JSON value, its keys included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def test_a_lone_surrogate_in_a_kv_string_reads_null_in_either_form(tmp_path, monkeypatch, capsys):
    """#1370 (the review of #1354, N1; Codex round 4 there): a `kv` JSON string holding a lone
    surrogate, escaped (`"\\ud800"`), or as its UTF-8 bytes in a BLOB or in TEXT, is kept only
    when it encodes as UTF-8: a `site:` row then gives no topic link, and a `settings.running`
    value reads null, or with U+FFFD from TEXT, which every column but a site's reads so
    (#1351). Plain `zab status` failed printing such a site, with a traceback, and `--json`
    printed both as escapes, which a strict reader refuses: now every string of the answer
    re-encodes as UTF-8 (SPEC §13.1). A `handled_at` that no number reads, beside a message
    taken in a minute ago, still leaves `last_activity` absent, unknown, which holds the VM. A
    string that slipped past would fail `--json` as an error, never print."""
    path = tmp_path / "config.toml"
    path.write_text(CONFIG.format(state=tmp_path / "state", keys=tmp_path / "keys",
                                  codex=tmp_path / "codex",
                                  claude=tmp_path / "claude"))  # fmt: skip
    (tmp_path / "state").mkdir()
    store = Store(tmp_path / "state")
    try:
        store.insert("sessions", id="s", bot="claude", backend="claude", native_id="n",
                     card_message_id=42, stream_id=1, topic="topic", workspace="/w",
                     workspace_mode="shared", repo_root="/w", settings_json="{}",
                     state="running", created_at=0, updated_at=0)  # fmt: skip
        for message_id, at in ((1, time.time() - 60), (2, 0)):
            store.insert("inbound", message_id=message_id, bot="claude", session_id="s",
                         disposition="session", handled_at=at)  # fmt: skip
        with store.transaction():
            store.db.execute("UPDATE inbound SET handled_at = 'bad' WHERE message_id = 2")

        def forms(value):
            """`value` as the store keeps it in each form, (value, as TEXT): escaped, as JSON's
            ASCII; its UTF-8 bytes in a BLOB; the same in TEXT (`CAST(X'22EDA08022' AS TEXT)`
            for a site)."""
            raw = json.dumps(value, ensure_ascii=False).encode("utf-8", "surrogatepass")
            return [(json.dumps(value), False), (raw, False), (raw, True)]

        site = forms("https://zulip.example/\ud800")
        settings = forms({"at": 1800000000.5, "values": {"steer": "\ud800", "multi-party": "off"}})
        for site_form, settings_form, steer in zip(
            site, settings, [None, None, "�" * 3], strict=True
        ):
            with store.transaction():
                for key, (value, text) in (("site:claude", site_form), ("settings", settings_form)):
                    store.db.execute(
                        "INSERT OR REPLACE INTO kv VALUES (?, CAST(? AS TEXT))"
                        if text
                        else "INSERT OR REPLACE INTO kv VALUES (?, ?)",
                        (key, value),
                    )
            assert status.main(["--config", str(path), "--json"]) == 0
            got = strict(capsys.readouterr().out)
            for text in strings(got):
                text.encode("utf-8")  # each string re-encodes: no lone surrogate (SPEC §13.1)
            assert got["sessions"][0]["topic_url"] is None, site_form
            running = got["settings"]["running"]
            assert (running["steer"], running["multi-party"]) == (steer, "off"), settings_form
            assert "last_activity" not in got  # 'bad' is the newest: unknown, not idle
            assert status.main(["--config", str(path)]) == 0  # no traceback printing the site
            assert capsys.readouterr().out.splitlines()[-1] == "0 running turns"
        # one such string slipping past the read: `--json` fails as an error, printing none
        monkeypatch.setattr(status, "_text", lambda value: value)
        assert status.main(["--config", str(path), "--json"]) == 1
        assert json.loads(capsys.readouterr().out) == {"error": "UnicodeEncodeError"}
    finally:
        store.close()


def test_chosen_is_the_rule_the_bridge_applies(tmp_path):
    """Codex round 1 on #1394: `chosen` reads the rule's row as `Store.get` does, as its bytes
    (#1370), so that it names the rule the bridge applies (`unmentioned.rule`) whatever a hand
    edit put there, and null where the default applies. A UTF-8 BOM in TEXT, which `Store.get`
    reads since #1370 and `chosen` read as null, applies."""
    path = tmp_path / "config.toml"
    path.write_text(CONFIG.format(state=tmp_path / "state", keys=tmp_path / "keys",
                                  codex=tmp_path / "codex",
                                  claude=tmp_path / "claude"))  # fmt: skip
    (tmp_path / "state").mkdir()
    config = load_config(str(path))
    store = Store(tmp_path / "state")
    try:
        got = []
        for stored, text in [
            (b'\xef\xbb\xbf"last"', True),  # a BOM in TEXT
            ('"all"'.encode("utf-16"), False),  # a BLOB in UTF-16, as `json.loads` reads bytes
            (b'"\xff"', True),  # TEXT that isn't UTF-8
            (b'"l\xed\xa0\x80"', True),  # a surrogate's UTF-8
            ('"both"', False),
            ("null", False),
            ("not json", False),
        ]:
            with store.transaction():
                store.db.execute(
                    "INSERT OR REPLACE INTO kv VALUES ('unmentioned', CAST(? AS TEXT))"
                    if text
                    else "INSERT OR REPLACE INTO kv VALUES ('unmentioned', ?)",
                    (stored,),
                )
            stored_rule = unmentioned.rule(store, "all") == unmentioned.rule(store, "last")
            applied = unmentioned.rule(store, "all") if stored_rule else None
            assert status.read_settings(config)["chosen"] == {"unmentioned": applied}, stored
            got.append(applied)
        assert got == ["last", "all", None, None, None, None, None]
    finally:
        store.close()


def test_read_status_while_bridge_lock_is_held(tmp_path):
    config = SimpleNamespace(bridge=SimpleNamespace(state_dir=str(tmp_path)))
    assert read_status(config) == {"sessions": [], "running_turns": [], "last_activity": None}
    assert not (tmp_path / "zab.db").exists()
    store = Store(tmp_path)
    lock = BotLock(tmp_path, "bot")
    try:
        store.set("site:bot", "https://zulip.example")
        store.insert(
            "sessions",
            id="s",
            bot="bot",
            backend="codex",
            native_id="n",
            card_message_id=42,
            stream_id=1,
            topic="topic",
            workspace="/work",
            workspace_mode="shared",
            repo_root="/work",
            settings_json="{}",
            state="running",
            created_at=0,
            updated_at=0,
        )
        store.insert(
            "turns",
            session_id="s",
            native_turn_id="t",
            trigger_msg_ids="[]",
            state="running",
            started_at=5,
        )
        result = read_status(config)
        assert (
            result["sessions"][0]["topic_url"] == "https://zulip.example/#narrow/channel/1/near/42"
        )
        assert result["running_turns"][0]["native_turn_id"] == "t"
        assert result["last_activity"] == 5  # the turn's start (ADMIN.md §9 V7)
    finally:
        lock.close()
        store.close()

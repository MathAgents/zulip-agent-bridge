"""Codex's error codes and the contract's kinds (#1521; SPEC §7.9, §8.5).

`codex_events.ERROR_KINDS` names every `CodexErrorInfo` code of the pinned schema, so that a code
a new Codex adds is mapped on purpose rather than falling into `other` unseen: 0.177.3 added
three spend limits and `bioPolicy`, which reached participants as `other` under 0.2.26. The codes
are read from the committed schemas (`docs/protocol/codex-<version>`, SPEC §15.2) of the pin,
`zab.pins.CODEX_VERSION`, and of any newer version (`CHECKED`); an older version's schema is not
read, so it can be deleted, and keeps no dropped code alive (#1565). SPEC §8.5's table is held to
`ERROR_KINDS` too. No recorded fixture has a whole failed turn, so the turns below are
`FakeAppServer.fail`'s, checked against the schemas; `CUT` is one turn's error, as recorded.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import re
from pathlib import Path

import pytest

from backends.codex_schemas import CHECKED, PROTOCOL, SCHEMAS, checked, validator, version
from zab.backends.codex import CodexBackend
from zab.backends.codex_events import ERROR_KINDS, error_info
from zab.config import BackendConfig
from zab.core import types as t
from zab.testing.fake_codex import FakeAppServer

pytestmark = pytest.mark.contract

SPEC = Path(__file__).resolve().parents[2] / "docs/SPEC.md"
HEADING = "### 8.5 Event mapping"
HEADER = "| Codex value | `ErrorKind` |"
#: The error of a turn of Codex 0.177.3 whose answer a local stub cut before its end, at the first
#: request and at each of the five retries (the verification log, 2026-12-24, #1565's row)
CUT = SPEC.parents[1] / "tests/fixtures/codex/0.177.3/cut-stream-error.json"

#: The codes 0.177.3 added to 0.169.1's (#1521) and the kind each is to have
ADDED = {
    "apiKeySpendLimitExceeded": t.ErrorKind.USAGE_LIMIT,
    "projectSpendLimitExceeded": t.ErrorKind.USAGE_LIMIT,
    "organizationSpendLimitExceeded": t.ErrorKind.USAGE_LIMIT,
    "bioPolicy": t.ErrorKind.OTHER,
}


def codes(schemas) -> set[str]:
    """The codes `CodexErrorInfo` names in `schemas`: its string values and the one key of each
    object variant; not its open variant (any string or object), which names none. A variant of
    any other shape (a `const`, say) fails, so that a code in it is never passed over unseen."""
    assert any(schemas.rglob("ErrorNotification.json")), (
        f"no ErrorNotification.json under {schemas}: commit that version's schema (SPEC §8.3)"
    )
    definition = validator("ErrorNotification", schemas).schema["definitions"]["CodexErrorInfo"]
    named = set()
    for variant in definition.get("anyOf") or definition["oneOf"]:
        if "enum" in variant:
            named.update(variant["enum"])
        elif variant.get("type") == "object" and variant.get("required"):
            (key,) = variant["required"]
            named.add(key)
        else:
            assert variant == {"type": ["string", "object"]}, f"a variant not read here: {variant}"
    return named


@pytest.mark.parametrize("schemas", CHECKED, ids=lambda p: p.name)
def test_every_code_of_the_schema_has_a_kind_decided(schemas):
    """The pin's schema, and any newer one committed ahead of its pin move: a code missing from
    `ERROR_KINDS` is to be decided there, with its reason (#1521, criterion 3)."""
    assert sorted(codes(schemas) - set(ERROR_KINDS)) == []


def test_no_kind_is_decided_for_a_code_the_pin_dropped():
    """An entry is for a code of the pinned schema, or of a newer one committed ahead of its pin
    move; one that only an older schema has is dead, and goes with the pin move."""
    named = codes(SCHEMAS).union(*map(codes, CHECKED))
    dead = sorted(set(ERROR_KINDS) - named)
    assert not dead, f"ERROR_KINDS has codes that neither {SCHEMAS.name} nor a newer has: {dead}"


def test_only_a_directory_named_for_a_version_is_a_schema(tmp_path):
    """#1565, item 8: a `codex-notes` beside the schemas stopped the collection of every module
    that reads them. It is left out, and so is an older version; the pin comes first."""
    pin = version(SCHEMAS)
    newer = "codex-" + ".".join(map(str, (*pin[:-1], pin[-1] + 1)))
    for name in ("codex-notes", "codex-", "codex-0.1.0", newer, SCHEMAS.name):
        (tmp_path / name).mkdir()
    assert [p.name for p in checked(tmp_path)] == [SCHEMAS.name, newer]


def test_no_schema_is_committed_under_a_name_not_read():
    """So a schema in a directory named otherwise (`codex-0.180.0-rc1`) is not passed over."""
    held = {p for p in PROTOCOL.iterdir() if any(p.rglob("ErrorNotification.json"))}
    assert sorted(p.name for p in held if version(p) is None) == []


def spec_kinds() -> dict[str, str]:
    """SPEC §8.5's table: each code's kind, by its `ErrorKind` name. The table is the one under
    `HEADING` whose header is `HEADER`; a code is a backticked name in a row's first column, its
    kind the one in the second. The one row that names `httpStatusCode` is the rule for a 401,
    whatever the code, and lists none: its kind is held to what `error_info` gives a variant that
    no schema names, at the status the row states (#1565)."""
    _, found, section = SPEC.read_text().partition(f"\n{HEADING}\n")
    assert found, f"SPEC has no heading {HEADING!r}"
    _, found, table = section.partition("\n### ")[0].partition(f"\n{HEADER}\n|---|---|\n")
    assert found, f"SPEC §8.5 has no table with the header {HEADER!r}"
    kinds: dict[str, str] = {}
    rules = 0
    for row in itertools.takewhile(lambda line: line.startswith("|"), table.splitlines()):
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        assert len(cells) == 2, f"a row of SPEC §8.5's table not read here: {row}"
        if "`httpStatusCode`" in cells[0]:
            rules += 1
            (status,) = re.findall(r"`httpStatusCode` is (\d+)", cells[0])
            error = {"message": "m", "codexErrorInfo": {"new": {"httpStatusCode": int(status)}}}
            ruled = error_info(error).kind.name
            assert cells[1] == f"`{ruled}`", f"SPEC §8.5 has {cells[1]} at a {status}, not {ruled}"
            continue
        for code in re.findall(r"`(\w+)`", cells[0]):
            assert code not in kinds, f"SPEC §8.5's table has {code} twice"
            kinds[code] = cells[1].strip("`")
    assert rules == 1, f"SPEC §8.5's table has {rules} rows for an httpStatusCode, not one"
    return kinds


def test_the_specs_table_is_error_kinds():
    spec, kinds = spec_kinds(), {code: kind.name for code, kind in ERROR_KINDS.items()}
    differ = [
        f"{code}: SPEC {spec.get(code, 'has no row')}, ERROR_KINDS {kinds.get(code, 'no entry')}"
        for code in sorted(spec.keys() | kinds.keys())
        if spec.get(code) != kinds.get(code)
    ]
    assert not differ, "SPEC §8.5's table and codex_events.ERROR_KINDS differ: " + "; ".join(differ)


def test_an_answer_whose_stream_stays_cut_is_a_network_error():
    """By its message's first words, where the code is `other` or none (#1565): what the
    participant then reads is `tests/core/test_failed_turn_advice.py`'s."""
    error = json.loads(CUT.read_text())
    assert error["codexErrorInfo"] == "other"
    network = t.ErrorInfo(kind=t.ErrorKind.NETWORK, message=error["message"])
    assert error_info(error) == network
    assert error_info(error | {"codexErrorInfo": None}) == network
    assert error_info({"message": error["message"]}) == network


def test_a_cut_streams_words_change_no_other_code_and_no_other_text_does():
    """The rule is for `other` and those first words alone: each other code keeps its kind with
    them, one that no schema has and a 401 included, and `other` keeps its own without them. So
    does a content filter's stop, whose message begins with them too: Codex's source at
    `rust-v0.177.3` words it so (`CodexErrorDetails::ContentFilter`); none is recorded."""
    text = json.loads(CUT.read_text())["message"]
    for code, kind in ERROR_KINDS.items():
        if code != "other":
            for info in (code, {code: {"httpStatusCode": None}}):
                assert error_info({"message": text, "codexErrorInfo": info}).kind is kind, info
    assert error_info({"message": text, "codexErrorInfo": "new"}).kind is t.ErrorKind.OTHER
    for code in ("httpConnectionFailed", "other"):
        refused = {"message": text, "codexErrorInfo": {code: {"httpStatusCode": 401}}}
        assert error_info(refused).kind is t.ErrorKind.AUTH
    for other in ("Codex turn failed", f"The {text}", text.removeprefix("stream "), "", None):
        assert error_info({"message": other, "codexErrorInfo": "other"}).kind is t.ErrorKind.OTHER
    filtered = "Incomplete response returned, reason: content_filter"
    filtered = f"stream disconnected before completion: {filtered}"
    for code in ("other", None):
        error = error_info({"message": filtered, "codexErrorInfo": code})
        assert error == t.ErrorInfo(kind=t.ErrorKind.OTHER, message=filtered)


async def test_each_added_code_fails_the_turn_with_its_kind(tmp_path):
    """One session, a turn failed with each code that 0.177.3 added, after an agent message: the
    completion keeps that text, and its error has the code's kind and Codex's message (its
    note's words, SPEC §7.9). What the fake sends validates against the committed schemas, whose
    open variant takes any string: so the codes are first looked up in the pin's."""
    gone = sorted(set(ADDED) - codes(SCHEMAS))
    assert not gone, f"ADDED has codes that {SCHEMAS.name} lacks: {gone}"
    fake = FakeAppServer(str(tmp_path))
    fake.hold = True
    path = str(tmp_path / "s.sock")
    done = {}
    async with fake.serve(path):
        backend = CodexBackend(
            "c", BackendConfig(kind="codex", codex_home=str(tmp_path), socket=path)
        )
        await backend.start()
        try:
            await asyncio.wait_for(backend.ready.wait(), 5)
            spec = t.SessionSpec(
                cwd=str(tmp_path), name="n", settings=t.SessionSettings(approval="never")
            )
            sid = (await backend.create_session(spec)).native_id
            for n, code in enumerate(ADDED):
                await backend.start_turn(sid, t.UserInput(text="go", client_id=f"c{n}"))
                error = {"message": f"Codex says {code}.", "codexErrorInfo": code}
                await fake.fail(sid, error, f"Started {n}.")
                async with asyncio.timeout(5):
                    while not isinstance(event := await backend.queue.get(), t.TurnCompleted):
                        pass
                done[code] = event
        finally:
            await backend.close()
    for n, (code, kind) in enumerate(ADDED.items()):
        event = done[code]
        assert event.status is t.TurnStatus.FAILED and event.final_text == f"Started {n}."
        assert event.error == t.ErrorInfo(kind=kind, message=f"Codex says {code}.")
    sent = [m for d, m in fake.wire if d == "receive" and m.get("method") == "error"]
    assert [m["params"]["error"]["codexErrorInfo"] for m in sent] == list(ADDED)
    for schemas, message in itertools.product(CHECKED, sent):
        validator("ServerNotification", schemas).validate(message)

"""The recording run on the test VM (`tests/record_claude_on_vm.py`, #1291) against the fake CLI,
and the guard over every committed Claude fixture: no address, site or e-mail address in one."""

from __future__ import annotations

import json
import os
import pathlib
import sys
from types import SimpleNamespace

import pytest

import record_claude_on_vm as rv
from claude_recordings import ROOT, recording
from e2e.test_scenarios_subagents import transcript
from zab import pins

FAKE = pathlib.Path(__file__).resolve().parents[2] / "src" / "zab" / "testing" / "fake_claude.py"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform == "win32", reason="fake binary needs a shebang"),
]


@pytest.fixture
def vm(tmp_path, monkeypatch):
    """The program's arguments, as `agent`, with the fake CLI at the pin."""
    monkeypatch.setattr(rv.pwd, "getpwuid", lambda _: SimpleNamespace(pw_name="agent"))
    monkeypatch.setenv("ZAB_RECORD_ALLOW_MAIN", "")
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_VERSION", pins.CLAUDE_VERSION)
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(recording("simple")))
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_NO_TRANSCRIPT", "1")
    (tmp_path / "names").write_text("Claude · alice=Claude bot\nalice-sandbox=channel\n")
    claude = tmp_path / "claude"  # the fake CLI, which has no `--help`
    claude.write_text(f'#!/bin/sh\n[ "$1" = --help ] && echo Usage && exit\nexec "{FAKE}" "$@"\n')
    claude.chmod(0o755)
    argv = ["--out", str(tmp_path / "out"), "--names", str(tmp_path / "names")]
    return [*argv, "--binary", str(claude), "--config-dir", str(tmp_path / "account")]


def answering(path: pathlib.Path, text: str) -> str:
    """The `simple` recording with `text` as its answer."""
    records = [json.loads(line) for line in recording("simple").read_text().splitlines()]
    for r in records:
        if r["kind"] == "stdout" and r["data"].get("type") == "result":
            r["data"]["result"] = text
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return str(path)


def test_a_recording_leaves_the_scrubbed_files_alone(vm, tmp_path, monkeypatch, capsys):
    """The names given are replaced, the raw recording is gone, and `help.txt` is there."""
    said = answering(tmp_path / "said.jsonl", "Claude · alice in alice-sandbox")
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", said)
    assert rv.main([*vm, "--scenario", "simple"]) == 0
    out = tmp_path / "out" / pins.CLAUDE_VERSION
    assert sorted(p.name for p in out.iterdir()) == ["help.txt", "simple.jsonl"]
    text = (out / "simple.jsonl").read_text()
    assert "Claude bot in channel" in text and "alice" not in text
    assert "WRONG" not in capsys.readouterr().out


def test_an_address_left_in_a_recording_is_named_by_its_line_never_shown(
    vm, tmp_path, monkeypatch, capsys
):
    said = answering(tmp_path / "said.jsonl", "at 10.1.2.3, and ALICE-sandbox")
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", said)
    assert rv.main([*vm, "--scenario", "simple"]) == 1
    said = capsys.readouterr()
    out = said.out + said.err  # the recorder's own lines too, which quote the result
    assert "[simple] exit 0; results=1" in out
    assert ": an IPv4 address" in out and ": a replaced name" in out
    assert "10.1.2.3" not in out and "ALICE" not in out


def test_a_recording_with_a_name_in_a_key_is_refused_and_deleted(vm, tmp_path, monkeypatch, capsys):
    """The recorder doesn't know the names, so the second scrub is the one that refuses it."""
    records = [json.loads(line) for line in recording("simple").read_text().splitlines()]
    records[1]["data"]["seen"] = {"alice-sandbox": 1}
    (tmp_path / "said.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_FIXTURE", str(tmp_path / "said.jsonl"))
    assert rv.main([*vm, "--scenario", "simple"]) == 1
    said = capsys.readouterr()
    assert "simple.jsonl: refused by the scrubber: record 2: " in said.err
    assert "WRONG: simple: refused by the scrubber (above), and deleted" in said.out
    assert "alice" not in said.out + said.err
    assert [p.name for p in (tmp_path / "out").rglob("*") if p.is_file()] == ["help.txt"]


def test_a_cli_that_changes_during_the_run_leaves_no_raw_recording(
    vm, tmp_path, monkeypatch, capsys
):
    """Codex on #1696: the recorder asks for the version again at each scenario."""
    versions = iter([pins.CLAUDE_VERSION, "2.1.356"])
    monkeypatch.setattr(rv.record_claude, "claude_version", lambda _: next(versions))
    assert rv.main([*vm, "--scenario", "simple"]) == 1
    assert "recorded on Claude Code 2.1.356: it changed during the run" in capsys.readouterr().out
    assert not list((tmp_path / "out").rglob("raw"))


def test_a_raw_recording_that_cannot_be_deleted_ends_the_run(vm, monkeypatch):
    """Codex on #1696: a failure is never passed over; and the caller's umask is put back."""

    def fails(path):
        raise PermissionError(path)

    monkeypatch.setattr(rv.shutil, "rmtree", fails)
    before = os.umask(0o022)
    try:
        with pytest.raises(PermissionError):
            rv.main([*vm, "--scenario", "simple"])
        assert os.umask(0o022) == 0o022
    finally:
        os.umask(before)


def test_it_refuses_another_user_and_another_version(vm, tmp_path, monkeypatch, capsys):
    """Never a developer's own account, and never a CLI that no VM runs."""
    monkeypatch.setenv("ZAB_FAKE_CLAUDE_VERSION", "2.1.356")
    with pytest.raises(SystemExit):
        rv.main(vm)
    assert "Claude Code 2.1.356 is not the installed zab's pin" in capsys.readouterr().err
    monkeypatch.setattr(rv.pwd, "getpwuid", lambda _: SimpleNamespace(pw_name="alice"))
    with pytest.raises(SystemExit):
        rv.main(vm)
    assert "never as alice" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


NOTE = "<task-notification>\n<tool-use-id>toolu_1</tool-use-id>\n</task-notification>"
AGENT = {"type": "tool_use", "id": "toolu_1", "name": "Agent",
         "input": {"run_in_background": True, "prompt": "secret-1"}}  # fmt: skip
SESSION = [
    ("user", "go S17A-x in alice-sandbox"),
    ("assistant", [{"type": "thinking", "thinking": "secret-2", "signature": "s"}, AGENT]),
    ("user", [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "secret-3"}]),
    ("assistant", [{"type": "text", "text": "Started it."}]),
    ("user", NOTE),
]


def session(tmp_path) -> str:
    """A session's transcript under the account's projects; its text."""
    common = {"version": pins.CLAUDE_VERSION, "cwd": "/home/agent/work/p", "gitBranch": "secret-4"}
    records = [
        {**common, "type": kind, "timestamp": f"2026-12-23T10:00:0{i}Z", "isSidechain": False,
         "message": {"id": f"m{i}", "role": kind, "content": content, "usage": {"n": "secret-5"}}}
        for i, (kind, content) in enumerate(SESSION)
    ]  # fmt: skip
    side = {**records[3], "isSidechain": True, "message": {"content": "secret-6"}}
    queued = {"type": "queued_command", "prompt": NOTE, "source_uuid": "secret-7"}
    stamp = {"timestamp": "2026-12-23T10:00:07Z"}
    records += [
        side,
        {**common, "type": "attachment", **stamp, "attachment": queued},
        {
            **common,
            "type": "attachment",
            **stamp,
            "attachment": {"type": "x", "content": "secret-8"},
        },
        {"type": "queue-operation", **stamp, "content": "secret-9"},
    ]
    path = tmp_path / "account" / "projects" / "p" / "s.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return path.read_text()


def test_a_raw_line_separator_cuts_no_record_of_a_transcript(vm, tmp_path):
    """The review of #1696, N2: `splitlines` ends a line at U+2028 too."""
    whole = session(tmp_path)
    path = tmp_path / "account/projects/p/s.jsonl"
    path.write_text(whole.replace("Started it.", "Started\u2028it."))
    assert rv.main([*vm, "--transcript", "S17A-x"]) == 0
    (kept,) = (tmp_path / "out").rglob("*.jsonl")
    assert "Started\u2028it." in kept.read_text()
    assert kept.read_text().count("\n") == whole.count("\n")
    assert "Started\u2028it." in [e.text for e in transcript(kept.read_text())]


def test_a_transcript_keeps_what_the_suite_reads_and_nothing_else(vm, tmp_path):
    """#1389's item 7: `transcript()` reads the same entries from the trimmed transcript as from
    the session's own file, but for the names replaced, and the rest is not in it."""
    whole = session(tmp_path)
    assert rv.main([*vm, "--transcript", "S17A-x"]) == 0
    (kept,) = (tmp_path / "out").rglob("*.jsonl")
    text = kept.read_text()
    assert transcript(text) == transcript(whole.replace("alice-sandbox", "channel"))
    assert len(text.splitlines()) == len(whole.splitlines()) and "secret" not in text
    assert (tmp_path / "account/projects/p/s.jsonl").read_text() == whole  # never the session's


@pytest.mark.parametrize(
    ("old", "new", "refusal"),
    [(pins.CLAUDE_VERSION, "2.1.356", "not the pin"), ("<task-", "<other-", "no task notification"),
     ("S17A-x", "S17B-x", "no session's transcript holds S17A-x"),
     ('"text": "Started it."', '"text": {"alice-sandbox": 1}', "by the scrubber: record 4: ")],
)  # fmt: skip
def test_a_transcript_that_is_not_the_one_wanted_is_refused(vm, tmp_path, old, new, refusal):
    text = session(tmp_path).replace(old, new)
    (tmp_path / "account/projects/p/s.jsonl").write_text(text)
    with pytest.raises(SystemExit, match=refusal):
        rv.main([*vm, "--transcript", "S17A-x"])
    assert not list((tmp_path / "out").rglob("*"))


def test_names_that_replace_nothing_are_refused(vm, tmp_path):
    for names in ("", "alice\n", "=x\n"):
        (tmp_path / "names").write_text(names)
        with pytest.raises(SystemExit):
            rv.main([*vm, "--scenario", "simple"])
    assert not (tmp_path / "out").exists()


V4, V6, AWS = "an IPv4 address", "an IPv6 or hardware address", "an AWS host name"
RESOURCE, ACCOUNT, SITE = "an AWS resource's id", "an account's id", "a Zulip site"
MCP = "an MCP tool's name"
EMAIL, KEY, RUN = "an e-mail address", "a key or a token", "a long run of letters and digits"


@pytest.mark.parametrize(
    ("kind", "text"),
    [(V4, "at 10.1.2.3."), (V4, "10.1.2.3:22"), (V4, "\x1b[0m10.1.2.3"), (V4, "v10.1.2.3_eth0"),
     (V6, "2600:1f18:abcd::1"), (V6, "2600::1"), (V6, "fd12:3456:789a::1"),
     (V6, "[fe80::1234:5678:abcd:ef01]:22"), (V6, "2600:1f18:abcd::1: Connection refused"),
     (V6, "ip:2600:1f18:abcd::1"), (V6, "2600:1F18:abcd:12:1:2:3:4"), (V6, "00:00:5e:00:53:01"),
     (AWS, "ip-10-1-2-3"), (AWS, "_ip-10-1-2-3"), (AWS, "x.elb.amazonaws.com"),
     (AWS, "x.us-east-2.compute.internal"),
     (RESOURCE, "i-0123456789abcdef0"), (RESOURCE, "vol-0123456789abcdef0"),
     (ACCOUNT, "arn:aws:iam::" + "9876" * 3 + ":role/x"), (ACCOUNT, "organization_id: 1a2b-3c"),
     (ACCOUNT, "'accountUuid': '1a2b3c4d-1111'"), (ACCOUNT, "org_01Abc"),
     (SITE, "https://example.zulipchat.com/"), (SITE, "example%2Ezulipchat%2Ecom"),
     (EMAIL, "alice@example.org"), (EMAIL, "alice%40example.org"),
     (MCP, "mcp__alice__search"), (MCP, "PreToolUse:mcp__a__b"), (MCP, "mcp__computer-user__x"),
     (KEY, "sk-" + "ant-x"), (KEY, "Bearer " + "x"), (KEY, "gh" + "p_x"), (KEY, "ASIA" + "X"),
     (KEY, "-----BEGIN PRIVATE " + "KEY-----"),
     (RUN, "aB3+" * 8), (RUN, "aB3x" * 8), (RUN, "0a1b" * 8)],
)  # fmt: skip
def test_what_the_scrubber_may_leave_is_found(kind, text):
    """Once and by its kind, wherever it stands: also at the start of an output's line, quoted
    once and twice."""
    assert rv.leaks(f"clean\u2028still the first line\n{text}") == [(2, kind)]
    line = json.dumps({"text": f"output:\n{text}"})
    assert rv.leaks(line) == [(1, kind)] == rv.leaks(json.dumps({"text": line}))


@pytest.mark.parametrize(
    "text",
    ["2.1.311 at 2026-12-23T10:00:05Z", "a[::2]", "127.0.0.1:80", "203.0.113.7", "user@example.com",
     "0b0efe04-1a77-4f98-88e4-" + "1645" * 3, '"orgId":"00000000-0000-4000-8000-000000000000"',
     '"cost_usd":0.' + "0113" * 3, "cacheCreationEphemeral5mInputTokens", "a task-notification",
     "named mcp__claude-in-chrome__* (also", "an enable__mcp__claude-in-chrome tool",
     '"--disallowedTools", "mcp__claude-code-remote", "RemoteTrigger"',
     "at /tmp/claude-1001/-work-scratch/7f3bcc08-a084-4d29-b253-c566b508ba80/tasks/b0.output"],
)  # fmt: skip
def test_what_a_clean_recording_holds_is_not_flagged(text):
    assert rv.leaks(text) == []


def test_no_committed_claude_fixture_holds_an_identifier():
    files = [p for p in ROOT.rglob("*") if p.is_file() and "raw" not in p.parts]
    assert len(files) > 14
    assert [(p.name, found) for p in files if (found := rv.leaks(p.read_text()))] == []

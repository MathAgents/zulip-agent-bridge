"""`zab dev scrub` (SPEC §15.2): secrets, paths and machine details never reach a fixture."""

import json

import pytest

from zab.dev import scrub
from zab.dev.scrub import Scrubber, default_rules


@pytest.fixture
def scrubber():
    return Scrubber(
        default_rules(
            home="/home/claude",
            cwd="/var/scratch/zab-record-abc",
            config_dir="/home/claude/.claude2",
            hostname="devbox",
        )
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("key sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123", "key [redacted anthropic key]"),
        ("sk-proj-abcdefghijklmnopqrstuvwxyz", "[redacted openai key]"),
        ("ghp_" + "a" * 36, "[redacted github token]"),
        ("github_pat_" + "b" * 60, "[redacted github token]"),
        ("AKIAABCDEFGHIJKLMNOP", "[redacted aws access key]"),
        (
            "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----",
            "[redacted private key]",
        ),
        (
            "email=x@y.zz\nkey=" + "k" * 32 + "\n",
            "email=user@example.com\nkey=[redacted zulip api key]\n",
        ),
        ("/home/claude/.claude2/projects/x", "/home/user/.claude/projects/x"),
        ("cwd /var/scratch/zab-record-abc/hello.txt", "cwd /work/scratch/hello.txt"),
        ("/home/claude/other", "/home/user/other"),
        ("mail someone@example.org now", "mail user@example.com now"),
        ("on devbox today", "on host today"),
        ("key=" + "k" * 32 + "\r\n", "key=[redacted zulip api key]\r\n"),  # CRLF line
        ("  key=" + "k" * 32 + "\r", "  key=[redacted zulip api key]\r"),
        ("nothing to see", "nothing to see"),
        ("sk-short", "sk-short"),  # too short to be a key
    ],
)
def test_text_rules(scrubber, text, expected):
    assert scrubber.text(text) == expected


def test_json_blanks_machine_keys_and_scrubs_nested_strings(scrubber):
    obj = {
        "type": "system",
        "cwd": "/var/scratch/zab-record-abc",
        "tools": ["Bash", "Read"],
        "slash_commands": ["lean4", "watch-codex"],
        "agents": ["claude"],
        "mcp_servers": [{"name": "claude.ai lmfdb"}],
        "message": {"content": [{"type": "thinking", "signature": "ErQDCrIB…", "thinking": ""}]},
        "n": 3,
    }
    out = scrubber.json(obj)
    assert out["cwd"] == "/work/scratch"
    assert out["tools"] == ["Bash", "Read"]
    nested = scrubber.json(
        {
            "tools": [
                "mcp__x__y",
                {"description": "sk-ant-" + "x" * 24, "path": "/home/claude/private"},
                ["mcp__a__b", "/home/claude/z"],
            ]
        }
    )
    assert nested["tools"] == [
        {"description": "[redacted anthropic key]", "path": "/home/user/private"},
        ["mcp__a__b", "/home/user/z"],  # only string entries of `tools` itself are dropped
    ]
    assert out["slash_commands"] == [] and out["agents"] == [] and out["mcp_servers"] == []
    assert out["message"]["content"][0]["signature"] == ""
    assert out["n"] == 3


def test_identity_keys_tools_and_encoded_paths(scrubber):
    obj = {
        "email": "someone@example.org",
        "orgId": "12345678-1234-4123-8123-123456789abc",
        "orgName": "Real Org",
        "skills": ["x"],
        "memory_paths": ["/home/claude/.claude2/memory"],
        "messaging_socket_path": "/run/user/1000/sock",
        "plugins": ["p"],
        "tools": ["Bash", "mcp__claude_ai_LMFDB__run_sql", "Read"],
        "cwd_key": "-var-scratch-zab-record-abc",
        "home_key": "-home-claude-.claude2",
        "n": 1,
    }
    out = scrubber.json(obj)
    assert out["email"] == "user@example.com" and out["orgId"] == scrub.ZERO_UUID
    assert out["orgName"] == "" and out["skills"] == [] and out["memory_paths"] == []
    assert out["messaging_socket_path"] == "" and out["plugins"] == []
    assert out["tools"] == ["Bash", "Read"]
    nested = scrubber.json(
        {
            "tools": [
                "mcp__x__y",
                {"description": "sk-ant-" + "x" * 24, "path": "/home/claude/private"},
                ["mcp__a__b", "/home/claude/z"],
            ]
        }
    )
    assert nested["tools"] == [
        {"description": "[redacted anthropic key]", "path": "/home/user/private"},
        ["mcp__a__b", "/home/user/z"],  # only string entries of `tools` itself are dropped
    ]
    assert out["cwd_key"] == "-work-scratch"
    assert out["home_key"].startswith("-home-user")
    assert out["n"] == 1


def test_the_accounts_limits_keep_their_shape_and_none_of_its_figures(scrubber):
    """#1291: how much of its plan an account has used, when its windows start again, its credits
    and its plan are no fixture's. What names a window, its length and the outcome stay, and the
    same keys outside the limits too. The figures here are made up."""
    window = {"utilization": 0.5, "resetsAt": 1700000000, "status": "allowed_warning"}
    claude = {
        "status": "allowed_warning",
        "resetsAt": 1700000000,
        "rateLimitType": "seven_day",
        "overageStatus": "rejected",
        "overageDisabledReason": "a_reason",
        "overageResetsAt": 1700000000,
        "isUsingOverage": True,
        "unifiedWindows": {"seven_day": window, "five_hour": {**window, "utilization": 0}},
        "surpassedThreshold": 0.75,  # of a later version: no key is known to be harmless
        "spend": [{"cap": "$31.50", "until": "2023-11-14T22:13:20Z", "at": None}],
    }
    reset = 4102444800
    clean = {"utilization": 0.25, "resetsAt": reset, "status": "allowed_warning"}
    event = {"type": "rate_limit_event", "rate_limit_info": claude, "resetsAt": 7, "unlimited": 1}
    got = scrubber.json(event)
    assert got == {
        **event,
        "rate_limit_info": {
            **claude,
            "resetsAt": reset,
            "overageDisabledReason": "unknown",
            "overageResetsAt": reset,
            "isUsingOverage": False,
            "unifiedWindows": {"seven_day": clean, "five_hour": clean},
            "surpassedThreshold": 0,
            "spend": [{"cap": "unknown", "until": "unknown", "at": None}],
        },
    }
    assert scrubber.json(got) == got  # `--check` asks for nothing more
    codex = {
        "limitId": "codex",
        "primary": {"usedPercent": 50, "windowDurationMins": 10080, "resetsAt": 1700000000},
        "secondary": None,
        "credits": {"hasCredits": True, "unlimited": False, "balance": "31.5"},
        "individualLimit": {
            "limit": "unlimited",
            "used": "31.5",
            "unit": "usd",
            "remainingPercent": 50,
            "resetsAt": 1700000000,
        },
        "planType": "free",
        "rateLimitReachedType": "workspace_member_credits_depleted",
    }
    clean = {
        **codex,
        "primary": {"usedPercent": 25, "windowDurationMins": 10080, "resetsAt": reset},
        "credits": {"hasCredits": False, "unlimited": False, "balance": "0"},
        "individualLimit": None,
        "planType": "unknown",
        "rateLimitReachedType": "rate_limit_reached",
    }
    # `account/rateLimits/read`'s answer (0.177.3's schema): how many credits there are is the
    # account's own too, so the list goes
    credit = {"id": "c-1", "grantedAt": 1700000000, "expiresAt": None, "status": "available"}
    answer = {
        "accountId": "a-1",
        "ordinaryUsageAllowed": True,
        "rateLimitResetCredits": {"availableCount": 1, "credits": [credit]},
        "rateLimitUpsell": {"title": "words"},
        "rateLimits": codex,
        "rateLimitsByLimitId": {"codex": codex},
    }
    got = scrubber.json({"result": answer})
    assert got["result"] == {
        "accountId": scrub.ZERO_UUID,
        "ordinaryUsageAllowed": None,
        "rateLimitResetCredits": None,
        "rateLimitUpsell": None,
        "rateLimits": clean,
        "rateLimitsByLimitId": {"codex": clean},
    }
    assert scrubber.json(got) == got
    account = {"method": "account/updated", "params": {"authMode": "chatgpt", "planType": "free"}}
    assert scrubber.json(account)["params"] == {"authMode": "chatgpt", "planType": "unknown"}
    # the texts in them are still scrubbed as any other
    named = {"rateLimits": {"limitName": "of someone@example.org"}}
    assert scrubber.json(named) == {"rateLimits": {"limitName": "of user@example.com"}}


def test_committed_fixtures_are_scrubbed():
    """CI guard: `zab dev scrub --check` on every committed fixture (SPEC §15.2)."""
    import os
    import pathlib
    import socket

    root = pathlib.Path(__file__).resolve().parents[1] / "fixtures"
    recorded = [sorted((root / backend).rglob("*.jsonl")) for backend in ("claude", "codex")]
    assert all(recorded)
    fixtures = [str(p) for paths in recorded for p in paths if "raw" not in p.parts]
    rc = scrub.main(
        [
            "--check",
            "--home",
            os.path.expanduser("~"),
            "--hostname",
            socket.gethostname(),
            *fixtures,
        ]
    )
    assert rc == 0


def test_what_a_hook_printed_is_blanked_and_nothing_else_of_that_name(scrubber):
    """The review of #1696, N3: the account's hooks print paths and names. The same keys of any
    other record stay, and a key that begins in a hook's output is still redacted after it."""
    hook = {
        "subtype": "hook_response",
        "output": "x\n",
        "stdout": "x\n",
        "stderr": "",
        "outcome": "ok",
    }
    assert scrubber.json(hook) == {**hook, "output": "", "stdout": ""}
    other = {"subtype": "task_notification", "output": "x", "stdout": "x"}
    assert scrubber.json(other) == other
    assert scrubber.json({**hook, "stdout": "-----BEGIN PRIVATE KEY-----"})["stdout"] == ""
    assert scrubber.json({"line": "abc"}) == {"line": "[redacted private key]"}
    scrubber.json({"line": "-----END PRIVATE KEY-----"})
    assert scrubber.json({**hook, "output": {"path": "/x"}})["output"] == ""


PEM = "-----BEGIN PRIVATE KEY-----"
KEY, BEGINS = "an object's key, or a number, holds", "begins in a value that is no free text"


@pytest.mark.parametrize(
    ("records", "why"),
    [
        ([{"input": {"sk-ant-" + "a" * 24: 1}}], KEY),
        ([{"input": [{"to alice@example.org": 1}]}], KEY),
        ([{"/home/claude/x": 1}], KEY),
        ([{"aliceUuid": 1}], KEY),  # a replaced name
        ([{"channel": 4242}], KEY),  # another
        ([{PEM: 1}], KEY),
        ([{"line": PEM}, {"MIIEvQIBADANBg": 1}], KEY),
        ([{"line": PEM}, {"line": "MII", "end": {"b3BlbnNzaC1rZXktdjE" * 3: 1}}], KEY),
        ([{"name": f"x{PEM}"}], BEGINS),
        ([{"accountUuid": PEM}], BEGINS),
        ([{"mcp_servers": [{"x": PEM}]}], BEGINS),
        ([{"tools": [f"mcp__x{PEM}"]}], BEGINS),
        ([{"line": PEM}, {"text": "a\u2028b", "name": "MII"}], "a private key runs in it"),
        ([{"text": f"\x85{PEM}", "name": "MII"}], "a private key runs in it"),
    ],
)
def test_what_no_value_can_be_rewritten_for_is_refused(records, why):
    """#1291: the scrubber rewrites values alone. The words name the record and quote nothing."""
    names = [("alice", "participant"), ("4242", "channel")]
    s = Scrubber(default_rules(home="/home/claude", hostname="", replacements=names))
    lines = [json.dumps(r, ensure_ascii=False) for r in [{"type": "x"}, *records]]
    with pytest.raises(scrub.Refused) as refused:
        scrub.scrub_lines(lines, s)
    said = str(refused.value)
    assert said.startswith(f"record {len(lines)}: ") and why in said
    assert not any(x in said for x in ("sk-ant", "alice", "4242", "BEGIN", "MII", "b3B"))


def test_a_record_in_a_private_key_keeps_its_fields(scrubber):
    """A key that reads as a field's name is no key material, and a structural value stays."""
    scrubber.json({"line": PEM})
    record = {"kind": "stderr", "tool_use_id": "t", "n": 1, "line": "MIIabc"}
    assert scrubber.json(record) == {**record, "line": "[redacted private key]"}


@pytest.mark.parametrize("end", ["\u2028", "\x85", "\x0c"])
def test_a_raw_line_separator_outside_a_record_is_refused(scrubber, end):
    """The line is then no JSON, and a record in it would be scrubbed as text, its ids kept."""
    with pytest.raises(scrub.Refused, match="it is no JSON, and it holds a raw line separator"):
        scrubber.line(f'{end}{{"orgName":"Alice"}}')


def test_a_refused_file_is_left_and_the_others_are_scrubbed(tmp_path, capsys):
    refused, other = tmp_path / "refused.jsonl", tmp_path / "other.jsonl"
    text = '{"a":1}\n{"/home/claude/x":"/home/claude/y"}\n'
    refused.write_text(text)
    other.write_text('{"x":"/home/claude/z"}\n')
    args = ["--home", "/home/claude", "--hostname", "nohost"]
    assert scrub.main([*args, str(refused), str(other)]) == 1
    assert refused.read_text() == text and other.read_text() == '{"x":"/home/user/z"}\n'
    said = capsys.readouterr().err
    assert f"{refused}: refused by the scrubber: record 2: " in said and "/home/claude" not in said
    assert scrub.main([*args, "-o", str(tmp_path / "new"), str(refused)]) == 1
    assert not (tmp_path / "new").exists()
    assert scrub.main([*args, "--check", str(refused)]) == 1
    assert scrub.main([*args, "--check", str(other)]) == 0


@pytest.mark.parametrize("end", ["\u2028", "\u2029", "\x85"])
def test_a_record_with_a_raw_line_separator_is_scrubbed_whole(tmp_path, end):
    """The review of #1696, N2: JSON lets these stand raw in a string, and `splitlines` cut the
    record there, so that its keys were not blanked. A Zulip key alone between two of them, which
    the cut made a line, is still redacted."""
    text = f"a{end}key={'k' * 32}{end}b"
    path = tmp_path / "f.jsonl"
    path.write_text(json.dumps({"plugins": ["p"], "text": text}, ensure_ascii=False) + "\n\n")
    assert scrub.main([str(path)]) == 0
    record, blank, end_ = path.read_text().split("\n")
    assert json.loads(record) == {
        "plugins": [],
        "text": f"a{end}key=[redacted zulip api key]{end}b",
    }
    assert blank == end_ == ""


def test_line_keeps_json_and_passes_text_through(scrubber):
    line = json.dumps({"kind": "stderr", "line": "/home/claude/x"})
    assert json.loads(scrubber.line(line)) == {"kind": "stderr", "line": "/home/user/x"}
    assert scrubber.line("not json /home/claude") == "not json /home/user"
    assert scrubber.line("") == ""


def test_private_key_split_across_records(scrubber):
    """The recorder stores each stderr line as its own record (codex round 4 on PR #15)."""
    records = [
        json.dumps({"kind": "stderr", "line": "warning: -----BEGIN OPENSSH PRIVATE KEY-----"}),
        json.dumps(
            {"kind": "stderr", "line": "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAAB"}
        ),
        json.dumps({"kind": "stderr", "line": "AAAAMwAAAAtzc2gtZWQyNTUxOQAAACA="}),
        json.dumps({"kind": "stderr", "line": "-----END OPENSSH PRIVATE KEY----- done"}),
        json.dumps({"kind": "stderr", "line": "after the key"}),
    ]
    scrubbed = [json.loads(line) for line in scrub.scrub_lines(records, scrubber)]
    assert [r["kind"] for r in scrubbed] == ["stderr"] * 5  # structure survives the block
    out = [r["line"] for r in scrubbed]
    assert out == [
        "warning: [redacted private key]",
        "[redacted private key]",
        "[redacted private key]",
        "[redacted private key] done",
        "after the key",
    ]
    # a complete block in one string, and a block that starts after a complete one
    one = Scrubber(scrubber.rules)
    assert one.text("x -----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY----- y") == (
        "x [redacted private key] y"
    )
    two = (
        "-----BEGIN A PRIVATE KEY-----\nq\n-----END A PRIVATE KEY-----\n"
        "-----BEGIN B PRIVATE KEY-----"
    )
    assert one.text(two) == "[redacted private key]\n[redacted private key]"
    assert one.text("tail -----END B PRIVATE KEY----- rest") == "[redacted private key] rest"
    assert one.text("plain") == "plain"


def test_split_key_inside_stdout_records_keeps_structure(scrubber):
    """A key that continues across stdout objects redacts only the text fields."""
    records = [
        json.dumps(
            {
                "kind": "stdout",
                "t": 1,
                "data": {
                    "type": "assistant",
                    "message": {
                        "content": [{"type": "text", "text": "key: -----BEGIN EC PRIVATE KEY-----"}]
                    },
                },
            }
        ),
        json.dumps(
            {
                "kind": "stdout",
                "t": 2,
                "data": {
                    "type": "assistant",
                    "message": {"content": [{"type": "text", "text": "MHQCAQEEIBody"}]},
                },
            }
        ),
        json.dumps(
            {
                "kind": "stdout",
                "t": 3,
                "data": {
                    "type": "result",
                    "subtype": "success",
                    "result": "-----END EC PRIVATE KEY----- ok",
                },
            }
        ),
        json.dumps({"kind": "exit", "t": 4, "code": 0}),
    ]
    scrubbed = [json.loads(line) for line in scrub.scrub_lines(records, scrubber)]
    assert [r["kind"] for r in scrubbed] == ["stdout", "stdout", "stdout", "exit"]
    assert scrubbed[0]["data"]["type"] == "assistant"
    assert scrubbed[0]["data"]["message"]["content"][0]["type"] == "text"
    assert scrubbed[0]["data"]["message"]["content"][0]["text"] == "key: [redacted private key]"
    assert scrubbed[1]["data"]["message"]["content"][0]["text"] == "[redacted private key]"
    assert scrubbed[2]["data"]["subtype"] == "success"
    assert scrubbed[2]["data"]["result"] == "[redacted private key] ok"
    assert scrubbed[3] == {"kind": "exit", "t": 4, "code": 0}


def test_check_flags_split_key(tmp_path):
    f = tmp_path / "fx.jsonl"
    f.write_text(
        json.dumps({"kind": "stderr", "line": "-----BEGIN EC PRIVATE KEY-----"})
        + "\n"
        + json.dumps({"kind": "stderr", "line": "MHQCAQEEIBody"})
        + "\n"
        + json.dumps({"kind": "stderr", "line": "-----END EC PRIVATE KEY-----"})
        + "\n"
    )
    assert scrub.main(["--home", "/home/claude", "--hostname", "nohost", "--check", str(f)]) == 1
    assert scrub.main(["--home", "/home/claude", "--hostname", "nohost", str(f)]) == 0
    assert "MHQCAQEEIBody" not in f.read_text()
    assert scrub.main(["--home", "/home/claude", "--hostname", "nohost", "--check", str(f)]) == 0


def test_pem_state_does_not_leak_between_files(tmp_path):
    """codex round 7 on PR #15: an unterminated block in one recording must not redact the
    next fixture scrubbed in the same invocation."""
    truncated = tmp_path / "truncated.jsonl"
    truncated.write_text(
        json.dumps({"kind": "stderr", "line": "-----BEGIN EC PRIVATE KEY-----"}) + "\n"
    )
    clean = tmp_path / "clean.jsonl"
    clean_text = (  # compact form, as the scrubber writes it
        json.dumps(
            {"kind": "stdout", "t": 1, "data": {"type": "result", "result": "pong"}},
            separators=(",", ":"),
        )
        + "\n"
    )
    clean.write_text(clean_text)
    args = ["--home", "/home/claude", "--hostname", "nohost"]
    assert scrub.main([*args, "--check", str(truncated), str(clean)]) == 1  # only the truncated one
    assert scrub.main([*args, str(truncated), str(clean)]) == 0
    assert clean.read_text() == clean_text
    assert "[redacted private key]" in truncated.read_text()
    assert scrub.main([*args, "--check", str(clean)]) == 0


def test_cli_in_place_and_check(tmp_path, capsys):
    f = tmp_path / "fx.jsonl"
    f.write_text(json.dumps({"a": "/home/claude/z", "signature": "s"}) + "\n")
    assert scrub.main(["--home", "/home/claude", "--hostname", "nohost", "--check", str(f)]) == 1
    assert scrub.main(["--home", "/home/claude", "--hostname", "nohost", str(f)]) == 0
    assert json.loads(f.read_text()) == {"a": "/home/user/z", "signature": ""}
    assert scrub.main(["--home", "/home/claude", "--hostname", "nohost", "--check", str(f)]) == 0


def test_cli_extra_replacement_and_output_file(tmp_path):
    src = tmp_path / "in.jsonl"
    src.write_text('{"x": "SECRETWORD in /home/claude"}\n')
    dst = tmp_path / "out.jsonl"
    rc = scrub.main(
        [
            "--home",
            "/home/claude",
            "--hostname",
            "nohost",
            "--replace",
            "SECRETWORD=word",
            "-o",
            str(dst),
            str(src),
        ]
    )
    assert rc == 0
    assert json.loads(dst.read_text()) == {"x": "word in /home/user"}
    assert "SECRETWORD" in src.read_text()  # the input is untouched with -o

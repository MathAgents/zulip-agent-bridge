"""How a Claude turn is invoked: argv, environment, ids (SPEC §9.1 to §9.3, §9.8)."""

import json
import os
import re
import uuid

import pytest

from zab.backends.claude import (
    ACCOUNT_SWITCH_ENV,
    ACCOUNT_TOOLS,
    ISOLATED,
    MCP_STARTUP_WAIT_ENV,
    MCP_STARTUP_WAIT_MS,
    MEMORY_DIR,
    NESTING_ENV,
    NO_COMMIT_ATTRIBUTION,
    SCRUBBED_ENV,
    TODO_TOOLS_ENV,
    ClaudeConfig,
    build_argv,
    copy_memory,
    effective_settings,
    encode_project_dir,
    memory_dir,
    new_session_id,
    new_turn_id,
    turn_env,
)
from zab.core.types import SessionSettings

SID = "11111111-2222-4333-8444-555555555555"


def test_argv_first_turn_has_documented_flags_and_only_non_empty_settings():
    config = ClaudeConfig(binary="/opt/bin/claude")
    argv = build_argv(config, SessionSettings(), session_id=SID, resume=False)
    assert argv[:2] == ["/opt/bin/claude", "-p"]
    assert argv[2:6] == ["--output-format", "stream-json", "--verbose", "--permission-prompts"]
    assert argv[6] == "none"
    assert argv[7:9] == ["--session-id", SID]
    # nothing else but #1943's rules: empty settings mean the agent's defaults (§5.2)
    assert argv[9:-2] == ["--disallowedTools", *ACCOUNT_TOOLS]
    assert argv[-2] == "--settings" and json.loads(argv[-1]) == ISOLATED


def test_argv_resume_and_all_settings():
    config = ClaudeConfig(allowed_tools=["Bash(git *)", "Edit"], disallowed_tools=["WebFetch"])
    settings = SessionSettings(model="opus", effort="high", approval="acceptEdits")
    argv = build_argv(config, settings, session_id=SID, resume=True, context_prompt="CTX")
    assert "--resume" in argv and SID in argv and "--session-id" not in argv
    assert "--fork-session" not in argv  # §9.3: never
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    assert argv[argv.index("--model") + 1] == "opus"
    assert argv[argv.index("--effort") + 1] == "high"
    i = argv.index("--allowedTools")
    assert argv[i + 1 : i + 3] == ["Bash(git *)", "Edit"]
    assert argv[argv.index("--disallowedTools") + 1 : -2] == [
        *ACCOUNT_TOOLS,
        "WebFetch",
        "--append-system-prompt",
        "CTX",
    ]


def test_the_accounts_cloud_sessions_stay_out_unless_asked():
    """#1943: what reaches the signed-in account beyond this machine is denied in a turn, unless
    `claudeai_connectors` lets the account in. The first by its server's name alone, a rule for
    whatever tool a later release adds there; `Agent` by the one value that leaves the machine;
    the plugin tools, refused in any case, since their question names the account's
    organization, which the notice and the agent's answer then show the topic; and
    `SendMessage`, which its sub-agents need, by a setting. The skill `schedule`, whose tool is
    gone, goes by its alias: by its name, a person's own skill of that name would go too."""
    assert ACCOUNT_TOOLS[:2] == ("mcp__claude-code-remote", "RemoteTrigger")
    assert ACCOUNT_TOOLS[2:4] == ("Agent(isolation:remote)", "ShareOnboardingGuide")
    assert ACCOUNT_TOOLS[4:] == ("SavePlugin", "PublishPlugin")
    assert ISOLATED == {"isolatePeerMachines": True, "skillOverrides": {"routines": "off"}}
    for config, denied in (
        (ClaudeConfig(claudeai_connectors=True), None),
        (ClaudeConfig(claudeai_connectors=True, disallowed_tools=["WebFetch"]), ["WebFetch"]),
    ):
        argv = build_argv(config, SessionSettings(), session_id=SID, resume=True)
        got = argv[argv.index("--disallowedTools") + 1 :] if "--disallowedTools" in argv else None
        assert got == denied and "--settings" not in argv


def test_argv_is_a_list_of_plain_strings_never_a_shell_string():
    argv = build_argv(ClaudeConfig(), SessionSettings(model="haiku"), session_id=SID, resume=False)
    assert all(isinstance(a, str) for a in argv)
    assert not any(" && " in a or ";" in a for a in argv)


def test_turn_env_scrubs_api_keys_and_sets_config_dir():
    base = {
        "PATH": "/usr/bin",
        "ANTHROPIC_API_KEY": "sk-ant-secret",
        "ANTHROPIC_AUTH_TOKEN": "tok",
        "CLAUDECODE": "1",
        "CLAUDE_CODE_ENTRYPOINT": "cli",
        "HOME": "/home/x",
    }
    base.update(
        {
            "CLAUDE_CODE_OAUTH_TOKEN": "tok2",
            "ANTHROPIC_BASE_URL": "https://proxy",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "AWS_BEARER_TOKEN_BEDROCK": "b",
        }
    )
    env = turn_env("/home/x/.claude2", base)
    assert env["CLAUDE_CONFIG_DIR"] == "/home/x/.claude2"
    assert env["PATH"] == "/usr/bin" and env["HOME"] == "/home/x"
    for name in SCRUBBED_ENV:
        assert name not in env
    for name in NESTING_ENV:  # always dropped (issue #36)
        assert name not in env
    assert "CLAUDECODE" not in turn_env("/x", base, nested_ok=True)
    assert base["ANTHROPIC_API_KEY"] == "sk-ant-secret"  # the input is not mutated
    for name in (
        "CLAUDE_CODE_OAUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_EFFORT_LEVEL",  # would override --effort (DECISIONS)
    ):
        assert name in SCRUBBED_ENV


def test_effective_settings_overlays_backend_defaults():
    """But never the approval mode (#1704): the core resolved it, and none is a cleared one."""
    config = ClaudeConfig(
        defaults=SessionSettings(model="sonnet", approval="bypassPermissions"),
        default_account="main",
    )
    s = effective_settings(config, SessionSettings(model="haiku"))
    assert (s.model, s.approval, s.account, s.effort) == (
        "haiku",
        None,
        "main",
        None,
    )
    s2 = effective_settings(config, SessionSettings(account="alt", approval="acceptEdits"))
    assert (s2.model, s2.approval, s2.account) == ("sonnet", "acceptEdits", "alt")


def test_config_dir_lookup_and_from_mapping():
    config = ClaudeConfig.from_mapping(
        {
            "binary": "",
            "accounts": {"main": "~/.claude", "alt": "/srv/claude-alt"},
            "default_account": "alt",
            "defaults": {"model": "", "approval": "bypassPermissions"},
            "allowed_tools": [],
        }
    )
    assert config.binary == "claude"
    assert config.config_dir(None) == "/srv/claude-alt"
    assert config.config_dir("main").endswith("/.claude") and "~" not in config.config_dir("main")
    assert config.defaults.model is None and config.defaults.approval == "bypassPermissions"
    with pytest.raises(KeyError):
        config.config_dir("nope")


def test_ids():
    sid = new_session_id()
    assert uuid.UUID(sid).version == 4
    tid = new_turn_id(sid)
    assert tid.startswith(sid + ":") and re.fullmatch(r"[0-9a-f]{32}", tid.split(":")[1])
    assert new_turn_id(sid) != tid


@pytest.mark.parametrize(
    ("cwd", "expected"),
    [
        ("/home/claude/18.705", "-home-claude-18-705"),
        ("/var/x/-home-y", "-var-x--home-y"),
        ("/work/scratch", "-work-scratch"),
        ("/var/zab-record-crs5_n89", "-var-zab-record-crs5-n89"),  # as in the interrupt fixture
        ("/work/my_repo", "-work-my-repo"),
        ("/work/with space", "-work-with-space"),
        ("/work/café", "-work-caf-"),
    ],
)
def test_encode_project_dir(cwd, expected):
    assert encode_project_dir(cwd) == expected  # verified on 2.1.283 (DECISIONS §9.8)


def test_find_transcript(tmp_path):
    from zab.backends.claude import find_transcript

    sid = "33333333-3333-4333-8333-333333333333"
    projects = tmp_path / "projects"
    (projects / "-work-my-repo").mkdir(parents=True)
    (projects / "-work-my-repo" / f"{sid}.jsonl").write_text("{}\n")
    assert find_transcript(str(tmp_path), sid, "/work/my_repo") == str(
        projects / "-work-my-repo" / f"{sid}.jsonl"
    )
    assert find_transcript(str(tmp_path), sid) == str(projects / "-work-my-repo" / f"{sid}.jsonl")
    assert find_transcript(str(tmp_path), sid, "/elsewhere") == str(
        projects / "-work-my-repo" / f"{sid}.jsonl"
    )
    assert find_transcript(str(tmp_path), "44444444-4444-4444-8444-444444444444") is None
    assert find_transcript(str(tmp_path), "../-work-my-repo/" + sid) is None
    assert find_transcript(str(tmp_path / "nowhere"), sid) is None


def test_turn_env_leaves_the_default_account_to_the_cli(tmp_path, monkeypatch):
    """PM review on PR #53: with CLAUDE_CONFIG_DIR=~/.claude the CLI reads ~/.claude/.claude.json,
    not ~/.claude.json, so bridge sessions would miss the MCP servers, settings and onboarding
    state of interactive `claude`. For the default directory the variable stays unset."""
    monkeypatch.setenv("HOME", str(tmp_path))
    default = tmp_path / ".claude"
    default.mkdir()
    (tmp_path / "link").symlink_to(default)
    base = {"PATH": "/usr/bin", "CLAUDE_CONFIG_DIR": "/inherited/elsewhere"}
    for spelling in (
        str(default),
        "~/.claude",
        str(tmp_path / "link"),
        str(tmp_path / "x/../.claude"),
    ):
        env = turn_env(spelling, base)
        assert "CLAUDE_CONFIG_DIR" not in env, spelling  # the inherited value is dropped too
        assert env["PATH"] == "/usr/bin"
    other = tmp_path / ".claude2"
    other.mkdir()
    assert turn_env(str(other), base)["CLAUDE_CONFIG_DIR"] == str(other)
    assert turn_env("/srv/claude-alt", base)["CLAUDE_CONFIG_DIR"] == "/srv/claude-alt"
    from zab.backends.claude import ClaudeBackend, is_default_config_dir

    assert is_default_config_dir("~/.claude") and not is_default_config_dir(str(other))
    # the card's resume command carries the variable only when it is needed
    assert ClaudeBackend.resume_hint(str(default), "/w", SID) == f"cd /w && claude --resume {SID}"
    assert ClaudeBackend.resume_hint(str(other), "/w", SID) == (
        f"cd /w && CLAUDE_CONFIG_DIR={other} claude --resume {SID}"
    )


def test_turn_env_turns_off_claudeai_connectors_unless_asked(monkeypatch):
    """PM on issue #36 (Sun 20:42): the account's claude.ai connectors stay out of bridge turns."""
    assert turn_env("/x", {"PATH": "/bin"})["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
    assert "ENABLE_CLAUDEAI_MCP_SERVERS" not in turn_env("/x", {"PATH": "/bin"}, connectors=True)
    assert ClaudeConfig.from_mapping({}).claudeai_connectors is False
    assert ClaudeConfig.from_mapping({"claudeai_connectors": True}).claudeai_connectors is True


def test_turn_env_offers_the_task_tools_only_when_asked():
    """#1065: `[backends.claude] task_tools`, off by default, sets the variable that brings
    the task tools, the plan's source, back into `-p`; an inherited value never applies."""
    assert TODO_TOOLS_ENV == "CLAUDE_CODE_ENABLE_TODO_TOOLS"
    base = {"PATH": "/bin", TODO_TOOLS_ENV: "1"}
    assert TODO_TOOLS_ENV not in turn_env("/x", base)  # off: the inherited value removed
    assert turn_env("/x", {"PATH": "/bin"}, task_tools=True)[TODO_TOOLS_ENV] == "1"
    assert ClaudeConfig.from_mapping({}).task_tools is False
    assert ClaudeConfig.from_mapping({"task_tools": True}).task_tools is True


def test_turn_env_waits_for_the_mcp_servers_unless_told_not_to():
    """#1095: a turn's first request waits for the MCP servers, at most 30 s (the CLI's own
    connect limit, `MCP_TIMEOUT`'s default); an inherited value never applies."""
    assert MCP_STARTUP_WAIT_ENV == "CLAUDE_CODE_MCP_STARTUP_WAIT_MS"
    assert MCP_STARTUP_WAIT_MS == 30_000  # bounded: a hung server holds a turn up to this
    base = {"PATH": "/bin", MCP_STARTUP_WAIT_ENV: "999999999"}
    assert turn_env("/x", {"PATH": "/bin"})[MCP_STARTUP_WAIT_ENV] == "30000"
    assert turn_env("/x", base)[MCP_STARTUP_WAIT_ENV] == "30000"  # the inherited value replaced
    assert MCP_STARTUP_WAIT_ENV not in turn_env("/x", base, mcp_wait=False)  # and removed


def test_turn_env_lets_a_session_go_on_under_another_account():
    """#1939: in every `claude -p`, whatever the bridge inherited."""
    assert ACCOUNT_SWITCH_ENV == "CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG"
    assert turn_env("/x", {"PATH": "/bin"}, mcp_wait=False)[ACCOUNT_SWITCH_ENV] == "1"
    assert turn_env("/x", {"PATH": "/bin", ACCOUNT_SWITCH_ENV: "0"})[ACCOUNT_SWITCH_ENV] == "1"


def test_the_table_steers_unless_steer_is_false():
    """Drew, Oct 15 (issue #310): an absent `steer` key means on; a `ClaudeConfig` built
    directly (the dev tools) keeps the plain invocation."""
    assert ClaudeConfig.from_mapping({}).steer is True
    assert ClaudeConfig.from_mapping({"steer": False}).steer is False
    assert ClaudeConfig().steer is False
    steered = build_argv(
        ClaudeConfig.from_mapping({}), SessionSettings(), session_id=SID, resume=False
    )
    assert "--input-format" in steered and "--replay-user-messages" in steered
    plain = build_argv(
        ClaudeConfig.from_mapping({"steer": False}), SessionSettings(), session_id=SID, resume=False
    )
    assert "--input-format" not in plain and "--replay-user-messages" not in plain


# ------------------------------------------------- the agent's commit identity (issue #214)


def test_turn_env_sets_the_agents_git_identity_or_removes_inherited_ones():
    from zab.backends.claude import GIT_IDENTITY_ENV
    from zab.core.types import GitIdentity

    who = GitIdentity("Claude · alice", "claude-alice-bot@example.zulipchat.com")
    base = {"PATH": "/bin", "GIT_AUTHOR_NAME": "Stale", "GIT_COMMITTER_EMAIL": "stale@x"}
    env = turn_env("/x", base, git_identity=who)
    assert [env[k] for k in GIT_IDENTITY_ENV] == [
        "Claude · alice",
        "claude-alice-bot@example.zulipchat.com",
        "Claude · alice",
        "claude-alice-bot@example.zulipchat.com",
    ]
    # "off": the user's own git config applies, whatever the bridge inherited
    assert not set(GIT_IDENTITY_ENV) & set(turn_env("/x", base))


def test_argv_turns_commit_attribution_off_only_when_asked():
    """Issue #214: with the agent's git identity, Claude Code's Co-Authored-By trailer would
    show a second author on GitHub; without one, the argv is exactly as before."""
    from zab.backends.claude import NO_COMMIT_ATTRIBUTION

    config, settings = ClaudeConfig(claudeai_connectors=True), SessionSettings(model="haiku")
    plain = build_argv(config, settings, session_id=SID, resume=False)
    assert "--settings" not in plain
    assert (
        build_argv(config, settings, session_id=SID, resume=False, commit_attribution=True) == plain
    )
    off = build_argv(config, settings, session_id=SID, resume=False, commit_attribution=False)
    assert off == [*plain, "--settings", NO_COMMIT_ATTRIBUTION]
    assert json.loads(NO_COMMIT_ATTRIBUTION) == {"attribution": {"commit": ""}}


MEMORY = "/home/u/.claude/zab-memory/0f0e0d0c-0b0a-4908-8706-050403020100"


@pytest.mark.parametrize("attribution", [True, False])
@pytest.mark.parametrize("fork_from", [None, "c0c0c0c0-0000-4000-8000-000000000000"])
def test_argv_carries_one_settings_with_the_memory_directory(attribution, fork_from):
    """#1113: a turn's, and a fork's first turn's, one `--settings` names the session's own
    auto-memory directory, beside the commit attribution when that is off; never two flags."""
    argv = build_argv(
        ClaudeConfig(),
        SessionSettings(model="haiku"),
        session_id=SID,
        resume=False,
        commit_attribution=attribution,
        fork_from=fork_from,
        memory=MEMORY,
    )
    assert argv.count("--settings") == 1 and argv[-2] == "--settings"
    expected = {"autoMemoryDirectory": MEMORY} | ISOLATED
    if not attribution:
        expected |= json.loads(NO_COMMIT_ATTRIBUTION)
    assert json.loads(argv[-1]) == expected
    assert ("--fork-session" in argv) == bool(fork_from)


def test_memory_dir_is_per_zab_session_under_the_account():
    """#1113: two topics of one repository (two zab sessions) get two directories; one session
    gets the same one again (a restart, a reopen, a resume: the same zab session id), whatever
    its native id. Without a zab session id the native id keys it; an id that is no canonical
    uuid is hashed, never used as a path component."""
    a, b = "0f0e0d0c-0b0a-4908-8706-050403020100", "1f1e1d1c-1b1a-4918-8716-151413121110"
    one = memory_dir("/home/u/.claude", a, SID)
    assert one == f"/home/u/.claude/{MEMORY_DIR}/{a}"
    assert memory_dir("/home/u/.claude", b, SID) != one
    assert memory_dir("/home/u/.claude/", a, new_session_id()) == one
    assert memory_dir("/home/u/.claude", "", SID) == f"/home/u/.claude/{MEMORY_DIR}/{SID}"
    odd = memory_dir("/home/u/.claude", "../x", "../../y")
    assert os.path.dirname(odd) == f"/home/u/.claude/{MEMORY_DIR}"
    assert uuid.UUID(os.path.basename(odd))
    # a zab id keys it whatever its form (the review of #1114, N3): hashed, never the native id
    assert odd == memory_dir("/home/u/.claude", "../x", SID)
    assert odd != memory_dir("/home/u/.claude", "", SID)
    assert memory_dir("/h", "", "../../y") == memory_dir("/h", "../../y", SID)
    assert memory_dir("~/.claude", a, SID) == os.path.expanduser(f"~/.claude/{MEMORY_DIR}/{a}")


def test_the_resume_hint_carries_the_memory_directory_quoted():
    """Codex round 1 on #1114: the card's terminal command resumes with the topic's own memory,
    the same `--settings` a turn passes for it, quoted for a shell even for an account
    directory with a quote and spaces; the id stays last, for `SessionChanged` to replace."""
    import shlex

    from zab.backends.claude import ClaudeBackend

    account = "/home/u/Claude's dir"
    memory = memory_dir(account, "0f0e0d0c-0b0a-4908-8706-050403020100", SID)
    hint = ClaudeBackend.resume_hint(account, "/w x", SID, memory)
    words = shlex.split(hint)
    assert words[:3] == ["cd", "/w x", "&&"] and words[-2:] == ["--resume", SID]
    assert words[3:6] == [f"CLAUDE_CONFIG_DIR={account}", "claude", "--settings"]
    assert json.loads(words[6]) == {"autoMemoryDirectory": memory}  # no commit attribution
    assert hint.endswith(f"--resume {shlex.quote(SID)}")
    assert ClaudeBackend.resume_hint(account, "/w", SID).endswith(f"claude --resume {SID}")


def test_copy_memory_copies_once_and_only_what_exists(tmp_path):
    """#1113: a fork starts with a copy of its parent's memory, which then goes its own way."""
    parent, child = tmp_path / "zab-memory" / "p", tmp_path / "zab-memory" / "c"
    copy_memory(str(parent), str(child))  # a parent with no memory: nothing
    assert not child.exists()
    parent.mkdir(parents=True)
    (parent / "MEMORY.md").write_text("- [note](note.md)\n")
    (parent / "note.md").write_text("the parent's note\n")
    copy_memory(str(parent), str(child))
    assert (child / "note.md").read_text() == "the parent's note\n"
    (child / "note.md").write_text("the fork's own\n")
    copy_memory(str(parent), str(child))  # never over a fork's own
    assert (child / "note.md").read_text() == "the fork's own\n"
    assert (parent / "note.md").read_text() == "the parent's note\n"


def test_turn_env_names_the_bot_or_removes_an_inherited_one():
    """Issue #248: ZAB_BOT lets `zab history` in the turn read as this session's bot."""
    base = {"PATH": "/bin", "ZAB_BOT": "stale-bot"}
    assert turn_env("/x", base, bot="claude-alice")["ZAB_BOT"] == "claude-alice"
    assert "ZAB_BOT" not in turn_env("/x", base)


def test_turn_env_names_the_session_or_removes_an_inherited_one():
    """Issue #655: ZAB_SESSION tells `zab job` in the turn which session started a job."""
    base = {"PATH": "/bin", "ZAB_SESSION": "the-bridges-own"}
    env = turn_env("/x", base, bot="claude-alice", session="s-655")
    assert env["ZAB_SESSION"] == "s-655" and env["ZAB_BOT"] == "claude-alice"
    assert "ZAB_SESSION" not in turn_env("/x", base, bot="claude-alice")

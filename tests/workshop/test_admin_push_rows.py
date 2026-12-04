"""`push_config.py --row-setting SLUG:KEY=VALUE` (#1147): one row's own value of one of the five
settings the admin bot keeps per row, in place of what the flags give every other row."""

from __future__ import annotations

import pathlib
import re
import tomllib

import push_config as pc
import pytest

from zab.admin import kept
from zab.admin.config import RELEASE_PATTERNS
from zab.admin.grammar import SPECS, Command, Context, Roster, parse

from .test_admin_push import (
    ALICE,
    BOB,
    CONFIG_WITHOUT,
    FakeRunner,
    _release_is_this_checkout,
    out_dir,
    roster,
)

__all__ = ["_release_is_this_checkout", "out_dir", "roster"]  # the fixtures, used by name


class Configs(FakeRunner):
    """Also keeps each VM's config.toml, read when it is sent."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.configs: dict[str, dict] = {}

    def __call__(self, argv, **kw):
        if argv[0] == "scp" and argv[-1].endswith("/config.toml"):
            host = argv[-1].split("@", 1)[1].split(":", 1)[0]
            self.configs[host] = tomllib.loads(pathlib.Path(argv[-2]).read_text())
        return super().__call__(argv, **kw)


def test_the_table_is_the_admin_bots():
    """The keys and values of `!rollout`'s words: its settings but `idle-stop=`, each value one
    it takes."""
    assert set(pc.ROW_SETTINGS) == set(SPECS["rollout"].settings) - {"idle-stop"}
    context = Context(901, "Workshop admin", re.compile(RELEASE_PATTERNS["final"]), Roster(("a",)))
    for key, values in pc.ROW_SETTINGS.items():
        for value in values:
            assert isinstance(parse(f"!rollout v0.2.2 all {key}={value}", context), Command)
        assert not isinstance(parse(f"!rollout v0.2.2 all {key}=x", context), Command)


def test_the_admin_bots_kept_settings_are_these(roster, out_dir, monkeypatch, capsys):
    """#1147: `zab.admin.kept`'s keys and values are this table, and its defaults are what a run
    with none of the flags writes, which the bot counts on for a row that follows them."""
    assert pc.ROW_SETTINGS == kept.VALUES
    runner = Configs()
    monkeypatch.setattr(pc, "subprocess_runner", runner)
    argv = ["--roster", str(roster), "--out-dir", str(out_dir), "--tag", "v0.1.0rc4"]
    assert pc.main([*argv, "--only", "alice"]) == 0
    config = runner.configs[ALICE]
    claude = [b for b in config["backends"].values() if b.get("kind") == "claude"]
    written = {
        "steer": {True: "on", False: "off"}[claude[0]["steer"]],
        "multi-party": {True: "on", False: "off"}[config["bridge"]["multi_party"]],
        "raw-log": config["bridge"]["service_env"].get("ZAB_CLAUDE_RAW_LOG", "off"),
        "unmentioned": config["bridge"]["unmentioned"],
        "claude-effort": claude[0]["defaults"]["effort"],
    }
    assert written == kept.DEFAULTS


def test_each_row_gets_its_own_and_the_others_the_flags(roster, out_dir, monkeypatch, capsys):
    runner = Configs()
    monkeypatch.setattr(pc, "subprocess_runner", runner)
    argv = ["--roster", str(roster), "--out-dir", str(out_dir), "--tag", "v0.1.0rc4"]
    argv += ["--no-multi-party", "--row-setting", "alice:multi-party=on"]
    argv += ["--row-setting", "ALICE:raw-log=meta", "--row-setting", "alice:claude-effort=high"]
    argv += ["--row-setting", "bob:unmentioned=all", "--row-setting", "bob:steer=off"]
    assert pc.main(argv) == 0
    out = capsys.readouterr().out.splitlines()
    suffix = "(its own; every other setting as the lines above)"  # Codex round 3
    assert f"row alice: multi-party=on, raw-log=meta, claude-effort=high {suffix}" in out
    assert f"row bob: steer=off, unmentioned=all {suffix}" in out
    # each of the five has a line above, raw-log too, so bob's says every one (Codex round 4)
    first = out[: out.index(f"row bob: steer=off, unmentioned=all {suffix}")]
    assert "claude raw log: off (no raw stream recorded)" in first
    assert pc.raw_log_line("meta") == (  # never a promise an old release breaks (Codex round 5)
        "claude raw log: meta (ZAB_CLAUDE_RAW_LOG=meta: where the release reads it, each turn's "
        "raw stream, types and lengths)"
    )
    for start in ("multi_party: ", "unmentioned", "claude steer: ", "default efforts: "):
        assert any(line.startswith(start) for line in first), (start, first)
    alice, bob = runner.configs[ALICE], runner.configs[BOB]
    assert alice["bridge"]["multi_party"] is True and bob["bridge"]["multi_party"] is False
    assert alice["bridge"]["unmentioned"] == "last" and bob["bridge"]["unmentioned"] == "all"
    assert alice["bridge"]["service_env"]["ZAB_CLAUDE_RAW_LOG"] == "meta"
    assert "ZAB_CLAUDE_RAW_LOG" not in bob["bridge"]["service_env"]
    claude = {name: b for name, b in alice["backends"].items() if b.get("kind") == "claude"}
    effort = {name: b["defaults"]["effort"] for name, b in claude.items()}
    assert set(effort.values()) == {"high"}, alice["backends"]
    bobs = [b for b in bob["backends"].values() if b.get("kind") == "claude"]
    assert {b["defaults"]["effort"] for b in bobs} == {"medium"}
    assert {b["steer"] for b in bobs} == {False}


@pytest.mark.parametrize(
    ("words", "message"),
    [
        (["alice"], "takes SLUG:KEY=VALUE"),
        (["alice:steer"], "takes SLUG:KEY=VALUE"),
        (["alice:steer=maybe"], "takes SLUG:KEY=VALUE"),
        (["alice:idle-stop=30"], "takes SLUG:KEY=VALUE"),
        (["alice:raw-log=content"], "takes SLUG:KEY=VALUE"),
        (["carol:steer=off"], "'carol', which is not a selected row"),
        (["alice:steer=off", "ALICE:steer=on"], "gives alice's steer twice"),
    ],
)
def test_the_words_are_checked(words, message):
    with pytest.raises(ValueError, match=message):
        pc.row_settings(words, {"alice", "bob"})


def test_a_row_not_selected_is_refused(roster, out_dir, capsys):
    argv = ["--roster", str(roster), "--out-dir", str(out_dir), "--tag", "v0.1.0rc4"]
    argv += ["--only", "bob", "--row-setting", "alice:steer=off", "--dry-run"]
    assert pc.main(argv) == 2
    assert "refusing: --row-setting names 'alice', which is not a selected row" in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize("extra", [[], ["--tag", "v1.0.0", "--uninstall"]])
def test_it_needs_a_release(roster, extra, capsys):
    with pytest.raises(SystemExit):
        pc.main(["--roster", str(roster), *extra, "--row-setting", "alice:steer=off"])
    assert "--row-setting needs a release" in capsys.readouterr().err


def test_a_release_without_a_key_reads_a_rows_own_as_its_flag(tmp_path):
    """Multi-party and steering off are left out, as their flags are; steering on and
    `unmentioned`, named, are refused, as theirs are."""
    opts = pc.Options(tag="v0.2.2")
    lacks = dict.fromkeys(("multi-party", "steer", "unmentioned"), False)
    got = pc.row_options(opts, {"multi-party": "off", "steer": "off"}, lacks)
    assert (got.multi_party, got.claude_steer) == (None, None)
    for own in ({"steer": "on"}, {"unmentioned": "all"}):
        with pytest.raises(ValueError):
            pc.row_options(opts, own, lacks)
    has = dict.fromkeys(lacks, True)
    got = pc.row_options(opts, {"multi-party": "off", "steer": "on", "unmentioned": "all"}, has)
    assert (got.multi_party, got.claude_steer, got.unmentioned) == (False, True, "all")
    assert pc.row_options(opts, {}, has) == opts


@pytest.mark.parametrize(
    ("flag", "own", "code"),
    [
        ("--claude-steer", "alice:steer=off", 0),  # no row takes the flag's: nothing refused
        ("--unmentioned=all", "alice:unmentioned=last", 2),  # the row's own, named: refused
        ("--claude-steer", "alice:raw-log=meta", 2),  # alice takes the flag's: refused
    ],
)
def test_a_named_flag_is_refused_only_where_a_row_takes_it(
    roster, out_dir, monkeypatch, capsys, flag, own, code
):
    """Codex round 2: on a release without the key, a named `--claude-steer` or `--unmentioned`
    is refused when a selected row takes it, not when every row has its own."""
    monkeypatch.setattr(pc, "artifact_config", lambda wheel, tag, runner=None: CONFIG_WITHOUT)
    monkeypatch.setattr(pc, "subprocess_runner", FakeRunner())
    argv = ["--roster", str(roster), "--out-dir", str(out_dir), "--tag", "v0.1.0rc4", "--dry-run"]
    assert pc.main([*argv, "--only", "alice", flag, "--row-setting", own]) == code


def test_a_named_flag_one_row_takes_is_refused_though_another_has_its_own(
    roster, out_dir, monkeypatch, capsys
):
    """Two rows, alice with her own `steer`, bob without: bob takes `--claude-steer`, which a
    release without the key refuses (one row taking the flag is enough, never every row)."""
    monkeypatch.setattr(pc, "artifact_config", lambda wheel, tag, runner=None: CONFIG_WITHOUT)
    monkeypatch.setattr(pc, "subprocess_runner", FakeRunner())
    argv = ["--roster", str(roster), "--out-dir", str(out_dir), "--tag", "v0.1.0rc4", "--dry-run"]
    assert pc.main([*argv, "--claude-steer", "--row-setting", "alice:steer=off"]) == 2
    assert "--claude-steer: the release being installed has no" in capsys.readouterr().err


def test_a_release_is_read_once_however_many_rows(roster, out_dir, monkeypatch, capsys):
    """Codex round 2: what the release has is read once a run, never once a row."""
    reads = []
    real = pc.config_fields
    monkeypatch.setattr(pc, "config_fields", lambda *a, **k: reads.append(1) or real(*a, **k))
    monkeypatch.setattr(pc, "subprocess_runner", FakeRunner())
    argv = ["--roster", str(roster), "--out-dir", str(out_dir), "--tag", "v0.1.0rc4", "--dry-run"]
    assert pc.main(argv) == 0
    once = len(reads)
    reads.clear()
    for slug in ("alice", "bob"):
        argv += ["--row-setting", f"{slug}:multi-party=off", "--row-setting", f"{slug}:steer=on"]
        argv += ["--row-setting", f"{slug}:unmentioned=all"]
    assert pc.main(argv) == 0
    assert len(reads) == once


def test_a_rows_line_says_a_key_the_release_lacks(roster, out_dir, monkeypatch, capsys, tmp_path):
    """Codex round 1: the line reads the row's own as the release does, after the flags' lines:
    a multi-party the release lacks is absent, never `multi-party=on`."""
    monkeypatch.setattr(pc, "artifact_config", lambda wheel, tag, runner=None: CONFIG_WITHOUT)
    monkeypatch.setattr(pc, "subprocess_runner", FakeRunner())
    argv = ["--roster", str(roster), "--out-dir", str(out_dir), "--tag", "v0.1.0rc4", "--dry-run"]
    argv += ["--row-setting", "alice:multi-party=on", "--row-setting", "alice:raw-log=meta"]
    assert pc.main(argv) == 0
    out = capsys.readouterr().out.splitlines()
    line = "row alice: multi-party: absent from this release, raw-log=meta (its own; every "
    line += "other setting as the lines above)"
    assert line in out
    assert out.index(line) > out.index(pc.multi_party_line(None))

"""`push_config.py`'s look at a VM's free space (#1934, criterion 4): read with the owner check,
before anything is changed, and a row with too little fails there (`short_of_room`)."""

from __future__ import annotations

import dataclasses
import pathlib
import shutil
import subprocess

import agent_clis
import aws_common
import push_config as pc
import pytest

from zab.admin import autogrow

from .test_admin_push import (
    ALICE,
    ALICE_ROW,
    KH,
    READ,
    Checks,
    FakeRunner,
    _release_is_this_checkout,
    daemon_read,
    if_idle,
    out_dir,
    owner_stdout,
)

__all__ = ["_release_is_this_checkout", "out_dir"]  # the fixtures, used by name

PINS = agent_clis.Pins("0.177.3", "a" * 64, "2.1.311", "b" * 64)
CODEX = "/home/agent/.local/lib/codex-0.177.3/bin/codex"
CLAUDE = "/home/agent/.local/share/claude/versions/2.1.311"
OLD = "/home/agent/.local/share/claude/versions/2.1.283"


def rollout(out_dir, free_mb, clis=(CODEX, CLAUDE), *, spare="", **opts):
    """Alice's row on a VM that answers the owner check with `free_mb` (None: no `df`)."""
    df = [] if free_mb is None else ["  Avail", f" {free_mb * 1024 + 1023}"]
    owner = owner_stdout("alice", spare=spare) + "".join(f"{x}\n" for x in [*df, *clis])
    runner = FakeRunner(owners={ALICE: owner})
    given = {"tag": "v0.2.28", "agent_pins": PINS, "out_dir": out_dir, "known_hosts": KH}
    return pc.rollout_vm(ALICE_ROW, pc.Options(**given | opts), runner), runner


@pytest.mark.parametrize(
    ("free", "need", "answer"),
    [
        (99, 100, {}),  # only the release goes in
        (999, 1000, {"clis": (CODEX, OLD)}),  # Claude Code too
        (999, 1000, {"clis": (CODEX.replace("0.177.3", "0.169.1"), CLAUDE)}),  # Codex too
        (999, 1000, {"clis": (CLAUDE,)}),  # no `codex` there, or a link whose file is gone
        (999, 1000, {"clis": ()}),  # neither, or not read: more is asked, never less
        (99, 100, {"clis": (), "agent_pins": None}),  # a release without pins
    ],
)
def test_a_row_short_of_space_fails_and_changes_nothing(out_dir, free, need, answer):
    """And with just enough it goes on: the bound follows from what the row writes."""
    result, runner = rollout(out_dir, free, **answer)
    assert result.failures == [
        f"disk: {free} MB free, and this rollout needs {need} MB: nothing was changed on this VM"
    ]
    assert result.notes[-1] == (
        "disk: grow it (`!grow-disk alice NGB`) or free some space, then send "
        "`!rollout v0.2.28 alice` to its workshop's own bot"
    )
    assert len(runner.calls) == 1 and runner.remotes(ALICE) == [pc.OWNER_CMD]
    result, _ = rollout(out_dir, need, **answer)
    assert result.ok and not result.failures


def test_under_if_idle_the_command_has_it_too(out_dir):
    result, runner = rollout(out_dir, 5, if_idle=10)
    assert "`!rollout v0.2.28 alice if-idle`" in result.notes[-1] and not result.skipped
    assert runner.remotes(ALICE, holds=True) == [pc.OWNER_CMD]


def test_under_if_idle_a_vm_whose_codex_is_behind_is_skipped_for_it(out_dir):
    """No CLI goes in there (`codex_stays`), so their room isn't asked: the row says what to do."""
    behind = CODEX.replace(PINS.codex, "0.169.1")
    owner = owner_stdout("alice") + f"Avail\n{500 * 1024}\n{behind}\n{CLAUDE}\n"
    runner = Checks(owners={ALICE: owner}, answers={READ: daemon_read(behind)})
    result = if_idle(out_dir, runner, agent_pins=PINS)
    assert "use !rollout without if-idle" in result.skipped and not result.failures


def test_under_if_idle_an_unseen_codex_may_be_installed(out_dir):
    """Its link to the pin's path, whose file is gone: `readlink -f`, which `codex_stays` goes by,
    names that path, so the row isn't skipped, and the CLIs' step downloads Codex."""
    answers = {READ: daemon_read(CODEX)}
    for free, short in ((999, True), (1000, False)):
        owner = owner_stdout("alice") + f"Avail\n{free * 1024}\n{CLAUDE}\n"
        result = if_idle(out_dir, Checks(owners={ALICE: owner}, answers=answers), agent_pins=PINS)
        assert not result.skipped and result.ok is not short
        assert any("needs 1000 MB" in f for f in result.failures) is short


def test_a_spare_short_of_space_stays_a_spare(out_dir):
    """Its record isn't rewritten; `!rollout` would refuse it, so no such command is named."""
    result, runner = rollout(out_dir, 5, spare="zab-spare-1", adopt_spares=frozenset({"alice"}))
    assert "free, and this rollout needs" in result.failures[0] and not result.adopted
    assert "!rollout" not in result.notes[-1] and "§7.2" in result.notes[-1]
    assert runner.remotes(ALICE, holds=True) == [pc.OWNER_CMD]


def test_a_vm_whose_space_isnt_read_isnt_refused(out_dir):
    result, _ = rollout(out_dir, None, clis=(OLD,))
    assert result.ok and not result.failures


def test_a_disk_grows_by_itself_long_before_a_rollout_refuses_it():
    """The smallest disk, at the use from which automatic growth takes it (#998)."""
    free = aws_common.ROOT_GB * 1024 * (100 - autogrow.THRESHOLD) / 100
    assert pc.ROOM_MB < pc.ROOM_CLIS_MB < free / 5


def test_the_owner_check_reads_space_and_links(tmp_path):
    """The command itself, its `/home/agent` this test's and `sudo` a stand-in, which alone can
    look into that home, as on a VM; where neither can be read it still succeeds, which
    `adopt_spare.py`'s reader of the record asks for."""
    home, stand_in = tmp_path / "agent", tmp_path / "bin/sudo"
    stand_in.parent.mkdir()
    stand_in.write_text(f'#!/bin/sh\nchmod 700 {home}\nexec "$@"\n')
    stand_in.chmod(0o755)

    def read() -> pc.VmOwner:
        done = subprocess.run(  # noqa: S603
            ["/bin/bash", "-c", pc.OWNER_CMD.replace(pc.AGENT_HOME, str(home))],
            env={"PATH": f"{stand_in.parent}:/usr/bin:/bin"}, capture_output=True, text=True,
            timeout=30, check=True,
        )  # fmt: skip
        assert not done.stderr
        return pc.parse_owner(done.stdout)

    none = read()
    assert none.hostname and none.free_mb is None and not none.clis
    for link, target in ((pc.CODEX_BINARY, CODEX), (pc.CLAUDE_BINARY, CLAUDE)):
        at, to = (pathlib.Path(p.replace(pc.AGENT_HOME, str(home))) for p in (link, target))
        at.parent.mkdir(parents=True, exist_ok=True)
        to.parent.mkdir(parents=True)
        to.touch()
        at.symlink_to(to)
    home.chmod(0o600)
    try:
        got = read()
    finally:
        home.chmod(0o700)  # for pytest's own cleanup
    assert got.clis == {p.replace(pc.AGENT_HOME, str(home)) for p in (CODEX, CLAUDE)}
    assert got.free_mb == pytest.approx(shutil.disk_usage(home).free / 2**20, rel=0.2)
    assert dataclasses.replace(got, free_mb=None, clis=frozenset()) == none
    to.unlink()  # Claude Code's file gone, its link left: not a CLI that is there
    assert read().clis == {CODEX.replace(pc.AGENT_HOME, str(home))}

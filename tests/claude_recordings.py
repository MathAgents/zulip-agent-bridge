"""Where the recorded Claude Code fixtures are (SPEC §15.2; docs/testing/claude-fixtures.md):
one version for every test, and a scenario's name for each recording a test reads (#1291)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent / "fixtures" / "claude"
#: The version whose recordings the tests read. A new set moves this line alone.
RECORDED = "2.1.311"
#: The model of those recordings, as Claude Code names it: what `haiku` was at that version.
MODEL = "claude-haiku-5-5"
#: Scenarios read at another version, whatever `RECORDED` is, each with its reason.
KEPT = {
    # not one of the recorder's: a denial by Claude Code's own rule for `rm`, trimmed by hand,
    # which pins how a reason is cut from the denied call's result (#677)
    "denial_reason": "2.1.283",
}
#: `RECORDED`'s directory: its `help.txt`, and the tests over every recording in it
FIXTURES = ROOT / RECORDED


def recording(scenario: str, version: str = "") -> Path:
    """The recording of `scenario`, at `version` for a test that is about that version. A
    session's transcript is `transcripts/<name>`."""
    return ROOT / (version or KEPT.get(scenario, RECORDED)) / f"{scenario}.jsonl"

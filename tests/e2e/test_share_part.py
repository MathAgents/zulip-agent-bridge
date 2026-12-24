"""Scenario 9's `zab share --list` (#775), offline: the fixed script finds the topic's worktree
by the shared file and runs the installed zab there, against a fake zab and a fake VM that runs
the command here, so that its code is exercised before a live run."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from e2e import test_scenarios_features as features
from e2e.harness import installed

SHA = "0123456789abcdef0123456789abcdef01234567"
TOKEN = "abcdabcdabcdabcdabcdabcdabcdabcd"  # noqa: S105 - a test token, low entropy for the export scan
LIVE = f"https://files.example.org/zab-test/live/{TOKEN}/dash-1.html"
#: a live link first (#1109), as `zab share --list` prints it, then a share
LISTING = (
    f"live dash · 2026-11-03T12:00:00+00:00 · dash-1.html · {LIVE}\n"
    f"20261103-120000-0a1b2c3d · 2026-11-03T12:00:00+00:00 · shared-1.md · "
    f"https://files.example.org/zab-test/{SHA}/shared-1.md"
)


class Vm:
    """Runs a command here, without the `sudo -u agent` of `as_agent`."""

    def run(self, argv, check=True, timeout=120):
        prefix = features.as_agent()
        assert argv[: len(prefix)] == prefix, argv
        command = argv[len(prefix) :]  # the scenario's fixed script, and the test's paths
        res = subprocess.run(command, capture_output=True, text=True, timeout=30)  # noqa: S603
        return SimpleNamespace(ok=res.returncode == 0, stdout=res.stdout, stderr=res.stderr)


@pytest.fixture
def checkout(tmp_path, monkeypatch) -> Path:
    """A checkout with two topic worktrees, and a fake zab that records where it ran and with
    what, then prints `LISTING` (or fails, given `$FAIL` in its directory)."""
    repo = tmp_path / "zab-test"
    for tree in ("e2e-9-other-1a2b3c", "e2e-9-share-4d5e6f"):
        (repo / ".zab" / "worktrees" / tree).mkdir(parents=True)
    zab = tmp_path / "zab"
    zab.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$PWD" "$*" > "{tmp_path}/ran"\n'
        f'if [ -e "{tmp_path}/FAIL" ]; then echo "zab share: no" >&2; exit 2; fi\n'
        f"echo '{LISTING}'\n"
    )
    zab.chmod(0o755)
    monkeypatch.setattr(features, "ZAB", str(zab))
    monkeypatch.setattr(features, "work", lambda rig: str(repo))
    return repo


def ran(checkout: Path) -> list[str]:
    return (checkout.parent / "ran").read_text().splitlines()


def test_the_listing_runs_in_the_worktree_that_holds_the_file(checkout):
    tree = checkout / ".zab" / "worktrees" / "e2e-9-share-4d5e6f"
    (tree / "shared-1.md").write_text("SHARED-1\n")
    assert features.shares_listed(Vm(), SimpleNamespace(), "shared-1.md") == {SHA: "shared-1.md"}
    assert ran(checkout) == [str(tree), "share --list"]


def test_the_listing_runs_in_the_checkout_that_holds_the_file(checkout):
    """A topic in shared mode works in the checkout itself."""
    (checkout / "shared-1.md").write_text("SHARED-1\n")
    assert features.shares_listed(Vm(), SimpleNamespace(), "shared-1.md") == {SHA: "shared-1.md"}
    assert ran(checkout) == [str(checkout), "share --list"]


def test_no_file_or_a_failed_listing_fails_the_scenario(checkout):
    with pytest.raises(AssertionError, match="neither the checkout nor a worktree"):
        features.shares_listed(Vm(), SimpleNamespace(), "shared-1.md")
    (checkout / "shared-1.md").write_text("SHARED-1\n")
    (checkout.parent / "FAIL").write_text("")
    with pytest.raises(AssertionError, match="zab share --list failed: zab share: no"):
        features.shares_listed(Vm(), SimpleNamespace(), "shared-1.md")


def test_the_live_links_are_read_from_the_same_listing(checkout):
    """#1109's part of scenario 9 reads the live links where the topic made the page."""
    tree = checkout / ".zab" / "worktrees" / "e2e-9-share-4d5e6f"
    (tree / "dash-1.html").write_text("VERSION-1\n")
    assert features.lives_listed(Vm(), SimpleNamespace(), "dash-1.html") == {"dash": LIVE}
    assert ran(checkout) == [str(tree), "share --list"]


BASE = "https://files.example.org"
SNAPSHOT = f"{BASE}/zab-test/{SHA}/dash-1.html"


def link(url: str, text: str, *, title: bool = False) -> str:
    """A link as Zulip renders it."""
    return f'<a href="{url}"' + (f' title="{url}"' if title else "") + f">{text}</a>"


@pytest.mark.parametrize(
    ("rendered", "passes"),
    [
        (f"<p>I made {link(LIVE, 'dash-1.html')}, a live link to dash-1.html.</p>", True),
        (f"<p>Your live link: {link(LIVE, 'dash-1.html', title=True)}.</p>", True),
        (f"<p>I created {link(SNAPSHOT, 'dash-1.html')} and shared it: "
         f"{link(LIVE, 'dash-1.html')}</p>", False),
        (f"<p>I created dash-1.html and shared it:</p>\n<p><strong>{LIVE}</strong></p>",
         False),  # Dec 4's: no link at all
        (f"<p><code>[dash-1.html]({LIVE})</code>, and {link(SNAPSHOT, 'dash-1.html')}</p>",
         False),  # code isn't a link
        (f"<p>Your live link: {link(LIVE, LIVE)} (or {link(LIVE, 'dash-1.html')})</p>",
         False),  # linked by Zulip on its own: no markdown link
        (f"<p>{link(LIVE, f'Dashboard →{BASE}/old copy')}</p>", True),  # a URL in its label
        (f"<p>{link('http://example.org', f'See →{SNAPSHOT} here')} "
         f"{link(LIVE, 'dash-1.html')}</p>", True),  # another host's link first
        ("<p>Done.</p>", False),
        (f"<p>{link(LIVE, ' ')}</p>", False),  # no visible label (Codex on #1253)
        (f"<p>{link(LIVE + '?a=1&amp;b=2', 'dash-1.html')}</p>", False),  # another URL
    ],
)  # fmt: skip
def test_the_live_link_must_be_the_answers_first_link_to_click(rendered, passes):
    """#1180: scenario 9's check of the answer, on Zulip's own rendering of it (#1223): the
    live link, with a label, is its first link to the file server."""
    if passes:
        features.clickable(rendered, BASE, LIVE)
    else:
        with pytest.raises(AssertionError):
            features.clickable(rendered, BASE, LIVE)


def test_the_live_links_check_runs_where_the_instructions_ask_for_it():
    """Codex on #1192: the check runs only where the installed instructions have #1180's
    bullet; a VM of an earlier release still runs the rest of the scenario."""
    shipped = (Path(features.__file__).resolve().parents[2] / "workshop" / "ami" / "files"
               / "agent-instructions.md").read_text()  # fmt: skip
    before = re.sub(r"^- In an answer that gives a share link.*?(?=^- )", "", shipped,
                    flags=re.S | re.M)  # fmt: skip
    assert before != shipped and installed.SHARE_LINK_CLICKED.search(shipped)
    assert not installed.SHARE_LINK_CLICKED.search(before)


def test_the_narrow_parts_answer_is_the_answer_never_its_diff_message():
    """Codex on #1604: scenario 9's narrow part takes its link, and the revocation's reply,
    from the turn's answer, never from its diff message, which links the same files."""
    pattern = features.answer_itself(re.escape("page-1/index.html"))
    diff = (
        "Changes: 1 file (+1 -0), 1 new\n````spoiler Details\n"
        "- [`page-1/index.html`](https://files.example.org/zab-test/0/page-1/index.html) new\n````"
    )
    said = "Done: [page-1/index.html](https://files.example.org/zab-test/0/page-1/index.html)"
    assert re.search(pattern, said, re.S) and not re.search(pattern, diff, re.S)
    assert re.search(features.answer(re.escape("page-1/index.html")), diff, re.S)  # before

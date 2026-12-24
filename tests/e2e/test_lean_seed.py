"""Scenario 8's committed Lean project (offline, #1542): the one on the VM's own pins is chosen,
and one is seeded per manifest, by the scenario's own shell run on a real checkout."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from e2e import test_scenarios_features as features
from e2e.harness import report
from e2e.harness.vm import Result

LAKEFILE = (
    'name = "workspace"\ndefaultTargets = ["Workspace"]\n\n[[lean_lib]]\nname = "Workspace"\n'
)
MANIFEST = b'{"packages": "%s"}\n'
SCRIPTS = {"PINNED_PROJECT": features.PINNED_PROJECT, "SEED": features.SEED}


class Vm:
    """Runs what `as_agent` wraps, here."""

    def run(self, argv, check=True, timeout=60):
        inner = argv[argv.index(features.AGENT_PATH) + 1 :]
        run = subprocess.run(inner, capture_output=True, text=True, timeout=timeout)  # noqa: S603
        assert run.returncode == 0 or not check, run.stderr
        return Result(run.returncode, run.stdout, run.stderr)


def git(cwd: Path, *args: str) -> str:
    argv = ["git", "-C", str(cwd), *args]
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout  # noqa: S603


@pytest.fixture
def checkout(tmp_path, monkeypatch) -> Path:
    config = tmp_path / "gitconfig"
    config.write_text("[user]\n\tname = t\n\temail = t@t\n[init]\n\tdefaultBranch = main\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    git(tmp_path, "init", "-q", "--bare", "origin.git")
    git(tmp_path, "clone", "-q", "origin.git", "repo")
    git(tmp_path / "repo", "commit", "-q", "--allow-empty", "-m", "start")
    return tmp_path / "repo"


def boot(tmp_path: Path, monkeypatch, tag: str, manifest: bytes | None = None) -> Path:
    """A VM whose image has Lean `tag`: its ~/lean/workspace."""
    ws = tmp_path / f"ws-{tag}"
    ws.mkdir(exist_ok=True)
    (ws / "lean-toolchain").write_text(f"leanprover/lean4:{tag}\n")
    (ws / "lake-manifest.json").write_bytes(manifest or MANIFEST % tag.encode())
    (ws / "lakefile.toml").write_text(LAKEFILE)
    for name, script in SCRIPTS.items():
        assert "ws=/home/agent/lean/workspace" in script
        moved = script.replace("/home/agent/lean/workspace", str(ws))
        monkeypatch.setattr(features, name, moved)
    return ws


def choose(checkout: Path) -> tuple[str, list[str]]:
    """The project the scenario builds in `checkout`, and its notes."""
    scenario = report.ScenarioResult(8, "Lean (#205)")
    found = features.committed_project(Vm(), scenario, "o/r", str(checkout))
    return found, scenario.notes


def test_each_lean_version_gets_its_own_committed_project(tmp_path, checkout, monkeypatch):
    """`e2e-lean/`, seeded on v4.34.1 before #1542, serves a v4.34.1 VM as it did; a v4.36.0 VM
    gets one of its own, once, and each VM then finds its own."""

    def project() -> tuple[str, list[str]]:
        return choose(checkout)

    ws = boot(tmp_path, monkeypatch, "v4.34.1")
    old = checkout / "e2e-lean"
    old.mkdir()
    for name in ("lean-toolchain", "lake-manifest.json", "lakefile.toml"):
        (old / name).write_text((ws / name).read_text())
    git(checkout, "add", "-A")
    git(checkout, "commit", "-q", "-m", "seeded before")
    assert project() == ("e2e-lean", [])

    boot(tmp_path, monkeypatch, "v4.36.0")
    new = f"e2e-lean-{hashlib.sha256(MANIFEST % b'v4.36.0').hexdigest()[:12]}"
    assert project() == (new, [f"seeded {new}/ (Lean v4.36.0) on main of o/r"])
    pushed = git(tmp_path / "origin.git", "ls-tree", "-r", "--name-only", "main").split()
    assert [p.split("/")[1] for p in pushed if p.startswith(f"{new}/")] == [
        "E2eLean.lean",
        "lake-manifest.json",
        "lakefile.toml",
        "lean-toolchain",
    ]
    lakefile = (checkout / new / "lakefile.toml").read_text()
    assert lakefile.startswith('defaultTargets = ["E2eLean"]\nname = "workspace"\n')
    assert project() == (new, [])
    boot(tmp_path, monkeypatch, "v4.34.1")
    assert project() == ("e2e-lean", [])

    # the same Lean with another Mathlib: a directory of its own, and the older one stays
    boot(tmp_path, monkeypatch, "v4.36.0", b'{"packages": "another"}\n')
    other, notes = project()
    assert other not in (new, "e2e-lean") and notes
    assert project() == (other, []) and git(checkout, "status", "--porcelain") == ""
    boot(tmp_path, monkeypatch, "v4.36.0")
    assert project() == (new, [])


def test_a_seed_is_never_written_over_what_is_there(tmp_path, checkout, monkeypatch):
    """A directory of the seed's name that isn't on the VM's pins, here a link, stops the
    scenario; nothing is written in it."""
    boot(tmp_path, monkeypatch, "v4.36.0")
    name = f"e2e-lean-{hashlib.sha256(MANIFEST % b'v4.36.0').hexdigest()[:12]}"
    (tmp_path / "outside").mkdir()
    (checkout / name).symlink_to(tmp_path / "outside")
    scenario = report.ScenarioResult(8, "Lean (#205)")
    with pytest.raises(AssertionError, match=r"could not commit and push.*File exists"):
        features.committed_project(Vm(), scenario, "o/r", str(checkout))
    assert not list((tmp_path / "outside").iterdir())


@pytest.mark.parametrize("where", [".", "analysis/lean"])
def test_the_project_is_chosen_by_the_commit_a_topic_starts_from(
    tmp_path, checkout, monkeypatch, where
):
    """#1542: a new topic's worktree starts from HEAD, so an edit by hand in the VM's checkout
    neither hides a committed project nor makes one, at the repository's root or below it."""
    ws = boot(tmp_path, monkeypatch, "v4.36.0")
    project = checkout / where
    project.mkdir(parents=True, exist_ok=True)
    for name in ("lean-toolchain", "lake-manifest.json", "lakefile.toml"):
        (project / name).write_text((ws / name).read_text())
    git(checkout, "add", "-A")
    git(checkout, "commit", "-q", "-m", "a project")
    (project / "lean-toolchain").write_text("leanprover/lean4:v4.37.0\n")
    assert choose(checkout) == (where, [])

    # a VM on what the edit says: the commit isn't, so it gets a seed
    boot(tmp_path, monkeypatch, "v4.37.0", (ws / "lake-manifest.json").read_bytes())
    seeded, notes = choose(checkout)
    assert seeded.startswith("e2e-lean-") and notes == [
        f"seeded {seeded}/ (Lean v4.37.0) on main of o/r"
    ]


def test_a_seed_that_fails_before_its_commit_leaves_nothing(tmp_path, checkout, monkeypatch):
    """#1542: a commit refused (here by a hook) left an untracked directory, at which every later
    run stopped. Now the checkout is as it was, and the next run seeds."""
    boot(tmp_path, monkeypatch, "v4.36.0")
    hook = checkout / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho 'no commit today' >&2\nexit 1\n")
    hook.chmod(0o755)
    before = sorted(checkout.iterdir())
    with pytest.raises(AssertionError, match=r"could not commit and push.*no commit today"):
        choose(checkout)
    assert git(checkout, "status", "--porcelain") == "" and sorted(checkout.iterdir()) == before
    hook.unlink()
    seeded, notes = choose(checkout)
    assert notes and (checkout / seeded / "E2eLean.lean").is_file()


def test_a_seed_leaves_what_is_staged_under_its_name(tmp_path, checkout, monkeypatch):
    """Codex round 1 on #1745: a file staged there, and gone from the disk, let `mkdir` through,
    and the clean-up of a failed seed would have taken it from the index."""
    boot(tmp_path, monkeypatch, "v4.36.0")
    name = choose(checkout)[0]  # the directory's name, on a VM like this one
    git(checkout, "reset", "-q", "--hard", "HEAD~1")
    (checkout / name).mkdir()
    (checkout / name / "Mine.lean").write_text("theorem mine : True := trivial\n")
    git(checkout, "add", "-A")
    (checkout / name / "Mine.lean").unlink()
    (checkout / name).rmdir()
    with pytest.raises(AssertionError, match="is in git's index"):
        choose(checkout)
    assert git(checkout, "show", f":{name}/Mine.lean").startswith("theorem mine")
    assert not (checkout / name).exists()

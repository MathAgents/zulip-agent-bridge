"""Turn snapshots for refserve (SPEC §10.7, rc6, issue #36): what goes in, what stays out, and
that the branch, the index and the working tree are untouched."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import uuid
from pathlib import Path

import pytest

from zab.core.types import CommandResult
from zab.workspace import git as g
from zab.workspace.local import LocalWorkspace
from zab.workspace.manager import LocalWorkspaceManager

from .conftest import make_repo, real, run_git


def tree(repo: Path, sha: str) -> set[str]:
    return set(run_git(repo, "ls-tree", "-r", "--name-only", sha).splitlines())


def everything(repo: Path) -> list[str]:
    """Every entry at the top of the working tree, `.git` but, as the canonical paths that a
    message links (#1596): each directory brings its files, so the whole selection is linked."""
    top = real(repo)
    return [os.path.join(top, name) for name in os.listdir(repo) if name != ".git"]


def linking(repo: Path, *paths: str) -> list[str]:
    """`paths`, relative to the repository, as the canonical paths a message links."""
    return [os.path.join(real(repo), path) for path in paths]


def state(repo: Path) -> tuple[str, str, str, str]:
    """HEAD, the staged entries, the porcelain status and the stash list."""
    return (
        run_git(repo, "rev-parse", "HEAD"),
        run_git(repo, "ls-files", "--stage"),
        run_git(repo, "status", "--porcelain", "--untracked-files=all"),
        run_git(repo, "stash", "list"),
    )


async def test_the_snapshot_holds_the_working_tree_minus_secrets_and_big_files(repo: Path):
    (repo / ".gitignore").write_text("build/\n")
    (repo / ".env").write_text("TOKEN=decoy\n")  # tracked by mistake: still left out
    (repo / "gone.txt").write_text("bye\n")
    (repo / "keep.lean").write_text("theorem old : True := trivial\n")
    run_git(repo, "add", ".gitignore", ".env", "gone.txt", "keep.lean")
    run_git(repo, "commit", "-q", "-m", "more")
    head = run_git(repo, "rev-parse", "HEAD")
    # the turn's work, none of it staged or committed
    (repo / "keep.lean").write_text("theorem new : True := trivial\n")
    (repo / "gone.txt").unlink()
    (repo / "report").mkdir()
    (repo / "report" / "index.html").write_text("<h1>result</h1>\n")
    (repo / "report" / "style.css").write_text("h1 { color: navy }\n")
    (repo / "build").mkdir()
    (repo / "build" / "out.bin").write_bytes(b"ignored")
    (repo / "big.dat").write_bytes(b"x" * 2048)  # over the test's 1 KiB cap
    (repo / "id_rsa").write_text("decoy key\n")  # denylisted name, untracked
    (repo / "secret-source.txt").write_text("decoy credential\n")
    os.link(repo / "secret-source.txt", repo / "innocent.txt")  # a second hard link
    os.symlink("keep.lean", repo / "alias.lean")
    (repo / "staged.txt").write_text("in the real index only\n")
    run_git(repo, "add", "staged.txt")  # the participant staged it: the snapshot has it too
    before = state(repo)
    ws = LocalWorkspace(str(repo))
    # every path linked (#1596): the selection's rules still leave the same ones out
    sha = await g.snapshot_commit(ws, "7/42", linked=everything(repo), file_cap=1024)
    assert sha is not None and len(sha) == 40
    assert state(repo) == before  # branch, index, working tree and stash untouched
    assert run_git(repo, "rev-parse", "refs/zab/turns/7/42") == sha
    # no parent (codex on #133): a push carries no unpublished history; the base is named
    assert run_git(repo, "rev-list", "--parents", "-n", "1", sha) == sha
    assert head in run_git(repo, "log", "-1", "--format=%B", sha)
    files = tree(repo, sha)
    assert {
        "README.md",
        ".gitignore",
        "keep.lean",
        "report/index.html",
        "report/style.css",
    } <= files
    assert {"staged.txt", "alias.lean"} <= files
    assert run_git(repo, "show", f"{sha}:keep.lean") == "theorem new : True := trivial"
    for left_out in (".env", "gone.txt", "build/out.bin", "big.dat", "id_rsa", "innocent.txt"):
        assert left_out not in files, left_out
    assert "secret-source.txt" not in files  # also two links (the same inode)
    assert (
        run_git(repo, "cat-file", "-p", f"{sha}:alias.lean") == "keep.lean"
    )  # a link, as git stores it


async def test_the_total_budget_and_a_repository_without_commits(tmp_path: Path):
    repo = tmp_path / "fresh"
    repo.mkdir()
    run_git(repo, "init", "-q")
    for i in range(5):
        (repo / f"f{i}.txt").write_bytes(b"y" * 400)
    sha = await g.snapshot_commit(
        LocalWorkspace(str(repo)), "1/1", linked=everything(repo), file_cap=1024, total_cap=1000
    )
    assert sha is not None
    assert len(tree(repo, sha)) == 2  # 400 + 400 fit the 1000-byte budget, the third does not
    assert run_git(repo, "rev-list", "--parents", "-n", "1", sha) == sha  # no parent


SESSION = str(uuid.UUID("d41a70c0-ee01-40fe-8692-a0491855d7ac"))  # as core/creation.py makes


async def test_newly_staged_files_count_as_tracked(repo: Path):
    """codex P2 on #133: the temporary index starts from HEAD, so files staged in the real index
    looked untracked; one force-added past .gitignore, or over the cap, was dropped."""
    (repo / ".gitignore").write_text("*.html\n")
    run_git(repo, "add", ".gitignore")
    run_git(repo, "commit", "-q", "-m", "ignore html")
    (repo / "report.html").write_text("<h1>staged on purpose</h1>\n")
    (repo / "data.bin").write_bytes(b"z" * 4096)  # over the test's 1 KiB cap for untracked files
    (repo / "id_ed25519").write_text("decoy\n")  # staged, but denylisted: still left out
    run_git(repo, "add", "-f", "report.html", "data.bin", "id_ed25519")
    (repo / "loose.bin").write_bytes(b"z" * 4096)  # untracked and over the cap: left out
    sha = await g.snapshot_commit(
        LocalWorkspace(str(repo)), f"{SESSION}/8", linked=everything(repo), file_cap=1024
    )
    files = tree(repo, sha)
    assert {"report.html", "data.bin"} <= files
    assert "id_ed25519" not in files and "loose.bin" not in files


async def test_a_changed_tracked_file_with_a_second_hard_link_leaves_the_snapshot(repo: Path):
    """codex P2 on #133: skipping `add -u` for it left HEAD's version in the snapshot."""
    (repo / "notes.txt").write_text("committed\n")
    run_git(repo, "add", "notes.txt")
    run_git(repo, "commit", "-q", "-m", "notes")
    (repo / "notes.txt").write_text("changed, and hard-linked\n")
    os.link(repo / "notes.txt", repo / "elsewhere.txt")
    sha = await g.snapshot_commit(
        LocalWorkspace(str(repo)), f"{SESSION}/11", linked=everything(repo)
    )
    files = tree(repo, sha)
    assert "notes.txt" not in files and "elsewhere.txt" not in files
    assert "README.md" in files


def look_alikes(top: bytes) -> None:
    """`\\xff/.env` and `\\ufffd/.env` (as bytes: not valid UTF-8, and its replacement)."""
    for directory in (b"\xff", "\ufffd".encode()):
        os.mkdir(top + b"/" + directory)
        Path(os.fsdecode(top + b"/" + directory + b"/.env")).write_text("TOKEN=decoy\n")


async def test_a_denylisted_name_that_does_not_round_trip_through_utf8_fails_closed(repo: Path):
    """codex P1 on #133 (after merge): `\\xff/.env` and `\\ufffd/.env` both decode to
    `\ufffd/.env`, so the removal pathspec matched only the second and the first, a credential,
    stayed in the pushed snapshot. Now nothing is published."""
    look_alikes(os.fsencode(repo))
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "two look-alike directories")
    ws = LocalWorkspace(str(repo))
    assert await g.snapshot_commit(ws, f"{SESSION}/13", linked=everything(repo)) is None
    assert run_git(repo, "for-each-ref", "refs/zab") == ""


async def test_names_are_session_ids_and_turn_rows_and_non_repositories_give_none(tmp_path):
    """PM's blocker on #133: session ids are UUIDs, so `<uuid>/<turn>` must pass."""
    repo = make_repo(tmp_path / "r")
    ws = LocalWorkspace(str(repo))
    readme = linking(repo, "README.md")
    assert await g.snapshot_commit(ws, f"{SESSION}/17", linked=readme) is not None
    assert await g.snapshot_commit(ws, f"{uuid.uuid4()}/1", linked=readme) is not None
    for bad in ("1", "a/b", "1/2/3", "../1", "1:2", "1/2\n", "-x/1", f"{SESSION}/x", "/1"):
        assert await g.snapshot_commit(ws, bad, linked=readme) is None
        assert await g.publish_snapshot(ws, bad, github_owner="MathAgents", linked=readme) is None
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "a.txt").write_text("not in a repository\n")
    assert (
        await g.snapshot_commit(LocalWorkspace(str(plain)), "1/2", linked=everything(plain)) is None
    )


def github_checkout(
    tmp_path: Path, fake_github, origin: str = "git@github.com-alice:MathAgents/alice.git"
):
    """A checkout whose origin is the `zab setup-repo` alias URL, served by `fake_github`
    (MathAgents/alice.git), with main already there."""
    repo = make_repo(tmp_path / "alice")
    bare = fake_github("MathAgents/alice.git")
    run_git(repo, "remote", "add", "origin", origin)
    run_git(repo, "push", "-q", str(bare), "main")
    return repo, bare


async def test_the_manager_commits_and_pushes_a_uuid_named_ref_and_no_branch(
    tmp_path: Path, fake_github
):
    """Through the real LocalWorkspaceManager and a real repository (PM on #133): the ref is
    pushed under its own name, the remote's branches stay as they were."""
    repo, bare = github_checkout(tmp_path, fake_github)
    branches = run_git(bare, "for-each-ref", "refs/heads")
    manager = LocalWorkspaceManager()
    ws = LocalWorkspace(str(repo))
    (repo / "notes.md").write_text("a result\n")
    first = await manager.publish_snapshot(
        ws, f"{SESSION}/1", github_owner="mathagents", linked=everything(repo)
    )
    (repo / "README.md").write_text("changed\n")
    second = await manager.publish_snapshot(
        ws, f"{SESSION}/2", github_owner="MathAgents", linked=everything(repo)
    )
    assert first and second and first.sha != second.sha
    assert first.repo == second.repo == "alice"
    assert run_git(repo, "show", f"{first.sha}:README.md") == "hello"
    assert run_git(repo, "show", f"{second.sha}:README.md") == "changed"
    pushed = run_git(bare, "for-each-ref", "--format=%(objectname) %(refname)", "refs/zab")
    assert pushed.splitlines() == [
        f"{first.sha} refs/zab/turns/{SESSION}/1",
        f"{second.sha} refs/zab/turns/{SESSION}/2",
    ]
    assert run_git(bare, "for-each-ref", "refs/heads") == branches  # no branch pushed
    assert "notes.md" in run_git(bare, "ls-tree", "--name-only", first.sha)


async def test_a_name_is_published_once_so_retries_keep_their_links(
    tmp_path: Path, fake_github, monkeypatch
):
    """Codex review on #134: a completion retried after posting part of the answer must not
    move the ref (the posted links would point to a commit that is no longer a ref tip). #1596:
    the same commit whatever the retry links, another file than the first try's included; and
    #1606 item 3: the retry pushes nothing."""
    repo, bare = github_checkout(tmp_path, fake_github)
    ws = LocalWorkspace(str(repo))
    (repo / "notes.md").write_text("the first try's\n")
    first = await g.publish_snapshot(
        ws, f"{SESSION}/9", github_owner="MathAgents", linked=linking(repo, "notes.md")
    )
    (repo / "README.md").write_text("changed after the first attempt\n")
    ran, run = [], LocalWorkspace.run

    async def recorded(self, argv, **kw):
        ran.extend(argv)
        return await run(self, argv, **kw)

    monkeypatch.setattr(LocalWorkspace, "run", recorded)
    again = await g.publish_snapshot(
        ws, f"{SESSION}/9", github_owner="MathAgents", linked=linking(repo, "README.md")
    )
    assert first and again == first and tree(repo, first.sha) == {"notes.md"}
    assert "ls-remote" in ran and "push" not in ran
    assert run_git(bare, "rev-parse", f"refs/zab/turns/{SESSION}/9") == first.sha
    later = await g.publish_snapshot(
        ws, f"{SESSION}/10", github_owner="MathAgents", linked=everything(repo)
    )
    assert later and later.sha != first.sha  # the next turn snapshots anew


async def test_a_retry_whose_ref_github_no_longer_has_publishes_nothing(
    tmp_path: Path, fake_github, caplog
):
    """#1606 item 3 (Codex round 4 on #1605): a revocation run on another VM deletes the ref on
    GitHub, not this checkout's, and a completion retried here pushed the revoked commit again,
    so that its links opened again. The retry can't tell that from a first push that never
    landed: it publishes nothing, no new commit either, and the ref here stays, so that the next
    retry finds the same."""
    repo, bare = github_checkout(tmp_path, fake_github)
    ws, name = LocalWorkspace(str(repo)), f"{SESSION}/9"
    ref, linked = f"refs/zab/turns/{name}", linking(repo, "README.md")
    first = await g.publish_snapshot(ws, name, github_owner="MathAgents", linked=linked)
    run_git(bare, "update-ref", "-d", ref)  # `zab share --revoke`, on another VM
    for _ in range(2):
        again = await g.publish_snapshot(ws, name, github_owner="MathAgents", linked=linked)
        assert first and again is None
        assert run_git(bare, "for-each-ref", "refs/zab") == ""
        assert run_git(repo, "rev-parse", ref) == first.sha
    assert "GitHub doesn't have it at this commit" in caplog.text


async def test_a_retry_that_cant_tell_or_finds_another_commit_publishes_nothing(
    tmp_path: Path, fake_github, caplog
):
    """#1606 item 3: GitHub has another commit at the ref, which stays, or can't be read: no
    snapshot, and the ref here is kept."""
    repo, bare = github_checkout(tmp_path, fake_github)
    ws, name = LocalWorkspace(str(repo)), f"{SESSION}/9"
    ref, linked = f"refs/zab/turns/{name}", linking(repo, "README.md")
    first = await g.publish_snapshot(ws, name, github_owner="MathAgents", linked=linked)
    main = run_git(bare, "rev-parse", "main")
    run_git(bare, "update-ref", ref, main)
    assert await g.publish_snapshot(ws, name, github_owner="MathAgents", linked=linked) is None
    assert first and run_git(bare, "rev-parse", ref) == main
    bare.rename(bare.with_name("away.git"))
    assert await g.publish_snapshot(ws, name, github_owner="MathAgents", linked=linked) is None
    assert "GitHub can't be read" in caplog.text and run_git(repo, "rev-parse", ref) == first.sha


@pytest.mark.parametrize("times", [1, 2, 3])
async def test_a_retry_whose_ref_here_cant_be_read_publishes_nothing(
    tmp_path: Path, fake_github, monkeypatch, times
):
    """Codex rounds 1 and 3 on #1641: a failed read of the ref here was taken for no ref, so
    GitHub wasn't asked, and `snapshot_commit`, reading it a moment later, returned the revoked
    commit, which was pushed again. Only a commit just made is pushed, whichever of the reads
    fail: the first, the one before the commit too, or all, the adoption's with them."""
    repo, bare = github_checkout(tmp_path, fake_github)
    ws, name = LocalWorkspace(str(repo)), f"{SESSION}/9"
    ref, linked = f"refs/zab/turns/{name}", linking(repo, "README.md")
    assert await g.publish_snapshot(ws, name, github_owner="MathAgents", linked=linked)
    run_git(bare, "update-ref", "-d", ref)  # revoked, on another VM
    failed, run = [], LocalWorkspace.run

    async def failing(self, argv, **kw):
        if len(failed) < times and "rev-parse" in argv and any(ref in arg for arg in argv):
            failed.append(argv)
            return CommandResult(exit_code=128, stdout="", stderr="fatal: a read that failed")
        return await run(self, argv, **kw)

    monkeypatch.setattr(LocalWorkspace, "run", failing)
    assert await g.publish_snapshot(ws, name, github_owner="MathAgents", linked=linked) is None
    assert failed and run_git(bare, "for-each-ref", "refs/zab") == ""


async def test_a_symbolic_ref_here_is_never_published_again(tmp_path: Path, fake_github, caplog):
    """#1606: a ref here made symbolic by hand, leading to the very commit GitHub has at the
    turn's ref: only the question whether it is symbolic (`_published`) keeps it from being
    reused, under every git (a dangling one, git 2.52 refuses to replace by itself)."""
    repo, _bare = github_checkout(tmp_path, fake_github)
    ws, name = LocalWorkspace(str(repo)), f"{SESSION}/9"
    ref, linked = f"refs/zab/turns/{name}", linking(repo, "README.md")
    first = await g.publish_snapshot(ws, name, github_owner="MathAgents", linked=linked)
    assert first
    run_git(repo, "update-ref", "refs/heads/kept", first.sha)
    run_git(repo, "symbolic-ref", ref, "refs/heads/kept")
    assert await g.publish_snapshot(ws, name, github_owner="MathAgents", linked=linked) is None
    assert "its ref here is symbolic" in caplog.text
    assert run_git(repo, "rev-parse", "refs/heads/kept") == first.sha


async def test_the_commit_made_is_pushed_whatever_its_ref_names_by_then(
    tmp_path: Path, fake_github, monkeypatch
):
    """#1606 (the fresh review of #1641, N3): the push named the ref here, so one moved between
    the commit and the push published what it named then, and the answer linked a commit GitHub
    didn't have. It names the commit made, by its first digits, which open nothing: the whole of
    it, which an answer's link holds, isn't on this push's command line."""
    repo, bare = github_checkout(tmp_path, fake_github)
    ws, ref = LocalWorkspace(str(repo)), f"refs/zab/turns/{SESSION}/9"
    pushed, run = [], LocalWorkspace.run

    async def moving(self, argv, **kw):
        if "push" in argv:
            pushed.extend(argv)
            run_git(repo, "update-ref", ref, "HEAD")
        return await run(self, argv, **kw)

    monkeypatch.setattr(LocalWorkspace, "run", moving)
    made = await g.publish_snapshot(
        ws, f"{SESSION}/9", github_owner="MathAgents", linked=linking(repo, "README.md")
    )
    assert made and run_git(bare, "rev-parse", ref) == made.sha
    assert run_git(repo, "rev-parse", ref) == run_git(repo, "rev-parse", "HEAD") != made.sha
    assert pushed and not any(made.sha in arg for arg in pushed)


async def test_an_inherited_date_never_dates_a_snapshot(repo: Path, monkeypatch):
    """#1599 item 3: `GIT_COMMITTER_DATE` in the bridge's environment dated the snapshot, which
    the file server ends by its commit's date: already ended, or years ahead."""
    for key in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(key, "2001-01-01T00:00:00Z")
    before = int(time.time())
    ws = LocalWorkspace(str(repo))
    sha = await g.snapshot_commit(ws, f"{SESSION}/9", linked=linking(repo, "README.md"))
    dates = run_git(repo, "log", "-1", "--format=%at %ct", sha or "").split()
    assert all(before <= int(date) <= time.time() for date in dates)


async def test_the_nonce_is_on_no_command_line(repo: Path, monkeypatch):
    """#1606 item 8: another user of the VM can read a command line, and the nonce is what keeps
    the commit from being computed from the files."""
    ran, run = [], LocalWorkspace.run

    async def recorded(self, argv, **kw):
        ran.extend(argv)
        return await run(self, argv, **kw)

    monkeypatch.setattr(LocalWorkspace, "run", recorded)
    ws = LocalWorkspace(str(repo))
    sha = await g.snapshot_commit(ws, f"{SESSION}/9", linked=linking(repo, "README.md"))
    message = run_git(repo, "log", "-1", "--format=%B", sha or "")
    [nonce] = re.findall(r"^Nonce: ([0-9a-f]{64})$", message, re.M)
    assert "commit-tree" in ran and not any(nonce in arg for arg in ran)


async def test_unpublished_history_and_its_secrets_never_reach_the_remote(
    tmp_path: Path, fake_github
):
    """codex P1 on #133: with HEAD as parent, a local commit holding `.env` would have been
    pushed along with the snapshot, as `<snapshot>^:.env`. The snapshot has no parent."""
    repo, bare = github_checkout(tmp_path, fake_github)
    (repo / ".env").write_text("TOKEN=decoy-in-local-history\n")
    (repo / "work.md").write_text("draft\n")
    run_git(repo, "add", ".env", "work.md")
    run_git(repo, "commit", "-q", "-m", "local only, never pushed")
    secret = run_git(repo, "rev-parse", "HEAD:.env")
    local = run_git(repo, "rev-parse", "HEAD")
    ref = await g.publish_snapshot(
        LocalWorkspace(str(repo)),
        f"{SESSION}/4",
        github_owner="MathAgents",
        linked=everything(repo),
    )
    assert ref is not None
    objects = run_git(bare, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)")
    assert secret not in objects.split() and local not in objects.split()
    assert "work.md" in run_git(bare, "ls-tree", "--name-only", ref.sha)
    assert ".env" not in run_git(bare, "ls-tree", "--name-only", ref.sha)


async def test_once_per_name_even_for_concurrent_publications(repo: Path):
    """codex P1 on #133: an existing ref is reused, never replaced, and two publications of
    one name at once end with one commit (the ref is created only if absent)."""
    ws = LocalWorkspace(str(repo))
    first, second = await asyncio.gather(
        g.snapshot_commit(ws, f"{SESSION}/5", linked=everything(repo)),
        g.snapshot_commit(ws, f"{SESSION}/5", linked=everything(repo)),
    )
    assert first and first == second == run_git(repo, "rev-parse", f"refs/zab/turns/{SESSION}/5")
    (repo / "README.md").write_text("changed afterwards\n")
    assert await g.snapshot_commit(ws, f"{SESSION}/5", linked=everything(repo)) == first


@pytest.mark.parametrize(
    "origin,owner",
    [
        ("git@github.com-alice:MathAgents/alice.git", "SomeoneElse"),  # not the server's owner
        ("https://gitlab.com/MathAgents/alice.git", "MathAgents"),  # not GitHub
    ],
)
async def test_no_snapshot_unless_origin_is_the_owners_github_repository(
    tmp_path, fake_github, origin, owner
):
    repo, bare = github_checkout(tmp_path, fake_github, origin)
    ws = LocalWorkspace(str(repo))
    assert (
        await g.publish_snapshot(ws, f"{SESSION}/1", github_owner=owner, linked=everything(repo))
        is None
    )
    assert run_git(repo, "for-each-ref", "refs/zab") == ""  # nothing committed either
    assert run_git(bare, "for-each-ref", "refs/zab") == ""
    no_origin = make_repo(tmp_path / "no-origin")
    no_ws = LocalWorkspace(str(no_origin))
    assert (
        await g.publish_snapshot(no_ws, "s/1", github_owner=owner, linked=everything(no_origin))
        is None
    )


async def test_another_organizations_workshop_gets_its_snapshots(tmp_path: Path, fake_github):
    """#693 criterion 2: a VM of a workshop whose `github_org` isn't the example deployment's.
    Its config, as `push_config.py --refserve-owner` writes it, names that organization; the
    snapshot of a checkout of it is then published, where the bridge's default owner, which
    an older push_config left in place, published none."""
    from zab.config import RenderConfig, load_config

    repo = make_repo(tmp_path / "alice")
    bare = fake_github("Example-Org/alice.git")
    run_git(repo, "remote", "add", "origin", "git@github.com-alice:Example-Org/alice.git")
    run_git(repo, "push", "-q", str(bare), "main")
    config = tmp_path / "config.toml"
    config.write_text(
        '[render]\nrefserve_url = "https://files.example.org"\nrefserve_owner = "Example-Org"\n'
    )
    owner = load_config(config).render.refserve_owner
    ws = LocalWorkspace(str(repo))
    default = RenderConfig().refserve_owner
    assert default != owner
    assert (
        await g.publish_snapshot(ws, f"{SESSION}/1", github_owner=default, linked=everything(repo))
        is None
    )
    ref = await g.publish_snapshot(ws, f"{SESSION}/2", github_owner=owner, linked=everything(repo))
    assert ref is not None and ref.repo == "alice"
    pushed = run_git(bare, "for-each-ref", "--format=%(objectname) %(refname)", "refs/zab")
    assert pushed == f"{ref.sha} refs/zab/turns/{SESSION}/2"


async def test_an_origin_with_several_push_destinations_gets_nothing(tmp_path: Path, fake_github):
    """codex P1 on #133: `git push origin` goes to every push URL, and `config --get` sees only
    the last; another owner's repository listed first must not receive the snapshot."""
    repo, bare = github_checkout(tmp_path, fake_github)
    other = fake_github("SomeoneElse/private.git")
    stranger = "git@github.com-x:SomeoneElse/private.git"
    ours = "git@github.com-alice:MathAgents/alice.git"
    run_git(repo, "config", "--add", "remote.origin.pushurl", stranger)
    run_git(repo, "config", "--add", "remote.origin.pushurl", ours)
    ws = LocalWorkspace(str(repo))
    assert (
        await g.publish_snapshot(
            ws, f"{SESSION}/6", github_owner="MathAgents", linked=everything(repo)
        )
        is None
    )
    for remote in (bare, other):
        assert run_git(remote, "for-each-ref", "refs/zab") == ""
    assert run_git(repo, "for-each-ref", "refs/zab") == ""  # nothing committed either
    # two `url` entries without a push URL are refused the same way
    run_git(repo, "config", "--unset-all", "remote.origin.pushurl")
    run_git(repo, "config", "--add", "remote.origin.url", stranger)
    assert (
        await g.publish_snapshot(
            ws, f"{SESSION}/6", github_owner="MathAgents", linked=everything(repo)
        )
        is None
    )


@pytest.mark.parametrize("rule", ["pushInsteadOf", "insteadOf"])
async def test_a_url_rewrite_to_another_destination_gets_nothing(tmp_path, fake_github, rule):
    """codex P1 on #133: `git push <url>` still applies url.*.insteadOf / pushInsteadOf, so an
    origin that passes the owner check could be pushed elsewhere; then nothing is published."""
    repo, bare = github_checkout(tmp_path, fake_github)
    other = fake_github("SomeoneElse/alice.git")
    run_git(
        repo,
        "config",
        f"url.git@github.com-x:SomeoneElse/.{rule}",
        "git@github.com-alice:MathAgents/",
    )
    ws = LocalWorkspace(str(repo))
    assert (
        await g.publish_snapshot(
            ws, f"{SESSION}/7", github_owner="MathAgents", linked=everything(repo)
        )
        is None
    )
    for remote in (bare, other):
        assert run_git(remote, "for-each-ref", "refs/zab") == ""
    assert run_git(repo, "for-each-ref", "refs/zab") == ""


async def test_an_explicit_pushurl_is_not_rewritten_by_push_instead_of(tmp_path, fake_github):
    """codex P1 (round 6) on #133: git ignores pushInsteadOf for an explicit pushurl when it
    resolves the remote, but applied it to the literal URL the snapshot used to push to. The
    push goes to `origin`, so it lands where the check looked: MathAgents, not SomeoneElse."""
    repo, bare = github_checkout(tmp_path, fake_github)
    other = fake_github("SomeoneElse/alice.git")
    run_git(repo, "config", "remote.origin.pushurl", "git@github.com-alice:MathAgents/alice.git")
    rule = "url.git@github.com-x:SomeoneElse/.pushInsteadOf"
    run_git(repo, "config", rule, "git@github.com-alice:MathAgents/")
    ws = LocalWorkspace(str(repo))
    ref = await g.publish_snapshot(
        ws, f"{SESSION}/12", github_owner="MathAgents", linked=everything(repo)
    )
    assert ref is not None
    assert run_git(bare, "rev-parse", f"refs/zab/turns/{SESSION}/12") == ref.sha
    assert run_git(other, "for-each-ref", "refs/zab") == ""


async def test_a_failed_push_gives_no_snapshot_and_is_logged(tmp_path: Path, fake_github, caplog):
    repo, _ = github_checkout(tmp_path, fake_github)
    run_git(repo, "remote", "set-url", "origin", "git@github.com-gone:MathAgents/gone.git")
    ws = LocalWorkspace(str(repo))
    with caplog.at_level(logging.WARNING):
        assert (
            await g.publish_snapshot(
                ws, f"{SESSION}/3", github_owner="MathAgents", linked=everything(repo)
            )
            is None
        )
    assert "snapshot push of refs/zab/turns/" in caplog.text


async def test_a_push_is_timed_and_a_slow_one_gives_up_with_a_log(
    tmp_path: Path, fake_github, caplog, monkeypatch
):
    """PM on issue #36 (Wed 17:25): the push's wall time is logged at INFO, so the fleet tells
    how close it runs to the bound; a push slower than the bound gives no snapshot (the links
    fall back to GitHub) and says it timed out."""
    repo, bare = github_checkout(tmp_path, fake_github)
    ws = LocalWorkspace(str(repo))
    with caplog.at_level(logging.INFO, logger=g.logger.name):
        assert await g.publish_snapshot(
            ws, f"{SESSION}/7", github_owner="MathAgents", linked=everything(repo)
        )
    assert f"snapshot push of refs/zab/turns/{SESSION}/7: " in caplog.text
    # the same fake GitHub behind an ssh that takes 5 s to connect, against a 0.5 s bound
    slow = tmp_path / "slow-ssh"
    slow.write_text("#!/bin/sh\nsleep 5\nexec " + g._PUSH_ENV["GIT_SSH_COMMAND"] + ' "$@"\n')
    slow.chmod(0o755)
    monkeypatch.setitem(g._PUSH_ENV, "GIT_SSH_COMMAND", str(slow))
    monkeypatch.setattr(g, "PUSH_TIMEOUT_S", 0.5)
    caplog.clear()
    started = asyncio.get_running_loop().time()
    with caplog.at_level(logging.INFO, logger=g.logger.name):
        assert (
            await g.publish_snapshot(
                ws, f"{SESSION}/8", github_owner="MathAgents", linked=everything(repo)
            )
            is None
        )
    assert asyncio.get_running_loop().time() - started < 4  # bounded, not the 5 s connect
    assert f"snapshot push of refs/zab/turns/{SESSION}/8 timed out after " in caplog.text
    assert run_git(bare, "for-each-ref", f"refs/zab/turns/{SESSION}/8") == ""


def test_the_push_is_bounded_and_never_prompts():
    # 120 s, and a total that fits it (PM on issue #36, Wed 17:25: 20 s and 200 MiB did not)
    assert g.PUSH_TIMEOUT_S == 120.0
    assert g.SNAPSHOT_TOTAL_CAP == 50 * 1024 * 1024 >= 2 * g.SNAPSHOT_FILE_CAP
    assert g._PUSH_ENV["GIT_TERMINAL_PROMPT"] == "0"
    assert "BatchMode=yes" in g._PUSH_ENV["GIT_SSH_COMMAND"]


# ------------------------------------------------ only what the answer and its diff link (#1596)


def write(repo: Path, *paths: str) -> None:
    for path in paths:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(f"{path}\n")


async def test_the_commit_holds_exactly_the_linked_files_and_a_directorys_files(repo: Path):
    """#1596: a file brings itself and a directory every file of it that the selection holds,
    and nothing else of the repository comes: not HEAD's README, not an unlinked folder, nor
    one whose name starts as the linked directory's does."""
    write(repo, "a.txt", "b.txt", "results/r1.csv", "results/deep/r2.csv", "results2/x.csv")
    linked = linking(repo, "a.txt", "results")
    sha = await g.snapshot_commit(LocalWorkspace(str(repo)), f"{SESSION}/20", linked=linked)
    assert sha and tree(repo, sha) == {"a.txt", "results/r1.csv", "results/deep/r2.csv"}


def test_a_page_of_the_four_extensions_brings_its_folder_outside_the_root():
    """#1596, Q2 at 1: `.html`, `.htm`, `.md` and `.markdown`, without case, bring the files of
    their folder and below, those the selection holds; at the root, a page comes alone, and no
    other extension brings its folder. A path the selection doesn't hold brings nothing, a page
    included, and a page that is a symlink or a submodule is none (Codex round 1)."""
    held = dict.fromkeys([
        "index.html", "README.md", "fig.png", "s/a.htm", "s/x.png", "s/deep/y.js", "s2/z.png",
        "m/Notes.MARKDOWN", "m/i.png", "d/notes.md", "d/i.png", "t/data.txt", "t/i.png",
        "v/page.xhtml", "v/i.png", "w/.md", "w/i.png", "x/run.sh", "x/i.png", "l/i.png",
        "k/i.png",
    ], "100644")  # fmt: skip
    held |= {"x/index.html": "100755", "l/page.html": "120000", "k/sub.md": "160000"}
    cases = {
        "x/index.html": {"x/index.html", "x/run.sh", "x/i.png"},  # an executable page is one
        "l/page.html": {"l/page.html"},  # a symlink: the link alone
        "k/sub.md": {"k/sub.md"},  # a submodule
        "index.html": {"index.html"},  # the root: the page alone
        "README.md": {"README.md"},
        "s/a.htm": {"s/a.htm", "s/x.png", "s/deep/y.js"},  # not s2/, whose name starts as s's
        "m/Notes.MARKDOWN": {"m/Notes.MARKDOWN", "m/i.png"},
        "d/notes.md": {"d/notes.md", "d/i.png"},
        "t/data.txt": {"t/data.txt"},  # not a page
        "v/page.xhtml": {"v/page.xhtml"},  # HTML, but not one of the four
        "w/.md": {"w/.md"},  # a name without an extension
        "s": {"s/a.htm", "s/x.png", "s/deep/y.js"},  # a directory
        "gone/index.html": set(),  # a page the selection doesn't hold brings no folder
    }
    for rel, expected in cases.items():
        assert set(g._narrowed(held, {rel})) == expected, rel


async def test_a_page_in_a_folder_brings_an_older_image_one_at_the_root_comes_alone(repo: Path):
    """#1596, Q2 at 1, on a real repository: the page made this turn brings the image that a
    turn before committed beside it; a page at the root, and a Markdown file there, come alone,
    without the image beside them; a `.txt` never brings its folder."""
    write(repo, "site/fig.png", "fig.png")
    run_git(repo, "add", "site/fig.png", "fig.png")
    run_git(repo, "commit", "-q", "-m", "the images, a turn before")
    write(repo, "site/index.html", "site/notes.txt", "index.html")
    ws = LocalWorkspace(str(repo))
    page = await g.snapshot_commit(ws, f"{SESSION}/30", linked=linking(repo, "site/index.html"))
    assert page and tree(repo, page) == {"site/index.html", "site/notes.txt", "site/fig.png"}
    linked = linking(repo, "index.html", "README.md")
    root = await g.snapshot_commit(ws, f"{SESSION}/31", linked=linked)
    assert root and tree(repo, root) == {"index.html", "README.md"}
    text = await g.snapshot_commit(ws, f"{SESSION}/32", linked=linking(repo, "site/notes.txt"))
    assert text and tree(repo, text) == {"site/notes.txt"}


async def test_the_root_is_never_linked_and_nothing_linked_makes_no_commit(
    tmp_path: Path, fake_github
):
    """#1596: the repository's top level, as `.`, `./` or itself, and any path outside it or not
    canonical, link nothing; with nothing else linked, nothing is committed and nothing is
    pushed."""
    repo, bare = github_checkout(tmp_path, fake_github)
    (tmp_path / "outside.txt").write_text("not the repository's\n")
    ws = LocalWorkspace(str(repo))
    top = real(repo)
    for linked in (
        [],
        [top],
        [top + "/"],
        [top + "/."],
        [top + "/results/../.."],
        [real(tmp_path / "outside.txt"), top + "/../alice/README.md", "README.md"],
    ):
        published = await g.publish_snapshot(
            ws, f"{SESSION}/1", github_owner="MathAgents", linked=linked
        )
        assert published is None, linked
    assert run_git(repo, "for-each-ref", "refs/zab") == ""
    assert run_git(bare, "for-each-ref", "refs/zab") == ""


async def test_a_denylisted_oversized_or_hard_linked_file_stays_out_even_when_linked(repo: Path):
    """#1596: today's selection first, then narrowed. A page that is left out brings nothing of
    its folder; with nothing else linked, no commit."""
    (repo / "id_rsa").write_text("decoy key\n")
    (repo / "big.dat").write_bytes(b"x" * 2048)  # over the test's 1 KiB cap
    (repo / "source.txt").write_text("decoy credential\n")
    os.link(repo / "source.txt", repo / "innocent.txt")
    (repo / "site").mkdir()
    (repo / "site" / "index.html").write_bytes(b"<p>" * 1024)  # over the cap too
    (repo / "site" / "fig.png").write_bytes(b"png")
    ws = LocalWorkspace(str(repo))
    out = linking(repo, "id_rsa", "big.dat", "innocent.txt", "site/index.html")
    assert await g.snapshot_commit(ws, f"{SESSION}/21", linked=out, file_cap=1024) is None
    assert run_git(repo, "for-each-ref", "refs/zab") == ""
    linked = [*out, *linking(repo, "README.md")]
    sha = await g.snapshot_commit(ws, f"{SESSION}/22", linked=linked, file_cap=1024)
    assert sha and tree(repo, sha) == {"README.md"}


async def test_a_nonce_line_and_two_commits_of_the_same_files_differ(
    repo: Path, monkeypatch, caplog, capsys
):
    """#1596: a `Nonce:` line of 64 hex digits, as a share's, so that two commits of the same
    files, under the same name, at the same second, differ; it is logged and printed nowhere."""
    for key in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setitem(g._SNAPSHOT_IDENTITY, key, "2026-12-20T00:00:00Z")
    ws, linked, name = LocalWorkspace(str(repo)), linking(repo, "README.md"), f"{SESSION}/23"
    with caplog.at_level(logging.DEBUG):
        first = await g.snapshot_commit(ws, name, linked=linked)
        run_git(repo, "update-ref", "-d", f"refs/zab/turns/{name}")
        second = await g.snapshot_commit(ws, name, linked=linked)
    assert first and second and first != second
    assert tree(repo, first) == tree(repo, second) == {"README.md"}
    nonces = []
    for sha in (first, second):
        message = run_git(repo, "log", "-1", "--format=%B", sha).splitlines()
        assert message[0] == f"zab turn snapshot {name}"
        found = [line for line in message if line.startswith("Nonce:")]
        assert len(found) == 1 and re.fullmatch(r"Nonce: [0-9a-f]{64}", found[0]), message
        nonces.append(found[0].removeprefix("Nonce: "))
    assert nonces[0] != nonces[1] and g.NONCE_BYTES == 32
    printed = capsys.readouterr()
    assert not any(n in caplog.text + printed.out + printed.err for n in nonces)


async def test_a_linked_path_gone_when_the_snapshot_is_made_brings_nothing(repo: Path):
    """#1596: a tracked file deleted since the message linked it, an untracked one deleted, and
    a folder that never was, are not in the selection, so not in the commit."""
    write(repo, "draft.md", "kept.txt")
    linked = linking(repo, "README.md", "draft.md", "results", "kept.txt")
    (repo / "README.md").unlink()
    (repo / "draft.md").unlink()
    sha = await g.snapshot_commit(LocalWorkspace(str(repo)), f"{SESSION}/24", linked=linked)
    assert sha and tree(repo, sha) == {"kept.txt"}


async def test_a_file_named_as_the_selections_tree_doesnt_stop_the_narrowing(repo: Path):
    """#1596: the kept paths are given back from the selection's tree by `git reset <tree>`,
    which refuses a tree id that also names a file of the working tree as ambiguous unless a
    `--` follows it. An ignored file, which the selection doesn't hold, can be named so."""
    (repo / ".gitignore").write_text("/" + "?" * 40 + "\n")  # a name of 40 characters
    write(repo, "notes.md")
    ws = LocalWorkspace(str(repo))
    whole = await g.snapshot_commit(ws, f"{SESSION}/40", linked=everything(repo))
    assert whole
    (repo / run_git(repo, "rev-parse", f"{whole}^{{tree}}")).write_text("ignored\n")
    sha = await g.snapshot_commit(ws, f"{SESSION}/41", linked=linking(repo, "notes.md"))
    assert sha and tree(repo, sha) == {"notes.md"}


async def test_a_symlink_named_as_a_page_brings_nothing_of_its_folder(tmp_path: Path, repo: Path):
    """Codex round 1: a turn that makes `private/report.html` a symlink, to a file outside the
    repository or inside it, has its diff link that path, which the selection holds as a link.
    It is no page (the files host serves no symlink): the commit holds the link alone, never
    `private/notes.csv` beside it, which nothing linked."""
    (tmp_path / "outside.html").write_text("<p>not the repository's</p>\n")
    write(repo, "private/notes.csv", "site/index.html")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "a folder of private notes")
    os.symlink(tmp_path / "outside.html", repo / "private" / "report.html")
    os.symlink("../site/index.html", repo / "private" / "inside.html")
    ws = LocalWorkspace(str(repo))
    linked = linking(repo, "private/report.html", "private/inside.html")  # as the diff seeds
    sha = await g.snapshot_commit(ws, f"{SESSION}/42", linked=linked)
    assert sha and tree(repo, sha) == {"private/report.html", "private/inside.html"}


def write_named(top: bytes, rel: bytes, *, link_to: bytes | None = None) -> None:
    """A file, or with `link_to` a symlink, named by bytes, which need not be UTF-8."""
    path = top + b"/" + rel
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if link_to is not None:
        os.symlink(link_to, path)
    else:
        Path(os.fsdecode(path)).write_bytes(b"# a page\n")


async def test_two_names_that_read_alike_make_no_snapshot(repo: Path):
    """Codex round 2: git's names reach the bridge decoded with replacement characters, so a
    symlink `private/\\ufffd.md` and a regular `private/\\xff.md` read alike, and the regular
    one's mode let the linked symlink bring its folder, `private/notes.csv` with it. A
    linked path with U+FFFD now means no snapshot at all, as a denylisted look-alike does."""
    top = os.fsencode(repo)
    write_named(top, b"private/\xff.md")
    write_named(top, "private/�.md".encode(), link_to=b"../README.md")
    write(repo, "private/notes.csv")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "two names that read alike")
    os.unlink(os.fsdecode(top + "/private/�.md".encode()))
    write_named(top, "private/�.md".encode(), link_to=b"notes.csv")  # the turn's change
    linked = linking(repo, "private/�.md")  # as the diff seeds it
    assert (
        await g.snapshot_commit(LocalWorkspace(str(repo)), f"{SESSION}/43", linked=linked) is None
    )
    assert run_git(repo, "for-each-ref", "refs/zab") == ""


async def test_a_new_name_that_reads_as_a_directory_makes_no_snapshot(repo: Path):
    """Codex round 3: a turn makes an untracked file named by the byte `\\xff`, which git
    prints as `\\ufffd`, beside a committed directory really named `\\ufffd`. The selection
    leaves the file out (`\\ufffd` is a directory), and the diff's `\\ufffd`, read as that
    directory, brought `\\ufffd/notes.csv`, which nothing linked. A linked path with U+FFFD
    now means no snapshot."""
    top = os.fsencode(repo)
    write_named(top, "�/notes.csv".encode())
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "a directory named U+FFFD")
    write_named(top, b"\xff")  # the turn's new file
    linked = linking(repo, "�")  # as the diff seeds it, from git's decoded name
    assert (
        await g.snapshot_commit(LocalWorkspace(str(repo)), f"{SESSION}/44", linked=linked) is None
    )
    assert run_git(repo, "for-each-ref", "refs/zab") == ""


async def test_a_name_with_u_fffd_that_nothing_links_leaves_the_snapshot_be(repo: Path):
    """Review of #1604: a file really named with U+FFFD, which the selection holds as it did
    before #1596, stopped every turn snapshot of its repository. Linked by nothing, it now
    leaves the snapshot as it would be; in a linked page's folder, it comes with the page,
    by its own name; linked itself, it still means no snapshot."""
    top = os.fsencode(repo)
    write_named(top, "notes�.txt".encode())
    write_named(top, "site/�.png".encode())
    write(repo, "site/index.html")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "names with U+FFFD")
    write(repo, "report.md")
    ws = LocalWorkspace(str(repo))

    def held(sha: str) -> set[str]:
        return set(run_git(repo, "ls-tree", "-r", "-z", "--name-only", sha).split("\0")) - {""}

    sha = await g.snapshot_commit(ws, f"{SESSION}/46", linked=linking(repo, "report.md"))
    assert sha and held(sha) == {"report.md"}
    sha = await g.snapshot_commit(ws, f"{SESSION}/47", linked=linking(repo, "site/index.html"))
    assert sha and held(sha) == {"site/index.html", "site/�.png"}
    linked = linking(repo, "report.md", "notes�.txt")
    assert await g.snapshot_commit(ws, f"{SESSION}/48", linked=linked) is None


async def test_a_workspace_below_its_repositorys_top_level_gets_no_snapshot(repo: Path, caplog):
    """Codex round 4: a shared project at `<repo>/project` has git report its diff's paths
    from the top level, `project/report.txt`, which the renderers join to the workspace's
    root (`linked_files`): `project/project/report.txt`, here an unrelated folder, which
    would have come whole, and the report not. Such a workspace now gets no turn snapshot, and
    the log says why (#1606 item 9)."""
    write(repo, "project/project/report.txt/notes.csv")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "a folder named as the report would be")
    write(repo, "project/report.txt")  # the turn's file
    ws = LocalWorkspace(str(repo / "project"))
    linked = linking(repo / "project", "project/report.txt")  # as the diff seeds it there
    assert await g.snapshot_commit(ws, f"{SESSION}/45", linked=linked) is None
    assert "the workspace's root isn't its repository's top level" in caplog.text
    assert run_git(repo, "for-each-ref", "refs/zab") == ""

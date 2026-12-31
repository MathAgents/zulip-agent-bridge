"""rc6 file server on a real repository (SPEC §10.7): the lazy turn snapshot, pushed as
refs/zab/turns/<session>/<turn> through origin, its membership query through WorkspaceLinks, and
the links of the answer and the diff's new files to {refserve_url}/{repo}/{sha}/{path}."""

from __future__ import annotations

import importlib.util
import os
import re
import sys
import threading
import uuid
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path

import pytest

from zab.core.links import WorkspaceLinks
from zab.core.types import PublishedSnapshot, RenderContext
from zab.render.diff import linked_files
from zab.render.links import rewrite_links
from zab.render.markdown import MarkdownRenderer, protect_code, restore_code
from zab.workspace.local import LocalWorkspace
from zab.workspace.manager import LocalWorkspaceManager

from .conftest import make_repo, real, run_git

ORIGIN = "git@github.com-demo:MathAgents/demo.git"  # the `zab setup-repo` alias form
BASE = "https://files.mathagents.org"


def with_origin(repo: Path, fake_github) -> Path:
    """origin is the alias URL, served by `fake_github` (MathAgents/demo.git) over a fake ssh;
    no URL rewriting, so `remote get-url origin` shows GitHub (permalinks)."""
    bare = fake_github("MathAgents/demo.git")
    run_git(repo, "remote", "add", "origin", ORIGIN)
    return bare


def lazy(
    manager: LocalWorkspaceManager,
    ws: LocalWorkspace,
    name: str,
    seed: tuple[str, ...] = (),
    base: str = BASE,
):
    """What the core hands the renderer: published on first use, then shared, with what the
    first message to ask links and `seed`, the diff's files (#1596). `asked` keeps the paths
    the commit was asked for."""
    memo: list[PublishedSnapshot | None] = []
    asked: list[str] = []

    async def provide(linked) -> PublishedSnapshot | None:
        if not memo:
            asked.extend(dict.fromkeys([*seed, *linked]))
            ref = await manager.publish_snapshot(
                ws, name, github_owner="MathAgents", linked=tuple(asked)
            )
            memo.append(
                PublishedSnapshot(sha=ref.sha, url=f"{base}/{ref.repo}/{ref.sha}") if ref else None
            )
        return memo[0]

    provide.asked = asked
    return provide, memo


def context(ws, provide) -> RenderContext:
    return RenderContext(
        workspace=ws,
        max_message_length=10_000,
        max_upload_bytes=1 << 20,
        upload=None,
        snapshot=provide,
        final_answer=True,
    )


async def test_links_and_new_files_point_into_the_pushed_snapshot(tmp_path: Path, fake_github):
    repo = make_repo(tmp_path / "demo")
    bare = with_origin(repo, fake_github)
    run_git(repo, "push", "-q", str(bare), "main")  # README.md is pushed and unchanged
    run_git(repo, "update-ref", "refs/remotes/origin/main", "main")
    run_git(repo, "branch", "-q", "--set-upstream-to=origin/main")
    manager = LocalWorkspaceManager()
    ws = LocalWorkspace(str(repo))
    start = await manager.snapshot(ws)
    (repo / "report").mkdir()
    (repo / "report" / "index.html").write_text("<h1>result</h1>\n")
    (repo / ".env").write_text("TOKEN=decoy\n")
    name = f"{uuid.uuid4()}/7"
    provide, memo = lazy(manager, ws, name)
    ctx = context(ws, provide)
    text = "See [the report](report/index.html), `README.md:1` and `.env`."
    protected, table = protect_code(text)
    out, table = await rewrite_links(protected, table, ctx, WorkspaceLinks(manager))
    out = restore_code(out, table)
    snap = memo[0]
    assert snap is not None and snap.url == f"{BASE}/demo/{snap.sha}"
    assert f"[the report]({snap.url}/report/index.html)" in out
    # pushed and unchanged, but the snapshot comes first (PM on #36, Mon 09:30)
    assert f"[README.md:1]({snap.url}/README.md)" in out and "github.com" not in out
    assert "`.env` *(local)*" in out  # never in a snapshot
    diff = await manager.diff(ws, start)
    message = await MarkdownRenderer(WorkspaceLinks(manager)).render_diff(diff, ctx)
    assert f"- [`report/index.html`]({snap.url}/report/index.html)" in message
    assert "- `.env`" in message  # listed, not linked
    # pushed once, under the turn's name; no branch beyond main
    assert run_git(bare, "for-each-ref", "--format=%(refname)").splitlines() == [
        "refs/heads/main",
        f"refs/zab/turns/{name}",
    ]


async def test_an_answer_without_files_pushes_nothing(tmp_path: Path, fake_github):
    repo = make_repo(tmp_path / "demo")
    bare = with_origin(repo, fake_github)
    manager = LocalWorkspaceManager()
    ws = LocalWorkspace(str(repo))
    provide, memo = lazy(manager, ws, f"{uuid.uuid4()}/1")
    protected, table = protect_code("4")
    links = WorkspaceLinks(manager)
    out, table = await rewrite_links(protected, table, context(ws, provide), links)
    assert restore_code(out, table) == "4" and memo == []
    # #1596: an answer that links only the repository's root asks, and nothing is committed
    provide, memo = lazy(manager, ws, f"{uuid.uuid4()}/2")
    protected, table = protect_code("It is all in `./`.")
    await rewrite_links(protected, table, context(ws, provide), links)
    assert provide.asked == [real(repo)] and memo == [None]
    assert run_git(repo, "for-each-ref", "refs/zab") == ""
    assert run_git(bare, "for-each-ref", "refs/zab") == ""


async def test_a_worktree_pushes_through_its_main_repositorys_origin(tmp_path: Path, fake_github):
    repo = make_repo(tmp_path / "demo")
    bare = with_origin(repo, fake_github)
    run_git(repo, "worktree", "add", "-q", "-b", "topic", str(tmp_path / "wt"))
    (tmp_path / "wt" / "draft.md").write_text("a draft\n")
    manager = LocalWorkspaceManager()
    ws = LocalWorkspace(str(tmp_path / "wt"))
    linked = [os.path.join(real(tmp_path / "wt"), "draft.md")]
    ref = await manager.publish_snapshot(ws, "s-1/2", github_owner="MathAgents", linked=linked)
    assert ref and ref.repo == "demo"
    assert run_git(bare, "rev-parse", "refs/zab/turns/s-1/2") == ref.sha
    assert "draft.md" in run_git(repo, "ls-tree", "--name-only", ref.sha)


async def test_a_repository_without_commits_links_its_first_snapshot(tmp_path: Path, fake_github):
    """Codex review on #134: no HEAD yet (repo_info is None), but the snapshot links."""
    repo = tmp_path / "demo"
    repo.mkdir()
    run_git(repo, "init", "-q")
    with_origin(repo, fake_github)
    (repo / "report").mkdir()
    (repo / "report" / "index.html").write_text("<h1>first</h1>\n")
    manager = LocalWorkspaceManager()
    ws = LocalWorkspace(str(repo))
    provide, memo = lazy(manager, ws, "s/1")
    protected, table = protect_code("See `report/index.html`.")
    links = WorkspaceLinks(manager)
    out, table = await rewrite_links(protected, table, context(ws, provide), links)
    snap = memo[0]
    assert snap is not None
    assert f"[report/index.html]({snap.url}/report/index.html)" in restore_code(out, table)


async def test_what_an_answer_links_through_symlinks_dots_and_two_spellings(
    tmp_path: Path, fake_github
):
    """#1596, the PR's table of paths: an answer's references resolve as §11.3 resolves them
    (`Workspace.realpath`), and the commit holds what they lead to. A symlink to a page inside
    brings that page and its folder; one to a directory inside, its files; one to a file
    outside, nothing; `./`, the root, nothing; one file under three spellings, once. The
    symlinks themselves, and what nothing links, stay out."""
    repo = make_repo(tmp_path / "demo")
    with_origin(repo, fake_github)
    (tmp_path / "outside.txt").write_text("not the repository's\n")
    for path in ("site/index.html", "site/fig.png", "results/r.csv", "notes.md", "other.md"):
        (repo / path).parent.mkdir(exist_ok=True)
        (repo / path).write_text(f"{path}\n")
    os.symlink("site/index.html", repo / "alias.html")
    os.symlink("results", repo / "data")
    os.symlink(tmp_path / "outside.txt", repo / "out.txt")
    manager, ws = LocalWorkspaceManager(), LocalWorkspace(str(repo))
    provide, memo = lazy(manager, ws, f"{uuid.uuid4()}/3")
    text = "`alias.html`, `data/`, `out.txt`, `./`, `notes.md`, [n](./notes.md), `data/../notes.md`"
    protected, table = protect_code(text)
    out, table = await rewrite_links(
        protected, table, context(ws, provide), WorkspaceLinks(manager)
    )
    top = real(repo)
    assert provide.asked == [top, f"{top}/notes.md", f"{top}/results", f"{top}/site/index.html"]
    snap = memo[0]
    assert snap is not None
    held = run_git(repo, "ls-tree", "-r", "--name-only", snap.sha).splitlines()
    assert sorted(held) == ["notes.md", "results/r.csv", "site/fig.png", "site/index.html"]
    rendered = restore_code(out, table)
    assert f"[site/index.html]({snap.url}/site/index.html)" in rendered  # as it resolved
    assert f"[results]({snap.url}/results/)" in rendered and "`out.txt`" in rendered


# ----------------------------------- a narrow snapshot on the test suite's files host (#1596)

FILES = Path(__file__).resolve().parents[2] / "workshop" / "files"


def files_server():
    """`workshop/files/server.py` as merged, loaded once, under a name of this module's."""
    name = "refserve_links_server"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, FILES / "server.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


@pytest.fixture
def host(tmp_path: Path, fake_github, ample_disk):
    """The files host as merged, serving `fake_github`'s repositories of MathAgents (its own
    fetch from them, its header check of #1602): `host(path)` gives the status, the content
    type and the body of a GET."""
    server = files_server()
    store = server.Store(tmp_path / "cache", org="MathAgents", test_remotes=tmp_path / "github")
    http = server.Server(("127.0.0.1", 0), store)
    # shutdown() waits for the loop's next poll: 0.5 s by default (#473)
    thread = threading.Thread(target=http.serve_forever, args=(0.01,), daemon=True)
    thread.start()

    def get(path: str) -> tuple[int, str, bytes]:
        with closing(HTTPConnection(*http.server_address, timeout=10)) as conn:
            conn.request("GET", path)
            answer = conn.getresponse()
            return answer.status, answer.getheader("Content-Type", ""), answer.read()

    yield get
    http.shutdown()
    http.server_close()
    thread.join()


@pytest.mark.integration
async def test_a_narrow_commit_on_the_files_host_opens_only_what_its_answer_linked(
    tmp_path: Path, fake_github, host
):
    """#1596 criterion 3, offline, on the files host as merged: turn 1 committed `kept.txt`
    and `page/fig.png`; turn 2's answer links `page/index.html`, made then, and its diff lists
    it. The page opens, and so does the image beside it, from turn 1 (Q2); the commit's root
    lists `page/` alone; `kept.txt` and `README.md`, in the repository at that commit's time,
    answer `Not found`. Most of its half second is the server module's first import (its
    rendering libraries), once per process."""
    repo = make_repo(tmp_path / "demo")
    bare = with_origin(repo, fake_github)
    (repo / "page").mkdir()
    (repo / "page" / "fig.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (repo / "kept.txt").write_text("KEPT\n")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "turn 1")
    run_git(repo, "push", "-q", str(bare), "main")
    manager, ws = LocalWorkspaceManager(), LocalWorkspace(str(repo))
    start = await manager.snapshot(ws)
    (repo / "page" / "index.html").write_text('<img src="fig.png">\n')
    seed = tuple(await linked_files(await manager.diff(ws, start), ws))
    provide, memo = lazy(manager, ws, f"{uuid.uuid4()}/2", seed)
    protected, table = protect_code("Done: `page/index.html`.")
    out, table = await rewrite_links(
        protected, table, context(ws, provide), WorkspaceLinks(manager)
    )
    snap = memo[0]
    assert snap is not None and f"({snap.url}/page/index.html)" in restore_code(out, table)
    at = f"/demo/{snap.sha}"
    assert host(f"{at}/page/index.html")[:2] == (200, "text/html; charset=utf-8")
    assert host(f"{at}/page/fig.png")[:2] == (200, "image/png")
    status, _, listing = host(f"{at}/")
    hrefs = re.findall(r'href="([^"]*)"', listing.decode())
    assert status == 200 and hrefs == [f"{at}/page/"], hrefs
    for other in ("kept.txt", "README.md"):
        assert host(f"{at}/{other}") == (404, "text/plain; charset=utf-8", b"Not found\n"), other

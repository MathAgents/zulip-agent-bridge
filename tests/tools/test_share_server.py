"""`zab share` (#744) against the real file server (#740), offline: each PR's own tests fake the
other side (the reviewer on #710). Local bare remotes through the snapshot tests' fake ssh, the
server's `test_remotes` on the same bare repositories, GitHub's API faked."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from workspace.conftest import FAKE_SSH, run_git
from zab.tools import share as s
from zab.workspace import git as g

pytestmark = pytest.mark.integration
#: Not the example deployment's organization (#693): the server's and the config's, as rolled out.
ORG = "Example-Org"

FILES = Path(__file__).resolve().parents[2] / "workshop/files"
spec = importlib.util.spec_from_file_location("share_combined_server", FILES / "server.py")
server = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = server
spec.loader.exec_module(server)

CONFIG = """
[backends.claude]
kind = "claude"
accounts = { main = "account" }

[[bots]]
name = "claude-alice"
zuliprc = "missing.zuliprc"
backend = "claude"

[render]
refserve_url = "BASE/"
refserve_owner = "Example-Org"
"""


class FakeAPI:
    def __init__(self, answers):
        self.answers = answers

    def get(self, path):
        return self.answers.get(path, (404, None))


def found(name, ident):
    return 200, {"id": ident, "name": name, "owner": {"login": ORG}, "private": True}


@pytest.fixture
def rig(tmp_path, monkeypatch, ample_disk):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "github"
    script = tmp_path / "fake-ssh"
    script.write_text(FAKE_SSH)
    script.chmod(0o755)
    monkeypatch.setitem(g._PUSH_ENV, "GIT_SSH_COMMAND", f"{script} {root}")
    bare = root / ORG / "alice.git"
    bare.parent.mkdir(parents=True)
    run_git(tmp_path, "init", "-q", "--bare", str(bare))
    repo = tmp_path / "alice"
    repo.mkdir()
    run_git(repo, "init", "-q")
    (repo / "README.md").write_text("the whole repository\n")
    (repo / "secret.md").write_text("PRIVATE\n")
    (repo / "paper").mkdir()
    (repo / "paper" / "main.pdf").write_bytes(b"%PDF-1.7\n")
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-q", "-m", "work")
    run_git(repo, "remote", "add", "origin", f"git@github.com-alice:{ORG}/alice.git")
    store = server.Store(
        tmp_path / "cache", shares=tmp_path / "state" / "shares", org=ORG, test_remotes=root
    )
    api = FakeAPI({f"/repos/{ORG}/alice": found("alice", 1), "/repositories/1": found("alice", 1)})
    store.api = lambda: api
    store.fetch_interval = 0.01
    http = server.Server(("127.0.0.1", 0), store)
    thread = threading.Thread(target=http.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    base = "http://{}:{}".format(*http.server_address)
    config = tmp_path / "config.toml"
    config.write_text(CONFIG.replace("BASE", base))
    monkeypatch.chdir(repo)
    monkeypatch.setattr(s, "WAIT_S", 10.0)

    def zab_share(*argv):
        return s.main([*argv, "--config", str(config)])

    yield repo, store, base, zab_share
    http.shutdown()
    http.server_close()
    thread.join()


def get(url):
    response = httpx.get(url, follow_redirects=False, timeout=10)
    return response.status_code, response.content


def test_a_share_opens_lists_and_is_revoked_end_to_end(rig, capsys):
    _repo, store, base, zab_share = rig
    assert zab_share("paper/main.pdf") == 0, capsys.readouterr().err
    out = capsys.readouterr().out.splitlines()
    link = out[0]
    assert link.startswith(base + "/alice/") and link.endswith("/paper/main.pdf")
    assert get(link) == (200, b"%PDF-1.7\n")
    root = link[: -len("paper/main.pdf")]
    status, body = get(root)
    assert status == 200 and b"paper/" in body and b"README" not in body and b"secret" not in body
    sha = root.rstrip("/").rsplit("/", 1)[1]
    shares = store.shares / "alice.git"
    assert sha in store.share_refs(shares) and store.share_ids(shares) == {sha: 1}
    assert zab_share("--list") == 0 and link in capsys.readouterr().out
    name = out[-1].split("--revoke ")[1].split("`")[0]
    assert zab_share("--revoke", name) == 0
    assert "the link no longer opens" in capsys.readouterr().out
    assert get(link)[0] == 404 and get(root)[0] == 404
    assert sha in store.revoked(shares)


def test_a_folder_shares_an_html_page_with_its_images(rig, capsys):
    repo, _, _, zab_share = rig
    (repo / "site").mkdir()
    (repo / "site" / "index.html").write_text("<img src=a.png>")
    (repo / "site" / "a.png").write_bytes(b"png")
    assert zab_share("site") == 0, capsys.readouterr().err
    link = capsys.readouterr().out.splitlines()[0]
    assert link.endswith("/site/")
    status, body = get(link)
    assert status == 200 and b"index.html" in body and b"a.png" in body
    assert get(link + "a.png") == (200, b"png")
    assert get(link + "../README.md")[0] == 404


def test_the_checkout_is_untouched_and_the_share_holds_the_working_tree(rig, capsys):
    repo, _, _, zab_share = rig
    (repo / "README.md").write_text("staged change\n")
    run_git(repo, "add", "README.md")
    (repo / "README.md").write_text("staged change\nplus unstaged\n")
    (repo / "new.txt").write_text("untracked\n")
    index = (repo / ".git" / "index").read_bytes()
    before = [run_git(repo, *a) for a in (("status", "--porcelain"), ("diff", "--cached"))]
    assert zab_share("README.md", "new.txt") == 0, capsys.readouterr().err
    link = capsys.readouterr().out.splitlines()[0]
    assert [run_git(repo, *a) for a in (("status", "--porcelain"), ("diff", "--cached"))] == before
    assert (repo / ".git" / "index").read_bytes() == index
    assert get(link + "README.md") == (200, b"staged change\nplus unstaged\n")


def test_without_its_repositorys_id_no_link_is_made(rig, capsys, monkeypatch):
    """#740's review: the server takes no share without its ID; `zab share`'s opening retries,
    then withdraws the share and makes no link."""
    repo, store, base, zab_share = rig
    store.api = lambda: None
    monkeypatch.setattr(s, "WAIT_S", 2.0)
    assert zab_share("README.md") == 1
    captured = capsys.readouterr()
    assert base not in captured.out and (
        "didn't serve the new share (HTTP 503): it is still fetching this repository from GitHub, "
        "or can't fetch it just now, so it was withdrawn and no link was made: try again in a few "
        "minutes" in captured.err
    )
    assert run_git(repo, "for-each-ref", "refs/zab/shares/") == ""


def test_a_live_link_follows_each_share_and_is_revoked_with_them(rig, capsys, monkeypatch):
    """#1109 end to end: `zab share --live` twice keeps one URL, which redirects (no-store) to
    the newest share while the one before still opens; `--revoke NAME` stops all of them."""
    repo, _store, base, zab_share = rig
    monkeypatch.setattr(server, "RECHECK_EVERY", 0.0)  # two runs within its 10 seconds
    assert zab_share("--live", "dash", "README.md") == 0, capsys.readouterr().err
    out = capsys.readouterr().out.splitlines()
    fixed, first = out[0], out[2].split()[-1]
    assert fixed.startswith(base + "/alice/live/") and fixed.endswith("/README.md")
    response = httpx.get(fixed, follow_redirects=False, timeout=10)
    assert response.status_code == 302 and response.headers["cache-control"] == "no-store"
    assert base + response.headers["location"] == first
    assert httpx.get(fixed, follow_redirects=True, timeout=10).content == b"the whole repository\n"
    (repo / "README.md").write_text("version 2\n")
    assert zab_share("--live", "dash", "README.md") == 0, capsys.readouterr().err
    out = capsys.readouterr().out.splitlines()
    assert out[0] == fixed and out[2].split()[-1] != first
    assert httpx.get(fixed, follow_redirects=True, timeout=10).content == b"version 2\n"
    assert get(first) == (200, b"the whole repository\n")
    assert zab_share("--revoke", "dash") == 0
    assert "the link no longer opens" in capsys.readouterr().out
    for url in (fixed, first, out[2].split()[-1]):
        assert get(url)[0] == 404, url


def test_a_live_link_revoked_on_the_server_is_made_again_as_told(rig, capsys, monkeypatch):
    """The review of #1111 (F7) against the real server: after a deployer's `unshare` of the
    live link, a run says it was revoked there; `--revoke NAME` then a run make a new URL."""
    repo, store, _base, zab_share = rig
    monkeypatch.setattr(server, "RECHECK_EVERY", 0.0)
    monkeypatch.setattr(server, "journal", lambda message: None)
    assert zab_share("--live", "dash", "README.md") == 0, capsys.readouterr().err
    fixed = capsys.readouterr().out.splitlines()[0]
    args = ["--cache", str(store.cache), "--shares", str(store.shares)]
    assert server.main([*args, "unshare", "alice", "dash"]) == 0
    capsys.readouterr()
    assert get(fixed)[0] == 404
    assert zab_share("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "it was revoked there, by the organizers" in err
    made = err.split("The new version alone: ")[1].split()[0]
    assert get(made)[0] == 200
    assert zab_share("--revoke", "dash") == 0
    # the revoked token's recheck checks nothing: each version's own does (Codex, after the review)
    assert "the link no longer opens" in capsys.readouterr().out and get(made)[0] == 404
    (repo / "README.md").write_text("made again\n")
    assert zab_share("--live", "dash", "README.md") == 0, capsys.readouterr().err
    again = capsys.readouterr().out.splitlines()[0]
    assert again != fixed and httpx.get(again, follow_redirects=True).content == b"made again\n"


def test_a_failed_opening_leaves_the_live_link_on_the_version_before(rig, capsys, monkeypatch):
    """#1219, item 1, against the real server: the opening moved the link, and its 200 was lost.
    The run puts the live ref back, asks the recheck, then withdraws the share. The link goes
    back to the version before at that recheck, which finishes the move (#1282), before any
    hourly check; that check then revokes the share withdrawn, and the link stays. The share's own
    URL, which the server had served, opens until then, as the run's message now says (#1287,
    item 8)."""
    repo, store, base, zab_share = rig
    monkeypatch.setattr(server, "RECHECK_EVERY", 0.0)
    assert zab_share("--live", "dash", "README.md") == 0, capsys.readouterr().err
    out = capsys.readouterr().out.splitlines()
    fixed, first = out[0], out[2].split()[-1]
    (repo / "README.md").write_text("version 2\n")
    lost = []

    def lossy(method, url, timeout):
        status = s.http_status(method, url, timeout)
        if method == "HEAD" and "/live/" not in url:  # the opening, served: its answer lost
            lost.append(url)
            return 0
        return status

    monkeypatch.setattr(s, "WAIT_S", 2.0)  # one try of the opening
    config = str(repo.parent / "config.toml")
    assert s.main(["--live", "dash", "README.md", "--config", config], http=lossy) == 1
    err = capsys.readouterr().err
    assert "so it was withdrawn, and the live link dash's ref put back" in err
    assert "this version's own URL may open until the server checks it" in err
    assert get(lost[0]) == (200, b"version 2\n")  # the server had taken it, and moved the link
    response = httpx.get(fixed, follow_redirects=False, timeout=10)
    assert base + response.headers["location"] == first  # back at the run's recheck
    store.check_all_shares(store.api())
    assert get(lost[0])[0] == 404
    response = httpx.get(fixed, follow_redirects=False, timeout=10)
    assert base + response.headers["location"] == first


def test_a_first_run_cut_at_its_link_with_its_mirror_discarded_still_moves_it(rig, capsys):
    """#1287 (Codex round 5 on #1282), against the real server: the first run's opening took
    its share, then the store's lock timed out at the link's ref, and the mirror, which alone
    knew the token, was discarded meanwhile. The opening's retry serves the share held, without
    a move; the recheck answered 404, which a run before #1284 reads as the organizers'
    revocation and a later one follows until its time is up. It now finishes the move."""
    repo, store, base, _ = rig
    real, taken = store.store_lock, []

    @contextmanager
    def cut(share):
        taken.append(share)
        if len(taken) == 2:  # the link's, after its share's adoption
            shutil.rmtree(store.cache / "alice.git")
            raise server.FetchBusy("share store busy")
        with real(share):
            yield

    store.store_lock = cut

    def retried(method, url, timeout):  # the run's own retry, 3 seconds later, at once
        status = s.http_status(method, url, timeout)
        return s.http_status(method, url, timeout) if status == 503 else status

    config = str(repo.parent / "config.toml")
    assert s.main(["--live", "dash", "README.md", "--config", config], http=retried) == 0, (
        capsys.readouterr().err
    )
    out = capsys.readouterr().out.splitlines()
    response = httpx.get(out[0], follow_redirects=False, timeout=10)
    assert base + response.headers["location"] == out[2].split()[-1]


def test_a_revocation_stops_the_link_while_its_live_recheck_answers_503(rig, capsys, monkeypatch):
    """#1219, item 3, against the real server: with the hour's listings spent, the live recheck
    answers 503 throughout. The share rechecks, the link's current target first, stop the link
    and its versions within the run. Local rechecks are quick, so the old order passed here
    too; `test_a_live_recheck_at_503_throughout_leaves_the_links_target_its_time` has the timing."""
    repo, _store, _base, zab_share = rig
    monkeypatch.setattr(server, "RECHECK_EVERY", 0.0)
    assert zab_share("--live", "dash", "README.md") == 0, capsys.readouterr().err
    first = capsys.readouterr().out.splitlines()[2].split()[-1]
    (repo / "README.md").write_text("version 2\n")
    assert zab_share("--live", "dash", "README.md") == 0, capsys.readouterr().err
    out = capsys.readouterr().out.splitlines()
    fixed, second = out[0], out[2].split()[-1]
    monkeypatch.setattr(server, "LOOKS_PER_HOUR", 0)
    monkeypatch.setattr(s, "LIVE_FIRST_S", 0.0)  # the live recheck alone: a 3 s wait, no more
    assert zab_share("--revoke", "dash") == 0
    assert "the link no longer opens" in capsys.readouterr().out
    for url in (fixed, first, second):
        assert get(url)[0] == 404, url


def test_a_share_for_a_time_against_the_real_server_and_one_that_ends_no_share(rig, capsys):
    """#1595, both sides: `zab share --days 3` gets its link, as the server ends it (its
    `Expires`), and the link answers the share's 410 page from its end; against a server that
    reads no `Days:` line, as one before #1595, the share is withdrawn and no link given."""
    repo, store, base, zab_share = rig
    assert zab_share("--days", "3", "paper/main.pdf") == 0, capsys.readouterr().err
    out = capsys.readouterr().out.splitlines()
    assert get(out[0]) == (200, b"%PDF-1.7\n") and "for 3 days, until " in out[-1]
    made = int(run_git(repo, "log", "-1", "--format=%ct", out[0].split("/")[4]))
    store.clock = lambda: made + 3 * s.DAY
    assert get(out[0]) == (410, server.ENDED_SHARE)
    store.share_end = lambda share, sha: None  # a server that serves it until it is revoked
    assert zab_share("--days", "3", "README.md") == 1
    captured = capsys.readouterr()
    assert base not in captured.out and "didn't confirm that the share ends" in captured.err


def test_a_share_the_server_cant_read_isnt_said_to_be_revoked(rig, capsys, monkeypatch):
    """The review of #1686, N8: part of the server's copy not to be read, its `objects` here, made
    the link answer 404 and its recheck 503, and the run said that the link no longer opens. It
    opened again after the repair, until the hourly check."""
    if os.geteuid() == 0:
        pytest.skip("root reads a directory of mode 000")
    _repo, store, _base, zab_share = rig
    monkeypatch.setattr(s, "WAIT_S", 1.0)
    assert zab_share("README.md") == 0
    out = capsys.readouterr().out.splitlines()
    name = out[-1].split("--revoke ")[1].split("`")[0]
    objects = store.shares / "alice.git" / "objects"
    objects.chmod(0)
    try:
        assert zab_share("--revoke", name) == 0
        assert get(out[0])[0] == 404
    finally:
        objects.chmod(0o755)
    said = capsys.readouterr().out
    assert "the link doesn't open now, but may again until" in said and "no longer" not in said
    assert get(out[0])[0] == 200


def test_a_share_never_held_revoked_during_a_long_fetch_isnt_said_to_be_served(rig, capsys):
    """#2022, as the live run of its fix found it: the recheck finds no copy to revoke, and the
    link answers 503 until the fetch ends; then it is Not found."""
    repo, store, base, zab_share = rig
    config = str(repo.parent / "config.toml")
    assert s.main(["README.md", "--config", config], http=lambda *a, **kw: 200) == 0
    out = capsys.readouterr().out.splitlines()
    store.long_fetch = "alice"
    assert zab_share("--revoke", out[-1].split("--revoke ")[1].split("`")[0]) == 0
    assert "the file server can't tell yet whether the link still opens (HTTP 503, as while" in (
        capsys.readouterr().out
    )
    store.long_fetch = ""
    assert out[0].startswith(base) and get(out[0])[0] == 404


def test_a_share_moved_to_a_turns_ref_as_its_deletion_fails_is_revoked(rig, capsys, monkeypatch):
    """The review of #1674, N1, ended: the share's ref goes by someone else's hand as the push
    fails, and its commit is at a turn's ref by then. The run goes on, and the server's recheck
    records the commit as revoked, so that it opens under no ref again. Refusing here, as proposed,
    would skip that recheck."""
    _repo, store, base, zab_share = rig
    assert zab_share("README.md") == 0
    out = capsys.readouterr().out.splitlines()
    link, name = out[0], out[-1].split("--revoke ")[1].split("`")[0]
    sha, bare = link.split("/")[4], store.test_remotes / ORG / "alice.git"

    async def push(*args, **kw):
        run_git(bare, "update-ref", "refs/zab/turns/s/9", sha)
        run_git(bare, "update-ref", "-d", f"refs/zab/shares/{name}")
        raise TimeoutError

    monkeypatch.setattr(s, "push", push)
    assert zab_share("--revoke", name) == 0
    assert "the link no longer opens" in capsys.readouterr().out
    assert get(f"{base}/alice/{'9' * 40}/")[0] == 404  # which fetches the turn's ref
    assert store.known_tip(store.cache / "alice.git", sha) and get(link)[0] == 404


def answered(repo: Path, turn: int, *paths: str) -> str:
    """A turn's snapshot of `paths`, published as the bridge publishes one (#1596): its sha."""
    from workspace.conftest import real
    from zab.workspace.local import LocalWorkspace

    linked = [str(Path(real(repo)) / path) for path in paths]
    name = f"d41a70c0-ee01-40fe-8692-a0491855d7ac/{turn}"
    made = asyncio.run(
        g.publish_snapshot(LocalWorkspace(str(repo)), name, github_owner=ORG, linked=linked)
    )
    assert made is not None
    return made.sha


def test_an_answers_link_and_its_root_stop_and_another_answer_stays(rig, capsys):
    """#1596 against the real server: the revoked answer's link and its root answer 404 after
    the run, and another answer's link still opens; then `--revoke-answers` stops that one too,
    and a share made before stays."""
    repo, _store, base, zab_share = rig
    first, second = answered(repo, 1, "paper/main.pdf"), answered(repo, 2, "README.md")
    link, other = f"{base}/alice/{first}/paper/main.pdf", f"{base}/alice/{second}/README.md"
    assert get(link) == (200, b"%PDF-1.7\n") and get(other)[0] == 200
    assert get(f"{base}/alice/{first}/secret.md")[0] == 404  # narrow (PR 1)
    assert zab_share("paper/main.pdf") == 0, capsys.readouterr().err
    shared = capsys.readouterr().out.splitlines()[0]
    assert zab_share("--revoke", link) == 0
    assert "of this repository: zab share has asked it for one." in capsys.readouterr().out
    assert get(link)[0] == 404 and get(f"{base}/alice/{first}/")[0] == 404
    assert get(other)[0] == 200
    assert zab_share("--revoke-answers") == 0
    assert "(1 answer): their refs are deleted on GitHub and here" in capsys.readouterr().out
    assert get(other)[0] == 404 and get(shared) == (200, b"%PDF-1.7\n")


def test_an_answer_the_server_cant_fetch_for_still_opens(rig, capsys, monkeypatch):
    """#1596: a failed fetch of the repository holds the server off for 60 seconds
    (its negative cache), so the link it already serves goes on opening after the refs are
    deleted; the line says that it stops at the server's next fetch, and, since the server answers
    503 then (#2022), to run the command again."""
    repo, store, base, zab_share = rig
    sha = answered(repo, 1, "README.md")
    link = f"{base}/alice/{sha}/README.md"
    assert get(link)[0] == 200
    with store.history_lock:  # as after a failed fetch
        store.failed_fetch["alice"] = False
        store.last_fetch["alice"] = time.monotonic() + 60
    monkeypatch.setattr(s, "WAIT_S", 1.0)
    assert zab_share("--revoke", link) == 0
    out = capsys.readouterr().out
    assert (
        "stops serving them at its next fetch of this repository: zab share asked it for one, but "
        "it didn't take the request (HTTP 503), so run the same command again in a few minutes."
    ) in out
    assert get(link)[0] == 200 and run_git(repo, "for-each-ref", "refs/zab/turns/") == ""


def test_revoke_answers_doesnt_confirm_a_newest_answer_the_server_never_had(
    rig, capsys, monkeypatch
):
    """Codex round 1 against the real server: answer A was opened, answer B, newer, never was,
    and a failed fetch holds the server off. B's 404 would have confirmed every answer while A
    still opened; the line now says only that the server stops serving them at its next fetch,
    and A still opens until then."""
    repo, store, base, zab_share = rig
    first = answered(repo, 1, "README.md")
    assert get(f"{base}/alice/{first}/README.md")[0] == 200
    answered(repo, 2, "paper/main.pdf")  # never opened
    with store.history_lock:  # as after a failed fetch
        store.failed_fetch["alice"] = False
        store.last_fetch["alice"] = time.monotonic() + 60
    monkeypatch.setattr(s, "WAIT_S", 1.0)
    assert zab_share("--revoke-answers") == 0
    assert "(2 answers): their refs are deleted on GitHub and here, and the file server" in (
        capsys.readouterr().out
    )
    assert get(f"{base}/alice/{first}/README.md")[0] == 200  # until the server's next fetch

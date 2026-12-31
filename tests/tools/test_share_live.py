"""`zab share --live NAME PATH…` (#1109): a share as `zab share` makes one, and the live ref
`refs/zab/live/<NAME>/<token>` moved to it, its token made once per name and read back from
GitHub; revoked with the shares made under it. Offline, through `test_share`'s fake ssh and fake
file server, whose redirect follows the bare repository's live ref."""

from __future__ import annotations

import asyncio
import re
import shutil

import httpx
import pytest

from tools.test_share import BASE, ORIGIN, files, shares, vm  # noqa: F401 - the fixture
from workspace.conftest import run_git
from zab.core.types import CommandResult
from zab.tools import share as s

TOKEN = re.compile(r"[0-9a-f]{32}")


def lives(bare) -> dict[str, str]:
    """GitHub's live refs: `<NAME>/<token>` → commit."""
    out = run_git(bare, "for-each-ref", "--format=%(refname) %(objectname)", "refs/zab/live/")
    return {
        r.removeprefix("refs/zab/live/"): sha for r, sha in (x.split() for x in out.splitlines())
    }


@pytest.fixture
def live(vm, monkeypatch):  # noqa: F811 - the fixture imported above
    """`zab share` with a fake redirect: the live URL's token's ref on the bare repository, as a
    server that followed it at once would answer (`follows`), or `moved` set to False."""
    repo, bare, server, _ = vm
    state = {"moved": True, "located": []}

    def locate(url, timeout):
        state["located"].append(url)
        token = re.search(r"/live/([0-9a-f]{32})/", url)[1]
        found = [sha for ref, sha in lives(bare).items() if ref.endswith("/" + token)]
        if not found:
            return 404, ""
        return 302, f"/alice/{found[0] if state['moved'] else '0' * 40}/x"

    def zab_live(*argv):
        return s.main([*argv, "--config", str(repo.parent / "config.toml")], http=server,
                      locate=locate)  # fmt: skip

    return repo, bare, server, zab_live, state


def test_the_first_run_makes_a_token_and_a_share_and_the_second_moves_it(live, capsys):
    repo, bare, server, zab_live, state = live
    assert zab_live("--live", "dash", "paper/main.pdf") == 0, capsys.readouterr().err
    out = capsys.readouterr().out.splitlines()
    [(ref, first)] = lives(bare).items()
    label, token = ref.split("/")
    assert label == "dash" and TOKEN.fullmatch(token)
    assert out[0] == f"{BASE}/alice/live/{token}/paper/main.pdf"
    assert out[2] == f"This version alone: {BASE}/alice/{first}/paper/main.pdf"
    assert "`zab share --revoke dash`" in out[-1]
    [(name, sha)] = shares(bare).items()
    assert sha == first and re.fullmatch(
        r"refs/zab/shares/live\.dash\.\d{8}-\d{6}-[0-9a-f]{8}", name
    )
    message = run_git(bare, "log", "-1", "--format=%B", sha)
    token = lives(bare).popitem()[0].split("/")[1]
    assert f"\nLive: dash\nOpens: {token} paper/main.pdf\nPath: paper/main.pdf\n" in message
    assert files(bare, sha) == {"paper/main.pdf"}
    recheck = f"{BASE}/_zab/recheck/alice/live/{token}"
    assert server.calls == [("HEAD", f"{BASE}/alice/{first}/paper/main.pdf"), ("POST", recheck)]
    assert state["located"] == [out[0]]
    # the token is a ref on GitHub alone: no local ref, nothing in the working tree
    assert run_git(repo, "for-each-ref", "refs/zab/live/") == ""
    assert run_git(repo, "status", "--porcelain") == ""
    (repo / "paper" / "main.pdf").write_bytes(b"%PDF-1.7 version 2\n")
    assert zab_live("--live", "dash", "paper/main.pdf") == 0, capsys.readouterr().err
    assert capsys.readouterr().out.splitlines()[0] == out[0]  # the same URL
    [(ref2, second)] = lives(bare).items()
    assert ref2 == ref and second != first
    assert run_git(bare, "show", f"{second}:paper/main.pdf") == "%PDF-1.7 version 2"
    assert set(shares(bare).values()) == {first, second}  # the version before stays


def test_the_token_is_read_from_github_on_another_vm_and_differs_per_name(
    live, capsys, tmp_path, monkeypatch
):
    """A spare hand-over or a rebuilt VM clones the repository: the token comes from GitHub."""
    repo, bare, _server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    url = capsys.readouterr().out.splitlines()[0]
    shutil.rmtree(repo)
    run_git(tmp_path, "clone", "-q", str(bare), str(repo))
    run_git(repo, "remote", "set-url", "origin", ORIGIN)
    monkeypatch.chdir(repo)
    (repo / "README.md").write_text("on the new VM\n")
    assert zab_live("--live", "dash", "README.md") == 0, capsys.readouterr().err
    assert capsys.readouterr().out.splitlines()[0] == url
    assert zab_live("--live", "other", "README.md") == 0
    other = capsys.readouterr().out.splitlines()[0]
    assert other != url and len({ref.split("/")[1] for ref in lives(bare)}) == 2


def test_github_unreadable_makes_no_new_token_and_pushes_nothing(live, capsys, monkeypatch):
    _repo, bare, server, zab_live, _ = live

    async def unreadable(ws, top, remote, prefix=s.SHARE_REFS):
        raise s.ShareError("GitHub can't be read: unreachable")

    monkeypatch.setattr(s, "on_github", unreadable)
    assert zab_live("--live", "dash", "README.md") == 1
    assert "GitHub can't be read" in capsys.readouterr().err
    assert lives(bare) == {} and shares(bare) == {} and not server.calls


def test_a_server_that_doesnt_follow_says_so_and_keeps_the_share(live, capsys):
    """The message fits a first run, which has no version before (the review of #1111, F6),
    and a move."""
    _repo, bare, _server, zab_live, state = live
    state["moved"] = False
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "didn't move the live link dash to the new version (it redirects elsewhere)" in err
    [(ref, sha)] = lives(bare).items()
    fixed = f"{BASE}/alice/live/{ref.split('/')[1]}/README.md"
    assert f"its URL, {fixed}, answers Not found until the server's next check" in err
    assert "the one before" not in err
    assert f"The new version alone: {BASE}/alice/{sha}/README.md" in err
    assert list(shares(bare).values()) == [sha]  # the server's next check takes it
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "it opens the one before until the server's next check" in err


def test_a_share_the_server_doesnt_serve_is_withdrawn(live, capsys):
    """A first run's live ref is deleted with it (#1219): it named no share before."""
    _repo, bare, server, zab_live, _ = live
    server.answer = lambda method, url: 404
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "didn't serve the new share (HTTP 404), so it was withdrawn and no link was made" in err
    assert shares(bare) == {} and lives(bare) == {}


def test_a_failed_opening_puts_the_live_link_back_then_withdraws_the_share(live, capsys):
    """#1219, item 1: the server moves the link during the opening, which may have succeeded
    though its 200 never came (a slow gate past the HEAD's timeout, then a lost retry). The run
    withdrew the share and left the live ref on it, so the hourly check revoked the share the
    link named, and the link answered 404 until the next run. Now the live ref goes back to the
    version before, and the server is asked to follow it, before the share is withdrawn."""
    repo, bare, server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    [(ref, first)] = lives(bare).items()
    capsys.readouterr()
    server.calls.clear()
    server.answer = lambda method, url: 0 if method == "HEAD" else 200  # no answer in time
    (repo / "README.md").write_text("version 2\n")
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "so it was withdrawn, and the live link dash's ref put back on GitHub to the " in err
    assert "which the file server follows at that recheck or its next check that reaches" in err
    # the server may serve it until it checks it, and the run says so (#1287, item 8)
    assert "no new version was shared" not in err
    assert "this version's own URL may open until the server checks it" in err
    assert lives(bare) == {ref: first} and list(shares(bare).values()) == [first]
    token = ref.split("/")[1]
    assert server.calls[-1] == ("POST", f"{BASE}/_zab/recheck/alice/live/{token}")


def test_a_live_link_that_cant_be_put_back_keeps_its_share(live, capsys, monkeypatch):
    """#1219, item 1: with the live ref still on the new share, the share stays, since the link
    may lead to it, and the run says so."""
    repo, bare, server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    capsys.readouterr()
    server.answer = lambda method, url: 503 if method == "HEAD" else 200
    real, leased = s.push, []

    async def refused(ws, top, *refspecs, atomic=False, leases=()):
        leased.extend([atomic] if leases else [])
        if len(leased) == 2 and leases:  # the put-back's, after the move's
            raise s.ShareError("the push to GitHub failed: ERROR: unreachable")
        await real(ws, top, *refspecs, atomic=atomic, leases=leases)

    monkeypatch.setattr(s, "push", refused)
    (repo / "README.md").write_text("version 2\n")
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "couldn't be put back where it was (the push to GitHub failed" in err
    [(_, second)] = lives(bare).items()
    assert "so this version was kept, since the link may lead to it" in err
    assert f"{BASE}/alice/{second}/README.md" in err and len(shares(bare)) == 2
    assert leased == [True, True]  # the put-back too: every URL or none (Codex round 4)


def test_a_put_back_github_cant_tell_of_names_no_commit_of_a_command(live, capsys, monkeypatch):
    """#1386 item 3: the put-back's push failed, and the reading of GitHub's refs after it was
    cut at its time: its timeout names the whole command, which was printed uncut."""
    _repo, _bare, server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    capsys.readouterr()
    server.answer = lambda method, url: 503 if method == "HEAD" else 200
    real, leased = s.push, []

    async def cut(*args, **kw):
        raise TimeoutError(f"command timed out after 60.0s: ['git', '--attr-source={'4' * 40}']")

    async def refused(ws, top, *refspecs, atomic=False, leases=()):
        leased.extend([atomic] if leases else [])
        if len(leased) == 2 and leases:  # the put-back's, after the move's
            monkeypatch.setattr(s, "on_github", cut)
            raise s.ShareError("the push to GitHub failed: ERROR: unreachable")
        await real(ws, top, *refspecs, atomic=atomic, leases=leases)

    monkeypatch.setattr(s, "push", refused)
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "GitHub can't be read to tell (command timed out" in err and "4" * 40 not in err


def another_run(bare, first):
    """A share another VM's run of the same name made: its commit, its ref pushed."""
    tree = run_git(bare, "rev-parse", f"{first}^{{tree}}")
    other = run_git(bare, "commit-tree", tree, "-m", "zab share live.dash.other")
    run_git(bare, "update-ref", "refs/zab/shares/live.dash.other", other)
    return other


def test_a_failed_opening_keeps_its_share_for_a_run_that_moved_the_link_since(live, capsys):
    """#1219, item 1: the live ref goes back only while it names this run's share
    (`--force-with-lease`), so another run's move since stays. That run read this share as the
    version before and may put the link back to it if its own opening fails, so this share is
    kept, never withdrawn under it (Codex round 1 on #1284)."""
    repo, bare, server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    [(ref, first)] = lives(bare).items()
    other = another_run(bare, first)
    capsys.readouterr()

    def answer(method, url):
        if method == "HEAD":  # meanwhile, that run moves the link on from this one's share
            run_git(bare, "update-ref", f"refs/zab/live/{ref}", other)
            return 503
        return 200

    server.answer = answer
    (repo / "README.md").write_text("version 2\n")
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "another run of `zab share --live dash` has moved the link since" in err
    assert lives(bare) == {ref: other} and len(set(shares(bare).values()) - {first, other}) == 1


def test_a_run_never_overwrites_an_update_made_since_it_read_the_link(live, capsys, monkeypatch):
    """Codex round 1 on #1284: a run read the link at v1; another run then moved it to v2. The
    first run's move, leased on v1, is refused, so v2 stays and nothing is put back past it;
    its share, never linked, is withdrawn."""
    repo, bare, server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    [(ref, first)] = lives(bare).items()
    capsys.readouterr()
    server.calls.clear()
    real, other = s.commit, []

    async def meanwhile(*args, **kw):
        other.append(another_run(bare, first))
        run_git(bare, "update-ref", f"refs/zab/live/{ref}", other[0])
        return await real(*args, **kw)

    async def no_put_back(*args):  # a refused move moved nothing (Codex round 3 on #1284)
        raise AssertionError("nothing to put back")

    monkeypatch.setattr(s, "commit", meanwhile)
    monkeypatch.setattr(s, "put_back", no_put_back)
    (repo / "README.md").write_text("version 2\n")
    assert zab_live("--live", "dash", "README.md") == 1
    assert "the live link couldn't be moved (the push to GitHub failed" in capsys.readouterr().err
    assert lives(bare) == {ref: other[0]} and set(shares(bare).values()) == {first, other[0]}
    assert not [c for c in server.calls if c[0] == "HEAD"]  # never opened


def test_a_put_back_that_landed_lets_the_share_go_whatever_moves_after(live, capsys, monkeypatch):
    """Codex round 3 on #1284: the put-back's push landed, its every lease held, then another
    run moved the link on from the version before. The share was read as "moved" and kept for
    that run, which never read it; a put-back that landed is "back", and the share goes."""
    repo, bare, server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    [(ref, first)] = lives(bare).items()
    other = another_run(bare, first)
    capsys.readouterr()
    server.answer = lambda method, url: 503 if method == "HEAD" else 200
    real = s.push

    leased = []

    async def then_moved(ws, top, *refspecs, atomic=False, leases=()):
        await real(ws, top, *refspecs, atomic=atomic, leases=leases)
        leased.extend([atomic] if leases else [])
        if len(leased) == 2 and leases:  # the put-back, landed; that run moves on from v1
            run_git(bare, "update-ref", f"refs/zab/live/{ref}", other)

    monkeypatch.setattr(s, "push", then_moved)
    (repo / "README.md").write_text("version 2\n")
    assert zab_live("--live", "dash", "README.md") == 1
    assert "so it was withdrawn, and the live link dash's ref put back" in capsys.readouterr().err
    assert lives(bare) == {ref: other} and set(shares(bare).values()) == {first, other}


def test_a_move_whose_answer_was_lost_keeps_its_share_for_a_run_that_moved_on(
    live, capsys, monkeypatch
):
    """Codex round 2 on #1284: GitHub took the move, but its answer was lost, so the run can't
    tell that it landed. Another run then read this share as its version before and moved on
    from it; this share is kept for that run, as after a move known to have landed. Only a
    lease's refusal ("stale info"), which lands nothing, lets it go."""
    repo, bare, _server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    [(ref, first)] = lives(bare).items()
    other = another_run(bare, first)
    capsys.readouterr()
    real = s.push

    leased = []

    async def lost(ws, top, *refspecs, atomic=False, leases=()):
        await real(ws, top, *refspecs, atomic=atomic, leases=leases)
        leased.extend([atomic] if leases else [])
        if len(leased) == 1 and leases:  # the move: it landed, then the connection dropped
            run_git(bare, "update-ref", f"refs/zab/live/{ref}", other)  # that run, meanwhile
            raise s.ShareError("the push to GitHub failed: Connection reset by peer")

    monkeypatch.setattr(s, "push", lost)
    (repo / "README.md").write_text("version 2\n")
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "another run of `zab share --live dash` has moved the link since" in err
    assert lives(bare) == {ref: other} and len(set(shares(bare).values()) - {first, other}) == 1


def test_a_move_whose_answer_was_lost_keeps_its_share_though_put_back(live, capsys, monkeypatch):
    """Codex round 4 on #1284: a move whose answer was lost may still land after the put-back,
    which then finds the ref as it was and succeeds; withdrawing the share would leave the link
    on a withdrawn share once the move lands. The share is kept, and the run says why."""
    repo, bare, _server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    [(ref, first)] = lives(bare).items()
    capsys.readouterr()
    real, leased = s.push, []

    async def lost(ws, top, *refspecs, atomic=False, leases=()):
        leased.extend([atomic] if leases else [])
        if len(leased) == 1 and leases:  # the move: no answer, and not landed yet
            raise TimeoutError()
        await real(ws, top, *refspecs, atomic=atomic, leases=leases)

    monkeypatch.setattr(s, "push", lost)
    (repo / "README.md").write_text("version 2\n")
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "but the move's answer was lost and it may land yet, so this version was kept" in err
    # not removed until a run has moved the link on from it (Codex round 5 on #1284)
    assert "Don't remove this version before that run has succeeded" in err
    assert lives(bare) == {ref: first} and len(shares(bare)) == 2


def test_a_failed_opening_withdraws_its_share_once_a_revoke_took_the_link(live, capsys):
    """#1287, item 4 (Codex round 6 on #1284): a `--revoke` listed the shares before this run
    pushed its own, then deleted the live ref and those shares while this run's opening failed.
    The put-back found the token gone, read it as another run's move, and kept this run's share,
    whose URL then opened after the revoke had said the link no longer opens. Every token's ref
    gone after a move that landed is the link revoked, which no run puts back: the share goes."""
    repo, bare, server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    [(ref, _first)] = lives(bare).items()
    listed, revoked = dict(shares(bare)), []
    capsys.readouterr()

    def answer(method, url):
        if method == "HEAD" and "/live/" not in url:
            if not revoked:  # meanwhile, `zab share --revoke dash`
                revoked.append(True)
                for gone in (f"refs/zab/live/{ref}", *listed):
                    run_git(bare, "update-ref", "-d", gone)
            return 503
        return 200

    server.answer = answer
    (repo / "README.md").write_text("version 2\n")
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    # GitHub's refs are gone; the server may still lead there until a recheck succeeds (Codex
    # round 2 on #1334)
    assert "the live link dash's refs that this run tried to move are gone from GitHub (" in err
    assert "may still open until the server's recheck or its next check" in err
    assert lives(bare) == {} and shares(bare) == {}


def test_a_lost_move_withdraws_its_share_once_a_revoke_took_the_link(live, capsys, monkeypatch):
    """Codex round 1 on #1334: as the test above, with the move's answer lost: a later run's
    move is leased on the commits the link named before, so it can't land on refs a revoke has
    deleted, and the share goes even though the move's outcome is unknown."""
    repo, bare, _server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    [(ref, _first)] = lives(bare).items()
    listed, real, leased = dict(shares(bare)), s.push, []
    capsys.readouterr()

    async def lost(ws, top, *refspecs, atomic=False, leases=()):
        leased.extend([atomic] if leases else [])
        if len(leased) == 1 and leases:  # the move: no answer; meanwhile `--revoke dash`
            for gone in (f"refs/zab/live/{ref}", *listed):
                run_git(bare, "update-ref", "-d", gone)
            raise TimeoutError()
        await real(ws, top, *refspecs, atomic=atomic, leases=leases)

    monkeypatch.setattr(s, "push", lost)
    (repo / "README.md").write_text("version 2\n")
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    # GitHub's refs are gone; the server may still lead there until a recheck succeeds (Codex
    # round 2 on #1334)
    assert "the live link dash's refs that this run tried to move are gone from GitHub (" in err
    assert "may still open until the server's recheck or its next check" in err
    # as `--revoke` says: a repository deleted first keeps it served (#1360, Codex on #1334)
    # and what goes when, with the link to look at (#1386 item 4): the version only at a check
    # after its own ref's withdrawal, its URL, which no one was given, never printed
    token = ref.split("/")[1]
    assert f"The link, {BASE}/alice/live/{token}/README.md, may still open until" in err
    assert "which the server may have taken, until that next check" in err
    assert "don't delete the repository before the link answers Not found, and to be sure" in err
    assert not re.search(r"[0-9a-f]{40}", err)
    assert lives(bare) == {} and shares(bare) == {}


def test_a_first_runs_lost_move_says_which_url_shows_it_moved_on(live, capsys, monkeypatch):
    """#1287, item 5 (Codex round 6 on #1284): after a first run whose move's answer was lost,
    the next run may find no token, the first still in flight, and make another; the delayed
    move then lands on the version that run's success told the owner they could remove. The
    message says to keep it until a run prints this link's own URL."""
    _repo, bare, _server, zab_live, _ = live
    real, leased = s.push, []

    async def lost(ws, top, *refspecs, atomic=False, leases=()):
        leased.extend([atomic] if leases else [])
        if len(leased) == 1 and leases:  # the first run's move: no answer, not landed yet
            raise TimeoutError()
        await real(ws, top, *refspecs, atomic=atomic, leases=leases)

    monkeypatch.setattr(s, "push", lost)
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "but the move's answer was lost and it may land yet, so this version was kept" in err
    url = re.search(rf"{BASE}/alice/live/[0-9a-f]{{32}}/README\.md", err)
    # (Codex round 1 on #1334: with two first runs' tokens, a run prints only the smaller's)
    # both, since a later run's move may be put back (Codex round 2 on #1334)
    assert url and "before a later run has succeeded and this link's URL, " in err
    assert f"{url[0]}, leads to that run's version" in err
    assert lives(bare) == {} and len(shares(bare)) == 1


def test_a_move_github_refuses_withdraws_its_share(live, capsys):
    """#1287, item 9 (Codex round 7 on #1284): two runs can pass git's own check of their
    leases before either lands; GitHub then refuses the loser's move outright, which git says as
    `[remote rejected]`, not `(stale info)`, and the run took it for a lost answer and kept its
    share. `--porcelain` tells a refusal (`[rejected]` or `[remote rejected]` for every ref)
    from a push whose outcome is unknown: refused, nothing landed, and the share goes."""
    repo, bare, _server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    before = (dict(lives(bare)), dict(shares(bare)))
    hook = bare / "hooks" / "pre-receive"
    hook.write_text(
        "#!/bin/sh\nwhile read old new ref; do case $ref in refs/zab/live/*) "
        "echo declined >&2; exit 1;; esac; done\n"
    )
    hook.chmod(0o755)
    capsys.readouterr()
    (repo / "README.md").write_text("version 2\n")
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "[remote rejected]" in err and "so it was withdrawn and no link was made" in err
    assert (lives(bare), shares(bare)) == before


def test_a_push_cut_at_its_time_is_said_without_the_command(live, capsys, monkeypatch):
    """Codex round 1 on #1373: the workspace's `TimeoutError` names the whole command, a live
    move's leases with the link's token and commits among it, and `made` printed it. A push
    cut at its time is a `ShareError` in fixed words, its outcome unknown as before (not
    `Stale`); and `main`'s last resort cuts any token or commit from a timeout it prints."""
    token, old = "5b" * 16, "40" * 20

    async def git(ws, *args, **kw):
        raise TimeoutError(f"command timed out after 120s: {list(args)}")

    monkeypatch.setattr(s.g, "git", git)
    ref = f"refs/zab/live/race/{token}"
    with pytest.raises(s.ShareError) as cut:
        asyncio.run(s.push(None, "/", f"{'86' * 20}:{ref}", atomic=True, leases=(f"{ref}:{old}",)))
    assert not isinstance(cut.value, s.Stale)
    assert str(cut.value) == "the push to GitHub didn't finish (TimeoutError)"
    *_, zab_live, _ = live

    async def fetch_cut(*args, **kw):  # another git command's timeout, as `opened_before`'s
        raise TimeoutError(f"command timed out after 60s: ['git', 'fetch', '{ref}']")

    monkeypatch.setattr(s, "run", fetch_cut)
    assert zab_live("--list") == 1
    err = capsys.readouterr().err
    assert token not in err and "zab share: TimeoutError: " in err and "race/…" in err


def test_githubs_refusal_of_a_lease_is_said_without_its_token_or_commits(monkeypatch):
    """#1360 item 8: GitHub's refusal of an atomic lease that git's own check passed, as seen
    live on #1334 (DECISIONS' verification log, 2026-12-07), quotes the live ref, whose last
    part is the link's token, and the commits it found and expected. The run reads it as a
    refusal, `Stale`, and says it with each of them cut."""
    token, new, old = "5b" * 16, "86" * 20, "40" * 20
    ref = f"refs/zab/live/race/{token}"
    why = f"[remote rejected] (cannot lock ref '{ref}': is at {new} but expected {old})"

    async def git(ws, *args, **kw):
        out = f"To github.com:MathAgents/alice.git\n!\t{new}:{ref}\t{why}\nDone\n"
        return CommandResult(exit_code=1, stdout=out, stderr="")

    monkeypatch.setattr(s.g, "git", git)
    with pytest.raises(s.Stale) as refused:
        asyncio.run(s.push(None, "/", f"{new}:{ref}", atomic=True, leases=(f"{ref}:{old}",)))
    said = str(refused.value)
    assert said == (
        "the push to GitHub failed: [remote rejected] (cannot lock ref "
        "'refs/zab/live/race/…': is at … but expected …)"
    )


def test_list_then_revoke_by_name_takes_the_shares_made_under_it(live, capsys):
    repo, bare, server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    assert zab_live("--live", "dash", "README.md") == 0
    assert zab_live("README.md") == 0  # an ordinary share, which stays
    capsys.readouterr()
    [kept] = [sha for ref, sha in shares(bare).items() if "/live." not in ref]
    [(ref, newest)] = lives(bare).items()
    token = ref.split("/")[1]
    assert zab_live("--list") == 0
    listed = capsys.readouterr().out.splitlines()
    assert listed[0].startswith("live dash · ") and listed[0].endswith(
        f"· README.md · {BASE}/alice/live/{token}/README.md"
    )
    assert len(listed) == 4
    server.calls.clear()
    server.answer = lambda method, url: 404 if method == "HEAD" else 200
    assert zab_live("--revoke", "dash") == 0
    out = capsys.readouterr().out
    assert out.startswith("Revoked the live link dash, live.dash.") and "no longer opens" in out
    assert lives(bare) == {} and list(shares(bare).values()) == [kept]
    assert run_git(repo, "for-each-ref", "refs/zab/shares/live.") == ""
    # the live link's recheck answered 200, which checked every share: no share recheck, and
    # the link and every version probed
    assert server.calls[0] == ("POST", f"{BASE}/_zab/recheck/alice/live/{token}")
    assert [m for m, _ in server.calls[1:]] == ["HEAD"] * 3
    probed = {u for _, u in server.calls[1:]}
    assert {f"{BASE}/alice/live/{token}/", f"{BASE}/alice/{newest}/"} <= probed


@pytest.mark.parametrize("how", ["link", "flag"])
def test_revoke_by_the_live_link_or_with_live(live, capsys, how):
    _repo, bare, server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    url = capsys.readouterr().out.splitlines()[0]
    server.answer = lambda method, url: 404 if method == "HEAD" else 200
    argv = ("--revoke", url) if how == "link" else ("--live", "dash", "--revoke")
    assert zab_live(*argv) == 0
    assert lives(bare) == {} and shares(bare) == {}


def test_a_live_link_the_server_still_follows_after_the_revoke_says_so(live, capsys):
    *_, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    capsys.readouterr()
    assert zab_live("--revoke", "dash") == 0  # the fake server answers 200 to everything
    assert "but the file server still served it just now" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv",
    [
        ("--live", "bad.name", "README.md"),
        ("--live", "../x", "README.md"),
        ("--live", "x" * 65, "README.md"),
        ("--live", "dash"),
        ("--live", "dash", "--list"),
        ("--live", "dash", "--revoke", "other"),
        ("--revoke",),
    ],
)
def test_the_command_line_of_live(live, argv):
    *_, zab_live, _ = live
    with pytest.raises(SystemExit) as done:
        zab_live(*argv)
    assert done.value.code == 2


def test_a_server_without_live_links_fails_the_run_at_once(live, capsys):
    """An older files host answers the live recheck 404: no 45 seconds' wait."""
    _repo, _bare, server, zab_live, state = live
    server.answer = lambda method, url: 404 if method == "POST" else 200
    assert zab_live("--live", "dash", "README.md") == 1
    assert "HTTP 404, so it may not serve live links yet" in capsys.readouterr().err
    assert state["located"] == [] and [m for m, _ in server.calls] == ["HEAD", "POST", "POST"]
    assert server.calls[-1][1].endswith("/_zab/recheck/alice/live/probe")  # 404: no live links


def test_a_link_revoked_on_the_server_says_how_to_make_a_new_one(live, capsys):
    """The review of #1111 (F7): a deployer's `unshare` revoked the token; the server, which
    has live links (its probe's 400), answers its recheck 404. Every later run said "may not
    serve live links yet"; it says what happened and what to run."""
    _repo, _bare, server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    server.answer = lambda method, url: (
        (400 if url.endswith("/probe") else 404) if method == "POST" else 200
    )
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "won't follow the live link dash: it was revoked there, by the organizers" in err
    assert "run `zab share --revoke dash`, then `zab share --live dash …` again" in err
    assert "may not serve live links" not in err


def test_a_first_runs_404_is_no_revocation_by_the_organizers(live, capsys):
    """#1219, item 4: a first run's token was just made, so no one can have revoked it. Its 404
    is a link the server doesn't hold yet (a move cut short, an opening at a server before
    #1112), which was reported as the organizers' revocation, with advice to revoke the name.
    It is followed until the run's time is up, then reported as a move not taken yet."""
    _repo, bare, server, zab_live, state = live
    server.answer = lambda method, url: (
        (400 if url.endswith("/probe") else 404) if method == "POST" else 200
    )
    state["moved"] = False
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "the organizers" not in err and "--revoke" not in err
    assert "(its recheck answered HTTP 404: the server doesn't hold the link yet)" in err
    [ref] = lives(bare)
    assert f"its URL, {BASE}/alice/live/{ref.split('/')[1]}/README.md, answers Not found" in err
    assert sum(u.endswith("/probe") for _, u in server.calls) == 1  # asked once


def test_a_revoke_whose_push_fails_deletes_nothing_and_can_run_again(live, capsys, monkeypatch):
    """Codex round 1 on #1111: the live ref and its shares go in one atomic push, so a failed
    revoke leaves everything that the same command needs to find them again."""
    _repo, bare, server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    assert zab_live("--live", "dash", "README.md") == 0
    before = (lives(bare), shares(bare))
    real = s.push

    async def refused(ws, top, *refspecs, atomic=False):
        assert atomic and len(refspecs) == 3  # the live ref and both shares, together
        raise s.ShareError("the push to GitHub failed: ERROR: unreachable")

    monkeypatch.setattr(s, "push", refused)
    assert zab_live("--revoke", "dash") == 1
    assert "wasn't revoked: the push to GitHub failed" in capsys.readouterr().err
    assert (lives(bare), shares(bare)) == before
    monkeypatch.setattr(s, "push", real)
    server.answer = lambda method, url: 404 if method == "HEAD" else 200
    assert zab_live("--revoke", "dash") == 0
    assert lives(bare) == {} and shares(bare) == {}


def test_the_shares_of_a_name_whose_live_ref_is_gone_are_still_revoked_by_it(live, capsys):
    """Every version found by the name is rechecked and probed (Codex round 2 on #1111): the
    server's share recheck checks one share, and there is no live recheck without the token."""
    _repo, bare, server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    assert zab_live("--live", "dash", "README.md") == 0
    versions = sorted(shares(bare).values())
    [ref] = lives(bare)
    run_git(bare, "update-ref", "-d", f"refs/zab/live/{ref}")
    server.calls.clear()
    server.answer = lambda method, url: 404 if method == "HEAD" else 200
    assert zab_live("--revoke", "dash") == 0
    out = capsys.readouterr().out
    assert "Revoked live.dash." in out and "no longer opens" in out and shares(bare) == {}
    assert sorted(u.rsplit("/", 1)[1] for m, u in server.calls if m == "POST") == versions
    assert sorted(u.split("/")[4] for m, u in server.calls if m == "HEAD") == versions
    # one still served: said so
    server.answer = lambda method, url: 200
    assert zab_live("--live", "other", "README.md") == 0
    assert zab_live("--live", "other", "README.md") == 0
    [ref] = [r for r in lives(bare) if r.startswith("other/")]
    run_git(bare, "update-ref", "-d", f"refs/zab/live/{ref}")
    kept = sorted(shares(bare).values())[0]
    server.answer = lambda method, url: 200 if method == "POST" or kept in url else 503
    assert zab_live("--revoke", "other") == 0
    assert "but the file server still served it just now" in capsys.readouterr().out


def test_the_revocations_checks_and_probes_share_their_deadlines(live, capsys, monkeypatch):
    """Codex round 3 on #1111: with a files host that doesn't answer, the versions found by the
    name cost the rechecks' `WAIT_S` and the probes' 40 seconds in all, then are unconfirmed."""
    repo, bare, _server, zab_live, _ = live
    for _ in range(3):
        assert zab_live("--live", "dash", "README.md") == 0
    [ref] = lives(bare)
    run_git(bare, "update-ref", "-d", f"refs/zab/live/{ref}")
    capsys.readouterr()
    clock, waited = [0.0], []
    monkeypatch.setattr(s.time, "monotonic", lambda: clock[0])

    def unreachable(method, url, timeout):
        waited.append((method, timeout))
        clock[0] += timeout  # each call waits out its whole timeout
        raise httpx.ConnectTimeout("no answer")

    config = str(repo.parent / "config.toml")
    assert s.main(["--revoke", "dash", "--config", config], http=unreachable) == 0
    out = capsys.readouterr().out
    assert "can't tell yet whether the link still opens (no answer in time). Open" in out
    assert shares(bare) == {}
    assert sum(t for _, t in waited) <= s.WAIT_S + 40.0 + 1
    assert [m for m, _ in waited].count("HEAD") == 1  # the probes' 40 seconds, spent at once


def test_a_quick_first_check_leaves_the_others_only_what_is_left(live, capsys, monkeypatch):
    """Codex, after main's merge into #1111: a recheck that answers after 39 seconds leaves the
    next one 6, not a budget of its own, so the checks and the probes still take `WAIT_S` and
    40 seconds in all."""
    repo, bare, _server, zab_live, _ = live
    for _ in range(3):
        assert zab_live("--live", "dash", "README.md") == 0
    [ref] = lives(bare)
    run_git(bare, "update-ref", "-d", f"refs/zab/live/{ref}")
    capsys.readouterr()
    monkeypatch.setattr(s, "WAIT_S", 45.0)  # the real budget: the rig's is 1 second
    monkeypatch.setattr(s.time, "sleep", lambda _: None)
    clock, waited = [0.0], []
    monkeypatch.setattr(s.time, "monotonic", lambda: clock[0])

    def slow(method, url, timeout):
        waited.append((method, timeout))
        if len(waited) == 1:
            clock[0] += 39.0  # the first recheck answers, late
            return 200
        clock[0] += timeout  # the rest wait out their whole timeout
        raise httpx.ConnectTimeout("no answer")

    config = str(repo.parent / "config.toml")
    assert s.main(["--revoke", "dash", "--config", config], http=slow) == 0
    assert shares(bare) == {}
    assert sum(t for _, t in waited) <= s.WAIT_S + 40.0 + 1
    assert all(t <= 6.0 for m, t in waited[1:] if m == "POST")


@pytest.mark.parametrize("recheck", [200, 404])
def test_a_slow_recheck_leaves_the_next_request_only_what_is_left(monkeypatch, recheck):
    """Codex round 6 on #1111: after a recheck that answers in 39 of the 45 seconds, the
    redirect's probe (after 200) or the live-links probe (after 404) gets the 6 left, not
    another 40."""
    monkeypatch.setattr(s, "WAIT_S", 45.0)
    monkeypatch.setattr(s.time, "sleep", lambda _: None)
    clock, timeouts = [0.0], []
    monkeypatch.setattr(s.time, "monotonic", lambda: clock[0])

    def http(method, url, timeout):
        timeouts.append(timeout)
        if len(timeouts) == 1:
            clock[0] += 39.0
            return recheck
        clock[0] += timeout
        raise httpx.ConnectTimeout("no answer")

    def locate(url, timeout):
        timeouts.append(timeout)
        clock[0] += timeout
        raise httpx.ConnectTimeout("no answer")

    _said, refused = s.follows(http, locate, f"{BASE}/_zab/recheck/alice/live/x", "u", "0" * 40)
    assert not refused and timeouts[1] <= 6.0 and clock[0] <= s.WAIT_S + 1


def test_a_move_the_open_made_is_confirmed_though_the_recheck_answers_503(monkeypatch):
    """The review of #1213 (B1): someone holding the link keeps its recheck's 10 seconds taken,
    so the recheck answers 503 all along; the server moved the link at the share's opening
    (#1112), and the redirect, looked at after the 503, confirms it at once."""
    monkeypatch.setattr(s.time, "sleep", lambda _: None)
    sha, calls = "ab" * 20, []

    def http(method, url, timeout):
        calls.append(method)
        return 503

    def locate(url, timeout):
        calls.append("HEAD")
        return 302, f"/alice/{sha}/dash.html"

    assert s.follows(http, locate, f"{BASE}/_zab/recheck/alice/live/x", "u", sha) == ("", False)
    assert calls == ["POST", "HEAD"]

    def elsewhere(url, timeout):  # not moved: the recheck's answer is what the run reports
        return 302, f"/alice/{'cd' * 20}/dash.html"

    monkeypatch.setattr(s, "WAIT_S", 4.0)
    said, refused = s.follows(http, elsewhere, f"{BASE}/_zab/recheck/alice/live/x", "u", sha)
    assert (said, refused) == ("its recheck answered HTTP 503", False)


def race(live, monkeypatch):
    """Two first runs of `dash` at once, the second not seeing the first's token: one shares
    a.html under the smaller token, the other b.html under `OTHER`, each URL given out."""
    repo, bare, _server, zab_live, _ = live
    (repo / "a.html").write_text("a\n")
    (repo / "b.html").write_text("b\n")
    assert zab_live("--live", "dash", "a.html") == 0
    [(ref, first)] = lives(bare).items()
    run_git(bare, "update-ref", "-d", f"refs/zab/live/{ref}")  # not seen by the other run
    real = s.secrets.token_hex
    monkeypatch.setattr(s.secrets, "token_hex", lambda n: OTHER if n == 16 else real(n))
    assert zab_live("--live", "dash", "b.html") == 0
    monkeypatch.setattr(s.secrets, "token_hex", real)
    run_git(bare, "update-ref", f"refs/zab/live/{ref}", first)
    return ref.split("/")[1]


OTHER = "f" * 32  # the racing run's token, larger: `min` keeps the first


def test_every_token_of_a_name_moves_and_keeps_its_path(live, capsys, monkeypatch):
    """Codex rounds 1 and 4 after the review of #1111: two first runs at once may each have made
    a token, and both URLs were given out; each later run must share both URLs' paths, moves
    both, carries both paths, and asks each token's recheck."""
    _repo, bare, server, zab_live, _ = live
    token = race(live, monkeypatch)
    capsys.readouterr()
    before = (lives(bare), shares(bare))
    assert zab_live("--live", "dash", "a.html") == 2  # b.html, OTHER's path, left out
    assert "opens b.html, which this run doesn't share" in capsys.readouterr().err
    assert (lives(bare), shares(bare)) == before
    server.calls.clear()
    assert zab_live("--live", "dash", "a.html", "b.html") == 0
    assert capsys.readouterr().out.splitlines()[0].endswith(f"/live/{token}/a.html")
    [newest] = set(lives(bare).values())
    message = run_git(bare, "log", "-1", "--format=%B", newest)
    assert f"Opens: {token} a.html\nOpens: {OTHER} b.html\n" in message
    assert ("POST", f"{BASE}/_zab/recheck/alice/live/{OTHER}") in server.calls
    assert zab_live("--live", "dash", "b.html") == 2  # still carried


def test_list_prints_the_url_given_out(live, capsys):
    """Codex round 4 after the review of #1111: `--list` builds each URL from the path it was
    given out with, never the current version's own paths."""
    repo, _bare, _server, zab_live, _ = live
    (repo / "a.html").write_text("a\n")
    (repo / "b.html").write_text("b\n")
    assert zab_live("--live", "dash", "a.html", "b.html") == 0
    url = capsys.readouterr().out.splitlines()[0]
    assert url.endswith("/")  # the root
    assert zab_live("--live", "dash", "a.html") == 0
    capsys.readouterr()
    assert zab_live("--list") == 0
    [line] = [x for x in capsys.readouterr().out.splitlines() if x.startswith("live ")]
    assert line.endswith(f"· a.html · {url}")


def test_a_live_recheck_at_503_throughout_leaves_the_links_target_its_time(
    live, capsys, monkeypatch
):
    """#1219, item 3: with the hour's listings spent, the live recheck answers 503 all along.
    `--revoke` retried it for all but 3 of its 45 seconds, and the share rechecks then had one
    try at most, the oldest version's first. It now asks the live one alone for 11 seconds
    only, past the token's 10 (Codex round 1 on #1284, the next test), then with the shares',
    the link's current target first, each round while a share's is still open; the other
    versions once the target has answered (#1287)."""
    token, target, versions, revoke = timed_revoke(live, capsys, monkeypatch)
    rechecked, calls = set(), []

    def busy(clock, method, url, timeout):
        calls.append((clock[0], method, url.rsplit("/", 2)[-2:]))
        if method == "POST" and "/live/" in url:
            clock[0] += 2.0
            return 503
        clock[0] += 1.0
        if method == "HEAD":  # what the rechecks revoked answers 404
            stopped = target if "/live/" in url else url.rstrip("/").rsplit("/", 1)[1]
            return 404 if stopped in rechecked else 200
        if url.endswith(target) and not any(u[-1] == target for *_, u in calls[:-1]):
            return 503  # its own 10 seconds, taken: the next round's
        rechecked.add(url.rsplit("/", 1)[1])
        return 200

    assert revoke(busy) == 0
    assert "the link no longer opens" in capsys.readouterr().out
    posts = [(at, u[-1]) for at, m, u in calls if m == "POST"]
    first_share = next(at for at, u in posts if u != token)
    assert first_share >= 11 and all(u == token for at, u in posts if at < first_share)
    shared = [u for _, u in posts if u != token]
    assert shared[:2] == [target, target] and set(shared[2:]) == versions - {target}
    assert len(shared) == 4 and rechecked == versions


def test_a_live_rechecks_404_confirms_no_version_of_its_own(live, capsys, monkeypatch):
    """Codex round 1 on #1743: the link's recheck found its token revoked, a 404, and the
    versions' answered 503, the server unable to read their refs: the run said that the link no
    longer opens, and each version's own link opened again after the repair."""
    _token, _target, _versions, revoke = timed_revoke(live, capsys, monkeypatch)

    def unlisted(clock, method, url, timeout):
        clock[0] += 1.0
        return 503 if method == "POST" and "/live/" not in url else 404

    assert revoke(unlisted) == 0
    assert "the link doesn't open now, but may again until" in capsys.readouterr().out


def test_a_live_recheck_past_its_tokens_10_seconds_spends_no_shares_recheck(
    live, capsys, monkeypatch
):
    """Codex round 1 on #1284: a revocation right after a run finds the token's 10 seconds held
    by the run's own recheck. A file server before #1219 spends one of the repository's rechecks
    an hour on each share's recheck, but one on the live recheck for every share, so the live
    one is asked alone until those 10 seconds are past."""
    token, _target, _versions, revoke = timed_revoke(live, capsys, monkeypatch)
    calls = []

    def cooling(clock, method, url, timeout):
        calls.append((method, url))
        clock[0] += 1.0
        if method == "POST":
            return 503 if clock[0] < 10 else 200
        return 404

    assert revoke(cooling) == 0
    assert "the link no longer opens" in capsys.readouterr().out
    assert {u.rsplit("/", 1)[1] for m, u in calls if m == "POST"} == {token}


def test_a_slow_live_recheck_leaves_the_links_target_its_try(live, capsys, monkeypatch):
    """Codex round 2 on #1284: a live recheck that takes each request's whole timeout took 40 of
    the 45 seconds at its first try, then the 5 left at its next, and the target's recheck was
    never asked. Its requests while alone end with its 11 seconds, and the shares' come first
    after them."""
    token, target, versions, revoke = timed_revoke(live, capsys, monkeypatch)
    calls = []

    def stalled(clock, method, url, timeout):
        calls.append((clock[0], method, url.rsplit("/", 1)[1]))
        if method == "POST" and "/live/" in url:
            clock[0] += timeout  # no answer within it
            raise httpx.ReadTimeout("no answer")
        clock[0] += 1.0
        return 404 if method == "HEAD" else 200

    assert revoke(stalled) == 0
    assert "the link no longer opens" in capsys.readouterr().out
    posts = [(at, u) for at, m, u in calls if m == "POST"]
    assert posts[0] == (0.0, token) and posts[1] == (11.0, target)
    assert {u for _, u in posts[1:]} == versions  # every share's, and not the live one again


def test_every_live_request_leaves_a_shares_recheck_another_round(live, capsys, monkeypatch):
    """Codex round 4 on #1284: after its 11 seconds alone, a live recheck that takes each
    request's whole timeout took all 34 seconds left at its next request, and the target, whose
    first answer was a 503, was never asked again. Every live request now ends within 11
    seconds, so the target's next round comes."""
    _token, target, _versions, revoke = timed_revoke(live, capsys, monkeypatch)
    calls = []

    def stalled(clock, method, url, timeout):
        calls.append((clock[0], method, url.rsplit("/", 1)[1]))
        if method == "POST" and "/live/" in url:
            clock[0] += timeout  # no answer within it
            raise httpx.ReadTimeout("no answer")
        clock[0] += 1.0
        if method == "POST" and url.endswith(target) and clock[0] < 14:
            return 503  # its own 10 seconds, taken
        return 404 if method == "HEAD" else 200

    assert revoke(stalled) == 0
    assert "the link no longer opens" in capsys.readouterr().out
    targets = [at for at, m, u in calls if m == "POST" and u == target]
    assert len(targets) == 2 and targets[1] <= s.WAIT_S


@pytest.mark.parametrize("budget", [1, 0])
def test_an_older_servers_last_recheck_goes_to_the_links_target(live, capsys, monkeypatch, budget):
    """#1287 (Codex round 5 on #1284): a files host before #1219's server half spends one of the
    repository's rechecks an hour on each share's recheck, and revokes that share alone. With the
    live recheck at 503 all along and the link's target refused for its 10 seconds (someone
    else's recheck), the next version's recheck took the hour's last recheck, and the target,
    which the link leads to, stayed served until the hourly check. The other versions now wait
    for the target's answer, or, with none left (`budget` 0), for its retry 10 seconds on."""
    _token, target, versions, revoke = timed_revoke(live, capsys, monkeypatch)
    left, revoked, posts = [True] * budget, set(), []

    def older(clock, method, url, timeout):
        clock[0] += 1.0
        key = url.rstrip("/").rsplit("/", 1)[1]
        if method == "HEAD":  # what the rechecks revoked answers 404
            return 404 if (target if "/live/" in url else key) in revoked else 200
        posts.append((clock[0], key))
        if "/live/" in url or (key == target and len([k for _, k in posts if k == key]) == 1):
            return 503  # the hour's listings spent; the target's own 10 seconds, taken
        if not left:
            return 503  # the hour's rechecks spent
        left.pop()
        revoked.add(key)
        return 200

    assert revoke(older) == 0
    capsys.readouterr()
    assert revoked == ({target} if budget else set())
    asked = [(at, k) for at, k in posts if k in versions]
    first, others = asked[0][0], [at for at, k in asked if k != target]
    assert asked[0][1] == target and others and others[0] >= first + (0 if budget else 10)
    assert others[0] < s.WAIT_S - 11  # at the target's retry, before the others' last 11 s


@pytest.mark.parametrize("slow", ["retry", "first", "late 503", "later 503"])
def test_a_targets_slow_answer_leaves_an_older_version_its_time(live, capsys, monkeypatch, slow):
    """Codex round 1 on #1310: the live recheck takes each request's whole timeout, the target's
    first try is a 503 (its 10 seconds), and its retry takes its whole timeout too. The older
    versions, waiting for it, were never asked, where one's recheck, on a host with #1280,
    revokes every version. While one is still to be asked, a target's request ends `grace`
    before the deadline at the latest, and from then on the older versions wait no more: after
    a `first` try that stalls too, the target hasn't had its 10 seconds' retry. Round 2: a first
    try that answers 503 only at 32 seconds (`late 503`) left the live request after it its 11
    seconds and the loop no time for a round; a round that holds an older version back ends by
    the reserve, live request and sleep included. Round 4: the next round then retried the
    target first, with a second's floor, from the reserve's time; round 5: a 503 at 33.5 seconds
    (`later 503`) left the live request that floor, past the reserve. A request capped at the
    reserve has no floor, and none is made once the reserve has come."""
    _token, target, versions, revoke = timed_revoke(live, capsys, monkeypatch)
    revoked, posts = set(), []

    def stalled(clock, method, url, timeout):
        key = url.rstrip("/").rsplit("/", 1)[1]
        if method == "HEAD":
            clock[0] += 1.0
            return 404 if revoked else 200
        posts.append((clock[0], key))
        tries = [k for _, k in posts].count(target)
        if key == target and slow in ("late 503", "later 503") and tries == 1:
            clock[0] += 21.0 if slow == "late 503" else 22.5  # its answer, at 32 or 33.5 seconds
            return 503
        if "/live/" in url or (key == target and tries >= (2 if slow == "retry" else 1)):
            clock[0] += timeout  # no answer within it
            raise httpx.ReadTimeout("no answer")
        clock[0] += 1.0
        if key == target:
            return 503  # its own 10 seconds, taken
        revoked.update(versions)  # a host with #1280: one revocation takes every version
        return 200

    assert revoke(stalled) == 0
    assert "the link no longer opens" in capsys.readouterr().out
    # by the reserve itself, all its 11 seconds left (Codex round 4)
    assert next(at for at, k in posts if k in versions - {target}) <= s.WAIT_S - 11


def test_a_target_retried_after_the_older_versions_had_their_try_has_its_time(
    live, capsys, monkeypatch
):
    """Codex round 3 on #1310: the target's requests were capped at the reserve while any older
    version's recheck was open, one that answered 503 too. A target that answers only from 31
    seconds, in 4, then got 1 second a try and stayed served, where before #1287 it had all the
    time left. The cap holds only while an older version has had no try."""
    _token, target, _versions, revoke = timed_revoke(live, capsys, monkeypatch)
    revoked = set()

    def late(clock, method, url, timeout):
        key = url.rstrip("/").rsplit("/", 1)[1]
        if method == "HEAD":
            clock[0] += 1.0
            return 404 if (target if "/live/" in url else key) in revoked else 200
        if key == target and clock[0] >= 31:  # reachable now, but slow
            if timeout < 4:
                clock[0] += timeout
                raise httpx.ReadTimeout("no answer")
            clock[0] += 4.0
            revoked.add(target)
            return 200
        clock[0] += 1.0
        return 503  # the listings, the target's 10 seconds, the older versions' budget

    assert revoke(late) == 0
    capsys.readouterr()
    assert revoked == {target}


def test_a_request_capped_at_the_reserve_with_its_time_up_is_not_made(monkeypatch):
    """Codex round 5 on #1310: requests capped at the reserve had a timeout of 1 second at least,
    which took that from the older versions. They now have what is left, and one with nothing
    left isn't made: here a second target, after the first took all its time to the reserve,
    where the older version is asked at once, with all of its 11 seconds."""
    clock, calls = [0.0], []
    monkeypatch.setattr(s, "WAIT_S", 45.0)
    monkeypatch.setattr(s.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(s.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))

    def http(method, url, timeout):
        calls.append((clock[0], url, timeout))
        assert timeout > 0
        if url != "older":
            clock[0] += timeout  # no answer within it
            raise httpx.ReadTimeout("no answer")
        clock[0] += 1.0
        return 200

    assert s.rechecked(http, "live", ["one", "two", "older"], 2) == 0  # the targets, open
    assert [u for _, u, _ in calls][:3] == ["live", "one", "older"]
    assert calls[2] == (34.0, "older", 11.0)


def test_a_target_skipped_at_the_reserve_has_its_turn_before_the_live_request(monkeypatch):
    """#1287, item 18 (Codex round 6 on #1310, the review's N1): two distinct targets (two first
    runs at once, never moved since). The live recheck stalls; the first target answers 503 at
    the reserve, 34 seconds; the second, capped there with no time left, was skipped, the older
    version answered 404 at once, and the live request then took the last 11 seconds: the second
    target, which would have answered 200, was never asked, where before #1287 it was. A target
    skipped at the reserve now has its turn after the older versions and before the live one."""
    clock, calls = [0.0], []
    monkeypatch.setattr(s, "WAIT_S", 45.0)
    monkeypatch.setattr(s.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(s.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))

    def http(method, url, timeout):  # the review's reproduction
        calls.append((clock[0], url, timeout))
        if url == "live":
            clock[0] += timeout
            raise httpx.ReadTimeout("no answer")
        if url == "T1":
            clock[0] += min(timeout, 23.0)
            return 503
        if url == "T2":
            clock[0] += 0.5
            return 200
        clock[0] += 0.1
        return 404

    s.rechecked(http, "live", ["T1", "T2", "O"], 2)
    asked = [u for _, u, _ in calls]
    assert asked[:4] == ["live", "T1", "O", "T2"]  # T2 after the older version, before the live
    assert calls[3][0] == 34.1 and calls[3][2] > 10


def timed_revoke(live, capsys, monkeypatch):
    """Three versions of `dash`, then `--revoke dash` on a clock that each request and sleep
    advances: its token, current target, versions, and the revocation, given the server."""
    repo, bare, _server, zab_live, _ = live
    for _ in range(3):
        assert zab_live("--live", "dash", "README.md") == 0
    [(ref, target)] = lives(bare).items()
    versions = set(shares(bare).values())
    assert len(versions) == 3 and target in versions
    capsys.readouterr()
    monkeypatch.setattr(s, "WAIT_S", 45.0)
    clock = [0.0]
    monkeypatch.setattr(s.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(s.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    config = str(repo.parent / "config.toml")

    def revoke(server):
        return s.main(
            ["--revoke", "dash", "--config", config],
            http=lambda method, url, timeout: server(clock, method, url, timeout),
        )

    return ref.split("/")[1], target, versions, revoke


def test_a_revoked_token_falls_back_to_each_shares_recheck(live, capsys):
    """Codex round 1 after the review of #1111: a token the server revoked answers its recheck
    404 without checking any share, so `--revoke NAME` rechecks each version itself."""
    _repo, bare, server, zab_live, _ = live
    assert zab_live("--live", "dash", "README.md") == 0
    assert zab_live("--live", "dash", "README.md") == 0
    versions = sorted(shares(bare).values())
    server.calls.clear()
    server.answer = lambda method, url: 404 if "/live/" in url or method == "HEAD" else 200
    assert zab_live("--revoke", "dash") == 0
    assert "no longer opens" in capsys.readouterr().out
    posted = [u.rsplit("/", 1)[1] for m, u in server.calls if m == "POST"]
    assert sorted(posted[1:]) == versions


def test_the_url_keeps_its_path_and_a_run_without_it_is_refused(live, capsys):
    """Codex round 2 after the review of #1111: the URL given out names the first version's
    path; a later run that doesn't share it again is refused, and nothing is pushed; one that
    shares it with more keeps that URL."""
    repo, bare, server, zab_live, _ = live
    (repo / "old.html").write_text("old\n")
    (repo / "new.html").write_text("new\n")
    assert zab_live("--live", "dash", "old.html") == 0
    url = capsys.readouterr().out.splitlines()[0]
    assert url.endswith("/old.html")
    before = (lives(bare), shares(bare))
    server.calls.clear()
    assert zab_live("--live", "dash", "new.html") == 2
    err = capsys.readouterr().err
    assert "the live link dash opens old.html, which this run doesn't share" in err
    assert (lives(bare), shares(bare)) == before and not server.calls
    assert zab_live("--live", "dash", "old.html", "new.html") == 0
    assert capsys.readouterr().out.splitlines()[0] == url  # not the root: the URL given out


def test_a_root_url_takes_any_paths(live, capsys):
    repo, _bare, _server, zab_live, _ = live
    (repo / "a.md").write_text("a\n")
    assert zab_live("--live", "dash", "a.md", "README.md") == 0
    url = capsys.readouterr().out.splitlines()[0]
    assert url.endswith("/")
    assert zab_live("--live", "dash", "a.md") == 0
    assert capsys.readouterr().out.splitlines()[0] == url


def test_the_first_path_is_carried_through_every_update(live, capsys):
    """Codex round 3 after the review of #1111: each version carries the path the URL was given
    out with (`Opens:`), not its own paths, so a third run without old.html is refused even
    after a second shared old.html with more."""
    repo, bare, _server, zab_live, _ = live
    (repo / "old.html").write_text("old\n")
    (repo / "new.html").write_text("new\n")
    assert zab_live("--live", "dash", "old.html") == 0
    url = capsys.readouterr().out.splitlines()[0]
    assert zab_live("--live", "dash", "old.html", "new.html") == 0
    assert capsys.readouterr().out.splitlines()[0] == url
    [sha] = set(lives(bare).values())
    [token] = [r.split("/")[1] for r in lives(bare)]
    assert f"\nOpens: {token} old.html\n" in run_git(bare, "log", "-1", "--format=%B", sha)
    before = (lives(bare), shares(bare))
    assert zab_live("--live", "dash", "new.html") == 2
    assert "opens old.html, which this run doesn't share" in capsys.readouterr().err
    assert (lives(bare), shares(bare)) == before

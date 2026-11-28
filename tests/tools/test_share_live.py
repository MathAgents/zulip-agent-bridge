"""`zab share --live NAME PATH…` (#1109): a share as `zab share` makes one, and the live ref
`refs/zab/live/<NAME>/<token>` moved to it, its token made once per name and read back from
GitHub; revoked with the shares made under it. Offline, through `test_share`'s fake ssh and fake
file server, whose redirect follows the bare repository's live ref."""

from __future__ import annotations

import re
import shutil

import httpx
import pytest

from tools.test_share import BASE, ORIGIN, files, shares, vm  # noqa: F401 - the fixture
from workspace.conftest import run_git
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
    _repo, bare, server, zab_live, _ = live
    server.answer = lambda method, url: 404
    assert zab_live("--live", "dash", "README.md") == 1
    assert "didn't serve the new share (HTTP 404), so it was withdrawn" in capsys.readouterr().err
    assert shares(bare) == {}  # its live ref names no share, which the server never follows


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
    server.answer = lambda method, url: (
        (400 if url.endswith("/probe") else 404) if method == "POST" else 200
    )
    assert zab_live("--live", "dash", "README.md") == 1
    err = capsys.readouterr().err
    assert "won't follow the live link dash: it was revoked there, by the organizers" in err
    assert "run `zab share --revoke dash`, then `zab share --live dash …` again" in err
    assert "may not serve live links" not in err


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
    server.answer = lambda method, url: 200 if method == "POST" or kept in url else 404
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
    assert "couldn't check it with GitHub just now" in out and shares(bare) == {}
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

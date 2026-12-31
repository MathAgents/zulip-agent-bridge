"""Live share links on the file server (#1109): `/<repo>/live/<token>/…` redirects to the share
that GitHub's `refs/zab/live/<NAME>/<token>` names, as the server's own copy has it; a move is
taken at the new share's first open (#1112), a revocation at its recheck. Real git and HTTP to
local bare repositories, GitHub's API faked, through `test_shares`' site; offline, no
credentials."""

from __future__ import annotations

import os
import shutil
import threading
import time
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from pathlib import Path

import pytest
from test_shares import LISTING, ORG, Site, git, held, later, path_of, repo, server

from zab.tools import share as client

pytestmark = pytest.mark.integration

TOKEN = "abcdabcdabcdabcdabcdabcdabcdabcd"  # noqa: S105 - a test token, low entropy for the export scan
OTHER = "fedcba9876543210fedcba9876543210"


@pytest.fixture
def site(tmp_path):
    site = Site(tmp_path)
    yield site
    site.close()


def fetch(site, path, method="GET"):
    """(status, headers, body) of one request."""
    with closing(HTTPConnection(*site.http.server_address, timeout=10)) as conn:
        conn.request(method, path)
        response = conn.getresponse()
        headers = {k.lower(): v for k, v in response.getheaders() if k.lower() != "date"}
        return response.status, headers, response.read()


def point(site, name, sha, label="dash", token=TOKEN):
    """`zab share --live`'s second push: the live ref, at a share already pushed."""
    git(
        site.remotes / f"{name}.git", "update-ref", f"refs/zab/live/{label}/{token}", sha
    )  # fmt: skip


def recheck(site, token=TOKEN, name="alice"):
    """`POST /_zab/recheck/<name>/live/<token>`, past its per-token limits."""
    later(site.store)
    return site.request(f"/_zab/recheck/{name}/live/{token}", "POST")


def where(site, token=TOKEN, name="alice", path="a.txt"):
    """Where the live link redirects."""
    return fetch(site, f"/{name}/live/{token}/{path}")[1].get("location")


def live(site, files, ref, label="dash", token=TOKEN, name="alice"):
    """A share pushed, the live ref moved to it, the share opened, which moves the link (#1112),
    and the recheck asked: as `zab share --live` does. The share's commit."""
    sha = site.share(name, files, ref=ref)
    point(site, name, sha, label, token)
    assert site.request(f"/{name}/{sha}/")[0] == 200
    assert recheck(site, token, name) == (200, b"live\n")
    return sha


def test_a_live_link_redirects_to_its_share_and_is_never_cached(site):
    sha = live(site, {"site/index.html": "<h1>v1</h1>", "site/a.png": "png"}, "live.dash.1")
    status, headers, body = fetch(site, f"/alice/live/{TOKEN}/site/index.html?raw=1&x=%0d")
    assert (status, body) == (302, b"")
    assert headers["location"] == f"/alice/{sha}/site/index.html"  # the query dropped
    assert headers["cache-control"] == "no-store"
    assert "access-control-allow-origin" not in headers
    assert fetch(site, f"/alice/live/{TOKEN}/site/", "HEAD")[1]["location"] == f"/alice/{sha}/site/"
    assert fetch(site, f"/alice/live/{TOKEN}")[1]["location"] == f"/alice/{sha}/"
    # the target keeps its immutable caching
    status, headers, body = fetch(site, f"/alice/{sha}/site/a.png")
    assert (status, body) == (200, b"png") and "immutable" in headers["cache-control"]
    store = site.store.shares / "alice.git"
    assert site.store.live_store(store) == {TOKEN: sha}
    assert site.store.recorded(store, server.SHARE_NAMES)[TOKEN] == "dash"
    assert site.store.share_ids(store)[TOKEN] == 1


def test_unknown_and_revoked_tokens_are_the_same_plain_404_and_fetch_nothing(site, caplog):
    live(site, {"a.txt": "one"}, "live.dash.1")
    git(site.remotes / "alice.git", "update-ref", "-d", f"refs/zab/live/dash/{TOKEN}")
    assert recheck(site) == (200, b"revoked\n")
    calls, fetched = len(site.api.calls), dict(site.store.last_fetch)
    revoked = fetch(site, f"/alice/live/{TOKEN}/a.txt")
    for path in (f"/alice/live/{OTHER}/a.txt", f"/bob/live/{TOKEN}/a.txt", "/nobody/live/x/"):
        assert fetch(site, path) == revoked
    assert revoked[0] == 404 and revoked[2] == b"Not found\n"
    assert len(site.api.calls) == calls and site.store.last_fetch == fetched  # nothing asked
    assert TOKEN not in caplog.text and OTHER not in caplog.text  # never logged


def test_a_move_is_taken_at_the_new_shares_first_open_and_the_version_before_stays(site):
    """#1112: the owner's open of the new share moves the link, with no recheck; opening a
    version the store holds already, as anyone with the link can, fetches and moves nothing."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    fetched = dict(site.store.last_fetch)
    assert site.request(f"/alice/{first}/a.txt") == (200, b"one")  # a holder's: no fetch
    assert site.store.last_fetch == fetched
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{first}/a.txt"
    assert site.request(f"/alice/{second}/a.txt") == (200, b"two")  # the owner's first open
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{second}/a.txt"
    assert recheck(site) == (200, b"live\n")  # it confirms, and moves nothing
    assert site.request(f"/alice/{first}/a.txt") == (200, b"one")  # until it is revoked


def test_every_link_of_the_share_moves_at_its_open_with_one_lookup(site):
    """Two first runs racing on a name made two tokens; a later run points both at its share
    (`zab share --live`), and its open moves both, with one lookup of the repository."""
    live(site, {"a.txt": "one"}, "live.dash.1")
    live(site, {"a.txt": "one, the other run's"}, "live.dash.1b", token=OTHER)
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    point(site, "alice", second, token=OTHER)
    calls = len(site.api.calls)
    assert site.request(f"/alice/{second}/a.txt") == (200, b"two")
    assert site.api.calls[calls:] == [path_of("alice")]
    for token in (TOKEN, OTHER):
        where = fetch(site, f"/alice/live/{token}/a.txt")[1]["location"]
        assert where == f"/alice/{second}/a.txt"


def test_the_hourly_check_moves_and_revokes_too(site):
    live(site, {"a.txt": "one"}, "live.dash.1")
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    assert site.store.check_all_shares(site.api) == {}
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{second}/a.txt"
    git(site.remotes / "alice.git", "update-ref", "-d", f"refs/zab/live/dash/{TOKEN}")
    assert site.store.check_all_shares(site.api) == {"alice": [TOKEN]}
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[0] == 404


def test_a_revocation_takes_the_link_and_its_shares_at_once_and_for_good(site, caplog):
    """`zab share --revoke NAME` deletes the live ref and the shares made under it, then asks
    one recheck, which checks every share of the repository."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    second = live(site, {"a.txt": "two"}, "live.dash.2")
    remote = site.remotes / "alice.git"
    for ref in (
        f"refs/zab/live/dash/{TOKEN}",
        "refs/zab/shares/live.dash.1",
        "refs/zab/shares/live.dash.2",
    ):
        git(remote, "update-ref", "-d", ref)
    assert recheck(site) == (200, b"revoked\n")
    for path in (f"/alice/live/{TOKEN}/a.txt", f"/alice/{first}/a.txt", f"/alice/{second}/a.txt"):
        assert site.request(path)[0] == 404
    store = site.store.shares / "alice.git"
    assert {TOKEN, first, second} <= site.store.revoked(store)
    # pruned, the newest too, which the live ref still reached when its share was revoked
    assert not held(store, first) and not held(store, second)  # Codex round 2 on #1110
    assert TOKEN not in caplog.text
    # its ref pushed back (a stale copy): never taken again
    point(site, "alice", second)
    assert recheck(site)[0] == 404
    assert site.store.check_all_shares(site.api) == {}
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404


def test_a_live_link_survives_a_restart_and_its_repository(site, tmp_path):
    sha = live(site, {"a.txt": "one"}, "live.dash.1")
    site.close()
    again = server.Store(
        tmp_path / "cache", shares=tmp_path / "state" / "shares", org=ORG,
        test_remotes=site.remotes.parent,
    )  # fmt: skip
    again.api = lambda: site.api
    site.store, site.http = again, server.Server(("127.0.0.1", 0), again)
    site.thread = threading.Thread(target=site.http.serve_forever, args=(0.01,), daemon=True)
    site.thread.start()
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{sha}/a.txt"
    shutil.rmtree(site.remotes / "alice.git")  # deleted on "GitHub"
    site.api.answers[path_of("alice")] = (404, None)
    site.api.answers["/repositories/1"] = (404, None)
    site.api.answers[LISTING] = (200, [{"name": "bob", "private": True}])
    assert site.store.check(site.api)["removed"] == ["alice"]
    assert site.store.check_all_shares(site.api) == {}  # a gone repository revokes nothing
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{sha}/a.txt"
    assert site.request(f"/alice/{sha}/a.txt") == (200, b"one")


def test_the_recheck_of_a_token_nobody_holds_asks_nothing_and_is_limited(site):
    calls = len(site.api.calls)
    assert site.request(f"/_zab/recheck/alice/live/{OTHER}", "POST")[0] == 404
    assert site.request("/_zab/recheck/alice/live/not-a-token", "POST")[0] == 400  # the probe
    assert site.request(f"/_zab/recheck/alice/live/{OTHER}/x", "POST")[0] == 404
    assert len(site.api.calls) == calls and not (site.store.cache / "alice.git").exists()
    live(site, {"a.txt": "one"}, "live.dash.1")
    assert site.request(f"/_zab/recheck/alice/live/{TOKEN}", "POST")[0] == 503  # 10 s each


def test_a_live_ref_at_a_commit_that_is_no_share_is_never_followed(site):
    turn = site.turns["alice"]
    point(site, "alice", turn)
    assert site.request(f"/alice/{turn}/note.txt")[0] == 200  # the mirror has the ref now
    assert recheck(site)[0] == 404
    assert site.request(f"/alice/live/{TOKEN}/note.txt")[0] == 404


@pytest.mark.parametrize("target", ["theirs", "an earlier share"])
def test_a_new_repository_under_the_name_cant_move_a_kept_link(site, target):
    """A link is its repository's: one made again under the name, whose ref someone who had
    the link pushes, doesn't move it; not to a share of their own, nor (Codex round 1 on #1110)
    to an earlier share of the deleted repository that the store keeps, whose recorded ID is
    the link's: the repository under the name now is looked up every time."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    sha = live(site, {"a.txt": "kept"}, "live.dash.2")
    shutil.rmtree(site.remotes / "alice.git")
    git(site.remotes, "init", "-q", "--bare", "alice.git")
    site.api.answers[path_of("alice")] = repo("alice", 7)
    site.api.answers["/repositories/1"] = (404, None)
    site.api.answers["/repositories/7"] = repo("alice", 7)
    if target == "theirs":  # the link's ref pushed with their own, then their share opened
        other = site.share("alice", {"a.txt": "theirs"}, ref="live.dash.9")
        point(site, "alice", other, token=OTHER)
        point(site, "alice", other)
        assert site.request(f"/alice/{other}/a.txt") == (200, b"theirs")
        assert recheck(site, OTHER) == (200, b"live\n")  # their own link, theirs to move
    else:  # the earlier share's commit, pushed again as a share and as the live ref
        work, remote = site.tmp / "share-alice-live.dash.1", str(site.remotes / "alice.git")
        git(work, "push", "-q", remote, "HEAD:refs/zab/shares/again")
        point(site, "alice", first)
    site.store.last_fetch.clear()
    assert recheck(site) == (200, b"kept\n")
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{sha}/a.txt"
    assert site.store.check_all_shares(site.api) == {}  # the hourly check doesn't either
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{sha}/a.txt"


@pytest.mark.parametrize("answer", [(503, None), TimeoutError()])
def test_a_move_that_cant_be_taken_now_is_a_503(site, answer):
    """Codex round 1 on #1110, now at the share's open (#1112): an open whose move can't read
    the repository's ID now answers 503, which `zab share --live` retries, and takes nothing,
    so that the retry, which fetches again, moves the link; never a quiet 200 with the link
    left behind."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    site.api.answers[path_of("alice")] = answer
    assert site.request(f"/alice/{second}/a.txt")[0] == 503
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{first}/a.txt"
    assert recheck(site) == (200, b"kept\n")  # where it was; the recheck moves nothing
    site.api.answers[path_of("alice")] = repo("alice", 1)
    assert site.request(f"/alice/{second}/a.txt") == (200, b"two")
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{second}/a.txt"


def test_the_deployers_list_and_unshare_of_a_live_link(site, capsys, monkeypatch):
    logged = []
    monkeypatch.setattr(server, "journal", logged.append)
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    second = live(site, {"a.txt": "two"}, "live.dash.2")
    kept = site.share("alice", {"b.txt": "other"}, ref="20261121-120000-0a1b2c3d")
    assert site.request(f"/alice/{kept}/b.txt")[0] == 200
    args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
    assert server.main([*args, "shares", "alice"]) == 0
    out = capsys.readouterr().out
    assert f"alice\tdash\tlive\t/alice/live/{TOKEN}/\t/alice/{second}/\n" in out
    assert server.main([*args, "unshare", "alice", "dash"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("revoked live link dash of alice\n") and out.count("revoked") == 3
    assert logged[0] == "unshare: revoked live link dash of alice"
    assert not any(TOKEN in line for line in logged)
    for path in (f"/alice/live/{TOKEN}/a.txt", f"/alice/{first}/a.txt", f"/alice/{second}/a.txt"):
        assert site.request(path)[0] == 404
    assert site.request(f"/alice/{kept}/b.txt")[0] == 200  # another share stays
    # by its link too
    live(site, {"a.txt": "three"}, "live.other.1", label="other", token=OTHER)
    link = f"https://files.example/alice/live/{OTHER}/a.txt"
    assert server.main([*args, "unshare", "alice", link]) == 0
    assert site.request(f"/alice/live/{OTHER}/a.txt")[0] == 404


def test_a_version_removed_for_good_in_the_readmes_order(site, capsys, monkeypatch):
    """#1386 item 2: the hourly check fetches, then takes the version from its mirror after the
    owner deleted its refs on GitHub, so `shares` lists it: README's step 4 revokes it. A turn ref
    pushed at another version by hand opens its URL once its share refs are gone, until that ref
    goes too and a fetch, which an unknown commit's request makes, drops it (steps 1 and 3)."""
    monkeypatch.setattr(server, "journal", lambda message: None)
    remote, mirror = site.remotes / "alice.git", site.store.cache / "alice.git"
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    late = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    git(remote, "update-ref", "refs/zab/shares/second-name", late)
    point(site, "alice", late)
    real = site.store.take_live

    def slow(name, token, **kw):  # after the check's fetch, before it takes anything
        for ref in ("shares/live.dash.2", "shares/second-name"):
            git(remote, "update-ref", "-d", f"refs/zab/{ref}")
        point(site, "alice", first)
        return real(name, token, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(site.store, "take_live", slow)
        site.store.sync_live("alice")
    args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
    turn = site.share("alice", {"a.txt": "three"}, ref="live.dash.3")
    git(remote, "update-ref", "refs/zab/turns/by-hand", turn)
    git(remote, "update-ref", "-d", "refs/zab/shares/live.dash.3")

    def fetched() -> None:  # step 3
        site.store.last_fetch.clear()
        assert site.request(f"/alice/{'d' * 40}/") == (404, b"Not found\n")

    fetched()
    assert git(mirror, "for-each-ref", "--points-at", late) == ""
    assert "refs/zab/turns/by-hand" in git(mirror, "for-each-ref", "--points-at", turn)
    assert site.request(f"/alice/{turn}/a.txt") == (200, b"three")
    git(remote, "update-ref", "-d", "refs/zab/turns/by-hand")
    fetched()
    assert git(mirror, "for-each-ref", "--points-at", turn) == ""
    assert site.request(f"/alice/{turn}/a.txt")[0] == 404
    assert server.main([*args, "shares", "alice"]) == 0  # step 4: the late one is listed
    listed = capsys.readouterr().out
    assert f"/alice/{late}/" in listed and f"/alice/{turn}/" not in listed
    assert site.request(f"/alice/{late}/a.txt") == (200, b"two")
    # by the version's own link, the line of the live link that leads to it stays, and its files
    # with it; by the live link's, both go (Codex round 1 on #1640)
    for link, left in ((f"/alice/{late}/", True), (f"/alice/live/{TOKEN}/", False)):
        assert server.main([*args, "unshare", "alice", f"https://files.example{link}"]) == 0
        capsys.readouterr()
        assert server.main([*args, "shares", "alice"]) == 0
        assert (f"/alice/{late}/" in capsys.readouterr().out) is left
        store = site.store.shares / "alice.git"
        found = site.store.git(store, "cat-file", "--batch-check", stdin=f"{late}\n".encode())
        assert found.endswith(b" missing\n") is not left
    git(remote, "update-ref", "refs/zab/shares/again", late)  # nothing takes it again
    fetched()
    assert site.request(f"/alice/{late}/a.txt")[0] == 404


def test_git_errors_never_carry_a_token():
    error = server.GitError(1, f"error: cannot lock ref 'refs/zab/live/dash/{TOKEN}'".encode())
    assert TOKEN not in error.detail


def test_a_link_that_moves_off_a_revoked_share_prunes_it(site):
    """Codex round 2 on #1110: a share revoked while a live link still names it stays on disk
    (the link reaches it, and redirects nowhere: 404) until the link moves, which prunes it."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/live.dash.1")
    assert site.store.check_all_shares(site.api) == {"alice": [first]}
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404
    store = site.store.shares / "alice.git"
    assert held(store, first)  # the link still reaches it
    second = live(site, {"a.txt": "two"}, "live.dash.2")
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{second}/a.txt"
    assert not held(store, first)


def test_a_first_run_whose_move_failed_is_taken_at_its_recheck_or_the_hourly_check(
    site, monkeypatch
):
    """The review of #1110 (F1): a new link's token is only in the mirror until it is taken.
    Here each share was taken at its open without the link, as an older server took it, or as
    a move cut after the share's adoption leaves it. A recheck finishes the move (Codex round 2
    on #1282), where it said `kept`, which was already no revocation's 404 (#1227); a link
    whose recheck nobody asks, the hourly check takes, as it takes any link of the mirror."""
    shas = {}
    for token, label in ((TOKEN, "dash"), (OTHER, "other")):
        shas[token] = site.share("alice", {"a.txt": label}, ref=f"live.{label}.1")
        point(site, "alice", shas[token], label=label, token=token)
        with monkeypatch.context() as older:
            older.setattr(site.store, "move_live", lambda *args: None)
            assert site.request(f"/alice/{shas[token]}/a.txt")[0] == 200
        assert site.request(f"/alice/live/{token}/a.txt")[0] == 404
    assert recheck(site) == (200, b"live\n")
    assert where(site) == f"/alice/{shas[TOKEN]}/a.txt"
    assert site.request(f"/alice/live/{OTHER}/a.txt")[0] == 404
    assert site.store.check_all_shares(site.api) == {}
    assert where(site, OTHER) == f"/alice/{shas[OTHER]}/a.txt"


def flood(site, times=60):
    """Someone holding the link asks its recheck `times` times, each past the token's 10
    seconds: far past what an hour of the old limits allowed (4 moves a minute and 30 rechecks
    a repository): each a 200, with no API call and nothing of the rechecks' budget spent."""
    calls = len(site.api.calls)
    for _ in range(times):
        site.store.looked.clear()  # 10 seconds later
        status, body = site.request(f"/_zab/recheck/alice/live/{TOKEN}", "POST")
        assert status == 200 and body in (b"live\n", b"kept\n")
    assert len(site.api.calls) == calls
    assert not site.store.recheck_times and not site.store.recheck_repo_times.get("alice")


def test_a_link_holders_flood_never_delays_its_owners_update_or_revocation(site):
    """#1112's criterion 2: a holder of the link asking its recheck every 10 seconds kept the
    repository's moves spent (4 a minute), so the owner's update waited up to the hourly check,
    and spent its 30 revocations an hour. Now a move needs no recheck, and a recheck while the
    ref is on GitHub spends nothing: the owner's update and revocation take effect at once.
    The owner's run confirms its move through the client's own `follows`, the token's 10
    seconds taken by the holder's last recheck (the review of #1213, B1)."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    flood(site)  # its last recheck holds the token's slot: `looked` as it leaves it
    started = time.monotonic()
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")  # `zab share --live`
    point(site, "alice", second)
    base = "http://{}:{}".format(*site.http.server_address)
    assert client.http_status("HEAD", f"{base}/alice/{second}/a.txt", timeout=10) == 200
    rechecks = f"{base}/_zab/recheck/alice/live/{TOKEN}"
    assert client.http_status("POST", rechecks, timeout=10) == 503  # the holder's slot
    fixed = f"{base}/alice/live/{TOKEN}/a.txt"
    followed = client.follows(client.http_status, client.http_location, rechecks, fixed, second)
    assert followed == ("", False)
    assert time.monotonic() - started < 10  # seconds, not the hourly check's hour
    flood(site)
    started = time.monotonic()
    remote = site.remotes / "alice.git"  # `zab share --revoke dash`
    for ref in (f"refs/zab/live/dash/{TOKEN}", "refs/zab/shares/live.dash.1",
                "refs/zab/shares/live.dash.2"):  # fmt: skip
        git(remote, "update-ref", "-d", ref)
    assert recheck(site) == (200, b"revoked\n")
    for path in (f"/alice/live/{TOKEN}/a.txt", f"/alice/{first}/a.txt", f"/alice/{second}/a.txt"):
        assert site.request(path)[0] == 404
    assert time.monotonic() - started < 10
    # and the flood goes on, answered 404, asking nothing
    calls = len(site.api.calls)
    assert site.request(f"/_zab/recheck/alice/live/{TOKEN}", "POST")[0] == 404
    assert len(site.api.calls) == calls


def test_a_move_spends_no_limit_and_a_revocation_only_its_repositorys(site, monkeypatch):
    """A move takes no recheck, so no limit of theirs holds it; a revocation spends the
    revocations' budget (#1219), and no repository more than `REVOCATIONS_PER_REPO_HOUR` of it
    (the review of #1110)."""
    for limit in ("RECHECKS_PER_HOUR", "REVOCATIONS_PER_HOUR", "LOOKS_PER_HOUR"):
        monkeypatch.setattr(server, limit, 0)
    first = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", first)
    assert site.request(f"/alice/{first}/a.txt") == (200, b"one")
    assert where(site) == f"/alice/{first}/a.txt"
    assert recheck(site)[0] == 503  # the looks' limit: the recheck asks nothing
    monkeypatch.setattr(server, "LOOKS_PER_HOUR", 3600)
    other = live(site, {"b.txt": "bob's"}, "live.dash.1", token=OTHER, name="bob")
    git(site.remotes / "alice.git", "update-ref", "-d", f"refs/zab/live/dash/{TOKEN}")
    assert recheck(site)[0] == 503  # a revocation, none of its budget left
    assert where(site) == f"/alice/{first}/a.txt"
    monkeypatch.setattr(server, "REVOCATIONS_PER_HOUR", 120)
    monkeypatch.setattr(server, "REVOCATIONS_PER_REPO_HOUR", 1)
    assert recheck(site) == (200, b"revoked\n")
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/live.dash.1")
    git(site.remotes / "bob.git", "update-ref", "-d", "refs/zab/shares/live.dash.1")
    later(site.store)
    assert site.request(f"/_zab/recheck/alice/{first}", "POST")[0] == 503  # alice's hour spent
    assert site.request(f"/_zab/recheck/bob/{other}", "POST") == (200, b"revoked\n")


def test_one_repositorys_failure_never_stops_the_hourly_check_of_the_others(
    site, monkeypatch, caplog
):
    """The review of #1110 (F3): an error in one repository's live links is logged, by its type
    alone, and the check goes on."""
    live(site, {"a.txt": "one"}, "live.dash.1")
    live(site, {"b.txt": "one"}, "live.dash.1", token=OTHER, name="bob")
    second = site.share("bob", {"b.txt": "two"}, ref="live.dash.2")
    point(site, "bob", second, token=OTHER)
    real = site.store.take_live

    def broken(name, token, **kw):
        if name == "alice":
            raise server.GitError(128, f"fatal: bad ref refs/zab/live/dash/{TOKEN}".encode())
        return real(name, token, **kw)

    monkeypatch.setattr(site.store, "take_live", broken)
    site.store.check_all_shares(site.api)
    assert fetch(site, f"/bob/live/{OTHER}/b.txt")[1]["location"] == f"/bob/{second}/b.txt"
    assert "live check failed repo=alice: GitError" in caplog.text
    assert TOKEN not in caplog.text


def test_a_recheck_whose_refs_cant_be_listed_checks_as_for_a_gone_ref(site, monkeypatch):
    """A renamed repository's refs can't be listed under its old name (the server's git doesn't
    follow GitHub's redirect): the recheck then checks the shares by their repository's ID, on
    the rechecks' budget, as before #1112, and a ref still there is kept."""
    live(site, {"a.txt": "one"}, "live.dash.1")

    def unlisted(name):
        raise server.GitError(128, b"fatal: repository not found")

    monkeypatch.setattr(site.store, "remote_shares", unlisted)
    site.store.looked.clear()  # past the token's 10 seconds
    calls = len(site.api.calls)
    with pytest.raises(server.FetchBusy):  # check_shares can't list them either: GitHub didn't say
        site.store.recheck_live("alice", TOKEN)
    assert site.api.calls[calls:] == ["/repositories/1"]
    assert len(site.store.recheck_times) == 1  # the rechecks' budget, not the looks' alone


def drop_ids(site, *keys):
    """The store's ID file without `keys`, as an older release's rollback leaves a token's."""
    store = site.store.shares / "alice.git"
    ids = site.store.recorded(store, server.SHARE_IDS)
    text = "".join(f"{k} {v}\n" for k, v in sorted(ids.items()) if k not in keys)
    (store / server.SHARE_IDS).write_text(text, encoding="ascii")


@pytest.mark.parametrize("target_id", [True, False])
def test_a_held_link_without_its_id_moves_only_within_its_repository(site, target_id):
    """Codex round 2 after the review of #1110: a held link whose ID a rollback dropped takes
    its current share's ID as its own, never the repository's under the name now; with neither
    it doesn't move. A new repository under the name, with the token, can't move it."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    drop_ids(site, TOKEN, *([] if target_id else [first]))
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    assert site.request(f"/alice/{second}/a.txt")[0] == 200
    assert recheck(site) == ((200, b"live\n") if target_id else (200, b"kept\n"))
    where = fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"]
    assert where == f"/alice/{second if target_id else first}/a.txt"
    # the repository replaced; the token's ID dropped again
    drop_ids(site, TOKEN)
    shutil.rmtree(site.remotes / "alice.git")
    git(site.remotes, "init", "-q", "--bare", "alice.git")
    site.api.answers[path_of("alice")] = repo("alice", 7)
    site.api.answers["/repositories/1"] = (404, None)
    site.api.answers["/repositories/7"] = repo("alice", 7)
    theirs = live(site, {"a.txt": "theirs"}, "live.dash.9", token=OTHER)
    point(site, "alice", theirs)
    assert recheck(site) == (200, b"kept\n")
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == where


def test_a_held_link_without_its_id_is_still_revoked(site):
    """Codex round 3 after the review of #1110: `check_shares` grouped links by their own ID
    alone, so a link whose ID a rollback dropped was never revoked; it takes its share's."""
    live(site, {"a.txt": "one"}, "live.dash.1")
    drop_ids(site, TOKEN)
    git(site.remotes / "alice.git", "update-ref", "-d", f"refs/zab/live/dash/{TOKEN}")
    assert recheck(site) == (200, b"revoked\n")
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404


def test_a_held_link_whose_repository_cant_be_told_is_a_503_not_kept(site):
    """Codex round 3 on #1280: a link whose ID and whose share's ID a rollback both dropped
    names no repository to check. Its recheck answered `kept` after checking nothing, which
    `zab share --revoke` takes for a sweep done, so it asks no share's recheck; it is a 503, and
    a share whose ID the rollback dropped too can't be told either: its own recheck is a 503,
    and the hourly check skips it, so it isn't revoked, which predates #1280 (#1287, item 10)."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    drop_ids(site, TOKEN, first)
    remote = site.remotes / "alice.git"
    for ref in (f"refs/zab/live/dash/{TOKEN}", "refs/zab/shares/live.dash.1"):
        git(remote, "update-ref", "-d", ref)
    assert recheck(site)[0] == 503
    later(site.store)
    assert site.request(f"/_zab/recheck/alice/{first}", "POST")[0] == 503
    assert site.store.check_all_shares(site.api) == {}


def test_a_sweep_prunes_once_for_every_version_it_revokes(site, monkeypatch):
    """Codex round 3 on #1280: a share's recheck now takes every version whose ref is gone, and
    revoked each with a gc of its own, each version served until its turn; one gc follows them
    all."""
    versions = [live(site, {"a.txt": str(n)}, f"live.dash.{n}") for n in range(3)]
    remote = site.remotes / "alice.git"
    git(remote, "update-ref", "-d", f"refs/zab/live/dash/{TOKEN}")
    for n in range(3):
        git(remote, "update-ref", "-d", f"refs/zab/shares/live.dash.{n}")
    real, gcs = site.store.git, []

    def counted(repo, *args, **kw):
        gcs.extend(args[:1] if args[:1] == ("gc",) else ())
        return real(repo, *args, **kw)

    monkeypatch.setattr(site.store, "git", counted)
    later(site.store)
    assert site.request(f"/_zab/recheck/alice/{versions[0]}", "POST") == (200, b"revoked\n")
    assert gcs == ["gc"]
    for sha in versions:
        assert site.request(f"/alice/{sha}/a.txt")[0] == 404
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404


def test_a_move_cut_between_the_share_and_a_link_is_finished_at_its_recheck(site, monkeypatch):
    """#1219, item 2: an opening's move took the share and the first link, then failed before
    the second link's ref (a lock, a restart). Its retried opening serves the share it holds,
    with no move, so the next recheck, anyone's, finishes it, on the rechecks' budget: spent,
    it is a 503 that moves nothing."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    other = live(site, {"a.txt": "one, the other run's"}, "live.dash.1b", token=OTHER)
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    point(site, "alice", second, token=OTHER)
    real = site.store.git

    def cut(repo, *args, **kw):
        if args[:2] == ("update-ref", server.LIVE_REFS + OTHER):
            raise server.GitError(1, b"fatal: cannot lock ref")
        return real(repo, *args, **kw)

    with monkeypatch.context() as cutting:
        cutting.setattr(site.store, "git", cut)
        assert site.request(f"/alice/{second}/a.txt")[0] == 404
    assert site.request(f"/alice/{second}/a.txt") == (200, b"two")  # the retry: no move
    assert (where(site), where(site, OTHER)) == (f"/alice/{second}/a.txt", f"/alice/{other}/a.txt")
    monkeypatch.setattr(server, "RECHECKS_PER_HOUR", 0)
    assert recheck(site, OTHER)[0] == 503
    assert where(site, OTHER) == f"/alice/{other}/a.txt"
    monkeypatch.setattr(server, "RECHECKS_PER_HOUR", 120)
    assert recheck(site, OTHER) == (200, b"live\n")
    assert where(site, OTHER) == f"/alice/{second}/a.txt"
    assert recheck(site) == (200, b"live\n")
    assert site.request(f"/alice/{first}/a.txt") == (200, b"one")


def test_a_listing_taken_before_a_newer_move_never_moves_the_link_back(site, monkeypatch):
    """#1219, item 2's race: a recheck lists the refs while a cut move has left the link on v1,
    with GitHub's ref at v2, which the store holds. Before it goes on, the owner pushes v3 and
    opens it, which moves the link to v3. The recheck's finish lists again under the
    repository's gate, by a fresh fetch, so it finds v3 and never moves the link back to v2."""
    live(site, {"a.txt": "one"}, "live.dash.1")
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    with monkeypatch.context() as older:  # the move cut: v2 held, the link left on v1
        older.setattr(site.store, "move_live", lambda *args: None)
        assert site.request(f"/alice/{second}/a.txt") == (200, b"two")
    real, third = site.store.remote_shares, []

    def listing(name):
        pairs = real(name)  # the ref at v2
        if not third:  # meanwhile, the owner's next run
            third.append(site.share("alice", {"a.txt": "three"}, ref="live.dash.3"))
            point(site, "alice", third[0])
            assert site.request(f"/alice/{third[0]}/a.txt") == (200, b"three")
        return pairs

    monkeypatch.setattr(site.store, "remote_shares", listing)
    assert recheck(site) == (200, b"live\n")
    assert where(site) == f"/alice/{third[0]}/a.txt"


def test_a_finish_that_cant_read_or_write_is_a_503_and_a_restarts_lock_is_swept(site, monkeypatch):
    """Codex rounds 1 and 2 on #1282: a git error while finishing a move, or while reading
    whether to, answered the recheck 404, which `zab share --live` takes for the organizers'
    revocation; it is a 503. And a ref lock that a restart left in the store, which only an
    adoption swept, blocked every finish for good: one older than 35 seconds is swept before
    the link's ref is written."""
    live(site, {"a.txt": "one"}, "live.dash.1")
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    with monkeypatch.context() as older:  # the move cut: v2 held, the link left on v1
        older.setattr(site.store, "move_live", lambda *args: None)
        assert site.request(f"/alice/{second}/a.txt") == (200, b"two")
    with monkeypatch.context() as unreadable:

        def broken(repo):
            raise server.GitError(128, b"fatal: bad object")

        def unstarted(repo):  # Popen itself, at the service's task limit (Codex round 3)
            raise BlockingIOError(11, "Resource temporarily unavailable")

        for failure in (broken, unstarted):
            unreadable.setattr(site.store, "share_refs", failure)
            assert recheck(site)[0] == 503
    lock = site.store.shares / "alice.git" / "refs" / "zab" / "live" / f"{TOKEN}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("")  # a writer's now, or a restart's within 35 seconds
    assert recheck(site)[0] == 503
    stale = time.time() - 60
    os.utime(lock, (stale, stale))
    assert recheck(site) == (200, b"live\n")
    assert where(site) == f"/alice/{second}/a.txt" and not lock.exists()


def cut_move(site, monkeypatch):
    """v1 live; v2 pushed and pointed at, then opened by a move cut short: the store holds v2,
    the link left on v1. (v1, v2)."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    with monkeypatch.context() as older:
        older.setattr(site.store, "move_live", lambda *args: None)
        assert site.request(f"/alice/{second}/a.txt") == (200, b"two")
    return first, second


def test_a_finish_never_targets_a_share_recorded_revoked(site, monkeypatch):
    """Codex round 6 on #1282: a deployer's `unshare` of the share a cut move left recorded it
    revoked, but a stale lock kept its ref. Each recheck tried to finish the move there, spent
    the rechecks' budget, a fetch and a lookup, and `take_live` refused it; now it isn't tried."""
    first, second = cut_move(site, monkeypatch)
    real = site.store.git

    def locked(repo, *args, **kw):
        if args[:2] == ("update-ref", "-d"):
            raise server.GitError(1, b"fatal: cannot lock ref")
        return real(repo, *args, **kw)

    with monkeypatch.context() as stale:
        stale.setattr(site.store, "git", locked)
        assert site.store.unshare("alice", second, "revoked by hand")
    store = site.store.shares / "alice.git"
    assert second in site.store.revoked(store) and second in site.store.share_refs(store)
    calls = len(site.api.calls)
    for _ in range(3):
        assert recheck(site) == (200, b"kept\n")
    assert len(site.api.calls) == calls and not site.store.recheck_times
    assert where(site) == f"/alice/{first}/a.txt"


def test_a_finish_takes_no_share_the_owner_hasnt_opened(site, monkeypatch):
    """`take_live`'s `held_only`: a recheck lists the ref at v2, a share the store holds, and
    goes to finish the move; meanwhile the owner pushes v3 and points the ref there, but hasn't
    opened it. The finish's fresh fetch finds v3, which the store doesn't hold: it takes nothing,
    leaving v3 to the owner's opening, which moves the link."""
    first, _second = cut_move(site, monkeypatch)
    real, third = site.store.remote_shares, []

    def listing(name):
        pairs = real(name)  # the ref at v2
        if not third:  # meanwhile the owner pushes v3, not opened yet
            third.append(site.share("alice", {"a.txt": "three"}, ref="live.dash.3"))
            point(site, "alice", third[0])
        return pairs

    monkeypatch.setattr(site.store, "remote_shares", listing)
    assert recheck(site) == (200, b"kept\n")
    assert where(site) == f"/alice/{first}/a.txt"
    assert third[0] not in site.store.share_refs(site.store.shares / "alice.git")
    assert site.request(f"/alice/{third[0]}/a.txt") == (200, b"three")  # the owner's opening
    assert where(site) == f"/alice/{third[0]}/a.txt"


def test_a_finish_makes_a_mirror_cleared_since_again(site, monkeypatch):
    """Codex round 3 on #1282: a mirror cleared after a cut move left the finish's fetch, which
    needed a mirror, refusing at every recheck, and an opening of the held share makes none. The
    finish fetches as a request does, which makes the mirror again. Round 4: without a mirror,
    a gate nothing pins is dropped by any cleanup, and a request would then make another, so the
    finish pins its gate from its lookup to its release. Round 5: its pin is counted apart,
    taking none of the gate's 8 slots for unknown snapshots, which an owner's opening needs."""
    live(site, {"a.txt": "one"}, "live.dash.1")
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    with monkeypatch.context() as older:  # the move cut: v2 held, the link left on v1
        older.setattr(site.store, "move_live", lambda *args: None)
        assert site.request(f"/alice/{second}/a.txt") == (200, b"two")
    shutil.rmtree(site.store.cache / "alice.git")
    real, pinned = site.store.fetch, []

    def watched(slug, repo, gate=None):
        pinned.append(site.store.gates.get(slug) is gate and (gate.pins, len(gate.pending)))
        return real(slug, repo, gate)

    monkeypatch.setattr(site.store, "fetch", watched)
    assert recheck(site) == (200, b"live\n")
    assert where(site) == f"/alice/{second}/a.txt"
    assert pinned == [(1, 0)] and site.store.gates["alice"].pins == 0  # unpinned after


def cut_at_the_link(site, monkeypatch, sha, *, retried=True):
    """An opening of `sha` whose move takes the share, then finds the store's lock busy at the
    link's ref (a timeout, or a restart there), as `take_live` takes them: a 503. Its retry
    serves the share held, without a move. Not `retried`: the lock is busy at the share's
    adoption already, and nothing is taken."""
    real, taken = site.store.store_lock, []

    @contextmanager
    def busy(share):
        if taken or not retried:  # the link's, after its share's adoption; or the share's
            raise server.FetchBusy("share store busy")
        taken.append(share)
        with real(share):
            yield

    with monkeypatch.context() as cutting:
        cutting.setattr(site.store, "store_lock", busy)
        assert site.request(f"/alice/{sha}/a.txt")[0] == 503
    if retried:
        assert site.request(f"/alice/{sha}/a.txt")[0] == 200


def test_a_cut_first_run_whose_mirror_was_discarded_is_still_taken(site, monkeypatch):
    """#1287 (Codex round 5 on #1282): a first run's opening took its share, then was cut before
    the link's ref, and the mirror, which alone knew the token, was discarded (as while the
    service is stopped). Its recheck answered 404, which `zab share --live` before #1284 takes
    for the organizers' revocation; and the hourly check, which fetches only a mirror there is,
    never took the link. The token's ID is recorded before its share is taken, so the recheck
    finishes the move, and the hourly check makes the mirror again for a link nobody rechecks,
    its gate pinned meanwhile, so that no request's cleanup drops it (Codex round 1 on #1309),
    from a folder a stop left without HEAD too (round 2)."""
    shas = {}
    for token, label in ((TOKEN, "dash"), (OTHER, "other")):
        shas[token] = site.share("alice", {"a.txt": label}, ref=f"live.{label}.1")
        point(site, "alice", shas[token], label=label, token=token)
        cut_at_the_link(site, monkeypatch, shas[token])
    shutil.rmtree(site.store.cache / "alice.git")
    assert recheck(site) == (200, b"live\n")
    assert where(site) == f"/alice/{shas[TOKEN]}/a.txt"
    assert site.request(f"/alice/live/{OTHER}/a.txt")[0] == 404
    shutil.rmtree(site.store.cache / "alice.git")
    (site.store.cache / "alice.git").mkdir()  # its making cut short, before `git init`
    real, pinned = site.store.fetch_now, []

    def watched(slug, repo, source="", **kw):
        pinned.append(site.store.gates[slug].pins)
        return real(slug, repo, source, **kw)

    monkeypatch.setattr(site.store, "fetch_now", watched)
    assert site.store.check_all_shares(site.api) == {}
    assert where(site, OTHER) == f"/alice/{shas[OTHER]}/a.txt"
    assert pinned == [1] and site.store.gates["alice"].pins == 0


def test_a_deployers_unshare_revokes_a_recorded_link_too(site, capsys, monkeypatch):
    """Codex round 2 on #1309: a first run's opening recorded its link, then was cut at the
    share's adoption. A deployer's `unshare <repo> all` revoked the repository's other shares
    and exited 0, and the hourly check then took the link and its share from GitHub and served
    them. The recorded link is revoked with the rest, with no ref to delete."""
    monkeypatch.setattr(server, "journal", lambda message: None)
    plain = site.share("alice", {"b.txt": "plain"}, ref="20261207-000000-0a1b2c3d")
    assert site.request(f"/alice/{plain}/b.txt")[0] == 200
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    cut_at_the_link(site, monkeypatch, sha, retried=False)
    store = site.store.shares / "alice.git"
    assert site.store.pending(store) == {TOKEN} and sha not in site.store.share_refs(store)
    args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
    real, listed = server.Store.list_shares, []

    def counted(self, name):
        listed.append(name)
        return real(self, name)

    monkeypatch.setattr(server.Store, "list_shares", counted)
    assert server.main([*args, "unshare", "alice", "all"]) == 0
    assert "revoked live link dash of alice" in capsys.readouterr().out
    assert listed == ["alice"]  # after the links alone (Codex round 2 on #1332)
    assert site.store.check_all_shares(site.api) == {}
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404
    assert TOKEN in site.store.revoked(store) and site.request(f"/alice/{plain}/b.txt")[0] == 404


def test_a_deployers_unshare_takes_a_link_the_service_takes_as_it_reads(site, monkeypatch):
    """Codex round 3 on #1309: `unshare <repo> all` read the held links, then the recorded ones.
    The hourly check taking a recorded link between the two reads left it out of both, and the
    link went on serving. It reads the recorded links first, so the held ones' read finds it."""
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    cut_at_the_link(site, monkeypatch, sha)
    real = site.store.list_live

    def then_taken(name):
        listed = real(name)
        site.store.sync_live("alice")  # the hourly check, between this read and the next
        return listed

    monkeypatch.setattr(site.store, "list_live", then_taken)
    monkeypatch.setattr(server, "journal", lambda message: None)
    assert server.unshare_by_hand(site.store, "alice", "all") == 0
    assert TOKEN in site.store.revoked(site.store.shares / "alice.git")
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404


def test_a_recheck_as_the_hourly_check_takes_its_link_is_no_404(site, monkeypatch):
    """Codex round 4 on #1309: with the mirror discarded, a recheck of a recorded link read the
    store and the mirror without it; the hourly check then took it, and the recheck's look at
    the recorded links, which leave out a held one, answered 404, which a `zab share --live`
    before #1284 takes for the organizers' revocation. It looks at the recorded IDs, which a
    link keeps from recorded to held."""
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    cut_at_the_link(site, monkeypatch, sha)
    shutil.rmtree(site.store.cache / "alice.git")
    real, once = site.store.live_refs, []

    def then_taken(repo):
        listed = real(repo)
        if not once:  # the hourly check, between the recheck's reads
            once.append(True)
            site.store.sync_live("alice")
        return listed

    monkeypatch.setattr(site.store, "live_refs", then_taken)
    assert recheck(site) == (200, b"live\n")
    assert where(site) == f"/alice/{sha}/a.txt"


def test_a_deployers_unshare_takes_a_share_the_service_takes_before_its_link_goes(
    site, capsys, monkeypatch
):
    """Codex round 5 on #1309: `unshare <repo> <NAME>` listed the shares before revoking the
    link. A recorded link whose share the store didn't hold yet, which the hourly check took,
    with the link, before the link's revocation, stayed served at its own URL. The shares are
    listed after the links are revoked, which no one takes a share through then."""
    monkeypatch.setattr(server, "journal", lambda message: None)
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    cut_at_the_link(site, monkeypatch, sha, retried=False)
    real, once = site.store.unshare, []

    def after_the_check(name, key, why, **kw):
        if not once:  # the hourly check, before the link's revocation
            once.append(True)
            site.store.sync_live("alice")
            assert sha in site.store.share_refs(site.store.shares / "alice.git")
        return real(name, key, why, **kw)

    monkeypatch.setattr(site.store, "unshare", after_the_check)
    assert server.unshare_by_hand(site.store, "alice", "dash") == 0
    out = capsys.readouterr().out
    assert "revoked live link dash of alice" in out and f"live.dash.1 ({sha[:12]})" in out
    assert site.request(f"/alice/{sha}/a.txt")[0] == 404
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404


def test_a_purge_during_the_hourly_check_retires_no_recorded_link(site, monkeypatch):
    """Codex round 5 on #1309: a deployer's `purge`, in a process of its own, removed the mirror
    after the hourly check's fetch and before it read the live refs, which then read none, and
    every recorded link was revoked, one whose ref GitHub has included. A link is retired only
    from a mirror that is there after its refs were read."""
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    cut_at_the_link(site, monkeypatch, sha)
    real = site.store.fetch_now

    def then_purged(slug, repo, source="", **kw):
        real(slug, repo, source, **kw)
        shutil.rmtree(repo)  # `server.py purge alice`, meanwhile

    monkeypatch.setattr(site.store, "fetch_now", then_purged)
    assert site.store.check_all_shares(site.api) == {}
    store = site.store.shares / "alice.git"
    assert TOKEN not in site.store.revoked(store) and site.store.pending(store) == {TOKEN}
    monkeypatch.undo()
    assert recheck(site) == (200, b"live\n")  # still taken, as before the purge


def test_one_repositorys_rechecks_spend_only_its_share_of_the_hours_listings(site, monkeypatch):
    """#1287, item 6 (the review of #1280, N1): the hour's listings had no cap for each
    repository, so someone holding one live link with ten versions, eleven keys asked every 10
    seconds, spent the 3,600 for every repository in about 55 minutes. A repository now has a
    quarter of them (`LOOKS_PER_REPO_HOUR`): past that, its live recheck is a 503 and its share
    rechecks check by ID, as for refs that can't be listed, and the other repositories' rechecks
    still list."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    live(site, {"b.txt": "one"}, "live.dash.1", token=OTHER, name="bob")
    monkeypatch.setattr(server, "LOOKS_PER_REPO_HOUR", 2)
    site.store.look_times.clear()
    site.store.look_repo_times.clear()
    for _ in range(2):
        assert recheck(site) == (200, b"live\n")
    assert recheck(site)[0] == 503  # alice's listings spent
    calls = len(site.api.calls)
    assert site.request(f"/_zab/recheck/alice/{first}", "POST") == (200, b"kept\n")
    assert len(site.api.calls) == calls + 1 and len(site.store.recheck_times) == 1  # by its ID
    assert recheck(site, OTHER, "bob") == (200, b"live\n")  # bob's still list
    assert len(site.api.calls) == calls + 1


def test_a_finish_needs_a_share_ref_take_live_would_follow(site, monkeypatch):
    """#1287, item 7 (Codex round 7 on #1282): the recheck went to finish a move whenever GitHub
    listed any ref under `refs/zab/shares/` at the live ref's commit, a nested one included,
    which `take_live` never follows; each such recheck spent the rechecks' budget, a fetch and
    an API call for nothing. Only a ref `take_live` follows counts now."""
    first, second = cut_move(site, monkeypatch)
    remote = site.remotes / "alice.git"
    git(remote, "update-ref", "refs/zab/shares/nested/live.dash.2", second)
    git(remote, "update-ref", "-d", "refs/zab/shares/live.dash.2")
    calls = len(site.api.calls)
    assert recheck(site) == (200, b"kept\n")
    assert len(site.api.calls) == calls and not site.store.recheck_times
    assert where(site) == f"/alice/{first}/a.txt"


def test_a_link_revoked_by_hand_before_its_share_is_taken_takes_no_share(site, monkeypatch):
    """#1287, item 12 (Codex round 6 on #1309, the review's N1): the hourly check found a
    recorded link not revoked; then, before `adopt` took the store's lock, a deployer's `unshare`
    in its own process revoked the link and found no share to revoke. `adopt` checked the
    share's commit alone and took it, so a version the deployer had meant to stop was served at
    its own URL. `adopt` now refuses, under the lock, a link recorded revoked."""
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    cut_at_the_link(site, monkeypatch, sha, retried=False)
    real, once = site.store.store_lock, []

    @contextmanager
    def unshared_first(share):
        if not once:  # `server.py unshare alice dash`, in its own process, just before
            once.append(True)
            with (share / server.REVOKED).open("a", encoding="ascii") as out:
                out.write(TOKEN + "\n")
        with real(share):
            yield

    monkeypatch.setattr(site.store, "store_lock", unshared_first)
    assert site.store.check_all_shares(site.api) == {}
    assert once and sha not in site.store.share_refs(site.store.shares / "alice.git")


@pytest.mark.parametrize("left", ["nothing", "a folder without HEAD"])
def test_the_hourly_check_makes_a_mirror_within_the_new_mirrors_budget(site, monkeypatch, left):
    """#1287, item 13 (Codex round 6 on #1309, the review's N2): the hourly check made a
    recorded link's discarded mirror with `fetch_now`, outside the budget of new mirrors (60 a
    minute, a history of 256) that requests' fetches keep. It takes `fetch`'s path now: past the
    budget, the mirror waits for the next check. Codex round 2 on #1332: a folder a stop left
    without HEAD, which `fetch` took for a mirror there is, counts as none."""
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    cut_at_the_link(site, monkeypatch, sha)
    shutil.rmtree(site.store.cache / "alice.git")
    if left != "nothing":
        (site.store.cache / "alice.git").mkdir()
    site.store.fetch_rate_limit = 0
    assert site.store.check_all_shares(site.api) == {}
    assert not (site.store.cache / "alice.git").exists() and where(site) is None
    site.store.fetch_rate_limit = 60
    assert site.store.check_all_shares(site.api) == {}
    assert where(site) == f"/alice/{sha}/a.txt"


def test_a_mirror_folder_that_cant_be_removed_makes_no_mirror(site, monkeypatch):
    """Codex round 3 on #1332: the folder a stop left without HEAD was removed with its errors
    ignored, so one that stayed (a permission, say) went to `fetch` as a mirror there is, past
    the new mirrors' budget. A folder that can't be removed makes nothing: the next check tries
    again."""
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    cut_at_the_link(site, monkeypatch, sha)
    mirror = site.store.cache / "alice.git"
    shutil.rmtree(mirror)
    mirror.mkdir()
    real, fetched = shutil.rmtree, []

    def stuck(path, *args, ignore_errors=False, **kw):
        if Path(path) != mirror:
            return real(path, *args, ignore_errors=ignore_errors, **kw)
        if not ignore_errors:  # as `rmtree` does: an error raised, or ignored and the folder left
            raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(server.shutil, "rmtree", stuck)
    monkeypatch.setattr(site.store, "fetch_now", lambda *args, **kw: fetched.append(args))
    assert site.store.check_all_shares(site.api) == {}
    assert fetched == [] and where(site) is None


def test_a_mirror_made_again_is_fetched_from_the_source_given(site):
    """Codex round 3 on #1332: `refresh(..., source=…, make=True)` made the mirror by `fetch`,
    which fetched the mirror's own name, not `source`, the repository's name on GitHub now. No
    caller passes both today; the source is carried through."""
    assert site.store.refresh("carol", source="bob", make=True)
    turns = git(site.store.cache / "carol.git", "for-each-ref", "--format=%(objectname)")
    assert site.turns["bob"] in turns.split()


def test_a_deployers_unshare_of_a_recorded_link_in_a_store_without_head(site, monkeypatch):
    """#1287, item 15 (the review of #1309, N4): a repository's first share a live link's first
    run, cut at its adoption, leaves a store with the link's record and no repository yet.
    `unshare` revokes the link there too (`unshare_all` needs the store's folder, not HEAD), and
    the hourly check then takes nothing."""
    monkeypatch.setattr(server, "journal", lambda message: None)
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    cut_at_the_link(site, monkeypatch, sha, retried=False)
    store = site.store.shares / "alice.git"
    assert not (store / "HEAD").exists() and site.store.pending(store) == {TOKEN}
    assert server.unshare_by_hand(site.store, "alice", "dash") == 0
    assert TOKEN in site.store.revoked(store)
    assert site.store.check_all_shares(site.api) == {}
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404
    assert sha not in site.store.share_refs(store)


def test_a_recorded_link_whose_ref_its_run_deleted_is_retired(site, monkeypatch):
    """Codex round 1 on #1309: a first run cut at its link whose run then saw no 200 from its
    opening deletes its live ref. Its recorded token, neither held nor revoked, made the hourly
    check fetch the repository, and make its mirror again, every hour for good. The check whose
    fetch finds the ref gone retires the token, as it revokes a held link whose ref is gone."""
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    cut_at_the_link(site, monkeypatch, sha)
    store = site.store.shares / "alice.git"
    assert site.store.pending(store) == {TOKEN}
    git(site.remotes / "alice.git", "update-ref", "-d", f"refs/zab/live/dash/{TOKEN}")
    shutil.rmtree(site.store.cache / "alice.git")
    assert site.store.check_all_shares(site.api) == {}
    assert TOKEN in site.store.revoked(store) and not site.store.pending(store)
    shutil.rmtree(site.store.cache / "alice.git")
    assert site.store.check_all_shares(site.api) == {}
    assert not (site.store.cache / "alice.git").exists()  # nothing fetched for it now


def test_a_link_put_back_after_a_failed_opening_follows_at_its_recheck(site):
    """#1219, item 1: the server moved the link at an opening whose 200 `zab share --live` never
    saw. The run puts the live ref back where it was and asks the recheck, which moves the link
    back to that version, which the store holds; then it withdraws the share, which the next
    check revokes, the link untouched."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    assert site.request(f"/alice/{second}/a.txt") == (200, b"two")  # its 200, lost
    point(site, "alice", first)
    assert recheck(site) == (200, b"live\n")
    assert where(site) == f"/alice/{first}/a.txt"
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/live.dash.2")
    assert site.store.check_all_shares(site.api) == {"alice": [second]}
    assert where(site) == f"/alice/{first}/a.txt"


def test_a_first_runs_token_gone_from_github_is_a_404_that_spends_nothing(site, monkeypatch):
    """#1219: a first run whose opening failed deletes its live ref; only the mirror knew the
    token, so there is nothing to revoke, and its recheck spends nothing. While the refs can't
    be listed, such a token is undecided: a 503, never the 404 that `zab share --live` takes for
    the organizers' revocation (Codex round 2 on #1280)."""
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    with monkeypatch.context() as older:
        older.setattr(site.store, "move_live", lambda *args: None)
        assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    with monkeypatch.context() as unlisted:

        def fails(name):
            raise server.GitError(128, b"fatal: unable to access")

        unlisted.setattr(site.store, "remote_shares", fails)
        assert recheck(site)[0] == 503
    git(site.remotes / "alice.git", "update-ref", "-d", f"refs/zab/live/dash/{TOKEN}")
    calls = len(site.api.calls)
    assert recheck(site)[0] == 404
    assert len(site.api.calls) == calls
    assert not site.store.recheck_times and not site.store.revocation_times


def test_a_holder_spending_the_share_rechecks_never_delays_a_revocation(site, monkeypatch):
    """#1219, item 5: a live link's redirect names its current share, whose recheck anyone with
    the link could ask every 10 seconds, which spent the repository's 30 rechecks an hour, so
    the owner's revocation waited for the hourly check. A share recheck while its ref is on
    GitHub now spends nothing, and a revocation has a budget of its own: with the rechecks'
    spent all the same, the owner's revocations take effect within seconds."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    kept = site.share("alice", {"b.txt": "plain"}, ref="20261205-120000-0a1b2c3d")
    assert site.request(f"/alice/{kept}/b.txt") == (200, b"plain")
    calls = len(site.api.calls)
    for _ in range(60):  # 10 minutes of it, for each share
        later(site.store)
        for sha in (first, kept):
            assert site.request(f"/_zab/recheck/alice/{sha}", "POST") == (200, b"kept\n")
    assert len(site.api.calls) == calls
    assert not site.store.recheck_times and not site.store.revocation_times
    monkeypatch.setattr(server, "RECHECKS_PER_HOUR", 0)  # spent by refs that can't be listed
    started, remote = time.monotonic(), site.remotes / "alice.git"
    for ref in (f"refs/zab/live/dash/{TOKEN}", "refs/zab/shares/live.dash.1"):
        git(remote, "update-ref", "-d", ref)  # `zab share --revoke dash`
    assert recheck(site) == (200, b"revoked\n")
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404
    assert site.request(f"/alice/{first}/a.txt")[0] == 404
    git(remote, "update-ref", "-d", "refs/zab/shares/20261205-120000-0a1b2c3d")
    later(site.store)
    assert site.request(f"/_zab/recheck/alice/{kept}", "POST") == (200, b"revoked\n")
    assert site.request(f"/alice/{kept}/b.txt")[0] == 404
    assert time.monotonic() - started < 10


def test_with_the_listings_spent_a_share_recheck_still_stops_the_link(site, monkeypatch):
    """#1219, item 3: links flooded at once can spend the hour's listings, and the live recheck
    then answers 503; `zab share --revoke` goes on to the share rechecks. Each is checked by the
    repository's ID on the rechecks' budget, every share and link of the repository at once, so
    whichever version it asks first stops the link and the others: here the oldest, which a
    client before #1219's asks first (Codex round 1 on #1280)."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    second = live(site, {"a.txt": "two"}, "live.dash.2")
    remote = site.remotes / "alice.git"
    for ref in (f"refs/zab/live/dash/{TOKEN}", "refs/zab/shares/live.dash.1",
                "refs/zab/shares/live.dash.2"):  # fmt: skip
        git(remote, "update-ref", "-d", ref)
    monkeypatch.setattr(server, "LOOKS_PER_HOUR", 0)
    assert recheck(site)[0] == 503
    assert site.request(f"/_zab/recheck/alice/{first}", "POST") == (200, b"revoked\n")
    for path in (f"/alice/live/{TOKEN}/a.txt", f"/alice/{first}/a.txt", f"/alice/{second}/a.txt"):
        assert site.request(path)[0] == 404
    assert {TOKEN, first, second} <= site.store.revoked(site.store.shares / "alice.git")
    assert len(site.store.recheck_times) == 1 and not site.store.revocation_times


def test_shares_and_live_links_outlive_the_snapshots_end_with_their_caching(site):
    """#1595: the rule is an answer's snapshot's alone, served from a mirror. A share, and a live
    link and its version, are served past it, whatever their commits' dates, with a year's
    caching and no end; the turn snapshot beside them has ended."""
    sha = live(site, {"a.txt": "one"}, "live.dash.1")
    plain = site.share("alice", {"b.txt": "two"}, ref="s2")
    assert site.request(f"/alice/{plain}/b.txt") == (200, b"two")
    site.store.clock = lambda: time.time() + 400 * server.DAY
    assert where(site) == f"/alice/{sha}/a.txt"
    for path, body in ((f"/alice/{sha}/a.txt", b"one"), (f"/alice/{plain}/b.txt", b"two")):
        status, headers, got = fetch(site, path)
        assert (status, got) == (200, body) and "expires" not in headers
        assert headers["cache-control"] == "public, max-age=31536000, immutable"
    assert site.request(f"/alice/{site.turns['alice']}/note.txt")[0] == 410


@pytest.mark.parametrize("what", ["dash", "all", "link"])
def test_a_deployers_unshare_revokes_a_link_only_the_mirror_names(site, capsys, monkeypatch, what):
    """#1386 item 1: a live link that the mirror fetched and the store neither holds nor has
    recorded (its share never opened): `unshare` by its name, by its link or with `all` said `no
    such share`, and a later hourly check could take it. Its token is recorded now, in a store made
    for it, so that no check takes it; another name's link is as before."""
    monkeypatch.setattr(server, "journal", lambda message: None)
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    if what != "all":
        point(site, "alice", sha, label="other", token=OTHER)
    assert site.request(f"/alice/{site.turns['alice']}/note.txt")[0] == 200  # a turn's fetch
    store = site.store.shares / "alice.git"
    assert not store.exists() and TOKEN in site.store.live_refs(site.store.cache / "alice.git")
    asked = f"https://files.example/alice/live/{TOKEN}/a.txt" if what == "link" else what
    assert server.unshare_by_hand(site.store, "alice", asked) == 0
    assert capsys.readouterr().out == "revoked live link dash of alice\n"
    assert site.store.revoked(store) == {TOKEN}
    site.store.sync_live("alice")
    site.store.last_fetch.clear()
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404
    if what != "all":  # taken by that check, as any link the mirror names
        assert site.request(f"/alice/live/{OTHER}/a.txt")[0] == 302
    # its ref still on GitHub, it is taken again, as an answer is, and is there once in the record
    assert server.unshare_by_hand(site.store, "alice", "dash") == 0
    # with the version that the other link's move took meanwhile
    version = "" if what == "all" else f"revoked live.dash.1 ({sha[:12]}) of alice\n"
    assert capsys.readouterr().out == "revoked live link dash of alice\n" + version
    assert (store / server.REVOKED).read_text().split().count(TOKEN) == 1


@pytest.mark.parametrize("cut", ["damaged", "without HEAD"])
def test_a_mirror_that_cant_be_read_is_said_and_stops_no_other_revocation(
    site, capsys, monkeypatch, cut
):
    """#1386 item 1: `unshare` reads the mirror too. One that git can't read, or a folder without
    its `HEAD`, as a stop while it was being made leaves one, which read as empty (#1606), is
    said, exit 1, since a link that only it names may be left; what the store holds is revoked
    all the same. A repository with no mirror at all is as before. With the README's remedy, a
    purge and a fetch, the link that only the mirror names is found."""
    monkeypatch.setattr(server, "journal", lambda message: None)
    sha = live(site, {"a.txt": "one"}, "live.dash.1")
    head = site.store.cache / "alice.git" / "HEAD"
    head.write_text("damaged\n") if cut == "damaged" else head.unlink()
    said = (
        "the mirror of alice can't be read, so a live link that only it names isn't revoked: "
        "workshop/files/README.md, *Live links*, says what to do\n"
    )
    assert server.unshare_by_hand(site.store, "alice", "dash") == 1
    shown = capsys.readouterr()
    assert shown.err == said and "revoked live link dash of alice\n" in shown.out
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404
    assert sha in site.store.revoked(site.store.shares / "alice.git")
    point(site, "alice", site.share("alice", {"b.txt": "b"}, ref="b"), label="other", token=OTHER)
    assert server.unshare_by_hand(site.store, "alice", "other") == 1
    assert capsys.readouterr().err == said + "no such share of alice\n"
    assert site.store.remove("alice", "purged by hand")
    assert server.unshare_by_hand(site.store, "alice", "other") == 1
    assert capsys.readouterr().err == "no such share of alice\n"
    assert site.request(f"/alice/{'9' * 40}/")[0] == 404  # which fetches the mirror again
    assert server.unshare_by_hand(site.store, "alice", "other") == 0
    assert capsys.readouterr().out == "revoked live link other of alice\n"


@pytest.mark.parametrize("asked", ["dash", "?", "token", "link", "all"])
def test_a_live_link_whose_name_the_store_lost(site, monkeypatch, asked):
    """#1606 (Codex on #1643): a held link whose name the store has lost, as a rollback's first
    record drops it, is no such share by its name, until the next check writes it again; by `?`,
    which `shares` prints for it, its token, its link or `all`, it goes. The mirror's name isn't
    looked at for it: told from a token or a commit, it took four of Codex's rounds on #1673."""
    monkeypatch.setattr(server, "journal", lambda message: None)
    sha = live(site, {"a.txt": "one"}, "live.dash.1")
    names = site.store.shares / "alice.git" / server.SHARE_NAMES
    names.write_text(f"{sha} live.dash.1\n")  # the token's line gone
    given = {"token": TOKEN, "link": f"https://files.example/alice/live/{TOKEN}/a.txt"}
    found = asked != "dash"
    assert server.unshare_by_hand(site.store, "alice", given.get(asked, asked)) == int(not found)
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == (404 if found else 302)
    if not found:
        assert site.store.check_all_shares(site.api) == {}  # which writes its name again
        assert server.unshare_by_hand(site.store, "alice", "dash") == 0
        assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404

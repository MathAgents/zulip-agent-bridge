"""Live share links on the file server (#1109): `/<repo>/live/<token>/…` redirects to the share
that GitHub's `refs/zab/live/<NAME>/<token>` names, as the server's own copy has it; a move is
taken when asked, a revocation at once. Real git and HTTP to local bare repositories, GitHub's
API faked, through `test_shares`' site; offline, no credentials."""

from __future__ import annotations

import shutil
import subprocess
import threading
from contextlib import closing
from http.client import HTTPConnection

import pytest
from test_shares import LISTING, ORG, Site, git, path_of, repo, server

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


def held(store, sha) -> bool:
    """Whether the store has the commit's object at all, reachable or not."""
    found = subprocess.run(  # noqa: S603
        ["/usr/bin/git", "-C", str(store), "cat-file", "-e", sha], capture_output=True
    )
    return found.returncode == 0


def recheck(site, token=TOKEN, name="alice"):
    """`POST /_zab/recheck/<name>/live/<token>`, past its per-token and per-minute limits."""
    for limit in (site.store.rechecked, site.store.moved, site.store.move_repo_times):
        limit.clear()
    return site.request(f"/_zab/recheck/{name}/live/{token}", "POST")


def live(site, files, ref, label="dash", token=TOKEN, name="alice"):
    """A share pushed and opened, the live ref moved to it, and the recheck asked: as
    `zab share --live` does. The share's commit."""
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


def test_a_move_is_taken_when_asked_and_the_version_before_stays(site):
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    assert site.request(f"/alice/{second}/a.txt") == (200, b"two")
    # not yet asked: still the first
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{first}/a.txt"
    assert recheck(site) == (200, b"live\n")
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{second}/a.txt"
    assert site.request(f"/alice/{first}/a.txt") == (200, b"one")  # until it is revoked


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
    if target == "theirs":
        other = live(site, {"a.txt": "theirs"}, "live.dash.9", token=OTHER)
        point(site, "alice", other)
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
    """Codex round 1 on #1110: a recheck whose move can't read the repository's ID now answers
    503, which `zab share --live` retries, never a quiet `live` for the link left behind."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    site.api.answers[path_of("alice")] = answer
    assert recheck(site)[0] == 503
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{first}/a.txt"
    site.api.answers[path_of("alice")] = repo("alice", 1)
    assert recheck(site) == (200, b"live\n")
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


def test_a_first_run_whose_recheck_failed_is_taken_at_the_hourly_check(site):
    """The review of #1110 (F1): a new link's token is only in the mirror until it is taken;
    the hourly check takes those too, not only the links the store holds."""
    sha = site.share("alice", {"a.txt": "one"}, ref="live.dash.1")
    point(site, "alice", sha)
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200  # the share opened; no recheck
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404
    assert site.store.check_all_shares(site.api) == {}
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{sha}/a.txt"


def test_moves_have_their_own_limits_and_never_spend_the_revocations(site, monkeypatch):
    """The review of #1110 (F2): a move is a fetch and one lookup, within each repository's
    `MOVES_PER_MINUTE`; the rechecks' budget, which revokes, is not spent, and no repository
    spends more than `RECHECKS_PER_REPO_HOUR` of it."""
    monkeypatch.setattr(server, "RECHECKS_PER_HOUR", 0)  # none left for revocations
    sha = live(site, {"a.txt": "one"}, "live.dash.1")  # a move all the same
    for _ in range(server.MOVES_PER_MINUTE - 1):
        site.store.moved.clear()  # past the token's 10 seconds
        assert site.request(f"/_zab/recheck/alice/live/{TOKEN}", "POST") == (200, b"live\n")
    site.store.moved.clear()
    assert site.request(f"/_zab/recheck/alice/live/{TOKEN}", "POST")[0] == 503  # the minute's
    other = live(site, {"b.txt": "bob's"}, "live.dash.1", token=OTHER, name="bob")
    assert site.request(f"/bob/live/{OTHER}/b.txt")[0] == 302  # another repository's own
    # a revocation spends the rechecks' budget, none left here: 503, the link kept
    git(site.remotes / "alice.git", "update-ref", "-d", f"refs/zab/live/dash/{TOKEN}")
    assert recheck(site)[0] == 503
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{sha}/a.txt"
    monkeypatch.setattr(server, "RECHECKS_PER_HOUR", 120)
    monkeypatch.setattr(server, "RECHECKS_PER_REPO_HOUR", 1)
    assert recheck(site) == (200, b"revoked\n")
    site.store.rechecked.clear()
    assert site.request(f"/_zab/recheck/alice/{sha}", "POST")[0] == 503  # alice's hour spent
    assert site.request(f"/_zab/recheck/bob/{other}", "POST") == (200, b"kept\n")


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

    def broken(name, token):
        if name == "alice":
            raise server.GitError(128, f"fatal: bad ref refs/zab/live/dash/{TOKEN}".encode())
        return real(name, token)

    monkeypatch.setattr(site.store, "take_live", broken)
    site.store.check_all_shares(site.api)
    assert fetch(site, f"/bob/live/{OTHER}/b.txt")[1]["location"] == f"/bob/{second}/b.txt"
    assert "live check failed repo=alice: GitError" in caplog.text
    assert TOKEN not in caplog.text


@pytest.mark.parametrize("spent", ["MOVES_PER_HOUR", "MOVES_PER_MINUTE"])
def test_a_revocation_still_works_once_the_moves_are_spent(site, monkeypatch, spent):
    """Codex round 1 after the review of #1110: past the moves' limits, a live recheck makes a
    revocation-only check, on the rechecks' budget: it revokes a link whose ref is gone, and
    never moves one (a 503)."""
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    monkeypatch.setattr(server, spent, 0)
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    assert site.request(f"/alice/{second}/a.txt")[0] == 200
    assert recheck(site)[0] == 503  # no move past the limits
    assert fetch(site, f"/alice/live/{TOKEN}/a.txt")[1]["location"] == f"/alice/{first}/a.txt"
    git(site.remotes / "alice.git", "update-ref", "-d", f"refs/zab/live/dash/{TOKEN}")
    assert recheck(site) == (200, b"revoked\n")
    assert site.request(f"/alice/live/{TOKEN}/a.txt")[0] == 404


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

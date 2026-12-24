"""Share links on the file server (#710): served from a store of their own, which outlives the
repository's mirror (#714), and revoked only when the repository they came from says so. Real git
and HTTP to local bare repositories, GitHub's API faked; offline, no credentials."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path

import pytest

DIRECTORY = Path(__file__).resolve().parents[3] / "workshop/files"
spec = importlib.util.spec_from_file_location("snapshot_server_shares", DIRECTORY / "server.py")
server = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = server
spec.loader.exec_module(server)
pytestmark = pytest.mark.integration

#: Any organization (#693): none is built in, and the example deployment's is not this one.
ORG = "Example-Org"
LISTING = f"/orgs/{ORG}/repos?type=private&per_page=100&page=1"


def git(root, *args):
    return subprocess.check_output(  # noqa: S603
        [
            "/usr/bin/git",
            "-C",
            str(root),
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@e.invalid",
            *args,
        ],
        stderr=subprocess.DEVNULL,
        text=True,
    ).strip()


def repo(name: str, ident: int, owner: str = ORG) -> tuple[int, dict]:
    return 200, {"id": ident, "name": name, "owner": {"login": owner}, "private": True}


class FakeAPI:
    def __init__(self, answers):
        self.answers, self.calls = dict(answers), []

    def get(self, path):
        self.calls.append(path)
        answer = self.answers.get(path, (404, None))
        if isinstance(answer, BaseException):
            raise answer
        return answer


def path_of(name: str) -> str:
    return f"/repos/{ORG}/{name}"


class Site:
    def __init__(self, tmp_path, *, relative: bool = False):
        # keyed by organization, as on GitHub (review of #770)
        self.remotes, self.tmp = tmp_path / "remotes" / ORG, tmp_path
        work = tmp_path / "work"
        work.mkdir()
        git(work, "init", "-q", "--initial-branch=main")
        self.turns = {}
        for name in ("alice", "bob"):
            remote = self.remotes / f"{name}.git"
            remote.mkdir(parents=True)
            git(remote, "init", "-q", "--bare")
            git(remote, "config", "gc.auto", "0")
            (work / "note.txt").write_text(f"{name}'s whole repository\n")
            (work / "secret-plans.txt").write_text("not shared\n")
            git(work, "add", ".")
            git(work, "commit", "-q", "-m", name)
            self.turns[name] = git(work, "rev-parse", "HEAD")
            git(work, "push", "-q", str(remote), "HEAD:refs/zab/turns/s/1")
        # by name, as the adoption looks a repository up, and by ID, as the checks do
        self.api = FakeAPI(
            {
                path_of("alice"): repo("alice", 1),
                path_of("bob"): repo("bob", 2),
                "/repositories/1": repo("alice", 1),
                "/repositories/2": repo("bob", 2),
            }
        )
        base = Path() if relative else tmp_path  # relative: from the test's working directory
        self.store = server.Store(
            base / "cache",
            shares=base / "state" / "shares",
            org=ORG,
            test_remotes=self.remotes.parent,
        )
        self.store.api = lambda: self.api
        self.store.fetch_interval = 0.01  # a new share in a mirror fetches at once (#473)
        self.http = server.Server(("127.0.0.1", 0), self.store)
        self.thread = threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()

    def share(self, name: str, files: dict[str, str], ref: str = "s1") -> str:
        """A commit holding only `files`, as `zab share` makes one, pushed to its ref."""
        work = self.tmp / f"share-{name}-{ref}"
        work.mkdir()
        git(work, "init", "-q")
        for path, text in files.items():
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            (work / path).write_text(text)
        git(work, "add", "-f", ".")
        paths = "".join(f"Path: {p}\n" for p in files)
        git(work, "commit", "-q", "-m", f"zab share\n\n{paths}Nonce: {'ab' * 32}")
        git(work, "push", "-q", str(self.remotes / f"{name}.git"), f"HEAD:refs/zab/shares/{ref}")
        return git(work, "rev-parse", "HEAD")

    def request(self, path, method="GET"):
        with closing(HTTPConnection(*self.http.server_address, timeout=10)) as conn:
            conn.request(method, path)
            response = conn.getresponse()
            return response.status, response.read()

    def close(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()


@pytest.fixture
def site(tmp_path):
    site = Site(tmp_path)
    yield site
    site.close()


def test_a_share_is_served_from_its_store_and_lists_only_what_was_shared(site):
    sha = site.share("alice", {"paper/main.pdf": "%PDF-1.7\n", "paper/fig/a.png": "png"})
    assert site.request(f"/alice/{sha}/paper/main.pdf") == (200, b"%PDF-1.7\n")
    status, root = site.request(f"/alice/{sha}/")
    assert status == 200 and b"paper/" in root and b"note.txt" not in root
    assert b"secret-plans" not in root
    status, folder = site.request(f"/alice/{sha}/paper/")
    assert b"main.pdf" in folder and b"fig/" in folder
    store = site.store.shares / "alice.git"
    # kept under its commit, its name on GitHub beside it (Codex round 1 on #740)
    assert git(store, "for-each-ref", "--format=%(refname)") == f"refs/zab/shares/{sha}"
    assert site.store.recorded(store, server.SHARE_NAMES) == {sha: "s1"}
    assert site.store.share_ids(store) == {sha: 1}  # its repository, when it was taken
    # the mirror fetches the shares with the turns, and serves the turns alone
    mirror = site.store.cache / "alice.git"
    assert "refs/zab/shares/s1" in git(mirror, "for-each-ref", "--format=%(refname)")
    assert site.store.prepare("alice", sha, "").where == store
    assert site.store.prepare("alice", site.turns["alice"], "").where == mirror


def test_a_store_given_relative_paths_still_takes_a_share(tmp_path, monkeypatch):
    """Codex on #740 (at 2e136c86): with a relative `--cache`, as in a hand run, the mirror was
    a relative fetch source for the share store's `git -C <store>`, so no share was ever taken
    (a 404) while the turns were served; the store makes its paths absolute."""
    monkeypatch.chdir(tmp_path)
    site = Site(tmp_path, relative=True)
    try:
        sha = site.share("alice", {"a.txt": "shared\n"})
        assert site.request(f"/alice/{sha}/a.txt") == (200, b"shared\n")
        assert site.request(f"/alice/{site.turns['alice']}/note.txt")[0] == 200
        assert site.store.cache == tmp_path / "cache"
        assert site.store.shares == tmp_path / "state" / "shares"
    finally:
        site.close()


def test_the_denylist_applies_to_a_share_too(site):
    sha = site.share("alice", {"auth.json": "DECOY", "keep.txt": "ok", ".aws/config": "DECOY"})
    assert site.request(f"/alice/{sha}/keep.txt") == (200, b"ok")
    for path in ("auth.json", ".aws/config"):
        assert site.request(f"/alice/{sha}/{path}")[0] == 404
    root = site.request(f"/alice/{sha}/")[1]
    assert b"auth.json" not in root and b".aws" not in root


def test_a_share_outlives_its_repository_and_a_gone_repository_revokes_nothing(site):
    sha = site.share("alice", {"page.html": "<h1>hi</h1>"})
    assert site.request(f"/alice/{sha}/page.html")[0] == 200
    shutil.rmtree(site.remotes / "alice.git")  # deleted on "GitHub"
    site.api.answers[path_of("alice")] = (404, None)
    site.api.answers["/repositories/1"] = (404, None)
    site.api.answers[LISTING] = (200, [{"name": "bob", "private": True}])
    assert site.store.check(site.api)["removed"] == ["alice"]  # #714: the mirror goes
    assert not (site.store.cache / "alice.git").exists()
    assert site.store.check_all_shares(site.api) == {}
    assert site.request(f"/alice/{sha}/page.html") == (200, b"<h1>hi</h1>")
    assert site.request(f"/alice/{site.turns['alice']}/note.txt")[0] == 404  # the turns are gone


def test_a_revoked_share_stops_and_is_never_taken_again(site, caplog):
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/s1")  # `--revoke`
    assert site.store.check_all_shares(site.api) == {"alice": [sha]}
    assert site.request(f"/alice/{sha}/a.txt")[0] == 404
    store = site.store.shares / "alice.git"
    assert site.store.revoked(store) == {sha}
    assert sha not in git(store, "rev-list", "--all", "--objects")  # pruned
    assert "share revoked repo=alice: its ref is gone from GitHub" in caplog.text
    assert sha not in caplog.text  # a share's commit is its link's capability
    # its ref back on GitHub (a stale copy pushed again): still revoked
    work = next(site.tmp.glob("share-alice-s1"))
    git(work, "push", "-q", str(site.remotes / "alice.git"), "HEAD:refs/zab/shares/s1")
    site.store.last_fetch.clear()
    assert site.request(f"/alice/{sha}/a.txt")[0] == 404


@pytest.mark.parametrize(
    "answer",
    [
        (404, None),  # its repository gone, whatever now has the name
        repo("alice", 1, owner="someone"),  # transferred: another owner's
        (401, None),  # a bad token
        (503, None),  # an outage
        TimeoutError(),
        (200, {"id": 1, "name": "alice"}),  # no owner: no answer
        repo("alice", 9),  # another ID: no answer about this one
    ],
)
def test_only_the_repository_it_came_from_revokes_a_share(site, answer):
    """The reviewer on #740: a share's repository is looked up by the ID recorded when it was
    taken (`/repositories/<id>`), never by the name, which a new repository may have taken."""
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/s1")
    site.api.answers["/repositories/1"] = answer
    site.api.answers[path_of("alice")] = repo("alice", 7)  # a new repository with the name
    site.api.calls.clear()
    assert site.store.check_all_shares(site.api) == {}
    assert site.api.calls == ["/repositories/1"]  # by its ID, never by the name
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200


def test_a_renamed_repository_revokes_by_its_name_now(site):
    """Looked up by its ID, the repository is followed through its rename."""
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    shutil.move(site.remotes / "alice.git", site.remotes / "alice-renamed.git")
    site.api.answers["/repositories/1"] = repo("alice-renamed", 1)
    assert site.store.check_all_shares(site.api) == {}  # its ref is still there
    git(site.remotes / "alice-renamed.git", "update-ref", "-d", "refs/zab/shares/s1")
    assert site.store.check_all_shares(site.api) == {"alice": [sha]}


def test_a_listing_that_fails_revokes_nothing(site, monkeypatch):
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/s1")

    def unreachable(name):
        raise server.GitError(128, b"fatal: unable to access")

    monkeypatch.setattr(site.store, "remote_shares", unreachable)
    assert site.store.check_all_shares(site.api) == {}
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200


@pytest.mark.parametrize(
    "lookup", [None, (503, None), (429, None), TimeoutError(), (200, {"id": 1, "name": "alice"})]
)
def test_a_share_is_not_taken_without_its_repositorys_id(site, lookup):
    """The reviewer on #740: a share taken without the ID could never be revoked. Without a
    token, or an answer, its request is a 503, which `zab share`'s first opening retries, and
    nothing is kept; once GitHub answers, it is taken with its ID and names."""
    if lookup is None:
        site.store.api = lambda: None  # no token
    else:
        site.api.answers[path_of("alice")] = lookup
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 503
    store = site.store.shares / "alice.git"
    assert sha not in site.store.share_refs(store) and site.store.share_ids(store) == {}
    site.store.api = lambda: site.api
    site.api.answers[path_of("alice")] = repo("alice", 1)
    site.store.last_fetch.clear()
    assert site.request(f"/alice/{sha}/a.txt") == (200, b"shared")
    assert site.store.share_ids(store) == {sha: 1}
    assert site.store.recorded(store, server.SHARE_NAMES) == {sha: "s1"}


def later(store):
    """Past every key's `RECHECK_EVERY` seconds: its listings', rechecks' and revocations'."""
    for last in (store.looked, store.rechecked, store.revoking):
        last.clear()


def test_the_recheck_revokes_at_once_and_is_limited(site, monkeypatch):
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    url = f"/_zab/recheck/alice/{sha}"
    calls = len(site.api.calls)
    assert site.request(url, "POST") == (200, b"kept\n")  # listed on GitHub: nothing asked (#1219)
    assert len(site.api.calls) == calls and not site.store.recheck_times
    assert site.request(url, "POST")[0] == 503  # once every RECHECK_EVERY seconds each
    later(site.store)
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/s1")
    assert site.request(url, "POST") == (200, b"revoked\n")
    assert len(site.store.revocation_times) == 1 and not site.store.recheck_times
    assert site.request(f"/alice/{sha}/a.txt")[0] == 404
    later(site.store)
    calls = len(site.api.calls)
    assert site.request(url, "POST")[0] == 404  # no share now: no GitHub call
    assert site.request(f"/_zab/recheck/alice/{'a' * 40}", "POST")[0] == 404
    assert site.request(f"/_zab/recheck/alice/{site.turns['alice']}", "POST")[0] == 404
    assert len(site.api.calls) == calls
    assert site.request(url)[0] == 404  # GET: no such route
    assert site.request(f"/alice/{sha}/x", "POST")[0] == 404


def test_each_check_by_id_has_its_hourly_budget_and_needs_a_token(site, monkeypatch):
    """#1219: a share listed on GitHub is kept with neither budget spent; a ref gone spends the
    revocations' budget, and refs that can't be listed the rechecks'; each needs the token."""
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    url = f"/_zab/recheck/alice/{sha}"
    monkeypatch.setattr(server, "REVOCATIONS_PER_HOUR", 0)
    monkeypatch.setattr(server, "RECHECKS_PER_HOUR", 0)
    assert site.request(url, "POST") == (200, b"kept\n")
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/s1")
    later(site.store)
    assert site.request(url, "POST")[0] == 503  # the revocations' hour spent
    monkeypatch.setattr(server, "REVOCATIONS_PER_HOUR", 120)
    site.store.api = lambda: None
    later(site.store)
    assert site.request(url, "POST")[0] == 503  # no token
    site.store.api = lambda: site.api
    real, unlisted = site.store.remote_shares, [True]

    def listing(name):  # the recheck's own listing fails; its check by ID lists by the name now
        if unlisted:
            unlisted.pop()
            raise server.GitError(128, b"fatal: unable to access")
        return real(name)

    monkeypatch.setattr(site.store, "remote_shares", listing)
    later(site.store)
    assert site.request(url, "POST")[0] == 503  # the rechecks' hour spent
    monkeypatch.setattr(server, "RECHECKS_PER_HOUR", 120)
    unlisted.append(True)
    later(site.store)
    assert site.request(url, "POST") == (200, b"revoked\n")
    assert len(site.store.recheck_times) == 1  # that recheck's: none for a listed share


@pytest.mark.parametrize("answer", [(503, None), (401, None), TimeoutError()])
def test_the_recheck_never_says_kept_when_github_doesnt_say(site, answer, monkeypatch):
    """The reviewer on #740: a recheck that can't decide is a 503 (try later), never "kept",
    and so is one whose listing of the refs fails. A share whose ref GitHub lists is decided
    (#1219); one whose ref is gone is checked by its repository's ID."""
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    url = f"/_zab/recheck/alice/{sha}"
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/s1")
    site.api.answers["/repositories/1"] = answer
    assert site.request(url, "POST")[0] == 503
    site.api.answers["/repositories/1"] = repo("alice", 1)
    later(site.store)

    def unreachable(name):
        raise server.GitError(128, b"fatal: unable to access")

    monkeypatch.setattr(site.store, "remote_shares", unreachable)
    assert site.request(url, "POST")[0] == 503
    monkeypatch.undo()
    later(site.store)
    site.api.answers["/repositories/1"] = (404, None)  # its repository gone: kept, for sure
    assert site.request(url, "POST") == (200, b"kept\n")


def test_a_share_recheck_checks_its_own_repository_alone(site):
    """Codex round 1 on #1280: a store under a name made again holds shares of two repositories.
    A share's revocation checks its own repository's shares, every version at once, so another
    repository's lookup that fails just now can't hold it up."""
    old = site.share("alice", {"a.txt": "old"}, ref="old")
    assert site.request(f"/alice/{old}/a.txt")[0] == 200
    shutil.rmtree(site.remotes / "alice.git")
    git(site.remotes, "init", "-q", "--bare", "alice.git")
    site.api.answers[path_of("alice")] = repo("alice", 7)
    site.api.answers["/repositories/7"] = repo("alice", 7)
    site.api.answers["/repositories/1"] = (503, None)
    new = site.share("alice", {"a.txt": "new"}, ref="new")
    assert site.request(f"/alice/{new}/a.txt") == (200, b"new")
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/new")
    calls = len(site.api.calls)
    assert site.request(f"/_zab/recheck/alice/{new}", "POST") == (200, b"revoked\n")
    assert site.api.calls[calls:] == ["/repositories/7"]
    assert site.request(f"/alice/{old}/a.txt") == (200, b"old")


def test_a_sweep_whose_ref_cant_be_deleted_still_stops_every_share(site, monkeypatch):
    """Codex round 4 on #1280: a share's recheck revokes every gone share of its repository; a
    ref that couldn't be deleted (a stale lock) stopped the sweep before the next share was even
    recorded, which then stayed served. Each is recorded first, which alone stops it, and the
    next check deletes the ref left."""
    first = site.share("alice", {"a.txt": "one"}, ref="s1")
    second = site.share("alice", {"b.txt": "two"}, ref="s2")
    for sha, path in ((first, "a.txt"), (second, "b.txt")):
        assert site.request(f"/alice/{sha}/{path}")[0] == 200
    for ref in ("refs/zab/shares/s1", "refs/zab/shares/s2"):
        git(site.remotes / "alice.git", "update-ref", "-d", ref)
    real = site.store.git

    def locked(repo, *args, **kw):  # whichever the sweep reaches first, the other too
        if args[:2] == ("update-ref", "-d"):
            raise server.GitError(1, b"fatal: cannot lock ref")
        return real(repo, *args, **kw)

    with monkeypatch.context() as stale:
        stale.setattr(site.store, "git", locked)
        assert site.request(f"/_zab/recheck/alice/{second}", "POST") == (200, b"revoked\n")
    assert site.request(f"/alice/{first}/a.txt")[0] == 404
    assert site.request(f"/alice/{second}/b.txt")[0] == 404
    store = site.store.shares / "alice.git"
    assert {first, second} <= site.store.revoked(store) <= {first, second}
    assert set(site.store.share_refs(store)) == {first, second}  # their refs left
    # a recheck of one so left is a 404 that spends nothing (Codex round 5 on #1280): someone
    # asking it every 10 seconds can't spend the repository's revocations
    spent = len(site.store.revocation_times)
    for _ in range(3):
        later(site.store)
        assert site.request(f"/_zab/recheck/alice/{first}", "POST")[0] == 404
    assert len(site.store.revocation_times) == spent
    assert set(site.store.check_all_shares(site.api)["alice"]) == {first, second}  # deleted now
    assert site.store.share_refs(store) == {}


def test_a_ref_a_revocation_left_is_said_and_deleted_by_the_hourly_check(site, capsys, monkeypatch):
    """#1287 (Codex round 5 on #1280): a deployer's `unshare` records the share revoked, which
    stops it, but a lock left in the store kept its ref, and so its files, and the command said
    `revoked` and exited 0. The ref is still on GitHub, so no check by ID ever finds it gone. A
    lock older than 35 seconds, a killed process's, is swept first, as an adoption sweeps one; a
    ref kept all the same is said, with exit 1, and the hourly check deletes it once it can."""
    monkeypatch.setattr(server, "journal", lambda message: None)
    one = site.share("alice", {"a.txt": "one"}, ref="one")
    two = site.share("alice", {"b.txt": "two"}, ref="two")
    for sha in (one, two):
        assert site.request(f"/alice/{sha}/")[0] == 200
    store = site.store.shares / "alice.git"
    args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
    stale = time.time() - 60
    lock = store / "refs" / "zab" / "shares" / f"{one}.lock"
    lock.write_text("")
    os.utime(lock, (stale, stale))  # a killed process's
    assert server.main([*args, "unshare", "alice", "one"]) == 0
    assert one not in site.store.share_refs(store) and not lock.exists() and not held(store, one)
    capsys.readouterr()
    lock = store / "refs" / "zab" / "shares" / f"{two}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)  # the gc packed the refs, and took the folder
    lock.write_text("")  # a process's killed within 35 seconds
    assert server.main([*args, "unshare", "alice", "two"]) == 1
    out, err = capsys.readouterr()
    assert out == f"revoked two ({two[:12]}) of alice\n" and "its ref couldn't be deleted" in err
    assert site.request(f"/alice/{two}/b.txt")[0] == 404 and two in site.store.share_refs(store)
    assert site.store.check_all_shares(site.api) == {}  # on GitHub still: nothing revoked
    assert two in site.store.share_refs(store)  # the lock is still too new
    os.utime(lock, (stale, stale))
    site.store.check_all_shares(site.api)
    assert site.store.share_refs(store) == {} and not held(store, two)


def test_a_revoked_shares_url_is_a_404_without_a_fetch(site, monkeypatch):
    """#1287, item 11 (the live checks of #1219, step 5c): a revoked share's commit is in none of
    the store's refs, so `prepare` fetched the mirror before answering its 404, and each request
    after the first waited out the repository's 5 seconds between fetches: `zab share --revoke`'s
    probes of a live link's older versions took 5 seconds each. A commit recorded revoked is a
    404 at once."""
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/s1")
    assert site.request(f"/_zab/recheck/alice/{sha}", "POST") == (200, b"revoked\n")
    real, fetched = site.store.fetch, []

    def counted(*args, **kw):
        fetched.append(args[0])
        return real(*args, **kw)

    monkeypatch.setattr(site.store, "fetch", counted)
    for path in ("a.txt", "", "a.txt"):
        assert site.request(f"/alice/{sha}/{path}")[0] == 404
    assert fetched == []


def test_a_revoked_commit_is_a_404_though_a_turn_names_it_cold_or_warm(site):
    """Codex round 1 on #1332: a revoked share's commit pushed under `refs/zab/turns/` too was a
    404 while the mirror was cold (the revocation read before any fetch), then served as a turn
    once a fetch had brought that ref: `prepare` and `found` took a turn tip before reading the
    revocations. A commit recorded revoked is a 404 whatever names it."""
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    remote = site.remotes / "alice.git"
    git(remote, "update-ref", "-d", "refs/zab/shares/s1")
    assert site.request(f"/_zab/recheck/alice/{sha}", "POST") == (200, b"revoked\n")
    git(remote, "update-ref", "refs/zab/turns/s/2", sha)  # its owner, by hand
    assert site.request(f"/alice/{sha}/a.txt")[0] == 404  # cold
    assert site.request(f"/alice/{'b' * 40}/x")[0] == 404  # a fetch, which brings that ref
    assert sha in git(site.store.cache / "alice.git", "for-each-ref", "refs/zab/turns/")
    assert site.request(f"/alice/{sha}/a.txt")[0] == 404  # warm


def test_a_commit_revoked_during_the_fetch_is_a_404_though_the_fetch_brings_its_turn(
    site, monkeypatch
):
    """#1360 item 2 (#1332's review, N2): `found` reads the revocations before the turn tips
    (Codex round 1 on #1332), which only a revocation recorded after `prepare`'s own read
    shows: here, during the fetch of a cold mirror that brings a turn ref naming the share's
    commit, as another process's `unshare` records one. In the order before, the request was
    served as that turn."""
    sha = site.share("alice", {"a.txt": "shared"})
    git(site.remotes / "alice.git", "update-ref", "refs/zab/turns/s/2", sha)  # its owner, by hand
    store, real = site.store.shares / "alice.git", site.store.fetch

    def revoked_meanwhile(*args, **kw):
        store.mkdir(parents=True, exist_ok=True)
        (store / server.REVOKED).write_text(f"{sha}\n", encoding="ascii")
        return real(*args, **kw)

    monkeypatch.setattr(site.store, "fetch", revoked_meanwhile)
    assert site.request(f"/alice/{sha}/a.txt")[0] == 404
    assert sha in git(site.store.cache / "alice.git", "for-each-ref", "refs/zab/turns/")


def test_a_deployers_unshare_of_a_share_lists_the_shares_once(site, monkeypatch):
    """#1287, item 14 (Codex round 6 on #1309, the review's N3): `unshare` of a share, no live
    link among what it names, listed the shares, two `git log` each, before and again after its
    links' loop, which had nothing to revoke. It lists them once then."""
    monkeypatch.setattr(server, "journal", lambda message: None)
    sha = site.share("alice", {"a.txt": "one"}, ref="one")
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    real, listed = site.store.list_shares, []

    def counted(name):
        listed.append(name)
        return real(name)

    monkeypatch.setattr(site.store, "list_shares", counted)
    assert server.unshare_by_hand(site.store, "alice", "one") == 0
    assert listed == ["alice"] and site.request(f"/alice/{sha}/a.txt")[0] == 404


def held(store, sha) -> bool:
    """Whether the store has the commit's object at all, reachable or not."""
    found = subprocess.run(  # noqa: S603
        ["/usr/bin/git", "-C", str(store), "cat-file", "-e", sha], capture_output=True
    )
    return found.returncode == 0


def test_a_recheck_whose_revocation_waits_too_long_is_a_503(site):
    """Codex on cf974162: an adoption may hold the repository's gate through a fetch and a
    lookup; a revocation that can't get it raises, so the recheck answers 503 (retry), never
    `kept`, and the hourly check leaves it for the next."""
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/s1")
    site.store.store_wait = 0.2
    gate = site.store.gates.setdefault("alice", server.FetchGate())
    assert gate.lock.acquire(timeout=1)
    try:
        assert site.request(f"/_zab/recheck/alice/{sha}", "POST")[0] == 503
        assert site.store.check_all_shares(site.api) == {}
    finally:
        gate.lock.release()
    later(site.store)
    assert site.request(f"/_zab/recheck/alice/{sha}", "POST") == (200, b"revoked\n")


def test_a_revoked_share_is_never_served_even_with_a_ref_left(site):
    """The reviewer on #740: `prepare` and `found` read the revoked list too, so a share
    whose ref a cut-short revocation left behind is not served."""
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    store = site.store.shares / "alice.git"
    with (store / server.REVOKED).open("a") as out:
        out.write(sha + "\n")
    assert site.request(f"/alice/{sha}/a.txt")[0] == 404


def test_a_ref_that_only_ends_like_a_share_is_none(site):
    """The reviewer on #740: `ls-remote`'s pattern matches a ref's tail."""
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    remote = site.remotes / "alice.git"
    git(remote, "update-ref", "refs/heads/x/refs/zab/shares/s1", sha)
    git(remote, "update-ref", "-d", "refs/zab/shares/s1")
    assert ("refs/heads/x/refs/zab/shares/s1", sha) not in site.store.remote_shares("alice")
    assert site.store.check_all_shares(site.api) == {"alice": [sha]}


def test_the_deployers_list_and_unshare(site, capsys, monkeypatch):
    logged = []
    monkeypatch.setattr(server, "journal", logged.append)
    one = site.share("alice", {"paper/main.pdf": "%PDF"}, ref="one")
    two = site.share("alice", {"site/index.html": "<p>"}, ref="two")
    three = site.share("alice", {"x.txt": "x"}, ref="three")
    for sha in (one, two, three):
        assert site.request(f"/alice/{sha}/")[0] == 200
    args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
    assert server.main([*args, "shares", "alice"]) == 0
    lines = sorted(capsys.readouterr().out.splitlines())
    assert len(lines) == 3
    fields = {line.split("\t")[1]: line.split("\t") for line in lines}
    assert fields["one"][0] == "alice" and fields["one"][3] == f"/alice/{one}/"
    assert fields["one"][4] == "paper/main.pdf" and fields["one"][2].startswith("20")
    assert server.main([*args, "shares"]) == 0 and len(capsys.readouterr().out.splitlines()) == 3
    assert server.main([*args, "unshare", "alice", "one"]) == 0
    assert capsys.readouterr().out == f"revoked one ({one[:12]}) of alice\n"
    assert logged == ["unshare: revoked one of alice"]  # the journal, never the commit
    assert server.main([*args, "unshare", "alice", f"https://files.example/alice/{two}/x"]) == 0
    assert server.main([*args, "unshare", "alice", "nothing"]) == 1
    capsys.readouterr()
    assert site.request(f"/alice/{one}/")[0] == 404 and site.request(f"/alice/{two}/")[0] == 404
    assert site.request(f"/alice/{three}/")[0] == 200
    assert server.main([*args, "unshare", "alice", "all"]) == 0
    assert site.request(f"/alice/{three}/")[0] == 404
    assert server.main([*args, "unshare", "../x", "all"]) == 2


def test_a_new_repository_reusing_a_share_name_takes_nothing_from_one_kept(site):
    """Codex round 1 on #740: the store keeps each share under its commit, so a repository
    made again under the name, whose share has the same name, adds a share beside the kept
    one; and the new repository, without that commit, revokes nothing of the old one's."""
    old = site.share("alice", {"a.txt": "the deleted repository's"})
    assert site.request(f"/alice/{old}/a.txt")[0] == 200
    shutil.rmtree(site.remotes / "alice.git")
    git(site.remotes, "init", "-q", "--bare", "alice.git")
    site.api.answers[path_of("alice")] = repo("alice", 7)
    site.api.answers["/repositories/1"] = (404, None)  # the deleted one
    site.api.answers["/repositories/7"] = repo("alice", 7)
    new = site.share("alice", {"b.txt": "the new repository's"}, ref="s1-again")
    work = site.tmp / "share-alice-s1-again"
    git(work, "push", "-q", "-f", str(site.remotes / "alice.git"), "HEAD:refs/zab/shares/s1")
    site.store.last_fetch.clear()
    assert site.request(f"/alice/{new}/b.txt") == (200, b"the new repository's")
    assert site.request(f"/alice/{old}/a.txt") == (200, b"the deleted repository's")
    store = site.store.shares / "alice.git"
    assert site.store.share_ids(store) == {old: 1, new: 7}
    assert site.store.check_all_shares(site.api) == {}  # the old one's repository is gone
    assert site.request(f"/alice/{old}/a.txt")[0] == 200


def test_ids_recorded_at_once_are_all_kept(site, monkeypatch):
    """Codex round 1 on #740: the adoption and the check may record at once. Each merges under
    one lock, so neither loses the other's."""
    store = site.store.shares / "alice.git"
    store.mkdir(parents=True)
    original = site.store.recorded

    def slow(share, kind, **how):
        found = original(share, kind, **how)
        threading.Event().wait(0.01)  # a read, then the other thread's turn
        return found

    monkeypatch.setattr(site.store, "recorded", slow)
    shas = [f"{n:040x}" for n in range(16)]
    threads = [threading.Thread(target=site.store.record_ids, args=(store, {s: 1})) for s in shas]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert site.store.share_ids(store) == dict.fromkeys(shas, 1)
    assert sorted(p.name for p in store.iterdir()) == [server.SHARE_IDS]  # no temporary left


def test_a_share_is_taken_only_after_a_fetch_that_succeeded(site):
    """Codex round 2 on #740: a share the mirror fetched with a turn, then revoked on GitHub
    before its first request, isn't taken from that stale mirror when the request's fetch
    fails, or is deferred by the negative cache."""
    sha = site.share("alice", {"a.txt": "shared"})
    work = site.tmp / "work"
    (work / "note.txt").write_text("a new turn\n")
    git(work, "commit", "-q", "-am", "turn 2")
    turn = git(work, "rev-parse", "HEAD")
    git(work, "push", "-q", str(site.remotes / "alice.git"), "HEAD:refs/zab/turns/s/2")
    assert site.request(f"/alice/{turn}/note.txt")[0] == 200  # the fetch takes the share too
    mirror = site.store.cache / "alice.git"
    assert "refs/zab/shares/s1" in git(mirror, "for-each-ref", "--format=%(refname)")
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/s1")  # revoked
    shutil.move(site.remotes / "alice.git", site.remotes / "away.git")  # GitHub fails
    site.store.last_fetch.clear()
    assert site.request(f"/alice/{sha}/a.txt")[0] == 404  # the fetch failed: nothing taken
    assert site.request(f"/alice/{sha}/a.txt")[0] == 404  # negatively cached: nothing taken
    assert not (site.store.shares / "alice.git").exists()
    shutil.move(site.remotes / "away.git", site.remotes / "alice.git")
    site.store.last_fetch.clear()
    site.store.failed_fetch.clear()
    assert site.request(f"/alice/{sha}/a.txt")[0] == 404  # fetched: the ref is gone
    assert "refs/zab/shares/s1" not in git(mirror, "for-each-ref", "--format=%(refname)")


def test_adoption_and_revocation_wait_for_the_store_lock_of_another_process(
    site, capsys, monkeypatch
):
    """Codex round 3 on #740: a deployer's `unshare` runs in a process of its own, whose gc
    could prune what an adoption fetches meanwhile. Both hold the store's `flock`: an adoption
    that can't get it answers 503 (retry), and takes nothing; once it's free, the share is
    taken. An `unshare` waits for it the same way."""
    import fcntl

    first = site.share("alice", {"a.txt": "one"})
    assert site.request(f"/alice/{first}/a.txt")[0] == 200
    second = site.share("alice", {"b.txt": "two"}, ref="s2")
    store = site.store.shares / "alice.git"
    site.store.store_wait = 0.2
    held = os.open(store / server.STORE_LOCK, os.O_RDWR)  # another process's, as `unshare`'s
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        site.store.last_fetch.clear()
        assert site.request(f"/alice/{second}/b.txt")[0] == 503
        assert second not in site.store.share_refs(store)
        with pytest.raises(server.FetchBusy):
            site.store.unshare("alice", first, "revoked by hand")
        assert first in site.store.share_refs(store)
        # the deployer's command says what happened (the reviewer on #740), and exits 1
        args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
        monkeypatch.setattr(server.Store, "store_wait", 0.2)
        assert server.main([*args, "unshare", "alice", first]) == 1
        assert "not revoked: s1 (" in capsys.readouterr().err
        assert first in site.store.share_refs(store)
    finally:
        os.close(held)
    site.store.last_fetch.clear()
    assert site.request(f"/alice/{second}/b.txt") == (200, b"two")
    assert site.store.unshare("alice", first, "revoked by hand")


def test_purge_leaves_the_shares(site, capsys):
    sha = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/a.txt")[0] == 200
    args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
    assert server.main([*args, "purge", "alice"]) == 0
    assert site.request(f"/alice/{sha}/a.txt") == (200, b"shared")


def test_one_stores_failure_stops_no_other_check_and_a_record_alone_is_no_share(
    site, caplog, monkeypatch
):
    """#1606 items 21 and 16: a store whose lock the service can't open (root's `unshare` could
    leave one) ended that hour's check before every later repository's. It is logged, and bob's
    share, its ref gone, is revoked. A store that holds a record of revocations alone isn't
    counted among the repositories with shares."""
    shares = {name: site.share(name, {"a.txt": name}) for name in ("alice", "bob")}
    for name, sha in shares.items():
        assert site.request(f"/{name}/{sha}/a.txt")[0] == 200
        git(site.remotes / f"{name}.git", "update-ref", "-d", "refs/zab/shares/s1")
    record = site.store.shares / "carol.git"
    record.mkdir()
    (record / server.REVOKED).write_text("c" * 40 + "\n")
    real = site.store.store_lock

    def refused(share):
        if share.name == "alice.git":
            raise PermissionError(13, "Permission denied")
        return real(share)

    monkeypatch.setattr(site.store, "store_lock", refused)
    assert site.store.check_all_shares(site.api) == {"bob": [shares["bob"]]}
    assert "share check failed repo=alice: PermissionError" in caplog.text
    assert "share check: 1 repositories with shares; revoked 1" in caplog.text


@pytest.mark.parametrize("name", ["ab" * 16, "ab" * 20], ids=["32 digits", "40 digits"])
def test_unshare_by_a_link_of_a_repository_named_by_hex_digits(site, capsys, monkeypatch, name):
    """#1606 item 18: the repository's own name in the link was taken for a live link's token,
    or for a commit, so its share's link was `no such share`."""
    monkeypatch.setattr(server, "journal", lambda message: None)
    remote = site.remotes / f"{name}.git"
    git(site.tmp, "clone", "-q", "--bare", str(site.remotes / "bob.git"), str(remote))
    site.api.answers[path_of(name)] = repo(name, 3)
    sha = site.share(name, {"a.txt": "one"})
    assert site.request(f"/{name}/{sha}/a.txt") == (200, b"one")
    args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
    link = f"https://files.example/{name}/{sha}/a.txt"
    # its name in capitals, as the server serves its links too (the review of #1643, N7)
    assert server.main([*args, "unshare", name.upper(), link]) == 0
    assert capsys.readouterr().out == f"revoked s1 ({sha[:12]}) of {name}\n"
    assert site.request(f"/{name}/{sha}/a.txt")[0] == 404

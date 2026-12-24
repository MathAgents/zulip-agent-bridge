"""A deployer revokes an answer's link on the files host (#1596, PR 3): `server.py unshare-answer
<repo> <commit>` and `server.py unshare-answers <repo>` record the commit in the share store's
`zab-revoked`, which every request reads first, with no ref to delete and nothing pushed. The
first takes the answer's whole link too (#1606); `unshare` is as before. Real git and HTTP to
local bare repositories through `test_shares`' site, GitHub's API faked; offline."""

from __future__ import annotations

import contextlib
import fcntl
import logging
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_shares import Site, git, server

LINK = "https://files.example.org"


@pytest.fixture
def site(tmp_path, monkeypatch):
    site = Site(tmp_path)
    site.logged = []
    monkeypatch.setattr(server, "journal", site.logged.append)
    yield site
    site.close()


def run(site, *what: str) -> int:
    args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
    return server.main([*args, *what])


def answer(site, name: str, turn: int, text: str) -> str:
    """Another answer's snapshot of `name`, pushed as the bridge pushes one."""
    work = site.tmp / f"answer-{name}-{turn}"
    work.mkdir()
    git(work, "init", "-q")
    (work / "page.html").write_text(text)
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", f"zab turn snapshot s/{turn}\n\nNonce: {'cd' * 32}")
    git(work, "push", "-q", str(site.remotes / f"{name}.git"), f"HEAD:refs/zab/turns/s/{turn}")
    return git(work, "rev-parse", "HEAD")


def recorded(site, name: str) -> list[str]:
    path = site.store.shares / f"{name}.git" / server.REVOKED
    return path.read_text(encoding="ascii").split() if path.exists() else []


def held(name: str, what: str) -> str:
    return (
        f"the files host keeps {what} as a share or a live link's version, which `server.py "
        f"unshare {name} <its link, commit or name>` revokes"
    )


def test_unshare_answer_revokes_an_answers_link_at_once_its_ref_still_there(site, capsys, caplog):
    """The link and its root answer the plain 404 at once, while the turn ref is still on
    GitHub and in the mirror; another answer of the repository, and another repository's, still
    open. The store is made, a directory with its lock and the record; nothing is pushed, and
    neither the journal nor the log has the commit."""
    sha, other = site.turns["alice"], answer(site, "alice", 2, "<p>two</p>")
    for path in (
        f"/alice/{sha}/note.txt",
        f"/alice/{other}/page.html",
        f"/bob/{site.turns['bob']}/",
    ):
        assert site.request(path)[0] == 200, path
    remote_refs = git(site.remotes / "alice.git", "for-each-ref")
    with caplog.at_level(logging.WARNING, logger="zab.files"):
        assert run(site, "unshare-answer", "alice", sha) == 0
    assert capsys.readouterr().out == f"revoked answer ({sha[:12]}) of alice\n"
    assert site.logged == ["unshare-answer: revoked answer of alice"]
    lines = [r.getMessage() for r in caplog.records if r.name == "zab.files"]
    assert lines == ["answer revoked repo=alice: revoked by hand"]
    for path in (f"/alice/{sha}/note.txt", f"/alice/{sha}/"):
        assert site.request(path) == (404, b"Not found\n"), path
    assert sha in git(site.store.cache / "alice.git", "for-each-ref", "refs/zab/turns/")
    assert git(site.remotes / "alice.git", "for-each-ref") == remote_refs  # nothing pushed
    assert site.request(f"/alice/{other}/page.html") == (200, b"<p>two</p>")
    assert site.request(f"/bob/{site.turns['bob']}/note.txt")[0] == 200
    store = site.store.shares / "alice.git"
    assert recorded(site, "alice") == [sha] and not (store / "HEAD").exists()
    assert sorted(p.name for p in store.iterdir()) == sorted([server.STORE_LOCK, server.REVOKED])
    assert sha not in caplog.text


def test_the_revoked_commit_pushed_again_as_a_turn_or_a_share_stays_404(site, capsys):
    """A completion retried on a VM that still has the local ref pushes the commit again, under
    another turn ref; or someone pushes it as a share. The record is read first: a 404 still,
    after the fetch that brings those refs. The commit may be given in capitals."""
    sha = site.turns["alice"]
    assert site.request(f"/alice/{sha}/note.txt")[0] == 200
    assert run(site, "unshare-answer", "alice", sha.upper()) == 0
    assert capsys.readouterr().out == f"revoked answer ({sha[:12]}) of alice\n"
    remote = site.remotes / "alice.git"
    git(remote, "update-ref", "refs/zab/turns/s/9", sha)
    git(remote, "update-ref", "refs/zab/shares/again", sha)
    assert site.request(f"/alice/{'e' * 40}/x")[0] == 404  # a fetch, which brings them
    assert sha in git(site.store.cache / "alice.git", "for-each-ref", "refs/zab/")
    assert site.request(f"/alice/{sha}/note.txt") == (404, b"Not found\n")


def test_unshare_answers_revokes_every_answer_the_mirror_holds_and_no_share(site, capsys):
    """Every tip of the mirror's turn refs, once in the record however often it is run; a share
    of the repository, and another repository's answer, still open."""
    first, second = site.turns["alice"], answer(site, "alice", 2, "<p>two</p>")
    shared = site.share("alice", {"a.txt": "shared"})
    for path in (f"/alice/{first}/", f"/alice/{second}/", f"/alice/{shared}/a.txt"):
        assert site.request(path)[0] == 200, path
    for _ in range(2):
        assert run(site, "unshare-answers", "alice") == 0
        assert capsys.readouterr().out == "revoked 2 answers of alice\n"
    assert sorted(recorded(site, "alice")) == sorted([first, second])
    assert site.logged == ["unshare-answers: revoked 2 answers of alice"] * 2
    assert site.request(f"/alice/{first}/")[0] == 404
    assert site.request(f"/alice/{second}/")[0] == 404
    assert site.request(f"/alice/{shared}/a.txt") == (200, b"shared")
    assert site.request(f"/bob/{site.turns['bob']}/note.txt")[0] == 200


def test_an_answer_the_host_hasnt_fetched_is_no_such_answer_and_nothing_is_recorded(site, capsys):
    """An answer pushed after the mirror's fetch, a commit no answer has, another repository's
    answer, a repository never mirrored: `no such answer of <repo>`, true of an answer the host
    simply hasn't fetched yet, exit 1, nothing recorded and nothing journalled, and no store made
    for the repository, which held its lock alone (#1606 item 17). Opened once, the answer is
    fetched, and then revoked."""
    assert site.request(f"/alice/{site.turns['alice']}/")[0] == 200
    later, bob = answer(site, "alice", 3, "<p>x</p>"), site.turns["bob"]
    for commit in (later, "f" * 40, bob):
        assert run(site, "unshare-answer", "alice", commit) == 1, commit
        err = capsys.readouterr().err
        assert err == "no such answer of alice: the files host has fetched none at that commit\n"
    assert run(site, "unshare-answer", "bob", bob) == 1  # never mirrored
    assert capsys.readouterr().err == (
        "no such answer of bob: the files host has fetched none at that commit\n"
    )
    for name in ("bob", "carol"):
        assert run(site, "unshare-answers", name) == 1
        assert (
            capsys.readouterr().err
            == f"no such answer of {name}: the files host has fetched none\n"
        )
    assert recorded(site, "alice") == [] and site.logged == []
    assert not site.store.shares.exists()
    assert site.request(f"/alice/{later}/page.html") == (200, b"<p>x</p>")  # fetched now
    assert run(site, "unshare-answer", "alice", later) == 0
    assert site.request(f"/alice/{later}/page.html")[0] == 404


def refusal(name: str) -> str:
    return (
        f"not an answer's link of {name}, nor its commit: give the link as it was posted, "
        f"https://<host>/{name}/<commit>/…, or the 40 hex digits after /{name}/ in it\n"
    )


def test_an_answers_whole_link_revokes_that_answer(site, capsys):
    """#1606 item 12, the maintainer's decision: a whole link of the repository named, at its
    root or a file, its path quoted as the bridge writes it, whatever the host's name, which the
    command isn't told; the names' and the digits' case as GitHub and the server read them. Each
    is the answer's commit, as the bare digits are, and no other answer's."""
    sha, other = site.turns["alice"], answer(site, "alice", 2, "<p>two</p>")
    assert site.request(f"/alice/{other}/page.html")[0] == 200
    for link in (
        f"{LINK}/alice/{sha}",
        f"{LINK}/alice/{sha}/",
        f"{LINK}/alice/{sha}/note.txt",
        f"{LINK}/alice/{sha}/a%20folder/r%C3%A9sum%C3%A9.v1..2_~-.html",
        f"{LINK}/alice/{sha}/proof.lean#L12",  # a line's, as the bridge posts it (#448)
        f"https://Files.Example.ORG/Alice/{sha.upper()}/note.txt",
        f"https://elsewhere.example/alice/{sha}/note.txt",
    ):
        assert run(site, "unshare-answer", "alice", link) == 0, link
        assert capsys.readouterr().out == f"revoked answer ({sha[:12]}) of alice\n", link
    assert recorded(site, "alice") == [sha]
    assert site.request(f"/alice/{sha}/note.txt")[0] == 404
    assert site.request(f"/alice/{other}/page.html")[0] == 200


def test_anything_but_one_link_of_the_repository_or_a_commit_is_refused(site, capsys, monkeypatch):
    """Anything else: exit 2, as for a bad repository's name, with a sentence that says what to
    give and never repeats what was given, and no store opened, so nothing is read or revoked. A
    link that a browser opens elsewhere (`..`), or that names a second commit, is never guessed
    at (#1607's rounds)."""
    sha, two = site.turns["alice"], site.turns["bob"]
    link = f"{LINK}/alice/{sha}"

    def unread(*args, **kwargs):
        raise AssertionError("the store was opened")

    monkeypatch.setattr(server, "Store", unread)
    for what in (
        # no whole link, no commit
        f"/alice/{sha}/", f"alice/{sha}", f"files.example.org/alice/{sha}/", sha[:12], sha + "0",
        f"{sha}/", "ab" * 16, "answers", "all", "g" * 40, "", LINK, f"{LINK}/alice/",
        # another repository's, another scheme, a port, a user
        f"{LINK}/bob/{sha}/note.txt", f"{LINK}/alice2/{sha}/", f"{LINK}/x/alice/{sha}/",
        f"{LINK}/bob/{two}/alice/{sha}/", f"{LINK}//alice/{sha}/", f"http://files.example.org/alice/{sha}/",
        f"HTTPS://files.example.org/alice/{sha}/", f"{LINK}:8443/alice/{sha}/",
        f"https://me@files.example.org/alice/{sha}/", f"https:///alice/{sha}/",
        # anything after the path
        f"{link}/note.txt?raw=1", f"{link}?raw=1", f"{link}/note.txt#top", f"{link}#",
        f"{link}/a.py#L", f"{link}/a.py#L1-L2", f"{link}/a.py#L1?raw=1", f"{link}/a.py?raw=1#L1",
        f"{link}/a.py#L{'1' * 40}", f"{link}/..#L1", f"{link}/.#L1",
        # a path that opens elsewhere, or a second commit
        f"{link}/../{two}/", f"{link}/..", f"{link}/./note.txt", f"{link}/%2e%2e/x",
        f"{link}/%2E./x",
        f"{link}/{two}/", f"{link}/{two}", f"{link}{two}/", f"{link}/\\x",
        # its name, its commit or a separator percent-encoded
        f"{LINK}/%61lice/{sha}/", f"{LINK}/alice/%30{sha[1:]}/", f"{LINK}/alice%2F{sha}/",
        f"{link}/%zz",
        # what a paste adds
        f" {link}/", f"{link}/ ", f"{link}/\n", f"{sha}\n", f" {sha}", f"'{link}/'", f'"{link}/"',
        f"<{link}/>", f"[note.txt]({link}/note.txt)", f"{link}/note.txt)", f"{link}/ {link}/",
        f"{link}/{link}/", f"{sha} {two}", f"{link}/é",
        # a letter that only Unicode takes for one of the name's
        f"{LINK}/al\u0131ce/{sha}/",
        # a live link
        f"{LINK}/alice/live/{'ab' * 16}/note.txt",
    ):  # fmt: skip
        assert run(site, "unshare-answer", "alice", what) == 2, what
        assert capsys.readouterr() == ("", refusal("alice")), what
    # a K that only Unicode folds to one of the name's letters (`re.ASCII`)
    assert run(site, "unshare-answer", "kit", f"{LINK}/\u212ait/{sha}/") == 2
    for command in (("unshare-answer", "../x", sha), ("unshare-answers", "a/b")):
        assert run(site, *command) == 2
        assert capsys.readouterr().err.endswith(f"not a repository name: {command[1]!r}\n")
    assert not site.store.shares.exists()
    assert site.logged == []


def test_a_link_of_a_repository_whose_name_a_link_could_misread(site):
    """A repository named by 40 hex digits, by `live`, or with a dot, which matches itself
    alone: the commit is the part after the name."""
    sha, name = site.turns["alice"], "ab" * 20
    assert server.answer_commit(name, f"{LINK}/{name}/{sha}/a.txt") == sha
    assert server.answer_commit(name, f"{LINK}/{name}/note.txt") is None
    assert server.answer_commit("live", f"{LINK}/live/{sha}/a.txt") == sha
    assert server.answer_commit("a.b", f"{LINK}/a.b/{sha}/") == sha
    assert server.answer_commit("a.b", f"{LINK}/axb/{sha}/") is None


def test_a_shares_link_is_no_answers(site, capsys):
    """A share's link is read as its commit is: no such answer, exit 1, whether the store has
    taken the share or not. Nothing is recorded, and it still opens."""
    shared = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{site.turns['alice']}/")[0] == 200  # a fetch, the share not taken
    for _ in range(2):
        assert run(site, "unshare-answer", "alice", f"{LINK}/alice/{shared}/a.txt") == 1
        assert capsys.readouterr().err == (
            "no such answer of alice: the files host has fetched none at that commit\n"
        )
        assert site.request(f"/alice/{shared}/a.txt") == (200, b"shared")  # the first takes it
    assert recorded(site, "alice") == []


def test_the_first_look_for_an_answer_stops_at_one(site, capsys, monkeypatch):
    """#1606: without a share store, `unshare-answers` read every answer's header twice, first
    only to say whether there is one to make a store for."""
    for turn in (2, 3):
        answer(site, "alice", turn, f"<p>{turn}</p>")
    assert site.request(f"/alice/{site.turns['alice']}/")[0] == 200
    fits, read = server.Store.fits, []
    monkeypatch.setattr(
        server.Store, "fits", lambda self, repo, sha: (read.append(sha), fits(self, repo, sha))[1]
    )
    assert run(site, "unshare-answers", "alice") == 0
    assert capsys.readouterr().out == "revoked 3 answers of alice\n" and len(read) == 1 + 3


def test_a_commit_the_store_holds_is_left_to_unshare(site, capsys):
    """Codex round 4's rule: a share the store took, its commit pushed under a turn ref too
    (only by hand), is no answer. `unshare-answer` refuses it, names `unshare` and writes
    nothing; `unshare-answers` leaves it out and says so. The share still opens, and the hourly
    check keeps it."""
    shared = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{shared}/a.txt")[0] == 200  # taken into the store
    git(site.remotes / "alice.git", "update-ref", "refs/zab/turns/s/2", shared)
    assert site.request(f"/alice/{'e' * 40}/x")[0] == 404  # a fetch, which brings it
    sha = site.turns["alice"]
    assert run(site, "unshare-answer", "alice", shared) == 1
    assert capsys.readouterr().err == (
        f"not revoked: answer ({shared[:12]}) of alice: {held('alice', 'it')}\n"
    )
    assert recorded(site, "alice") == [] and site.logged == []
    assert run(site, "unshare-answers", "alice") == 0
    assert capsys.readouterr().out == (
        f"revoked 1 answer of alice\nleft out: {held('alice', '1')}\n"
    )
    assert recorded(site, "alice") == [sha]
    assert shared in site.store.share_refs(site.store.shares / "alice.git")
    site.store.check_all_shares(site.store.api())
    assert site.request(f"/alice/{shared}/a.txt") == (200, b"shared")
    assert site.request(f"/alice/{sha}/note.txt")[0] == 404
    git(site.store.cache / "alice.git", "update-ref", "-d", "refs/zab/turns/s/1")  # pruned
    assert run(site, "unshare-answers", "alice") == 1  # the held tip alone is left
    assert capsys.readouterr().err == f"no such answer of alice: {held('alice', '1')}\n"
    assert recorded(site, "alice") == [sha]


def test_a_share_ref_the_host_serves_as_a_turn_is_an_answer(site, capsys):
    """A commit at both refs (only by hand): one the store took is a share, which `unshare`
    revokes, its ref deleted from the store; one the host serves as a turn, never taken (a turn
    tip is found first), is an answer, which `unshare-answer` revokes. The record stops both."""
    taken = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{taken}/a.txt")[0] == 200  # taken into the store
    turned = site.share("alice", {"b.txt": "also"}, ref="s2")
    for ref, sha in (("refs/zab/turns/s/2", taken), ("refs/zab/turns/s/3", turned)):
        git(site.remotes / "alice.git", "update-ref", ref, sha)
    assert site.request(f"/alice/{'e' * 40}/x")[0] == 404  # a fetch, which brings them
    assert site.request(f"/alice/{turned}/b.txt")[0] == 200  # served as a turn
    assert turned not in site.store.share_refs(site.store.shares / "alice.git")
    assert run(site, "unshare", "alice", f"{LINK}/alice/{taken}/a.txt") == 0
    assert capsys.readouterr().out == f"revoked s1 ({taken[:12]}) of alice\n"
    assert run(site, "unshare-answer", "alice", turned) == 0
    assert capsys.readouterr().out == f"revoked answer ({turned[:12]}) of alice\n"
    assert site.request(f"/alice/{taken}/a.txt")[0] == 404
    assert site.request(f"/alice/{turned}/b.txt")[0] == 404


def test_the_tips_recorded_are_read_under_the_lock(site, capsys, monkeypatch):
    """A tip that appears between a caller's look and the command's read, as a fetch by the
    service brings one, is taken by `unshare-answers`: the turn refs it records are read in the
    hold of the store's lock that writes the record. Without a store, one look before it says
    whether there is any answer to make one for (#1606 item 17)."""
    first = site.turns["alice"]
    assert site.request(f"/alice/{first}/")[0] == 200
    mirror = site.store.cache / "alice.git"
    assert [sha for sha, _ in site.store.refs(mirror, server.TURNS)] == [first]  # a look
    later = answer(site, "alice", 2, "<p>two</p>")
    locked, reads = server.Store.store_lock, []
    refs = server.Store.refs

    @contextlib.contextmanager
    def fetched_meanwhile(self, share):
        with locked(self, share):
            git(mirror, "fetch", "-q", str(site.remotes / "alice.git"), "+refs/zab/*:refs/zab/*")
            yield

    def counted(self, repo, prefix):
        reads.extend([prefix] if prefix == server.TURNS else [])
        return refs(self, repo, prefix)

    monkeypatch.setattr(server.Store, "store_lock", fetched_meanwhile)
    monkeypatch.setattr(server.Store, "refs", counted)
    assert run(site, "unshare-answers", "alice") == 0
    assert capsys.readouterr().out == "revoked 2 answers of alice\n"
    assert sorted(recorded(site, "alice")) == sorted([first, later]) and len(reads) == 2


@pytest.mark.parametrize(
    ("command", "error", "said"),
    [
        (("unshare-answer",), server.GitError(128, b"fatal: bad object"), "GitError"),
        (("unshare-answers",), subprocess.TimeoutExpired(["git"], 30), "TimeoutExpired"),
        (("unshare-answers",), PermissionError(13, "Permission denied"), "PermissionError"),
    ],
)
def test_a_mirror_that_cant_be_read_is_a_refusal(site, capsys, monkeypatch, command, error, said):
    """git's error, its timeout or the mirror's permissions: exit 1, one line and no traceback,
    nothing recorded or journalled; the answer still opens."""
    sha = site.turns["alice"]
    assert site.request(f"/alice/{sha}/note.txt")[0] == 200
    refs = server.Store.refs

    def broken(self, repo, prefix):
        if prefix == server.TURNS:
            raise error
        return refs(self, repo, prefix)

    with monkeypatch.context() as patch:
        patch.setattr(server.Store, "refs", broken)
        assert run(site, *command, "alice", *([sha] if command == ("unshare-answer",) else [])) == 1
    each = f"answer ({sha[:12]})" if command == ("unshare-answer",) else "answers"
    assert capsys.readouterr().err == (
        f"not revoked: {each} of alice: its mirror or share store can't be read ({said})\n"
    )
    assert recorded(site, "alice") == [] and site.logged == []
    assert site.request(f"/alice/{sha}/note.txt")[0] == 200


def test_a_busy_store_revokes_no_answer_and_says_so(site, capsys, monkeypatch):
    """The store's lock held by another process for its 35 seconds (here 0.2): exit 1, and the
    answer is not recorded, so its link still opens."""
    sha = site.turns["alice"]
    shared = site.share("alice", {"a.txt": "shared"})  # a store, whose lock can be held
    assert site.request(f"/alice/{shared}/a.txt")[0] == 200
    assert site.request(f"/alice/{sha}/note.txt")[0] == 200
    monkeypatch.setattr(server.Store, "store_wait", 0.2)
    lock = os.open(site.store.shares / "alice.git" / server.STORE_LOCK, os.O_RDWR)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert run(site, "unshare-answer", "alice", sha) == 1
    finally:
        os.close(lock)
    assert capsys.readouterr().err == (
        f"not revoked: answer ({sha[:12]}) of alice: the store is busy: try again\n"
    )
    assert recorded(site, "alice") == [] and site.request(f"/alice/{sha}/note.txt")[0] == 200


def test_the_hourly_check_keeps_the_record_and_asks_github_nothing_for_it(site, capsys):
    """A store made for the record alone holds no share: the hourly check visits it, looks
    nothing up for it, and leaves the record; the link stays 404. A purge of the deleted
    repository's mirror leaves the record too, and a later `unshare-answer` finds no answer."""
    sha = site.turns["alice"]
    assert site.request(f"/alice/{sha}/")[0] == 200
    assert run(site, "unshare-answer", "alice", sha) == 0
    capsys.readouterr()
    calls = len(site.api.calls)
    assert site.store.check_all_shares(site.store.api()) == {}
    assert len(site.api.calls) == calls and recorded(site, "alice") == [sha]
    assert site.request(f"/alice/{sha}/")[0] == 404
    assert run(site, "purge", "alice") == 0
    capsys.readouterr()
    assert recorded(site, "alice") == [sha]
    assert run(site, "unshare-answer", "alice", sha) == 1
    assert capsys.readouterr().err == (
        "no such answer of alice: the files host has fetched none at that commit\n"
    )


def test_unshare_says_what_main_says_of_an_answer_and_writes_nothing(site, capsys):
    """`unshare` is as before: an answer's commit, its link, or the word `answers` is no share,
    refused with main's words, exit 1, and nothing is written; the answer still opens."""
    sha = site.turns["alice"]
    assert site.request(f"/alice/{sha}/note.txt")[0] == 200
    for what in (sha, f"{LINK}/alice/{sha}/note.txt", "answers"):
        assert run(site, "unshare", "alice", what) == 1, what
        assert capsys.readouterr().err == "no such share of alice\n", what
    assert not site.store.shares.exists() or list(site.store.shares.iterdir()) == []
    assert site.logged == [] and site.request(f"/alice/{sha}/note.txt")[0] == 200


def test_a_tag_or_a_tree_at_a_turn_ref_is_no_answer(site, capsys):
    """The fresh review: a turn ref at anything but a commit of 256 KiB at most is the plain 404
    (README, *An answer's link ends*), no answer's link, which only a hand pushes. Neither
    command records it or counts it; `unshare-answer` of it is `no such answer`."""
    sha, remote = site.turns["alice"], site.remotes / "alice.git"
    git(remote, "tag", "-a", "-m", "a tag", "t1", sha)
    tag, tree = git(remote, "rev-parse", "t1"), git(remote, "rev-parse", f"{sha}^{{tree}}")
    git(remote, "update-ref", "refs/zab/turns/s/7", tag)
    git(remote, "update-ref", "refs/zab/turns/s/8", tree)
    assert site.request(f"/alice/{sha}/note.txt")[0] == 200  # the mirror made, with all three
    for other in (tag, tree):
        assert site.request(f"/alice/{other}/") == (404, b"Not found\n"), other
    assert run(site, "unshare-answers", "alice") == 0
    assert capsys.readouterr().out == "revoked 1 answer of alice\n"
    for other in (tag, tree):
        assert run(site, "unshare-answer", "alice", other) == 1, other
        assert capsys.readouterr().err == (
            "no such answer of alice: the files host has fetched none at that commit\n"
        )
    assert recorded(site, "alice") == [sha]


OWNER = (
    "nothing revoked: the mirrors or the share stores are another user's: run it as the files "
    "service's user, with `sudo -u zab-files`\n"
)


@pytest.mark.parametrize("whose", ["cache", "shares"])
def test_a_repositorys_own_mirror_or_store_of_another_users_is_refused(
    site, capsys, monkeypatch, whose
):
    """Codex round 1 on #1673: the directories are the running user's, and alice's mirror or
    share store another's: a record or a lock written there, the service couldn't read. Refused
    before anything is opened, as on main; bob's are not looked at."""
    kept = {"cache": site.store.cache, "shares": site.store.shares}[whose] / "alice.git"
    shared = site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{shared}/")[0] == 200 and kept.is_dir()
    stat = Path.stat

    def of_another(path, **kwargs):
        found = stat(path, **kwargs)
        if path != kept:
            return found
        return SimpleNamespace(st_mode=found.st_mode, st_uid=found.st_uid + 1)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", of_another)
        assert run(site, "unshare-answers", "bob") == 1  # none fetched
        capsys.readouterr()
        patch.setattr(server, "Store", None)  # never opened
        for command in (("unshare", "Alice", "all"), ("unshare-answers", "alice")):
            assert run(site, *command) == 2, command
            assert capsys.readouterr() == ("", OWNER)
    assert site.request(f"/alice/{shared}/")[0] == 200 and site.logged == []


@pytest.mark.parametrize("whose", ["cache", "shares"])
def test_a_run_as_another_user_opens_and_makes_nothing(site, capsys, monkeypatch, whose):
    """#1606 item 19: root's run, say, where *By hand* has `sudo -u zab-files`. git refuses
    another user's mirror, which ended `unshare` in a traceback, and a store, a lock or a record
    of root's the service couldn't open (the fresh review of #1607; #1608). One refusal at the
    entry of the three commands, before any store is opened: exit 2, nothing made, recorded or
    journalled, and both links still open. Either directory's owner is enough."""
    sha, shared = site.turns["alice"], site.share("alice", {"a.txt": "shared"})
    assert site.request(f"/alice/{sha}/")[0] == site.request(f"/alice/{shared}/")[0] == 200
    store = site.store.shares / "alice.git"
    before = sorted(p.name for p in store.iterdir())
    args = {"cache": site.store.cache, "shares": site.store.shares}
    args |= {k: site.tmp / "none" for k in args if k != whose}  # the other isn't there
    argv = [f"--{k}={path}" for k, path in args.items()]
    with monkeypatch.context() as patch:
        patch.setattr(server.os, "geteuid", lambda: os.getuid() + 1)
        patch.setattr(server, "Store", None)  # never opened
        for command in (
            ("unshare", "alice", shared),
            ("unshare", "alice", "all"),
            ("unshare-answer", "alice", sha),
            ("unshare-answers", "alice"),
            ("unshare-answers", "bob"),  # nothing of bob's there: the directory's owner alone
        ):
            assert server.main([*argv, *command]) == 2, command
            assert capsys.readouterr() == (
                "",
                OWNER,
            )
    assert sorted(p.name for p in store.iterdir()) == before and site.logged == []
    assert not (site.tmp / "none").exists()
    assert site.request(f"/alice/{sha}/")[0] == site.request(f"/alice/{shared}/")[0] == 200


def test_the_readme_says_how_a_deployer_revokes_an_answer():
    """The README's *By hand*: both commands, what the first takes, what they record
    and leave, and their refusals, in the commands' own words; nothing tells a deployer to give
    an answer to `unshare`."""
    readme = server.__file__.rsplit("/", 1)[0] + "/README.md"
    with open(readme, encoding="utf-8") as text:
        flat = " ".join(text.read().split())
    for words in (
        "`unshare-answer <repo> '<link>'` revokes the answer that the link opens",
        "or its commit alone, the 40 hex digits that follow `/<repo>/` in it",
        "Anything else is refused, exit 2, before anything is read",
        "For a link of the repository's own that is refused so, give its commit",
        "opens such an answer again while its turn ref is on GitHub or in the mirror",
        "`unshare-answers <repo>` revokes every answer the files host has fetched",
        "the command pushes nothing",
        "`unshare-answer` refuses it and names `unshare`, and `unshare-answers` leaves it out",
        "`no such answer of <repo>: the files host has fetched none at that commit`, exit 1",
        "# revoked answer (<commit's first 12>) of <repo>",
        "# revoked <n> answers of <repo>",
    ):
        assert words in flat, words
    for words in ("unshare <repo> answers", "unshare <repo> '<an answer's link", "named `answers`"):
        assert words not in flat, words

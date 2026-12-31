"""A repository whose fetch outlasts its visitors, is cut off, or can't start (#2022): its links
answer 503 until the server has asked GitHub, no other repository waits for it, and nothing half
downloaded stays on the disk. Real git and HTTP to local bare repositories through `test_shares`'
site, a slow fetch held at a file, GitHub's API faked; offline."""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
from test_live import OTHER, TOKEN, fetch, live, point, recheck, where
from test_shares import ORG, Site, git, server

from zab.admin import fileshost

pytestmark = pytest.mark.integration

#: A slow fetch of the mirror `$1`: what it has written so far (`SO_FAR`), then git's own once the
#: file `$2` is there. It is killed as git is, by its process group, and leaves what it wrote then,
#: as git does. Its partial pack goes only after git's own fetch: before it, the server could look
#: when there is no file.
SLOW = """%s
touch "$1/begun"
while [ ! -e "$2" ]; do sleep 0.02; done
mirror=$1; shift 2; "$@"; code=$?
rm -f "$mirror/begun" "$mirror/objects/pack/tmp_pack_test"; exit $code """
SO_FAR = {
    "a partial pack": 'echo partial > "$1/objects/pack/tmp_pack_test"',
    "nothing": "",
    # each is partial for a moment only: git's way with fewer than 100 objects
    "a loose object": 'echo some | git -C "$1" hash-object -w --stdin > /dev/null',
    # git checks what came with it, which may take minutes
    "a pack that landed": """(shift 2; export GIT_CONFIG_COUNT=1
GIT_CONFIG_KEY_0=fetch.unpackLimit GIT_CONFIG_VALUE_0=1 "$@")""",
}


def until(true, what: str) -> None:
    deadline = time.monotonic() + 60
    while not true():
        assert time.monotonic() < deadline, what
        time.sleep(0.01)


class Slow:
    """`site`'s fetches of the repositories in `held`, each slow until `release`."""

    def __init__(self, site: Site, monkeypatch) -> None:
        self.site, self.held, self.go, self.patch = site, set(), site.tmp / "go", monkeypatch
        self.fetches: list[subprocess.Popen] = []
        self.so_far, self.looks = "a partial pack", 0
        real = subprocess.Popen

        def popen(argv, **kw):
            mirror = argv[argv.index("-C") + 1]
            if "fetch" not in argv or not any(
                mirror.endswith(f"/cache/{n}.git") for n in self.held
            ):
                return real(argv, **kw)
            begun, script = Path(mirror, "begun"), SLOW % SO_FAR[self.so_far]
            begun.unlink(missing_ok=True)
            proc = real(["/bin/sh", "-c", script, "sh", mirror, str(self.go), *argv], **kw)
            wait = proc.communicate

            def communicate(stdin=None, timeout=None):
                # git's limit passes at once for a held fetch, once it has begun, and for no other
                # git, which a busy machine can stop for longer than any short limit
                if timeout == server.GIT_LIMIT and not self.go.exists():
                    until(lambda: begun.exists() or self.go.exists(), "it never began")
                    self.looks, timeout = self.looks + 1, 0.05
                return wait(stdin, timeout)

            proc.communicate = communicate
            self.fetches.append(proc)
            return proc

        monkeypatch.setattr(server.subprocess, "Popen", popen)

    def opened(self, name: str, sha: str) -> tuple[int, dict, bytes]:
        """A visit to `name`'s new commit whose fetch is held: its answer. The fetch goes on as
        the long one, and git's limit and the visitors' wait are the usual ones again."""
        self.held.add(name)
        self.site.store.visit_wait = 0.2
        answer = fetch(self.site, f"/{name}/{sha}/note.txt")
        until(lambda: self.site.store.long_fetch == name, "its fetch never became a long one")
        self.site.store.visit_wait = 60.0
        return answer

    def looked(self) -> None:
        """Until the server has looked at the held fetch a few times more."""
        enough = self.looks + 4
        until(lambda: self.looks >= enough, "the server looks at it no more")

    def release(self) -> None:
        self.held.clear()
        self.go.touch()
        until(lambda: not self.site.store.pending_tips, "the long fetch never ended")
        self.go.unlink()


@pytest.fixture
def site(tmp_path):
    site = Site(tmp_path)
    yield site
    site.close()


@pytest.fixture
def slow(site, monkeypatch):
    slow = Slow(site, monkeypatch)
    yield slow
    slow.go.touch()


def turn(site, name: str, number: int = 2) -> str:
    """A new answer of `name`'s, pushed: its commit."""
    work = site.tmp / "work"
    (work / "note.txt").write_text(f"{name}'s answer {number}\n")
    git(work, "commit", "-q", "-am", f"{name} {number}")
    git(work, "push", "-q", str(site.remotes / f"{name}.git"), f"HEAD:refs/zab/turns/s/{number}")
    return git(work, "rev-parse", "HEAD")


def again(site) -> None:
    """Past the minute in which a failed fetch puts the next one off."""
    site.store.last_fetch.clear()
    site.store.failed_fetch.clear()


def logged(caplog) -> str:
    """The log, each cut fetch's own time in it as `N`: on a busy machine it isn't 0."""
    return re.sub(r"cut off after \d+ s:", "cut off after N s:", caplog.text)


def partial(site, name: str = "alice") -> list[str]:
    objects = site.store.cache / f"{name}.git" / "objects"
    return sorted(p.name for pattern in ("tmp_*", ".tmp-*") for p in objects.rglob(pattern))


def test_a_long_fetch_goes_on_while_everything_else_is_served(site, slow, caplog):
    """#2022, 1 and 3: a fetch was cut off after 30 seconds, landed nothing, and started over at
    the next visit, for good, and its visitors were told 404. It goes on past them now: a 503 for
    this repository's new links, at once while it lasts, and all it had fetched served after it."""
    old = site.turns["alice"]
    assert site.request(f"/alice/{old}/note.txt")[0] == 200
    new = turn(site, "alice")
    status, headers, body = slow.opened("alice", new)
    assert (status, body) == (503, server.BEHIND) and headers["retry-after"] == "60"
    assert headers["cache-control"] == "no-store"
    assert site.request(f"/alice/{new}/note.txt") == (503, server.BEHIND)  # no wait for it
    assert "the repository's long fetch is under way" in caplog.text
    assert site.request(f"/alice/{old}/note.txt")[0] == 200
    assert site.request(f"/bob/{site.turns['bob']}/note.txt")[0] == 200  # its own fetch
    assert site.request(f"/nobody/{new}/note.txt")[0] == 404
    assert partial(site) == ["tmp_pack_test"]  # never touched while it runs
    server.Store(site.store.cache)  # nor by a deployer's command
    assert partial(site) == ["tmp_pack_test"]
    slow.release()
    assert site.request(f"/alice/{new}/note.txt") == (200, b"alice's answer 2\n")
    assert not site.store.long_fetch
    assert new not in caplog.text


def test_a_long_fetch_holds_up_no_revocation_and_brings_no_share(site, slow):
    """What a long fetch saw on GitHub is minutes old at its end. A share revoked meanwhile, which
    the store never held, has nothing for its recheck to revoke, so that taking it from that fetch
    would serve it after `zab share --revoke` said it was gone. The next request's own fetch, a
    quick one, takes a share. And a share held is revoked at once, as while no fetch runs."""
    held = site.share("alice", {"a.txt": "held"}, ref="s1")
    assert site.request(f"/alice/{held}/a.txt")[0] == 200
    gone = site.share("alice", {"a.txt": "gone"}, ref="s2")
    kept = site.share("alice", {"a.txt": "kept"}, ref="live.dash.1")
    point(site, "alice", kept)
    assert slow.opened("alice", gone)[0] == 503
    for ref in ("s1", "s2"):
        git(site.remotes / "alice.git", "update-ref", "-d", f"refs/zab/shares/{ref}")
    assert site.request(f"/_zab/recheck/alice/{held}", "POST") == (200, b"revoked\n")
    assert site.request(f"/alice/{held}/a.txt")[0] == 404
    assert site.request(f"/_zab/recheck/alice/{gone}", "POST")[0] == 404
    # the long fetch lists the refs as they were at its start
    git(site.remotes / "alice.git", "update-ref", "refs/zab/shares/s2", gone)
    slow.release()
    git(site.remotes / "alice.git", "update-ref", "-d", "refs/zab/shares/s2")
    store = site.store.shares / "alice.git"
    assert gone in site.store.share_refs(site.store.cache / "alice.git")
    assert not site.store.share_refs(store) and not site.store.live_store(store)
    assert site.request(f"/alice/{kept}/a.txt") == (200, b"kept")
    assert recheck(site) == (200, b"live\n") and TOKEN in site.store.live_store(store)
    assert site.request(f"/alice/{gone}/a.txt")[0] == 404


@pytest.mark.parametrize("why", ["its limit", "the disk", "another long fetch"])
def test_a_fetch_cut_off_leaves_nothing_and_the_next_one_lands(
    site, slow, monkeypatch, caplog, why
):
    """#2022, 2: what a cut fetch had downloaded stayed in the mirror, one more of it at each try,
    until the disk was full. Past `GIT_LIMIT` a fetch goes on only within `FETCH_LIMIT`, above the
    disk's reserve, and as the one long fetch, so that others hold the second slot only briefly."""
    assert site.request(f"/bob/{site.turns['bob']}/note.txt")[0] == 200
    new = turn(site, "bob")
    if why == "its limit":
        monkeypatch.setattr(server, "FETCH_LIMIT", 0.0)
        said = "cut off after N s: workshop/files/README.md, *A repository too large to fetch*"
    elif why == "the disk":
        real = shutil.disk_usage
        free = iter([server.DISK_RESERVE])  # at its start; then less
        usage = lambda path: real(path)._replace(free=next(free, server.DISK_RESERVE - 1))  # noqa: E731
        monkeypatch.setattr(server.shutil, "disk_usage", usage)
        said = "2047 MiB free on the disk, less than the 2048 MiB kept free"
    else:
        assert slow.opened("alice", site.turns["alice"])[0] == 503
        said = "cut off after N s: another long fetch is under way"
    slow.held.add("bob")
    site.store.visit_wait = 60.0
    assert site.request(f"/bob/{new}/note.txt") == (503, server.BEHIND)
    assert f"fetch failed repo=bob exit=timeout/error: {said}" in logged(caplog)
    assert "partial downloads removed repo=bob" in caplog.text and not partial(site, "bob")
    assert slow.fetches[-1].returncode is not None  # ended, not left to go on beside the next one
    assert site.request(f"/bob/{new}/note.txt")[0] == 503  # put off for a minute
    assert site.request(f"/bob/{site.turns['bob']}/note.txt")[0] == 200
    if why == "another long fetch":
        assert site.store.long_fetch == "alice" and partial(site) == ["tmp_pack_test"]
    monkeypatch.undo()
    slow.release()
    again(site)
    assert site.request(f"/bob/{new}/note.txt") == (200, b"bob's answer 2\n")


def test_a_failed_fetch_puts_the_next_off_by_the_time_it_took(site, monkeypatch):
    """One that takes its whole limit would otherwise hold the one long fetch nearly always."""
    clock = [1000.0]
    monkeypatch.setattr(server.time, "monotonic", lambda: clock[0])

    def git_(repo, *args, **kw):
        clock[0] += 900.0
        raise server.FetchBusy("cut off")

    (site.store.cache / "alice.git").mkdir()
    (site.store.cache / "alice.git" / "HEAD").touch()
    monkeypatch.setattr(site.store, "git", git_)
    with pytest.raises(server.FetchBusy):
        site.store.fetch_now("alice", site.store.cache / "alice.git")
    assert site.store.last_fetch["alice"] == 1900.0 + 900.0


def test_no_fetch_starts_on_a_disk_nearly_full(site, monkeypatch, caplog):
    """#2022, 4: a full disk stops every repository's new links, and the host's other services.
    Below the reserve no fetch starts, a new repository's and a mirror's alike: a 503, and the log
    says why; what is mirrored is served. A mirror's own partial downloads go first."""
    assert site.request(f"/alice/{site.turns['alice']}/note.txt")[0] == 200
    (site.store.cache / "alice.git/objects/pack/tmp_pack_left").write_text("cut")
    new = turn(site, "alice")
    fetched, real = [], site.store.git
    monkeypatch.setattr(
        site.store, "git", lambda r, *a, **kw: fetched.append(a[0]) or real(r, *a, **kw)
    )
    with monkeypatch.context() as full:
        full.setattr(server, "DISK_RESERVE", 1 << 62)
        for link in (f"/alice/{new}/note.txt", f"/bob/{site.turns['bob']}/note.txt"):
            assert site.request(link) == (503, server.BEHIND)
        assert site.request(f"/alice/{site.turns['alice']}/note.txt")[0] == 200
    assert "fetch" not in fetched and not partial(site)
    assert not (site.store.cache / "bob.git").exists()
    for name in ("alice", "bob"):
        assert f"fetch failed repo={name} exit=timeout/error: " in caplog.text
    assert "MiB kept free: workshop/files/README.md, *A full disk*, says what to do" in caplog.text
    again(site)
    assert site.request(f"/alice/{new}/note.txt")[0] == 200


def test_partial_downloads_go_at_the_services_start_and_before_a_fetch(site, caplog):
    """#2022, 2: those a restart or a kill left, of a fetch and of git's gc, and nothing else; a
    deployer's command, beside which the service may be fetching, removes none."""
    assert site.request(f"/alice/{site.turns['alice']}/note.txt")[0] == 200
    objects = site.store.cache / "alice.git/objects"
    before = {p for p in objects.rglob("*") if p.is_file()}

    def leave():
        for left in ("pack/tmp_pack_a1", "pack/.tmp-7-pack-b2.pack", "3f/tmp_obj_c3"):
            (objects / left).parent.mkdir(exist_ok=True)
            (objects / left).write_text("cut")

    leave()
    server.Store(site.store.cache)
    assert len(partial(site)) == 3
    server.Store(site.store.cache, org=ORG)
    assert {p for p in objects.rglob("*") if p.is_file()} == before
    leave()
    site.store.last_fetch.clear()
    assert site.request(f"/alice/{'a' * 40}/note.txt")[0] == 404
    assert {p for p in objects.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize(
    ("said", "status"),
    [
        (b"remote: Repository not found.\nfatal: repository 'https://github.com/o/r.git/' not "
         b"found\n", 404),
        (b"fatal: unable to access 'https://github.com/o/r.git/': Could not resolve host\n", 503),
        (b"fatal: Authentication failed for 'https://github.com/o/r.git/'\n", 503),
    ],
)  # fmt: skip
def test_only_githubs_not_found_is_a_404(site, monkeypatch, said, status):
    """#2022, 3: every failed or put off fetch was a 404, which says that the commit isn't on
    GitHub: with GitHub out of reach, or the token expired, no one knows."""
    real = site.store.git

    def git_(repo, *args, **kw):
        if args[0] == "fetch":
            raise server.GitError(128, said)
        return real(repo, *args, **kw)

    monkeypatch.setattr(site.store, "git", git_)
    for _ in range(2):  # the fetch's own answer, then the one put off
        assert site.request(f"/alice/{site.turns['alice']}/note.txt")[0] == status


def test_a_purge_during_a_long_fetch_leaves_no_mirror_and_the_next_visit_makes_it(
    site, slow, monkeypatch, capsys
):
    """A deployer's `purge`, in a process of its own, holds no gate of the service's."""
    monkeypatch.setattr(server, "journal", lambda message: None)
    sha = site.turns["alice"]
    assert slow.opened("alice", sha)[0] == 503
    args = ["--cache", str(site.store.cache), "--shares", str(site.store.shares)]
    assert server.main([*args, "purge", "alice"]) == 0
    assert "removed mirror of alice" in capsys.readouterr().out
    slow.release()
    assert not list(site.store.cache.glob("alice*")) and not site.store.long_fetch
    again(site)
    assert site.request(f"/alice/{sha}/note.txt")[0] == 200


@pytest.mark.parametrize("made", [False, True])
def test_an_hourly_checks_own_fetch_is_never_a_long_one(site, slow, caplog, made):
    """The check goes from repository to repository: a few slow ones would put off the others'
    revocations by an hour (Codex round 1 on #2025). Cut off at `GIT_LIMIT`, it takes no live link;
    also where the mirror is `made` again for a link that the store only recorded."""
    for name in ("alice", "bob"):
        share = site.share(name, {"a.txt": "one"}, ref="live.dash.1")
        point(site, name, share)
        assert site.request(f"/{name}/{share}/a.txt")[0] == 200
    mirror, store = site.store.cache / "alice.git", site.store.shares / "alice.git"
    first, other = site.store.live_store(store), "f" * 32
    for name in ("alice", "bob"):  # another link's run, whose opening failed
        point(site, name, site.share(name, {"a.txt": "two"}, ref="live.o.1"), "o", other)
    if made:
        site.store.record_ids(store, {other: 1})
        assert site.store.remove("alice", "purged by hand")
    slow.held.add("alice")
    site.store.last_fetch.clear()
    check = threading.Thread(target=site.store.check_all_shares, args=(site.api,), daemon=True)
    check.start()
    check.join(60)
    assert not check.is_alive() and not site.store.long_fetch
    said = "cut off after N s: an hourly check waits no longer"
    assert f"fetch failed repo=alice exit=timeout/error: {said}" in logged(caplog)
    assert slow.fetches[-1].returncode is not None and not partial(site)
    assert mirror.exists() != made and site.store.live_store(store) == first
    assert other in site.store.live_store(site.store.shares / "bob.git")  # checked all the same
    slow.held.clear()
    again(site)
    site.store.sync_live("alice")  # a later check's, a quick one
    assert set(site.store.live_store(store)) == {TOKEN, other}


def test_a_fetch_that_becomes_long_lets_a_revocation_waiting_for_it_through(site):
    """The gate asked for in the fetch's first `GIT_LIMIT` seconds, and long before it is free."""
    share = site.share("alice", {"a.txt": "one"}, ref="s1")
    assert site.request(f"/alice/{share}/a.txt")[0] == 200

    class Held:
        def acquire(self, timeout):
            site.store.long_fetch = "alice"
            return False

    site.store.gates["alice"] = server.FetchGate()
    site.store.gates["alice"].lock = Held()
    assert site.store.unshare_all("alice", [share], "test") == [share]
    assert site.request(f"/alice/{share}/a.txt")[0] == 404


def test_a_recheck_that_a_long_fetch_refuses_spends_nothing(site):
    """A live link whose move a recheck would finish: asked again after the fetch, it is."""
    point(site, "alice", site.share("alice", {"a.txt": "one"}, ref="live.dash.1"))
    site.store.long_fetch = "alice"
    with pytest.raises(server.FetchBusy, match="long fetch is under way"):
        site.store.finish_live("alice", TOKEN)
    site.store.long_fetch = ""
    site.store.spend_recheck("alice", TOKEN)  # not refused: the first within the token's time


def known(site) -> str:
    """`alice`'s new commit, her mirror made before it: whose objects are none of its fetch's."""
    assert site.request(f"/alice/{site.turns['alice']}/note.txt")[0] == 200
    for path in (site.store.cache / "alice.git/objects").rglob("*"):
        os.utime(path, (0, 0))
    return turn(site, "alice")


def test_a_fetch_that_has_brought_nothing_is_cut_off_early(site, slow, monkeypatch, caplog):
    """GitHub silent, or the connection, held a small repository's fetch for `FETCH_LIMIT`, then
    put its next one off for as long."""
    new = known(site)
    monkeypatch.setattr(server, "SILENT_LIMIT", 0.0)
    slow.so_far = "nothing"
    slow.held.add("alice")
    assert site.request(f"/alice/{new}/note.txt") == (503, server.BEHIND)
    assert "fetch failed repo=alice exit=timeout/error: nothing arrived in 0 s" in caplog.text
    assert slow.fetches[-1].returncode is not None and not site.store.long_fetch
    assert site.request(f"/alice/{new}/note.txt")[0] == 503  # put off for a minute
    slow.release()
    again(site)
    assert site.request(f"/alice/{new}/note.txt")[0] == 200


def test_a_fetch_slow_to_begin_goes_on(site, slow, monkeypatch):
    """GitHub prepares a large pack for minutes, and sends nothing of it meanwhile, but 5 bytes
    every 5 seconds: git's own speed limit cut off about half of such fetches."""
    new = known(site)
    slow.so_far = "nothing"
    assert slow.opened("alice", new)[0] == 503
    assert not [arg for arg in slow.fetches[-1].args if "http.lowspeed" in arg.lower()]
    slow.looked()
    (site.store.cache / "alice.git/objects/pack/tmp_pack_test").write_text("partial")
    monkeypatch.setattr(server, "SILENT_LIMIT", 0.0)
    slow.looked()
    slow.release()
    assert site.request(f"/alice/{new}/note.txt")[0] == 200


@pytest.mark.parametrize("so_far", ["a loose object", "a pack that landed"])
def test_a_fetch_with_no_partial_download_now_may_have_brought_much(
    site, slow, monkeypatch, so_far
):
    """The server looks every 30 seconds, and may never see a file half written."""
    new = known(site)
    monkeypatch.setattr(server, "SILENT_LIMIT", 0.0)
    slow.so_far = so_far
    assert slow.opened("alice", new)[0] == 503
    slow.looked()
    packs = list((site.store.cache / "alice.git/objects/pack").glob("*.pack"))
    assert not partial(site) and bool(packs) == (so_far == "a pack that landed")
    slow.release()
    assert site.request(f"/alice/{new}/note.txt")[0] == 200


def test_no_thread_to_fetch_in_is_a_503_that_keeps_no_place(site, monkeypatch):
    real, link = server.threading.Thread.start, f"/alice/{site.turns['alice']}/note.txt"

    def start(thread):
        if "aside" in getattr(thread._target, "__qualname__", ""):
            raise RuntimeError("can't start new thread")
        real(thread)

    with monkeypatch.context() as full:
        full.setattr(server.threading.Thread, "start", start)
        assert site.request(link) == (503, server.BEHIND)
    assert not site.store.gates and not site.store.pending_tips
    assert site.request(link)[0] == 200


def test_a_share_is_copied_only_with_room_for_it(site, monkeypatch, caplog):
    """Codex round 3 on #2028: a share's copy into its store asks for the reserve too, on the
    stores' own disk, after a mirror's fetch that had it on its own. Without it an opening is a
    503 that leaves nothing behind, and a live link stays where it was, at its opening, its
    recheck and the hourly check, which goes on to the other repositories."""
    real, shares, free = shutil.disk_usage, site.store.shares, [1 << 40]

    def usage(path):
        return real(path)._replace(free=free[0] if shares in (path, *path.parents) else 1 << 40)

    monkeypatch.setattr(server.shutil, "disk_usage", usage)
    first = live(site, {"a.txt": "one"}, "live.dash.1")
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    point(site, "alice", second)
    plain = site.share("alice", {"a.txt": "no link's"})
    other = site.share("bob", {"b.txt": "bob's"}, ref="live.dash.1")
    point(site, "bob", other, token=OTHER)
    free[0] = 5 << 20
    for link in (f"/alice/{second}/a.txt", f"/alice/{plain}/a.txt", f"/bob/{other}/b.txt"):
        assert site.request(link) == (503, server.BEHIND)
    said = "share not taken repo=%s: 5 MiB free on the disk, less than the 2048 MiB kept free: "
    assert said % "alice" in caplog.text and said % "bob" in caplog.text
    assert not (shares / "bob.git").exists()
    free[0] = 1 << 40
    again(site)
    assert site.request(f"/bob/{other}/b.txt") == (200, b"bob's")
    for ref in ("shares/live.dash.1", f"live/dash/{OTHER}"):
        git(site.remotes / "bob.git", "update-ref", "-d", f"refs/zab/{ref}")
    free[0] = 5 << 20
    caplog.clear()
    assert recheck(site) == (200, b"kept\n")
    assert site.store.check_all_shares(site.api) == {"bob": [other, OTHER]}
    assert said % "alice" in caplog.text and "failed" not in caplog.text
    assert where(site) == f"/alice/{first}/a.txt"
    assert site.store.share_ids(shares / "alice.git") == {first: 1, TOKEN: 1}
    free[0] = 1 << 40
    assert site.request(f"/alice/{second}/a.txt") == (200, b"two")
    assert where(site) == f"/alice/{second}/a.txt"


def test_a_share_copy_cut_off_leaves_nothing(site, monkeypatch):
    """What it had written could take the disk below the reserve, and no later copy would start,
    whose end removes it."""
    real, sha = site.store.git, site.share("alice", {"a.txt": "one"})

    def cut(repo, *args, **kw):
        if args[0] == "fetch" and repo == site.store.shares / "alice.git":
            (repo / "objects/pack/tmp_pack_cut").write_text("half")
            raise subprocess.TimeoutExpired("git", server.GIT_LIMIT)
        return real(repo, *args, **kw)

    with monkeypatch.context() as slow:
        slow.setattr(site.store, "git", cut)
        assert site.request(f"/alice/{sha}/a.txt") == (503, server.BEHIND)
    assert not list(site.store.shares.glob("*/objects/pack/tmp_*"))
    assert site.request(f"/alice/{sha}/a.txt") == (200, b"one")


def test_a_live_link_moves_without_room_to_a_share_the_store_holds(site, monkeypatch):
    """The reviewer on #2023: that move copies nothing, so a full disk holds up none."""
    live(site, {"a.txt": "one"}, "live.dash.1")
    second = site.share("alice", {"a.txt": "two"}, ref="live.dash.2")
    assert site.request(f"/alice/{second}/a.txt")[0] == 200
    point(site, "alice", second)
    real, shares = shutil.disk_usage, site.store.shares

    def usage(path):
        return real(path)._replace(free=5 << 20 if shares in (path, *path.parents) else 1 << 40)

    monkeypatch.setattr(server.shutil, "disk_usage", usage)
    assert site.store.check_all_shares(site.api) == {}
    assert where(site) == f"/alice/{second}/a.txt"


def restarted(site) -> None:
    """The service again, on the same mirrors and stores."""
    site.close()
    store = server.Store(
        site.store.cache, shares=site.store.shares, org=ORG, test_remotes=site.remotes.parent
    )
    store.api, store.fetch_interval = lambda: site.api, site.store.fetch_interval
    site.store, site.http = store, server.Server(("127.0.0.1", 0), store)
    site.thread = threading.Thread(target=site.http.serve_forever, args=(0.01,), daemon=True)
    site.thread.start()


def test_a_killed_services_share_copy_goes_at_the_next_start(site, monkeypatch):
    """Codex round 4 on #2030: what it left could take the disk below the reserve, and no copy,
    whose end removes it, would start again: every new share shut out for good."""
    first = site.share("alice", {"a.txt": "one"})
    assert site.request(f"/alice/{first}/a.txt")[0] == 200
    left = site.store.shares / "alice.git/objects/pack/tmp_pack_killed"
    left.write_text("half")
    real = shutil.disk_usage
    monkeypatch.setattr(
        server.shutil, "disk_usage",
        lambda path: real(path)._replace(free=5 << 20 if left.exists() else 1 << 40),
    )  # fmt: skip
    new = site.share("bob", {"b.txt": "new"})
    assert site.request(f"/bob/{new}/b.txt") == (503, server.BEHIND)
    server.Store(site.store.cache, shares=site.store.shares)  # a deployer's command removes none
    assert left.exists()
    restarted(site)
    assert not left.exists()
    assert site.request(f"/bob/{new}/b.txt") == (200, b"new")
    assert site.request(f"/alice/{first}/a.txt") == (200, b"one")


def test_the_start_leaves_a_store_it_cant_lock_and_doesnt_wait(site, monkeypatch):
    """A deployer's `unshare` may run its gc in one, and one may be damaged; the others are swept.
    One without a lock's file never had a copy, and gets no file."""
    stores = {name: site.store.shares / f"{name}.git" for name in ("a", "b", "busy", "none", "z")}
    for name, store in stores.items():
        (store / "objects/pack").mkdir(parents=True)
        (store / "objects/pack/tmp_pack_left").write_text("half")
        if name != "none":
            (store / server.STORE_LOCK).touch()
    (stores["b"] / server.STORE_LOCK).unlink()
    (stores["b"] / server.STORE_LOCK).mkdir()  # can't be opened to lock it
    monkeypatch.setattr(server.Store, "store_wait", 120.0)
    with open(stores["busy"] / server.STORE_LOCK) as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        began = time.monotonic()
        restarted(site)
        assert time.monotonic() - began < 60
    kept = [name for name, s in stores.items() if (s / "objects/pack/tmp_pack_left").exists()]
    assert kept == ["b", "busy", "none"]
    assert not (stores["none"] / server.STORE_LOCK).exists()


def test_the_hosts_health_is_two_numbers_and_names_nothing(site, monkeypatch):
    """#2022, 5: what the admin server's bot reads, and anyone can: the disk's free space, and how
    many repositories' fetches keep failing. One failure is no such thing, nor is a repository that
    GitHub doesn't have, which anyone may ask for."""
    clock, said, real = [5000.0], [b""], site.store.git

    def git_(repo, *args, **kw):
        if args[0] == "fetch" and said[0]:
            raise server.GitError(128, said[0])
        return real(repo, *args, **kw)

    def tried(at: float, name: str = "alice", why: bytes = b"fatal: unable to access\n") -> int:
        """How many fail after a fetch of `name` that fails so `at` seconds from the start."""
        clock[0], said[0] = 5000.0 + at, why
        if why:
            with pytest.raises(server.GitError):
                site.store.fetch_now(name, site.store.cache / f"{name}.git")
        else:
            site.store.fetch_now(name, site.store.cache / f"{name}.git")
        return site.store.health()["failing"]

    usage, day = shutil.disk_usage(site.store.cache), server.FAILING_FORGET
    monkeypatch.setattr(site.store, "git", git_)
    with monkeypatch.context() as fake:
        fake.setattr(server.time, "monotonic", lambda: clock[0])
        fake.setattr(server.shutil, "disk_usage", lambda path: usage._replace(free=(5 << 30) - 1))
        absent = b"fatal: repository 'https://github.com/o/r.git/' not found\n"
        assert [tried(at, "bob", absent) for at in (0, 700)] == [0, 0]
        assert [tried(at) for at in (0, 599, 600)] == [0, 0, 1]
        status, headers, body = fetch(site, server.HEALTH_PATH)
        assert (status, headers["content-type"]) == (200, "application/json")
        assert headers["cache-control"] == "no-store"
        assert body == b'{"version": 1, "free_gib": 4, "failing": 1}\n'
        # as the bot reads it, which says the reserve in words of its own
        assert fileshost.parse_health(body) == fileshost.Health(free_gib=4, failing=1)
        assert fileshost.HEALTH_PATH == server.HEALTH_PATH
        assert fileshost.RESERVE_GIB << 30 == server.DISK_RESERVE
        assert tried(601, why=b"") == 0  # it succeeded
        assert [tried(at) for at in (700, 1300)] == [0, 1]
        clock[0] += day  # nobody asked for it since
        assert site.store.health()["failing"] == 0 and tried(1400 + day) == 0  # and afresh then
        assert tried(2000 + day) == 1 and site.store.remove("alice", "purged by hand")
        assert site.store.health()["failing"] == 0


def test_a_name_refused_for_the_disk_is_no_failing_repository(site, monkeypatch):
    """GitHub is never asked for it, so that anyone's made-up names were counted, each like a
    repository that can't be fetched, while the disk was under the reserve."""
    clock = [5000.0]
    monkeypatch.setattr(server.time, "monotonic", lambda: clock[0])
    repo = site.store.cache / "nobody.git"
    with monkeypatch.context() as full:
        full.setattr(server, "DISK_RESERVE", 1 << 62)
        for _ in range(2):
            with pytest.raises(server.FetchBusy, match="kept free"):
                site.store.fetch_now("nobody", repo)
            clock[0] += server.FAILING_AFTER
        assert not site.store.failing and site.store.health()["failing"] == 0


def test_a_full_record_of_failures_drops_the_one_tried_longest_ago(site, monkeypatch):
    """Those of an outage, each failed once and asked for no more, kept every later one out."""
    clock, real = [5000.0], site.store.git

    def git_(repo, *args, **kw):
        if args[0] == "fetch":
            raise server.GitError(128, b"fatal: unable to access\n")
        return real(repo, *args, **kw)

    monkeypatch.setattr(server.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(site.store, "git", git_)
    monkeypatch.setattr(server, "FAILING_MAX", 3)
    for name in ("one", "two", "three", "one", "alice", "alice"):
        clock[0] += server.FAILING_AFTER
        with pytest.raises(server.GitError):
            site.store.fetch_now(name, site.store.cache / f"{name}.git")
    assert list(site.store.failing) == ["three", "one", "alice"]
    assert site.store.health()["failing"] == 2  # `one` and `alice`


def test_every_mirror_that_the_hourly_check_finds_failing_is_counted(site, monkeypatch):
    """In the same order every hour: with a record of 256, each of 300 dropped the next one before
    its turn, and the count was 0 (Codex round 1 on #2026)."""
    clock = [5000.0]

    def git_(repo, *args, **kw):
        if args[0] == "fetch":
            raise server.GitError(128, b"fatal: unable to access\n")
        return b""

    monkeypatch.setattr(server.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(site.store, "git", git_)
    for _ in range(2):
        clock[0] += 3600
        for n in range(300):
            with pytest.raises(server.GitError):
                site.store.fetch_now(f"r{n}", site.store.cache / f"r{n}.git", check=True)
    assert site.store.health()["failing"] == 300


def test_a_fetch_that_an_hourly_check_cut_off_isnt_counted(site, monkeypatch):
    """A large repository that nobody opens a link of was warned of for good: only the check tried,
    which never waits for it. A check's other failures count as anyone's do."""
    clock, real, why = [5000.0], site.store.git, [b""]

    def git_(repo, *args, go_on=None, **kw):
        if args[0] != "fetch":
            return real(repo, *args, **kw)
        if why[0]:
            raise server.GitError(128, why[0])
        return go_on()  # 30 seconds have passed

    monkeypatch.setattr(server.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(site.store, "git", git_)

    def checked() -> int:
        clock[0] += 3600
        with pytest.raises(OSError):
            site.store.fetch_now("alice", site.store.cache / "alice.git", check=True)
        return site.store.health()["failing"]

    assert [checked(), checked()] == [0, 0] and not site.store.failing
    why[0] = b"fatal: unable to access\n"
    assert [checked(), checked()] == [0, 1]
    kept, why[0] = dict(site.store.failing), b""
    assert checked() == 1 and site.store.failing == kept  # a cut neither ends nor prolongs them

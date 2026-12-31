"""`zab share` (issue #710): a commit of the paths alone, with a nonce, pushed to
`refs/zab/shares/<name>` through the deploy-key alias (a fake ssh into local bare repositories,
as the snapshot tests do), its link opened once; refusals that push nothing; list and revoke.
Offline: the file server is a fake `http`."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
from email.utils import formatdate
from pathlib import Path

import httpx
import pytest

from workspace.conftest import FAKE_SSH, real, run_git
from zab import cli
from zab.tools import share as s
from zab.workspace import git as g
from zab.workspace.local import LocalWorkspace

BASE = "https://files.example"
ORIGIN = "git@github.com-alice:MathAgents/alice.git"
CONFIG = f"""
[backends.claude]
kind = "claude"
accounts = {{ main = "account" }}

[[bots]]
name = "claude-alice"
zuliprc = "missing.zuliprc"
backend = "claude"

[render]
refserve_url = "{BASE}/"
"""


class Server:
    """The file server's answers: `answer(method, url)` gives each status (default 200)."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.answer = lambda method, url: 200

    def __call__(self, method, url, timeout):
        self.calls.append((method, url))
        return self.answer(method, url)


@pytest.fixture
def vm(tmp_path, monkeypatch):
    """A checkout of MathAgents/alice whose origin is the deploy-key alias, a bare repository
    behind a fake ssh; zab's config with the file server; the checkout as the cwd."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "github"
    script = tmp_path / "fake-ssh"
    script.write_text(FAKE_SSH)
    script.chmod(0o755)
    monkeypatch.setitem(g._PUSH_ENV, "GIT_SSH_COMMAND", f"{script} {root}")
    monkeypatch.setattr(s, "WAIT_S", 1.0)
    monkeypatch.setattr(s.time, "sleep", lambda _: None)
    bare = root / "MathAgents" / "alice.git"
    bare.parent.mkdir(parents=True)
    run_git(tmp_path, "init", "-q", "--bare", str(bare))
    repo = tmp_path / "alice"
    repo.mkdir()
    run_git(repo, "init", "-q")
    (repo / "README.md").write_text("the whole repository\n")
    (repo / "paper").mkdir()
    (repo / "paper" / "main.pdf").write_bytes(b"%PDF-1.7 committed\n")
    (repo / ".gitignore").write_text("*.aux\n")
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-q", "-m", "work")
    run_git(repo, "remote", "add", "origin", ORIGIN)
    config = tmp_path / "config.toml"
    config.write_text(CONFIG)
    monkeypatch.chdir(repo)
    server = Server()

    def zab_share(*argv):
        return s.main([*argv, "--config", str(config)], http=server)

    return repo, bare, server, zab_share


def shares(bare: Path) -> dict[str, str]:
    out = run_git(bare, "for-each-ref", "--format=%(refname) %(objectname)", "refs/zab/shares/")
    return dict(line.split() for line in out.splitlines())


def files(repo: Path, sha: str) -> set[str]:
    return set(run_git(repo, "ls-tree", "-r", "--name-only", sha).splitlines())


def test_one_file_its_link_and_nothing_else_of_the_repository(vm, capsys):
    repo, bare, server, zab_share = vm
    (repo / "paper" / "main.pdf").write_bytes(b"%PDF-1.7 not committed yet\n")
    before = (run_git(repo, "rev-parse", "HEAD"), run_git(repo, "status", "--porcelain"))
    assert zab_share("paper/main.pdf") == 0
    out = capsys.readouterr().out.splitlines()
    [(ref, sha)] = shares(bare).items()
    name = ref.removeprefix("refs/zab/shares/")
    assert re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{8}", name)
    assert out[0] == f"{BASE}/alice/{sha}/paper/main.pdf"
    assert "It opens only paper/main.pdf" in out[1]
    assert f"`zab share --revoke {name}`" in out[-1]
    assert files(bare, sha) == {"paper/main.pdf"}
    assert run_git(bare, "show", f"{sha}:paper/main.pdf") == "%PDF-1.7 not committed yet"
    assert run_git(bare, "rev-list", "--parents", "-n", "1", sha) == sha  # no parent
    message = run_git(bare, "log", "-1", "--format=%B", sha)
    assert re.search(r"^Nonce: [0-9a-f]{64}$", message, re.M) and "Path: paper/main.pdf" in message
    assert run_git(repo, "rev-parse", ref) == sha  # the local ref, for --list
    assert (run_git(repo, "rev-parse", "HEAD"), run_git(repo, "status", "--porcelain")) == before
    assert run_git(bare, "for-each-ref", "refs/heads") == ""  # no branch pushed
    assert server.calls == [("HEAD", out[0])]  # opened once, so the server copies it


def test_the_nonce_makes_the_same_files_another_link(vm, capsys):
    _repo, bare, _, zab_share = vm
    assert zab_share("README.md") == 0 and zab_share("README.md") == 0
    first, second = shares(bare).values()
    assert first != second and files(bare, first) == files(bare, second) == {"README.md"}


def test_a_folder_holds_what_git_sees_less_what_a_snapshot_leaves_out(vm, capsys, monkeypatch):
    repo, bare, _, zab_share = vm
    monkeypatch.setattr(g, "SNAPSHOT_FILE_CAP", 1024)
    report = repo / "report"
    report.mkdir()
    (report / "index.html").write_text("<img src=fig.png>\n")
    (report / "fig.png").write_bytes(b"png")
    (report / "notes.aux").write_text("ignored\n")
    (report / ".env").write_text("TOKEN=decoy\n")
    (report / "huge.bin").write_bytes(b"x" * 2048)
    os.symlink("index.html", report / "alias.html")
    (report / "source.txt").write_text("decoy\n")
    os.link(report / "source.txt", report / "linked.txt")
    (report / "nested").mkdir()
    run_git(report / "nested", "init", "-q")
    assert zab_share("report") == 0
    out = capsys.readouterr().out
    [sha] = shares(bare).values()
    assert out.splitlines()[0] == f"{BASE}/alice/{sha}/report/"
    assert files(bare, sha) == {"report/index.html", "report/fig.png"}
    for path, why in (
        ("report/.env", "the denylist"),
        ("report/huge.bin", "over 0 MB"),
        ("report/alias.html", "a symbolic link"),
        ("report/linked.txt", "more than one hard link"),
        ("report/nested/", "a git repository of its own"),
    ):
        assert f"{path} ({why})" in out, path
    assert "notes.aux" not in out  # ignored, as in a snapshot: not listed either


def test_several_paths_link_the_share_root(vm, capsys):
    repo, bare, _, zab_share = vm
    (repo / "data.csv").write_text("a,b\n")
    assert zab_share("README.md", "data.csv", "paper/") == 0
    [sha] = shares(bare).values()
    assert capsys.readouterr().out.splitlines()[0] == f"{BASE}/alice/{sha}/"
    assert files(bare, sha) == {"README.md", "data.csv", "paper/main.pdf"}


def test_a_path_given_from_a_subfolder_and_an_ignored_file_named(vm, capsys, monkeypatch):
    repo, bare, _, zab_share = vm
    (repo / "paper" / "main.aux").write_text("named, so shared\n")
    monkeypatch.chdir(repo / "paper")
    assert zab_share("main.aux") == 0
    [sha] = shares(bare).values()
    assert files(bare, sha) == {"paper/main.aux"}


@pytest.mark.parametrize(
    "setup,path,why",
    [
        (None, "../outside.txt", "is outside the repository"),
        (None, ".", "is the whole repository"),
        (None, "absent.pdf", "doesn't exist"),
        (None, ".git/config", "is on the denylist"),
        ("env", ".env", "is on the denylist"),
        ("key", "keys/id_ed25519", "is on the denylist"),
        ("link", "alias.pdf", "is a symbolic link"),
        ("linkdir", "via/main.pdf", "is a symbolic link, or inside one"),
        # Codex round 2 on #744: `..` after a link means beside its target, not beside it
        ("dotdot", "link/../README.md", "is a symbolic link, or inside one"),
        ("hard", "copy.txt", "more than one hard link"),
        ("big", "big.bin", "over 0 MB"),
        ("submodule", "sub", "is a git repository of its own"),
        ("ignored", "build", "has nothing that can be shared"),
        (None, "two\nlines", "is not a path"),
    ],
)
def test_a_path_that_cant_be_shared_is_refused_and_nothing_is_pushed(
    vm, capsys, monkeypatch, setup, path, why
):
    repo, bare, server, zab_share = vm
    monkeypatch.setattr(g, "SNAPSHOT_FILE_CAP", 1024)
    (repo.parent / "outside.txt").write_text("not the repository's\n")
    if setup == "env":
        (repo / ".env").write_text("TOKEN=decoy\n")
    elif setup == "key":
        (repo / "keys").mkdir()
        (repo / "keys" / "id_ed25519").write_text("decoy\n")
    elif setup == "link":
        os.symlink("paper/main.pdf", repo / "alias.pdf")
    elif setup == "linkdir":
        os.symlink("paper", repo / "via")
    elif setup == "dotdot":  # link -> public/subdir: link/../README.md is public/README.md
        (repo / "public" / "subdir").mkdir(parents=True)
        (repo / "public" / "README.md").write_text("public\n")
        os.symlink("public/subdir", repo / "link")
    elif setup == "hard":
        os.link(repo / "README.md", repo / "copy.txt")
    elif setup == "big":
        (repo / "big.bin").write_bytes(b"x" * 2048)
    elif setup == "submodule":
        (repo / "sub").mkdir()
        run_git(repo / "sub", "init", "-q")
    elif setup == "ignored":
        (repo / "build").mkdir()
        (repo / "build" / "out.aux").write_text("ignored\n")
    assert zab_share("README.md", path) == 2
    err = capsys.readouterr().err
    assert why in err and "nothing was shared" in err
    assert shares(bare) == {} and not server.calls
    assert run_git(repo, "for-each-ref", "refs/zab/shares/") == ""


def test_too_much_in_all_is_refused(vm, capsys, monkeypatch):
    _repo, bare, _, zab_share = vm
    monkeypatch.setattr(g, "SNAPSHOT_TOTAL_CAP", 30)
    assert zab_share("README.md", "paper/main.pdf") == 2
    assert "a share can hold" in capsys.readouterr().err and shares(bare) == {}


def _no_answer(method, url):
    raise httpx.ReadTimeout("timed out")


@pytest.mark.parametrize(
    ("answer", "said"), [(lambda m, u: 404, "HTTP 404"), (_no_answer, "no answer")]
)
def test_a_share_the_server_doesnt_serve_is_withdrawn_and_no_link_printed(vm, capsys, answer, said):
    """A 404, or no answer in the run's time (#1360 item 9: live, a store's lock held past it
    gave `(no answer)` after 50.9 s where a 503 was expected; either says the server didn't
    serve it)."""
    repo, bare, server, zab_share = vm
    server.answer = answer
    assert zab_share("README.md") == 1
    captured = capsys.readouterr()
    assert BASE not in captured.out and f"didn't serve the new share ({said})" in captured.err
    assert shares(bare) == {} and run_git(repo, "for-each-ref", "refs/zab/shares/") == ""
    assert {m for m, _ in server.calls} == {"HEAD"} and len(server.calls) >= 1


def test_a_failed_push_leaves_no_local_share(vm, capsys):
    repo, _bare, server, zab_share = vm
    run_git(repo, "remote", "set-url", "origin", "git@github.com-alice:MathAgents/absent.git")
    assert zab_share("README.md") == 1
    assert "the push to GitHub failed" in capsys.readouterr().err
    assert run_git(repo, "for-each-ref", "refs/zab/shares/") == "" and not server.calls


def test_list_and_revoke_by_name_and_by_link(vm, capsys):
    repo, bare, server, zab_share = vm
    assert zab_share("README.md") == 0 and zab_share("paper") == 0
    links = [line for line in capsys.readouterr().out.splitlines() if line.startswith(BASE)]
    assert zab_share("--list") == 0
    listed = capsys.readouterr().out.splitlines()
    assert len(listed) == 2
    by_name = {line.split(" · ")[0]: line for line in listed}
    names = sorted(by_name)
    assert {line.rsplit(" · ", 1)[1] for line in listed} == set(links)  # the links made
    assert " · README.md · " in by_name[names[0]] or " · README.md · " in by_name[names[1]]
    server.calls.clear()
    gone = set()
    server.answer = lambda method, url: 404 if any(sha in url for sha in gone) else 200
    first = shares(bare)[f"refs/zab/shares/{names[0]}"]
    gone.add(first)
    assert zab_share("--revoke", names[0]) == 0
    assert "the link no longer opens" in capsys.readouterr().out
    assert [m for m, _ in server.calls] == ["POST", "HEAD"]
    assert server.calls[0][1] == f"{BASE}/_zab/recheck/alice/{first}"
    second = shares(bare)[f"refs/zab/shares/{names[1]}"]
    assert zab_share("--revoke", f"{BASE}/alice/{second}/paper/") == 0
    capsys.readouterr()
    assert shares(bare) == {} and run_git(repo, "for-each-ref", "refs/zab/shares/") == ""
    assert zab_share("--list") == 0 and "no share links" in capsys.readouterr().out


def test_list_and_revoke_read_the_push_destination(vm, capsys, tmp_path):
    """Codex round 1 on #744: with `origin.url` another repository's (an upstream) and
    `origin.pushurl` the participant's, the shares are pushed to the latter, and `--list` and
    `--revoke` read it, not the fetch URL."""
    repo, bare, _server, zab_share = vm
    upstream = tmp_path / "github" / "upstream" / "alice.git"
    upstream.parent.mkdir(parents=True)
    run_git(tmp_path, "init", "-q", "--bare", str(upstream))
    run_git(repo, "remote", "set-url", "origin", "git@github.com-up:upstream/alice.git")
    run_git(repo, "remote", "set-url", "--push", "origin", ORIGIN)
    assert zab_share("README.md") == 0
    [(_ref, sha)] = shares(bare).items()
    assert shares(upstream) == {}
    capsys.readouterr()
    assert zab_share("--list") == 0
    assert sha in capsys.readouterr().out
    assert zab_share("--revoke", f"{BASE}/alice/{sha}/README.md") == 0
    assert shares(bare) == {}


def test_a_link_or_a_name_that_nothing_matches_revokes_nothing(vm, capsys):
    """#1596, D2's *Nothing to revoke*: a link whose commit is at no share and no turn ref (an
    answer of another repository, whose commit is its own; a link of this one on another host, or
    without one), a bare commit, which isn't a link, a live link's, and a name no share has.
    Nothing is deleted, here or on GitHub, and the file server isn't asked: only a link of this
    repository on it is (`test_a_revocation_that_finds_nothing_asks_the_file_server_again`)."""
    repo, bare, server, zab_share = vm
    assert zab_share("README.md") == 0
    capsys.readouterr()
    turn = snap(repo, 1, "README.md")
    head, before, calls = run_git(repo, "rev-parse", "HEAD"), refs(bare), len(server.calls)
    for what in (
        f"{BASE}/other/{'e' * 40}/README.md", f"https://elsewhere.example/alice/{head}/", turn.sha,
        f"/alice/{head}/", f"{BASE}/x/alice/{head}/", f"{BASE}/alice/live/{'f' * 32}/",
        f"{BASE}/alice/x/{head}/",
        "nothing-here",
    ):  # fmt: skip
        assert zab_share("--revoke", what) == 2, what
        assert capsys.readouterr().err == f"zab share: {s.NOTHING}\n"
    assert refs(bare) == before and refs(repo) == before and len(server.calls) == calls


@pytest.mark.parametrize("answer", [404, 503, None])
def test_a_revocation_that_finds_nothing_asks_the_file_server_again(vm, capsys, answer):
    """#1606: the first run deleted the refs and the fetch it asked for failed, so the links
    still open. The same command again found nothing and asked nothing. It asks as the first run
    did, once, for this repository, and says whether the file server took it; when it did, to run
    the command again if the link still opens, since it fetches nothing for a minute after a
    failed fetch. It deletes nothing: a share stays."""
    repo, bare, server, zab_share = vm
    assert zab_share("README.md") == 0
    made = snap(repo, 1, "README.md")
    link = f"{BASE}/ALICE/{made.sha}/README.md"  # the server takes a name in any case
    assert zab_share("--revoke", link) == 0
    capsys.readouterr()
    left = refs(bare)
    server.answer = (lambda method, url: answer) if answer else _no_answer
    asked = (
        "has asked it again for one; if that link still opens in a few minutes, run the same "
        "command again"
    )
    if answer != 404:
        why = "it didn't take the request (HTTP 503)" if answer else "it didn't answer"
        asked = f"asked it again for one, but {why}, so run the same command again in a few minutes"
    none = "this repository has no answer's links to revoke"
    for argv, found in ((["--revoke", link], s.NOTHING), (["--revoke-answers"], none)):
        server.calls.clear()
        assert zab_share(*argv) == 2
        captured = capsys.readouterr()
        assert not captured.out and captured.err == (
            f"zab share: {found}; the file server stops serving an answer's link revoked before "
            f"at its next fetch of this repository that succeeds: zab share {asked}\n"
        )
        [(method, url)] = server.calls
        assert method == "GET" and re.fullmatch(rf"{BASE}/alice/[0-9a-f]{{40}}/", url)
        assert made.sha not in url
        assert len(left) == 1 and refs(bare) == left


def test_a_server_that_still_serves_after_the_revoke_says_so(vm, capsys):
    _repo, bare, server, zab_share = vm
    assert zab_share("README.md") == 0
    capsys.readouterr()
    [name] = [r.removeprefix("refs/zab/shares/") for r in shares(bare)]
    assert zab_share("--revoke", name) == 0
    said = capsys.readouterr().out
    assert "still served it just now: it stops at the server's next check that reaches" in said
    assert "don't delete the repository before the link answers Not found" in said
    # said whole (#1386 item 5): the server's next check may not come, so who can be sure
    assert "; to be sure it is gone, or to have it removed at once, ask the organizers. A" in said
    assert "65 minutes" not in said  # no deadline (Codex)
    assert shares(bare) == {}
    # a recheck that GitHub couldn't answer (503 to the end): said so (the reviewer on #744)
    assert zab_share("README.md") == 0
    capsys.readouterr()
    [name] = [r.removeprefix("refs/zab/shares/") for r in shares(bare)]
    server.answer = lambda method, url: 503 if method == "POST" else 200
    assert zab_share("--revoke", name) == 0
    assert "couldn't check it with GitHub just now" in capsys.readouterr().out
    # nor one whose link answers 404 meanwhile, the server's own copy not to be read, say (the
    # review of #1686, N8): it said that the link no longer opens
    assert zab_share("README.md") == 0
    capsys.readouterr()
    [name] = [r.removeprefix("refs/zab/shares/") for r in shares(bare)]
    server.answer = lambda method, url: 503 if method == "POST" else 404
    assert zab_share("--revoke", name) == 0
    assert (
        "the file server couldn't check it just now: the link doesn't open now, but may again "
        "until the server's next check that reaches GitHub, so don't delete the repository yet; to"
    ) in capsys.readouterr().out


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (503, "HTTP 503, as while it is still fetching this repository from GitHub"),
        (502, "HTTP 502"),
        (None, "no answer in time"),
    ],
)
def test_a_server_that_cant_say_isnt_said_to_serve_after_the_revoke(vm, capsys, answer, why):
    """#2022: the link of a share the server never held answers 503 during a long fetch, and the
    run said that the file server still served it, as for any answer but 404 and 410."""
    _repo, bare, server, zab_share = vm
    assert zab_share("README.md") == 0
    [ref] = shares(bare)
    capsys.readouterr()
    server.answer = lambda method, url: (
        404 if method == "POST" else answer or _no_answer(method, url)
    )
    assert zab_share("--revoke", ref.removeprefix("refs/zab/shares/")) == 0
    said = capsys.readouterr().out
    assert (
        f"can't tell yet whether the link still opens ({why}). Open the link again in a few "
        "minutes: if it still opens, it stops at the server's next check that reaches GitHub"
    ) in said
    assert "to have it removed at once, ask the organizers" in said and "served it" not in said


def test_a_path_inside_a_symbolic_link_is_left_out_whatever_git_lists(vm, tmp_path):
    """The reviewer on #744: every component of a folder's file is checked itself."""
    repo, *_ = vm
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "x.txt").write_text("not the repository's\n")
    (repo / "report").mkdir()
    os.symlink(tmp_path / "elsewhere", repo / "report" / "sub")
    assert s.candidate(str(repo), "report/sub/x.txt") == ("inside a symbolic link", 0)
    assert s.candidate(str(repo), "README.md")[0] is None


def test_a_name_the_file_server_never_serves_is_refused_or_left_out(vm, capsys):
    """The reviewer on #744: the server's `allowed` refuses a control character or a backslash
    in a component; named, such a file is refused; in a folder, left out and listed. Both
    branches: a real tab, and one backslash."""
    repo, bare, _, zab_share = vm
    backslash, tab = "a\\b.txt", "tab\there.md"
    assert len(backslash) == 7 and "\t" in tab and "\\" not in tab  # one backslash; a tab
    (repo / backslash).write_text("odd\n")
    assert zab_share(backslash) == 2
    assert "a name the file server never serves" in capsys.readouterr().err
    (repo / tab).write_text("odd\n")
    assert zab_share(tab) == 2
    assert "a name the file server never serves" in capsys.readouterr().err
    (repo / "notes").mkdir()
    (repo / "notes" / "ok.md").write_text("fine\n")
    (repo / "notes" / tab).write_text("odd\n")
    (repo / "notes" / backslash).write_text("odd\n")
    assert zab_share("notes") == 0
    out = capsys.readouterr().out
    [sha] = shares(bare).values()
    assert files(bare, sha) == {"notes/ok.md"}
    assert out.count("a name the file server never serves") == 2


@pytest.mark.parametrize("withdrawn", [True, False])
@pytest.mark.parametrize(
    "cut", [TimeoutError(), s.ShareError("the push to GitHub failed: fatal: the remote hung up")]
)
def test_a_push_that_fails_after_landing_is_withdrawn_and_leaves_no_local_share(
    vm, capsys, monkeypatch, withdrawn, cut
):
    """The reviewer and Codex on #744: a push that timed out, or that git reports failed, may
    have landed: the local ref goes, GitHub is asked, and a share there is deleted again, or the
    message says to check and revoke it."""
    repo, bare, server, zab_share = vm
    real, calls = s.push, []

    async def push(ws, top, refspec):
        calls.append(refspec)
        if len(calls) == 1:
            await real(ws, top, refspec)  # it landed, and then the connection was cut
            raise cut
        if not withdrawn:
            raise s.ShareError("the push to GitHub failed: ERROR: unreachable")
        await real(ws, top, refspec)

    monkeypatch.setattr(s, "push", push)
    assert zab_share("README.md") == 1
    err = capsys.readouterr().err
    assert ("didn't finish (TimeoutError)" if isinstance(cut, TimeoutError) else "hung up") in err
    assert run_git(repo, "for-each-ref", "refs/zab/shares/") == "" and not server.calls
    if withdrawn:
        assert "it had reached GitHub, and was withdrawn again" in err and shares(bare) == {}
    else:
        assert "couldn't be withdrawn" in err and "zab share --revoke" in err
        assert len(shares(bare)) == 1


def test_a_push_that_never_landed_says_so_alone(vm, capsys, monkeypatch):
    """GitHub has no such share: nothing to withdraw, and the message is the push's own."""
    repo, bare, _server, zab_share = vm

    async def push(ws, top, refspec):
        raise s.ShareError("the push to GitHub failed: ERROR: Permission denied")

    monkeypatch.setattr(s, "push", push)
    assert zab_share("README.md") == 1
    err = capsys.readouterr().err
    assert err.strip() == "zab share: the push to GitHub failed: ERROR: Permission denied"
    assert shares(bare) == {} and run_git(repo, "for-each-ref", "refs/zab/shares/") == ""


def test_an_origin_of_another_owner_or_no_file_server_shares_nothing(vm, capsys, tmp_path):
    repo, bare, server, zab_share = vm
    run_git(repo, "remote", "set-url", "origin", "git@github.com-x:someone/alice.git")
    assert zab_share("README.md") == 2
    assert "isn't a GitHub repository of MathAgents" in capsys.readouterr().err
    config = tmp_path / "off.toml"
    config.write_text(CONFIG.replace(f'refserve_url = "{BASE}/"', 'refserve_url = ""'))
    assert s.main(["README.md", "--config", str(config)], http=server) == 2
    assert "share links are off" in capsys.readouterr().err
    assert shares(bare) == {} and not server.calls


def test_the_command_line(vm, capsys):
    *_, zab_share = vm
    with pytest.raises(SystemExit) as done:
        cli.main(["share", "--help"])
    flat = " ".join(capsys.readouterr().out.split())
    assert done.value.code == 0 and "Never share an answer's own link" not in flat
    for words in (  # #1596, D2's `--help`
        "An answer's link opens every file of that answer, for 30 days: for a link to give "
        "others, share the files.",
        "or an answer's link, with every link of that answer",
        "--revoke-answers the links of every answer of this repository so far",
    ):
        assert words in flat, words
    for argv in (
        (), ("--list", "README.md"), ("--revoke", "bad/../name"),
        ("--revoke-answers", "README.md"), ("--revoke-answers", "--list"),
        ("--revoke-answers", "--revoke", "x"), ("--live", "dash", "--revoke-answers"),
    ):  # fmt: skip
        with pytest.raises(SystemExit) as done:
            zab_share(*argv)
        assert done.value.code == 2


def ending(bare: Path, days: int, answer: str | None = None):
    """A file server's HEAD (`expiry`) that ends shares (#1595): its `Expires` the share's end,
    its commit's date and `days`, or `answer` in its place (an older server's "")."""
    asked = []

    def expiry(url, timeout):
        asked.append(url)
        made = int(run_git(bare, "log", "-1", "--format=%ct", url.split("/")[4]))
        return 200, formatdate(made + days * s.DAY, usegmt=True) if answer is None else answer

    return expiry, asked


def test_days_puts_its_line_in_the_share_and_gives_the_link_once_the_server_says_its_end(
    vm, capsys
):
    """#1595: `--days N` writes `Days: N` beside the nonce, and opens the share by `expiry`,
    whose answer must carry that end; the output says it. `--list` says the days it was made
    for, and no end, which is the server's to keep (#1600)."""
    repo, bare, server, _ = vm
    expiry, asked = ending(bare, 7)
    config = ["--config", str(repo.parent / "config.toml")]
    assert s.main(["--days", "7", "README.md", *config], http=server, expiry=expiry) == 0
    out = capsys.readouterr().out.splitlines()
    [(ref, sha)] = shares(bare).items()
    assert "\nDays: 7\nPath: README.md\nNonce: " in run_git(bare, "log", "-1", "--format=%B", sha)
    end = s.utc(int(run_git(bare, "log", "-1", "--format=%ct", sha)) + 7 * s.DAY)
    assert out[0] == f"{BASE}/alice/{sha}/README.md" and asked == [out[0]] and not server.calls
    assert out[-1].startswith(f"It keeps working for 7 days, until {end}, after this VM ends")
    assert f"`zab share --revoke {ref.removeprefix('refs/zab/shares/')}`" in out[-1]
    assert s.main(["--list", *config], http=server) == 0
    date = run_git(bare, "log", "-1", "--format=%cI", sha)
    name = ref.removeprefix("refs/zab/shares/")
    assert capsys.readouterr().out == f"{name} · {date}, made for 7 days · README.md · {out[0]}\n"


def test_list_says_a_shares_days_and_one_without_them_as_before(vm, capsys):
    """#1600 item 8: `--list`'s lines, exactly: a share made for one day says so, in the
    singular, as the run's own output does; a share without a limit lists its date alone."""
    repo, bare, server, zab_share = vm
    expiry, _ = ending(bare, 1)
    config = ["--config", str(repo.parent / "config.toml")]
    assert s.main(["--days", "1", "README.md", *config], http=server, expiry=expiry) == 0
    [timed] = shares(bare).items()
    assert zab_share("paper") == 0
    [plain] = set(shares(bare).items()) - {timed}
    capsys.readouterr()
    assert zab_share("--list") == 0
    lines = []
    for (ref, sha), days, path in ((timed, ", made for 1 day", "README.md"), (plain, "", "paper/")):
        date = run_git(bare, "log", "-1", "--format=%cI", sha)
        name = ref.removeprefix("refs/zab/shares/")
        lines.append(f"{name} · {date}{days} · {path} · {BASE}/alice/{sha}/{path}")
    assert capsys.readouterr().out.splitlines() == sorted(lines)  # by name, as listed


def test_list_of_a_share_an_older_server_left_unconfirmed_says_only_its_days(
    vm, capsys, monkeypatch
):
    """#1600 item 8: a server before #1595 answers the opening 200 without `Expires`, and the
    withdrawal's push fails too, so the share stays on GitHub, its commit here. `--list` listed
    it with an end computed here, which that server doesn't keep: it says what was asked for,
    the days, and no end, which is true whatever the server does."""
    repo, bare, server, _ = vm
    expiry, _ = ending(bare, 3, "")  # an older server's 200, without `Expires`
    real = s.push

    async def push(ws, top, *refspecs, **kw):
        if refspecs[0].startswith(":"):  # the withdrawal's
            raise s.ShareError("the push to GitHub failed: ERROR: unreachable")
        await real(ws, top, *refspecs, **kw)

    monkeypatch.setattr(s, "push", push)
    config = ["--config", str(repo.parent / "config.toml")]
    assert s.main(["--days", "3", "README.md", *config], http=server, expiry=expiry) == 1
    err = capsys.readouterr().err
    assert "didn't confirm that the share ends by itself" in err and "couldn't be withdrawn" in err
    [(ref, sha)] = shares(bare).items()
    name = ref.removeprefix("refs/zab/shares/")
    assert f"revoke it with `zab share --revoke {name}`" in err
    assert s.main(["--list", *config], http=server) == 0
    date = run_git(repo, "log", "-1", "--format=%cI", sha)
    link = f"{BASE}/alice/{sha}/README.md"
    assert capsys.readouterr().out == f"{name} · {date}, made for 3 days · README.md · {link}\n"


@pytest.mark.parametrize(
    "answer",
    ["", "Thu, 01 Jan 2099 00:00:00 GMT", "not a date",
     "Thu, 01 Jan 999999999999999999 00:00:00 GMT"],  # OverflowError (Codex round 2 on #1598)
)  # fmt: skip
def test_days_withdraws_a_share_the_server_doesnt_say_it_ends(vm, capsys, answer):
    """#1595: a server before it sends no `Expires`, and would serve the share until it is
    revoked: the share is withdrawn, and no link given; so is it for any other end."""
    repo, bare, server, _ = vm
    expiry, asked = ending(bare, 7, answer)
    config = ["--config", str(repo.parent / "config.toml")]
    assert s.main(["--days", "7", "README.md", *config], http=server, expiry=expiry) == 1
    captured = capsys.readouterr()
    assert BASE not in captured.out and asked
    assert "didn't confirm that the share ends by itself" in captured.err
    assert "share without `--days`" in captured.err
    # an answer with some other `Expires` is no server that needs an upgrade (#1600 item 1)
    assert ("Until the file server is upgraded" in captured.err) == (not answer)
    assert ("carried another end than the share's" in captured.err) == bool(answer)
    assert shares(bare) == {} and run_git(repo, "for-each-ref", "refs/zab/shares/") == ""


def test_days_reads_the_end_of_the_answer_that_opened_the_share(vm, capsys, monkeypatch):
    """#1600 item 4: the server answers 503 until it has fetched the share, without `Expires`;
    the 200's own answer is the one read."""
    repo, bare, server, _ = vm
    monkeypatch.setattr(s, "WAIT_S", 10.0)  # `sleep` does nothing here
    expiry, asked = ending(bare, 7)

    def later(url, timeout):
        status, expires = expiry(url, timeout)
        return (status, expires) if len(asked) > 1 else (503, "")

    config = ["--config", str(repo.parent / "config.toml")]
    assert s.main(["--days", "7", "README.md", *config], http=server, expiry=later) == 0
    assert len(asked) == 2 and "It keeps working for 7 days" in capsys.readouterr().out


@pytest.mark.parametrize("error", [TimeoutError, OSError])
def test_days_withdraws_a_share_whose_end_cant_be_read_here(vm, capsys, monkeypatch, error):
    """#1600 item 1: a failure to read the share's own end is this VM's, and was said to be the
    file server's, "until the file server is upgraded". The end is read before the push, so
    nothing is shared, and the server isn't asked. Its words never hold the share's commit,
    which the workspace's timeout names in its command (the fresh review of #1598)."""
    repo, bare, server, _ = vm
    expiry, asked = ending(bare, 7)
    read = []

    head, branch = run_git(repo, "rev-parse", "HEAD"), run_git(repo, "symbolic-ref", "HEAD")

    async def fails(ws, top, sha, days):
        read.append(sha)
        [ref] = shares(repo)  # made symbolic meanwhile: the branch stays (Codex round 2, #1641)
        run_git(repo, "symbolic-ref", ref, branch)
        raise error(f"command timed out after 10.0s: ['git', 'log', '-1', '--format=%ct', '{sha}']")

    monkeypatch.setattr(s, "ends_at", fails)
    config = ["--config", str(repo.parent / "config.toml")]
    assert s.main(["--days", "7", "README.md", *config], http=server, expiry=expiry) == 1
    captured = capsys.readouterr()
    assert captured.err == (
        f"zab share: the share's end couldn't be read on this VM ({error.__name__}): nothing was "
        "shared: try again\n"
    )
    assert read and not captured.out and not asked
    assert shares(bare) == {} and run_git(repo, "rev-parse", branch) == head


def test_a_name_that_holds_a_unicode_line_break_lists_no_limit(vm, capsys):
    """Codex round 1 on #1598: `splitlines` ends a line at `\\u2028` too, so `--list` read the
    name `a\\u2028Days: 1` as a limit. Lines end at `\\n` alone, as the server reads them."""
    repo, *_, zab_share = vm
    name = "a" + chr(0x2028) + "Days: 1"  # U+2028 LINE SEPARATOR, which `resolve` allows
    (repo / name).write_text("one\n")
    assert zab_share(name) == 0, capsys.readouterr().err
    assert "It keeps working until it is revoked" in capsys.readouterr().out
    assert zab_share("--list") == 0
    assert "made for" not in (out := capsys.readouterr().out) and "limit" not in out


@pytest.mark.parametrize("lines", ["Days:17\n", "Days: 3651\n", "Days: 2\nDays: 2\n"])
def test_list_says_a_days_line_that_doesnt_read(vm, capsys, lines):
    """Codex round 2 on #1598: `--list` read `Days:17` as 7 days, and `Days: 3651` as a
    limit, which `zab share --days` never writes. It says the limit doesn't read, and not
    that the share ended, which is the server's to say (#1600)."""
    repo, bare, _server, zab_share = vm
    tree = run_git(repo, "write-tree")
    message = f"zab share odd\n\n{lines}Path: README.md\nNonce: {'ab' * 32}"
    sha = run_git(repo, "commit-tree", tree, "-m", message)
    run_git(repo, "push", "-q", str(bare), f"{sha}:refs/zab/shares/odd")
    assert zab_share("--list") == 0
    date = run_git(repo, "log", "-1", "--format=%cI", sha)
    assert capsys.readouterr().out == (
        f"odd · {date}, its time limit doesn't read · README.md · {BASE}/alice/{sha}/README.md\n"
    )


@pytest.mark.parametrize("when", [f"{10**18} +0200", "x +0000", "0 +0000"])
def test_list_lists_a_share_whatever_its_commits_date(vm, capsys, when):
    """Codex round 4 on #1598: a commit's date is whatever its pusher wrote, and one far on,
    which `time.gmtime` refuses, stopped `--list` for every share. `--list` reads no date as a
    number since #1600: one far on, for which git prints the first second of 1970, or one git
    can't read (`x`), for which it prints `%cI` itself, lists as no usable date (item 11), with
    the days."""
    repo, bare, _server, zab_share = vm
    raw = repo.parent / "far-commit"
    raw.write_text(
        f"tree {run_git(repo, 'write-tree')}\nauthor zab <zab@localhost> {when}\n"
        f"committer zab <zab@localhost> {when}\n\nzab share far\n\nDays: 1\nPath: README.md\n"
        f"Nonce: {'ab' * 32}\n"
    )
    sha = run_git(repo, "hash-object", "-t", "commit", "-w", "--literally", str(raw))
    run_git(repo, "push", "-q", str(bare), f"{sha}:refs/zab/shares/far")
    assert zab_share("--list") == 0
    assert capsys.readouterr().out == (
        f"far · (no usable date), made for 1 day · README.md · {BASE}/alice/{sha}/README.md\n"
    )


def test_list_says_a_limit_of_a_share_made_elsewhere_isnt_known_here(vm, capsys):
    """The decision on #1598's `--list`: a share whose commit isn't in this checkout (made on
    another VM, or before a spare's hand-over) is listed without fetching it, its line saying
    that whether it has a limit isn't known here."""
    repo, bare, _server, zab_share = vm
    other = repo.parent / "elsewhere"
    other.mkdir()
    run_git(other, "init", "-q")
    (other / "a.md").write_text("made on another VM\n")
    run_git(other, "add", "a.md")
    message = f"zab share elsewhere\n\nDays: 3\nPath: a.md\nNonce: {'cd' * 32}"
    sha = run_git(other, "commit-tree", run_git(other, "write-tree"), "-m", message)
    run_git(other, "push", "-q", str(bare), f"{sha}:refs/zab/shares/elsewhere")
    assert zab_share("--list") == 0
    assert (
        "elsewhere · (made elsewhere: whether it has a time limit, and when that ends, isn't "
        f"known on this VM; the organizers can tell) · ? · {BASE}/alice/{sha}/\n"
    ) in capsys.readouterr().out


def test_days_takes_1_to_3650_with_paths_alone_never_live(vm, capsys):
    *_, zab_share = vm
    for argv in (("--days", "0", "README.md"), ("--days", "3651", "README.md"),
                 ("--days", "x", "README.md"), ("--days", "3", "--live", "dash", "README.md"),
                 ("--days", "3", "--list"), ("--days", "3", "--revoke", "x")):  # fmt: skip
        with pytest.raises(SystemExit) as done:
            zab_share(*argv)
        assert done.value.code == 2, argv
    assert "never with --live" in capsys.readouterr().err


# --------------------------------------------------------------- an answer's link (#1596, PR 2)

SESSION = "d41a70c0-ee01-40fe-8692-a0491855d7ac"


def snap(repo: Path, turn: int, *paths: str, at: int | None = None):
    """A turn's snapshot of `paths`, published as the bridge publishes one, under
    `<SESSION>/<turn>`, dated `at` when given."""
    kept = dict(g._SNAPSHOT_IDENTITY)
    if at is not None:  # the bridge's commit takes the VM's clock: here, a fixed one
        g._SNAPSHOT_IDENTITY.update(GIT_COMMITTER_DATE=f"{at} +0000", GIT_AUTHOR_DATE=f"{at} +0000")
    try:
        linked = [os.path.join(real(repo), path) for path in paths]
        ws = LocalWorkspace(str(repo))
        made = asyncio.run(
            g.publish_snapshot(ws, f"{SESSION}/{turn}", github_owner="MathAgents", linked=linked)
        )
    finally:
        g._SNAPSHOT_IDENTITY.update(kept)
    assert made is not None
    return made


def refs(repo: Path, prefix: str = "refs/zab/") -> dict[str, str]:
    out = run_git(repo, "for-each-ref", "--format=%(refname) %(objectname)", prefix)
    return dict(line.split() for line in out.splitlines())


def turns(repo: Path) -> dict[str, str]:
    return refs(repo, "refs/zab/turns/")


def gone(*shas: str):
    """The file server's answers once the commits `shas` are revoked: 404 for their URLs."""
    return lambda method, url: 404 if any(f"/{sha}/" in url for sha in shas) else 200


def pruned(*shas: str):
    """A file server that serves the commits `shas` until a request for a commit it doesn't
    know makes it fetch, which prunes them: 404 for them from then on."""
    fetched = []

    def answer(method, url):
        if method == "GET" and not any(f"/{sha}/" in url for sha in shas):
            fetched.append(url)
        return 404 if fetched and any(f"/{sha}/" in url for sha in shas) else 200

    return answer


def test_an_answers_link_revokes_every_ref_of_that_answer_here_and_on_github(vm, capsys):
    """#1596: every turn ref at the link's commit goes, on GitHub and here, and nothing else;
    the file server is asked once, for a commit no one has (its fetch prunes the refs deleted),
    and for nothing else: the line says what was deleted."""
    repo, bare, server, zab_share = vm
    (repo / "notes.md").write_text("notes\n")
    first = snap(repo, 1, "README.md", "notes.md", at=1766191572)
    second = snap(repo, 2, "README.md")
    for where in (bare, repo):  # the same commit at a second turn ref, as one pushed by hand
        run_git(where, "update-ref", f"refs/zab/turns/{SESSION}/9", first.sha)
    assert zab_share("README.md") == 0
    capsys.readouterr()
    shared, calls = refs(bare, "refs/zab/shares/"), len(server.calls)
    server.answer = gone(first.sha)
    assert zab_share("--revoke", f"{BASE}/alice/{first.sha}/notes.md") == 0
    assert capsys.readouterr().out == (
        "Revoked the links of the answer of 2025-12-20T00:46:12Z (README.md, notes.md): their "
        "refs are deleted on GitHub and here, and the file server stops serving them at its "
        "next fetch of this repository: zab share has asked it for one. A copy someone has "
        "already opened, or that a browser kept, can't be recalled.\n"
    )
    for where in (bare, repo):
        assert turns(where) == {f"refs/zab/turns/{SESSION}/2": second.sha}
    assert refs(bare, "refs/zab/shares/") == shared
    [(get, fetched)] = server.calls[calls:]  # one request, and no probe
    assert get == "GET" and re.fullmatch(rf"{BASE}/alice/[0-9a-f]{{40}}/", fetched)
    assert first.sha not in fetched


def test_an_answer_of_another_vm_and_one_of_many_files_are_named_as_d2_says(vm, capsys, tmp_path):
    """#1596, D2: an answer whose commit isn't in this checkout (another VM's) is `that answer`;
    one of more than 5 files names its first 5, then `and <k> more`. A link on another host
    revokes the same answer, by its commit; the file server asked is the configured one alone."""
    repo, bare, server, zab_share = vm
    other = tmp_path / "other"
    run_git(tmp_path, "init", "-q", str(other))
    (other / "page.html").write_text("<p>another VM's</p>\n")
    run_git(other, "add", ".")
    run_git(other, "commit", "-q", "-m", "elsewhere")
    run_git(other, "push", "-q", str(bare), f"HEAD:refs/zab/turns/{SESSION}/7")
    away = run_git(other, "rev-parse", "HEAD")
    for i in range(7):
        (repo / f"f{i}.txt").write_text(f"{i}\n")
    many = snap(repo, 3, *(f"f{i}.txt" for i in range(7)), at=1766191572)
    server.answer = gone(away, many.sha)
    assert zab_share("--revoke", f"https://elsewhere.example/x/{away}/page.html") == 0
    assert capsys.readouterr().out == (
        "Revoked the links of that answer: their refs are deleted on GitHub and here, and the "
        "file server stops serving them at its next fetch of this repository: zab share has "
        "asked it for one. A copy someone has already opened, or that a browser kept, can't be "
        "recalled.\n"
    )
    assert zab_share("--revoke", f"{BASE}/alice/{many.sha}/") == 0
    assert "(f0.txt, f1.txt, f2.txt, f3.txt, f4.txt, and 2 more): their" in capsys.readouterr().out
    assert turns(bare) == {} == turns(repo)
    assert all(url.startswith(f"{BASE}/alice/") for _, url in server.calls)


def refuse_pushes(bare: Path) -> None:
    """GitHub refusing to delete one ref alone, `<SESSION>/9`."""
    hook = bare / "hooks" / "update"
    hook.write_text(f'#!/bin/sh\n[ "$1" != refs/zab/turns/{SESSION}/9 ] || exit 1\n')
    hook.chmod(0o755)


def test_a_refused_push_revokes_no_answer_on_github(vm, capsys):
    """#1596, D2's *Refused*: one atomic push, of which GitHub refuses one ref, deletes nothing
    there, so the same command finds the answer again; the local refs go either way, as a
    share's do (`withdraw`); the file server isn't asked. `--revoke-answers` says it in its own
    subject."""
    repo, bare, server, zab_share = vm
    made = snap(repo, 1, "README.md", at=1766191572)
    snap(repo, 2, "README.md")
    run_git(bare, "update-ref", f"refs/zab/turns/{SESSION}/9", made.sha)  # the one refused
    before = turns(bare)
    refuse_pushes(bare)
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 1
    err = capsys.readouterr().err
    assert err.startswith(
        "zab share: the links of the answer of 2025-12-20T00:46:12Z (README.md) weren't revoked: "
        "the push to GitHub failed: "
    )
    assert zab_share("--revoke-answers") == 1
    assert capsys.readouterr().err.startswith(
        "zab share: the links of every answer of this repository so far weren't revoked: the push "
        "to GitHub failed: "
    )
    assert turns(bare) == before and turns(repo) == {} and not server.calls


def test_a_ref_that_cant_be_deleted_here_revokes_nothing(vm, capsys):
    """Codex round 1: a turn ref left here, a lock left on it say, would be pushed again by a
    completion retried later, and the link would open again. So it stops the revocation
    before GitHub is asked: the answer's link isn't revoked, and the same command finds it."""
    repo, bare, server, zab_share = vm
    made = snap(repo, 1, "README.md", at=1766191572)
    lock = repo / ".git" / "refs" / "zab" / "turns" / SESSION / "1.lock"
    lock.write_text("")
    before = turns(bare)
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 1
    err = capsys.readouterr().err
    assert err.startswith(
        "zab share: the links of the answer of 2025-12-20T00:46:12Z (README.md) weren't revoked: "
        f"its ref here couldn't be deleted: error: cannot lock ref 'refs/zab/turns/{SESSION}/1'"
    )
    assert turns(bare) == before == turns(repo) and not server.calls
    lock.unlink()
    server.answer = gone(made.sha)
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 0
    assert turns(bare) == {} == turns(repo)


def test_revoke_answers_revokes_every_answer_and_no_share(vm, capsys, tmp_path):
    """#1596: every turn ref of the repository, one another VM pushed too, deleted there and
    here; a share stays; the file server is asked once, for a commit no one has. With none
    left, it says so and deletes nothing."""
    repo, bare, server, zab_share = vm
    older = snap(repo, 1, "README.md", at=1766191572)
    newest = snap(repo, 2, "README.md", at=1766191672)
    run_git(bare, "update-ref", f"refs/zab/turns/{'f' * 8}/5", older.sha)  # not here: another VM's
    assert zab_share("README.md") == 0
    capsys.readouterr()
    shared, calls = refs(bare, "refs/zab/shares/"), len(server.calls)
    server.answer = pruned(older.sha, newest.sha)
    assert zab_share("--revoke-answers") == 0
    assert capsys.readouterr().out == (
        "Revoked the links of every answer of this repository so far (2 answers): their refs are "
        "deleted on GitHub and here, and the file server stops serving them at its next fetch of "
        "this repository: zab share has asked it for one. Share links and live links are "
        "unchanged: zab share --list shows them. A copy someone has already opened, or that a "
        "browser kept, can't be recalled.\n"
    )
    assert turns(bare) == {} == turns(repo) and refs(bare, "refs/zab/shares/") == shared
    [(get, fetched)] = server.calls[calls:]  # one request, and no probe
    assert get == "GET" and re.fullmatch(rf"{BASE}/alice/[0-9a-f]{{40}}/", fetched)
    assert older.sha not in fetched and newest.sha not in fetched
    assert zab_share("--revoke-answers") == 2
    assert "this repository has no answer's links to revoke; " in capsys.readouterr().err
    assert refs(bare, "refs/zab/shares/") == shared


def test_a_completion_retried_after_a_revocation_never_pushes_the_revoked_commit(vm, capsys):
    """#1596 (the design's section G): the revocation deletes the local ref too, so a completion
    retried later makes a new commit under the same name, and pushes that one; without it,
    `snapshot_commit` would return the revoked commit and `publish_snapshot` push it again."""
    repo, bare, server, zab_share = vm
    made = snap(repo, 1, "README.md")
    server.answer = gone(made.sha)
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 0
    capsys.readouterr()
    again = snap(repo, 1, "README.md")
    assert again.sha != made.sha
    assert turns(bare) == {f"refs/zab/turns/{SESSION}/1": again.sha} == turns(repo)
    pushed = run_git(bare, "for-each-ref", "--format=%(objectname)")
    assert made.sha not in pushed.split()


def test_a_commit_at_a_share_and_a_turn_ref_is_revoked_as_a_share(vm, capsys):
    """#1596's case table: only by hand is a share's commit at a turn ref too. The share
    branch comes first, as before: the share's ref goes, the turn ref stays, and the file
    server answers a revoked share's commit with 404 before it looks at turns (#1332)."""
    _repo, bare, server, zab_share = vm
    assert zab_share("README.md") == 0
    capsys.readouterr()
    [(ref, sha)] = refs(bare, "refs/zab/shares/").items()
    run_git(bare, "update-ref", "refs/zab/turns/h/1", sha)
    server.answer = gone(sha)
    assert zab_share("--revoke", f"{BASE}/alice/{sha}/README.md") == 0
    assert f"Revoked {ref.removeprefix('refs/zab/shares/')}: the link no longer opens." in (
        capsys.readouterr().out
    )
    assert refs(bare, "refs/zab/shares/") == {} and turns(bare) == {"refs/zab/turns/h/1": sha}


def test_a_link_under_its_old_name_is_asked_for_there(vm, capsys):
    """Codex round 2: the file server keeps a mirror per repository's name, and a link made
    before a rename keeps opening under the old one. A request that makes it fetch goes to the
    name the link has, on the configured server alone, and one to this checkout's (#1606 item
    4): a link edited to name another repository looks the same, and this one wasn't asked."""
    repo, _bare, server, zab_share = vm
    made = snap(repo, 1, "README.md")
    server.answer = lambda method, url: 503 if "/old-alice/" in url else 404
    link = f"{BASE}/old-alice/{made.sha}/README.md"
    assert zab_share("--revoke", link) == 0
    # the same command run again is refused with no request (Codex round 1 on #1743)
    assert (
        "(HTTP 503), so if the link still opens in a few minutes, ask the organizers to revoke it."
    ) in capsys.readouterr().out
    assert {method for method, _ in server.calls} == {"GET"} and len(server.calls) == 2
    assert {url.rsplit("/", 2)[0] for _, url in server.calls} == {
        f"{BASE}/old-alice", f"{BASE}/alice"
    }  # fmt: skip
    # the server takes a name in any case as one: asked once
    assert s.served_as(BASE, f"{BASE}/ALICE/{made.sha}/", made.sha, "alice") == ["alice"]


@pytest.mark.parametrize("answer", [200, 404, 503, None])
def test_the_file_servers_answer_changes_nothing_but_whether_it_took_it(vm, capsys, answer):
    """#1596: a 200 or a 404 says nothing of whether the links still open, so each gives the same
    line; no answer at all (a timeout, no connection) and a 503, for which the server fetches
    nothing (the review of #1686, N1), give their variants, for each command."""
    repo, bare, server, zab_share = vm
    made = snap(repo, 1, "README.md")

    def say(method, url):
        if answer is None:
            raise httpx.ConnectError("no answer")
        return answer

    server.answer = say
    asked = "has asked it for one."
    if answer in (503, None):
        why = "it didn't take the request (HTTP 503)" if answer else "it didn't answer"
        asked = f"asked it for one, but {why}, so run the same command again in a few minutes."
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 0
    assert f"of this repository: zab share {asked} A copy" in capsys.readouterr().out
    snap(repo, 2, "README.md")
    assert zab_share("--revoke-answers") == 0
    assert f"of this repository: zab share {asked} Share links" in capsys.readouterr().out
    assert turns(bare) == {} == turns(repo) and len(server.calls) == 2


def test_a_symbolic_ref_at_a_turns_or_a_shares_name_deletes_no_branch(vm, capsys):
    """Codex round 3: `git update-ref -d` deletes what a symbolic ref names. A turn ref, or a
    share's, made here a symbolic ref to `refs/heads/main` would have deleted the participant's
    branch with the revocation; the ref itself goes, the branch stays."""
    repo, bare, server, zab_share = vm
    made = snap(repo, 1, "README.md")
    branch = run_git(repo, "symbolic-ref", "--short", "HEAD")
    head = run_git(repo, "rev-parse", "HEAD")
    run_git(repo, "symbolic-ref", f"refs/zab/turns/{SESSION}/1", f"refs/heads/{branch}")
    server.answer = gone(made.sha)
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 0
    assert run_git(repo, "rev-parse", f"refs/heads/{branch}") == head
    assert turns(repo) == {} == turns(bare)
    assert zab_share("README.md") == 0
    capsys.readouterr()
    [(ref, sha)] = refs(bare, "refs/zab/shares/").items()
    run_git(repo, "update-ref", "-d", ref)
    run_git(repo, "symbolic-ref", ref, f"refs/heads/{branch}")
    server.answer = gone(sha)
    assert zab_share("--revoke", ref.removeprefix("refs/zab/shares/")) == 0
    assert run_git(repo, "rev-parse", f"refs/heads/{branch}") == head
    assert refs(repo, "refs/zab/shares/") == {} == refs(bare, "refs/zab/shares/")


def test_a_dangling_symbolic_ref_at_a_turns_or_a_shares_name_makes_no_branch(vm):
    """Codex round 5 on #1641: `for-each-ref` lists no dangling symbolic ref, so a revocation
    leaves one here, and a later commit under its name made the branch it names. A turn's then
    publishes nothing, whatever the git (from 2.52 on, `update-ref --no-deref` refuses to
    replace such a ref); a share's, whose name is random, is replaced or refused by git."""
    repo, bare, _server, zab_share = vm
    made, ref = snap(repo, 1, "README.md"), f"refs/zab/turns/{SESSION}/1"
    run_git(repo, "update-ref", "-d", ref)
    run_git(repo, "symbolic-ref", ref, "refs/heads/missing")
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 0
    ws, linked = LocalWorkspace(str(repo)), [os.path.join(real(repo), "README.md")]
    again = g.publish_snapshot(ws, f"{SESSION}/1", github_owner="MathAgents", linked=linked)
    assert asyncio.run(again) is None and turns(bare) == {}
    assert run_git(repo, "symbolic-ref", ref) == "refs/heads/missing"
    run_git(repo, "symbolic-ref", "refs/zab/shares/one", "refs/heads/missing")
    picked = s.Picked(named=["README.md"], files=["README.md"])
    with contextlib.suppress(s.ShareError):
        asyncio.run(s.commit(ws, str(repo), picked, "one"))
    assert "missing" not in run_git(repo, "for-each-ref", "--format=%(refname) %(symref)")


def test_a_shares_ref_named_as_a_branch_deletes_that_ref_alone(vm, capsys):
    """The review of #1605: anyone who can push can make a ref under `refs/zab/shares/` that
    reads as a full ref, `refs/zab/shares/refs/heads/wip`, at an answer's commit. Revoking
    that link revokes it as a share, its own ref, never the branch `wip`, here or on GitHub."""
    repo, bare, server, zab_share = vm
    made = snap(repo, 1, "README.md")
    run_git(repo, "branch", "wip")
    run_git(repo, "push", "-q", str(bare), "wip")
    run_git(bare, "update-ref", "refs/zab/shares/refs/heads/wip", made.sha)
    server.answer = gone(made.sha)
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 0
    assert "Revoked refs/heads/wip: the link no longer opens." in capsys.readouterr().out
    head = run_git(repo, "rev-parse", "HEAD")
    assert run_git(bare, "rev-parse", "wip") == head == run_git(repo, "rev-parse", "wip")
    assert refs(bare, "refs/zab/shares/") == {}


def test_a_ref_name_with_a_line_separator_is_read_whole(vm, capsys):
    """Codex on the review of #1605: git takes U+2028 in a ref's name, where `str.splitlines`
    splits a line, so `<S>/1` at A and `<S>/1<U+2028>x` at B read as `<S>/1` at B: revoking
    B's link deleted A's ref, here and on GitHub, and kept B's. The listing's lines end at
    a newline alone."""
    repo, bare, _server, zab_share = vm
    first, second = snap(repo, 1, "README.md"), snap(repo, 2, "README.md")
    run_git(bare, "update-ref", f"refs/zab/turns/{SESSION}/1\u2028x", second.sha)
    assert zab_share("--revoke", f"{BASE}/alice/{second.sha}/README.md") == 0
    assert run_git(bare, "for-each-ref", "--format=%(objectname)", "refs/zab/turns/") == first.sha
    assert turns(repo) == {f"refs/zab/turns/{SESSION}/1": first.sha}


def lossy(monkeypatch, meanwhile, exc, reads: bool = True):
    """The next deletion's push replaced: `meanwhile()` happens on GitHub instead, then `exc`
    is raised; GitHub's refs can't be read after it unless `reads`."""

    async def push(ws, top, *refspecs, **kw):
        meanwhile()
        if not reads:
            monkeypatch.setattr(s, "on_github", unread)
        raise exc

    async def unread(*args, **kw):
        raise s.ShareError("GitHub can't be read: unreachable")

    monkeypatch.setattr(s, "push", push)


def test_a_ref_replaced_since_the_listing_is_not_deleted(vm, capsys, monkeypatch):
    """#1606 item 1: between the listing and the push, another revocation removed the answer's
    ref and a retried completion pushed a new snapshot under the same name. The deletion by
    name took that one too. The lease refuses it, here and on GitHub; the revoked commit is at
    no ref, so the run goes on."""
    repo, bare, server, zab_share = vm
    made, other = snap(repo, 1, "README.md"), snap(repo, 2, "paper/main.pdf")
    ref, real_push = f"refs/zab/turns/{SESSION}/1", s.push

    async def push(ws, top, *refspecs, **kw):
        run_git(bare, "update-ref", ref, other.sha)
        await real_push(ws, top, *refspecs, **kw)

    monkeypatch.setattr(s, "push", push)
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 0
    assert "Revoked the links of the answer of" in capsys.readouterr().out
    assert turns(bare) == {ref: other.sha, f"refs/zab/turns/{SESSION}/2": other.sha}
    assert len(server.calls) == 1
    # a ref here at another commit than the one revoked stays
    monkeypatch.setattr(s, "push", real_push)
    run_git(bare, "update-ref", ref, made.sha)
    run_git(repo, "update-ref", ref, other.sha)
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 0
    assert turns(repo)[ref] == other.sha and ref not in turns(bare)
    # and one made here after the listing (Codex round 1 on #1641)
    run_git(bare, "update-ref", ref, made.sha)
    run_git(repo, "update-ref", "-d", ref)
    real_git = g.git

    async def late(ws, *args, **kw):
        res = await real_git(ws, *args, **kw)
        if args[0] == "for-each-ref":
            run_git(repo, "update-ref", ref, other.sha)
        return res

    monkeypatch.setattr(g, "git", late)
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 0
    assert turns(repo)[ref] == other.sha and ref not in turns(bare)


def test_a_revoked_commit_moved_to_another_turn_ref_isnt_said_to_be_revoked(
    vm, capsys, monkeypatch
):
    """Codex round 2 on #1641: the deletion refused, since the ref listed is gone, while the
    commit is now at another turn ref, where its link still opens: not revoked, and the same
    command finds it."""
    repo, bare, server, zab_share = vm
    made, real_push = snap(repo, 1, "README.md"), s.push
    moved = f"refs/zab/turns/{SESSION}/7"

    async def push(ws, top, *refspecs, **kw):
        run_git(bare, "update-ref", "-d", f"refs/zab/turns/{SESSION}/1")
        run_git(bare, "update-ref", moved, made.sha)
        await real_push(ws, top, *refspecs, **kw)

    monkeypatch.setattr(s, "push", push)
    link = f"{BASE}/alice/{made.sha}/README.md"
    assert zab_share("--revoke", link) == 1
    assert "weren't revoked: the push to GitHub failed" in capsys.readouterr().err
    assert turns(bare) == {moved: made.sha} and not server.calls
    monkeypatch.setattr(s, "push", real_push)
    assert zab_share("--revoke", link) == 0 and turns(bare) == {}


@pytest.mark.parametrize("kind", ["share", "live", "answer"])
def test_what_a_failed_deletion_left_under_another_ref_isnt_said_to_be_revoked(
    vm, capsys, monkeypatch, kind
):
    """Codex on #1641 (#1606): the push fails, and what was to be revoked is by then at another
    ref, moved by hand. The file server keeps a share by its commit and a live link by its token,
    whatever the ref's name, and serves an answer's commit at a share's ref as a share: each
    still opens, where the run looked for the ref's name (an answer's commit, at the turn refs
    alone) and said *Revoked*."""
    repo, bare, server, zab_share = vm
    sha, token = snap(repo, 1, "README.md").sha, "ab" * 16
    old, new, what, left = {
        "share": ("shares/one", "shares/two", "one", "one wasn't revoked"),
        "live": (f"live/dash/{token}", f"live/other/{token}", "dash",
                 "the live link dash wasn't revoked"),
        "answer": (f"turns/{SESSION}/1", "shares/two", f"{BASE}/alice/{sha}/", "weren't revoked"),
    }[kind]  # fmt: skip
    if kind != "answer":
        run_git(bare, "update-ref", "-d", f"refs/zab/turns/{SESSION}/1")
        run_git(bare, "update-ref", f"refs/zab/{old}", sha)

    def moved():
        run_git(bare, "update-ref", f"refs/zab/{new}", sha)
        run_git(bare, "update-ref", "-d", f"refs/zab/{old}")

    lossy(monkeypatch, moved, TimeoutError())
    assert zab_share("--revoke", what) == 1
    captured = capsys.readouterr()
    assert f"{left}: the push didn't finish (TimeoutError)\n" in captured.err
    assert not captured.out and not server.calls and refs(bare) == {f"refs/zab/{new}": sha}


def test_a_shares_ref_at_another_commit_after_a_failed_deletion_isnt_revoked(
    vm, capsys, monkeypatch
):
    """The same, its name still on GitHub, at another commit put there by hand: what the
    name now holds opens, so the run doesn't say that the name was revoked."""
    repo, bare, server, zab_share = vm
    first, second = snap(repo, 1, "README.md").sha, snap(repo, 2, "README.md").sha
    run_git(bare, "update-ref", "refs/zab/shares/one", first)
    lossy(monkeypatch, lambda: run_git(bare, "update-ref", "refs/zab/shares/one", second),
          TimeoutError())  # fmt: skip
    assert zab_share("--revoke", "one") == 1
    assert "one wasn't revoked: the push didn't finish" in capsys.readouterr().err
    assert not server.calls and refs(bare, "refs/zab/shares/") == {"refs/zab/shares/one": second}


def test_a_symbolic_ref_replaced_since_the_listing_stays(vm, monkeypatch):
    """Codex round 2 on #1641: a symbolic turn ref was deleted whatever had replaced it since
    the listing; it goes only while it leads where it did then."""
    repo, bare, _server, zab_share = vm
    made, other = snap(repo, 1, "README.md"), snap(repo, 2, "paper/main.pdf")
    ref, real_git = f"refs/zab/turns/{SESSION}/1", g.git
    branch = run_git(repo, "symbolic-ref", "HEAD")
    run_git(repo, "symbolic-ref", ref, branch)

    async def late(ws, *args, **kw):
        res = await real_git(ws, *args, **kw)
        if args[0] == "for-each-ref":
            run_git(repo, "update-ref", "--no-deref", ref, other.sha)
        return res

    monkeypatch.setattr(g, "git", late)
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 1
    assert turns(repo)[ref] == other.sha and turns(bare)[ref] == made.sha


@pytest.mark.parametrize("exc", [TimeoutError(), s.ShareError("the push to GitHub failed: x")])
def test_a_deletion_whose_answer_was_lost_is_read_again(vm, capsys, monkeypatch, exc):
    """#1606 item 2: GitHub took the deletion and its answer was lost. The run said *Refused*,
    and asked the file server nothing. It reads the refs again and goes on, for an answer's
    links and for a share's."""
    repo, bare, server, zab_share = vm
    made = snap(repo, 1, "README.md")
    assert zab_share("README.md") == 0
    [(share, sha)] = shares(bare).items()
    capsys.readouterr()
    server.calls.clear()
    ref = f"refs/zab/turns/{SESSION}/1"
    lossy(monkeypatch, lambda: run_git(bare, "update-ref", "-d", ref), exc)
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 0
    assert "Revoked the links of" in capsys.readouterr().out and len(server.calls) == 1
    lossy(monkeypatch, lambda: run_git(bare, "update-ref", "-d", share), exc)
    server.answer = gone(sha)
    assert zab_share("--revoke", share.removeprefix("refs/zab/shares/")) == 0
    assert "the link no longer opens" in capsys.readouterr().out


@pytest.mark.parametrize("stale", [False, True])
def test_a_deletion_no_one_can_tell_of_is_said_so(vm, capsys, monkeypatch, stale):
    """#1606 item 2: the push's answer lost, and GitHub can't be read: neither *Revoked* nor
    *weren't revoked*; the file server is asked to fetch all the same. So after a lease refused:
    another revocation's deletion may be why (Codex round 4 on #1641)."""
    exc = s.Stale("the push to GitHub failed: [rejected] (stale info)") if stale else TimeoutError()
    said = str(exc) or "the push didn't finish (TimeoutError)"
    repo, bare, server, zab_share = vm
    made = snap(repo, 1, "README.md", at=1766191572)
    real_read = s.on_github
    lossy(monkeypatch, lambda: None, exc, reads=False)
    assert zab_share("--revoke", f"{BASE}/alice/{made.sha}/README.md") == 1
    captured = capsys.readouterr()
    assert not captured.out and captured.err == (
        "zab share: the links of the answer of 2025-12-20T00:46:12Z (README.md) may not be "
        f"revoked: {said}, and {s.UNREAD}fetch of this repository that succeeds\n"
    )  # never "at a check", which may fetch nothing (Codex round 5 on #1641)
    assert [method for method, _ in server.calls] == ["GET"]
    monkeypatch.setattr(s, "on_github", real_read)
    run_git(bare, "update-ref", "refs/zab/shares/one", made.sha)
    lossy(monkeypatch, lambda: None, exc, reads=False)
    assert zab_share("--revoke", "one") == 1
    err = capsys.readouterr().err
    assert "whether one was revoked isn't known: the push" in err
    # a share goes at a check alone: the file server's store keeps it over a fetch
    assert err.endswith(
        "at its next check that reaches GitHub, while this repository still exists\n"
    )


@pytest.mark.parametrize(
    ("what", "commit"),
    [
        (f"{BASE}/{'a' * 40}/{'b' * 40}/x.md", "b"),
        (f"{BASE}/alice/{'b' * 40}/{'c' * 40}/x.md", "b"),  # a folder's name is no commit
        (f"https://elsewhere.example/{'a' * 40}/{'B' * 40}/", "b"),
        (f"/{'a' * 40}/{'b' * 40}/x.md", "b"),
        (f"{BASE}/alice/../{'b' * 40}/", "b"),  # another form: its first
        (f"{BASE}/alice/", None),
        ("b" * 40, None),
    ],
)
def test_the_commit_of_a_link_is_the_part_after_the_repositorys_name(what, commit):
    """#1606 item 5: a repository's name may be 40 hex digits, and was taken for the commit."""
    assert s.commit_in(what, BASE) == (commit and commit * 40)


def test_a_link_of_a_repository_named_as_a_commit_is_revoked(vm, capsys):
    """#1606 item 5, for an answer's link and for a share's."""
    repo, bare, server, zab_share = vm
    name = "a" * 40
    bare.rename(bare.with_name(f"{name}.git"))
    bare = bare.with_name(f"{name}.git")
    run_git(repo, "remote", "set-url", "origin", f"git@github.com-alice:MathAgents/{name}.git")
    made = snap(repo, 1, "README.md")
    assert zab_share("--revoke", f"{BASE}/{name}/{made.sha}/README.md") == 0
    assert zab_share("README.md") == 0
    capsys.readouterr()
    [sha] = shares(bare).values()
    server.answer = gone(sha)
    assert zab_share("--revoke", f"{BASE}/{name}/{sha}/README.md") == 0
    assert refs(bare) == {}


def test_the_revocation_of_an_ended_share_doesnt_say_it_is_still_served(vm, capsys):
    """#1600 item 2: the recheck doesn't answer, and the share's URL answers 410, its time over:
    the run said that the file server still served it."""
    _repo, bare, server, zab_share = vm
    assert zab_share("README.md") == 0
    [ref] = shares(bare)
    capsys.readouterr()
    server.answer = lambda method, url: 503 if method == "POST" else 410
    assert zab_share("--revoke", ref.removeprefix("refs/zab/shares/")) == 0
    assert "the link no longer opens, since its time limit had ended it. A copy" in (
        capsys.readouterr().out
    )


def test_a_shares_nonce_is_on_no_command_line_and_its_message_is_bounded(vm, capsys, monkeypatch):
    """#1606 item 8, as a snapshot's; without the command line's own bound, the message has one:
    the file server reads no share commit over 256 KiB."""
    repo, bare, _server, zab_share = vm
    ran, run = [], LocalWorkspace.run

    async def recorded(self, argv, **kw):
        ran.extend(argv)
        return await run(self, argv, **kw)

    monkeypatch.setattr(LocalWorkspace, "run", recorded)
    assert zab_share("README.md") == 0
    [sha] = shares(bare).values()
    message = run_git(bare, "log", "-1", "--format=%B", sha)
    [nonce] = re.findall(r"^Nonce: ([0-9a-f]{64})$", message, re.M)
    assert "commit-tree" in ran and not any(nonce in arg for arg in ran)
    monkeypatch.setattr(s, "MESSAGE_MAX", 100)
    assert zab_share("README.md") == 2
    assert "too many paths to name in one share" in capsys.readouterr().err
    assert len(shares(bare)) == 1 == len(shares(repo))

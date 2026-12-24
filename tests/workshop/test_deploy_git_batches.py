"""deploy.sh asks git once per list, and believes no answer it can't match to its path (#1671).

`list_paths`, `no_hidden_code` and `check_tree` each started a git per file; each now starts one,
and so does `review`, for its files' `text` or `binary`, by `no_hidden_code`'s own `kinds`. These
tests run the script's own functions, in bash, on a small repository: every refusal
of the one-git-per-file form, by its words, and what a batch must also refuse: a git that fails,
dies, or answers too few paths, too many, in another order, for another path or malformed. `FAKE`
is the git that does so. One deploy in the rig counts its git processes. `deploy_rig` (AGENTS.md
§4.4)."""

import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

from workshop.test_adminserver_deploy import DEPLOY, GIT_ENV, _tools_missing, refused, stand_in
from workshop.test_adminserver_deploy import bootstrapped as bootstrapped  # the fixtures
from workshop.test_adminserver_deploy import index as index
from workshop.test_adminserver_deploy import server as server

pytestmark = [
    pytest.mark.skipif(bool(_tools_missing()), reason=_tools_missing() or "ok"),
    pytest.mark.deploy_rig,  # a pull request runs it in CI's rigs (3.12, …) jobs (#988)
]
TEXT = DEPLOY.read_text()
SCRIPT = (
    "set -euo pipefail\nexport LC_ALL=C\n"
    + "".join(re.findall(r"^(?:SERVER_DIR|LIST|PRIV_LIST|PATH_RE|EMPTY_TREE)=.*\n", TEXT, re.M))
    + re.search(r"^DIFF=\(.*?\)\n", TEXT, re.S | re.M).group()
    + "".join(
        re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", TEXT, re.S | re.M).group()
        for name in (
            "die",
            "g",
            "list_paths",
            "covers",
            "kinds",
            "no_hidden_code",
            "changed",
            "review",
            "check_tree",
        )
    )
    + 'REPO=$1 COMMIT=$2 TMP=$3 V=v1 call=$4\nshift 4\nPATHS=("$@") PRIV=(priv)\n'
    'case $call in\n  list) list_paths "$COMMIT" list; printf "%s\\n" "${LISTED[@]}" ;;\n'
    '  hidden) no_hidden_code ;;\n  tree) check_tree unpacked "$DIR" "$@" ;;\n'
    '  review) PRIV_BASE=(priv) PRIV_ALL=(priv) COMMON=("$@") ADDED=(); review "$BASE" v0 v1 ;;\n'
    "esac\n"
)

#: git, but for the one call whose arguments hold $FAKE_ARG: that one's real answers, spoiled as
#: $FAKE_HOW says. A `--batch` answer is its header and content, so they are split by size.
FAKE = """#!{python}
import os, re, signal, subprocess, sys
argv, how, real = sys.argv[1:], os.environ["FAKE_HOW"], {real!r}
if os.environ["FAKE_ARG"] not in argv:
    os.execv(real, [real, *argv])
if how.startswith("change "):  # a file, between deploy.sh's listing and git's read of it
    open(how[7:], "a").write("changed\\n")
if how.startswith("remove "):
    os.unlink(how[7:])
done = subprocess.run([real, *argv], stdout=subprocess.PIPE)
data, answers = done.stdout, []
while data:
    size = re.match(rb"[0-9a-f]+ blob ([0-9]+)\\n", data) if "--batch" in argv else None
    end = size.end() + int(size[1]) + 1 if size else data.index(b"\\n") + 1
    answers.append(data[:end])
    data = data[end:]
if how == "short":
    answers.pop()
elif how == "none":
    answers = []
elif how == "more":
    answers.append(answers[-1])
elif how == "order":
    answers[:2] = answers[1::-1]
elif how == "other":
    answers[0] = answers[1]
elif how == "malformed":
    answers[0] = b"?" + answers[0]
elif how == "type":
    answers[-1] = answers[-1].replace(b" blob ", b" commit ")
elif how == "junk":
    answers.insert(0, b"junk\\n")
elif how == "cut":
    answers[-1] = answers[-1][:-3]
elif how == "killed":
    answers.pop()
sys.stdout.buffer.write(b"".join(answers))
sys.stdout.flush()
if how == "killed":
    os.kill(os.getpid(), signal.SIGKILL)
sys.exit(1 if how == "fails" else done.returncode)
"""


class Repo:
    """A repository, one commit of `files`, and deploy.sh's own functions run on it."""

    def __init__(self, tmp: pathlib.Path, files: dict[str, bytes], link: str = "", sub: str = ""):
        self.tmp, self.repo, self.tree = tmp, tmp / "repo", tmp / "tree"
        for d in ("bin", "tmp"):
            (tmp / d).mkdir()
        self.env = {"PATH": os.environ["PATH"], "HOME": str(tmp), **GIT_ENV}
        self.git("init", "-q", str(self.repo), at=tmp)
        for name, content in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_bytes(content)
        if link:
            (self.repo / link).symlink_to("a.py")
        self.git("add", "-A")
        if sub:  # a submodule, whose commit is not here
            self.git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},{sub}")
        self.git("commit", "-q", "-m", "x")
        self.base = self.commit = self.git("rev-parse", "HEAD").strip()

    def git(self, *args, at=None) -> str:
        return subprocess.run(  # noqa: S603 - fixed arguments
            [shutil.which("git"), "-C", str(at or self.repo), *args], env=self.env, check=True,
            capture_output=True, text=True,
        ).stdout  # fmt: skip

    def commit_all(self) -> None:
        """The working tree as a second commit, `base` still the first."""
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "y")
        self.commit = self.git("rev-parse", "HEAD").strip()

    def unpack(self, name: str = "tree") -> pathlib.Path:
        """The commit's files, but the lists the tests add, unpacked in `tmp/name`."""
        self.tree = self.tmp / name
        shutil.copytree(self.repo, self.tree, symlinks=True, ignore=lambda *_: [".git"])
        return self.tree

    def run(self, call: str, *paths: str, fake: tuple[str, str] | None = None):
        env = {**self.env, "DIR": str(self.tree), "BASE": self.base}
        if fake:
            path = self.tmp / "bin" / "git"
            path.write_text(FAKE.format(python=sys.executable, real=shutil.which("git")))
            path.chmod(0o755)
            env["PATH"] = f"{path.parent}:{env['PATH']}"
            env["FAKE_ARG"], env["FAKE_HOW"] = fake
        return subprocess.run(  # noqa: S603 - deploy.sh's own functions, arguments from the test
            [shutil.which("bash"), "-c", SCRIPT, "deploy.sh", str(self.repo), self.commit,
             str(self.tmp / "tmp"), call, *paths],
            env=env, cwd=self.tmp, capture_output=True, text=True, errors="replace", timeout=30,
            check=False,
        )  # fmt: skip


def says(done, line: str) -> None:
    """Refused, and `line` is deploy.sh's one line of its own."""
    assert done.returncode == 1, (done.returncode, done.stdout, done.stderr)
    own = [x for x in done.stderr.splitlines() if x.startswith("deploy.sh: ")]
    assert own == [f"deploy.sh: {line}"], done.stderr


CHECK = "--batch-check=%(objecttype) %(rest)"
SOURCES = {"d/a.py": b"a\n", "d/b.py": b"b\n", "d/c.py": b"c\n"}


# --- list_paths --------------------------------------------------------------------------------


def test_a_list_of_paths_the_commit_holds(tmp_path):
    """Files and directories, in the list's order, twice if it says so; a path named `missing`."""
    names = ["d/b.py", "d", "missing", "d/a.py", "d"]
    text = "# a comment\n\n" + "\n".join(names)
    repo = Repo(tmp_path, {**SOURCES, "missing": b"", "list": text.encode()})
    done = repo.run("list")
    assert (done.returncode, done.stdout.split()) == (0, names), done.stderr


@pytest.mark.parametrize("name", ["gone.py", "d/gone.py", "missing", "sub", "sub/x", "d/a.py/x"])
def test_a_listed_path_the_commit_lacks_is_refused(tmp_path, name):
    """Among paths that are there. `missing` is git's own word for it (`COMMIT:missing missing`),
    and `sub` is a submodule."""
    repo = Repo(tmp_path, {**SOURCES, "list": f"d\n{name}\nd/a.py\n".encode()}, sub="sub")
    says(repo.run("list"), f"list: {name} is not in the release")


@pytest.mark.parametrize(
    "name",
    ["-d", "--batch", "a b", "a\tb", "a\r", '"a"', "a\\b", "$(touch x)", "a;b", "a&b", "a|b", "*",
     "/a", "../a", "d/../a", "d/", "d//a", ":a", "café"],
)  # fmt: skip
def test_a_listed_path_that_is_not_plain_is_refused_unasked(tmp_path, name):
    """Even one the commit holds: refused by PATH_RE, before any git sees it."""
    repo = Repo(tmp_path, {**SOURCES, "list": f"d\n{name}\n".encode()})
    done = repo.run("list", fake=(CHECK, "none"))
    says(done, "list: not a plain relative path: " + name.rstrip("\r"))


@pytest.mark.parametrize(
    ("how", "line"),
    [
        ("fails", "list: git cat-file failed"),
        ("killed", "list: git cat-file failed"),
        ("short", "list: git cat-file gave 2 answers for 3 paths"),
        ("none", "list: git cat-file gave 0 answers for 3 paths"),
        ("more", "list: git cat-file gave 4 answers for 3 paths"),
        ("order", "list: d/a.py is not in the release"),
        ("other", "list: d/a.py is not in the release"),
        ("malformed", "list: d/a.py is not in the release"),
    ],
)
def test_a_git_that_doesnt_answer_for_each_listed_path_is_refused(tmp_path, how, line):
    repo = Repo(tmp_path, {**SOURCES, "list": "\n".join(SOURCES).encode()})
    says(repo.run("list", fake=(CHECK, how)), line)


def test_no_answer_for_the_only_path_is_refused(tmp_path):
    """No output is no answer, never one empty one, which would be as many as asked."""
    repo = Repo(tmp_path, {**SOURCES, "list": b"d\n"})
    says(repo.run("list", fake=(CHECK, "none")), "list: git cat-file gave 0 answers for 1 paths")


# --- no_hidden_code ----------------------------------------------------------------------------


def test_text_and_what_is_privileged_pass(tmp_path):
    """No NUL in the first 8000 bytes, git's test: whatever the other bytes and however the file
    ends; a header's look-alike in a file is content. A link's bytes are text, and a privileged
    binary or submodule is not this check's."""
    files = {
        "d/empty": b"",
        "d/newline": b"\n",
        "d/unended": b"x\ny",
        "d/bytes": bytes(range(1, 256)) * 50,
        "d/header": b"\n" + b"1" * 40 + b" blob 99\n",
        "d/late": b"x\n" * 4000 + b"\0",
        "priv/bin": b"\0",
    }
    repo = Repo(tmp_path, files, link="d/link", sub="priv/sub")
    done = repo.run("hidden", "d", "priv")
    assert done.returncode == 0, done.stderr
    assert repo.run("hidden", "priv").returncode == 0  # nothing to read


@pytest.mark.parametrize(
    "content",
    [b"\0", b"\0\n", b"a\n\0", b"x\n" * 3999 + b"x\0", b"x" * 7999 + b"\0", b"\x01\n\xff\0"],
    ids=["alone", "first", "second line", "byte 8000", "byte 8000 of a line", "after others"],
)
def test_a_binary_outside_the_privileged_paths_is_refused_by_name(tmp_path, content):
    """The first of them in the tree's order, between text files."""
    repo = Repo(tmp_path, {**SOURCES, "d/bb": content, "d/bc": b"\0", "priv/bin": b"\0"})
    says(repo.run("hidden", "d", "priv"),
         "d/bb: a binary file outside workshop/adminserver/privileged-paths")  # fmt: skip


def test_a_submodule_outside_the_privileged_paths_is_refused(tmp_path):
    """Its commit is no blob; and where its ID is a binary blob's, by name, as one git per file
    refused it."""
    repo = Repo(tmp_path, {**SOURCES, "priv/bin": b"\0"}, sub="d/sub")
    says(repo.run("hidden", "d", "priv"), f"{repo.commit}: git cat-file did not read every file "
         "outside workshop/adminserver/privileged-paths")  # fmt: skip
    blob = repo.git("rev-parse", "HEAD:priv/bin").strip()
    repo.git("update-index", "--cacheinfo", f"160000,{blob},d/sub")
    repo.git("commit", "-q", "-m", "y")
    repo.commit = repo.git("rev-parse", "HEAD").strip()
    says(repo.run("hidden", "d", "priv"),
         "d/sub: a binary file outside workshop/adminserver/privileged-paths")  # fmt: skip


#: What `kinds` says of each spoiled `git cat-file --batch` of three files.
SPOILED = [
    ("fails", "{c}: git cat-file did not read every file {where}"),
    ("killed", "{c}: git cat-file did not read every file {where}"),
    ("cut", "{c}: git cat-file did not read every file {where}"),
    ("type", "{c}: git cat-file did not read every file {where}"),
    ("junk", "{c}: git cat-file did not read every file {where}"),
    ("malformed", "d/a.py: git cat-file read another file in its place"),
    ("short", "{c}: git cat-file read 2 of the 3 files {where}"),
    ("none", "{c}: git cat-file read 0 of the 3 files {where}"),
    ("more", "{c}: git cat-file read 4 of the 3 files {where}"),
    ("order", "d/a.py: git cat-file read another file in its place"),
    ("other", "d/a.py: git cat-file read another file in its place"),
]


@pytest.mark.parametrize(("how", "line"), SPOILED)
def test_a_git_that_doesnt_read_each_file_is_refused(tmp_path, how, line):
    repo = Repo(tmp_path, SOURCES)
    done = repo.run("hidden", "d", fake=("--batch", how))
    says(done, line.format(c=repo.commit, where="outside workshop/adminserver/privileged-paths"))


@pytest.mark.parametrize("awk", ["mawk", "gawk", "original-awk", "busybox"])
def test_each_awk_reads_the_files_alike(tmp_path, awk):
    """The program under each awk that is installed, `awk` being the deployer's own: a text of
    every byte, a NUL as byte 8000 and as byte 8001, and what stops short. `original-awk` is
    Kernighan's, which macOS's is built from; CI's runners may lack all but the default."""
    if not (found := shutil.which(awk)):
        pytest.skip(f"no {awk} here")
    text = {"d/bytes": bytes(range(1, 256)) * 50, "d/late": b"x\n" * 4000 + b"\0", "d/z": b""}
    repo = Repo(tmp_path, {**SOURCES, **text})
    (tmp_path / "awk").mkdir()
    (tmp_path / "awk" / "awk").symlink_to(found)  # busybox runs the applet it is called as
    repo.env["PATH"] = f"{tmp_path}/awk:{repo.env['PATH']}"
    done = repo.run("hidden", "d")
    assert (done.returncode, done.stderr) == (0, "")
    where = "outside workshop/adminserver/privileged-paths"
    for how in ("cut", "junk", "type"):
        says(repo.run("hidden", "d", fake=("--batch", how)),
             f"{repo.commit}: git cat-file did not read every file {where}")  # fmt: skip
    (repo.repo / "d/late").write_bytes(b"x\n" * 3999 + b"x\0")
    repo.commit_all()
    says(repo.run("hidden", "d"), f"d/late: a binary file {where}")


def test_a_blob_the_repository_lacks_is_refused(tmp_path):
    """git's own `ID missing`, which exits 0: one git per file took it for text."""
    repo = Repo(tmp_path, SOURCES)
    blob = repo.git("rev-parse", "HEAD:d/b.py").strip()
    (repo.repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
    says(repo.run("hidden", "d"), f"{repo.commit}: git cat-file did not read every file outside "
         "workshop/adminserver/privileged-paths")  # fmt: skip


# --- review ------------------------------------------------------------------------------------


def test_the_review_labels_each_changed_file(tmp_path):
    """`text` or `binary`, by its new bytes, or a removed file's old ones; two files of the same
    bytes, a privileged binary, and a link in a file's place. A submodule, added or removed, has
    no bytes of its own and is `text`, its commit's line shown, even where the commit's ID is a
    binary blob's. Before, that one was `binary`, and not shown."""
    old = {
        "d/gone": b"\0",
        "d/a.py": b"a\n",
        "d/kept": b"k\n",
        "d/turned": b"t\n",
        "priv/b": b"b\n",
    }
    repo = Repo(tmp_path, old, sub="d/was")
    for name in ("d/gone", "d/turned"):
        (repo.repo / name).unlink()
    (repo.repo / "d/turned").symlink_to("a.py")
    for name, content in {
        "d/a.py": b"a\0",
        "d/new": b"new\n",
        "d/same": b"new\n",
        "priv/b": b"\0",
    }.items():
        (repo.repo / name).write_bytes(content)
    blob = repo.git("hash-object", "-w", str(repo.repo / "priv/b")).strip()
    repo.git("update-index", "--force-remove", "d/was")
    repo.git("add", "-A")
    repo.git("update-index", "--add", "--cacheinfo", f"160000,{blob},d/sub")
    repo.git("commit", "-q", "-m", "y")
    repo.commit = repo.git("rev-parse", "HEAD").strip()
    done = repo.run("review", "d", "priv")
    assert done.returncode == 0, done.stderr
    listed = re.findall(r"^([P ]) ([AMDT]) +\S+ +\S+  (text|binary) +(\S+)$", done.stdout, re.M)
    assert listed == [
        (" ", "M", "binary", "d/a.py"),
        (" ", "D", "binary", "d/gone"),
        (" ", "A", "text", "d/new"),
        (" ", "A", "text", "d/same"),
        (" ", "A", "text", "d/sub"),
        (" ", "T", "text", "d/turned"),
        (" ", "D", "text", "d/was"),
        ("P", "M", "binary", "priv/b"),
    ]
    assert f"\n+Subproject commit {blob}\n" in done.stdout
    assert re.findall(r"^Binary, not shown: (\S+)", done.stdout, re.M) == ["d/a.py", "d/gone"]


def test_a_review_of_no_change_or_of_a_submodule_alone_reads_no_file(tmp_path):
    repo = Repo(tmp_path, SOURCES, sub="d/sub")
    same = repo.run("review", "d", fake=("--batch", "fails"))
    assert (same.returncode, same.stderr) == (0, "") and "\n0 files, " in same.stdout
    repo.git("update-index", "--cacheinfo", f"160000,{'2' * 40},d/sub")
    repo.git("commit", "-q", "-m", "y")
    repo.commit = repo.git("rev-parse", "HEAD").strip()
    moved = repo.run("review", "d", fake=("--batch", "fails"))
    assert (moved.returncode, moved.stderr) == (0, "") and "\n1 files, " in moved.stdout


@pytest.mark.parametrize(("how", "line"), SPOILED)
def test_a_review_whose_git_doesnt_read_each_file_is_refused(tmp_path, how, line):
    """Before, a file whose blob was not read was labelled `text`, and the review went on."""
    repo = Repo(tmp_path, SOURCES)
    for name in SOURCES:
        (repo.repo / name).write_text(f"{name}, changed\n")
    repo.commit_all()
    done = repo.run("review", "d", fake=("--batch", how))
    says(done, line.format(c=repo.commit, where="of the changes"))


# --- check_tree --------------------------------------------------------------------------------

DIFFERS = r"^deploy\.sh: the unpacked tree differs from v1's blobs: "


@pytest.mark.parametrize("where", ["tree", "a b", "-x", 'x&y|z\'s $(touch x) "q" \\1', "a\nb"])
def test_the_commits_own_tree_passes_whatever_its_names(tmp_path, where):
    """Names git prints as they are, in a directory of any name: each is one argument to git."""
    names = ["-w", "--stdin", "a b", "a  b", " a", "$(touch x)", "a&b", "a;b", "a'b", "*", "a.py"]
    repo = Repo(tmp_path, {f"d/{n}": n.encode() + b"\r\n" for n in names})
    (repo.repo / ".git/info/attributes").write_text("* text\n")  # no filter: the bytes as they are
    (repo.unpack(where) / ".venv").mkdir()
    (repo.tree / ".venv" / "x").write_text("not the commit's\n")
    done = repo.run("tree", "d")
    assert (done.returncode, done.stderr) == (0, "")
    assert not (tmp_path / "x").exists()


@pytest.mark.parametrize("name", ["a\nb", "a\tb", 'a"b', "a\\b", "a\r", "café"])
def test_a_name_git_quotes_is_refused(tmp_path, name):
    """Committed or not: the commit's list has it quoted, the tree as it is."""
    repo = Repo(tmp_path, {**SOURCES, f"d/{name}": b"x\n"})
    repo.unpack()
    refused(repo.run("tree", "d"), DIFFERS)


def change(tree: pathlib.Path) -> None:
    (tree / "d/b.py").write_text("changed\n")


def swap(tree: pathlib.Path) -> None:
    (tree / "d/a.py").write_text("b\n")
    (tree / "d/b.py").write_text("a\n")


def extra(tree: pathlib.Path) -> None:
    (tree / "d/extra").write_text("a\n")


def newline(tree: pathlib.Path) -> None:
    """Printed one to a line, its two halves are the names of two files that are there."""
    (tree / "d/a.py\n.").mkdir()
    (tree / "d/a.py\n./d").mkdir()
    (tree / "d/a.py\n./d/b.py").write_text("b\n")


def link(tree: pathlib.Path) -> None:
    (tree / "d/b.py").rename(tree.parent / "b.py")
    (tree / "d/b.py").symlink_to(tree.parent / "b.py")  # the same bytes


def fifo(tree: pathlib.Path) -> None:
    os.mkfifo(tree / "d/fifo")


@pytest.mark.parametrize(
    ("edit", "found"),
    [
        (change, r"> 100644 [0-9a-f]{40} d/b\.py"),
        (swap, r"> 100644 [0-9a-f]{40} d/a\.py"),
        (extra, r"> 100644 [0-9a-f]{40} d/extra"),
        (newline, r"> 100644 [0-9a-f]{40} d/"),
        (lambda tree: (tree / "d/b.py").unlink(), r"< 100644 [0-9a-f]{40} d/b\.py"),
        (lambda tree: (tree / "d/b.py").chmod(0o755), r"> 100755 [0-9a-f]{40} d/b\.py"),
        pytest.param(  # git can't read it
            lambda tree: (tree / "d/b.py").chmod(0),
            r"> 100644  d/b\.py",
            marks=pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file of mode 000"),
        ),
        (link, r"> not a file: d/b\.py"),
        (fifo, r"> not a file: d/fifo"),
    ],
    ids=["changed", "swapped", "extra", "newline", "missing", "mode", "unreadable", "link", "fifo"],
)
def test_a_tree_that_differs_is_refused(tmp_path, edit, found):
    repo = Repo(tmp_path, SOURCES)
    edit(repo.unpack())
    refused(repo.run("tree", "d"), f"(?ms){DIFFERS}.*^{found}")


def test_a_submodule_or_a_link_of_the_commits_is_refused(tmp_path):
    repo = Repo(tmp_path, SOURCES, link="d/link", sub="d/sub")
    repo.unpack()
    done = repo.run("tree", "d")
    refused(done, rf"(?ms){DIFFERS}.*^< 120000 [0-9a-f]{{40}} d/link$")
    refused(done, r"(?m)^< 160000 1{40} d/sub$")


@pytest.mark.parametrize(
    ("how", "found"),
    [
        ("fails", "> git hash-object failed"),
        ("killed", "> 100644  d/c.py"),
        ("short", "> 100644  d/c.py"),
        ("none", "< 100644 [0-9a-f]{40} d/a.py"),
        ("more", "> git hash-object: 4 IDs for 3 files"),
        ("order", "> 100644 [0-9a-f]{40} d/a.py"),
        ("other", "> 100644 [0-9a-f]{40} d/a.py"),
        ("malformed", r"> 100644 \?[0-9a-f]{40} d/a.py"),
        ("change {}", "> 100644 [0-9a-f]{40} d/b.py"),
        ("remove {}", "> 100644  d/b.py"),
    ],
)
def test_a_git_that_doesnt_hash_each_file_is_refused(tmp_path, how, found):
    """The tree is the commit's own, so only git's answers are at fault; or a file that changes, or
    goes, after deploy.sh listed it and before git read it."""
    repo = Repo(tmp_path, SOURCES)
    tree = repo.unpack()
    done = repo.run("tree", "d", fake=("hash-object", how.format(tree / "d/b.py")))
    refused(done, f"(?ms){DIFFERS}.*^{found}$")


# --- a deploy ----------------------------------------------------------------------------------


def test_a_deploy_starts_one_git_per_list(server):
    """An upgrade, both halves: 787 git processes before #1671, 62 after. One for each list, however
    many files: the laptop reads the release's paths twice, its base's, and the privileged paths of
    each; the server the release's and the files host's; the binaries are looked for once in the
    release and once in the changes, for the review's labels, and the tree is hashed as unpacked
    and as built. An upgrade's 2 s: the two halves only meet here."""
    calls = stand_in(server, "git")
    server.release("v0.3.1")
    calls.write_text("")  # the deploy's alone
    result = server.deploy("v0.3.1")
    assert result.returncode == 0, result.stderr
    lines = calls.read_text().splitlines()
    assert sum(" --batch-check" in line for line in lines) == 7
    assert sum(line.endswith(" cat-file --batch") for line in lines) == 2
    assert not any(" cat-file blob " in line for line in lines)
    assert sum(" hash-object " in line for line in lines) == 2
    assert len(lines) < 100, len(lines)

"""The scratch repository's block (workshop/files/README.md, *The scratch repository, in B*;
#1181), run with bash against a stand-in `gh`: it checks first that `gh`'s account is an active
owner of the organization, or admin on a repository that is there already, and otherwise
stops, naming both ways out, with nothing changed. On Dec 4 the bootstrap's `gh repo create`
failed there, with GitHub's 403, after the steps before it had run. A repository that is there
already is taken only as the block makes it (0.2.24's runbook's check): another one, such as a
participant's that a typo names, stops before its Actions are turned off (review of #1191)."""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
README = (ROOT / "workshop/files/README.md").read_text()
(BLOCK,) = [b for b in re.findall(r"^```bash\n(.*?)^```$", README, re.S | re.M)
            if "orgs/$FILES_ORG/memberships/" in b]  # fmt: skip
pytestmark = pytest.mark.skipif(not shutil.which("bash"), reason="no bash")
KEPT = "zab: the files host's selftest pushes here"
#: The README that `gh repo create --add-readme` writes, and one that holds more.
MADE_README = f"# zab-files-scratch\n\n{KEPT}\n"
WORK_README = MADE_README + "\nOur proof of the main lemma, in progress.\n"

#: gh, as GitHub answers the account `deployer`: its role in the organization `o` (GH_ROLE:
#: `admin`, `member`, `pending`, an owner's invitation not yet taken, or `none`, no member) and
#: the repository `o/zab-files-scratch` (GH_REPO: `absent`; `kept`, as the block makes it, with
#: the account admin on it; `write`, the same with the account no admin; or one that holds
#: more, the account admin: `described`, another description; `commits`, two commits; `files`,
#: a second file; `readme`, a README with more in it). Each call goes to `calls`; a `repo
#: create` without the owner's role gets GitHub's 403 of Dec 4.
FAKE_GH = """#!{python}
import base64, os, sys
from pathlib import Path
state, args = Path(os.environ["GH_STATE"]), sys.argv[1:]
with open(state / "calls", "a") as f:
    f.write(" ".join(args) + "\\n")
role, repo, made = os.environ["GH_ROLE"], os.environ["GH_REPO"], (state / "made").exists()
R = "repos/o/zab-files-scratch"
if os.environ.get("GH_HOST") != "github.com":
    print("asked of " + os.environ.get("GH_HOST", "gh's default host"), file=sys.stderr)
    sys.exit(1)
def say(text):
    print(text)
    sys.exit(0)
def fail(text):
    print(text, file=sys.stderr)
    sys.exit(1)
if args[:2] == ["api", "user"]:
    say("deployer")
if args[:2] == ["api", "orgs/o/memberships/deployer"]:
    if role == "none":
        fail("gh: Not Found (HTTP 404)")
    say("admin pending" if role == "pending" else role + " active")
if args[:2] == ["api", R]:
    if made or repo != "absent":
        say("false" if repo == "write" and not made else "true")
    fail("gh: Not Found (HTTP 404)")
if args[:3] == ["repo", "create", "o/zab-files-scratch"]:
    if role != "admin":
        fail("HTTP 403: You need admin access to the organization before adding a repository"
             " to it.")
    (state / "made").touch()
    sys.exit(0)
if args[:3] == ["repo", "view", "o/zab-files-scratch"]:
    if "visibility" in args:
        say("PRIVATE")
    say("Our group's proofs" if repo == "described" else {kept!r})
if args[:2] == ["api", R + "/branches"]:
    say("1")
if args[:2] == ["api", R + "/tags"]:
    say("0")
if args[:2] == ["api", R + "/commits?per_page=2"]:
    say("2" if repo == "commits" else "1")
if args[:2] == ["api", R + "/commits?per_page=1"]:
    say("c0ffee")
if args[:2] == ["api", R + "/git/trees/c0ffee"]:
    text = {work!r} if repo == "readme" else {made_readme!r}
    tree = "README.md blob 100644 " + str(len(text.encode()))
    say(tree + (", lemma.lean blob 100644 900" if repo == "files" else ""))
if args[:2] == ["api", R + "/contents/README.md"]:
    say(base64.b64encode(({work!r} if repo == "readme" else {made_readme!r}).encode()).decode())
if args[:4] == ["api", "-X", "PUT", R + "/actions/permissions"]:
    (state / "off").touch()
    sys.exit(0)
if args[:2] == ["api", R + "/actions/permissions"]:
    say("false" if (state / "off").exists() else "true")
fail("unexpected: " + " ".join(args))
"""
#: The stop, with nothing changed, that names both ways out.
STOPPED = (
    "stopped: gh's account deployer can't make o/zab-files-scratch, nor is it admin on it (its"
    " role in o: {role}). Either sign gh in as an owner of o (gh auth login), or have an owner"
    f' make it (gh repo create o/zab-files-scratch --private --add-readme --description "{KEPT}")'
    " and grant deployer Admin on it; then paste this again. Nothing was changed\n"
)
OWNER = "ok: gh's account deployer is an owner of o\n"
OFF = "ok: o/zab-files-scratch is private, and its Actions are off\n"


def run(tmp_path: Path, role: str, repo: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    """The block, its two values set, with the stand-in gh first on PATH."""
    bin_dir, state = tmp_path / "bin", tmp_path / "state"
    bin_dir.mkdir()
    state.mkdir()
    fake = FAKE_GH.format(python=sys.executable, kept=KEPT, work=WORK_README,
                          made_readme=MADE_README)  # fmt: skip
    (bin_dir / "gh").write_text(fake)
    (bin_dir / "gh").chmod(0o755)
    lines = BLOCK.split("\n")
    assert [line.split("=", 1)[0] for line in lines[:2]] == ["FILES_ORG", "SCRATCH"], lines[:2]
    script = "\n".join(["FILES_ORG=o", "SCRATCH=zab-files-scratch", *lines[2:]])
    # a GitHub Enterprise host in the deployer's shell: the block asks github.com regardless,
    # where the host pushes (Codex round 2 on #1191)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "GH_STATE": str(state), "GH_ROLE": role,
           "GH_REPO": repo, "GH_HOST": "ghe.example.org"}  # fmt: skip
    done = subprocess.run(  # noqa: S603 - the README's block, as the deployer pastes it
        [shutil.which("bash") or "bash", "-c", script], env=env, capture_output=True, text=True,
        check=False,
    )  # fmt: skip
    calls = (state / "calls").read_text().splitlines() if (state / "calls").exists() else []
    return done, calls


@pytest.mark.parametrize(
    ("role", "repo", "said"),
    [
        ("admin", "absent", OWNER + "made: o/zab-files-scratch\n" + OFF),
        ("admin", "kept", OWNER + OFF),
        ("member", "kept", "ok: gh's account deployer is admin on o/zab-files-scratch\n" + OFF),
    ],
)  # fmt: skip
def test_an_owner_makes_it_and_an_admin_of_it_uses_it(tmp_path, role, repo, said):
    """An owner of the organization makes the repository when it isn't there; an account that
    is admin on one there already, as the block makes it, uses it, never making it again. Its
    Actions go off."""
    done, calls = run(tmp_path, role, repo)
    assert (done.returncode, done.stdout) == (0, said), done.stderr
    assert any(c.startswith("repo create ") for c in calls) == (repo == "absent")
    assert "api -X PUT repos/o/zab-files-scratch/actions/permissions -F enabled=false" in calls


@pytest.mark.parametrize(
    ("role", "repo", "shown"),
    [("member", "absent", "member active"), ("member", "write", "member active"),
     ("none", "absent", "none"), ("pending", "absent", "admin pending")],
)  # fmt: skip
def test_without_either_it_stops_first_naming_both_ways_out(tmp_path, role, repo, shown):
    """#1181: a member who isn't an owner, with no repository or one they aren't admin on, an
    owner's invitation not yet taken (review of #1191, N3), or no member at all: the block stops
    before it changes anything, naming both ways out, where on Dec 4 `gh repo create` failed
    with GitHub's 403."""
    done, calls = run(tmp_path, role, repo)
    assert (done.returncode, done.stdout) == (1, STOPPED.format(role=shown)), done.stderr
    assert not any(c.startswith(("repo create", "api -X")) for c in calls), calls


@pytest.mark.parametrize(
    ("repo", "said"),
    [
        ("described", "another description, or none read; 1 branches, 0 tags and 1 commits"),
        ("commits", "1 branches, 0 tags and 2 commits"),
        ("files", "a tree other than one README.md of 1 to 200 bytes, or none read; 1 branches"),
        ("readme", "a README that holds more than its name and description, or neither, or none "
                   "read; 1 branches"),
    ],
)  # fmt: skip
def test_a_repository_there_already_that_holds_more_stops_untouched(tmp_path, repo, said):
    """The review of #1191, B1: a typo in SCRATCH can name a participant's repository, on which
    an owner is admin too. One there already that isn't as the block makes it stops before its
    Actions are turned off, its description and file names not shown."""
    done, calls = run(tmp_path, "admin", repo)
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stdout.startswith(OWNER + "stopped: o/zab-files-scratch was there already, and "
                                  "isn't as this block makes it: ")  # fmt: skip
    assert said in done.stdout, done.stdout
    assert done.stdout.endswith("it may hold someone's work. Nothing was changed in it\n")
    assert not any(c.startswith(("repo create", "api -X")) for c in calls), calls
    assert "Our group's" not in done.stdout and "lemma" not in done.stdout

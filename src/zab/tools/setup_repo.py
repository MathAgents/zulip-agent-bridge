"""`zab setup-repo OWNER/REPO [--path DIR] [--yes]`: the deploy-key flow (SPEC §13.1).

For machines without GitHub credentials (the workshop VMs): one ed25519
key per repository, an SSH host alias `github.com-<repo>` (which `workspace/git.py` recognizes,
SPEC §10.4), a clone, and a push test. No token ever touches the machine. The six steps are
functions that take a `Runner`, so tests inject a fake and a temporary HOME.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from collections.abc import Callable
from typing import TextIO

from zab.tools.common import Runner, first_line, redact, short_host, subprocess_runner

_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,99})$")

SSH_CONFIG_BLOCK = """
# zab setup-repo: deploy key for {owner}/{repo} (SPEC §13.1)
Host github.com-{repo}
    HostName github.com
    User git
    IdentityFile {key}
    IdentitiesOnly yes
    StrictHostKeyChecking accept-new
"""

#: The limits of step 5's tries of `git clone` together, and of the test push's, and of its
#: deletion: in all less than the 900 s that `provision_repos.py` gives the whole command.
CLONE_TIMEOUT_S = 600.0
PUSH_TIMEOUT_S = 120.0
#: With `--yes`, whose caller may have registered the key a moment ago, a clone or a test push that
#: GitHub refuses (`_REFUSED_RE`) is tried again, each try beginning within this of the first
#: (#1718). Where the checkout exists already, the push is the key's first use.
REFUSED_RETRY_S = 30.0
REFUSED_WAIT_S = 5.0

#: What GitHub's SSH server answers for a key it doesn't know, and for a repository that isn't
#: there or that the key may not read: the only failures that are tried again.
_REFUSED_RE = re.compile(
    r"\S+@\S+: Permission denied \(publickey\)\.|ERROR: Repository not found\."
)
#: Lines that never say why: git's first, and warnings, as ssh's on a host it meets for the first
#: time.
_NOISE_RE = re.compile(r"Cloning into |warning: ", re.IGNORECASE)
#: What git says once the other side is gone, or in the end: the cause is above it, when there is
#: one.
_AFTERMATH_RE = re.compile(
    r"fatal: (?:Could not read from remote repository|the remote end hung up|early EOF"
    r"|fetch-pack: invalid index-pack output)|error: failed to push some refs"
)
#: A cause that is marked as one: GitHub's, git's, or a rejected ref's.
_CAUSE_RE = re.compile(r"(?:remote: )?(?:ERROR|error|fatal): |! \[")
#: What GitHub says to a push with a key that may only read.
_READ_ONLY_RE = re.compile(
    r"ERROR: (?:The key you are authenticating with has been marked as read only"
    r"|Permission to \S+ denied to )"
)


def parse_repo(spec: str) -> tuple[str, str]:
    """`OWNER/REPO` → (owner, repo); both restricted to GitHub's name characters."""
    parts = spec.strip().split("/")
    if len(parts) != 2 or not all(_NAME_RE.match(p) for p in parts) or parts[1].endswith(".git"):
        raise ValueError(f"expected OWNER/REPO, got {spec!r}")
    return parts[0], parts[1]


def key_path(home: str, repo: str) -> str:
    return os.path.join(home, ".ssh", f"zab_{repo}")


def record_path(home: str) -> str:
    """Where setup-repo records the checkout it configured, for `zab preflight`."""
    return os.path.join(home, ".local", "state", "zab", "repo")


def record_checkout(home: str, path: str) -> None:
    """Remember `path` so that `zab preflight` tests the push from the right checkout."""
    target = record_path(home)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(os.path.realpath(path) + "\n")  # as git took it: `link/../x` is beside the target
    os.replace(tmp, target)


def remote_url(owner: str, repo: str) -> str:
    """The clone URL through the alias host, e.g. `git@github.com-r:o/r.git`."""
    return f"git@github.com-{repo}:{owner}/{repo}.git"


def ensure_key(run: Runner, home: str, repo: str, host: str) -> str:
    """Step 1: generate `~/.ssh/zab_<repo>` (ed25519, no passphrase) unless it exists.

    Returns the public key text.
    """
    ssh_dir = os.path.join(home, ".ssh")
    os.makedirs(ssh_dir, mode=0o700, exist_ok=True)
    os.chmod(ssh_dir, 0o700)
    key = key_path(home, repo)
    if not os.path.exists(key):
        result = run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"zab-{host}-{repo}", "-f", key],
            timeout_s=60,
        )
        if not result.ok:
            raise RuntimeError(
                f"ssh-keygen failed: {first_line(result.stderr) or result.exit_code}"
            )
    with open(key + ".pub", encoding="utf-8") as f:
        return f.read().strip()


def ensure_ssh_config(home: str, owner: str, repo: str) -> bool:
    """Step 2: add the `Host github.com-<repo>` block to `~/.ssh/config` if absent.

    Returns True when the block was added. Creates the file with mode 0600.
    """
    path = os.path.join(home, ".ssh", "config")
    existing = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            existing = f.read()
    if re.search(rf"(?m)^\s*Host\s+github\.com-{re.escape(repo)}\s*$", existing):
        return False
    block = SSH_CONFIG_BLOCK.format(owner=owner, repo=repo, key=key_path(home, repo))
    with open(path, "a", encoding="utf-8") as f:
        if existing and not existing.endswith("\n"):
            f.write("\n")
        f.write(block)
    os.chmod(path, 0o600)
    return True


def instructions(pubkey: str, owner: str, repo: str) -> str:
    """Step 3: what the participant has to paste where."""
    return (
        f"\nAdd this deploy key to https://github.com/{owner}/{repo}/settings/keys/new\n"
        f"Title: zab (anything works). Tick ☑ **Allow write access**.\n\n{pubkey}\n"
    )


def git_reason(stderr: str) -> str:
    """The line of a failed git command's stderr that says why, redacted (SPEC §11.6) and cut.

    That is the first line marked as an error, above git's closing words; else ssh's on a key file
    it can't use; else the last line above the closing words, where ssh puts its reason
    (`git@github.com: Permission denied (publickey).`); else the closing words themselves. ""
    when there is nothing but noise.
    """
    lines = [s for line in redact(stderr).splitlines() if (s := line.strip())]
    lines = [s for s in lines if not _NOISE_RE.match(s)]
    end = next((i for i, s in enumerate(lines) if _AFTERMATH_RE.match(s)), len(lines))
    above = lines[:end]
    marked = [s for s in above if _CAUSE_RE.match(s)]
    # ssh goes on with its other keys after one it can't use, so this comes second. Its `no such
    # identity: ` doesn't count: it says that of every missing file its config names for the host.
    key_file = [s for s in above if s.startswith("Load key ")]
    return first_line((marked[:1] or key_file[:1] or above[-1:] or lines[:1] or [""])[0])


def _try_git(
    run: Runner, what: str, argv: list[str], timeout_s: float, *, retry: bool, out: TextIO
) -> tuple[str, str]:
    """Run a clone or a push; `("", "")`, or why it failed and, after several tries, their count.

    With `retry`, one that GitHub refuses is tried again for a short while (`REFUSED_RETRY_S`).
    `timeout_s` is for the tries together.
    """
    began, tries = time.monotonic(), 1
    while True:
        left = timeout_s - (time.monotonic() - began)
        result = run(argv, timeout_s=left, env=_git_env())
        if result.ok:
            return "", ""
        why = git_reason(result.stderr) or f"exit {result.exit_code}"
        spent = time.monotonic() - began
        if not (retry and _REFUSED_RE.fullmatch(why) and spent + REFUSED_WAIT_S <= REFUSED_RETRY_S):
            break
        print(f"{what} refused: {why} Trying again in {REFUSED_WAIT_S:g} s", file=out, flush=True)
        time.sleep(REFUSED_WAIT_S)
        if time.monotonic() - began > REFUSED_RETRY_S:  # the wait overran
            break
        tries += 1
    return why, f"{tries} tries in {spent:.0f} s" if tries > 1 else ""


def _unfinished(path: str) -> bool:
    """Whether the `.git` at `path` has no index: a clone cut before all its files were checked
    out, which is when git writes one, or a repository to which nothing was ever added."""
    git_dir = os.path.join(path, ".git")
    return os.path.isdir(git_dir) and not os.path.exists(os.path.join(git_dir, "index"))


def clone_or_set_remote(
    run: Runner, url: str, path: str, *, retry: bool = False, out: TextIO = sys.stdout
) -> str:
    """Step 5: clone into `path`, or point an existing checkout's `origin` at the alias URL.

    With `retry`, a clone that GitHub refuses is tried again for a short while; nothing is in the
    next try's way, as git removes what a refused clone made. What git leaves when it is killed
    (the limit), or when only the checkout failed (a full disk), is never removed here: by then it
    can't be told from what someone else put there. It is an error, now and in the next run.
    Returns "cloned" or "remote set".
    """
    if os.path.isdir(os.path.join(path, ".git")):
        has_origin = run(["git", "-C", path, "remote", "get-url", "origin"], timeout_s=30).ok
        verb = "set-url" if has_origin else "add"
        result = run(["git", "-C", path, "remote", verb, "origin", url], timeout_s=30)
        if not result.ok:
            raise RuntimeError(f"git remote {verb} failed: {first_line(result.stderr)}")
        if _unfinished(path):
            raise RuntimeError(
                f"{path} has no git index (an unfinished clone, or nothing added yet): remove it, "
                "if nothing in it is needed, and run this again"
            )
        return "remote set"
    os.makedirs(os.path.dirname(os.path.realpath(path)), exist_ok=True)
    argv = ["git", "clone", "--", url, path]
    why, tries = _try_git(run, "clone", argv, CLONE_TIMEOUT_S, retry=retry, out=out)
    if not why:
        return "cloned"
    failed = f"git clone failed{f' ({tries})' if tries else ''}: {why}"
    # the advice is on a line of its own: a provisioning row quotes the first
    if _REFUSED_RE.fullmatch(why):
        failed += (
            "\nThe repository isn't there, or doesn't have the deploy key above: add the key, "
            "with “Allow write access”, then run this again."
        )
    elif _unfinished(path):
        failed += (
            f"\n{path} is left unfinished: remove it, if nothing in it is needed, and run this "
            "again."
        )
    raise RuntimeError(failed)


def verify_write_access(
    run: Runner, path: str, host: str, *, retry: bool = False, out: TextIO = sys.stdout
) -> tuple[bool, str]:
    """Step 6: push HEAD to `zab-preflight-<host>` on origin, then delete that branch.

    With `retry`, a push that GitHub refuses is tried again, as the clone is, the deletion too.
    Returns (ok, detail). The detail on failure names the fix where the reason is the key, or that
    nothing is committed yet.
    """
    branch = f"zab-preflight-{host}"
    push = ["git", "-C", path, "push", "--quiet", "origin"]
    head = f"HEAD:refs/heads/{branch}"
    why, tries = _try_git(run, "push", [*push, head], PUSH_TIMEOUT_S, retry=retry, out=out)
    if why:
        detail = f"push rejected ({why}{f'; {tries}' if tries else ''})"
        if _REFUSED_RE.fullmatch(why) or _READ_ONLY_RE.match(why):
            detail += "; re-add the deploy key with “Allow write access”"
        elif why == "error: src refspec HEAD does not match any":  # an empty repository's clone
            # pushed first: GitHub makes a repository's first branch its default, and keeps it
            detail += f"; nothing is committed in {path} yet: commit and push, then run this again"
        return False, detail
    delete = [*push, "--delete", branch]
    why, _ = _try_git(run, "push", delete, PUSH_TIMEOUT_S, retry=retry, out=out)
    if why:
        return True, f"pushed {branch}, but could not delete it: {why}"
    return True, f"pushed and deleted {branch}"


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"  # `git_reason` reads git's words, which it would translate
    return env


def setup_repo(
    spec: str,
    *,
    path: str | None = None,
    yes: bool = False,
    run: Runner = subprocess_runner,
    home: str | None = None,
    host: str | None = None,
    out: TextIO = sys.stdout,
    wait: Callable[[], None] | None = None,
) -> int:
    """All six steps (SPEC §13.1); returns the exit code."""
    owner, repo = parse_repo(spec)
    home = home or os.path.expanduser("~")
    host = host or short_host()
    path = os.path.expanduser(path) if path else os.path.join(home, "work", repo)
    pubkey = ensure_key(run, home, repo, host)
    added = ensure_ssh_config(home, owner, repo)
    print(f"key: {key_path(home, repo)}{'' if added else ' (ssh config already set up)'}", file=out)
    print(instructions(pubkey, owner, repo), file=out)
    if not yes:
        print("Press Enter once the key is added…", file=out, flush=True)
        (wait or (lambda: sys.stdin.readline()))()
    # One try after the wait for Enter: who forgot the key hears so at once, and runs this again.
    how = clone_or_set_remote(run, remote_url(owner, repo), path, retry=yes, out=out)
    record_checkout(home, path)
    print(f"{how}: {path}", file=out)
    ok, detail = verify_write_access(run, path, host, retry=yes, out=out)
    print(("write access OK: " if ok else "write access FAILED: ") + detail, file=out)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="zab setup-repo", description="Deploy-key setup for one GitHub repository."
    )
    parser.add_argument("repo", metavar="OWNER/REPO")
    parser.add_argument("--path", help="checkout directory (default ~/work/REPO)")
    parser.add_argument("--yes", action="store_true", help="do not wait for Enter")
    args = parser.parse_args(argv)
    try:
        return setup_repo(args.repo, path=args.path, yes=args.yes)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"zab setup-repo: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

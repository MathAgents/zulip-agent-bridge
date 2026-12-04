"""The checks of a signed release tag, which both hosts make as root (#993; ADMIN §1.6).

deploy.sh's `verify_tag`, made in Python: an annotated tag of a commit, whose own `tag` header is
the name asked for, signed by an SSH key of an allowed_signers file, of a release pattern, with a
`pyproject.toml` of that version. Also a release's `files_tree`, the files host's code: the
SHA-256 of `git ls-tree` of the paths its `workshop/adminserver/files-host-paths` lists, as
deploy.sh records it.

The admin server's upgrade helpers (`zab.admin.upgradehelper`) run it, and so do the files
host's update helper and its first install (`workshop/adminserver/files-host/update.py`,
`first.py`), all with the system `python3 -I -B -S`: keep its imports to the standard library
(`tests/admin/test_admin_imports.py`, `TAGCHECK_IMPORTS`). Its refusals are `TagRefused`, one
line each, with git's own words quoted (`said`); the admin server's helpers raise them as their
own `Refused`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass

#: deploy.sh's VERSION_RE: a release name, rc or not; a host's `release` narrows it.
VERSION_RE = re.compile(
    r"v(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(?:rc(0|[1-9][0-9]{0,5}))?",
    re.ASCII,
)
#: `zab.admin.config.RELEASE_PATTERNS`, which the files host doesn't import (a test holds them
#: equal): "final" takes a final release alone, "rc" release candidates too.
RELEASE_PATTERNS = {"final": r"^v\d+\.\d+\.\d+$", "rc": r"^v\d+\.\d+\.\d+(?:rc\d+)?$"}
COMMIT_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", re.ASCII)
#: ssh-keygen's word for a good signature: the principal, then the key's type and fingerprint.
GOOD = re.compile(r'Good "git" signature for (\S+) with (\S+) key (SHA256:[A-Za-z0-9+/]+)')
SIGNATURE = "\n-----BEGIN SSH SIGNATURE-----\n"
FETCHED = "refs/fetched"  # the remote's tags as last fetched; refs/tags/, the verified ones
#: The files host's code (#993): its files_tree is the SHA-256 of `git ls-tree` of these paths.
FILES_HOST_PATHS = "workshop/adminserver/files-host-paths"
#: deploy.sh's PATH_RE, a plain relative path of a list, is this pattern's segments joined by `/`.
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+-]*", re.ASCII)
GIT_SECONDS = 300
GIT = "/usr/bin/git"  # Ubuntu 24.04's, never through a PATH lookup


class TagRefused(Exception):
    """A check failed: one line, which says why."""


@dataclass(frozen=True, slots=True)
class Repo:
    """A helper's own bare repository, and the environment git runs in there: neither the
    system's nor root's configuration, no replace refs, literal pathspecs (deploy.sh's `g`)."""

    path: str
    env: dict[str, str]


@dataclass(frozen=True, slots=True)
class Tag:
    name: str
    object: str  # the tag object's ID
    commit: str
    signer: str  # the principal of allowed_signers its signature verified for
    key: str  # that key's type and fingerprint, as ssh-keygen prints them

    def line(self, what: str) -> str:
        return (
            f"{what} {self.name}: tag {self.object}, commit {self.commit}, signed by "
            f"{self.signer} with {self.key}"
        )


def said(stderr: str) -> str:
    """What a git or ssh error says, as one quoted string (JSON's quoting: no text from the
    remote makes a line of its own, or reads as anything but quoted; review of #889, N5). The
    cause stands before git's first `fatal:` line, which it keeps: over SSH, git ends every
    failure with the same advice, `Please make sure you have the correct access rights / and
    the repository exists.`, after a blank line, whatever the cause (review of #889, B1). The
    last two lines up to that `fatal:`, or of the whole when there is none."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    fatal = next((i for i, line in enumerate(lines) if line.startswith("fatal:")), None)
    kept = lines[: fatal + 1] if fatal is not None else lines
    return json.dumps(" ".join(kept[-2:])[:400], ensure_ascii=True) if kept else ""


def _verb(args: tuple[str, ...]) -> str:
    return next((a for a in args if not a.startswith("-") and "=" not in a), "?")


def git(repo: Repo, *args: str, timeout: float = GIT_SECONDS) -> str:
    """git in `repo`; its stdout, or TagRefused with its own words for why (`said`), quoted."""
    argv = [GIT, "-C", repo.path, *args]
    try:
        done = subprocess.run(  # noqa: S603 - an argument list
            argv, env=repo.env, capture_output=True, text=True, errors="replace", timeout=timeout,
            stdin=subprocess.DEVNULL, check=False,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        raise TagRefused(f"git {_verb(args)} took over {timeout:.0f} s") from None
    if done.returncode != 0:
        why = said(done.stderr) or f"exit {done.returncode}"
        raise TagRefused(f"git {_verb(args)} said {why}")
    return done.stdout


def git_bytes(repo: Repo, *args: str) -> bytes:
    """`git`, its stdout as bytes, never decoded (review of #894, B1): what is written, run,
    hashed or compared as deploy.sh reads it (a blob to install, a tag object's header, a
    `pyproject.toml`), with no newline or byte rewritten by a text mode."""
    argv = [GIT, "-C", repo.path, *args]
    try:
        done = subprocess.run(  # noqa: S603 - an argument list
            argv, env=repo.env, capture_output=True, timeout=GIT_SECONDS,
            stdin=subprocess.DEVNULL, check=False,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        raise TagRefused(f"git {_verb(args)} took over {GIT_SECONDS} s") from None
    if done.returncode != 0:
        why = said(done.stderr.decode("utf-8", "replace")) or f"exit {done.returncode}"
        raise TagRefused(f"git {_verb(args)} said {why}")
    return done.stdout


def vkey(name: str) -> tuple[int, int, int, int, int]:
    """deploy.sh's `vkey`: vX.Y.ZrcN comes before vX.Y.Z."""
    match = VERSION_RE.fullmatch(name)
    if match is None:
        raise TagRefused(f"{name}: not a release name")
    x, y, z, rc = match.groups()
    return int(x), int(y), int(z), 0 if rc is not None else 1, int(rc or 0)


def verify(
    repo: Repo, name: str, signers: str, *, release: str | None, settings: str = "admin.toml",
    where: str = FETCHED, held: str = "release_repo",
) -> Tag:  # fmt: skip
    """deploy.sh's `verify_tag`, made again: with `release` ("final" or "rc", the host's
    `settings` file's), the release asked for, which its pattern must allow; with None, said
    outright, a base, as deploy.sh checks one. Any other `release` is refused, never taken for
    a base (review of #1118, N2). Of the tag `where` holds, which `held` names for a missing
    one."""
    if release is not None and release not in RELEASE_PATTERNS:
        raise TagRefused(f"{settings}'s release is not one of {', '.join(RELEASE_PATTERNS)}")
    if not VERSION_RE.fullmatch(name):
        raise TagRefused(f"{name}: not a release name (vX.Y.Z or vX.Y.ZrcN)")
    if release is not None and not re.fullmatch(RELEASE_PATTERNS[release], name, re.ASCII):
        raise TagRefused(f'{name}: a release candidate, and {settings} has release = "{release}"')
    if not os.path.isfile(signers) or not os.path.getsize(signers):
        raise TagRefused(f"{signers}: no allowed signers")
    try:
        obj = git(repo, "rev-parse", "--verify", "--quiet", f"{where}/{name}").strip()
    except TagRefused:
        raise TagRefused(f"{name}: no such tag in {held}") from None
    if git(repo, "cat-file", "-t", obj).strip() != "tag":
        raise TagRefused(f"{name}: a lightweight tag, which has no signature")
    text = git_bytes(repo, "cat-file", "tag", obj)  # bytes, as deploy.sh reads it (#894, B1)
    header = text.split(b"\n\n", 1)[0].split(b"\n")

    def one(field_name: str) -> str:
        start = field_name.encode("ascii") + b" "
        found = [line[len(start) :] for line in header if line.startswith(start)]
        return found[0].decode("ascii", "replace") if len(found) == 1 else ""

    if one("tag") != name:
        raise TagRefused(
            f"refs/tags/{name} holds a tag object named otherwise: a renamed ref is refused"
        )
    if one("type") != "commit":
        raise TagRefused(f"{name}: not a tag of a commit")
    commit = one("object")
    if not COMMIT_RE.fullmatch(commit):
        raise TagRefused(f"{name}: no commit")
    if SIGNATURE.encode("ascii") not in text:
        raise TagRefused(f"{name}: not signed with an SSH key")
    signed = [
        "-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={signers}",
        "-c", "gpg.ssh.program=/usr/bin/ssh-keygen", "-c", "gpg.program=false",
        "-c", "gpg.x509.program=false",
    ]  # fmt: skip
    done = subprocess.run(  # noqa: S603 - an argument list
        [GIT, "-C", repo.path, *signed, "verify-tag", obj], env=repo.env,
        capture_output=True, text=True, errors="replace", timeout=GIT_SECONDS,
        stdin=subprocess.DEVNULL, check=False,
    )  # fmt: skip
    out = done.stdout + done.stderr
    good = GOOD.search(out)
    if done.returncode != 0 or good is None:
        raise TagRefused(f"{name}: not signed by a key in {signers}: {said(out)}")
    try:
        project = git_bytes(repo, "cat-file", "blob", f"{commit}:pyproject.toml")
    except TagRefused:
        raise TagRefused(f"{name}: no pyproject.toml") from None
    if f'\nversion = "{name[1:]}"\n'.encode("ascii") not in b"\n" + project + b"\n":
        raise TagRefused(f"{name}: pyproject.toml has another version")
    return Tag(name, obj, commit, good.group(1), f"{good.group(2)} key {good.group(3)}")


def files_tree(repo: Repo, commit: str, paths: tuple[str, ...]) -> str:
    """deploy.sh's `files_tree` of `commit` (#993): the SHA-256 of `git ls-tree` of `paths`, as
    git prints it (a path `commit` lacks adds no line)."""
    listed = git_bytes(repo, "ls-tree", "-r", "--full-tree", commit, "--", *paths)
    return hashlib.sha256(listed).hexdigest()


def files_host_paths(repo: Repo, release: Tag) -> tuple[str, ...]:
    """The release's `files-host-paths`, as deploy.sh's `list_paths` reads it: plain relative
    paths of the release, each there; TagRefused, with why, where deploy.sh would refuse it."""
    try:
        data = git_bytes(repo, "cat-file", "blob", f"{release.commit}:{FILES_HOST_PATHS}")
    except TagRefused:
        raise TagRefused(f"{release.name} has no {FILES_HOST_PATHS}") from None
    paths = []
    for line in data.decode("ascii", "replace").split("\n"):
        if not line or line.startswith("#"):
            continue
        if not all(_SEGMENT.fullmatch(part) for part in line.split("/")):
            raise TagRefused(
                f"its files-host-paths holds {json.dumps(line[:80])}, not a plain path"
            )
        try:
            git(repo, "cat-file", "-e", f"{release.commit}:{line}")
        except TagRefused:
            raise TagRefused(
                f"its files-host-paths names {line}, which {release.name} lacks"
            ) from None
        paths.append(line)
    if not paths:
        raise TagRefused("its files-host-paths lists no path")
    return tuple(paths)

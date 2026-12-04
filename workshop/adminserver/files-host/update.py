"""The files host's update helper (#993; the design's §2 to §4), root's, from the running
release's copy, as the admin server's root helpers run:
`/usr/bin/python3 -I -B -S /opt/zab-files/workshop/adminserver/files-host/update.py`, the
standard library and that release's `src/` alone (`zab.admin.tagcheck`). It never runs a file
of `workshop/files`, apt, or anything of Caddy's.

Helper I (the design's §8, slice 2), here: one request taken and checked, the release it names
fetched and verified, and that release's files staged into `/opt/zab-files.new`. Helper II
(`staged.py`): the staged checks, the venv, the import and render check, and the staged server
with the selftest, the gone check and a share's round trip. Helper III (`switch.py`): the
recovery of a cut switch or rollback at every run, the switch, the checks after it, the
rollback by itself, the record and `status.json`. Its sibling modules come
from this file's own directory, `host.py` holding the paths and the door to the host. On a host
whose running release has no helper, the bootstrap runs `first.py`, which installs this release
with no request, through `install` here (#1139).

**The request**, which the admin server serves at `update.toml`'s `request` URL:
`{"version": 1, "host": <this host>, "plan": "P-n", "nonce": <32 hex>, "release": "vX.Y.Z",
"commit": <the release's>, "files_tree": <64 hex>, "expires": "YYYY-MM-DDTHH:MM:SSZ"}`. It holds
no secret, and nothing in it is trusted but what the checks bound: a compromised admin server
can have this host install only a release signed by a key of its own `allowed_signers`, of its
`release` pattern, and newer than the one it runs (the design's §1).

**The request's URL** must be https (`update.toml`'s `allow_http_request = true` takes plain
http, on an `rc` test host alone); it is read with no proxy or redirect, at most 4096 bytes, within
30 s in all. **One run at a time:** a run holds `state/lock` throughout, and one that finds it
held does nothing.

**The checks**, in order, each a refusal that says why:
1. the request's shape: exactly those keys, each by its pattern;
2. `host`, this host's (`update.toml`'s);
3. once per plan and nonce: a request taken before is never acted on again (`taken.jsonl`,
   a half line a crash left closed before the next record, and counted when it names the nonce);
4. `expires`, not past and at most `TTL` ahead;
5. `release`: of `update.toml`'s `release` pattern, and newer than the running release, which
   its `src/zab/__init__.py` names (the hand update stages it, README step 3);
6. the fetch of that one tag from `update.toml`'s `repo`, the public repository, over HTTPS and
   anonymously (no credential helper, prompt or redirect), as the admin server's plan helper
   fetches a public one (`upgradehelper.fetch`), into this helper's own repository;
7. the tag (`tagcheck.verify`): signed by a key of `/etc/zab-files/allowed_signers`, which a
   deployer installs by hand and no release changes; its own name; the pattern; its
   `pyproject.toml`'s version;
8. its commit, the request's; its `files_tree`, by its own `files-host-paths`, the request's.

**The staging:** `git archive` of those paths and `src/zab/__init__.py`, as the hand update
stages them, extracted with tarfile's `data` filter (no link out, no device, no owner, no
setuid) into `/opt/zab-files.new`, then `REVISION`, the commit, as README step 3 writes it; its
`src/zab/__init__.py` must name the tag, the next run's baseline. A leftover `.new` is removed
first, and a refused staging removes its own. With no `/opt/zab-files` (a switch cut between its
renames) it refuses, and leaves both directories to the recovery (Helper III).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import fcntl
import http.client
import io
import json
import os
import re
import shutil
import signal
import sys
import tarfile
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

#: The unit's command (slice 5 installs it, `ExecStart=/usr/bin/python3 -I -B -S -c LAUNCHER
#: /opt`): this file from `/opt/zab-files`, or, when a switch or rollback was cut between its
#: renames and that directory is missing, from `/opt/zab-files.old`, whose recovery puts it back
#: (#1121's Codex review, round 3). It holds no path but its argument's.
LAUNCHER = (
    "import os, runpy, sys; opt = sys.argv.pop(1); "
    "tree = opt + '/zab-files' if os.path.isdir(opt + '/zab-files') else opt + '/zab-files.old'; "
    "runpy.run_path(tree + '/workshop/adminserver/files-host/update.py', run_name='__main__')"
)
#: The release this file is in: its `src/` holds the tag checks.
HERE = os.path.dirname(os.path.realpath(__file__))
RELEASE = os.path.realpath(os.path.join(HERE, *[".."] * 3))
sys.path += [os.path.join(RELEASE, "src"), HERE]
import staged  # noqa: E402 - the helper's own modules, from its directory
import switch  # noqa: E402
from host import Paths, Refused, System, _NoRedirect  # noqa: E402

from zab.admin import tagcheck  # noqa: E402 - from the release's src/, never a site path

TTL = datetime.timedelta(minutes=30)  # a request is acted on within 30 minutes (design §1)
REQUEST_BYTES, REQUEST_SECONDS = 4096, 30
VERSION_FILE = "src/zab/__init__.py"  # staged, not in files_tree: the version string alone
#: `git archive`'s attributes, all off, as deploy.sh's server repository has them.
ATTRIBUTES = "* -export-subst -export-ignore -ident -text -eol -filter -working-tree-encoding\n"
KEYS = {"version", "host", "plan", "nonce", "release", "commit", "files_tree", "expires"}
_PLAN = re.compile(r"P-[1-9][0-9]{0,8}", re.ASCII)
_NONCE = re.compile(r"[0-9a-f]{32}", re.ASCII)
_SHA256 = re.compile(r"[0-9a-f]{64}", re.ASCII)
_EXPIRES = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", re.ASCII)
_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", re.ASCII)
_REPO = re.compile(r"https://github\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}\.git", re.ASCII)
_URL = re.compile(
    r"https?://[A-Za-z0-9.-]{1,253}(?::[0-9]{1,5})?/[A-Za-z0-9._~/-]{0,200}", re.ASCII
)
#: update.toml's keys; `allow_http_request`, true on a test files host alone, lets `request` be
#: plain http (the rig's test host has no DNS name). Production's is https, the admin server's
#: Caddy (review of #1119, N6): over http, a network attacker could forge requests.
SETTINGS_KEYS = {"host", "release", "repo", "request", "scratch"}
TEST_ONLY_KEY = "allow_http_request"
#: selftest.py's rule for the scratch repository's name, without its organization.
_SCRATCH = re.compile(r"(?!\.{1,2}$)[a-zA-Z0-9_.-]{1,100}", re.ASCII)
_VERSION = re.compile(r'^__version__ = "([^"\n]{1,40})"$', re.ASCII | re.MULTILINE)


class Replayed(Refused):
    """A request taken before: its outcome was said then, and it is not acted on again."""


@dataclass(frozen=True, slots=True)
class Settings:
    """`update.toml`: this host's name, its `release` pattern ("final" or "rc"), the public
    repository it fetches releases from, the URL of the admin server's request, and the scratch
    repository of the organization the selftest and the share probe push to, by its name."""

    host: str
    release: str
    repo: str
    request: str
    scratch: str


@dataclass(frozen=True, slots=True)
class Request:
    host: str
    plan: str
    nonce: str
    release: str
    commit: str
    files_tree: str
    expires: datetime.datetime


def is_host(name: str) -> bool:
    return 0 < len(name) <= 253 and all(_LABEL.fullmatch(part) for part in name.split("."))


def settings(paths: Paths) -> Settings:
    path = f"{paths.etc}/update.toml"
    try:
        with open(path, "rb") as f:
            found = tomllib.load(f)
    except OSError as exc:
        raise Refused(f"{path}: {exc.strerror}") from None
    except tomllib.TOMLDecodeError as exc:
        raise Refused(f"{path}: not TOML: {exc}") from None
    if not SETTINGS_KEYS <= set(found) <= SETTINGS_KEYS | {TEST_ONLY_KEY}:
        raise Refused(f"{path}: its keys are not host, release, repo, request and scratch")
    allow_http = found.pop(TEST_ONLY_KEY, False)
    if type(allow_http) is not bool:
        raise Refused(f"{path}: its {TEST_ONLY_KEY} is not true or false")
    values = Settings(**{k: v if isinstance(v, str) else "" for k, v in found.items()})
    if not allow_http and not values.request.startswith("https://"):
        raise Refused(f"{path}: its request is not https (only a test host takes http)")
    if allow_http and values.release != "rc":  # a test host's alone (#1119's review 2, N3)
        raise Refused(f'{path}: {TEST_ONLY_KEY} goes with release = "rc" alone')
    checks = [
        ("host", is_host(values.host)), ("release", values.release in tagcheck.RELEASE_PATTERNS),
        ("repo", _REPO.fullmatch(values.repo)), ("request", _URL.fullmatch(values.request)),
        ("scratch", _SCRATCH.fullmatch(values.scratch)),
    ]  # fmt: skip
    for name, ok in checks:
        if not ok:
            raise Refused(f"{path}: its {name} is not one")
    return values


def parse(data: bytes) -> Request:
    """The request, checked for shape: every value by its pattern, nothing else read."""
    try:
        found = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Refused("the request is not JSON") from None
    if not isinstance(found, dict) or set(found) != KEYS:
        raise Refused(f"the request's keys are not {', '.join(sorted(KEYS))}")
    if type(found["version"]) is not int or found["version"] != 1:  # not `true`, not 1.0
        raise Refused("the request is not version 1")
    patterns = [
        ("plan", _PLAN.fullmatch), ("nonce", _NONCE.fullmatch), ("host", is_host),
        ("release", tagcheck.VERSION_RE.fullmatch), ("commit", tagcheck.COMMIT_RE.fullmatch),
        ("files_tree", _SHA256.fullmatch), ("expires", _EXPIRES.fullmatch),
    ]  # fmt: skip
    for name, ok in patterns:
        if not isinstance(found[name], str) or not ok(found[name]):
            raise Refused(f"the request's {name} is not one")
    try:
        when = datetime.datetime.strptime(found["expires"], "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise Refused("the request's expires is not one") from None
    values = [found[k] for k in ("host", "plan", "nonce", "release", "commit", "files_tree")]
    return Request(*values, when.replace(tzinfo=datetime.UTC))


def taken(paths: Paths, request: Request) -> bool:
    """Whether a request of this plan and nonce was taken before (`take`)."""
    try:
        with open(f"{paths.state}/taken.jsonl", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return False
    for line in lines:
        try:
            found = json.loads(line)
        except ValueError:  # a torn record (review of #1119, N2): this request's, if it names it
            if request.nonce in line:
                return True
            continue
        if isinstance(found, dict) and (found.get("plan"), found.get("nonce")) == (
            request.plan,
            request.nonce,
        ):
            return True
    return False


def take(paths: Paths, request: Request, now: datetime.datetime) -> None:
    """The request's plan and nonce, recorded before anything is acted on: never twice."""
    line = {"ts": f"{now:%Y-%m-%dT%H:%M:%SZ}", "plan": request.plan, "nonce": request.nonce}
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(f"{paths.state}/taken.jsonl", flags, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        size = os.fstat(fd).st_size
        torn = size and os.pread(fd, 1, size - 1) != b"\n"  # a crash's half line: never joined
        f.write(("\n" if torn else "") + json.dumps(line) + "\n")
        f.flush()
        os.fsync(f.fileno())


def running(paths: Paths) -> str:
    """The running release's name, as its `src/zab/__init__.py` says it."""
    if not os.path.isdir(paths.running):
        raise Refused(
            f"{paths.running} is missing: a switch or rollback was cut between its renames, which "
            "the recovery finishes; nothing was staged"
        )
    return version_of(paths.running)


def version_of(tree: str) -> str:
    """The release a tree is, as its `src/zab/__init__.py` names it."""
    try:
        with open(f"{tree}/{VERSION_FILE}", encoding="utf-8") as f:
            found = _VERSION.search(f.read())
    except (OSError, UnicodeDecodeError):
        found = None
    name = f"v{found.group(1)}" if found else ""
    if not tagcheck.VERSION_RE.fullmatch(name):
        raise Refused(f"{tree}/{VERSION_FILE} names no release")
    return name


def repository(paths: Paths, work: str) -> tagcheck.Repo:
    """The helper's bare repository, root's alone, with `git archive`'s attributes all off; git
    with neither the system's nor root's configuration, its HOME in this run's directory."""
    shutil.rmtree(work, ignore_errors=True)
    for path in (work, f"{work}/home", f"{work}/temp"):
        os.makedirs(path, mode=0o700)
    env = {
        "PATH": "/usr/bin:/bin", "HOME": f"{work}/home", "LANG": "C.UTF-8", "LC_ALL": "C",
        "TMPDIR": f"{work}/temp", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_NO_REPLACE_OBJECTS": "1", "GIT_LITERAL_PATHSPECS": "1", "GIT_TERMINAL_PROMPT": "0",
    }  # fmt: skip
    repo = tagcheck.Repo(f"{paths.state}/repo.git", env)
    if not os.path.isdir(repo.path):
        tagcheck.git(
            tagcheck.Repo(paths.state, env), "init", "-q", "--bare", "--template=", repo.path
        )
    os.chmod(repo.path, 0o700)
    os.makedirs(f"{repo.path}/info", mode=0o700, exist_ok=True)
    with open(f"{repo.path}/info/attributes", "w", encoding="ascii") as f:
        f.write(ATTRIBUTES)
    return repo


def fetch(paths: Paths, config: Settings, repo: tagcheck.Repo, name: str) -> None:
    """That one tag, into `refs/fetched/`, forced: the remote's as it is now."""
    url, protocol = (paths.fetch_url, "file") if paths.fetch_url else (config.repo, "https")
    setting = ["-c", "fetch.fsckObjects=true", "-c", "transfer.fsckObjects=true"]
    setting += ["-c", "protocol.allow=never", "-c", f"protocol.{protocol}.allow=always"]
    setting += ["-c", "credential.helper=", "-c", "http.followRedirects=false"]
    setting += ["-c", "http.sslVerify=true"]
    flags = ["--quiet", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules"]
    spec = f"+refs/tags/{name}:{tagcheck.FETCHED}/{name}"
    try:
        tagcheck.git(repo, *setting, "fetch", *flags, url, spec)
    except tagcheck.TagRefused as exc:
        raise Refused(f"the fetch of {name} from {url} failed: {exc}") from None


def stage(paths: Paths, repo: tagcheck.Repo, tag: tagcheck.Tag, listed: tuple[str, ...]) -> None:
    """The release's files into `/opt/zab-files.new` (module doc, the staging)."""
    if os.path.islink(paths.staged) or os.path.isfile(paths.staged):
        os.unlink(paths.staged)
    shutil.rmtree(paths.staged, ignore_errors=True)
    data = tagcheck.git_bytes(
        repo, "archive", "--format=tar", tag.commit, "--", *listed, VERSION_FILE
    )
    os.mkdir(paths.staged, 0o755)
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
            tar.extractall(paths.staged, filter="data")
    except tarfile.FilterError as exc:  # a link out, a device, an absolute path (review, N4)
        shutil.rmtree(paths.staged, ignore_errors=True)
        raise Refused(
            f"{tag.name} holds what the data filter refuses: {type(exc).__name__}"
        ) from None

    # The data filter sets each file's mode (0644, or 0755 for an executable) but leaves a
    # directory's to the umask, which the unit's UMask=0077 makes 0700: zab-files reads the code,
    # so every directory, the top one too, is 0755 whatever the umask (#1119's review). os.walk
    # descends into no link, so each directory it yields is a real one, never a link's target.
    def unlisted(exc: OSError) -> None:  # never a directory skipped, left 0700 (review, N8)
        raise exc

    for top, _dirs, _files in os.walk(paths.staged, onerror=unlisted):
        os.chmod(top, 0o755)  # noqa: S103 - the code zab-files runs
    fd = os.open(f"{paths.staged}/REVISION", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        os.fchmod(f.fileno(), 0o644)
        f.write(tag.commit + "\n")
    fd = os.open(f"{paths.staged}/FILES_TREE", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "w", encoding="ascii") as f:  # the status's, once it runs (Helper III)
        os.fchmod(f.fileno(), 0o644)
        f.write(tagcheck.files_tree(repo, tag.commit, listed) + "\n")
    # the next run's "newer than" baseline is this file's version (review of #1119, N7)
    try:
        staged = version_of(paths.staged)
    except Refused:
        staged = ""
    if staged != tag.name:
        shutil.rmtree(paths.staged, ignore_errors=True)
        raise Refused(f"{tag.name}'s {VERSION_FILE} names {staged or 'no release'}, not {tag.name}")


def check(
    paths: Paths, system: System, config: Settings, request: Request, now: datetime.datetime
) -> dict:
    """Checks 3 to 8, the staging, the staged checks and the switch (module doc), once the
    request is this host's; each phase said in the status as it starts."""
    if taken(paths, request):
        raise Replayed(f"{request.plan} with that nonce was taken before: a request acts once")
    take(paths, request, now)

    def phase(name: str) -> None:
        report(paths, system, request.plan, name)

    def named(tag: tagcheck.Tag, tree: str) -> None:  # check 8
        if tag.commit != request.commit:
            raise Refused(f"{tag.name} is commit {tag.commit}, not the request's {request.commit}")
        if tree != request.files_tree:
            raise Refused(
                f"{tag.name}'s files_tree is {tree}, not the request's {request.files_tree}"
            )

    phase("checking the request")
    expires = f"{request.expires:%Y-%m-%dT%H:%M:%SZ}"
    if request.expires < now:
        raise Refused(f"the request expired at {expires}")
    if request.expires > now + TTL:
        raise Refused(f"the request expires at {expires}, more than 30 minutes ahead")
    return install(paths, system, config, request.release, phase, named)


def install(
    paths: Paths, system: System, config: Settings, release: str,
    phase: Callable[[str], None], named: Callable[[tagcheck.Tag, str], None],
) -> dict:  # fmt: skip
    """Checks 5 to 8, the staging, the staged checks and the switch (module doc), of `release`:
    a request's (`check`), or, with no request, a first install's (`first.py`). `phase` says each
    phase as it starts; `named` is check 8, which refuses a verified tag, with its files_tree,
    that is not the one asked for."""
    kind = config.release  # before the fetch; tagcheck.verify checks it again
    if not re.fullmatch(tagcheck.RELEASE_PATTERNS[kind], release, re.ASCII):
        raise Refused(f'{release}: a release candidate, and update.toml has release = "{kind}"')
    now_running = running(paths)
    if tagcheck.vkey(release) <= tagcheck.vkey(now_running):
        raise Refused(f"{release} is not newer than {now_running}, which runs")
    repo, tag, listed, tree = verified(paths, config, release)
    named(tag, tree)
    phase("staging")
    stage(paths, repo, tag, listed)
    phase("testing the staged release")
    staged.check(paths, system, config.scratch, RELEASE)
    phase("switching")
    done = switch.update(paths, system, (config.scratch, RELEASE), config.host, phase)
    return {"release": tag.name, "commit": tag.commit, "files_tree": tree, "from": now_running,
            "signer": tag.signer, **done}  # fmt: skip


def verified(
    paths: Paths, config: Settings, release: str
) -> tuple[tagcheck.Repo, tagcheck.Tag, tuple[str, ...], str]:
    """Checks 6 and 7 (module doc): `release`'s tag, fetched into the helper's repository and
    verified; with that repository, the release's files-host-paths and its files_tree."""
    repo = repository(paths, f"{paths.state}/work")
    fetch(paths, config, repo, release)
    signers = f"{paths.etc}/allowed_signers"
    held = paths.fetch_url or config.repo
    tag = tagcheck.verify(repo, release, signers, release=config.release,
                          settings="update.toml", held=held)  # fmt: skip
    listed = tagcheck.files_host_paths(repo, tag)
    return repo, tag, listed, tagcheck.files_tree(repo, tag.commit, listed)


def report(paths: Paths, system: System, plan: str, phase: str) -> None:
    """The status (switch.status), with what runs now."""
    try:
        version = version_of(paths.running)
    except Refused:
        version = ""
    when = switch.stamp(datetime.datetime.fromtimestamp(system.now(), datetime.UTC))
    switch.status(paths, switch.running_facts(paths, version), plan, phase, when)


@contextlib.contextmanager
def locked(paths: Paths) -> Iterator[None]:
    """The helper's lock (`state/lock`), held for a whole run, never waited for: a run by hand
    beside the timer's can't take a request or touch `.new` under it (review of #1119, N1)."""
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(f"{paths.state}/lock", flags, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("another run of the helper holds its lock: nothing was done") from None
        yield
    finally:
        os.close(fd)


def run(
    paths: Paths,
    config: Settings,
    data: bytes,
    now: datetime.datetime,
    system: System | None = None,
) -> dict[str, Any]:
    """One request: its outcome, `ok` and a `message`; never an exception."""
    system = system or System(paths)
    named: dict[str, Any] = {}
    try:
        with locked(paths):
            outcome = _run(paths, system, config, data, now, named)  # names it in `named`
            if "plan" in named and not outcome.get("replayed"):
                finish(paths, system, named, outcome, now)
        return {**named, **outcome}
    except Refused as exc:
        return {**named, "ok": False, "message": str(exc)}
    except OSError as exc:  # the lock: no state directory, a link (#1119's review 2, B1)
        return {**named, "ok": False, "message": f"{exc.filename or 'a file'}: {exc.strerror}"}
    except Exception as exc:  # never without an outcome
        return {**named, "ok": False, "message": f"internal error: {type(exc).__name__}"}


def _run(
    paths: Paths, system: System, config: Settings, data: bytes, now: datetime.datetime,
    named: dict[str, Any],
) -> dict[str, Any]:  # fmt: skip
    def act() -> dict[str, Any]:
        if settle(paths, system, now):  # step 1, whatever the request
            # This run's code may be the directory just renamed: the next run, from the
            # release that runs now, takes the request, which stays untaken (Codex, round 3).
            raise Refused("recovered first (above): the next run takes the request")
        request = parse(data)
        named.update(plan=request.plan, nonce=request.nonce)
        if request.host != config.host:
            raise Refused(f"the request is for {request.host}, not this host, {config.host}")
        return check(paths, system, config, request, now)

    return outcome_of(act)


def outcome_of(act: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """What `act` returns, or what it raised, as an outcome: never an exception."""
    try:
        return act()
    except (Refused, tagcheck.TagRefused) as exc:
        outcome = {"ok": False, "message": str(exc)}
        outcome["phase"] = "broken" if isinstance(exc, switch.Broken) else "refused"
        if isinstance(exc, Replayed):
            outcome["replayed"] = True
    except OSError as exc:
        outcome = {"ok": False, "message": f"{exc.filename or 'a file'}: {exc.strerror}"}
    except Exception as exc:  # never without an outcome (the admin server's helpers' rule)
        outcome = {"ok": False, "message": f"internal error: {type(exc).__name__}"}
    return outcome


def finish(
    paths: Paths, system: System, named: dict[str, Any], outcome: dict[str, Any],
    now: datetime.datetime,
) -> None:  # fmt: skip
    """The run's last phase in the status, and its line in the record (switch.record), whose
    `ts` is `now`, the second the run began: an install's end is minutes after it, and the
    status's `updated` says when."""
    outcome.setdefault("phase", "refused")
    report(paths, system, named["plan"], outcome["phase"])
    keys = ("release", "from", "commit", "files_tree", "phase", "first_checks")
    line = {"ts": switch.stamp(now), **named, **{k: outcome.get(k, "") for k in keys}}
    switch.record(paths, {**line, "message": outcome["message"][:600]})


def ready(paths: Paths, system: System) -> None:
    """With no request, or none read (the admin server doesn't answer: `main`), and no status
    yet (a host just bootstrapped): the status, `ready`, with
    what runs, so that the admin server can tell a host with the helper from one without (the
    design's §5: the plan refuses a host that "has no helper yet"). Checked and written under
    the lock, so that it never takes a run's outcome's place (#1123's review, N1)."""
    try:
        with locked(paths):
            if not os.path.exists(f"{paths.state}/status/status.json"):
                report(paths, system, "", "ready")
    except (Refused, OSError):  # another run holds the lock: it says its own
        pass


def recover(paths: Paths, system: System) -> str:
    """With no request: the recovery alone (step 1), under the lock."""
    with locked(paths):
        return settle(paths, system, datetime.datetime.now(datetime.UTC))


def settle(paths: Paths, system: System, now: datetime.datetime) -> str:
    """Step 1, recovery, and the outcome of a run that died, said before any request: its plan's
    request is a replay from now on, which says nothing (#1121's Codex review, round 2). A cut
    switch or rollback put right is `rolled back: cut`; a run that died in another phase is
    `interrupted`, its plan the one the status names. What was said, or ""."""
    plan, was = switch.last(paths)
    try:
        if os.path.lexists(f"{paths.runtime_units}/{staged.STAGED}.service"):
            # a run killed during its staged checks left the staged server (#1120's review,
            # N5): under the lock, no run uses it; it goes, its cache and store emptied
            staged.stop(paths, system)
            print("zab-files-update: a staged server left by a run before was removed",
                  file=sys.stderr)  # fmt: skip
        phase, said = switch.recover(paths, system)
        if not phase and was == "broken":  # #1124's re-review, M1: never broken for good
            # nothing to put right: /opt/zab-files is there, with no marker (a double failure
            # that ended whole, as a put-back that worked whose marker's fsync failed)
            switch.started(system)
            switch.check_service(system, staged.organization(paths))  # #1125's re-review, N1
            phase, said = "ready", "the directories are whole, and zab-files passed its checks"
    except Exception as exc:  # broken, an OSError included (#1121's review, B2), said once
        why = str(exc) if isinstance(exc, Refused) else f"{type(exc).__name__}: {exc}"
        if was != "broken":  # not a record a run while it stays so (review, N7)
            report(paths, system, plan, "broken")
            switch.record(paths, {"ts": switch.stamp(now), "plan": plan, "phase": "broken",
                                  "message": why[:600]})  # fmt: skip
        raise switch.Broken(why) from None
    if not phase and was == switch.CHECKED:  # cut in the first checks' wait (review, N4)
        phase, said = "done", "switched and checked; the run ended before its first checks"
    if not phase and was in switch.IN_PROGRESS:
        phase, said = "interrupted", f"the run before died while {was}"
    if not phase:
        return ""
    print(f"zab-files-update: {plan or 'no plan'}: {said}", file=sys.stderr)
    report(paths, system, plan, phase)
    switch.record(paths, {"ts": switch.stamp(now), "plan": plan, "phase": phase, "message": said})
    return said


class _Deadline(Exception):
    pass


def _expired(signum: int, frame: Any) -> None:
    raise _Deadline


def read_request(url: str) -> bytes | None:
    """The admin server's request, at most REQUEST_BYTES; None when it serves none (404). No
    proxy and no redirect: that server, or nothing. Within REQUEST_SECONDS in all, whatever the
    server does (SIGALRM: a timeout bounds each socket read alone), and with fixed words for a
    malformed answer, never the server's (review of #1119, N5)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    # Whatever alarm was set before (a test runner's) is put back as it was, less the time
    # spent, and none is left armed (#1119's review 2, N2).
    started = time.monotonic()
    previous = signal.signal(signal.SIGALRM, _expired)
    before, _interval = signal.setitimer(signal.ITIMER_REAL, REQUEST_SECONDS)
    try:
        try:
            with opener.open(url, timeout=REQUEST_SECONDS) as answer:
                data = answer.read(REQUEST_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise Refused(f"the request's URL answered {exc.code}") from None
        except http.client.HTTPException:
            raise Refused("the request's URL answered malformed HTTP") from None
        except (urllib.error.URLError, OSError) as exc:
            why = getattr(exc, "reason", None) or exc  # this host's own error, never remote text
            said = getattr(why, "strerror", None) or type(why).__name__
            raise Refused(f"the request's URL can't be read: {said}") from None
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
    except _Deadline:  # wherever it fired, an except clause included (review 2, N4)
        raise Refused(f"the request's URL took over {REQUEST_SECONDS} s") from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        if before:
            signal.setitimer(signal.ITIMER_REAL, max(before - (time.monotonic() - started), 1e-3))
    if len(data) > REQUEST_BYTES:
        raise Refused(f"the request is over {REQUEST_BYTES} bytes")
    return data


def main(argv: list[str] | None = None) -> int:
    """The helper's unit, as root: 0 when no request was served or it passed, 1 otherwise."""
    argparse.ArgumentParser(prog="zab-files-update").parse_args(argv)
    paths = Paths()
    try:  # step 1 first, whether or not the admin server answers
        said = recover(paths, System(paths))
    except Refused as exc:  # broken, or another run holds the lock
        print(f"zab-files-update: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:  # the lock: no state directory, a link (#1121's review, B2)
        print(f"zab-files-update: {exc.filename or 'a file'}: {exc.strerror}", file=sys.stderr)
        return 1
    if said:  # settle printed it; this code may be the renamed directory's: the next run goes on
        return 0
    try:
        config = settings(paths)
    except Refused as exc:
        print(f"zab-files-update: {exc}", file=sys.stderr)
        return 1
    try:
        data = read_request(config.request)
    except Refused as exc:  # no request read: a host just bootstrapped is still ready (#1124)
        print(f"zab-files-update: {exc}", file=sys.stderr)
        ready(paths, System(paths))
        return 1
    if data is None:
        ready(paths, System(paths))
        return 0
    found = run(paths, config, data, datetime.datetime.now(datetime.UTC))
    if found.get("replayed"):  # served until the admin server withdraws it: said once, at first
        return 0
    where = found.get("plan", "unread")
    print(f"zab-files-update: {where}: {found['message']}", file=sys.stderr)
    for line in found.get("first_checks", []):  # the service's own, 5½ minutes on (README 7)
        print(f"zab-files-update: {where}: first check: {line}", file=sys.stderr)
    return 0 if found["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

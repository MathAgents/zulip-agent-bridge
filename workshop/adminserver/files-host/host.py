"""The files host as the update helper sees it (#993): where it reads and writes, and how it runs
commands, reads its journal and asks its servers, root's (`update.py`'s module doc).

`System` is the one door to the host: the staged checks, the switch and the rollback run every
command, systemctl and journalctl call and HTTP request through it, so that the offline tests
stand a fake host in its place (tests/workshop/test_adminserver_files_update.py). Under a
`Paths.prefix` (the tests'), nothing changes user: deploy.sh's ZAB_DEPLOY_PREFIX rule.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, BinaryIO

TAIL = 6  # the lines of a failed command's output a refusal quotes
_INVOCATION = re.compile(r"[0-9a-f]{32}", re.ASCII)  # systemd's InvocationID


class Refused(Exception):
    """The request is not acted on, or a check failed: one line, which says why."""


@dataclass(frozen=True, slots=True)
class Paths:
    """Where the helper reads and writes. The tests pass a `prefix` that stands for `/`, a local
    repository to fetch from (`fetch_url`, over git's `file` transport) in place of `repo`, one
    to push the share probe to (`push_url`) in place of the scratch repository on GitHub, the
    Python that makes the venv, and pip's index (`pip_args`: a directory of wheels)."""

    prefix: str = ""
    fetch_url: str = ""
    push_url: str = ""
    python: str = "/usr/bin/python3"  # Ubuntu 24.04's, with python3-venv (README step 2)
    pip_args: tuple[str, ...] = ()

    @property
    def etc(self) -> str:  # update.toml, allowed_signers, the selftest's key: installed by hand
        return f"{self.prefix}/etc/zab-files"

    @property
    def running(self) -> str:  # the release that runs
        return f"{self.prefix}/opt/zab-files"

    @property
    def staged(self) -> str:  # the release staged beside it
        return f"{self.prefix}/opt/zab-files.new"

    @property
    def old(self) -> str:  # the release before the running one, for a rollback
        return f"{self.prefix}/opt/zab-files.old"

    @property
    def failed(self) -> str:  # the release a rollback took out
        return f"{self.prefix}/opt/zab-files.failed"

    @property
    def state(self) -> str:  # root 0711 (the unit's StateDirectoryMode): status/ alone is read
        return f"{self.prefix}/var/lib/zab-files-update"

    @property
    def units(self) -> str:  # the service's unit
        return f"{self.prefix}/etc/systemd/system"

    @property
    def runtime_units(self) -> str:  # the staged server's, which a reboot clears
        return f"{self.prefix}/run/systemd/system"

    @property
    def staged_cache(self) -> str:
        return f"{self.prefix}/var/cache/zab-files-staged"

    @property
    def staged_shares(self) -> str:
        return f"{self.prefix}/var/lib/zab-files-staged"


def tail(text: str) -> str:
    """A command's last lines, as one quoted string: nothing it printed makes a line of its own."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return json.dumps(" / ".join(lines[-TAIL:])[:600], ensure_ascii=True)


@dataclass(frozen=True, slots=True)
class System:
    """The host's commands, journal and loopback HTTP (module doc)."""

    paths: Paths
    systemctl_path: str = "/usr/bin/systemctl"
    journalctl_path: str = "/usr/bin/journalctl"

    def run(
        self, argv: list[str], what: str, *, user: str = "", env: dict[str, str] | None = None,
        cwd: str = "/", timeout: float = 300, umask: int = -1,
    ) -> str:  # fmt: skip
        """`argv`, as `user` (root's otherwise; anyone under a prefix), with only `env` and a
        fixed PATH, and `umask` when one is given; its output, or Refused naming `what` with its
        last lines."""
        full = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", **(env or {})}
        who: dict[str, Any] = {}
        if user and not self.paths.prefix:
            who = {"user": user, "group": user, "extra_groups": []}
        try:
            done = subprocess.run(  # noqa: S603 - an argument list
                argv, env=full, cwd=cwd, umask=umask, capture_output=True, text=True,
                errors="replace",
                timeout=timeout, stdin=subprocess.DEVNULL, check=False, **who,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            raise Refused(f"{what} took over {timeout:.0f} s") from None
        except OSError as exc:
            raise Refused(f"{what} didn't start: {exc.strerror}") from None
        if done.returncode != 0:
            raise Refused(
                f"{what} failed (exit {done.returncode}): {tail(done.stdout + done.stderr)}"
            )
        return done.stdout

    def spawn(self, argv: list[str], output: BinaryIO) -> subprocess.Popen[bytes]:
        """`argv` started, with only a fixed PATH, its output into `output`, and not waited for:
        a first install's `systemd-run --wait`, which its launcher polls (first.py, #1148)."""
        return subprocess.Popen(  # noqa: S603 - an argument list
            argv, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, cwd="/",
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        )  # fmt: skip

    def _quiet(self, argv: list[str], timeout: float) -> subprocess.CompletedProcess[str] | None:
        """`argv`'s outcome, or None when it outlived `timeout` or didn't start: never an
        exception, so that a hung systemctl after the switch still rolls back (#1121's Codex
        review, P1)."""
        try:
            return subprocess.run(  # noqa: S603 - an argument list
                argv, capture_output=True, text=True, errors="replace", timeout=timeout,
                stdin=subprocess.DEVNULL, check=False, env={"PATH": "/usr/bin:/bin"},
            )  # fmt: skip
        except (subprocess.TimeoutExpired, OSError):
            return None

    def systemctl(self, *args: str) -> bool:
        """systemctl ARGS: whether it exited 0 (`is-active` asks)."""
        done = self._quiet([self.systemctl_path, *args], 120)
        return done is not None and done.returncode == 0

    def journal(self, unit: str) -> list[str]:
        """The lines of the unit's current invocation alone, as the service wrote them: never
        an earlier start's, whatever the clock (#1121's Codex review, P2)."""
        shown = self._quiet(
            [self.systemctl_path, "show", "-p", "InvocationID", "--value", unit], 60
        )
        invocation = shown.stdout.strip() if shown is not None else ""
        if not _INVOCATION.fullmatch(invocation):
            return []
        argv = [self.journalctl_path, f"_SYSTEMD_INVOCATION_ID={invocation}", "--no-pager", "-o",
                "cat"]  # fmt: skip
        done = self._quiet(argv, 60)
        return done.stdout.splitlines() if done is not None else []

    def http(
        self, url: str, *, method: str = "GET", headers: dict[str, str] | None = None
    ) -> tuple[int, bytes]:
        """A request to a server of this host (loopback) or its public name: the status and at
        most 1 MB of the body; status 0 when nothing answered. No proxy, no redirect followed."""
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
        request = urllib.request.Request(url, method=method, headers=headers or {})  # noqa: S310
        try:
            with opener.open(request, timeout=40) as answer:
                return answer.status, answer.read(1 << 20)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(1 << 20)
        except (urllib.error.URLError, OSError):
            return 0, b""

    def now(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # a redirect is an answer of its own (HTTPError), never followed

"""SSH to the test admin server, as `ubuntu` with sudo (docs/ADMIN.md §7; issue #356).

The same pinned, forward-nothing connection as the #263 VM's (`harness/vm.Vm`): argument lists only,
joined with `shlex.join`; a step that needs a pipeline or a loop is a fixed literal of this
repository with its inputs as positional arguments (CONTRIBUTING.md, rule 3). Some steps also send
data on standard input (a file to install, the texts the secret sweep scans), never as a command.
Nothing a remote command prints is executed. A command whose connection failed before it ran is
tried again, within its timeout, as the VM's are (`Vm.call`, #517 item 4).
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from collections.abc import Callable, Sequence

from e2e.admin.harness.rig import WORKSHOPS, AdminRig
from e2e.harness.vm import CONNECT_TRIES, RemoteError, Result, Vm, say
from zab.admin.tagcheck import VERSION_RE  # deploy.sh's own

BOT = "zab-admin-bot.service"
#: deploy.sh's payload directories on the server, `mktemp -d /tmp/zab-deploy.XXXXXXXXXX` run as
#: `ubuntu`, for `find`
DEPLOY_DIRS = ("/tmp", "-maxdepth", "1", "-type", "d", "-user", "ubuntu", "-name",  # noqa: S108
               "zab-deploy.??????????")  # fmt: skip
VAR = "/var/lib/zab-admin"
#: `Server.started`'s pause between two looks for its marker
STARTED_PAUSE_S = 0.2
CURRENT = "/opt/zab-admin/current"
#: What deploy.sh's server half holds while it runs, and flock's exit status when it is held
DEPLOY_LOCK, LOCK_HELD = "/run/zab-admin-deploy.lock", 75
RELEASES = "/opt/zab-admin/releases/"
#: `current` (argv[1]) for `Server.current`, with what deploy.sh makes of it before a deploy: a
#: link's target, JSON-encoded so that no byte of it is lost on the way (a carriage return, which
#: a text read drops: review of #1479, Codex 7607309780), else `none`, for nothing there or no
#: link (ENOENT, EINVAL). Any other error (a directory it can't search, a parent that is no
#: directory), which `[ -L ]` reads as no link, ends it with a traceback (Codex round 1).
READ_CURRENT = """import errno, json, os, sys
try:
    print(json.dumps(os.readlink(sys.argv[1])))
except OSError as e:
    if e.errno not in (errno.ENOENT, errno.EINVAL):
        raise
    print("none")
"""
#: The test workshops' state, emptied before a run: each starts from no roster (A2). Then the
#: records the bots replay at their start, set aside, so that no setting, retired row or start of
#: an earlier session counts in this one, as on a new server (#1430, #1559): the audit log (one
#: for the server, both workshops') and the starter's start log, whose starts the wake monitor
#: would check again, and alert on, once the audit log no longer says it did. Never deleted: a
#: failed run's log is evidence. They go to a directory named by the time, printed; the newest 10
#: stay, the last ten sessions', so that the kept server's disk doesn't fill. Only with the bot
#: stopped: a running one holds the old records in memory. The audit log is append-only
#: (`chattr +a`, which refuses a rename too), and the new one is made as tmpfiles.conf makes it.
RESET = r"""set -eu
state=$(systemctl is-active zab-admin-bot.service) || true
case $state in inactive|failed) ;; *) echo "refused: the bot is $state" >&2; exit 3 ;; esac
for ws in "$@"; do
  case $ws in zab-admin-e2e|zab-admin-e2e2) ;; *) echo "refused: $ws" >&2; exit 2 ;; esac
  rm -rf -- "/var/lib/zab-admin/ws/$ws"
  install -d -m 0700 -o zab-admin -g zab-admin "/var/lib/zab-admin/ws/$ws" \
    "/var/lib/zab-admin/ws/$ws/out"
done
audit=/var/lib/zab-admin/audit.jsonl starts=/var/lib/zab-starter/log/starts.jsonl
aside=/var/lib/zab-admin/e2e-records-$(date -u +%Y%m%dT%H%M%SZ)
mkdir -m 0700 "$aside"
for log in "$starts.1" "$starts" "$audit"; do
  [ -e "$log" ] || continue
  chattr -a "$log"
  mv -- "$log" "$aside/"
done
install -m 0600 -o zab-admin -g zab-admin /dev/null "$audit"
chattr +a "$audit"
set -- /var/lib/zab-admin/e2e-records-*
while [ $# -gt 10 ]; do rm -rf -- "$1"; shift; done
echo "${aside##*/}"
"""
#: The file of /etc/zab-admin named $1 (admin.toml, allowed_signers, backup_recipients), from
#: standard input, root 0644, written atomically.
INSTALL_ETC = r"""set -eu
case $1 in admin.toml|allowed_signers|backup_recipients) ;; *) exit 2 ;; esac
install -m 0644 -o root -g root /dev/stdin "/etc/zab-admin/$1.new"
mv -f -- "/etc/zab-admin/$1.new" "/etc/zab-admin/$1"
"""

#: The secret named $1 (Q9's two only: the others come with the bootstrap), from standard
#: input, root:zab-admin 0640 as deploy.sh installs it; the bot restarts after it.
INSTALL_SECRET = r"""set -eu
case $1 in github-token|provisioner.zuliprc) ;; *) exit 2 ;; esac
install -m 0640 -o root -g zab-admin /dev/stdin "/etc/zab-admin/secrets/$1.new"
mv -f -- "/etc/zab-admin/secrets/$1.new" "/etc/zab-admin/secrets/$1"
"""  # noqa: S105 - a script, not a password


def ssh_runner(argv: list[str], timeout: float, input: str | None = None) -> Result:
    try:
        done = subprocess.run(  # noqa: S603 - an argument list, never a shell string
            argv, input=input, capture_output=True, text=True, timeout=timeout, check=False,
            stdin=None if input is not None else subprocess.DEVNULL,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return Result(124, "", f"timed out after {timeout:.0f} s")
    return Result(done.returncode, done.stdout, done.stderr)


class NotRead(RuntimeError):
    """What `current` names was not read (`Server.current`): never taken for none."""


class NotReady(AssertionError):
    """`Server.started`'s script never showed its marker; `result` is what it did, once ended."""

    def __init__(self, message: str, result: Result) -> None:
        super().__init__(message)
        self.result = result


class Server:
    def __init__(
        self, ip: str, rig: AdminRig, runner=ssh_runner, log: Callable[[str], None] = say
    ) -> None:
        self.vm = Vm(ip, key=rig.ssh_key, known_hosts=rig.known_hosts, log=log)
        self.ip, self.runner = ip, runner

    def run(
        self,
        remote: Sequence[str],
        *,
        input: str | None = None,
        timeout: float = 120,
        check: bool = True,
        tries: int = CONNECT_TRIES,
    ) -> Result:
        def send(argv: list[str], seconds: float) -> Result:
            return self.runner(argv, seconds, input)  # again: the command never read it

        result = self.vm.call(remote, timeout, send, tries=tries)
        if check and not result.ok:
            raise RemoteError(remote, result)
        return result

    def script(
        self, literal: str, *args: str, sudo: bool = False, input: str | None = None, **kw
    ) -> Result:
        """A fixed script of this repository, with `args` as `$1…`, never spliced into it."""
        argv = [*(["sudo"] if sudo else []), "bash", "-c", literal, "bash", *args]
        return self.run(argv, input=input, **kw)

    async def started(
        self, literal: str, *args: str, marker: str, within: float = 60, **kw
    ) -> asyncio.Task[Result]:
        """`script(literal, *args, **kw)` in a thread, returned as its task once the script has
        made the file `marker` here, as it does when it is ready (#1239: A10's watcher, which
        must be looking before the approval goes out, or the apply can begin and end before
        it). Connecting and `sudo` take their time, so the marker is looked for every
        `STARTED_PAUSE_S`, each look one connection. NotReady if the script has ended when a
        look comes back, whatever its exit status and whether or not the look found the marker
        (Codex rounds 1 and 2), or if `within` seconds pass with no marker: then the script is
        waited out first, to its own timeout, so that nothing of it runs on unseen, and NotReady
        holds what it did. A marker found a pause past `within` still counts: the script is
        ready, and `within` only bounds the wait."""
        task = asyncio.create_task(asyncio.to_thread(self.script, literal, *args, **kw))
        deadline = time.monotonic() + within
        while True:
            look = await asyncio.to_thread(
                self.run, ["test", "-e", marker], timeout=30, check=False, tries=1
            )
            if look.ok and not task.done():
                return task
            late = time.monotonic() > deadline  # first: what is said doesn't race the script
            if late or task.done():
                break
            await asyncio.sleep(STARTED_PAUSE_S)
        try:
            done = await task
        except RemoteError as e:  # `check=True`, the default: NotReady all the same (Codex)
            done = e.result
        said = (done.stderr or done.stdout)[-300:]
        if late:
            why = f"not seen ready within {within:g} s; it then ended, exit {done.returncode}"
        else:
            why = f"ended, exit {done.returncode}, before a look found {marker} while it ran"
        raise NotReady(f"{why}: {said}", done)

    def probe(self) -> Result:
        """One connection that runs `true`, never retried: its callers poll it, with their own
        pauses (`startup.steady_ssh`), and its stderr says why it failed."""
        return self.run(["true"], timeout=30, check=False, tries=1)

    def reachable(self) -> bool:
        return self.probe().ok

    def sweep_deploy_dirs(self) -> list[str] | None:
        """deploy.sh's payload directories left in /tmp, removed; their names. deploy.sh makes
        one with `mktemp -d /tmp/zab-deploy.XXXXXXXXXX` as `ubuntu`, and its exit trap removes
        it only if it can still connect: after a connect failed, it may stay, and a
        bootstrap's holds the rig's etc/ and secrets/ (#804, review N2). Under deploy.sh's own
        lock (`DEPLOY_LOCK`), so that a deploy still running there, a cut run's, keeps its
        payload: then None, and nothing is removed (#1430)."""
        found = self.run(["sudo", "flock", "-n", "-E", str(LOCK_HELD), DEPLOY_LOCK, "find",
                          *DEPLOY_DIRS, "-print", "-exec", "rm", "-rf", "--", "{}", "+"],
                         check=False)  # fmt: skip
        if found.returncode == LOCK_HELD:
            return None
        if not found.ok:
            raise RemoteError(["sweep_deploy_dirs"], found)
        return found.stdout.split()

    def current(self) -> str | None:
        """The release `current` names (`v0.2.4rc1`), as deploy.sh reads it (`READ_CURRENT`);
        None when there is no link. Anything but exit 0 and one line, `none` or a path in
        releases/ whose name deploy.sh takes for a release (`VERSION_RE`), raises `NotRead`: a
        failed read is never taken for none (#1468)."""
        done = self.run(["python3", "-I", "-c", READ_CURRENT, CURRENT], check=False)
        lines = done.stdout.splitlines()
        if not done.ok or len(lines) != 1:
            said = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["nothing"]
            raise NotRead(f"{self.ip}: {CURRENT} not read: exit {done.returncode}: {said[0][:300]}")
        if lines[0] == "none":
            return None
        try:
            target = json.loads(lines[0])
        except (ValueError, RecursionError):  # the second: nested too deep to be read (#1430)
            target = None
        if not isinstance(target, str):
            raise NotRead(f"{self.ip}: {CURRENT} read as {lines[0][:200]!r}")
        name = target.removeprefix(RELEASES)
        if not target.startswith(RELEASES) or not VERSION_RE.fullmatch(name):
            raise NotRead(f"{self.ip}: {CURRENT} names {target[:200]!r}, not a release")
        return name

    def running(self) -> str | None:
        """`current`, for the scenarios: a read that failed is `NotRead`, never "the server
        changed release" (#1430)."""
        return self.current()

    def bot(self, action: str) -> Result:
        if action not in ("start", "stop", "restart", "is-active"):
            raise ValueError(f"systemctl {action}")
        return self.run(["sudo", "systemctl", action, BOT], check=False, timeout=180)

    def reset_workshops(self) -> str:
        """The test workshops emptied and the bots' earlier records set aside (`RESET`), the bot
        stopped; the name of the records' directory in /var/lib/zab-admin. RemoteError if any
        step failed: the session never goes on against old records."""
        return self.script(RESET, *(ws.name for ws in WORKSHOPS), sudo=True).stdout.strip()

    def install_etc(self, name: str, text: str) -> None:
        self.script(INSTALL_ETC, name, sudo=True, input=text)

    def install_secret(self, name: str, text: str) -> None:
        self.script(INSTALL_SECRET, name, sudo=True, input=text)

    def secret_sha256(self, name: str) -> str:
        found = self.run(["sudo", "sha256sum", "--", f"/etc/zab-admin/secrets/{name}"], check=False)
        return found.stdout.split()[0] if found.ok and found.stdout.split() else ""

    def read(self, path: str) -> str:
        """A file only root may read (audit.jsonl, a roster): its text."""
        return self.run(["sudo", "cat", "--", path], timeout=300).stdout

    def as_admin(self, *argv: str, timeout: float = 300, input: str | None = None) -> Result:
        """`argv` as `zab-admin`, with a clean environment, as its units run (§2.3)."""
        env = ["env", "-i", "PATH=/usr/bin:/bin", f"HOME={VAR}", "LANG=C.UTF-8"]
        return self.run(
            ["sudo", "-u", "zab-admin", *env, *argv], timeout=timeout, input=input, check=False
        )

    def as_user(
        self, user: str, *argv: str, group: str | None = None, timeout: float = 300,
        input: str | None = None,
    ) -> Result:  # fmt: skip
        """`argv` as `user`, with a clean environment: with its own groups, or with `group` as
        its only one (`setpriv`), as no unit runs it (A19: `zab-waker` in `zab-admin`'s group)."""
        if group is None:
            become = ["sudo", "-u", user]
        else:
            become = ["sudo", "setpriv", f"--reuid={user}", f"--regid={group}", "--clear-groups"]
            become.append("--")
        env = ["env", "-i", "PATH=/usr/bin:/bin", "HOME=/", "LANG=C.UTF-8"]
        return self.run([*become, *env, *argv], timeout=timeout, input=input, check=False)

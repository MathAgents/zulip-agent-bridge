"""The admission gate (SPEC §7.4.1, #996): while it is closed, the bridge starts no turn.

A rollout of idle VMs alone (`zab gate close`, then `push_config.py --if-idle`) closes it before
it stops the bridge, so that the stop interrupts no turn. Atomic by one lock file,
`<state_dir>/admission.gate.lock`, a name no bot's lock (`<bot>.lock`) can have: bot names have
no dot (Codex round 2 on #1060):

- **The bridge** admits each turn under a shared lock (`Gate.admit`), from its read of the gate
  file, `<state_dir>/admission.gate`, to the turn's row in the store. With the gate closed it
  starts nothing: the session's messages stay held (§7.5), and it looks again every `POLL_S`.
  Only under that lock does it remove a stale gate: a look outside it (`closed()`) removes
  nothing, so it can never remove a gate a close made meanwhile (review of #1060, B1).
- **`zab gate close`** creates the gate file, then takes the lock exclusively (`Gate.closing`),
  which waits for every admission under way, touches the gate again, and reads the running turns
  there. A turn whose row was stored before the gate closed, or one whose admission removed it
  as stale, is among them; none is admitted after. A turn the backend took without its row
  (SPEC §7.4.1: an insert that failed, interrupted then; a Codex start whose answer was lost,
  which runs in the daemon) isn't: the activity of the message that started it is.
- **A sign-in's mark** (#1196). A `!login` sign-in is admitted as a turn is (`Gate.signing_in`):
  under the shared lock, the gate read, and if it is open `<state_dir>/admission.signin.lock`
  locked shared and held until the sign-in ends. `zab gate close` reads it under the exclusive
  lock (`Gate.signing`): a sign-in under way is in its read, and none begins after. A `!login`
  while the gate is closed waits for it to open. The kernel releases the mark with its bridge.
- **The bridge's mark.** `zab run` holds `<state_dir>/admission.bridge.lock` shared for its
  whole life (`Gate.mark`). `zab gate close` says the gate is closed only while a running bridge
  holds it (`Gate.marked`): a bridge of a release before the gate holds none, and would admit
  turns all the same, as after a rollout that installed a newer zab but didn't restart the
  bridge (Codex on #1059).
- **One user.** The bridge's: `zab gate` refuses to run as anyone else. The lock files are made
  0644, and locked through read-only descriptors, so that one another user made all the same
  never keeps the bridge from its turns.

A gate is never left closed for long: `zab gate open` removes it, as `push_config.py` does once
the bridge is installed and started again, and in its `finally`; and the bridge takes a gate
older than `STALE_S` for one whose rollout died, and removes it, under the lock. A bridge that
starts keeps a gate that isn't stale: the rollout that closed it may still be under way, its own
starts of the bridge among them, or a crashed bridge may have been restarted between that
rollout's close and its stop (Codex round 2 on #1060).
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import os
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

GATE, LOCK, MARK = "admission.gate", "admission.gate.lock", "admission.bridge.lock"
SIGN_IN = "admission.signin.lock"
#: A rollout stops the bridge within seconds of closing the gate (`push_config.py`'s stop times
#: out after 120 s): a gate the running bridge finds older than this is stale.
STALE_S = 300.0
#: How often a session whose turn the closed gate holds back looks again.
POLL_S = 5.0
#: How long `zab gate close` waits for the admissions under way.
CLOSE_WAIT_S = 60.0
#: Logged by a bridge that starts with the gate closed, and keeps it (`zab run`)
GATE_KEPT = "Admission gate closed at start: kept until it is opened, or stale"
log = logging.getLogger("zab.runtime")


class Gate:
    def __init__(self, state_dir: str | Path) -> None:
        root = Path(state_dir)
        self.path, self.lock, self.marker = root / GATE, root / LOCK, root / MARK
        self.sign_in = root / SIGN_IN

    def closed(self, now: float | None = None, *, remove: bool = False) -> bool:
        """Whether the gate is closed. A stale one (`STALE_S`, or set in the future by as much:
        the clock moved) counts as open, and is removed only with `remove`, which only a holder
        of the lock may pass (`admit`; module doc)."""
        try:
            age = (time.time() if now is None else now) - self.path.stat().st_mtime
        except FileNotFoundError:
            return False
        if abs(age) <= STALE_S:
            return True
        if remove:
            log.warning("Admission gate stale (closed %.0f s ago): opened", age)
            self.open()
        return False

    def open(self) -> bool:
        """Remove the gate; whether it was closed."""
        try:
            self.path.unlink()
        except FileNotFoundError:
            return False
        return True

    def _lock(self, mode: int) -> int:
        """An open descriptor of the lock file, locked in `mode`, or BlockingIOError."""
        return _flock(self.lock, mode | fcntl.LOCK_NB)

    def mark(self) -> int:
        """`zab run`'s mark that it admits turns under this gate (module doc): `MARK` locked
        shared, the descriptor for the bridge to keep open while it runs. It waits out a
        `marked` look, which holds the file for an instant."""
        return _flock(self.marker, fcntl.LOCK_SH)

    def marked(self) -> bool:
        """Whether a running bridge holds the gate's mark (`mark`), and so admits turns under
        the gate. A bridge of a release before the gate holds none (Codex on #1059)."""
        try:
            fd = _flock(self.marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        os.close(fd)
        return False

    @contextlib.asynccontextmanager
    async def admit(self) -> AsyncIterator[bool]:
        """Held from the gate's read to the turn's row (module doc); whether it is open. Never
        blocks the event loop: `zab gate close` holds the lock only while it reads the turns."""
        while True:
            try:
                fd = self._lock(fcntl.LOCK_SH)
                break
            except BlockingIOError:
                await asyncio.sleep(0.05)
        try:
            yield not self.closed(remove=True)
        finally:
            os.close(fd)

    @contextlib.asynccontextmanager
    async def signing_in(self) -> AsyncIterator[bool]:
        """A `!login` sign-in (#1196), admitted as a turn is (`admit`): under the shared lock, the
        gate read and, if it is open, the sign-in's mark taken, `SIGN_IN` locked shared, which is
        held until the sign-in ends and `zab gate close` reads (`signing`). Whether the gate was
        open: closed, nothing is held. The mark is taken under the shared lock and `signing`
        looks under the exclusive one, so the mark's lock never waits."""
        fd = None
        async with self.admit() as open_:
            if open_:
                fd = _flock(self.sign_in, fcntl.LOCK_SH)
        try:
            yield open_
        finally:
            if fd is not None:
                os.close(fd)

    def signing(self) -> bool:
        """Whether a sign-in holds its mark (`signing_in`): for `zab gate close`, under the
        exclusive lock, so that none begins meanwhile. A bridge that died holds none."""
        try:
            fd = _flock(self.sign_in, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        os.close(fd)
        return False

    @contextlib.contextmanager
    def closing(self, wait_s: float = CLOSE_WAIT_S) -> Iterator[None]:
        """`zab gate close`: the gate closed, then the lock held exclusively while the caller
        reads the turns. TimeoutError after `wait_s`, the gate opened again."""
        self.path.touch()  # a gate left by an earlier run counts from now
        deadline = time.monotonic() + wait_s
        while True:
            try:
                fd = self._lock(fcntl.LOCK_EX)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    self.open()
                    raise TimeoutError("admissions under way") from None
                time.sleep(0.05)
        try:
            # again under the lock: a removal before it was an admission's, under the shared lock,
            # whose row this read includes; every admission after it finds the gate fresh
            self.path.touch()
            yield
        finally:
            os.close(fd)


def _flock(path: Path, mode: int) -> int:
    """An open descriptor of `path`, locked in `mode` (BlockingIOError with `LOCK_NB`).
    Read-only: `flock` takes either mode through one, and a lock file made 0644 by another user
    than the bridge's (module doc) still opens."""
    fd = os.open(path, os.O_RDONLY | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, mode)
    except BaseException:
        os.close(fd)
        raise
    return fd

"""Whether a script writes the roster under its lock (`aws_common.roster_locked`, #1406)."""

from __future__ import annotations

import fcntl
import os
from typing import Any

import pytest


def writes_locked(monkeypatch: pytest.MonkeyPatch, module: Any) -> list[bool]:
    """For each write of the roster by `module` from now on: whether the lock was held."""
    real, seen = module.write_roster, []

    def write(path: str, rows: list[dict[str, str]]) -> None:
        fd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            seen.append(False)
        except BlockingIOError:
            seen.append(True)
        finally:
            os.close(fd)
        real(path, rows)

    monkeypatch.setattr(module, "write_roster", write)
    return seen

"""`zab gate close | open [--config PATH]`: the admission gate (SPEC §7.4.1, §13.1; #996).

`close` closes the gate, then, once the turns admitted before it are in the store, prints as
one JSON line what a rollout of idle VMs alone reads under it: `now`, the running `turns`,
`activity` (`zab status`'s `last_activity`, absent as that is when unknown), the background
`jobs` running (null when the user manager doesn't answer), and `sign_in`, whether a `!login`
sign-in is under way (#1196). It leaves the gate closed, for the caller to stop the bridge or
to `open` it again. It fails unless a running bridge holds the gate's mark, so admits turns under
it (`{"error": "NoGatedBridge"}`: none runs, or one of a release before the gate). A failed
`close` opens it again; a failed `open` leaves it as it was. Either prints `{"error": …}` (exit
1). Run as the bridge's user, the owner of its state directory: anyone else is refused, and
changes nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from typing import Any

from zab import jobs
from zab.commands.status import read_status
from zab.config import Config, load_config
from zab.core.admission import Gate


def bridge_user(config: Config) -> None:
    """PermissionError unless this runs as the owner of the bridge's state directory."""
    owner = os.stat(config.bridge.state_dir).st_uid
    if os.geteuid() != owner:
        raise PermissionError(f"run zab gate as the bridge's user (uid {owner})")


class NoGatedBridge(RuntimeError):
    """No running bridge holds the gate's mark (`Gate.marked`): none runs, or one of a release
    before the gate, which admits turns whatever the gate says (Codex on #1059)."""


def close(config: Config) -> dict[str, Any]:
    """The gate closed, and what `close` prints (module doc); opened again on any failure."""
    bridge_user(config)
    gate = Gate(config.bridge.state_dir)
    try:
        with gate.closing():
            if not gate.marked():
                raise NoGatedBridge("no running bridge admits turns under the gate")
            status, units = read_status(config), jobs.present_units()
            signing = gate.signing()
    except BaseException:
        gate.open()
        raise
    # an unknown activity stays absent, never null, which says none (Codex round 1 on #1354)
    activity = {"activity": status["last_activity"]} if "last_activity" in status else {}
    return {
        "gate": "closed",
        "now": time.time(),
        "turns": len(status["running_turns"]),
        **activity,
        "jobs": None if units is None else len(units),
        "sign_in": signing,
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="zab gate")
    parser.add_argument("action", choices=("close", "open"))
    parser.add_argument("--config")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        if args.action == "open":
            bridge_user(config)
            answer = {"gate": "open", "was_closed": Gate(config.bridge.state_dir).open()}
        else:
            answer = close(config)
    except (OSError, ValueError, sqlite3.Error, TimeoutError, NoGatedBridge) as exc:
        print(json.dumps({"error": type(exc).__name__}))
        return 1
    print(json.dumps(answer))
    return 0

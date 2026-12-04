"""`!upgrade-files`'s action (docs/ADMIN.md §1.6, *The files host's update*; #993's design §5): a
server verb, on the `[global]` bot.

`build` maps the parsed command to one step, `workshop/admin/upgrade_files.py`, which the bot
runs as `zab-admin`. It holds no key and reaches the files host by HTTP(S) alone:

- its dry run is the plan: the release must be the one this server runs, with its deploy
  record's commit and `files_tree`; the files host must answer its status, have no update under
  way and run another `files_tree` (the same: `NOTHING`, no plan). The plan is hashed on that
  text whole, so a host that changes before the approval makes the plan STALE;
- its run is the apply: it serves the request at `/_zab/files-host/request.json` (the admin
  server's Caddy, from `Layout.files_request`), follows the host's status every 30 s for 20
  minutes at most, checks `files.css` and the commit itself, and withdraws the request. The
  host's helper checks the signed release against its own `allowed_signers` and installs it
  (`workshop/adminserver/files-host/`).

Every value comes from the command's checked version, the plan's name, admin.toml's
`files_host_url` and the server's fixed paths (`Layout`). A deployer or a global admin requests
it (`planning`), and one deployer approves it (§2.5's deploy class, `approvals.requirement`).
"""

from __future__ import annotations

import posixpath

from zab.admin.actions import DRY_RUN, Action, ActionError, Layout, Step, _value
from zab.admin.config import AdminConfig
from zab.admin.grammar import Command
from zab.admin.newworkshop import run

SCRIPT = "admin/upgrade_files.py"
#: The apply's deadline (runner.TIMEOUTS has the same): above the script's own 20-minute wait
#: for the host and its checks after it.
TIMEOUT = 1800.0


def build(command: Command, config: AdminConfig, *, plan: str, bot: int, layout: Layout) -> Action:
    """The action of `!upgrade-files` for plan `plan` on the `[global]` bot `bot`. Raises
    `ActionError`, one line, when it can't be planned on this server."""
    version = command.version
    if command.verb != "upgrade-files" or not version:
        raise ActionError("not a whole !upgrade-files command: refused")
    if not config.files_host_url:
        raise ActionError(
            "the files host's in-band update is off on this server: admin.toml has no "
            "files_host_url (ADMIN §1.6)"
        )
    if not config.console_url:  # the admin server's Caddy, which serves the request, runs then
        raise ActionError(
            "admin.toml has no console_url, so no Caddy serves the files host's request "
            "(ADMIN §1.6)"
        )
    if not config.deployers:  # never: the loader requires one
        raise ActionError("this server has no deployer to approve it")
    opt = posixpath.dirname(layout.release)  # /opt/zab-admin: current and deploys.jsonl
    pairs = [("plan", plan), ("release", version), ("files-url", config.files_host_url),
             ("opt", opt), ("requests", layout.files_request)]  # fmt: skip
    flags = [part for flag, value in pairs for part in (f"--{flag}", _value(value))]
    argv = run(layout, SCRIPT, *flags)
    return Action(
        verb="upgrade-files",
        workshop="",
        bot=bot,
        args=command.tokens(),
        steps=(Step(argv, (*argv, "--dry-run")),),
        hashed=DRY_RUN,
        targets=(version,),
        inputs=(),
        notes=(
            f"The files host's update to **{version}**, the release this server runs: its "
            "helper checks the release's signature against its own `allowed_signers`, tests it "
            "and rolls back by itself. The plan's text is the host's status as it is now.",
        ),
        timeout=TIMEOUT,
    )

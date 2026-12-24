"""`!set-server` (docs/ADMIN.md §2.11; #1142): a key of admin.toml's own, before its first
table, changed from Zulip, not by SSH. A server verb, on the `[global]` bot.

`build` maps `!set-server files_host_url=https://…|none` to one step, `workshop/admin/
set_server.py`, whose dry run is the plan and whose run sends the change to the root helper
(`zab.admin.confighelper.Change`, with no workshop), as `!set-workshop`'s apply does:

- `KEYS`, what it sets: `files_host_url` alone, which `!upgrade-files` and `!version`'s
  files-host line need. The grammar refuses every other key by its name: `console_url` and
  `release_repo` change what the server trusts (the console's address, where signed releases
  come from), `admins`, `deployers` and `destructive_approvals` who approves, `release` which
  tags it takes; they stay a deployer's edit (BOOTSTRAP §13.4);
- the value is held to the loader's own check (`config._files_host_url`: `https`, `http` on an
  rc server alone, no path), here, at the request and at the apply's rebuild, and by the helper,
  which loads the whole new file. A refusal never shows the value (#1129). `none` removes the
  key, which a downgrade to a release before 0.2.24 needs first (its loader refuses the key);
- a server plan in the deploy class: a deployer or a global admin requests it (`planning`), one
  deployer approves it (`approvals.requirement`), as `!upgrade-files`, the verb it turns on.
  Its apply needs every workshop's lock (§2.4 step 5), since the bots restart after it to load
  the file; admin.toml is among its inputs, so a change of it in between makes it STALE (Codex
  on #1141), and the helper writes from the file as it reads it then. Only an edit by hand
  saved while the helper runs could be lost, so a deployer edits it only while no plan applies.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from zab.admin.actions import DRY_RUN, Action, ActionError, Layout, Step, _value
from zab.admin.config import AdminConfig, AdminConfigError, _files_host_url, _Table
from zab.admin.grammar import Command
from zab.admin.newworkshop import line_ends, run

SCRIPT = "admin/set_server.py"
KEYS = ("files_host_url",)  # confighelper.SERVER_SETTABLE's


def _empty(config_path: str) -> bool:
    """Whether admin.toml holds `files_host_url = ""`, which the loader reads as none, but a
    release before 0.2.24 refuses as unknown: `none` removes it too (Codex round 1)."""
    try:
        return tomllib.loads(Path(config_path).read_text(encoding="utf-8")).get(KEYS[0]) == ""
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return False  # the helper reads the file again, and refuses what the plan didn't read


def build(
    command: Command, config: AdminConfig, *, plan: str, bot: int, layout: Layout, config_path: str
) -> Action:
    """The action of `!set-server` for plan `plan` on the `[global]` bot `bot`; `config_path`
    is admin.toml, an input of the hash. Raises `ActionError`, one line, on anything else."""
    key, value = "files_host_url", command.files_host_url
    if command.verb != "set-server" or value is None:
        raise ActionError("not a whole !set-server command: refused")
    line_ends(config_path)  # the helper's refusal, before any step (#1218)
    was = config.files_host_url or ("" if _empty(config_path) else None)  # None: no key at all
    if value:
        try:  # the loader's own rule, with this server's `release` (never the value: #1129)
            _files_host_url(_Table({key: value}), config.release)
        except AdminConfigError as exc:
            raise ActionError(str(exc)) from None
        if not config.console_url:  # upgradefiles.build's: its Caddy serves the host's request
            raise ActionError(
                "admin.toml has no console_url, so no Caddy would serve the files host's "
                "request, and !upgrade-files would stay refused (ADMIN §1.6): a deployer sets "
                "console_url first"
            )
    if not value and was is None:
        raise ActionError(f"admin.toml has no {key}: nothing to remove")
    if value and value == was:
        raise ActionError(f"{key} is that address already: nothing to change")
    if not config.deployers:  # never: the loader requires one
        raise ActionError("this server has no deployer to approve it")
    pairs = [("plan", plan), ("key", key), *((("was", was),) if was else ()),
             *((("value", value),) if value else ()),
             ("request-dir", layout.config_request), ("result", layout.config_result)]  # fmt: skip
    argv = run(layout, SCRIPT, *((f"--{flag}", _value(v)) for flag, v in pairs))
    if was == "":  # an empty value is no argument's word (§2.3)
        argv = (*argv, "--was-empty")
    if not value:
        argv = (*argv, "--remove")
    return Action(
        verb="set-server",
        workshop="",
        bot=bot,
        args=command.tokens(),
        steps=(Step(argv, (*argv, "--dry-run")),),
        hashed=DRY_RUN,
        targets=(key,),
        inputs=(config_path,),
        notes=(
            f"A change of admin.toml's **{key}**, through the config helper. The bots restart "
            "once the result is posted.",
        ),
    )

#!/usr/bin/env python3
"""`push_config.py --roster roster.csv (--tag vX | --wheel PATH)` (README.md §2).

Over SSH as `ubuntu`, for every VM in the roster: check that the VM's own record of its owner
(`/etc/zab-participant.json` and the hostname, written at first boot) names this row's
participant, upgrade zab as `agent`, install the two zuliprc files from
`workshop/admin/out/<slug>/` into `/home/agent/.config/zab/` (0600, owner `agent`), write
`config.toml` from the workshop profile (SPEC §5.3), with the workshop's `--mention-after-s`
(#711), then run `zab service install && zab doctor --service-env --json` as `agent` and
collect the result into one table. Each VM is handled
independently and failures never abort the others; the exit code is non-zero if any VM failed.
A VM whose only failing doctor checks are the agents' sign-ins (`codex:login`, `claude account
<name>`) is `ok (sign-in pending)`, not a failure: nobody can sign in before the workshop. On a row
with no `zulip_user_id` yet, whose participant hasn't joined Zulip (or whose address the bots
can't see), the bots' `<bot>:allowlist` checks fail as well, and are pending too: `ok
(owner+sign-in pending)` (#401; `admin_common.allowlist_pending`). A bound row's rollout writes
the ID, so a failing allowlist check there stays a failure. During a hand-over (`--adopt-spare
<slug>`, ORGANIZERS §7.2) the row's checkout `~/work/<repo>` doesn't exist yet: `provision_repos.py`
clones it next. With that flag, and only for that row, the doctor's `project:` check of exactly that
path is pending while nothing at all is there (`ok (project+… pending)`, #458); the run without
the flag that ends the hand-over checks it in full.
Every release rollout also installs `warm_cache.py` and `zab-warm-cache.service`, which read the
shared Mathlib into the page cache after each boot (issue #461; README.md §2.3), and Oscar's
files where it was used lately (#475).
`--uninstall` is the rollback of README.md §6 (`zab service uninstall`, and the warm-up unit
removed). `--idle-stop MINUTES` installs `idle_stop.py` and `zab-idle-stop.timer`, so that a kept VM
powers itself off when nobody uses it (issue #207; README.md §8), and the user `zab-monitor` that
status.py reads as, which idle stop doesn't count as a login (#507); `0` removes them all, and
records that idle stop was turned off on purpose; without `--tag`/`--wheel` only that step runs.
The defaults of a rollout that names neither (#704), with a release: `--lean-shared-default` does
what `--lean-shared` does on a VM whose Mathlib isn't shared yet, and only probes one that has it;
`--idle-stop-default MINUTES` turns idle stop on, last, on a VM with no timer whose waker is on
(`--has-waker`), unless its idle stop was turned off on purpose; a timer that is on keeps its
minutes and gets this release's `idle_stop.py` (#655). A spare's own idle stop (#715,
`spare_idle_stop.py`) is never a row's: the default replaces it where the waker is on, and
removes it elsewhere, and a hand-over (`--adopt-spare`) without either idle-stop flag removes it.
`--row-setting SLUG:KEY=VALUE` (#1147) gives one row its own value of one of five settings
(`steer`, `multi-party`, `raw-log`, `unmentioned`, `claude-effort`) for this run alone, in place
of what the flags give every other row: a later run without it gives that row the flags'. Each
such row has a line of its own among those the run prints first.
`--restart-codex` also stops the old bridge and restarts the Codex daemon before the new bridge
starts, unless a Codex turn is running (reported, never a failure): the first rollout of the per-bot
git identity needs it (issue #214).
Right before the release, every release rollout has the VM's Claude Code keep its sessions'
transcripts, which it deletes at 30 days by default (#1811, `transcripts_step`).
Right after the release, every release rollout brings the VM's Codex and Claude Code to the pins of
the release it installs, its `zab/pins.py`, where they differ (SPEC §8.3; `agent_clis.py`), before
`zab service install`, which rewrites the Codex daemon's unit to the new package and restarts it,
and the doctor.
`--if-idle MINUTES` (#996) rolls out only a VM idle by `idle_stop.not_idle`, checked after the
owner check, then again under the VM's admission gate (`zab gate close`, SPEC §7.4.1) before its
bridge is stopped; the gate is opened and the bridge started again however the row ends, SIGTERM
included. Another VM is skipped, unchanged, which is not a failure (exit 0), and so is one whose
Codex daemon the service install would restart (`codex_stays`). A release no VM can take so is
refused, exit 2, before any VM is reached or started (`idle_refusal`, #1435).
`--auto-result`, which every `!rollout` passes, prints one JSON line per row as it ends
(`auto_line`): its outcome, and what it needs from a person (`needs`), which the bot's result
begins with (#1938).
Before the instructions, every release rollout installs the Oct 9 image's list of its software as
`/etc/zab/tools.json` where the image has none (`tools_list.py`, #475). Before that list, it
replaces the Oct 9 image's `sage` link by the new images' wrapper, which puts the Sage
environment on PATH (`sage_wrapper.py`, #482); the list then says Sage's interfaces work. Both
stay after `--uninstall`.

Nothing is copied to a VM that does not say it belongs to the participant: VMs are addressed by the
roster's `ip` column (never the `ws-<slug>` alias), their host keys must be in the `known_hosts`
file that `scan_hosts.py` records, a roster with two rows sharing a slug, login, e-mail, host, IP or
Zulip id is refused whole, and a spare VM (`/etc/zab-participant.json` with `"spare"`) is only
accepted for a row named in `--adopt-spare`, which rewrites its record and hostname first
(ORGANIZERS §7.2). PM review of PR #47.

Every remote command is either a fixed literal or an argument vector joined with `shlex`
(`admin_common.remote_chain`), so roster text never reaches a shell unquoted (CONTRIBUTING.md,
rule 3). Standalone: `uv run python workshop/admin/push_config.py …`.
"""

from __future__ import annotations

import argparse
import ast
import codecs
import hashlib
import json
import os
import pathlib
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

try:
    import zlib
except ImportError:  # a Python without it, whose zipfile reads no deflated member (`wheel_member`)
    zlib = None

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import agent_clis
import apt_repair
from admin_common import (
    DEFAULT_KNOWN_HOSTS,
    GITHUB_OWNER,
    HALTED_EXIT,
    HALTED_FAILED_EXIT,
    IDLE_HOLD_OFF_CMD,
    IDLE_HOLD_ON_CMD,
    IN_USE_CMD,
    REFSERVE_OWNER,
    REFSERVE_URL,
    ConnectRetry,
    Placeholders,
    Refused,
    Runner,
    RunResult,
    Unchecked,
    add_start_stopped,
    allowlist_pending,
    first_line,
    format_table,
    git_identity,
    host_of,
    instance_of,
    keys_dir,
    load_roster,
    load_zuliprc,
    lookup,
    noting,
    owner_record,
    pending_label,
    remote_chain,
    run_parallel,
    scp_argv,
    select_rows,
    sign_in_pending,
    slug_of,
    ssh_argv,
    start_stop,
    start_stopped_line,
    subprocess_runner,
    uv_said,
    vm_in_use,
    work_repo,
)
from aws_common import ZAB_REPO_URL
from idle_stop import LOG as IDLE_STOP_LOG
from idle_stop import (
    READ_HOME,
    READ_LOGIN,
    READ_LOGIN_TEXT,
    READ_SCRIPT_PATH,
    READ_USER,
    USE_UNREAD,
    in_use,
)
from status import READ_SCRIPT, zab_version

#: Where a `--tag` release installs from (`uv tool install git+URL@TAG`): the public
#: repository, whose tags are the releases (#593), unless `ZAB_REPO` names another, as
#: workshop/ami/build.sh takes it. A private deployment installs a `--wheel` instead.
REPO_URL = ZAB_REPO_URL


def repo_url() -> str:
    """`ZAB_REPO`, or `REPO_URL`: a URL that `uv tool install git+URL@TAG` takes, https:// or
    ssh:// (not scp-style `git@host:path`)."""
    return os.environ.get("ZAB_REPO") or REPO_URL


AGENT = "agent"
AGENT_HOME = "/home/agent"
ZAB_CONFIG_DIR = f"{AGENT_HOME}/.config/zab"
UV = f"{AGENT_HOME}/.local/bin/uv"  # installed for agent by workshop/ami/build.sh
CODEX_BINARY = f"{AGENT_HOME}/.local/bin/codex"  # build.sh installs the release binary there
CLAUDE_BINARY = f"{AGENT_HOME}/.local/bin/claude"  # the native installer's location
#: This checkout's root, for `git show <tag>:…` (`artifact_config`).
CHECKOUT = pathlib.Path(__file__).resolve().parents[2]
OUT_DIR = pathlib.Path(__file__).resolve().parent / "out"
#: `[bridge] mention_after_s` (SPEC §4.8; #711): a turn that ends after running this many
#: seconds mentions its owner, so the topic shows Zulip's @ in the left sidebar. The bridge's
#: default, written out; `--mention-after-s` takes the workshop's, from 0 (a turn of any length)
#: to a day, as admin.toml does. Every release push_config installs has the key: it came before
#: `allow_emails` (#92), which a row's config holds until its Zulip ID is recorded (#1459).
MENTION_AFTER_S, MENTION_AFTER_MAX = 120, 86400
#: `[bridge] unmentioned`, the workshops' rule for a message without a mention (SPEC §4.5, "The
#: rule `last`"; #1098): `last`, so that a follow-up stays with the agent the topic's last
#: mention named, to save the participants' usage. A participant's DM `!unmentioned all` sets
#: their VM's own rule, which beats this default; `--unmentioned all` writes the other one.
UNMENTIONED, UNMENTIONED_RULES = "last", ("all", "last")
#: The effort new sessions start at (`[backends.<kind>].defaults.effort`, SPEC §5.3, §7.2 step
#: 2): Claude `medium` (#1098, to save the participants' usage; `high` from Drew, Oct 4, to
#: #1098), Codex `high`. `!effort` changes a session's. `--claude-effort` takes another of the
#: Claude CLI's levels (SPEC §9.1, `zab.backends.claude.EFFORT_LEVELS`; a test ties the two).
CLAUDE_EFFORT, CODEX_EFFORT = "medium", "high"
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
#: `--row-setting SLUG:KEY=VALUE` (#1147): the settings a row may have of its own, and their
#: values, as the admin bot's `!rollout` takes them (`zab.admin.kept.VALUES`, which a test holds
#: equal, and its grammar)
ROW_SETTINGS: dict[str, tuple[str, ...]] = {
    "steer": ("on", "off"),
    "multi-party": ("on", "off"),
    "raw-log": ("off", "meta"),
    "unmentioned": UNMENTIONED_RULES,
    "claude-effort": CLAUDE_EFFORTS,
}
#: The agents' standing instructions (PM on issue #36, Mon 19:00): push_config, not the AMI, owns
#: `~/.codex/AGENTS.md` (a managed block from this text, then the participant's own section) and
#: `~/.claude/CLAUDE.md` (`@~/.codex/AGENTS.md`). The splice runs on the VM, as agent, in
#: `agent_instructions.py` (uploaded with the text; argument lists only).
INSTRUCTIONS_TEXT = (
    pathlib.Path(__file__).resolve().parents[1] / "ami" / "files" / "agent-instructions.md"
)
INSTRUCTIONS_SCRIPT = pathlib.Path(__file__).resolve().parent / "agent_instructions.py"
VM_PYTHON = "/usr/bin/python3"  # the system Python: the script needs only the standard library
#: The VM's list of its software, `/etc/zab/tools.json` (#475): `!tools` shows it and the
#: instructions' tools section is made from it. New images bring their own; for one without,
#: `tools_list.py install` (as root, before the instructions) installs the Oct 9 image's
#: list, less what the VM lacks. An image's own list is never replaced. The instructions step
#: imports the same script, so both are uploaded.
TOOLS_SCRIPT = pathlib.Path(__file__).resolve().parent / "tools_list.py"
TOOLS_LIST = pathlib.Path(__file__).resolve().parent / "tools-nt-agents-2026-v3.json"
#: The instructions step's last line when the VM's list can't be read (agent_instructions.py)
TOOLS_NONE = "tools: none in the instructions"
#: The `sage` wrapper (#482): new images install `ami/files/bin/sage` as `~agent/.local/bin/sage`
#: (#480), which puts the Sage environment's bin first on PATH; the Oct 9 image has a link to the
#: environment's `sage` there, and Sage's giac(), r() and gap() fail. Before the tools list,
#: `sage_wrapper.py install` (as agent) replaces exactly that link by the same file, and leaves
#: anything else alone; where the wrapper is in place afterwards, the list's SageMath entry says
#: that the interfaces work (`tools_list.py install --with sage-wrapper`). `--uninstall` leaves it.
SAGE_SCRIPT = pathlib.Path(__file__).resolve().parent / "sage_wrapper.py"
#: `apt_repair.py repair`, as root (#947): the image's expired Macaulay2 snapshot source removed,
#: so that the VM's `apt-get update` works again, and Macaulay2's packages held.
APT_SCRIPT = pathlib.Path(__file__).resolve().parent / "apt_repair.py"
#: `trust_fix_remote.py --keep-transcripts`, as root, read from stdin as `trust_fix.py` sends the
#: same file (#1811): Claude Code's managed settings, which that script writes too.
TRANSCRIPTS_SCRIPT = pathlib.Path(__file__).resolve().parent / "trust_fix_remote.py"
TRANSCRIPTS_CMD = "cd / && sudo /usr/bin/python3 -I - --keep-transcripts"
TRANSCRIPTS = "claude transcripts: "
SAGE_WRAPPER = pathlib.Path(__file__).resolve().parents[1] / "ami" / "files" / "bin" / "sage"
SAGE_FEATURE = "sage-wrapper"
#: The script's outcomes after which `~agent/.local/bin/sage` is the wrapper
SAGE_IN_PLACE = ("sage: installed ", "sage: updated ", "sage: unchanged: ")
#: `--idle-stop MINUTES` (issue #207): a kept VM powers itself off once nobody uses it. The script
#: runs as root from a system timer; `--idle-stop 0` removes it again.
IDLE_STOP_SCRIPT = pathlib.Path(__file__).resolve().parent / "idle_stop.py"
#: `--lean-shared` (issue #205): one read-only Mathlib per VM, linked into every Lean project.
LEAN_PROJECT_SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "ami/files/bin/lean-project"
LEAN_PROJECT_PATH = "/usr/local/bin/lean-project"
LEAN_WORKSPACE = "/home/agent/lean/workspace"
LEAN_PACKAGES = f"{LEAN_WORKSPACE}/.lake/packages"  # a link to the shared copy once shared
#: The instructions tell agents to use lean-project, so a rollout without --lean-shared appends
#: this probe to the instructions step and notes a VM that lacks it (review on #261). It also
#: says whether the workspace's Mathlib is shared, a link, or not yet, a directory, or whether
#: there is no workspace at all (another image, without Lean): `--lean-shared-default` (#704).
LEAN_PROJECT_MISSING = "---ZAB-NO-LEAN-PROJECT"
LEAN_NOT_SHARED = "---ZAB-LEAN-NOT-SHARED"
LEAN_NO_WORKSPACE = "---ZAB-NO-LEAN-WORKSPACE"
LEAN_PROJECT_PROBE = (
    f"{{ test -x {LEAN_PROJECT_PATH} || echo {LEAN_PROJECT_MISSING}; "
    f"if sudo test -L {LEAN_PACKAGES}; then :; elif sudo test -d {LEAN_PACKAGES}; "
    f"then echo {LEAN_NOT_SHARED}; else echo {LEAN_NO_WORKSPACE}; fi; }}"
)
LEAN_NO_WORKSPACE_NOTE = f"lean: no Lean workspace ({LEAN_PACKAGES}): no shared Mathlib to set up"
#: `--lean-shared-default` when the instructions step, which carries the probe, failed: the
#: same failure, broken markers in a file the agents edit, may recur at every rollout
LEAN_NOT_PROBED = (
    "lean: the shared Mathlib was not probed, since the instructions step failed: "
    "--lean-shared (lean-shared) for this row sets it up regardless"
)
#: The rollout's check fails above this (a cold page cache included); Drew's target for a
#: trivial proof is under 30 s of tool time, and the note records the times measured.
LEAN_CHECK_MAX_S = 120
#: `--lean-reclaim` looks for private Mathlib copies in the participant's checkouts (#205).
LEAN_RECLAIM_DIR = "/home/agent/work"
#: Private copies are never replaced by links to a shared copy whose step failed in the same
#: run (review on #262).
LEAN_RECLAIM_SKIPPED = "lean reclaim: skipped, since --lean-shared failed"
IDLE_STOP_PATH = "/usr/local/lib/zab/idle_stop.py"
IDLE_STOP_UNIT = "zab-idle-stop"
_UNIT_DIR = "/etc/systemd/system"
#: The shortest `--idle-stop` (idle_stop.py refuses less).
IDLE_STOP_MIN = 10
#: `--idle-stop 0` writes this record that idle stop was turned off on purpose (#704), which
#: `--idle-stop-default` respects; `--idle-stop N` removes it.
IDLE_STOP_OFF_RECORD = "/etc/zab/idle-stop.off"
IDLE_STOP_WARNING = "idle stop: WARNING: "
#: `--idle-stop-default`'s look at a VM (#704), a fixed literal. Its state, the first that holds:
#: a spare's idle stop (#715: `idle_stop.py --spare`, which `spare_idle_stop.py` installs), by
#: its unit's flag, which is never the row's (spare: replaced, or removed where the row's waker
#: isn't on); its timer is installed and enabled (on: its minutes kept, its script replaced by
#: this release's, #655); idle
#: stop was turned off on purpose, by the record (off: left off); the timer is installed but not
#: enabled, by hand or after a failed `enable` (disabled: turned on again); the log of an idle
#: stop that ran there, which `--idle-stop 0` keeps and nothing else removes: a VM turned off
#: before the record existed (off); or none (unset: turned on). Then the VM's EC2 instance ID, as
#: cloud-init recorded it at boot, which `--has-waker SLUG=INSTANCE` must match (review of #705).
IDLE_STOP_ON, IDLE_STOP_OFF = "---ZAB-IDLE-STOP-ON", "---ZAB-IDLE-STOP-OFF"
IDLE_STOP_UNSET, IDLE_STOP_DISABLED = "---ZAB-IDLE-STOP-UNSET", "---ZAB-IDLE-STOP-DISABLED"
IDLE_STOP_SPARE = "---ZAB-IDLE-STOP-SPARE"
IDLE_STOP_STATES = (
    IDLE_STOP_ON, IDLE_STOP_OFF, IDLE_STOP_UNSET, IDLE_STOP_DISABLED, IDLE_STOP_SPARE,
)  # fmt: skip
INSTANCE_ID_FILE = "/var/lib/cloud/data/instance-id"
INSTANCE_MARK = "---ZAB-INSTANCE="
INSTANCE_RE = re.compile(r"i-(?:[0-9a-f]{8}|[0-9a-f]{17})", re.ASCII)
_TIMER = f"{_UNIT_DIR}/{IDLE_STOP_UNIT}.timer"
_SERVICE = f"{_UNIT_DIR}/{IDLE_STOP_UNIT}.service"
#: The flag of a spare's idle stop (`idle_stop.py --spare`), as its unit's ExecStart ends.
SPARE_FLAG = "--spare"
_IS_SPARES = f"grep -qsF -- ' {SPARE_FLAG}' {_SERVICE}"
IDLE_STOP_PROBE_CMD = (
    f"if {_IS_SPARES}; then echo {IDLE_STOP_SPARE}; "
    f"elif test -e {_TIMER} && systemctl is-enabled --quiet {IDLE_STOP_UNIT}.timer; "
    f"then echo {IDLE_STOP_ON}; elif test -e {IDLE_STOP_OFF_RECORD}; then echo {IDLE_STOP_OFF}; "
    f"elif test -e {_TIMER}; then echo {IDLE_STOP_DISABLED}; "
    f"elif test -e {IDLE_STOP_LOG}; then echo {IDLE_STOP_OFF}; else echo {IDLE_STOP_UNSET}; fi; "
    f"echo {INSTANCE_MARK}$(cat {INSTANCE_ID_FILE} 2>/dev/null)"
)
#: The status read's one sudo rule (#507): its user may run the read as agent, without arguments.
READ_SUDOERS = f"/etc/sudoers.d/{READ_USER}"
READ_RULE = f'{READ_USER} ALL=({AGENT}) NOPASSWD: {READ_SCRIPT_PATH} ""\n'
#: A fixed literal: stop the timer, then end a tick under way (`systemctl stop`; it may be
#: rewriting the read user's keys); remove the units and the script, the read user's rule,
#: scripts and keys, and the user, even while a read runs (`--force`; absent is fine); then
#: record that it was turned off on purpose (#704). The log stays.
IDLE_STOP_OFF_CMD = (
    f"sudo systemctl disable --now {IDLE_STOP_UNIT}.timer 2>/dev/null; "
    f"sudo systemctl stop {IDLE_STOP_UNIT}.service 2>/dev/null; "
    f"sudo rm -f {_UNIT_DIR}/{IDLE_STOP_UNIT}.service {_UNIT_DIR}/{IDLE_STOP_UNIT}.timer "
    f"{IDLE_STOP_PATH} {READ_SUDOERS} {READ_SCRIPT_PATH} {READ_LOGIN} && "
    f"sudo rm -rf {READ_HOME} && {{ sudo userdel --force {READ_USER} 2>/dev/null; true; }} && "
    f"sudo systemctl daemon-reload && sudo mkdir -p {os.path.dirname(IDLE_STOP_OFF_RECORD)} && "
    f"sudo touch {IDLE_STOP_OFF_RECORD}"
)
#: A fixed literal (#715): a spare's idle stop, and nothing else, removed, where it is one: its
#: timer stopped, a tick under way ended, its units and script gone. Not off on purpose: no
#: record. The spare's log stays (`idle_stop.SPARE_LOG`). Prints `SPARE_TIMER_GONE` when it
#: removed one.
SPARE_TIMER_GONE = "---ZAB-SPARE-TIMER-REMOVED"
SPARE_TIMER_OFF_CMD = (
    f"if {_IS_SPARES}; then "
    f"sudo systemctl disable --now {IDLE_STOP_UNIT}.timer 2>/dev/null; "
    f"sudo systemctl stop {IDLE_STOP_UNIT}.service 2>/dev/null; "
    f"sudo rm -f {_SERVICE} {_TIMER} {IDLE_STOP_PATH} && sudo systemctl daemon-reload && "
    f"echo {SPARE_TIMER_GONE}; fi"
)
#: Every rollout (issue #461): after each boot, a waker's start included, `warm_cache.py` reads
#: the shared Mathlib and its toolchain into the page cache, so that a woken VM's first import
#: isn't cold (on the test VM, `import Mathlib` took 110 s without it, 10 s after it, 4.9 s
#: warm). Removed by `--uninstall`.
WARM_SCRIPT = pathlib.Path(__file__).resolve().parent / "warm_cache.py"
WARM_PATH = "/usr/local/lib/zab/warm_cache.py"
WARM_UNIT = "zab-warm-cache"
#: Its read caps, under the fleet's gp3 baseline of 125 MiB/s (131 MB/s) and 3000 IOPS, which the
#: bridge's and the agents' own reads share with it: cgroup v2 limits, which hold under any I/O
#: scheduler (Nitro's NVMe has none, so `ionice` alone would do nothing). Given for the root file
#: system and for Nitro's root disk by name: the same disk, so whichever systemd resolves applies.
WARM_READ_MAX = "80M"  # systemd's base 1000: 80 MB/s, about 60% of the bandwidth
WARM_IOPS_MAX = 1500  # half the IOPS: the tens of thousands of small `.trace`/`.hash` reads
WARM_DEVICES = ("/", "/dev/nvme0n1")
#: The script's own memory (its address space: about 0.5 GB at its peak, 0.2 GB resident), never
#: the page cache it fills, which `MemoryMax=` would count, cap and evict.
WARM_AS_MAX = "2G"
#: A fixed literal: stop and remove the unit and the script (absent is fine).
WARM_OFF_CMD = (
    f"sudo systemctl disable --now {WARM_UNIT}.service 2>/dev/null; "
    f"sudo rm -f {_UNIT_DIR}/{WARM_UNIT}.service {WARM_PATH} && sudo systemctl daemon-reload"
)

#: Fixed literals (no roster text): the staging directory, and the command of README.md §2
#: step 4, which needs the agent's runtime directory for `systemctl --user`.
MKTEMP_CMD = 'd=$(mktemp -d /tmp/zab-push.XXXXXX) && chmod 0755 "$d" && echo "$d"'
#: The release's install (#1934), run as agent by `bash -c`, its arguments uv's command; a fixed
#: literal. `uv tool install --force` removes the tool's environment before it downloads
#: the wheels. A `zab` starting from it meanwhile (the status read, the sentinel, an agent's, the
#: bridge's own late imports) writes its byte code there, and uv stops at `Directory not empty`,
#: neither release in place; a full disk or a lost network then does the same. So the old
#: environment is renamed aside first, whole, on its own file system: uv finds nothing to
#: remove, a program that still names the old path can't write into what is kept, and an install
#: that fails is undone by renaming it back, which takes no room on the disk. Its path, which its
#: scripts and the units name, never changes. Measured with uv 0.13.6, from 0.2.27 to 0.2.28,
#: `zab` started in a loop by 4 or 10 processes: 94 of 240 installs failed before, each leaving no
#: `zab`; 4 of 1360 so, each with 0.2.27 back and working (an importing `zab` makes the
#: directories of its byte code again), which `install_release`'s second try is for.
#: `uv-receipt.toml`, which uv writes last, marks an environment that uv finished. (uv removes one
#: in the order its directory is listed, so a VM broken before #1934 may still have it: set aside
#: as a whole one, and replaced by the next install that goes in.) One set aside by a run that was
#: killed stays the one to put back, until an install goes in; `ends` doesn't put it back, as a
#: signal that ends this script leaves uv writing there, to its end. The lock is for a run cut off
#: by its `ssh`, whose install goes on while another rollout begins.
INSTALL_SH = """\
t="$HOME/.local/share/uv/tools/zulip-agent-bridge"; b="$HOME/.local/share/uv/zab-before"
gone() { [ ! -e "$1" ] || { rm -rf "$b.gone"; mv -T "$1" "$b.gone" && rm -rf "$b.gone"; }; }
ends() {
  rc=$?
  if [ $rc != 0 ]; then
    "$HOME/.local/bin/zab" --version >/dev/null 2>&1 && echo ---ZAB-RUNS || echo ---ZAB-NONE
  fi
  exit $rc
}
mkdir -p "${b%/*}" && exec 9>>"$b.lock" || exit 1
flock -w 120 9 || { echo "error: another install of zab is running on this VM" >&2; exit 1; }
trap ends EXIT
if [ -f "$t/uv-receipt.toml" ]; then gone "$b" && mv -T "$t" "$b" || exit 1; fi
gone "$t" || exit 1
"$@"
rc=$?
if [ $rc = 0 ]; then gone "$b"; exit 0; fi
if [ -d "$b" ]; then
  for try in 1 2 3; do gone "$t"; mv -T "$b" "$t" && break; done 2>/dev/null
fi
exit $rc
"""
#: ... printed when it failed: the VM's `zab` runs all the same, or none does. Neither: it didn't
#: run to its end (`ssh` cut, a step before it failed, itself killed), or another install kept the
#: lock, which may have the release aside just then: so nothing is said of `zab`
ZAB_RUNS, ZAB_NONE = "---ZAB-RUNS", "---ZAB-NONE"
#: The bound on both tries of it together, as on the one before #1934, but that the second has at
#: least a minute: the restart timer's hour (`HEAL`) counts on it
INSTALL_S = 900.0
#: What a row whose install failed says of its VM: `{again}` is the command to send
INSTALL_KEPT = (
    "zab: the release this VM had is in place and runs; once the cause is gone, send {again} to "
    "its workshop's own bot"
)
INSTALL_LEFT_NONE = (
    "zab: none runs on this VM now, so its bridge can't start and its bots stop answering: send "
    "{again}, without if-idle, to its workshop's own bot; if that fails too, call the deployer"
)
INSTALL_UNSEEN = (
    "zab: the install's end wasn't seen, and it may go on there: in some minutes, send "
    "`!status {slug}`, which shows the release it runs, then {again}, to its workshop's own bot"
)
#: `sudo -u agent -H` changes HOME but keeps the cwd, and `ssh ubuntu@host` starts in
#: /home/ubuntu (0750 on Ubuntu 24.04), which agent cannot read: uv walks the cwd for its
#: configuration and fails with EACCES (codex round 3 on PR #47; the AMI builder does the
#: same `cd /`). Every command run as agent therefore starts with `cd /`.
AGENT_CWD = "/"
_SERVICE_ENV = (
    "uid=$(id -u agent) && sudo -u agent -H "
    "XDG_RUNTIME_DIR=/run/user/$uid DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$uid/bus "
    "bash -lc "
)
#: `zab service install` restarts only units whose text changed, so after `uv tool install`
#: replaced the binary the running bridge would keep the old code; restart it explicitly
#: before the doctor check (README.md §2 step 4; codex round 2 on PR #47).
#: The doctor runs whatever the install or restart did (PM on #211, P3): with `Type=notify` the
#: restart waits for READY and fails if the bridge doesn't start, and the row should then show the
#: doctor's checks and the restart's error rather than "service install / doctor" alone.
SERVICE_FAILED_MARK = "---ZAB-SERVICE-FAILED"
#: The line `zab service install` prints when it couldn't give a running Codex daemon its new
#: open-file limit with `prlimit` (#664; `service.limit_note`): the limit then applies at the
#: daemon's next start. A note of the row, not a failure. Matched whole, since it comes from
#: the VM.
LIMIT_NOTE_RE = re.compile(
    r"^codex-app-server(?:-[0-9]{1,3})?\.service: its open-file limit \([0-9]{1,8}\) "
    r"applies at its next start$",
    re.MULTILINE,
)
#: The line `zab service uninstall` prints for what it leaves under a unit's name and zab didn't
#: write (#1648; `service.left_note`, which a test holds this to), and the names a rollout's config
#: gives, one Codex daemon's: a note of the row each, not a failure. The sentinel's unit has
#: `SENTINEL_LEFT` below, whatever the VM's release, but only after an uninstall that succeeded:
#: after a failed one its line is read too (Codex round 2 on #1722). The VM's lines are only
#: compared with these, so whatever it prints makes one note a name at most (round 1).
LEFT_LINE = (
    "{0} left: not a unit file zab wrote; its unit, if running, may run on; "
    "to stop it: systemctl --user stop {0}"
)
LEFT_NAMES = ("zab.service", "codex-app-server.service", "zab-jobs.slice")
#: `zab sentinel`'s unit (#204), stopped and removed before the installed release's own `zab
#: service uninstall`, and after its `zab service install` if that didn't write it
#: (`_service_install`): a release before it, or its uninstall, would otherwise leave a sentinel
#: running that answers the participant's DMs. Only a unit zab wrote is read and removed, by the
#: units' own rule (`zab.commands.service.unit_text`, #1648): a regular file, no link, with no
#: other link, that begins with the marker. A FIFO held the uninstall until its timeout. A linked
#: one stays, and `zab service uninstall` (since #1435) then refuses, naming it.
#: Fixed literals, inside the single quotes of `bash -lc`. What `systemctl` says of it goes to
#: stdout: on stderr its `Removed "…"` was the row's failure text, and hid the cause (#1435).
_SENTINEL_UNIT = 'u="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/zab-sentinel.service"; '
_SENTINEL_RM = (
    'if [ -f "$u" ] && [ ! -L "$u" ] && [ "$(stat -c %h -- "$u")" = 1 ] && '
    'head -n 1 "$u" 2>/dev/null | grep -qxF "# Managed by zab service install"; then '
    'systemctl --user disable --now zab-sentinel.service; rm -f -- "$u"; '
    "systemctl --user daemon-reload; fi 2>&1"
)
SENTINEL_OFF = _SENTINEL_UNIT + _SENTINEL_RM
#: ... printed after an uninstall that succeeded and left something under that name, a FIFO or
#: someone's own file, which `zab service uninstall` of a release without `LEFT_LINE` doesn't
#: name; and the row's note then (#1648)
SENTINEL_LEFT_MARK = "---ZAB-SENTINEL-LEFT"
SENTINEL_LEFT = (
    "zab-sentinel.service left: not a unit file zab wrote; a sentinel already running runs on "
    "(as agent: systemctl --user stop zab-sentinel.service)"
)


def _service_install(install: str, then: str) -> str:
    """The service step: `install`, then `then` for the bridge, then the doctor whatever came of
    them. The sentinel goes only after an install that succeeded and didn't write its unit
    (#1435): every release that writes it replaces the file (a new inode, the old one in use until
    then) and restarts it, so it is removed only for a release without it, and never here
    after a failed install."""
    inode = '"$(stat -c %i "$u" 2>/dev/null)"'
    return _SERVICE_ENV + (
        f"'cd / && {{ {_SENTINEL_UNIT}i={inode}; {install} && {{ "
        f'[ {inode} != "$i" ] || {{ {_SENTINEL_RM}; }}; {then}; }} '
        f"|| echo {SERVICE_FAILED_MARK}; }}; zab doctor --service-env --json'"
    )


SERVICE_INSTALL_CMD = _service_install(
    "zab service install", "systemctl --user restart zab.service"
)
#: ... under `--if-idle`, whose run stopped the bridge (#996): `zab service install` queues its
#: start (`enable --now --no-block`), which `start` waits for, never a `restart` that would cut a
#: turn the first start began, as for a message held during the update (Codex round 4). With
#: `--keep-codex` (#1350): where it would restart or stop a Codex daemon, it leaves every daemon's
#: unit as it was and prints `CODEX_KEPT`. A release without the flag is refused before
#: any row (`KEEP_NEEDED`); one that refused it all the same exits 2, a failed service step, never a
#: plain install
SERVICE_INSTALL_IDLE_CMD = _service_install(
    "zab service install --keep-codex", "systemctl --user start zab.service"
)
#: The line `zab service install --keep-codex` prints when it kept the daemon's unit
#: (`zab.commands.service.CODEX_KEPT`, which a test holds this to), matched whole: it comes from
#: the VM. The row is installed but for its Codex daemon: `DAEMON_KEPT`, kind `codex-kept`
CODEX_KEPT = (
    "zab service: the Codex daemon runs on under its old unit: this install would have "
    "restarted or stopped it"
)
#: ... the row's note then, and the line under the table that counts such rows
DAEMON_KEPT = (
    "codex daemon kept: the bridge is on the new release, but its Codex daemon runs on under its "
    "old unit, which this install would have restarted or stopped: roll this row out without "
    "if-idle at a break, which applies the Codex units' changes"
)
#: ... and either's reason in a rollout's summary (`needs`)
DAEMON_KEPT_WHY = "its Codex daemon runs on under its old unit"
#: ... and the note when the service step failed after keeping it, or its doctor's answer never
#: came (a cut `ssh`, #1435): nothing said of the bridge
DAEMON_KEPT_FAILED = (
    "codex daemon kept: the service install left its Codex daemon's unit as it was, which it "
    "would have restarted or stopped, and the service step then failed or was cut off: roll this "
    "row out without if-idle at a break"
)
KEPT_LINE = (
    "VM(s) updated but for the Codex daemon, which runs on under its old unit: roll them out "
    "without if-idle at a break, which applies the Codex units' changes"
)
#: A release whose `zab service install` has no `--keep-codex` (`release_keeps_codex`): under
#: `--if-idle` the run is refused (`idle_refusal`), before any VM is reached or started (#1435)
KEEP_NEEDED = (
    "this release's service install can't keep the Codex daemon (it has no --keep-codex: a "
    "release before 0.2.27, or an early candidate of it): use !rollout without if-idle"
)
SERVICE_UNINSTALL_CMD = _SERVICE_ENV + (
    f"'cd / && {{ {SENTINEL_OFF}; zab service uninstall && "
    f'if [ -e "$u" ] || [ -L "$u" ]; then echo {SENTINEL_LEFT_MARK}; fi; }}\''
)
#: The doctor alone, for the retries below.
DOCTOR_CMD = _SERVICE_ENV + "'cd / && zab doctor --service-env --json'"
#: The agent CLIs' step (SPEC §8.3): its script; the bound it keeps on the VM for two downloads of
#: about 200 and 300 MB and an unpacking, past which it switches nothing (`agent_clis.install`);
#: and the wait for it, longer, so that a run no longer waited for can't switch the links later.
#: Both well under `!rollout`'s 1800 s (ADMIN; `zab.admin.actions.ROLLOUT_FLOOR_S`)
AGENT_CLIS_SCRIPT = pathlib.Path(__file__).resolve().parent / "agent_clis.py"
AGENT_CLIS_DEADLINE_S = 720
AGENT_CLIS_TIMEOUT_S = 900
#: The step's line when it replaced Codex: `agent CLIs: codex <old> → <pin>, …`, or the pin's
#: version with other bytes, `codex <pin> (not the pin's file) → <pin>` (#1413)
CODEX_MOVED = re.compile(r"agent CLIs: codex \S{1,60}(?: \(not the pin's file\))? → ")
#: The notes of a failed agent CLIs' step, which comes after the release and its config.toml:
#: when its failure line says it changed nothing, and when it may have changed some (it failed
#: after a switch, or its ssh was cut while the VM's run went on)
AGENT_CLIS_KEPT = (
    "agent CLIs: not replaced; the release and its config are installed, and the VM's CLIs "
    "work as before: roll this row out again"
)
AGENT_CLIS_PARTLY = (
    "agent CLIs: the step failed partway, so they may be partly replaced; the release and its "
    "config are installed: the doctor's version checks say which, and rolling this row out "
    "again finishes it"
)
#: `agent_clis_step`'s answer then: Codex may have been replaced, under a daemon of any version
CODEX_MAYBE = "?"
#: `restart_codex_step`'s note when the daemon restarted
CODEX_RESTARTED = "codex daemon restarted"
#: ... and in a dry run (#1051): what the apply does on an idle VM, which the dry run's `zab
#: status` answers as (`DRY_STATUS`); its answer to the restart itself is this line
CODEX_WOULD_RESTART = "codex daemon: would restart (if no Codex turn runs)"
#: `--restart-codex` (issue #214, the v0.2.0 migration): Codex threads loaded in the daemon before
#: the per-bot git identity keep their old shell environment until the daemon restarts (VERIFY on
#: #230), so the first rollout restarts it, only while no Codex turn runs. Both fixed literals.
CODEX_STATUS_CMD = _SERVICE_ENV + "'cd / && zab status --json'"
CODEX_RESTART_CMD = _SERVICE_ENV + "'systemctl --user restart \"codex-app-server*.service\"'"
#: The old bridge is stopped first: running, it would reconnect to the restarted daemon and
#: reopen its threads without the identity before the new one starts (codex on #234).
BRIDGE_STOP_CMD = _SERVICE_ENV + "'systemctl --user stop zab.service'"
BRIDGE_START_CMD = _SERVICE_ENV + "'systemctl --user start zab.service'"
#: ... without waiting for the unit's READY (`Type=notify`): `--if-idle`'s `finally` (#996)
BRIDGE_START_NB_CMD = _SERVICE_ENV + "'systemctl --user start --no-block zab.service'"
#: `--if-idle`'s admission gate (#996, SPEC §7.4.1), as agent: closed, with the turns admitted
#: before it read under its lock, as one JSON line; and opened again. Fixed literals.
GATE_CLOSE_CMD = _SERVICE_ENV + "'cd / && zab gate close'"
GATE_OPEN_CMD = _SERVICE_ENV + "'cd / && zab gate open'"
#: ... after a rollout to a release without `zab gate` (a rollback): the gate file this run made,
#: removed, so that a later release's bridge never finds it; that release's bridge reads none
GATE_FILE = f"{AGENT_HOME}/.local/state/zab/admission.gate"
GATE_RM_CMD = remote_chain(["sudo", "rm", "-f", "--", GATE_FILE])
#: `--if-idle`'s safety net (#996): a transient timer of agent's user manager, armed just before
#: this run stops the bridge, that starts it again an hour later, should the run die before its
#: own start (SIGKILL, the admin bots' restart); removed once the run has started the bridge, and
#: a no-op if it runs anyway. An hour is past a row's install in practice (the release's and the
#: agent CLIs' timeouts are 15 minutes each): a bridge started early would run a release half
#: installed. Fixed literals.
HEAL = "zab-rollout-heal"
HEAL_ON_CMD = _SERVICE_ENV + (
    f"'systemctl --user stop {HEAL}.timer 2>/dev/null; systemd-run --user --quiet --collect "
    f"--unit={HEAL} --on-active=60min /usr/bin/systemctl --user start zab.service'"
)
HEAL_OFF_CMD = _SERVICE_ENV + f"'systemctl --user stop {HEAL}.timer'"
#: A row whose release has no `zab gate`: never the racy check and stop in its place
NO_GATE = "no admission gate (zab < 0.2.27): use !rollout without if-idle"
#: ... and one whose zab has it while its running bridge, of an older release, doesn't
NO_GATED_BRIDGE = (
    "its running bridge has no admission gate (an older release still runs): use !rollout "
    "without if-idle"
)
#: The gate's answer says a participant's `!login` is under way (#1196), which the stop would cut
SIGNING_IN = "a !login sign-in under way"
#: `--if-idle`'s look at the Codex daemon (Codex round 7 on #1059; #996), one read
#: (`daemon_read_cmd`), as agent, who installs the units (Codex round 2 on #1312): agent_clis.py's
#: link, `~/.local/bin/codex` to `~/.local/lib/codex-<version>/bin/codex`; the daemon's unit as
#: `zab service install` wrote it, a regular file read to 64 KiB, far past zab's (under 1 KiB);
#: then from its login shell, which the install runs in, the zab installed (for `--auto-result`),
#: where it finds the programs whose directories the units' PATH holds (`PATH_NAMES`), and its
#: `CODEX_HOME`; and the config's paths resolved, as zab's loader resolves them. The service
#: install restarts the daemon when the unit it renders differs in more than the lines a reload
#: takes, which would end a sub-agent still running there (SPEC §8.4) that neither idle check
#: reads: for a release that moves the link, a unit behind its link (a rollout moved it, then
#: failed before its service step: the config resolves the link, so `ExecStart` names the
#: package), a unit another release's code wrote (`unit_revision`), or a config that changes
#: the daemon's inputs. Such a row is skipped (`codex_stays`).
DAEMON_MARK = "---ZAB-DAEMON-"
#: ... the unit, where `zab service install` writes it in agent's login shell
#: (`zab.commands.service.unit_directory`: `$XDG_CONFIG_HOME`, set or not, Codex round 3 on #1312)
UNIT_READ_MAX = 65536
#: The first line of every unit zab writes (`zab.commands.service.MARKER`, which a test holds
#: this to)
UNIT_MARKER = "# Managed by zab service install\n"
#: The unit's read (Codex round 8 on #1312), by the VM's system Python in agent's login shell,
#: a fixed literal: zab never reads, sends or keeps an agent's credential file (AGENTS.md §5.2,
#: SPEC §12), and the unit's path is the VM user's to plant. It opens the unit where the install
#: writes it (`zab.commands.service.unit_directory`: `$XDG_CONFIG_HOME`, set or not, else
#: `~/.config`) with `O_NOFOLLOW`, so a last component that is a link opens nothing, and with
#: `O_NONBLOCK`, so a FIFO can't hang it; then, on that descriptor, it requires a regular file
#: with one link (no hard link to another file) of at most `UNIT_READ_MAX` bytes, and sends its
#: bytes only if they begin with `UNIT_MARKER`. Anything else sends nothing, which reads as
#: `unread`, a skip. `O_NOFOLLOW` covers the last component alone: a parent that is a link
#: (`~/.config`, `~/.config/systemd/user`) is followed, as the install follows it, and can lead
#: the open to a file of that name elsewhere. What holds then is the rest: a regular file named
#: `codex-app-server.service`, unlinked elsewhere, beginning with zab's marker, which no agent's
#: credential file (`auth.json`, `.credentials.json`, a zuliprc) does.
UNIT_READ = "\n".join([
    "import os, stat, sys",
    'home = os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config"))',
    'path = os.path.join(home, "systemd/user/codex-app-server.service")',
    "try:",
    "    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY)",
    "    info, data = os.fstat(fd), b\"\"",
    "    regular = stat.S_ISREG(info.st_mode) and info.st_nlink == 1",
    f"    if regular and info.st_size <= {UNIT_READ_MAX}:",
    f"        while len(data) <= {UNIT_READ_MAX} and (chunk := os.read(fd, 65536)):",
    "            data += chunk",
    "except OSError:",
    "    sys.exit()",
    f"if len(data) <= {UNIT_READ_MAX} and data.startswith("
    + 'b"' + UNIT_MARKER.replace("\n", "\\n") + '"):',
    "    sys.stdout.buffer.write(data)",
])  # fmt: skip
#: The programs whose directories `zab service install` puts on the units' PATH after the
#: config's own, where its login shell finds them outside the directories it always puts last
#: (`zab.commands.service.service_path`, which a test holds these to)
PATH_NAMES = ("codex", "claude", "uv", "git", "gp")
PATH_STANDARD = (f"{AGENT_HOME}/.local/bin", "/usr/local/bin", "/usr/bin", "/bin")
_SECTIONS = ("LINK", "UNIT", "VERSION", "WHICH", "CODEX_HOME", "ZAB_CONFIG", "LOGIN_PATH", "PATHS")
#: The `service_env` keys push_config writes (`render_config_toml`, which a test holds to it):
#: a config's, whose lines `unit_revision` takes as one; any other's is the release's own
CONFIG_ENV = ("VIRTUAL_ENV", "ZAB_CLAUDE_RAW_LOG")
_DAEMON_SECTION = re.compile(re.escape(DAEMON_MARK) + f"({'|'.join(_SECTIONS)}|END)\n")
_CODEX_LINKED = re.compile(r"/codex-([0-9][0-9A-Za-z.+-]*)/bin/codex")
#: The lines of a unit that a running daemon takes at a reload, which `zab service install`
#: restarts it for no more (`zab.commands.service.reload_only`, which a test holds this to); an
#: `ExecStart=` or `Environment=` value, quoted as `zab.commands.service.quote` quotes one
_RELOADED = re.compile(r"^(?:LimitNOFILE|OOMPolicy)=.*\n", re.MULTILINE)
_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*+"')  # possessive: one frame (#828)
_ENV_LINE = re.compile(r'Environment="([A-Za-z_][A-Za-z0-9_]*)=(?:[^"\\]|\\.)*+"')
#: ... and the dry run's answer for the unit, which no VM's begins with (zab's units begin
#: `# Managed by zab service install`): the dry run reads no VM, and names every step
DRY_UNIT = "# dry run: no unit read"
#: How a skip for the daemon ends: the service install would restart it
DAEMON_RESTARTS = "the service install would restart it: use !rollout without if-idle"
#: A skip's text in the table, redacted and cut (`first_line`): a part of it is the VM's, such as
#: the Codex version its link names (#1350 item 10; the review of #1312, N7 a)
SKIP_SHOWN = 400
#: An `Environment=` name a skip may quote; another is said as `an Environment= line`
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
#: `systemctl is-active`'s other words for the bridge, which a skip may name (`gate_check`)
BRIDGE_STATES = frozenset({"activating", "deactivating", "inactive", "failed", "reloading"})
BRIDGE_DOWN = ("inactive", "failed")  # ... where waiting starts none, as a rule (#1938)
#: Prints the bridge's state ("active", "inactive", "failed", ...); exits 0 only when active.
BRIDGE_STATE_CMD = _SERVICE_ENV + "'systemctl --user is-active zab.service'"
#: `zab service install` starts codex-app-server.service, and the first doctor can run before
#: the daemon listens ("codex:connection: daemon unavailable"; Drew's rc3 rollout, where the unit
#: was up a few seconds later). While that is the case the doctor alone is retried every
#: DAEMON_POLL_S seconds for up to DAEMON_WAIT_S before the VM is reported. 15 s was too short
#: on a fresh t3.medium (the admin e2e's A18, Oct 15): the wait ends as soon as the daemon
#: answers, so a longer bound costs nothing when it is up.
DAEMON_WAIT_S = 60.0
DAEMON_POLL_S = 3.0
_STAGING_RE = re.compile(r"^/tmp/zab-push\.[A-Za-z0-9_]{6,}$")  # validates the mktemp output
#: The VM's own record of its owner, written by the first-boot script (../ami/README.md,
#: "First boot"): the participant JSON and the hostname, bracketed by markers so a missing file
#: cannot shift them. After the last one, for `short_of_room` (#1934): the KiB that agent can still
#: write, and the files that the agent CLIs' links go to (agent's home is 0750, so with sudo). A
#: read that fails prints nothing, nor does a link whose file is gone (`-e`).
OWNER_MARK = "---ZAB-OWNER-"
OWNER_CMD = (
    f"echo {OWNER_MARK}JSON; cat /etc/zab-participant.json 2>/dev/null; echo; "
    f"echo {OWNER_MARK}HOST; hostname; echo {OWNER_MARK}END; "
    f"df -k --output=avail {AGENT_HOME} 2>/dev/null; "
    f"sudo readlink -e -- {CODEX_BINARY} {CLAUDE_BINARY} 2>/dev/null; true"
)
#: The free space a rollout needs, in MB of 1024 KiB, by what it writes (#1934); without it, the
#: row fails before anything is changed. The image has `/tmp`, for the staged files, on the same
#: file system as agent's home. Measured with uv 0.13.6 on a tmpfs, from a release already there:
#: the wheel's install goes in with 9 MB free and fails with 8, a tag's (v0.2.28) with 64 and not
#: with 58. The agent CLIs' step holds at most 804 more, by its files' sizes (Codex 0.180.0's
#: package, 190 and 492 unpacked, then Claude Code 2.1.358's 311 beside the 492). The margins, 40
#: and about 140, are for larger releases and for what the VM's agents write meanwhile. Neither
#: refuses a healthy VM: a new one has over 30 GB free, and at 85% used, where automatic growth
#: starts (`zab.admin.autogrow`), the smallest disk, 80 GB, still has over 10.
ROOM_MB, ROOM_CLIS_MB = 100, 1000
#: `--adopt-spare`: rewrite the record and hostname of a spare VM for its new owner (ORGANIZERS
#: §7.2); the JSON arrives on stdin, the hostname is appended `shlex`-quoted (the login is
#: validated).
ADOPT_CMD = "sudo tee /etc/zab-participant.json >/dev/null && sudo hostnamectl set-hostname "
_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")  # aws_common's rule


# ------------------------------------------------------------------------------ config.toml


def _toml_value(value: Any) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{k} = {_toml_value(v)}" for k, v in value.items()) + " }"
    raise TypeError(f"unsupported TOML value: {type(value).__name__}")


def _table(lines: list[str], header: str, data: Mapping[str, Any]) -> None:
    lines.append(header)
    for k, v in data.items():
        lines.append(f"{k} = {_toml_value(v)}")
    lines.append("")


def config_fields(source: str | bytes, cls: str) -> set[str]:
    """The field names of the dataclass `cls` in a `zab/config.py` source (`ast`, no import),
    as `artifact_config` gives it: one that doesn't parse has none."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == cls:
            return {
                item.target.id
                for item in node.body
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)
            }
    return set()


#: The most push_config reads of a wheel's `zab/config.py` or `zab/pins.py`: the bot's own cap
#: (`zab.admin.kept._CONFIG`, which a test holds equal), far above any release's.
WHEEL_MEMBER_MAX = 1024 * 1024
#: The methods whose reads zipfile bounds by the bytes asked for: stored and deflated. It
#: decompresses an LZMA or bzip2 chunk whole, however much that makes (`zab.admin.kept._BOUNDED`,
#: #1258). No release's build uses another: hatchling deflates every member.
BOUNDED_METHODS = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
#: What a read of a wheel's member raises when that member is damaged, as the bot counts it
#: (`zab.admin.kept._DAMAGED`, which a test holds equal), less LZMA's `LZMAError`, a method
#: refused before the member is opened (`BOUNDED_METHODS`): an encrypted member's
#: `RuntimeError`, a deflate stream's `zlib.error`, truncated data's `EOFError`, flag bits 5 and
#: 6's `NotImplementedError` (#1286), a bad CRC's or local header's `zipfile.BadZipFile`, and
#: the `UnicodeDecodeError` of a local header that claims a UTF-8 name which isn't (#1335). The
#: last two were read here as no such member, so a damaged `zab/pins.py` rolled out as a release
#: without pins (#1299, #1335). `wheel_member` refuses them, never a release without pins.
#: Neither module is needed to run push_config (Codex round 1 on #1288). Without zlib, a deflated
#: member is refused for that before it is opened (`wheel_member`, round 2).
DAMAGED_READS: tuple[type[BaseException], ...] = (
    OSError, EOFError, RuntimeError, NotImplementedError, zipfile.BadZipFile, UnicodeDecodeError,
    *((zlib.error,) if zlib else ()),
)  # fmt: skip
#: What opening a wheel raises when it is damaged, as the bot counts it (`zab.admin.kept.lacking`
#: and `pins_refusal`, which a test holds to the same words): no end record or a bad central
#: directory (`zipfile.BadZipFile`), a central name that claims UTF-8 and isn't
#: (`UnicodeDecodeError`), or an entry that claims a version of the format past zipfile's
#: (`NotImplementedError`, Codex round 1 on #1343), each the only kind 600,000 random damages to
#: the central directory and end record raised in Python 3.12 to 3.14 but for these. They were read
#: here as an unknown `zab/config.py`, whose refusal named the tag's remedy, or the last ended in
#: a traceback (#1335). An OSError, such as no file at that path, is still unknown.
DAMAGED_OPENS = (zipfile.BadZipFile, UnicodeDecodeError, NotImplementedError)
#: Where `deploy.sh --wheel` places the admin server's wheels, which the bot passes as `--wheel`
#: (`zab.admin.actions.Layout.wheels`): a damaged one there has the server's remedy
#: (`another_copy`), and is checked against the SHA-256 deploy.sh recorded (`not_as_placed`).
SERVER_WHEELS = pathlib.Path("/var/lib/zab-admin/releases/wheels")
#: deploy.sh's record, where `place_wheel` notes each wheel it places with its SHA-256 (a `wheel`
#: line): `zab.admin.kept.DEPLOYS`, which a test holds equal (#1364).
DEPLOYS = pathlib.Path("/opt/zab-admin/deploys.jsonl")
HEX64 = re.compile(r"[0-9a-f]{64}")
#: The most bytes of a server wheel hashed (`not_as_placed`), as the bot bounds it
#: (`zab.admin.kept.WHEEL_MAX`, which a test holds equal): a larger file is a damaged copy.
WHEEL_MAX = 64 * 1024 * 1024
#: The names deploy.sh gives the wheels it places, as the bot has them (`zab.admin.kept._WHEEL`,
#: which a test holds equal).
PLACED_NAME = re.compile(
    r"zulip_agent_bridge-([0-9]+\.[0-9]+\.[0-9]+(?:rc[0-9]+)?)-py3-none-any\.whl"
)


class WheelRefused(ValueError):
    """A wheel's member that the bounds refuse (`wheel_member`), or a wheel that doesn't open
    (`artifact_file`), in words naming the remedy."""


class ReleaseRefused(ValueError):
    """The release's own `zab/config.py` or `zab/pins.py`, read back whole, that doesn't parse as
    Python compiles it (`compiled`, #1364): another copy of its wheel doesn't change it. Its
    words are the bot's (`zab.admin.kept._uncompiled`)."""


def recorded_sha256(name: str) -> object:
    """The SHA-256 deploy.sh recorded as it last placed the wheel `name` (`place_wheel`'s
    `wheel` line in `DEPLOYS`, #1364), as that line has it, whatever it is, "" for none or null
    (Codex rounds 3 and 4 on #1416: never an older line's in its place, nor read as no line
    naming it); None where no line names it, a wheel placed by
    hand, or no record at all, as the bot reads it (`zab.admin.kept.recorded_sha256`):
    `not_as_placed` refuses it (#1462). A record that is there and can't be read raises its
    OSError, never read as none (round 1)."""
    # Not `RECORDED_PY`'s rule (#1462 item 6), and it needs none: this reads `wheel` records
    # alone, which no reader of bootstrap or upgrade records reads, and the one other reader
    # of them, the bot's `zab.admin.kept.recorded_sha256`, reads them alike.
    # A record an append cut short doesn't parse and is skipped, here as by every reader, and
    # since #1460 it never joins the record after it. Since #1462 item 24, deploy.sh stops such a
    # run before it places the wheel; a wheel an earlier deploy.sh placed before a cut record
    # counts as one placed by hand, unless another whole record names it. The rule's other cases
    # (a `[`, a second `{`, a line that `json.loads` reads from bytes as UTF-16 or past a BOM)
    # are lines deploy.sh never writes.
    try:
        lines = DEPLOYS.read_bytes().splitlines()
    except FileNotFoundError:
        return None
    found = None
    for line in lines:
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(record, dict) and record.get("event") == "wheel":
            if record.get("wheel") == name:  # none or null is "", no SHA-256 (round 4)
                found = record.get("sha256") or ""
    return found


def not_as_placed(wheel: str) -> None:
    """`WheelRefused` for a wheel of the admin server's (`SERVER_WHEELS`, as `another_copy`
    resolves it) whose bytes aren't those deploy.sh placed, before any member is read (#1364),
    as the bot refuses it (`zab.admin.kept.not_as_placed`): every damage, a damaged name in the
    central directory included, which reads as no such member (the review of #1343, N1).
    A wheel that no line of deploy.sh's record names is refused too, whatever its bytes (#1462).
    Nothing where there is no file, which the readers say; nor for a wheel from anywhere else, a
    hand run's `dist/` one. A record that can't be read, and a wheel with a record that can't be
    read whole, are refused, in the bot's words (Codex round 1 on #1416)."""
    path = pathlib.Path(wheel)
    if path.parent.resolve() != SERVER_WHEELS.resolve():
        return
    try:
        recorded = recorded_sha256(path.name)
    except OSError as exc:
        raise WheelRefused(
            f"{path.name} can't be checked: {DEPLOYS}, deploy.sh's record of the wheels it "
            f"placed, can't be read ({type(exc).__name__}): make it readable as deploy.sh "
            "leaves it, root's, mode 0644 (where its mode is the cause, a deployer runs `ssh -t "
            f'"$HOST" sudo chmod 0644 {DEPLOYS}`), then try again'
        ) from None
    if recorded is None:
        if not os.path.lexists(wheel):
            return
        raise WheelRefused(
            f"{path.name} can't be checked: {DEPLOYS}, deploy.sh's record of the wheels it "
            f"placed, doesn't name it: {another_copy(wheel)}"
        )
    if not (isinstance(recorded, str) and HEX64.fullmatch(recorded)):
        raise WheelRefused(
            f"{path.name} can't be checked: the last line of {DEPLOYS} that records it holds "
            f"no SHA-256: {another_copy(wheel)}"
        )
    digest = hashlib.sha256()
    try:
        with open(wheel, "rb") as f:
            if (size := os.fstat(f.fileno()).st_size) > WHEEL_MAX:
                raise WheelRefused(
                    f"{path.name} is {size} bytes, over the {WHEEL_MAX} a check of a wheel "
                    "reads. If the release's own wheel is that large, give the fleet a smaller "
                    f"release; if not, this copy is damaged: {another_copy(wheel)}"
                )
            while chunk := f.read(1 << 20):
                digest.update(chunk)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise WheelRefused(
            f"{path.name} is damaged ({type(exc).__name__} reading it): {another_copy(wheel)}"
        ) from None
    if digest.hexdigest() != recorded:
        raise WheelRefused(
            f"{path.name} is damaged (its SHA-256 isn't the one deploy.sh recorded as it placed "
            f"it): {another_copy(wheel)}"
        )


def compiled(name: str, raw: bytes) -> ast.Module:
    """`raw`, the release's `zab/<name>`, parsed as Python compiles and imports it, from its
    bytes (#1364): a UTF-8 BOM, a coding declaration and what each allows. `ReleaseRefused`, in
    the bot's words (`zab.admin.kept._uncompiled`), for what Python refuses: a syntax error, a
    null byte, bytes its encoding doesn't decode, a BOM with another declared encoding, nesting
    too deep for the parser (a MemoryError or RecursionError, never a traceback: the review of
    #1343, N2), and what the compiler refuses of the parser's tree, a `return` outside a function
    say (Codex round 1 on #1416)."""
    try:
        tree = ast.parse(raw)
        compile(tree, "<unknown>", "exec", dont_inherit=True)
        return tree
    except SyntaxError as exc:
        why = f"doesn't parse: {exc}"
    except (RecursionError, MemoryError):
        why = "doesn't parse: too complex"
    except ValueError as exc:
        why = f"doesn't parse: {exc}"
    raise ReleaseRefused(
        f"the release's zab/{name}: {why}: give the fleet a release whose zab/{name} parses"
    )


def blank(raw: bytes) -> bool:
    """A file of whitespace alone, after a UTF-8 BOM: a release without pins
    (`zab.admin.kept._blank`)."""
    return not raw.removeprefix(codecs.BOM_UTF8).strip()


def git_show(tag: str, name: str, runner: Runner | None = None) -> bytes | None:
    """`git show <tag>:src/zab/<name>` in this checkout, its bytes as git gives them (#1364:
    never text with what isn't UTF-8 replaced); None where it fails. A test's `runner` gives
    text, taken as UTF-8."""
    argv = ["git", "-C", str(CHECKOUT), "show", f"{tag}:src/zab/{name}"]
    if runner is not None:
        res = runner(argv, timeout_s=30)
        return res.stdout.encode("utf-8") if res.ok else None
    try:
        done = subprocess.run(argv, capture_output=True, timeout=30, check=False)  # noqa: S603
    except (subprocess.TimeoutExpired, OSError):
        return None
    return done.stdout if done.returncode == 0 else None


def another_copy(wheel: str) -> str:
    """The remedy for a damaged copy of the wheel at `wheel`, whichever file it is (Codex round 1
    on #1279): the admin server's, which `deploy.sh --wheel` places again once this one is out
    of its directory, with the one command for both, as the bot's refusals say
    (`zab.admin.kept._again`, which says why, #1462); or the one a hand run
    passed, such as a `dist/` wheel, which only another copy in its place mends. Its directory
    is resolved as the open resolved it, links before `..`, which `os.path.abspath` would take
    first and so name another file (Codex round 2 on #1279)."""
    path = pathlib.Path(wheel)
    path = path.parent.resolve() / path.name
    if path.parent == SERVER_WHEELS.resolve():
        if not (m := PLACED_NAME.fullmatch(path.name)):
            return f"move it aside, out of {SERVER_WHEELS}/: deploy.sh places no wheel of that name"
        return (
            "move it aside, then have deploy.sh place and record it again. A deployer's one "
            f"command for both, on their machine (BOOTSTRAP §11): `cd ~/zab-v{m[1]} && ssh -t "
            '"$HOST" "echo | sudo flock /run/zab-admin-deploy.lock tee -a '
            "/opt/zab-admin/deploys.jsonl && sudo -u zab-admin mv --backup=numbered -t "
            f'{SERVER_WHEELS.parent} {SERVER_WHEELS}/{path.name}" && '
            'workshop/adminserver/deploy.sh --host "$HOST" --etc ~/zab-admin/etc --wheel '
            f"v{m[1]}`"
        )
    return (
        f"replace {path} with another copy of the release's wheel, such as one built again with "
        "uv build from its tag"
    )


def wheel_member(whl: zipfile.ZipFile, wheel: str, member: str) -> bytes:
    """The bytes of `whl`'s `member`, read as the bot reads it (`zab.admin.kept._member`,
    #1258; #1273), checked before it is opened: `WheelRefused` for a method not in
    `BOUNDED_METHODS`, and for a size its header lists over `WHEEL_MEMBER_MAX`, which may be
    the release's own file's or a damaged copy's, so the refusal names both remedies. A header
    that understates the size is read only to the size it lists: a bounded read, whose CRC
    fails (`zipfile.BadZipFile`) unless the header's CRC is that of the bytes read, as
    `kept._member` says (Codex round 1 on #1279). A read that fails (`DAMAGED_READS`), that
    CRC's included (#1299), and a local header's name that isn't the UTF-8 it claims (#1335), is
    a damaged copy, `WheelRefused` with its remedy (#1286). KeyError when there is no such
    member."""
    info = whl.getinfo(member)
    name = pathlib.Path(wheel).name
    if info.compress_type not in BOUNDED_METHODS:
        method = zipfile.compressor_names.get(info.compress_type, f"method {info.compress_type}")
        raise WheelRefused(
            f"{name} is damaged (its {member} is compressed with {method}, which no release's "
            f"build uses): {another_copy(wheel)}"
        )
    size = info.file_size
    if size <= WHEEL_MEMBER_MAX:
        if info.compress_type == zipfile.ZIP_DEFLATED and zlib is None:  # Codex rounds 2 and 3
            raise WheelRefused(  # on #1288: after the size's refusal, which another Python keeps
                f"this Python has no zlib, which reading {name}'s {member}, deflated, needs: run "
                "push_config with a Python that has it"
            )  # zipfile's own RuntimeError would read as damage (`DAMAGED_READS`)
        try:
            with whl.open(info) as f:
                raw = f.read(WHEEL_MEMBER_MAX + 1)
        except DAMAGED_READS as exc:
            raise WheelRefused(
                f"{name} is damaged ({type(exc).__name__} reading its {member}): "
                f"{another_copy(wheel)}"
            ) from None
        if len(raw) <= WHEEL_MEMBER_MAX:  # zipfile stops at the listed size
            return raw
        size = len(raw)
    raise WheelRefused(
        f"{name} lists its {member} at {size} bytes, over the {WHEEL_MEMBER_MAX} push_config "
        f"reads of it. If the release's own src/{member} is that long, give the fleet a release "
        f"whose {member} fits; if not, this copy is damaged: {another_copy(wheel)}"
    )


def artifact_file(
    wheel: str | None, tag: str, name: str, runner: Runner | None = None
) -> bytes | None:
    """The `zab/<name>` of what push_config is about to install, its bytes: read from the
    wheel, or from the tag in this checkout (`git_show`); None when unknown or absent. A wheel
    of the server's whose bytes aren't those deploy.sh placed is `WheelRefused` first
    (`not_as_placed`, #1364). A wheel's member is read with the bot's bounds (`wheel_member`,
    #1273): `WheelRefused`, before it is opened, for one that they refuse, which a `!rollout`
    doesn't check first for `zab/pins.py`, and for one whose read fails as the bot counts damage
    (`DAMAGED_READS`, #1286), a bad CRC or local header included (#1299). A wheel that doesn't
    open as the bot counts damage (`DAMAGED_OPENS`) is `WheelRefused` too, with the bot's words
    (#1335). No file at that path, and no such member, are unknown, as before. What the bytes
    are as Python is `compiled`'s."""
    if wheel:
        not_as_placed(wheel)
        try:
            whl = zipfile.ZipFile(wheel)
        except OSError:
            return None
        except DAMAGED_OPENS as exc:
            raise WheelRefused(
                f"{pathlib.Path(wheel).name} is damaged ({type(exc).__name__} opening it): "
                f"{another_copy(wheel)}"
            ) from None
        with whl:
            try:
                return wheel_member(whl, wheel, f"zab/{name}")
            except KeyError:
                return None
    if tag:
        return git_show(tag, name, runner)
    return None


def artifact_config(wheel: str | None, tag: str, runner: Runner | None = None) -> bytes | None:
    """The `zab/config.py` of what push_config is about to install; None when unknown.
    zab refuses unknown config keys, so a key may only go into a VM's config when the release
    installed there knows it (codex on #167: the admin checkout may differ from the artifact).
    One that doesn't parse as Python compiles it, from a wheel or a tag, is the release's
    (`compiled`, `ReleaseRefused`, #1364), as the bot refuses it (`zab.admin.kept.lacking`)."""
    raw = artifact_file(wheel, tag, "config.py", runner)
    if raw is not None:
        compiled("config.py", raw)
    return raw


def pins_source(wheel: str | None, tag: str, runner: Runner | None = None) -> bytes | None:
    """The `zab/pins.py` of what push_config is about to install (`artifact_file`), its bytes:
    None when there is none, or a blank one (`blank`). One that doesn't parse as Python compiles
    it, from a wheel or a tag, is `ReleaseRefused` (`compiled`, #1364), in the bot's words
    (`zab.admin.kept.pins_refusal`), never a release without pins (#1335)."""
    raw = artifact_file(wheel, tag, "pins.py", runner)
    if raw is None:
        return None
    compiled("pins.py", raw)
    return None if blank(raw) else raw


def release_pins(
    wheel: str | None, tag: str, runner: Runner | None = None
) -> agent_clis.Pins | None:
    """The agent CLIs' pins of what push_config is about to install, its `zab/pins.py` (SPEC
    §8.3), never this checkout's: None for a release without them, whose rollout leaves each
    VM's CLIs as they are. A file that names them wrongly is a ValueError, and one that doesn't
    parse is `ReleaseRefused` (`pins_source`)."""
    source = pins_source(wheel, tag, runner)
    return agent_clis.read_pins(source) if source is not None else None


def agent_clis_line(pins: agent_clis.Pins | None) -> str:
    """The one line push_config prints about the agent CLIs, which a plan's dry run shows. The
    dry run connects to nothing: what each VM had is in its row once it runs."""
    if pins is None:
        return "agent CLIs: left as they are (this release names no pins: zab/pins.py)"
    return (
        f"agent CLIs: codex {pins.codex}, claude {pins.claude}, the release's pins: a VM on "
        "another version gets them, and its row notes `codex <its version> → <pin>`; where Codex "
        "is replaced, its daemon restarts onto it, ending a Codex turn running then"
    )


#: The default models a release names in its `zab/pins.py` (#1074), by its names there.
MODEL_NAMES = {"CODEX_MODEL": "codex", "CLAUDE_MODEL": "claude"}
#: A model name as the agents take one: `gpt-6.2-astra`, `claude-fable-5-2`, `opus[1m]`.
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,99}")


def release_models(wheel: str | None, tag: str, runner: Runner | None = None) -> dict[str, str]:
    """The workshops' default models of what push_config is about to install (#1074, SPEC §5.3),
    by backend kind: the `CODEX_MODEL` and `CLAUDE_MODEL` its `zab/pins.py` names (`ast`, string
    literals only), never this checkout's. Only a release that names one gets it in its config:
    one from before 0.2.22 falls back only from an effort, and its Claude `open_session` would
    put the model on every session stored without one (SPEC §7.9). A name that isn't a model
    name is a ValueError, and a file that doesn't parse `ReleaseRefused` (`pins_source`)."""
    source = pins_source(wheel, tag, runner)
    if source is None:
        return {}
    tree = compiled("pins.py", source)
    found: dict[str, str] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in MODEL_NAMES
        ):
            name = node.targets[0].id
            value = node.value.value if isinstance(node.value, ast.Constant) else None
            if not isinstance(value, str) or not MODEL.fullmatch(value):
                raise ValueError(f"{name} is not a model name")
            found[MODEL_NAMES[name]] = value
    return found


def release_keeps_codex(wheel: str | None, tag: str, runner: Runner | None = None) -> bool:
    """Whether the `zab service install` of what push_config is about to install takes
    `--keep-codex` (#1350): its `zab/commands/service.py` (`artifact_file`, its bytes) registers
    the option with an `add_argument` call, read as Python compiles the file (`compiled`), never
    a mention in a comment or a string (Codex round 2 on #1414). One unknown doesn't: under
    `--if-idle` the run is refused (`KEEP_NEEDED`). One that doesn't compile is
    `ReleaseRefused`, and a wheel the bot refuses `WheelRefused`, as for the release's other
    files (Codex round 1)."""
    raw = artifact_file(wheel, tag, "commands/service.py", runner)
    if raw is None:
        return False
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_argument"
        and any(isinstance(a, ast.Constant) and a.value == "--keep-codex" for a in node.args)
        for node in ast.walk(compiled("commands/service.py", raw))
    )


def idle_refusal(keeps: bool, rendering: str | None) -> str:
    """Why no VM can take this release under `--if-idle`, "" if one may: its service install can't
    keep the Codex daemon (`KEEP_NEEDED`, #1350), or it renders the daemon's unit otherwise than
    this push_config predicts (`CODEX_DAEMON_RENDERING`; Codex round 5 on #1312; a release
    without one is taken as this one's). Both are the release's, the same on every row, so the
    run is refused before any VM is reached, or started by `--start-stopped` (#1435)."""
    if not keeps:
        return KEEP_NEEDED
    if rendering is not None and rendering != RENDERING:
        return (
            f"this release renders its Codex daemon's unit as rendering {rendering}, this "
            f"push_config predicts {RENDERING}, so it can't tell which VMs' daemons the service "
            "install would restart: use !rollout without if-idle"
        )
    return ""


#: A Codex daemon unit's revision, as `unit_revision` gives one
REVISION = re.compile(r"[0-9a-f]{16}")


def release_revision(
    wheel: str | None, tag: str, runner: Runner | None = None, name: str = "CODEX_DAEMON_REVISION"
) -> str | None:
    """The `CODEX_DAEMON_REVISION` (or `name`, `CODEX_DAEMON_RENDERING`) of what push_config is
    about to install (#996; `unit_revision`, `unit_rendering`), its `zab/pins.py`'s string
    literal (`ast`, as `release_models`): None for a release without one, before 0.2.27, whose
    daemon unit `--if-idle` takes as the VM's; one that doesn't read as one is `invalid`, which
    no unit's is. Read as `release_pins` reads it (`pins_source`, the review of #1343's re-review,
    N1): a file that doesn't parse is `ReleaseRefused`."""
    source = pins_source(wheel, tag, runner)
    if source is None:
        return None
    for node in compiled("pins.py", source).body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == [
            name
        ]:
            value = node.value.value if isinstance(node.value, ast.Constant) else None
            return value if isinstance(value, str) and REVISION.fullmatch(value) else "invalid"
    return None


def default_models_line(models: Mapping[str, str]) -> str:
    """The one line push_config prints about the default models (#1074), which a plan's dry run
    shows."""
    if not models:
        return "default models: the agents' own (this release names none)"
    named = ", ".join(
        f"{kind} {models[kind]}" if kind in models else f"{kind} its own"
        for kind in ("codex", "claude")
    )
    return f"default models: {named} (the release's)"


def supports_multi_party(config_source: str | bytes | None) -> bool:
    """Whether that release has `bridge.multi_party` (#35)."""
    return config_source is not None and "multi_party" in config_fields(
        config_source, "BridgeConfig"
    )


def supports_unmentioned(config_source: str | bytes | None) -> bool:
    """Whether that release has `bridge.unmentioned` (#878, 0.2.19)."""
    return config_source is not None and "unmentioned" in config_fields(
        config_source, "BridgeConfig"
    )


def unmentioned_line(rule: str | None, multi_party: bool | None) -> str:
    """The one line push_config prints about `bridge.unmentioned` (#1098), which a plan's dry
    run shows. `multi_party` False: the kill switch, under which neither rule applies (§4.5)."""
    if rule is None:
        return "unmentioned: absent from this release (key left out of config.toml)"
    what = {
        "last": "a message without a mention goes to the agent the topic's last mention named, "
        "or to both where none has been named yet",
        "all": "a message without a mention goes to both agents",
    }[rule]
    off = "; no effect while multi_party is OFF" if multi_party is False else ""
    return (
        f"unmentioned: {rule} ({what}; a participant's DM !unmentioned all|last overrides it "
        f"on their VM{off})"
    )


def raw_log_line(mode: str) -> str:
    """The one line push_config prints about Claude's raw log (`--claude-raw-log`), so that a
    row's own line, whose other settings are these lines', says every one of the five (Codex
    round 4 on #1152)."""
    if mode == "off":
        return "claude raw log: off (no raw stream recorded)"
    # what is written, and what it does where the release reads it: an old one ignores it
    # (Codex round 5 on #1152)
    what = "types and lengths" if mode == "meta" else "the lines too: the participant's work"
    return (
        f"claude raw log: {mode} (ZAB_CLAUDE_RAW_LOG={mode}: where the release reads it, each "
        f"turn's raw stream, {what})"
    )


def default_efforts_line(claude_effort: str) -> str:
    """The one line push_config prints about the efforts new sessions start at (#1098), which a
    plan's dry run shows."""
    return (
        f"default efforts: codex {CODEX_EFFORT}, claude {claude_effort} (new sessions; "
        "!effort changes a session's)"
    )


def supports_claude_steer(config_source: str | bytes | None) -> bool:
    """Whether that release has `[backends.claude] steer` (PM on issue #36, Fri Oct 9)."""
    return config_source is not None and "steer" in config_fields(config_source, "BackendConfig")


def claude_steer_line(steer: bool | None) -> str:
    """The one line push_config prints about Claude steering (issue #310): ON or OFF."""
    if steer is None:
        return "claude steer: OFF (absent from this release: key left out of config.toml)"
    if steer:
        return "claude steer: ON (messages sent during a Claude turn steer it)"
    return "claude steer: OFF (--no-claude-steer: messages sent during a Claude turn are held)"


def supports_worktree_post_create(config_source: str | bytes | None) -> bool:
    """Whether that release has `bridge.worktree_post_create` (issue #205)."""
    return config_source is not None and "worktree_post_create" in config_fields(
        config_source, "BridgeConfig"
    )


#: Every new topic worktree links its committed Lean projects to the shared Mathlib (#205).
WORKTREE_POST_CREATE = ["/usr/local/bin/lean-project", "--repair-all"]


def row_settings(given: list[str], slugs: set[str]) -> dict[str, dict[str, str]]:
    """`--row-setting`'s words (#1147): each row → its own settings, key → value. ValueError for a
    word not `SLUG:KEY=VALUE` of `ROW_SETTINGS`, a row not selected, or a row's key given twice."""
    out: dict[str, dict[str, str]] = {}
    for word in given:
        slug, colon, rest = word.partition(":")
        key, eq, value = rest.partition("=")
        if not (colon and eq) or value not in ROW_SETTINGS.get(key, ()):
            raise ValueError(
                f"--row-setting takes SLUG:KEY=VALUE, KEY one of {', '.join(ROW_SETTINGS)} with "
                f"a value it takes, not {word!r}"
            )
        slug = slug.lower()
        if slug not in slugs:
            raise ValueError(f"--row-setting names {slug!r}, which is not a selected row")
        mine = out.setdefault(slug, {})
        if key in mine:
            raise ValueError(f"--row-setting gives {slug}'s {key} twice")
        mine[key] = value
    return out


def row_options(opts: Options, own: Mapping[str, str], support: Mapping[str, bool]) -> Options:
    """A row's `Options` with its own settings (`--row-setting`, #1147), each read as main reads
    its flag, with `support`, whether the release has `multi-party`, `steer` and `unmentioned`
    (read once): multi-party left out of a release without the key, as steering off is;
    steering on and `unmentioned` refused there (ValueError), as their flags are when named."""
    changes: dict[str, Any] = {}
    if "multi-party" in own:
        on = own["multi-party"] == "on"
        changes["multi_party"] = on if support["multi-party"] else None
    if "steer" in own:
        on = own["steer"] == "on"
        if on and not support["steer"]:
            raise ValueError("steer=on: the release being installed has no [backends.claude] steer")
        changes["claude_steer"] = on if support["steer"] else None
    if "unmentioned" in own:
        if not support["unmentioned"]:
            raise ValueError("unmentioned: the release being installed has no bridge.unmentioned")
        changes["unmentioned"] = own["unmentioned"]
    if "raw-log" in own:
        changes["claude_raw_log"] = own["raw-log"]
    if "claude-effort" in own:
        changes["claude_effort"] = own["claude-effort"]
    return replace(opts, **changes)


def row_settings_line(slug: str, own: Mapping[str, str], mine: Options) -> str:
    """The line a row with settings of its own has among the run's first (#1147), from its
    `Options` as `row_options` read them: a key the release lacks is said to be absent, as the
    lines of the flags say it."""
    absent = {"multi-party": mine.multi_party is None, "steer": mine.claude_steer is None}
    words = ", ".join(
        f"{key}: absent from this release" if absent.get(key) else f"{key}={own[key]}"
        for key in ROW_SETTINGS
        if key in own
    )
    return f"row {slug}: {words} (its own; every other setting as the lines above)"


def multi_party_line(multi_party: bool | None) -> str:
    """The one line push_config prints about the switch (PM on #36, Mon 22:30)."""
    if multi_party is None:
        return "multi_party: absent from this release (key left out of config.toml)"
    if multi_party:
        return "multi_party: on (owner mentions required in channels with other participants)"
    return "multi_party: OFF (--no-multi-party: the behavior from before #35, no mention rule)"


def mention_after_line(seconds: int) -> str:
    """The one line push_config prints about `mention_after_s` (#711), which a plan's dry run
    shows."""
    if not seconds:
        return "mention after: 0 s (a turn that completes or fails mentions its owner, any length)"
    return (
        f"mention after: {seconds} s (a turn that ends after {seconds} s or more mentions its "
        "owner)"
    )


def default_lines(
    lean: bool, minutes: int | None, selected: set[str], woken: set[str]
) -> list[str]:
    """What the defaults of #704 will do, printed with the multi-party and steering lines, so
    that a plan's dry run says it: `lean`, `--lean-shared-default`; `minutes`, the default's
    idle stop, and `woken`, the `selected` rows whose waker is on."""
    out = []
    if lean:
        out.append(
            "shared Mathlib: by default, where a VM's isn't shared yet (only probed where it is)"
        )
    if minutes is not None:
        out.append(
            f"idle stop: by default {minutes} min, where the waker is on ({len(woken)} of "
            f"{len(selected)} VMs) and no timer is on, unless turned off on purpose"
        )
    return out


def default_project(row: Mapping[str, str]) -> str:
    """The row's checkout, the config's `bridge.default_project` (README.md §4)."""
    return f"~/work/{work_repo(dict(row))}"


def checkout_check(row: Mapping[str, str]) -> str:
    """The name of the doctor's check of `default_project`: `project:` and the path as the
    doctor resolves it, run as agent (`~` is agent's home)."""
    return "project:" + default_project(row).replace("~", AGENT_HOME, 1)


def checkout_absent_cmd(path: str) -> str:
    """Exits 0 only when nothing at all is at `path`, not even a dangling link: a checkout not
    cloned yet (#458). As root, which reads agent's home whatever its mode."""
    return remote_chain(["sudo", "test", "!", "-e", path], ["sudo", "test", "!", "-L", path])


def render_config_toml(
    row: Mapping[str, str],
    *,
    codex_binary: str = CODEX_BINARY,
    claude_binary: str = CLAUDE_BINARY,
    refserve_url: str = REFSERVE_URL,
    refserve_owner: str = REFSERVE_OWNER,
    multi_party: bool | None = None,
    claude_raw_log: str = "off",
    claude_steer: bool | None = None,
    worktree_hook: bool = False,
    mention_after_s: int = MENTION_AFTER_S,
    models: Mapping[str, str] | None = None,
    unmentioned: str | None = None,
    claude_effort: str = CLAUDE_EFFORT,
) -> str:
    """The workshop profile (SPEC §5.2, §5.3) for one participant, round-trippable by tomllib.

    Bots are allowed only for the participant (§2 "owner"): `allow_user_ids` with the Zulip ID
    once `zulip_provision.py` or `roster_sync.py` has recorded it, and then nothing else (#1459):
    the roster e-mail finds the participant once, and a config written after that admits nobody
    by it. Until then `allow_emails` with the roster e-mail, so that a participant who joins Zulip
    after the push is admitted without another push (issue #36). Codex runs with approvals off and
    full access, Claude with `bypassPermissions` (§5.3, §9.5: the VM is dedicated to the agent).
    Codex starts at effort `high` (Drew, Oct 4), Claude at `claude_effort`, `medium` by default
    (#1098): the Claude CLI
    never reports the effort it defaults to, so zab passes one and the status line can show it.
    `unmentioned`, `bridge.unmentioned` (#1098), is left out when None, for a release without
    the key. `models`, by backend kind, are the default models the
    release names (`release_models`, #1074), each written beside the effort; a kind without one
    gets none, and runs its agent's own default. Everything is named after
    the slug; the checkout is `~/work/<slug>` (README.md §4). The services get the workshop venv and
    Lean's `elan` on PATH directly: Ubuntu's `~/.bashrc` returns early in non-interactive shells, so
    the lines `build.sh` appends there never reach the agents' tool commands (PM's AMI v2 list,
    item 6). `[render] refserve_url` is the central file server (SPEC §10.7): a turn that links
    a file pushes its snapshot to the participant's repository, and its links point there. Its
    `refserve_owner` beside it is the GitHub organization that server serves, the workshop's
    `github_org` (#693): the bridge publishes no snapshot for a checkout outside it.
    """
    slug = slug_of(dict(row))
    models = models or {}
    if unmentioned is not None and unmentioned not in UNMENTIONED_RULES:
        raise ValueError(f"unmentioned {unmentioned!r} is not all or last")
    if claude_effort not in CLAUDE_EFFORTS:
        raise ValueError(f"claude effort {claude_effort!r} is not one of {CLAUDE_EFFORTS}")
    uid = (row.get("zulip_user_id") or "").strip()
    email = (row.get("email") or "").strip()
    if uid and not uid.isdigit():
        raise ValueError(f"{slug}: zulip_user_id {uid!r} is not a number")
    if not email and not uid:
        raise ValueError(f"{slug}: no e-mail in the roster (and no zulip_user_id) to allow")
    # the ID alone once recorded (#1459): the e-mail would admit whoever holds it now
    allow: dict[str, Any] = {"allow_user_ids": [int(uid)]} if uid else {"allow_emails": [email]}
    lines: list[str] = []
    bridge: dict[str, Any] = {
        "machine": slug,
        "default_project": default_project(row),
        # per backend, 20 turns a VM (#919; 4 from Oct 9, 2 before): a turn waiting on the
        # model uses little of the VM, and SPEC §7.10 says why 10 fits an m7a.2xlarge. A raise
        # raises status.py's MAX_ITEMS too (a test ties them), or `!status` cuts the turns
        "max_concurrent_turns": 10,
        "mention_after_s": mention_after_s,  # the workshop's (admin.toml; #711)
        # every topic in its own git worktree (Drew's rehearsal, issue #36, Mon 18:15): in one
        # shared checkout the agents overwrite each other's files and the turn diff mixes
        # topics; `!new --shared` still opts out, and sessions keep the mode they began in
        "default_workspace": "worktree",
        # participants may make their sandboxes public and add their agents to public channels
        # (Drew, issue #36, Tue 06:30); the agents still answer only their owner, and only when
        # mentioned in a channel with other people (bridge.multi_party). A session whose topic
        # moves into a public channel stays live instead of turning read-only
        "allow_public_channels": True,
        "service_path_prepend": ["~/venv/bin", "~/.elan/bin"],
        "service_env": {"VIRTUAL_ENV": "~/venv"},
    }
    if claude_raw_log != "off":
        # each Claude turn's raw stream to ~/.local/state/zab/raw/ (PM on issue #36, Wed 14:45):
        # `meta` records shapes and lengths only, `content` the lines themselves
        bridge["service_env"] = {**bridge["service_env"], "ZAB_CLAUDE_RAW_LOG": claude_raw_log}
    if multi_party is not None:
        # Multi-party channels (issue #35, Drew Mon 19:20); `--no-multi-party` is the
        # fleet-wide kill switch. None (the release has no such key) leaves it out: zab
        # refuses unknown keys
        bridge["multi_party"] = multi_party
    if unmentioned is not None:
        # who gets a message without a mention (#878): the workshops' `last` (#1098). None
        # (the release has no such key, before 0.2.19) leaves it out: zab refuses unknown keys
        bridge["unmentioned"] = unmentioned
    if worktree_hook:
        # issue #205: committed Lean projects in a new topic's worktree link the shared
        # Mathlib (`push_config.py --lean-shared` installs lean-project; without it the hook
        # only logs that it couldn't start). Only for releases that have the key
        bridge["worktree_post_create"] = WORKTREE_POST_CREATE
    _table(lines, "[bridge]", bridge)
    for kind in ("codex", "claude"):
        _table(
            lines,
            "[[bots]]",
            {
                "name": kind,
                "zuliprc": f"~/.config/zab/{kind}.zuliprc",
                "backend": kind,
                **allow,
            },
        )
    _table(
        lines,
        "[backends.codex]",
        {
            "kind": "codex",
            "binary": codex_binary,
            "connect": "daemon",
            "defaults": {
                "approval": "never",
                "sandbox": "danger-full-access",
                **({"model": models["codex"]} if "codex" in models else {}),
                "effort": CODEX_EFFORT,
            },
        },
    )
    _table(
        lines,
        "[backends.claude]",
        {
            "kind": "claude",
            "binary": claude_binary,
            "accounts": {"main": "~/.claude"},
            "default_account": "main",
            "defaults": {
                "approval": "bypassPermissions",
                **({"model": models["claude"]} if "claude" in models else {}),
                "effort": claude_effort,
            },
            # mid-turn steering (PM on issue #36, Fri Oct 9). `main()` passes True unless
            # `--no-claude-steer` (Drew, Oct 15, issue #310), written either way since releases
            # up to 0.2.3 default to off; None (the default, and a release without the key)
            # leaves it out, like the other release-dependent keys: zab refuses unknown keys
            **({} if claude_steer is None else {"steer": claude_steer}),
        },
    )
    if refserve_url:
        if not GITHUB_OWNER.fullmatch(refserve_owner):
            raise ValueError(f"refserve_owner {refserve_owner!r} is not a GitHub owner")
        # every release since 0.1.0rc6 has both keys; the owner written, never the bridge's
        # default, so that another organization's workshop gets its snapshots (#693)
        _table(lines, "[render]", {"refserve_url": refserve_url, "refserve_owner": refserve_owner})
    return "\n".join(lines).rstrip("\n") + "\n"


# -------------------------------------------------------------------------------- per VM


@dataclass(slots=True)
class VmResult:
    slug: str
    host: str
    installed: bool = False
    doctor_ok: bool | None = None  # None: no doctor output; True also when sign-in is pending
    doctor: list[dict[str, Any]] = field(default_factory=list)
    sign_in_pending: bool = False  # the only failing doctor checks are sign-in checks
    owner_pending: bool = False  # an unbound row's allowlist checks fail, and nothing else (#401)
    project_pending: bool = False  # --adopt-spare: the row's checkout isn't cloned yet (#458)
    failures: list[str] = field(default_factory=list)
    adopted: str = ""  # the spare this VM was, when --adopt-spare rewrote its record
    notes: list[str] = field(default_factory=list)  # reported, not failures
    skipped: str = ""  # --if-idle: why nothing was installed, `not idle (…)`; not a failure
    # --auto-result (#996): a skip's kind, a refusal's (`REFUSALS`) or `unread`, "" for in use;
    # the zab the VM ran before (`daemon_read_cmd`); its bridge's state at the end, once stopped
    # (null when unread); whether the release went in (`uv tool install`), its config or not
    kind: str = ""
    version: str | None = None
    active: bool | None = None
    released: bool = False
    # refused before any connection (#917, README.md §4): `refusal_kind`'s, for --auto-result
    refused: str = ""
    # --if-idle: the service install kept the Codex daemon's unit (`CODEX_KEPT`, #1350)
    daemon_kept: bool = False

    @property
    def ok(self) -> bool:
        return not self.failures and self.installed and bool(self.doctor_ok)


@dataclass(frozen=True, slots=True)
class Options:
    tag: str = ""  # one of tag and wheel is required (main)
    dry_run: bool = False  # `--dry-run`: `DryRunner` answers, `DRY_UNIT` its unit (#1350 item 9)
    wheel: str | None = None
    out_dir: pathlib.Path = OUT_DIR
    codex_binary: str = CODEX_BINARY
    claude_binary: str = CLAUDE_BINARY
    uv: str = UV
    uninstall: bool = False
    known_hosts: str = str(DEFAULT_KNOWN_HOSTS)
    addresses: Any = None  # the run's `admin_common.lookup` (#917): VMs named by their instance
    adopt_spares: frozenset[str] = frozenset()
    refserve_url: str = REFSERVE_URL
    refserve_owner: str = REFSERVE_OWNER  # the workshop's github_org (#693)
    multi_party: bool | None = None  # None: the installed release has no such key
    unmentioned: str | None = None  # bridge.unmentioned (#1098); None: left out (main decides)
    claude_effort: str = CLAUDE_EFFORT  # [backends.claude].defaults.effort (#1098)
    claude_raw_log: str = "off"  # off | meta | content (ZAB_CLAUDE_RAW_LOG)
    claude_steer: bool | None = None  # [backends.claude] steer; None: left out (main decides)
    idle_stop: int | None = None  # minutes; 0 removes the timer; None leaves it as it is
    restart_codex: bool = False  # restart the Codex daemon before the bridge, when idle (#214)
    if_idle: int | None = None  # minutes: only a VM idle that long is rolled out (#996)
    auto_result: bool = False  # --auto-result: a row's bridge state read at its end (#996)
    #: the release's `CODEX_DAEMON_REVISION` (`release_revision`), read under `--if-idle` (#996)
    daemon_revision: str | None = None
    agent_pins: agent_clis.Pins | None = None  # the release's (`release_pins`); None: left alone
    #: the release's default models by backend kind (`release_models`, #1074); none: left out
    default_models: Mapping[str, str] = field(default_factory=dict)
    worktree_hook: bool = False  # the release has bridge.worktree_post_create (#205)
    mention_after_s: int = MENTION_AFTER_S  # [bridge] mention_after_s, the workshop's (#711)
    lean_shared: bool = False  # share the workspace's Mathlib and install lean-project (#205)
    lean_reclaim: str = ""  # "report" or "apply": private Mathlib copies → the link (#205)
    # #704, the defaults of a rollout that names neither `lean_shared` nor `idle_stop`:
    lean_shared_default: bool = False  # `lean_shared` where the Mathlib isn't shared yet
    idle_stop_default: int = 0  # minutes, where no timer is set; 0: no default
    #: the rows whose waker is on, the default's alone → the instance the waker names, which
    #: must be the VM's; "" for any
    has_waker: Mapping[str, str] = field(default_factory=dict)


def idle_stop_units(minutes: int, *, spare: bool = False) -> dict[str, str]:
    """The service and timer behind `--idle-stop` (issue #207), by file name; a `spare`'s
    (#715, `spare_idle_stop.py`) runs `idle_stop.py --spare`, the flag last."""
    flag = f" {SPARE_FLAG}" if spare else ""
    what = "spare" if spare else "VM"
    service = (
        "[Unit]\n"
        f"Description=Power this {what} off when nobody uses it (zab issue #207)\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "TimeoutStartSec=120\n"
        f"ExecStart={VM_PYTHON} {IDLE_STOP_PATH} --minutes {int(minutes)}{flag}\n"
    )
    timer = (
        "[Unit]\n"
        "Description=Check once a minute whether this VM is idle (zab issue #207)\n\n"
        "[Timer]\n"
        "OnBootSec=1min\n"
        "OnUnitActiveSec=1min\n"
        "AccuracySec=5s\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return {f"{IDLE_STOP_UNIT}.service": service, f"{IDLE_STOP_UNIT}.timer": timer}


def read_user_files() -> dict[str, str]:
    """The status read, its user's login shell and its sudo rule (#507), by staged name."""
    rule = "# zab #507: the admin server's status read, as agent, and nothing else\n" + READ_RULE
    login = {"status_read_login": READ_LOGIN_TEXT}
    return {"status_read.sh": READ_SCRIPT, **login, f"{READ_USER}.sudoers": rule}


def idle_stop_on_cmd(staging: str) -> str:
    """Install the uploaded script and units as root and (re)start the timer; then the read user
    (#507): the read and the login shell that runs it, its sudo rule once `visudo` passes it, the
    user and its keys. Last, so that a failure there fails the step but leaves idle stop on.
    Once the timer runs, idle stop is no longer off on purpose: the record of that goes (#704)."""
    root = ["-o", "root", "-g", "root"]
    rule = f"{staging}/{READ_USER}.sudoers"
    return remote_chain(
        ["sudo", "install", "-D", *root, "-m", "0755", f"{staging}/idle_stop.py", IDLE_STOP_PATH],
        *[
            ["sudo", "install", *root, "-m", "0644", f"{staging}/{name}", f"{_UNIT_DIR}/{name}"]
            for name in idle_stop_units(0)
        ],
        ["sudo", "systemctl", "daemon-reload"],
        ["sudo", "systemctl", "enable", "--now", f"{IDLE_STOP_UNIT}.timer"],
        ["systemctl", "is-active", f"{IDLE_STOP_UNIT}.timer"],
        ["sudo", "rm", "-f", IDLE_STOP_OFF_RECORD],
        ["sudo", "install", *root, "-m", "0755", f"{staging}/status_read.sh", READ_SCRIPT_PATH],
        ["sudo", "install", *root, "-m", "0755", f"{staging}/status_read_login", READ_LOGIN],
        ["sudo", "visudo", "-cqf", rule],
        ["sudo", "install", *root, "-m", "0440", rule, READ_SUDOERS],
        ["sudo", VM_PYTHON, IDLE_STOP_PATH, "--setup-read-user"],
    )


def idle_stop_script_cmd(staging: str) -> str:
    """A running timer's script replaced by this release's (#655): the uploaded `idle_stop.py`
    installed as root, its units, and so its minutes, left as they are. The next tick runs it."""
    root = ["-o", "root", "-g", "root"]
    return remote_chain(
        ["sudo", "install", "-D", *root, "-m", "0755", f"{staging}/idle_stop.py", IDLE_STOP_PATH],
    )


def spare_idle_stop_on_cmd(staging: str) -> str:
    """A spare's idle stop (#715): the uploaded script and its units installed as root, the
    timer (re)started. No read user: status.py reads no spare, and the hand-over's
    `--idle-stop` sets it up with the row's (`idle_stop_on_cmd`)."""
    root = ["-o", "root", "-g", "root"]
    return remote_chain(
        ["sudo", "install", "-D", *root, "-m", "0755", f"{staging}/idle_stop.py", IDLE_STOP_PATH],
        *[
            ["sudo", "install", *root, "-m", "0644", f"{staging}/{name}", f"{_UNIT_DIR}/{name}"]
            for name in idle_stop_units(0)
        ],
        ["sudo", "systemctl", "daemon-reload"],
        ["sudo", "systemctl", "enable", "--now", f"{IDLE_STOP_UNIT}.timer"],
        ["systemctl", "is-active", f"{IDLE_STOP_UNIT}.timer"],
    )


def install_spare_idle_stop(
    host: str, spare: str, minutes: int, runner: Runner, *, known_hosts: str
) -> str:
    """`spare_idle_stop.py`'s work on one spare (#715), over SSH as ubuntu with `known_hosts`:
    the owner check, which must find the spare `spare` still (its record names no participant,
    its hostname is the spare's), then `idle_stop.py --spare --minutes N` and its units, staged
    and installed; the staging always removed. Why it failed, or "" once the timer runs."""

    def ssh(remote: str) -> list[str]:
        return ssh_argv(host, remote, known_hosts=known_hosts)

    def why(step: str, res: RunResult) -> str:
        return f"{step}: {first_line(res.stderr) or first_line(res.stdout) or res.exit_code}"

    if minutes < IDLE_STOP_MIN:
        return f"idle stop takes at least {IDLE_STOP_MIN} minutes"
    res = runner(ssh(OWNER_CMD), timeout_s=60)
    if not res.ok and OWNER_MARK not in res.stdout:
        return why("ssh", res)
    try:
        owner = parse_owner(res.stdout)
    except ValueError as exc:
        return str(exc)
    if owner.slug or owner.spare != spare or owner.hostname != f"ws-{spare}":
        said = owner.slug or owner.spare or "(no record)"
        return (
            f"the VM says it is {said!r} (hostname {owner.hostname!r}), not the spare {spare}: "
            "nothing installed"
        )
    res = runner(ssh(MKTEMP_CMD), timeout_s=60)
    staging = res.stdout.strip()
    if not res.ok or not _STAGING_RE.match(staging):
        return why("ssh", res) if not res.ok else f"ssh: unexpected staging {staging!r}"
    try:
        with tempfile.TemporaryDirectory(prefix="zab-spare-") as local:
            uploads = [(str(IDLE_STOP_SCRIPT), "idle_stop.py")]
            for name, text in idle_stop_units(minutes, spare=True).items():
                (pathlib.Path(local) / name).write_text(text)
                uploads.append((str(pathlib.Path(local) / name), name))
            for path, name in uploads:
                scp = scp_argv(path, host, f"{staging}/{name}", known_hosts=known_hosts)
                res = runner(scp, timeout_s=300)
                if not res.ok:
                    return why(f"scp {name}", res)
            res = runner(ssh(spare_idle_stop_on_cmd(staging)), timeout_s=120)
            return "" if res.ok else why("idle stop", res)
    finally:
        runner(ssh(remote_chain(["rm", "-rf", "--", staging])), timeout_s=60)


def warm_unit() -> str:
    """`zab-warm-cache.service` (issue #461): once per boot, after the boot's other units; the
    script waits for the bridge itself. `LimitAS=`, not `MemoryMax=`: the cache it reads is
    charged to its cgroup."""
    caps = "".join(
        f"IOReadBandwidthMax={dev} {WARM_READ_MAX}\nIOReadIOPSMax={dev} {WARM_IOPS_MAX}\n"
        for dev in WARM_DEVICES
    )
    return (
        "[Unit]\n"
        "Description=Read the agents' CLIs, the shared Mathlib, and Oscar where used, into the "
        "page cache after each boot (zab #461, #475, #483)\n"
        "After=multi-user.target\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart={VM_PYTHON} {WARM_PATH}\n"
        "Nice=19\n"
        "IOSchedulingClass=best-effort\n"
        "IOSchedulingPriority=7\n"
        f"{caps}"
        f"LimitAS={WARM_AS_MAX}\n"
        "TimeoutStartSec=30min\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )


def warm_on_cmd(staging: str) -> str:
    """Install the uploaded script and unit as root and enable the unit for the next boots
    (not now: the VM is up); then the script's dry run, which counts what it would read."""
    root = ["-o", "root", "-g", "root"]
    unit = f"{WARM_UNIT}.service"
    return remote_chain(
        ["sudo", "install", "-D", *root, "-m", "0755", f"{staging}/warm_cache.py", WARM_PATH],
        ["sudo", "install", *root, "-m", "0644", f"{staging}/{unit}", f"{_UNIT_DIR}/{unit}"],
        ["sudo", "systemctl", "daemon-reload"],
        ["sudo", "systemctl", "enable", "--quiet", unit],
        ["sudo", VM_PYTHON, WARM_PATH, "--dry-run"],
    )


def lean_shared_on_cmd(staging: str) -> str:
    """Install lean-project as root, then make the workspace's packages the shared copy."""
    root = ["-o", "root", "-g", "root"]
    return remote_chain(
        [
            "sudo",
            "install",
            "-D",
            *root,
            "-m",
            "0755",
            f"{staging}/lean-project",
            LEAN_PROJECT_PATH,
        ],
        ["sudo", VM_PYTHON, LEAN_PROJECT_PATH, "--install", LEAN_WORKSPACE],
    )


#: After a failed check, the workspace's packages go back where they were, writable as before.
LEAN_SHARED_UNDO_CMD = remote_chain(
    ["sudo", VM_PYTHON, LEAN_PROJECT_PATH, "--uninstall", LEAN_WORKSPACE]
)
#: After that, the agents' instructions still send new Lean projects to lean-project, which
#: refuses them with no shared copy (review on #262).
LEAN_ROLLED_BACK_WARNING = (
    "lean: WARNING: the agents' instructions name lean-project, which refuses new projects "
    "while no shared copy is installed: fix the check's failure and rerun --lean-shared"
)


def running_turns(stdout: str) -> int | None:
    """All running turns in `zab status --json`; None when the output can't be read."""
    for line in reversed(stdout.splitlines()):
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict) or "error" in data:
            return None
        return len([t for t in data.get("running_turns") or [] if isinstance(t, dict)])
    return None


def running_codex_turns(stdout: str) -> int | None:
    """Running Codex turns in `zab status --json`; None when the output can't be read."""
    for line in reversed(stdout.splitlines()):
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict) or "error" in data:
            return None
        sessions = {s.get("id"): s for s in data.get("sessions") or [] if isinstance(s, dict)}
        turns = data.get("running_turns") or []
        return sum(
            1
            for turn in turns
            if isinstance(turn, dict)
            and sessions.get(turn.get("session_id"), {}).get("backend") == "codex"
        )
    return None


def restart_codex_step(result: VmResult, runner: Runner, ssh: Any) -> bool:
    """`--restart-codex`: stop the old bridge, then restart the daemon unless a Codex turn runs.

    Never a failure: the caller's service step starts the new bridge either way. Returns whether
    the bridge was stopped, so that the caller can start it again if that step fails.
    """
    stop = runner(ssh(BRIDGE_STOP_CMD), timeout_s=120)
    if not stop.ok:
        detail = first_line(stop.stderr) or f"exit {stop.exit_code}"
        result.notes.append(f"codex daemon NOT restarted: the bridge didn't stop ({detail})")
        return False
    # with the bridge stopped no new turn can start; a Codex turn already running goes on in
    # the daemon, and its row still says so
    status = runner(ssh(CODEX_STATUS_CMD), timeout_s=60)
    running = running_codex_turns(status.stdout) if status.ok else None
    if running is None:
        result.notes.append("codex daemon NOT restarted: zab status unreadable; rerun later")
    elif running:
        result.notes.append(
            f"codex daemon NOT restarted: {running} Codex turn(s) running; "
            "rerun with --restart-codex when idle"
        )
    else:
        res = runner(ssh(CODEX_RESTART_CMD), timeout_s=120)
        if res.ok:  # systemctl prints nothing; the dry run, what the apply would do
            dry = res.stdout.strip() == CODEX_WOULD_RESTART
            result.notes.append(CODEX_WOULD_RESTART if dry else CODEX_RESTARTED)
        else:
            detail = first_line(res.stderr) or f"exit {res.exit_code}"
            result.notes.append(f"codex daemon restart failed: {detail}")
    return True


def agent_clis_cmd(staging: str, pins: agent_clis.Pins) -> str:
    """As agent: the uploaded `agent_clis.py install` with the release's pins."""
    script = f"{staging}/{AGENT_CLIS_SCRIPT.name}"
    flags = ["--codex", pins.codex, pins.codex_sha256, "--claude", pins.claude, pins.claude_sha256]
    if pins.codex_bin_sha256:  # a release before v0.2.27 has none (#1413)
        flags += ["--codex-bin-sha256", pins.codex_bin_sha256]
    flags += ["--deadline-s", str(AGENT_CLIS_DEADLINE_S)]
    return remote_chain(
        ["sudo", "chmod", "0644", script], as_agent(VM_PYTHON, script, "install", *flags)
    )


def agent_clis_step(result: VmResult, opts: Options, runner: Runner, staging: str) -> list[str]:
    """Every release rollout whose release has pins (SPEC §8.3): each agent CLI not at its pin
    replaced by it, as agent (`agent_clis.py`). Noted when it replaced one, quiet otherwise; a
    failure, after which that VM's CLIs are as they were, is recorded and holds nothing up.
    Returns, when it replaced Codex, the versions that zab's Codex daemon still runs, and
    `CODEX_MAYBE` when it failed partway and may have."""
    pins, kh = opts.agent_pins, opts.known_hosts
    if pins is None:
        return []
    name = AGENT_CLIS_SCRIPT.name
    scp = scp_argv(str(AGENT_CLIS_SCRIPT), result.host, f"{staging}/{name}", known_hosts=kh)
    res = runner(scp, timeout_s=300)
    if not res.ok:
        _fail(result, f"scp {name}", res)
        return []
    ssh = ssh_argv(result.host, agent_clis_cmd(staging, pins), known_hosts=kh)
    res = runner(ssh, timeout_s=AGENT_CLIS_TIMEOUT_S)
    if not res.ok:
        said = next((x for x in res.stderr.splitlines() if x.startswith("agent CLIs: ")), "")
        why = first_line(res.stderr) or f"exit {res.exit_code}"
        result.failures.append(first_line(said, 300) if said else f"agent CLIs: {why}")
        if said.rstrip().endswith("nothing changed"):
            result.notes.append(AGENT_CLIS_KEPT)
            return []
        result.notes.append(AGENT_CLIS_PARTLY)
        moved = f"; codex {pins.codex} installed" in said  # Claude's placement failed after
        return ["its previous version" if moved else CODEX_MAYBE]
    out = res.stdout.splitlines()
    line = next((first_line(x, 200) for x in out if x.startswith("agent CLIs: ")), "")
    if not line.startswith(agent_clis.CURRENT):
        result.notes.append(line or "agent CLIs: the step said nothing")
    if not CODEX_MOVED.match(line):  # Codex not replaced: its daemon's unit is as it was
        return []
    marked = [
        x.removeprefix(agent_clis.DAEMON_MARK) for x in out if x.startswith(agent_clis.DAEMON_MARK)
    ]
    return [v for v in marked if agent_clis.PIN.fullmatch(v) or v == "another binary"]


#: What a reason of the idle checks says when the VM's answer didn't read, or read without a
#: fact: no use was seen (`--auto-result`'s `unread`, Codex rounds 1 and 2 on #1312)
_UNREAD_REASONS = (USE_UNREAD, "the admission gate didn't close")


def unread_only(reasons: list[str]) -> bool:
    """Whether every reason of a skip is a fact that didn't read, none a use seen."""
    unknown = [r for r in reasons if r.startswith(_UNREAD_REASONS) or r.endswith(" unknown")]
    return bool(reasons) and len(unknown) == len(reasons)


def idle_check(result: VmResult, opts: Options, runner: Runner) -> bool:
    """`--if-idle` (#996), before any change: whether the VM is idle over the last `opts.if_idle`
    minutes (`idle_stop.not_idle`); if not, `result.skipped` says why, as `unread` where the
    VM's answer, or each fact the skip names, didn't read (`unread_only`)."""
    reasons = vm_in_use(runner, result.host, opts.known_hosts, opts.if_idle)
    result.skipped = f"not idle ({'; '.join(reasons)})" if reasons else ""
    result.kind = "unread" * unread_only(reasons)
    return not reasons


def config_paths(config: str) -> list[str]:
    """The paths of `config` that zab's loader resolves (`zab.config.load_config`), and the
    units take resolved: `service_path_prepend`, `service_env`'s `VIRTUAL_ENV`, and the Codex
    backend's `codex_home` and `socket` where it names them; each made absolute in agent's
    home, in that order, once each."""
    data = tomllib.loads(config)
    bridge = data.get("bridge", {})
    codex = next((b for b in data.get("backends", {}).values() if b.get("kind") == "codex"), {})
    named = [
        *bridge.get("service_path_prepend", []),
        bridge.get("service_env", {}).get("VIRTUAL_ENV", ""),
        codex.get("codex_home", ""),
        codex.get("socket", ""),
    ]
    return list(dict.fromkeys(_absolute(p) for p in named if p))


def _absolute(path: str) -> str:
    """A config's path as zab's loader makes it absolute (`~` agent's home, a relative one from
    the config's directory), before it resolves links."""
    if path == "~" or path.startswith("~/"):
        path = AGENT_HOME + path[1:]
    return os.path.normpath(os.path.join(ZAB_CONFIG_DIR, path))


def daemon_read_cmd(config: str) -> str:
    """`--if-idle`'s read of the Codex daemon for `config` (`DAEMON_MARK`'s note), as agent: an
    argument vector per section, joined with `shlex` (`remote_chain`); the config's paths are
    push_config's own, never the roster's."""
    m, paths = DAEMON_MARK, config_paths(config)
    agent = ["sudo", "-u", AGENT, "-H"]

    def login(script: str) -> str:
        """In agent's login shell as the install starts it (`_SERVICE_ENV`: its profile sees
        `XDG_RUNTIME_DIR` and the bus too, Codex round 5 on #1312); a fixed script."""
        return _SERVICE_ENV + shlex.quote(f"cd / && {script}")

    def env(name: str) -> str:
        return login(f"printenv {name} && echo set || echo unset")

    # the install's own lookup, `shutil.which`, which skips a file that isn't executable where
    # `type -P` names it (Codex round 5): the system Python, isolated, in the same shell
    names = ", ".join(f'"{n}"' for n in PATH_NAMES)
    which = f'import shutil; print(*(shutil.which(n) or "" for n in ({names},)), sep=chr(10))'
    find = shlex.join([VM_PYTHON, "-I", "-c", which])
    # the unit's marker inside the login shell, after its profile's greeting (Codex round 4);
    # the unit itself only as `UNIT_READ` takes it (round 8)
    unit = f"echo {m}UNIT && " + shlex.join([VM_PYTHON, "-I", "-c", UNIT_READ])  # round 8
    resolve = [remote_chain([*agent, "realpath", "-m", "--", *paths])] if paths else []
    return "; ".join([
        f"echo {m}LINK", remote_chain([*agent, "readlink", "-f", "--", CODEX_BINARY]), login(unit),
        f"echo {m}VERSION", login("zab --version"),
        f"echo {m}WHICH", login(find), f"echo {m}CODEX_HOME", env("CODEX_HOME"),
        f"echo {m}ZAB_CONFIG", env("ZAB_CONFIG"), f"echo {m}LOGIN_PATH", login("printenv PATH"),
        f"echo {m}PATHS", *resolve, f"echo {m}END",
    ])  # fmt: skip


@dataclass(frozen=True, slots=True)
class DaemonRead:
    """`daemon_read_cmd`'s answer: where the Codex link leads, the daemon's unit, the zab, where
    agent's login shell finds each of `PATH_NAMES` ("" where it doesn't), its `CODEX_HOME`
    (its value and `set`, or `unset`), the config's paths resolved (one line each), its
    `ZAB_CONFIG` and PATH."""

    link: str = ""
    unit: str = ""
    version: str | None = None
    found: tuple[str, ...] = ()
    home: tuple[str, ...] = ()
    resolved: tuple[str, ...] = ()
    config: tuple[str, ...] = ()  # its `ZAB_CONFIG`, as `home`
    login_path: str = ""  # its PATH


def parse_daemon_read(stdout: str) -> DaemonRead:
    """`daemon_read_cmd`'s sections, each ending at the next marker, even one a unit without a
    last newline runs into; one missing is empty, as in `parse_owner`. Of the login shell's, the
    last lines count, as of `--version`. A marker that repeats, which only a section's own text
    can make (each real one is printed once: a unit or a profile printing one, say), makes the
    whole answer unread, a skip (#1350 item 2; the re-review of #1312, 7472255974)."""
    found = _DAEMON_SECTION.split(stdout.replace("\r", ""))
    if len(set(found[1::2])) != len(found[1::2]):  # a marker inside a section: not ours
        return DaemonRead()
    part = dict.fromkeys(_SECTIONS, "")
    part |= dict(zip(found[1::2], found[2::2], strict=True))
    link, version = part["LINK"].strip().splitlines(), part["VERSION"].strip().splitlines()
    login = part["LOGIN_PATH"].strip().splitlines()
    return DaemonRead(
        link=link[0].strip() if link else "",  # a login shell's greeting may follow it
        unit=part["UNIT"],
        version=zab_version(version[-1]) if version else None,
        found=tuple(part["WHICH"].splitlines()),
        home=tuple(part["CODEX_HOME"].split("\n")[:-1]),  # its value, if set; `set` or `unset`
        resolved=tuple(part["PATHS"].splitlines()),
        config=tuple(part["ZAB_CONFIG"].split("\n")[:-1]),
        login_path=login[-1] if login else "",
    )


def _set(lines: tuple[str, ...]) -> tuple[bool, str | None]:
    """A login shell's answer to `printenv NAME && echo set || echo unset`, its last lines:
    whether it answered, and the value, None where unset."""
    if lines[-1:] == ("unset",):
        return True, None
    return (True, lines[-2]) if lines[-1:] == ("set",) and len(lines) > 1 else (False, None)


def unit_values(unit: str) -> tuple[list[str], list[tuple[str, str]]] | None:
    """A unit's `ExecStart=` arguments and `Environment=` assignments, in order, read back as
    systemd reads what `zab service install` writes (`zab.commands.service.quote`: each value
    JSON-quoted, `%` doubled, and `$` too in a command); None without an `ExecStart=`, or with
    a line that doesn't split."""
    argv: list[str] = []
    env: list[tuple[str, str]] = []
    try:
        for line in unit.splitlines():
            key, eq, value = line.partition("=")
            if eq and key == "ExecStart":
                argv = [a.replace("%%", "%").replace("$$", "$") for a in shlex.split(value)]
            elif eq and key == "Environment":
                env += [tuple(w.replace("%%", "%").partition("=")[::2]) for w in shlex.split(value)]
    except ValueError:
        return None
    return (argv, env) if argv else None


def _masked(command: str) -> str:
    """`ExecStart=`'s quoted arguments with what a config gives them as `…`: the executable, and
    a socket after `unix://`. The release's own, `app-server` and `--listen`, are kept (Codex
    round 3 on #1312)."""
    first = True

    def mask(found: re.Match[str]) -> str:
        nonlocal first
        if first:
            first = False
            return '"…"'
        return '"unix://…"' if found.group(0).startswith('"unix://') else found.group(0)

    return _QUOTED.sub(mask, command)


#: `unit_rendering` of the daemon's unit that this push_config's prediction is made for: its
#: checkout's `zab service install` (`zab/pins.py`'s `CODEX_DAEMON_RENDERING`, held equal by a
#: test with `daemon_inputs`' own against `units()`). A release that renders it otherwise
#: (another PATH's making, say) is one whose units this push_config can't predict: `--if-idle`
#: skips every row (Codex round 5 on #1312), until the admin server runs that release's.
RENDERING = "b1ebc8cd49721734"


def unit_rendering(unit: str) -> str:
    """The first 16 hex digits of the SHA-256 of a daemon unit as rendered, whole, but for the
    lines a reload takes (`_RELOADED`): of the fixed config's, a release's renderer."""
    return hashlib.sha256(_RELOADED.sub("", unit).encode()).hexdigest()[:16]


def unit_revision(unit: str) -> str:
    """A Codex daemon unit's revision (`zab/pins.py`'s `CODEX_DAEMON_REVISION`, #996): the first
    16 hex digits of the SHA-256 of what its release's code writes in it, so that two units
    differ in it where `zab service install` would rewrite one as the other with no config's
    change between: the unit without the lines a reload takes (`_RELOADED`), `ExecStart=`'s
    executable and socket as `…` (`_masked`), PATH's and CODEX_HOME's values as `…`, and a run of
    the lines a config's `service_env` gives (`CONFIG_ENV`) as one, values hidden; any other
    `Environment=` line is the release's own, kept whole (Codex round 4 on #1312). What a config
    gives the unit is compared apart (`daemon_changes`)."""
    out: list[str] = []
    for line in _RELOADED.sub("", unit).split("\n"):  # as the installer strips them (round 8)
        if line.startswith("ExecStart="):
            line = "ExecStart=" + _masked(line.removeprefix("ExecStart="))
        elif (found := _ENV_LINE.fullmatch(line)) and found.group(1) in ("PATH", "CODEX_HOME"):
            line = f'Environment="{found.group(1)}=…"'
        elif found and found.group(1) in CONFIG_ENV:  # a config's (Codex round 4 on #1312)
            line = 'Environment="…"'
            if out and out[-1] == line:
                continue
        out.append(line)
    return hashlib.sha256("\n".join(out).encode()).hexdigest()[:16]


def daemon_inputs(config: str, read: DaemonRead) -> tuple[list[str], list[tuple[str, str]]] | None:
    """What `config` gives the Codex daemon's unit, as `zab service install` renders it on the
    VM (`zab.commands.service.units`), from `read`: its arguments after the binary, and its
    `Environment=` assignments in order: PATH whole (`service_path`: the config's directories,
    those where agent's login shell finds `PATH_NAMES` outside `PATH_STANDARD`, then those),
    `service_env`'s, `CODEX_HOME` (the config's, else the login shell's, else agent's
    `~/.codex`, Codex round 2 on #1312), the config's paths resolved on the VM as its loader
    resolves them (round 1). None when the read lacks a line of either list; of the login
    shell's, the last ones count."""
    paths, where, (answered, home) = (
        config_paths(config),
        read.found[-len(PATH_NAMES) :],
        _set(read.home),
    )
    if len(where) != len(PATH_NAMES) or len(read.resolved) != len(paths) or not answered:
        return None
    resolved = dict(zip(paths, read.resolved, strict=True))
    data = tomllib.loads(config)
    bridge = data.get("bridge", {})
    codex = next((b for b in data.get("backends", {}).values() if b.get("kind") == "codex"), {})

    def real(path: str) -> str:
        return resolved[_absolute(path)] if path else ""

    found = [str(pathlib.PurePosixPath(f).parent) for f in where if f]
    path = [*map(real, bridge.get("service_path_prepend", [])),
            *(d for d in found if d not in PATH_STANDARD), *PATH_STANDARD]  # fmt: skip
    home = "~/.codex" if home is None else home
    for tilde in ("~", f"~{AGENT}"):  # `Path.expanduser`, in agent's home (#1350 item 4)
        if home == tilde or home.startswith(f"{tilde}/"):
            home = AGENT_HOME + home[len(tilde) :]
            break
    home = str(pathlib.PurePosixPath(home))  # as `str(Path(…))`: `/srv/codex/` is `/srv/codex`
    env = [("PATH", ":".join(dict.fromkeys(path)))]
    env += [(k, real(v) if k == "VIRTUAL_ENV" else v)
            for k, v in bridge.get("service_env", {}).items()]  # fmt: skip
    env.append(("CODEX_HOME", real(codex.get("codex_home", "")) or home))
    return ["app-server", "--listen", "unix://" + real(codex.get("socket", ""))], env


def daemon_changes(
    argv: list[str], env: list[tuple[str, str]], want: tuple[list[str], list[tuple[str, str]]]
) -> list[str]:
    """What the service install would change in the daemon's unit, whose `ExecStart=` and
    `Environment=` are `argv` and `env`, to give it `want` (`daemon_inputs`): its `socket` (or
    its `ExecStart`), each assignment added, removed or changed, by name, and else their order."""
    args, wanted = want
    keys = [k if _ENV_NAME.fullmatch(k) else "an Environment= line"
            for k in sorted(set(dict(env)) | set(dict(wanted)))
            if dict(env).get(k) != dict(wanted).get(k)]  # fmt: skip
    if env != wanted and not keys:
        keys = ["the order of its Environment= lines"]
    changed = ["socket" if argv[1:3] == args[:2] else "ExecStart"] * (argv[1:] != args)
    return list(dict.fromkeys(changed + keys))


def shadowed(found: str, read: DaemonRead) -> bool:
    """Whether the link the agent CLIs' step makes in `~/.local/bin`, before the service install,
    would change where agent's login shell finds a program now `found` outside the directories
    PATH always ends with, and so the units' PATH (Codex rounds 3 and 4 on #1312): `~/.local/bin`
    comes first on its PATH; an unread PATH counts as so. A pre-filter, as the rest of
    `codex_stays` (#1350): a link or a profile can make the install find it elsewhere, which only
    the install's own `--keep-codex` sees."""
    where = str(pathlib.PurePosixPath(found).parent) if found else ""
    if not where or where in PATH_STANDARD:
        return False
    login = [str(pathlib.PurePosixPath(d)) for d in read.login_path.split(":") if d]
    local = PATH_STANDARD[0]
    if not login:
        return True
    return local in login and (where not in login or login.index(local) < login.index(where))


def _quote(value: str, *, command: bool = False) -> str:
    """A unit's value as `zab.commands.service.quote` writes it, which a test holds this to:
    `%` doubled, and `$` too in a command, then JSON-quoted."""
    value = value.replace("%", "%%")
    return json.dumps(value.replace("$", "$$") if command else value, ensure_ascii=False)


def respelled(unit: str, exe: str, want: tuple[list[str], list[tuple[str, str]]]) -> list[str]:
    """Where `unit` spells its `ExecStart=` or `Environment=` lines otherwise than `zab service
    install` would write the same values (`_quote`): a lone `%` where it writes `%%`, say, which
    `unit_values` reads alike, while the install rewrites the text (Codex round 6 on #1312).
    `["the spelling of its values"]`, or none."""
    args, env = want
    lines = unit.splitlines()
    command = "ExecStart=" + " ".join(_quote(a, command=True) for a in [exe, *args])
    environment = [f"Environment={_quote(f'{k}={v}')}" for k, v in env]
    same = [x for x in lines if x.startswith("ExecStart=")] == [command] and [
        x for x in lines if x.startswith("Environment=")
    ] == environment
    return [] if same else ["the spelling of its values"]


def codex_stays(result: VmResult, opts: Options, runner: Runner, ssh: Any, config: str) -> bool:
    """`--if-idle`, before the gate (Codex round 7 on #1059; #996): whether the row may go on,
    from one read (`daemon_read_cmd`). The guarantee that no Codex daemon is restarted, which
    would end a sub-agent zab's checks can't see (SPEC §8.4), is the release's own service
    install, `zab service install --keep-codex` (#1350): it leaves every daemon's unit as it was
    where it would restart or stop one, and says so (`CODEX_KEPT`); a release without it is
    refused before any row (`idle_refusal`). The checks here are a pre-filter: they skip
    a row untouched, as `codex-restart`, where the change can be known before anything is
    installed, so that it isn't updated all but its daemon: the release's pins move its Codex; the
    daemon's `ExecStart` names another package than the link; the unit isn't what this
    release's code writes, by its `CODEX_DAEMON_REVISION` (`unit_revision`); `config`, the
    config.toml this run installs, changes the daemon's inputs (`daemon_changes`); the install
    would read another config (`ZAB_CONFIG` in its login shell); the release's agent CLIs' links
    would move a program the units' PATH names (`shadowed`). A row whose link, unit, paths or
    login shell's answers can't be read, or whose unit is longer than `UNIT_READ_MAX`, is
    skipped as `unread`. The read also gives the zab the VM runs (`result.version`)."""
    res = runner(ssh(daemon_read_cmd(config)), timeout_s=60)
    read = parse_daemon_read(res.stdout) if res.ok else DaemonRead()
    result.version = read.version
    found = _CODEX_LINKED.search(read.link)
    pins = opts.agent_pins
    if pins is not None and not (found and found.group(1) == pins.codex):
        now = f"Codex {found.group(1)}" if found else "its Codex unread"
        result.skipped = (
            f"{now}, and this release's {pins.codex} would restart its daemon: use !rollout "
            "without if-idle"
        )
        result.kind = "codex-restart" if found else "unread"
        return False
    if read.unit.strip() == DRY_UNIT and opts.dry_run:  # outside one, unread (#1350 item 9)
        return True
    whole = len(read.unit.encode("utf-8", "replace")) <= UNIT_READ_MAX
    values = unit_values(read.unit) if read.link and whole else None
    want, (answered, other) = daemon_inputs(config, read), _set(read.config)
    if values is None or want is None or not answered:
        # the fact that didn't read (#1350 item 10; the review of #1312, N7 b): the link, the
        # unit, or the login shell's answers the unit's values are predicted from
        what = (
            "Codex" if not read.link
            else "Codex daemon's unit" if values is None
            else "login shell's answers (where it finds the programs, CODEX_HOME, ZAB_CONFIG, "
            "the config's paths)"
        )  # fmt: skip
        result.skipped = f"its {what} unread, so {DAEMON_RESTARTS.replace('would', 'may')}"
        result.kind = "unread"
        return False
    argv, env = values

    def named(path: str) -> str:
        found = _CODEX_LINKED.search(path)
        return f"Codex {found.group(1)}" if found else "another binary"

    revision = unit_revision(read.unit)
    if other is not None:  # as `load_config` takes ZAB_CONFIG, from the install's `cd /`; a
        # `..`, which `resolve()` takes after a link, never normalized away (Codex round 5)
        config_path = AGENT_HOME + other[1:] if other[:2] == "~/" else other  # not `named`, the
        # formatter above, which a row both sets and trails its link would call (Codex round 6)
        parts = config_path.split("/")
        other = "" if ".." in parts else os.path.normpath(os.path.join("/", config_path))
    where = dict(zip(PATH_NAMES, read.found[-len(PATH_NAMES) :], strict=True))
    moved = [n for n in ("codex", "claude") if pins is not None and shadowed(where[n], read)]
    if moved:  # PATH once the links shadow them, which must be the unit's too (Codex round 5)
        linked = tuple(f"{PATH_STANDARD[0]}/{n}" if n in moved else where[n] for n in PATH_NAMES)
        after = daemon_inputs(config, replace(read, found=linked))
        moved = moved if after is None or dict(after[1])["PATH"] != dict(env).get("PATH") else []
    if other is not None and other != f"{ZAB_CONFIG_DIR}/config.toml":  # Codex round 4
        result.skipped = (
            "its login shell sets ZAB_CONFIG, so the service install would read another config "
            f"than this run's, and may change its Codex daemon's unit: {DAEMON_RESTARTS}"
        )
    elif argv[0] != read.link:
        result.skipped = (
            f"its Codex daemon runs {named(argv[0])}, its link {named(read.link)}: "
            f"{DAEMON_RESTARTS}"
        )
    elif moved:  # Codex round 3 on #1312
        result.skipped = (
            f"its login shell finds {moved[0]} outside {PATH_STANDARD[0]}, where this release's "
            f"agent CLIs link it, which would change its Codex daemon's PATH: {DAEMON_RESTARTS}"
        )
    elif opts.daemon_revision is not None and revision != opts.daemon_revision:
        result.skipped = (
            f"its Codex daemon's unit is of revision {revision}, this release's "
            f"{opts.daemon_revision}: {DAEMON_RESTARTS}"
        )
    elif changed := daemon_changes(argv, env, want) or respelled(read.unit, read.link, want):
        shown = ", ".join(changed[:4]) + ", …" * (len(changed) > 4)
        result.skipped = f"its Codex daemon's unit would change ({shown}): {DAEMON_RESTARTS}"
    else:
        return True
    result.kind = "codex-restart"
    return False


def gate_check(result: VmResult, opts: Options, runner: Runner, ssh: Any) -> tuple[bool, bool]:
    """`--if-idle`, under this run's hold (#996, SPEC §7.4.1): the admission gate closed, and the
    turns admitted before it, zab's activity over the last `opts.if_idle` minutes and the jobs,
    read under its lock (`idle_stop.in_use`). (Whether the VM is still idle, its gate left closed
    for the bridge's stop; whether this run closed it.) If not idle, `result.skipped` says why.
    No other check runs here: a hold is this run's own by now, and a login or the load can't
    start a turn behind the gate. A `!login` sign-in under way is in the gate's answer
    (`sign_in`, #1196), and none begins behind it; an answer without `sign_in`, from a build of
    the gate before #1196, says nothing of one, and is skipped as `sign-ins unknown` (#1223,
    Codex on #1214): that build's bridge may wait for a code. A bridge not yet `active` is
    starting (the waker's boot, or `--start-stopped`'s), and is skipped (review of #1059, N1):
    whether it honors the gate is sure only once it runs. `zab gate close` fails, the gate
    opened again, unless the running bridge holds the gate's mark: one of a release before the
    gate, as after a rollout that installed the new zab but not its config, would admit turns
    all the same (`NO_GATED_BRIDGE`, Codex round 4)."""
    state = runner(ssh(BRIDGE_STATE_CMD), timeout_s=60).stdout.strip().splitlines()
    if state[-1:] != ["active"]:
        word = state[-1] if state and state[-1] in BRIDGE_STATES else "unknown"
        result.skipped = f"not idle (its bridge is {word}, not active)"
        result.kind = "unread" * (word == "unknown")  # its state didn't read (Codex round 2)
        return False, False
    res = runner(ssh(GATE_CLOSE_CMD), timeout_s=120)
    if res.exit_code == 2 and "invalid choice" in res.stderr:  # zab's argparse: no `zab gate`
        result.skipped, result.kind = NO_GATE, "no-gate"
        return False, False
    if not res.ok and '"NoGatedBridge"' in res.stdout:  # opened again, and once more by `reopen`
        result.skipped, result.kind = NO_GATED_BRIDGE, "no-gated-bridge"
        return False, True
    lines = res.stdout.strip().splitlines()
    try:
        answer = json.loads(lines[-1]) if res.ok and lines else None
    except ValueError:
        answer = None
    if isinstance(answer, dict) and answer.get("gate") == "closed":
        window = (opts.if_idle or 0) * 60.0
        reasons = in_use({**answer, "logins": []}, window=window)
        signing = answer.get("sign_in")  # none: a gate before #1196, which can't say (#1223)
        if signing is not False:  # true, or anything else: the VM controls the answer
            reasons.append(SIGNING_IN if signing is True else "sign-ins unknown")
    else:
        why = first_line(res.stderr or res.stdout, 80) or f"exit {res.exit_code}"
        reasons = [f"the admission gate didn't close ({why})"]
    result.skipped = f"not idle once the gate closed ({'; '.join(reasons)})" if reasons else ""
    # a gate that can't say whether a sign-in is under way is this release's for good; an
    # answer that didn't read, or read without a fact, saw no use (Codex round 2 on #1312)
    unknown = "sign-ins unknown" in reasons
    result.kind = "sign-ins-unknown" if unknown else "unread" * unread_only(reasons)
    return not reasons, True


def as_agent(*argv: str) -> list[str]:
    """`sudo -u agent -H bash -lc 'cd / && <argv>'`: HOME set, cwd readable, values quoted."""
    inner = f"cd {shlex.quote(AGENT_CWD)} && {shlex.join(list(argv))}"
    return ["sudo", "-u", AGENT, "-H", "bash", "-lc", inner]


def lean_reclaim_cmd(apply: bool) -> str:
    """As agent: report (or, with `apply`, reclaim) private Mathlib copies in ~/work."""
    flags = ["--apply"] if apply else []
    return remote_chain(as_agent("lean-project", "--reclaim", *flags, LEAN_RECLAIM_DIR))


def lean_check_cmd() -> str:
    """As agent: a Mathlib file and a comparator run through the shared packages (the page
    cache may be cold), then the same file again, warm."""
    return remote_chain(
        as_agent("lean-project", "--check", "--comparator", "--max-seconds", str(LEAN_CHECK_MAX_S)),
        as_agent("lean-project", "--check"),
    )


def daemon_starting(doctor: list[dict[str, Any]]) -> bool:
    """A doctor result that only says the Codex daemon is not listening yet."""
    return any(not c.get("ok") and "daemon unavailable" in str(c.get("detail", "")) for c in doctor)


def parse_doctor(stdout: str) -> list[dict[str, Any]] | None:
    """`zab doctor --json` prints one JSON list; `service install` may print lines before it."""
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line.startswith("["):
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, list):
            return data
    return None


def service_error(stderr: str) -> str:
    """A failed service step's text: `zab service`'s own error line, whatever a login shell or
    systemd printed before it (#1435), else the first line, such as systemd's of the bridge."""
    own = [x for x in stderr.splitlines() if x.startswith("zab service failed: ")]
    return first_line(own[0] if own else stderr) or "failed"


def failure(res: RunResult) -> str:
    return first_line(res.stderr) or first_line(res.stdout) or f"exit {res.exit_code}"


def _fail(result: VmResult, step: str, res: RunResult) -> None:
    result.failures.append(f"{step}: {failure(res)}")


def uv_error(res: RunResult) -> str:
    """What a failed uv said (`uv_said`), not its progress, `Resolved 9 packages in 111ms`, which
    comes first; without an `error:` line, as after ssh's own failure, the first line (#1934)."""
    return uv_said(res.stderr) or failure(res)


def install_argv(opts: Options, source: str) -> list[str]:
    """`uv tool install --force <source>` as agent, the old release set aside (`INSTALL_SH`)."""
    uv = (opts.uv, "tool", "install", "--force", source)
    return as_agent("bash", "-c", INSTALL_SH, "zab-install", *uv)


def rollout_again(opts: Options, slug: str, *, idle: bool = True) -> str:
    """The command that a row names to send again: a run of idle VMs alone never names one that
    would cut a turn, unless without `idle`. With the run's words that the bot doesn't keep for
    the row, as it does the five settings (#1147)."""
    placed = PLACED_NAME.fullmatch(pathlib.Path(opts.wheel or "").name)
    words = [opts.tag or (f"v{placed[1]}" if placed else "vX.Y.Z"), slug]
    words += ["lean-shared"] * opts.lean_shared + ["restart-codex"] * opts.restart_codex
    words += ["if-idle"] * (idle and opts.if_idle is not None)
    words += [f"idle-stop={opts.idle_stop}"] * (opts.idle_stop is not None)
    return f"`!rollout {' '.join(words)}`"


def install_release(result: VmResult, opts: Options, runner: Runner, ssh: Any, cmd: str) -> bool:
    """The release's install, `cmd`, and once more if uv failed (#1934): not after a failure of
    `ssh` itself or its timeout, when the first may still run there, nor after SIGTERM. A second
    try is a note of the row. After a last failure, a note says what the VM runs, and what to
    send."""
    end = time.monotonic() + INSTALL_S
    res = runner(ssh(cmd), timeout_s=INSTALL_S)
    if 0 < res.exit_code < 255 and not TERMINATED.is_set():
        first = uv_error(res)
        res = runner(ssh(cmd), timeout_s=max(60.0, end - time.monotonic()))
        went = "went in at the second try" if res.ok else "tried twice"
        result.notes.append(f"uv tool install: {went}; the first: {first}")
    if res.ok:
        return True
    result.failures.append(f"uv tool install: {uv_error(res)}")
    said = res.stdout.split()
    if ZAB_RUNS not in said and ZAB_NONE not in said and res.exit_code == 143:
        return False  # not sent: SIGTERM came before it (`terminable`)
    note = (
        INSTALL_KEPT if ZAB_RUNS in said else INSTALL_LEFT_NONE if ZAB_NONE in said
        else INSTALL_UNSEEN
    )  # fmt: skip
    # where no `zab` runs, `if-idle` would skip the VM
    again = rollout_again(opts, result.slug, idle=note is not INSTALL_LEFT_NONE)
    result.notes.append(note.format(again=again, slug=result.slug))
    return False


@dataclass(frozen=True, slots=True)
class VmOwner:
    """What a VM says about itself: `/etc/zab-participant.json` plus its hostname."""

    slug: str
    spare: str
    hostname: str
    github: str = ""  # the login whose SSH keys the first boot imported for agent ("" for none)
    free_mb: int | None = None  # what agent can still write; None: not read
    clis: frozenset[str] = frozenset()  # the files its agent CLIs' links go to, as far as read


def parse_owner(stdout: str) -> VmOwner:
    """The record behind `OWNER_CMD`; a missing or unreadable file is an empty record."""
    text = stdout.replace("\r", "")
    try:
        json_part = text.split(f"{OWNER_MARK}JSON", 1)[1].split(f"{OWNER_MARK}HOST", 1)[0]
        host_part = text.split(f"{OWNER_MARK}HOST", 1)[1].split(f"{OWNER_MARK}END", 1)[0]
    except IndexError:
        raise ValueError("owner check: unexpected output") from None
    slug = spare = github = ""
    if json_part.strip():
        try:
            data = json.loads(json_part)
        except json.JSONDecodeError:
            raise ValueError("owner check: /etc/zab-participant.json is not JSON") from None
        if not isinstance(data, dict):
            raise ValueError("owner check: /etc/zab-participant.json is not an object")
        # records written before the slug (first boots from rc3 and earlier) name the login
        github = str(data.get("github") or "").strip()
        slug = str(data.get("slug") or github.lower()).strip()
        spare = str(data.get("spare") or "").strip()
    host_lines = host_part.strip().splitlines()
    host = host_lines[-1].strip() if host_lines else ""
    rest = text.partition(f"{OWNER_MARK}END")[2].split()
    free = next((int(word) // 1024 for word in rest if re.fullmatch(r"[0-9]{1,15}", word)), None)
    clis = frozenset(word for word in rest if word.startswith("/"))
    return VmOwner(slug, spare, host, github, free_mb=free, clis=clis)


def owner_problem(owner: VmOwner, slug: str, *, adopt: bool, github: str = "") -> str | None:
    """None when the VM belongs to `slug`, else why nothing may be copied to it.

    A spare is accepted only with `--adopt-spare <slug>` (the caller then rewrites its record);
    any other VM must carry exactly this slug in its record and in its hostname, and the GitHub
    login it records (whose SSH keys its first boot imported for `agent`) must be the roster's,
    or none: after a login was corrected or removed in the roster, copying the bots' keys there
    would hand them to the previous account (codex round 7 on #97).
    """
    if owner.spare and not owner.slug:
        if adopt:
            return None
        return (
            f"VM is the spare {owner.spare!r} (hostname {owner.hostname!r}); "
            f"use --adopt-spare {slug} to hand it over"
        )
    if owner.slug.casefold() != slug.casefold():
        return (
            f"VM belongs to {owner.slug or '(no record)'!r} (hostname {owner.hostname!r}), "
            f"not {slug!r}: nothing copied; check the roster's ip column"
        )
    if owner.hostname.casefold() != f"ws-{slug}".casefold():
        return f"VM hostname is {owner.hostname!r}, expected ws-{slug}: nothing copied"
    if owner.github and owner.github.casefold() != github.casefold():
        now = f"{github!r} in the roster" if github else "no GitHub login in the roster"
        return (
            f"VM records GitHub login {owner.github!r}, whose SSH keys it imported for agent, but "
            f"{now}: nothing copied. As ubuntu, empty /home/agent/.ssh/authorized_keys, remove "
            "/etc/cron.d/zab-import-key"
            + (f", run `sudo -u agent ssh-import-id gh:{github}`" if github else "")
            + f', and set "github" to {github!r} in /etc/zab-participant.json; then rerun'
        )
    return None


def short_of_room(result: VmResult, opts: Options, owner: VmOwner) -> bool:
    """Whether the VM has too little free space for this rollout (`ROOM_MB`, #1934), from the
    owner check's read: the row then fails, and a note says what to do. More is needed unless
    both CLIs are seen at the release's pins; an unread or a dangling link is none. But under
    `--if-idle`, a Codex seen at another version gets no CLI: its row is skipped (`codex_stays`).
    An unseen one isn't always: a link to the pin's path whose file is gone passes there, and
    the CLIs' step then installs Codex. A CLI at the pin's path that is another file (`agent_clis`,
    by SHA-256) isn't seen here: that step fails by itself on a full disk, and leaves the CLIs
    as they were. A VM whose space wasn't read isn't refused for it."""
    pins, at = opts.agent_pins, agent_clis.Layout(AGENT_HOME)
    need = ROOM_MB
    if pins is not None:
        pinned = {f"{at.lib}/codex-{pins.codex}/bin/codex", f"{at.versions}/{pins.claude}"}
        codex = [found[1] for path in owner.clis if (found := _CODEX_LINKED.search(path))]
        skipped = opts.if_idle is not None and codex not in ([], [pins.codex])
        need = ROOM_MB if pinned <= owner.clis or skipped else ROOM_CLIS_MB
    if owner.free_mb is None or owner.free_mb >= need:
        return False
    result.failures.append(
        f"disk: {owner.free_mb} MB free, and this rollout needs {need} MB: nothing was changed on "
        "this VM"
    )
    then = f"send {rollout_again(opts, result.slug)} to its workshop's own bot"
    if owner.spare:  # `!rollout` refuses a VM whose record isn't rewritten yet
        then = "go on with the hand-over from this step (ORGANIZERS §7.2)"
    result.notes.append(
        f"disk: grow it (`!grow-disk {result.slug} NGB`) or free some space, then {then}"
    )
    return True


def rollout_vm(row: Mapping[str, str], opts: Options, runner: Runner) -> VmResult:
    """README.md §2, steps 1 to 4, on one VM; stops at the first failed step, always cleans up
    staging."""
    result = VmResult(slug=slug_of(dict(row)), host="")
    runner = noting(runner, result.notes)  # a connect that took a retry (#1009)
    try:
        result.host = host_of(row, opts.addresses)
    except ValueError as exc:
        result.failures.append(str(exc))
        result.refused = refusal_kind(exc)
        return result
    host = result.host
    kh = opts.known_hosts

    def ssh(remote: str) -> list[str]:
        return ssh_argv(host, remote, known_hosts=kh)

    if opts.uninstall:
        res = runner(ssh(SERVICE_UNINSTALL_CMD), timeout_s=180)
        if res.ok:
            result.installed = True
            result.doctor_ok = True
            if SENTINEL_LEFT_MARK in res.stdout.split():
                result.notes.append(SENTINEL_LEFT)
        else:
            _fail(result, "service uninstall", res)
        names = LEFT_NAMES if res.ok else (*LEFT_NAMES, "zab-sentinel.service")
        said, lines = res.stdout.splitlines(), map(LEFT_LINE.format, names)
        result.notes += [f"{line} (as agent)" for line in lines if line in said]
        res = runner(ssh(WARM_OFF_CMD), timeout_s=60)  # the rollout's warm-up unit (#461)
        if not res.ok:
            _fail(result, "warm-up removal", res)
        return result

    keys, note = keys_dir(opts.out_dir, row)
    if note:
        result.notes.append(note)
    rcs = {kind: keys / f"{kind}.zuliprc" for kind in ("codex", "claude")}
    for kind, path in rcs.items():
        if not path.is_file():
            result.failures.append(f"missing {kind} zuliprc: run zulip_provision.py first")
            continue
        try:  # before any file is sent: the VM's working ones go long before its doctor (#1489)
            load_zuliprc(str(path))
        except (OSError, ValueError) as exc:  # which name the file, never its text
            result.failures.append(str(exc))
    try:
        config = render_config_toml(
            row,
            codex_binary=opts.codex_binary,
            claude_binary=opts.claude_binary,
            refserve_url=opts.refserve_url,
            refserve_owner=opts.refserve_owner,
            multi_party=opts.multi_party,
            claude_raw_log=opts.claude_raw_log,
            claude_steer=opts.claude_steer,
            worktree_hook=opts.worktree_hook,
            mention_after_s=opts.mention_after_s,
            models=opts.default_models,
            unmentioned=opts.unmentioned,
            claude_effort=opts.claude_effort,
        )
    except ValueError as exc:
        result.failures.append(str(exc))
    if result.failures:
        return result

    # Step 0: the VM must say it is this participant's before anything is copied to it.
    slug = result.slug
    adopting = slug in opts.adopt_spares
    owner = check_owner(result, row, runner, ssh, adopt=adopting)
    if owner is None or short_of_room(result, opts, owner):
        return result
    if opts.if_idle is not None and not idle_check(result, opts, runner):
        return result
    if owner.spare and adopting:
        if not _SLUG_RE.match(slug):
            result.failures.append(f"invalid slug {slug!r}")
            return result
        try:
            name, email = git_identity({**row, "slug": slug})
        except ValueError as exc:  # no e-mail in the row: nothing is changed on the spare
            result.failures.append(f"adopt spare: {exc}")
            return result
        # a spare's first boot sets no git identity for `agent`, so every commit would fail
        # ("Author identity unknown"); the participant's first boot sets these same values
        # (PM on issue #36, Wed 21:20). Before the owner record: once that names the
        # participant, a rerun no longer sees a spare, so a failure here must come first to
        # stay retryable (codex on #195); both steps are idempotent
        identity = remote_chain(
            as_agent("git", "config", "--global", "user.name", name),
            as_agent("git", "config", "--global", "user.email", email),
        )
        res = runner(ssh(identity), timeout_s=60)
        if not res.ok:
            _fail(result, "adopt spare: git identity", res)
            return result
        record = owner_record({**row, "slug": slug})
        res = runner(ssh(ADOPT_CMD + shlex.quote(f"ws-{slug}")), timeout_s=60, stdin=record)
        if not res.ok:
            _fail(result, "adopt spare", res)
            return result
        result.adopted = owner.spare

    res = runner(ssh(MKTEMP_CMD), timeout_s=60)
    staging = res.stdout.strip()
    if not res.ok or not _STAGING_RE.match(staging):
        if not res.ok:
            _fail(result, "ssh", res)
        else:
            result.failures.append(f"ssh: unexpected staging directory {staging!r}")
        if adopting:  # as in the `finally` below
            spare_timer_off_step(result, opts, runner)
        return result

    held = runner(ssh(IDLE_HOLD_ON_CMD), timeout_s=60)
    # #996: the admission gate closed, then the bridge stopped, before anything is installed;
    # both undone however the row ends (`reopen`); `stopped`, once the stop was sent
    gated = down = stopped = False
    try:
        with tempfile.TemporaryDirectory(prefix="zab-push-") as local:
            cfg = pathlib.Path(local) / "config.toml"
            cfg.write_text(config)
            uploads = (
                [(str(cfg), "config.toml")]
                + [(str(p), f"{k}.zuliprc") for k, p in rcs.items()]
                + [
                    (str(INSTRUCTIONS_TEXT), INSTRUCTIONS_TEXT.name),
                    (str(INSTRUCTIONS_SCRIPT), INSTRUCTIONS_SCRIPT.name),
                    (str(TOOLS_SCRIPT), TOOLS_SCRIPT.name),
                    (str(TOOLS_LIST), TOOLS_LIST.name),
                    (str(SAGE_SCRIPT), SAGE_SCRIPT.name),
                    (str(SAGE_WRAPPER), SAGE_WRAPPER.name),
                    (str(APT_SCRIPT), APT_SCRIPT.name),
                ]
            )
            wheel_name = None
            if opts.wheel:
                wheel_name = pathlib.Path(opts.wheel).name
                uploads.append((opts.wheel, wheel_name))
            if opts.if_idle is not None and not held.ok:  # idle stop free to power it off
                _fail(result, "idle-stop hold", held)  # (Codex round 6)
                return result
            if opts.if_idle is not None and not codex_stays(result, opts, runner, ssh, config):
                return result
            if opts.if_idle is not None:  # no turn starts behind the gate (SPEC §7.4.1)
                idle, gated = gate_check(result, opts, runner, ssh)
                if not idle:
                    return result
                armed = runner(ssh(HEAL_ON_CMD), timeout_s=60)
                if not armed.ok:  # without it, a run killed after the stop leaves the bridge
                    _fail(result, "restart timer", armed)  # down: no stop (Codex round 7)
                    return result
                down = stopped = True
                res = runner(ssh(BRIDGE_STOP_CMD), timeout_s=120)
                if not res.ok:
                    _fail(result, "bridge stop", res)
                    return result
            for local_path, name in uploads:
                res = runner(
                    scp_argv(local_path, host, f"{staging}/{name}", known_hosts=kh), timeout_s=300
                )
                if not res.ok:
                    _fail(result, f"scp {name}", res)
                    return result
            # the bots' keys before the release: they don't depend on it, and new ones
            # (`--regenerate-keys`, ADMIN §1.7) must reach the VM even if its install fails
            res = runner(ssh(install_files_cmd(staging, KEYS)), timeout_s=60)
            if not res.ok:
                _fail(result, "install files", res)
                return result
            # before the new bridge's first turn: a Claude Code that starts deletes what is due
            transcripts_step(result, runner, ssh)

            def upgrade_and_check() -> None:
                """The release, the services and the doctor; returns at the first failure."""
                if wheel_name:
                    # The staging dir is 0755 and the wheel 0644 so that `agent` can read them (the
                    # same arrangement as workshop/ami/build.sh for ZAB_WHEEL).
                    wheel = f"{staging}/{wheel_name}"
                    upgrade = remote_chain(
                        ["sudo", "chmod", "0644", wheel], install_argv(opts, wheel)
                    )
                else:
                    source = f"git+{repo_url()}@{opts.tag}"
                    upgrade = remote_chain(install_argv(opts, source))
                if not install_release(result, opts, runner, ssh, upgrade):
                    return
                result.released = True  # its config may still fail (`--auto-result`)
                # config.toml after the release (#996): it is written for that release, and zab
                # refuses unknown keys, so a failed install leaves the VM's config
                res = runner(ssh(install_files_cmd(staging, ("config.toml",))), timeout_s=60)
                if not res.ok:
                    _fail(result, "install config", res)
                    result.notes.append(
                        CONFIG_NOT_INSTALLED if opts.if_idle is None else CONFIG_NOT_INSTALLED_IDLE
                    )
                    return
                result.installed = True

                # the agent CLIs before the services and the doctor. The bridge's config
                # resolves both links, so the Codex daemon's unit names the package, and the
                # bridge runs the Claude version it found at its start: the service install
                # rewrites the unit and restarts a daemon still on the old package, running
                # Codex turn or not, and restarts the bridge, after which Claude turns run the
                # new version. --restart-codex's own restart, before it, would run the old
                # package, so it is left out then
                running = agent_clis_step(result, opts, runner, staging)
                pins = opts.agent_pins
                stopped = False
                if running and pins and opts.if_idle is None:  # under --if-idle the install
                    # keeps such a daemon, and says so (`CODEX_KEPT`; Codex round 2 on #1414)
                    head = (
                        f"codex {pins.codex} may be installed: if so, the daemon restarts onto it"
                        if running == [CODEX_MAYBE]
                        else f"codex {pins.codex} installed: the daemon, on "
                        f"{', '.join(running)}, restarts onto it"
                    )
                    result.notes.append(
                        f"{head} at the service install, which rewrites its unit to the new "
                        "package (a Codex turn running then ends)"
                        + ("; so --restart-codex's own restart isn't run" * opts.restart_codex)
                    )
                elif opts.restart_codex:
                    stopped = restart_codex_step(result, runner, ssh)
                # under --if-idle the bridge is down (`down`): started once, never restarted
                install = SERVICE_INSTALL_CMD if opts.if_idle is None else SERVICE_INSTALL_IDLE_CMD
                res = runner(ssh(install), timeout_s=300)
                doctor = parse_doctor(res.stdout)
                result.notes += LIMIT_NOTE_RE.findall(res.stdout)
                if opts.if_idle is not None and CODEX_KEPT in res.stdout.splitlines():
                    # its Codex daemon on its old unit (#1350); the row updated but for it only
                    # where the service step went through (Codex round 2 on #1414) and the
                    # doctor after it answered: a cut `ssh` fails the row (#1435)
                    failed = SERVICE_FAILED_MARK in res.stdout
                    result.daemon_kept = doctor is not None and not failed
                    result.notes.append(DAEMON_KEPT if result.daemon_kept else DAEMON_KEPT_FAILED)
                # a bridge stopped for --restart-codex must not stay down, whatever the service
                # step did: `start` is a no-op when the restart brought it up (#237 makes the
                # doctor run even when the restart fails, so its output can't tell)
                if stopped:
                    runner(ssh(BRIDGE_START_CMD), timeout_s=300)
                deadline = time.monotonic() + DAEMON_WAIT_S
                while (
                    doctor is not None
                    and daemon_starting(doctor)
                    and time.monotonic() < deadline
                    and not TERMINATED.wait(DAEMON_POLL_S)  # SIGTERM: its 30 s to `finally`
                ):
                    again = parse_doctor(runner(ssh(DOCTOR_CMD), timeout_s=120).stdout)
                    if again is not None:
                        doctor = again
                if SERVICE_FAILED_MARK in res.stdout:
                    detail = service_error(res.stderr)
                    result.failures.append(f"service install / restart: {detail}")
                if doctor is None:
                    _fail(result, "service install / doctor", res)
                    return
                result.doctor = doctor
                failing = [c for c in doctor if not c.get("ok")]
                # an unbound row's allowlist: the participant hasn't joined Zulip yet (#401)
                unjoined = [c for c in failing if allowlist_pending(c, row)]
                # a hand-over's checkout, which provision_repos.py clones next (#458): exactly
                # this row's default project, and only while nothing is there; a directory that
                # isn't a git repository, or a probe that fails, is a real failure
                check = checkout_check(row)
                uncloned = [c for c in failing if adopting and c.get("name") == check]
                absent = checkout_absent_cmd(check.removeprefix("project:"))
                if uncloned and not runner(ssh(absent), timeout_s=60).ok:
                    uncloned = []
                bad = [c for c in failing if c not in unjoined and c not in uncloned]
                # only the agents' sign-ins missing: expected before the participants' `!login`;
                # set for an otherwise passing doctor only (PM on #36, Mon 13:45)
                result.sign_in_pending = sign_in_pending(bad)
                result.doctor_ok = not bad or result.sign_in_pending
                result.owner_pending = result.doctor_ok and bool(unjoined)
                result.project_pending = result.doctor_ok and bool(uncloned)
                if not result.doctor_ok:  # a sign-in after the real failures, which `reason`
                    # quotes first (#1350 item 10; the review of #1312, N7 d)
                    bad.sort(key=lambda c: sign_in_pending([c]))
                    result.failures.extend(
                        f"doctor: {first_line(str(c.get('name', '?')), 80)}: "
                        f"{first_line(str(c.get('detail', '')), 80)}"
                        for c in bad[:5]
                    )

            upgrade_and_check()
            # `zab gate open` lets turns in again: the bridge the service step started keeps the
            # gate until then (#1060). Its start here is a no-op then
            if gated or down:
                gated = down = reopen(result, runner, ssh, gated, down)
            # The `sage` wrapper where the image has its link (#482), then the VM's list of its
            # software (#475), which says what the wrapper changes, and which the instructions
            # below are made from
            wrapped = sage_step(result, runner, ssh, staging)
            tools_step(result, runner, ssh, staging, (SAGE_FEATURE,) if wrapped else ())
            # The image's expired apt source (#947), so that the VM's `apt-get update` works
            apt_step(result, runner, ssh, staging)
            # Last, and never a reason to stop the rollout: the agents' instructions (the
            # managed block replaced, the participant's own section kept; agent_instructions.py,
            # PM on issue #36, Mon 19:00). A file with broken markers, or not UTF-8, is left
            # alone and reported; config, release and services are in place by then (PM, Mon
            # 22:30)
            text, script, tools = (
                f"{staging}/{INSTRUCTIONS_TEXT.name}",
                f"{staging}/{INSTRUCTIONS_SCRIPT.name}",
                f"{staging}/{TOOLS_SCRIPT.name}",
            )
            instructions = remote_chain(
                ["sudo", "chmod", "0644", text, script, tools],
                as_agent(VM_PYTHON, script, text),
            )
            if not opts.lean_shared:
                instructions += f" && {LEAN_PROJECT_PROBE}"
            res = runner(ssh(instructions), timeout_s=60)
            lean = opts.lean_shared
            if not res.ok:
                _fail(result, "agent instructions", res)
                if opts.lean_shared_default:
                    result.notes.append(LEAN_NOT_PROBED)
            elif opts.lean_shared_default:
                lean = lean_default(result, res.stdout)
            elif LEAN_PROJECT_MISSING in res.stdout:
                result.notes.append(
                    "lean: the instructions name lean-project, which this VM lacks: "
                    "run --lean-shared"
                )
            none = [line for line in res.stdout.splitlines() if line.startswith(TOOLS_NONE)]
            if res.ok and none:  # the instructions then name no tool, and say why
                result.notes.append(first_line(none[0], 160))
            shared = lean_shared_step(result, opts, runner, staging) if lean else True
            if opts.lean_reclaim and not shared:
                result.notes.append(LEAN_RECLAIM_SKIPPED)
            elif opts.lean_reclaim:
                lean_reclaim_step(result, opts, runner)
            warm_step(result, opts, runner, staging, pathlib.Path(local))
            if opts.idle_stop is not None:
                idle_stop_step(result, opts, runner, staging, pathlib.Path(local))
            elif opts.idle_stop_default:
                idle_stop_default_step(result, opts, runner, staging, pathlib.Path(local))
            return result
    finally:
        # a spare's idle stop never outlives its hand-over (#715): a run with neither idle-stop
        # flag, and one that stopped before its idle-stop step or failed in it, would leave the
        # spare's minutes to power off what is the row's VM now (review of #728). It touches a
        # ` --spare` unit only: after the row's timer replaced it, it finds none
        if adopting:
            spare_timer_off_step(result, opts, runner)
        reopen(result, runner, ssh, gated, down)  # a skip, a failure, SIGTERM or an exception
        runner(ssh(remote_chain(["rm", "-rf", "--", staging])), timeout_s=60)
        runner(ssh(IDLE_HOLD_OFF_CMD), timeout_s=60)
        if opts.auto_result and stopped and not TERMINATED.is_set():  # #996: as left, last
            state = runner(ssh(BRIDGE_STATE_CMD), timeout_s=60).stdout.strip().splitlines()[-1:]
            known = state and (state[0] == "active" or state[0] in BRIDGE_STATES)
            result.active = state[0] == "active" if known else None  # unread: unknown
            if result.active is False:
                notes_without_idle(result)


#: The bots' keys, installed before the release; config.toml after it (#996)
KEYS = ("codex.zuliprc", "claude.zuliprc")
#: A row whose release went in and whose config.toml didn't (#996): true of a VM with a bridge,
#: running or not, and of a fresh one, which has neither bridge nor config (#1528)
CONFIG_NOT_INSTALLED = (
    "the new release is installed, but not its config.toml: a bridge already running there runs "
    "on, and its next start would run the new release on the old config; roll this row out again"
)


def install_files_cmd(staging: str, names: tuple[str, ...]) -> str:
    """The staged bot keys or config into agent's config directory, 0600, agent's."""
    own = ["-o", AGENT, "-g", AGENT]
    return remote_chain(
        ["sudo", "install", "-d", *own, "-m", "0700", ZAB_CONFIG_DIR],
        *[["sudo", "install", *own, "-m", "0600", f"{staging}/{n}", f"{ZAB_CONFIG_DIR}/{n}"]
          for n in names],
    )  # fmt: skip


#: Under `--if-idle`, the bridge is started again after the release step whatever it did (#996)
CONFIG_NOT_INSTALLED_IDLE = (
    "the new release is installed, but not its config.toml: the bridge was started again, on "
    "the new release with the old config; roll this row out again"
)


def notes_without_idle(result: VmResult) -> None:
    """No command of the row's notes with `if-idle`, which skips a VM whose bridge is down."""
    result.notes[:] = [re.sub(r"(`!rollout [^`]*) if-idle", r"\1", n) for n in result.notes]


def reopen(result: VmResult, runner: Runner, ssh: Any, gated: bool, down: bool) -> bool:
    """`--if-idle`'s undoing (#996): the gate opened, then the bridge started again, as far as
    this run closed or stopped them. The start is checked, and only after SIGTERM made without
    waiting for the unit's READY (`--no-block`), chosen as it is sent. A step whose `ssh` the
    SIGTERM cut (the admin bot signals the whole process group) is sent once more (Codex round
    6). A release now installed without `zab gate` (a rollback) reads no gate, and can't open
    one: the file goes (`GATE_RM_CMD`). Once the bridge is started, its restart timer is removed
    (`HEAL_OFF_CMD`); one that stays is a note (#1203). Each failure is recorded: the row's
    failure, or a note when it has one already. Returns False: neither is this run's to undo
    any more."""
    for undo, gate, missed in (
        (gated, True, GATE_LEFT),
        (down, False, BRIDGE_LEFT),
    ):
        if not undo:
            continue

        def send(gate: bool = gate) -> RunResult:
            start = BRIDGE_START_NB_CMD if TERMINATED.is_set() else BRIDGE_START_CMD
            return runner(ssh(GATE_OPEN_CMD if gate else start), timeout_s=300)

        res = send()
        if not res.ok and TERMINATED.is_set():  # its own `ssh` cut by the signal: once more
            res = send()
        if gate and res.exit_code == 2 and "invalid choice" in res.stderr:  # no `zab gate` there
            res = runner(ssh(GATE_RM_CMD), timeout_s=60)
        if res.ok and not gate:  # a timer left would start the bridge after a stop made since
            off = runner(ssh(HEAL_OFF_CMD), timeout_s=60)
            if not off.ok and TERMINATED.is_set():  # cut by the signal, as above: once more
                off = runner(ssh(HEAL_OFF_CMD), timeout_s=60)
            # a transient timer stopped is unloaded: "not loaded" can't fire, and is what a
            # retry finds after a removal that the signal cut once done (Codex on #1207)
            if not off.ok and "not loaded" not in off.stderr:
                why = first_line(off.stderr) or f"exit {off.exit_code}"
                result.notes.append(f"{HEAL_LEFT} ({why})")
        elif not res.ok and not result.failures:
            _fail(result, "admission gate open" if gate else "bridge start", res)
        elif not res.ok:
            if not gate:
                notes_without_idle(result)
            result.notes.append(f"{missed}: {first_line(res.stderr) or f'exit {res.exit_code}'}")
    return False


#: A failed row's notes when either isn't undone; a row without a failure fails with the step's
GATE_LEFT, BRIDGE_LEFT = "admission gate NOT opened again", "bridge NOT started again"
#: ... and the note on a row whose restart timer wasn't removed (#1203)
HEAL_LEFT = (
    f"restart timer NOT removed: {HEAL}.timer may start the bridge within the hour, after a "
    "stop made meanwhile"
)
#: SIGTERM, which the admin bot sends at a plan's deadline, then SIGKILL 30 s later (#996): every
#: row fails fast and runs its `finally`, which opens the gate, starts the bridge without waiting
#: (`--no-block`: the unit is `Type=notify`), removes the staging and releases the hold.
TERMINATED = threading.Event()
GOT_SIGTERM = "push_config.py got SIGTERM"
CLEANUP = frozenset({GATE_OPEN_CMD, GATE_RM_CMD, BRIDGE_START_CMD, BRIDGE_START_NB_CMD,
                     HEAL_OFF_CMD, IDLE_HOLD_OFF_CMD, SPARE_TIMER_OFF_CMD})  # fmt: skip
#: The staging's removal, as `remote_chain` writes it: a row's cleanup too
STAGING_RM = "rm -rf -- /tmp/zab-push."


def terminable(runner: Runner) -> Runner:
    """`runner`, which refuses every command but a row's cleanup once SIGTERM came."""

    def run(argv: list[str], **kwargs: Any) -> RunResult:
        remote = argv[-1] if argv[:1] == ["ssh"] else ""
        cleanup = remote in CLEANUP or remote.startswith(STAGING_RM)
        if TERMINATED.is_set() and not cleanup:
            return RunResult(143, "", f"stopped: {GOT_SIGTERM}")
        return runner(argv, **kwargs)

    return run


def run_runner(base: Runner) -> Runner:
    """The run's runner: a connect retried only to a VM that answered (`ConnectRetry`, #1009),
    each attempt, a retry's too, refused but a cleanup once SIGTERM came (`terminable`), and a
    retry's wait cut short by it (`TERMINATED.wait`), so that the cleanup starts at once and no
    install begins after the deadline (Codex round 2 on #1059)."""
    return ConnectRetry(terminable(base), sleep=TERMINATED.wait)


def check_owner(
    result: VmResult, row: Mapping[str, str], runner: Runner, ssh: Any, *, adopt: bool
) -> VmOwner | None:
    """Step 0, the owner check; None, with the failure recorded, when nothing may be copied."""
    res = runner(ssh(OWNER_CMD), timeout_s=60)
    if not res.ok and OWNER_MARK not in res.stdout:
        _fail(result, "ssh", res)
        return None
    try:
        owner = parse_owner(res.stdout)
    except ValueError as exc:
        result.failures.append(str(exc))
        return None
    github = (row.get("github") or "").strip()
    problem = owner_problem(owner, result.slug, adopt=adopt, github=github)
    if problem:
        result.failures.append(problem)
        return None
    return owner


def idle_stop_step(
    result: VmResult,
    opts: Options,
    runner: Runner,
    staging: str,
    local: pathlib.Path,
    minutes: int | None = None,
) -> bool:
    """`--idle-stop` (or `minutes`, the default's): upload and start the timer, or remove it
    (0). A failure is recorded."""
    kh = opts.known_hosts
    minutes = opts.idle_stop if minutes is None else minutes
    if not minutes:
        res = runner(ssh_argv(result.host, IDLE_STOP_OFF_CMD, known_hosts=kh), timeout_s=60)
        if not res.ok:
            _fail(result, "idle stop off", res)
            return False
        result.notes.append("idle stop: off")
        return True
    uploads = [(str(IDLE_STOP_SCRIPT), "idle_stop.py")]
    for name, text in {**idle_stop_units(minutes), **read_user_files()}.items():
        (local / name).write_text(text)
        uploads.append((str(local / name), name))
    for local_path, name in uploads:
        res = runner(
            scp_argv(local_path, result.host, f"{staging}/{name}", known_hosts=kh), timeout_s=300
        )
        if not res.ok:
            _fail(result, f"scp {name}", res)
            return False
    res = runner(ssh_argv(result.host, idle_stop_on_cmd(staging), known_hosts=kh), timeout_s=120)
    if not res.ok:
        _fail(result, "idle stop", res)
        return False
    result.notes.append(f"idle stop: after {minutes} min")
    return True


def idle_stop_default_step(
    result: VmResult, opts: Options, runner: Runner, staging: str, local: pathlib.Path
) -> bool:
    """`--idle-stop-default MINUTES` (#704): `--idle-stop MINUTES` on a VM whose timer isn't on,
    and only where the row's waker is on (`--has-waker`) for this VM, the instance the waker
    names: the waker first, then idle stop (ORGANIZERS §4.2). Every VM is probed
    (`IDLE_STOP_PROBE_CMD`). A timer that is on keeps its minutes, quietly, and runs this
    release's script from the next tick (`idle_stop_refresh_step`, #655): an older one would
    power the VM off under a background job. Where the waker is on, idle stop turned off on
    purpose stays off, noted; a timer installed but not enabled is turned on again, noted. Any
    other row is left as it is, with a note: of the commands where no timer is on, and louder
    where one is, since that VM may stop with no way to wake it (review of #705). A spare's idle
    stop (#715) is never the row's: where the waker is on, the row's replaces it, and elsewhere
    it is removed, noted. A probe that fails, or answers nothing it knows, is a failure."""
    minutes, slug = opts.idle_stop_default, result.slug
    probe = ssh_argv(result.host, IDLE_STOP_PROBE_CMD, known_hosts=opts.known_hosts)
    res = runner(probe, timeout_s=60)
    words = res.stdout.split()
    state = next((s for s in IDLE_STOP_STATES if s in words), "")
    if not res.ok or not state:
        _fail(result, "idle-stop probe", res)
        return False
    vm = next((w.removeprefix(INSTANCE_MARK) for w in words if w.startswith(INSTANCE_MARK)), "")
    vm = vm if INSTANCE_RE.fullmatch(vm) else ""  # the VM's own text never reaches a note
    named = opts.has_waker.get(slug)
    why = "" if named is not None else "this row's waker isn't on"
    if named and named != vm:  # e.g. a broken VM replaced by hand, the waker not run again
        why = f"the waker names {named}, not this VM ({vm or 'unknown'})"
    if state == IDLE_STOP_SPARE and why:  # a spare's minutes, and no way to wake it
        then = f", since {why}: !waker on {slug}, then !idle-stop {minutes} {slug}"
        return spare_timer_off_step(result, opts, runner, then)
    if state == IDLE_STOP_SPARE:
        result.notes.append("idle stop: the spare's timer replaced by the row's")
    if state == IDLE_STOP_OFF and why:  # never `!idle-stop` alone without the waker (§4.2)
        result.notes.append(
            f"idle stop: left off, as it was turned off on purpose, and {why}: !waker on {slug}, "
            f"then !idle-stop {minutes} {slug}"
        )
    elif state == IDLE_STOP_OFF:
        result.notes.append(
            f"idle stop: left off, as it was turned off on purpose: !idle-stop {minutes} {slug} "
            "turns it on"
        )
    elif why and state == IDLE_STOP_ON:
        result.notes.append(
            f"{IDLE_STOP_WARNING}it is on, but {why}: !waker on {slug}, or !idle-stop 0 {slug}"
        )
    elif why:
        result.notes.append(
            f"idle stop: left as it is, since {why}: !waker on {slug}, then !idle-stop "
            f"{minutes} {slug}"
        )
    if state == IDLE_STOP_ON:  # its minutes kept, whatever the default's
        return idle_stop_refresh_step(result, opts, runner, staging)
    if why or state == IDLE_STOP_OFF:
        return True
    if state == IDLE_STOP_DISABLED:
        result.notes.append("idle stop: its timer was installed but not enabled: turned on again")
    return idle_stop_step(result, opts, runner, staging, local, minutes=minutes)


def idle_stop_refresh_step(result: VmResult, opts: Options, runner: Runner, staging: str) -> bool:
    """A timer that is on, under `--idle-stop-default` (#655): this release's `idle_stop.py`
    uploaded and installed in place of the VM's, with its rules (a running background job holds
    the VM up), and nothing else: the units, so the minutes, stay the VM's. Only `--idle-stop N`
    changes those. Quiet when it worked; a failure is recorded."""
    kh = opts.known_hosts
    scp = scp_argv(str(IDLE_STOP_SCRIPT), result.host, f"{staging}/idle_stop.py", known_hosts=kh)
    res = runner(scp, timeout_s=300)
    if not res.ok:
        _fail(result, "scp idle_stop.py", res)
        return False
    res = runner(
        ssh_argv(result.host, idle_stop_script_cmd(staging), known_hosts=kh), timeout_s=120
    )
    if not res.ok:
        _fail(result, "idle stop script", res)
        return False
    return True


def spare_timer_off_step(result: VmResult, opts: Options, runner: Runner, then: str = "") -> bool:
    """A spare's idle stop removed, where the VM has one (#715, `SPARE_TIMER_OFF_CMD`): a
    hand-over (`--adopt-spare`), or a default, that gives the row no idle stop of its own, so
    that the spare's minutes never outlive it. Noted when one went, `then` after; a failure is
    recorded."""
    off = ssh_argv(result.host, SPARE_TIMER_OFF_CMD, known_hosts=opts.known_hosts)
    res = runner(off, timeout_s=60)
    if not res.ok:
        _fail(result, "spare's idle stop removal", res)
        return False
    if SPARE_TIMER_GONE in res.stdout.split():
        result.notes.append(f"idle stop: the spare's timer removed{then}")
    return True


def lean_default(result: VmResult, stdout: str) -> bool:
    """`--lean-shared-default` (#704), from the instructions step's `LEAN_PROJECT_PROBE`: whether
    to run `lean_shared_step`, on a VM whose Mathlib isn't shared yet or that lacks lean-project.
    A VM that has both is left as it is: no timing build. A VM with no Lean workspace is noted,
    never failed."""
    if LEAN_NO_WORKSPACE in stdout:
        result.notes.append(LEAN_NO_WORKSPACE_NOTE)
        return False
    return LEAN_NOT_SHARED in stdout or LEAN_PROJECT_MISSING in stdout


def sage_cmd(staging: str) -> str:
    """As agent: the wrapper as `~/.local/bin/sage` where that is the image's link."""
    script, wrapper = f"{staging}/{SAGE_SCRIPT.name}", f"{staging}/{SAGE_WRAPPER.name}"
    return remote_chain(
        ["sudo", "chmod", "0644", script, wrapper],
        as_agent(VM_PYTHON, script, "install", wrapper),
    )


def sage_step(result: VmResult, runner: Runner, ssh: Any, staging: str) -> bool:
    """Every release rollout (#482): whether `~agent/.local/bin/sage` is the wrapper afterwards,
    by the script's own look at the VM. Quiet when it was already; noted when installed,
    updated or left alone (skipped); a failure is recorded and holds nothing up."""
    res = runner(ssh(sage_cmd(staging)), timeout_s=60)
    if not res.ok:
        _fail(result, "sage wrapper", res)
        return False
    # its line, whatever agent's login shell may print before it
    line = next((first_line(x) for x in res.stdout.splitlines() if x.startswith("sage: ")), "")
    if not line.startswith(SAGE_IN_PLACE[2]):
        result.notes.append(line or "sage: the wrapper's step said nothing")
    return line.startswith(SAGE_IN_PLACE)


def transcripts_step(result: VmResult, runner: Runner, ssh: Any) -> None:
    """Every release rollout (#1811): Claude Code told to keep its sessions' transcripts, a topic's
    conversation, where it isn't yet. By default it deletes one 30 days after its last use, a
    `claude` in a terminal as well as the bridge's, so the key goes into the VM's managed
    settings. Quiet where it was set already; otherwise noted, and so is a failure, which never
    fails the row: the next rollout tries again."""
    script = TRANSCRIPTS_SCRIPT.read_text(encoding="utf-8")
    res = runner(ssh(TRANSCRIPTS_CMD), timeout_s=60, stdin=script)
    said = (first_line(x, 240) for x in res.stdout.splitlines() if x.startswith(TRANSCRIPTS))
    line = next(said, "")
    if not res.ok and not line:
        line = f"{TRANSCRIPTS}FAILED: {first_line(res.stderr) or 'no answer'}"
    if line and not line.endswith(", current"):
        result.notes.append(line)


def apt_cmd(staging: str) -> str:
    """As root: `apt_repair.py`, the uploaded copy, with the system Python alone."""
    return remote_chain(["sudo", VM_PYTHON, f"{staging}/{APT_SCRIPT.name}"])


def apt_step(result: VmResult, runner: Runner, ssh: Any, staging: str) -> bool:
    """Every release rollout (#947): the image's expired Macaulay2 snapshot source removed and
    Macaulay2's packages held, where the VM has that source; a no-op where it hasn't. Noted when
    it removed it, or kept a file it couldn't vouch for (`apt: kept …`), so that a VM whose apt
    may still fail shows; and when another program held dpkg's lock past the script's wait
    (`apt_repair.LATER`, #1779): nothing else of the row needs the repair, and the next rollout
    tries again. Any other failure is recorded and holds nothing up."""
    res = runner(ssh(apt_cmd(staging)), timeout_s=180)
    line = next((first_line(x, 200) for x in res.stdout.splitlines() if x.startswith("apt: ")), "")
    if not res.ok and not (line and res.exit_code == apt_repair.LATER):
        result.failures.append(f"apt source: {line or first_line(res.stderr) or 'failed'}")
        return False
    if line and not line.startswith("apt: nothing to repair"):
        result.notes.append(line)
    return True


def tools_cmd(staging: str, features: tuple[str, ...] = ()) -> str:
    """As root: the Oct 9 image's list as `/etc/zab/tools.json`, unless the image has its own,
    with the entries' fields for the `features` found on the VM."""
    script, listing = f"{staging}/{TOOLS_SCRIPT.name}", f"{staging}/{TOOLS_LIST.name}"
    flags = [arg for feature in features for arg in ("--with", feature)]
    return remote_chain(["sudo", VM_PYTHON, script, "install", listing, *flags])


def tools_step(
    result: VmResult, runner: Runner, ssh: Any, staging: str, features: tuple[str, ...] = ()
) -> bool:
    """Every release rollout (#475): the VM's list of its software, before the instructions
    that are made from it. Noted when it is first installed; a failure is recorded, and the
    instructions then say the list is missing."""
    res = runner(ssh(tools_cmd(staging, features)), timeout_s=60)
    if not res.ok:
        _fail(result, "tools list", res)
        return False
    line = first_line(res.stdout, 160)
    if line.startswith("tools: installed"):
        result.notes.append(line)
    return True


def warm_step(
    result: VmResult, opts: Options, runner: Runner, staging: str, local: pathlib.Path
) -> bool:
    """Every rollout (issue #461): upload and enable `zab-warm-cache.service`, then run the
    script's dry run, which checks that it runs on the VM. Quiet on success, since every row
    gets it; a failure is recorded."""
    kh = opts.known_hosts
    unit = local / f"{WARM_UNIT}.service"
    unit.write_text(warm_unit())
    for local_path, name in ((WARM_SCRIPT, "warm_cache.py"), (unit, unit.name)):
        res = runner(
            scp_argv(str(local_path), result.host, f"{staging}/{name}", known_hosts=kh),
            timeout_s=300,
        )
        if not res.ok:
            _fail(result, f"scp {name}", res)
            return False
    res = runner(ssh_argv(result.host, warm_on_cmd(staging), known_hosts=kh), timeout_s=300)
    if not res.ok:
        _fail(result, "warm-up", res)
        return False
    return True


def lean_shared_step(result: VmResult, opts: Options, runner: Runner, staging: str) -> bool:
    """`--lean-shared` (issue #205): lean-project in /usr/local/bin, the workspace's Mathlib made
    the shared read-only copy (a rename), then the check as agent. A failure is recorded.

    Fail-safe (review on #259): when the check fails right after this run moved the packages,
    they are moved back, so the VM's Lean works as before. A copy shared before this run stays
    shared, since projects may link to it by now."""
    kh = opts.known_hosts
    res = runner(
        scp_argv(str(LEAN_PROJECT_SCRIPT), result.host, f"{staging}/lean-project", known_hosts=kh),
        timeout_s=300,
    )
    if not res.ok:
        _fail(result, "scp lean-project", res)
        return False
    res = runner(ssh_argv(result.host, lean_shared_on_cmd(staging), known_hosts=kh), timeout_s=600)
    if not res.ok:
        _fail(result, "lean shared", res)
        return False
    moved = "lean-project: moved " in res.stdout
    res = runner(ssh_argv(result.host, lean_check_cmd(), known_hosts=kh), timeout_s=1800)
    if not res.ok:
        _fail(result, "lean check", res)
        if not moved:
            result.notes.append("lean: the shared copy predates this run, so it stays")
            return False
        undo = runner(ssh_argv(result.host, LEAN_SHARED_UNDO_CMD, known_hosts=kh), timeout_s=600)
        if undo.ok:
            result.notes.append("lean: rolled back; ~/lean/workspace has its own Mathlib again")
            result.notes.append(LEAN_ROLLED_BACK_WARNING)
        else:
            _fail(result, "lean rollback", undo)
        return False
    times = re.findall(r"checked in ([0-9.]+ s)", res.stdout)
    timing = f": a Mathlib file in {', then '.join(times)}" if times else ""
    result.notes.append(f"lean: shared Mathlib{timing}")
    return True


def lean_reclaim_step(result: VmResult, opts: Options, runner: Runner) -> bool:
    """`--lean-reclaim report|apply` (issue #205): private Mathlib copies on the shared pins in
    the participant's checkouts and topic worktrees, reported or replaced by the link.

    `apply` checks that no turn runs, so as not to interrupt a Claude turn; stops the bridge
    so that no turn can start; checks again, since a Codex turn that started in between keeps
    running in its daemon (codex round 7 on #262; `restart_codex_step` checks after stopping
    too); reclaims only if none runs; and starts the bridge again in `finally`. Messages that
    arrive meanwhile are caught up at start. A bridge that was already stopped, or failed,
    stays as it was (review on #262). lean-project also skips any project a `lake` or `lean`
    process is working in. A failure is recorded."""
    kh = opts.known_hosts
    apply = opts.lean_reclaim == "apply"

    def idle(when: str) -> bool:
        res = runner(ssh_argv(result.host, CODEX_STATUS_CMD, known_hosts=kh), timeout_s=120)
        running = running_turns(res.stdout) if res.ok else None
        if running == 0:
            return True
        why = "zab status unreadable" if running is None else f"{running} turn(s) running"
        result.notes.append(f"lean reclaim: not applied ({why}{when}); rerun it later")
        return False

    if not apply:
        res = runner(ssh_argv(result.host, lean_reclaim_cmd(False), known_hosts=kh), timeout_s=1800)
    else:
        if not idle(""):
            return True
        state = runner(ssh_argv(result.host, BRIDGE_STATE_CMD, known_hosts=kh), timeout_s=60)
        # only a clear "not running" skips the stop and the start; anything unclear stops it
        down = not state.ok and state.stdout.strip() in ("inactive", "failed")
        if not down:
            res = runner(ssh_argv(result.host, BRIDGE_STOP_CMD, known_hosts=kh), timeout_s=120)
            if not res.ok:
                _fail(result, "lean reclaim: stop the bridge", res)
                return False
        try:
            if not idle(" once the bridge stopped"):
                return True
            res = runner(
                ssh_argv(result.host, lean_reclaim_cmd(True), known_hosts=kh), timeout_s=1800
            )
        finally:
            if not down:
                start = runner(
                    ssh_argv(result.host, BRIDGE_START_CMD, known_hosts=kh), timeout_s=120
                )
                if not start.ok:
                    _fail(result, "lean reclaim: start the bridge", start)
    if not res.ok:
        _fail(result, "lean reclaim", res)
        return False
    lines = [line.removeprefix("lean-project: ") for line in res.stdout.splitlines()]
    count = sum(bool(re.search(r"(would be freed|: freed [0-9.]+ GB)$", line)) for line in lines)
    total = next((line for line in reversed(lines) if line.startswith("total:")), "total: ?")
    result.notes.append(f"lean reclaim: {count} project(s), {total}")
    return True


def steps_vm(row: Mapping[str, str], opts: Options, runner: Runner) -> VmResult:
    """`--lean-shared` and/or `--idle-stop` without a release: the owner check, then only
    those steps (the shared Mathlib first, the idle-stop timer last)."""
    result = VmResult(slug=slug_of(dict(row)), host="")
    runner = noting(runner, result.notes)  # a connect that took a retry (#1009)
    try:
        result.host = host_of(row, opts.addresses)
    except ValueError as exc:
        result.failures.append(str(exc))
        result.refused = refusal_kind(exc)
        return result

    def ssh(remote: str) -> list[str]:
        return ssh_argv(result.host, remote, known_hosts=opts.known_hosts)

    if check_owner(result, row, runner, ssh, adopt=False) is None:
        return result
    done = True
    if opts.idle_stop == 0:
        done = idle_stop_step(result, opts, runner, "", pathlib.Path())
    if opts.lean_reclaim and not opts.lean_shared and not opts.idle_stop:
        runner(ssh(IDLE_HOLD_ON_CMD), timeout_s=60)
        try:
            done = lean_reclaim_step(result, opts, runner) and done
        finally:
            runner(ssh(IDLE_HOLD_OFF_CMD), timeout_s=60)
    if opts.idle_stop or opts.lean_shared:
        res = runner(ssh(MKTEMP_CMD), timeout_s=60)
        if not res.ok:
            _fail(result, "ssh", res)
            return result
        staging = res.stdout.strip()
        if not _STAGING_RE.match(staging):
            result.failures.append(f"ssh: unexpected staging directory {staging!r}")
            return result
        runner(ssh(IDLE_HOLD_ON_CMD), timeout_s=60)
        try:
            with tempfile.TemporaryDirectory(prefix="zab-push-") as local:
                shared = True
                if opts.lean_shared:
                    shared = lean_shared_step(result, opts, runner, staging)
                    done = shared and done
                if opts.lean_reclaim and not shared:
                    result.notes.append(LEAN_RECLAIM_SKIPPED)
                elif opts.lean_reclaim:
                    done = lean_reclaim_step(result, opts, runner) and done
                if opts.idle_stop:
                    done = (
                        idle_stop_step(result, opts, runner, staging, pathlib.Path(local)) and done
                    )
        finally:
            runner(ssh(remote_chain(["rm", "-rf", "--", staging])), timeout_s=60)
            runner(ssh(IDLE_HOLD_OFF_CMD), timeout_s=60)
    result.installed = result.doctor_ok = done
    return result


# ------------------------------------------------------------------------------------ CLI


def render(
    results: list[VmResult], *, uninstall: bool = False, steps_only: bool = False,
    power: Mapping[str, str] | None = None,
) -> str:  # fmt: skip
    """The table; with `power` (`--start-stopped`, #995), a column of what became of each VM:
    left running, or started and stopped again (`power.StartStop`)."""
    whole = uninstall or steps_only  # ok or FAIL, no doctor
    rows = [
        [
            r.slug,
            r.host or "-",
            ("ok" if r.installed else "skipped" if r.skipped else "FAIL")
            if not whole
            else ("ok" if r.ok else "FAIL"),
            "-" if whole or r.skipped else _doctor_cell(r),
            *([power.get(r.slug, "-")] if power is not None else []),
            "; ".join(
                ([f"was {r.adopted}"] if r.adopted else [])
                + ([f"skipped: {first_line(r.skipped, SKIP_SHOWN)}"] if r.skipped else [])
                + r.failures
                + [f"note: {n}" for n in r.notes]
            ),
        ]
        for r in results
    ]
    head = "uninstall" if uninstall else "steps" if steps_only else "install"
    columns = ["participant", "host", head, "doctor", *(["power"] if power is not None else [])]
    return format_table([*columns, "failures"], rows)


#: `--auto-result`'s lines (#996), as `grow_disk.py --auto-cap`'s begin, and the kinds of a row
#: skipped that trying again won't change: its outcome is `refused`
AUTO = "auto result: "
REFUSALS = frozenset({"no-gate", "no-gated-bridge", "sign-ins-unknown", "codex-restart",
                      "codex-kept", "roster"})  # fmt: skip
#: A failure that counts, by the start of its line, and its kind: the release step's, in order,
#: then the bridge's reopening. Any other, once the release and its config are in, is a later
#: step's (the `sage` wrapper, the tools list, apt, the instructions, Lean, the warm-up, idle
#: stop), said in the line's `later` and not counted; before them, `before-release`.
FAILED_KINDS = (
    ("uv tool install: ", "release"),
    ("install config: ", "config"),
    ("agent CLIs: ", "agent-clis"),
    (f"scp {AGENT_CLIS_SCRIPT.name}: ", "agent-clis"),
    ("service install / ", "service"),
    ("doctor: ", "doctor"),
    ("admission gate open: ", "reopen"),
    ("bridge start: ", "reopen"),
)


def refusal_kind(exc: ValueError) -> str:
    """`--auto-result`'s kind for a row `host_of` refused before any connection (#917; README.md
    §4, "One VM, one row"; `admin_common.Refused`): `unread` when its VM can't be told now
    (`Unchecked`: EC2's read failed, the VM stopped or with no address), a skip to try again
    later, so that an EC2 outage never reads as a failed install on every row; `roster` when the
    roster names it wrongly (`Shared`, `Misnamed`), a refusal; "" for any other, a failure
    before the release."""
    if isinstance(exc, Unchecked):
        return "unread"
    return "roster" if isinstance(exc, Refused) else ""


def start_refusal_kind(exc: ValueError | None) -> str:
    """`refusal_kind` for a row `--start-stopped` refused before starting its VM (`StartStop`'s
    `shared`, the run's `Addresses.shared`, Codex round 9 on #1322): none raised is a VM
    another row names too, and `Misnamed` one the roster names wrongly, both `roster`; any
    other an EC2 read that failed for it, `unread`."""
    if exc is None or (isinstance(exc, Refused) and not isinstance(exc, Unchecked)):
        return "roster"
    return "unread"


def failed_kind(failure: str) -> str:
    return next((kind for start, kind in FAILED_KINDS if failure.startswith(start)), "")


#: When to send what a row needs (`needs`), as the summary says it (`zab.admin.rolled`)
WHEN_IDLE = "Once nobody uses the VM: waiting helps"
WHEN_UNSURE = (
    "Later, as its use couldn't be read; if it says so twice, at a break and without `if-idle`"
)
WHEN_BREAK = "At a break, as it interrupts what runs there: waiting doesn't help"
WHEN_FIXED = "Once the cause is fixed; call the deployer if it fails twice"
WHEN_ROOM = "Once the disk has room: `!grow-disk` first, or free some space"
WHEN_ROSTER = "Once the roster is fixed"
WHEN_START = "Later, once the VM can be started or read"
WHEN_CUT = "Now: the run ended before it was done with the row"
WHEN_NO_ZAB = "Now: the bots there don't answer; call the deployer if it fails too"
WHEN_UNSEEN = "In some minutes, after `!status`: the install may go on there"
WHEN_GATE = "In 5 minutes, when the bridge has opened its gate by itself"
WHEN_AGAIN = "At any time; call the deployer if it says so twice"
WHEN_STOP = "Once nobody uses the VM, if its idle stop hasn't stopped it by then"
WHEN_WAKER = "Now: idle stop may stop the VM, and no message starts it again"
WHEN_GONE = "Now, and call the deployer: EC2 lists no such VM of the workshop's any more"
#: A started VM's row that the run's end cut (`power.StartStop`, which a test holds this to)
CUT_START = re.compile(r"started, .*\bthe run (?:is ending|ended)\b")


def needs(r: VmResult, opts: Options, cell: str = "", reason: str = "") -> list[dict[str, str]]:
    """What a row needs from a person after a rollout (#1938), decided here alone; none for a row
    with nothing to do. Each has its reason (`why`), the admin bot's command, `{}` for the row
    (`send`), and when to send it (`when`). At most one rollout, with `if-idle` only where the
    run had it and it can work; `cell`, the row's `power` cell; `reason`, `auto_line`'s. Not a
    need: a sign-in, an owner or a checkout pending, and a note that says what was done."""

    def has(*starts: str) -> bool:
        return any(x.startswith(starts) for x in (*r.failures, *r.notes))

    out, idle, first = [], True, next(iter(r.failures), "")
    why = reason if r.failures or r.skipped else ""
    undone = (f"{TRANSCRIPTS}FAILED", "codex daemon NOT restarted", "codex daemon restart failed")
    unseen = INSTALL_UNSEEN.partition(",")[0]
    if r.skipped and not r.failures:
        down = r.skipped.startswith(tuple(f"not idle (its bridge is {x}," for x in BRIDGE_DOWN))
        unread = r.kind == "unread"
        if unread and TERMINATED.is_set():  # SIGTERM refuses each read, which reads as a use unread
            when = WHEN_CUT
        elif down or r.kind in REFUSALS or r.skipped.endswith("without if-idle"):
            idle, when = False, WHEN_NO_ZAB if down else WHEN_BREAK
        else:
            when = WHEN_UNSURE if unread else WHEN_IDLE
    elif has(INSTALL_LEFT_NONE.partition(",")[0], "bridge start: ", BRIDGE_LEFT) or (
        r.active is False
    ):  # `if-idle` skips a VM whose zab or bridge doesn't run
        idle, when = False, WHEN_UNSEEN if has(unseen) else WHEN_NO_ZAB
        why = why or "its bridge doesn't run"
    elif r.daemon_kept or has(DAEMON_KEPT_FAILED):
        idle, when, why = False, WHEN_BREAK, f"{first}; {DAEMON_KEPT_WHY}".removeprefix("; ")
    elif not r.ok:
        why = why or first or "nothing was installed"
        cut = (GOT_SIGTERM, "the run is ending", "exit -15", "Killed by signal 15.")
        when = next((said for said, found in (
            (WHEN_UNSEEN, has(unseen)),
            (WHEN_CUT, any(f.endswith(cut) or CUT_START.match(f) for f in r.failures)),
            (WHEN_ROSTER, r.refused == "roster"),
            (WHEN_ROOM, has("disk: ")),
            (WHEN_START, r.refused or has("not started: ")),
            (WHEN_GATE, has("admission gate open: ", GATE_LEFT)),
        ) if found), WHEN_FIXED)  # fmt: skip
    elif has(*undone):
        why = next(n for n in r.notes if n.startswith(undone))
        when = WHEN_BREAK if opts.if_idle is None else WHEN_AGAIN
    else:
        when = ""
    if when:
        out.append((why, rollout_again(opts, "{}", idle=idle).strip("`"), when))
    if "left running" in cell or "NOT stopped again" in cell:
        out.append((cell, "!stop {}", WHEN_STOP))
    elif cell.startswith("started; "):  # `power.GONE`, after its work: no `!stop` finds it
        out.append((cell, "!status {}", WHEN_GONE))
    if warned := next((n for n in r.notes if n.startswith(IDLE_STOP_WARNING)), ""):
        out.append((warned, "!waker on {}", WHEN_WAKER))
    return [{"why": first_line(w, 300), "send": send, "when": when} for w, send, when in out]


def auto_line(r: VmResult, opts: Options | None = None, cell: str = "") -> str:
    """`--auto-result`'s line for one row, which the admin bot reads as data (ADMIN §1.4 item 4)
    for a rollout's summary (#1938, `zab.admin.rolled`), as an automatic update would have (#996,
    never built): every text bounded and redacted (`first_line`), the zab version as
    `status.zab_version` takes one. `needs`, what the row needs from a person; `pending`, whether
    it waits for its participant. `outcome` `updated`, `skipped` (in use, or `unread`: try again
    later), `refused` (`REFUSALS`), or `failed`, its `kind` from `FAILED_KINDS`; a row
    refused before any connection by its `refusal_kind` (#917); a row installed but for its
    Codex daemon's unit (`daemon_kept`, #1350) `refused`, `codex-kept`, `installed`; with its
    `reason`, whether the release went in (`installed`, its config or not: Codex round 1 on
    #1312), whether the bridge was active at the end of a run that stopped it (`active`, null
    when not read or not readable), the doctor's failing checks, the zab
    before (`before`, null when unread) and the later steps' failures (`later`)."""
    counted = [f for f in r.failures if failed_kind(f)]
    reason, later, released = "", list(r.failures), r.released or r.installed
    if r.refused:  # not reached at all (#917): `refusal_kind`'s, never a failed install
        outcome = "refused" if r.refused in REFUSALS else "skipped"
        kind, reason, later = r.refused, r.failures[0] if r.failures else "", []
    elif r.failures and (counted or not r.installed):
        first = counted[0] if counted and released else r.failures[0]
        outcome, kind, reason = "failed", failed_kind(first) or "before-release", first
        later = [f for f in r.failures if f != first and not failed_kind(f)]
    elif r.skipped:
        kind = r.kind or "in-use"
        outcome, reason = "refused" if kind in REFUSALS else "skipped", r.skipped
    elif r.daemon_kept:  # the rest installed: trying again under `--if-idle` won't change it
        outcome, kind, reason = "refused", "codex-kept", DAEMON_KEPT
    elif r.installed:
        outcome, kind = "updated", ""
    else:  # no failure, no skip, nothing installed: never in a row of `rollout_vm`'s
        outcome, kind, reason = "failed", "before-release", "nothing was installed"
    failing = [c for c in r.doctor if isinstance(c, dict) and not c.get("ok")]
    data = {
        "slug": r.slug,
        "outcome": outcome,
        "kind": kind,
        "reason": first_line(reason, 300),
        "installed": released,
        "active": r.active,
        "doctor": [first_line(str(c.get("name", "?")), 80) for c in failing[:10]],
        "before": r.version,
        "later": [first_line(f, 160) for f in later[:5]],
        "needs": needs(r, opts or Options(), cell, reason),
        "pending": r.sign_in_pending or r.owner_pending,
    }
    return AUTO + json.dumps(data, sort_keys=True)


def _doctor_cell(r: VmResult) -> str:
    if r.doctor_ok:
        pending = pending_label(
            owner=r.owner_pending, sign_in=r.sign_in_pending, project=r.project_pending
        )
        return f"ok ({pending})" if pending else "ok"
    return "FAIL" if r.doctor_ok is False else "?"


#: The lines under the table that count the pending VMs end with what they wait for.
PENDING_SIGN_IN = "the participants send !login to their bots"
PENDING_OWNER = (  # #401
    "the participants join Zulip and !provision zulip (zulip_provision.py) records their IDs"
)
PENDING_PROJECT = (  # #458
    "provision_repos.py, next in the hand-over (ORGANIZERS §7.2), clones the checkout; "
    "the push_config.py after it checks it"
)
#: The dry run's answer to `MKTEMP_CMD`, so every staged path is this one.
DRY_STAGING = "/tmp/zab-push.DRYRUN"  # noqa: S108 - pretend output
#: ... and to `IN_USE_CMD`: an idle VM, so that `--if-idle`'s dry run names every step (#996)
DRY_IDLE = {"now": 0, "uptime": 3600, "turns": 0, "activity": None, "jobs": 0, "logins": [],
            "load": 0.0, "hold": None}  # fmt: skip
#: ... and to `GATE_CLOSE_CMD`: an idle VM's gate, closed, with no sign-in under way (#1196)
DRY_GATE = {"gate": "closed", "now": 0, "turns": 0, "activity": None, "jobs": 0,
            "sign_in": False}  # fmt: skip
#: ... and to `CODEX_STATUS_CMD` (`zab status --json`): an idle VM's, no turn running, so that
#: `--restart-codex`'s dry run says what the apply would do, never "unreadable" (#1051)
DRY_STATUS = {"sessions": [], "running_turns": [], "last_activity": None}
#: `--dry-run` names each remote command, one line per VM (#361), so that an admin bot's plan
#: shows a few VMs' dry run inline. The commands are fixed literals of this script, or built
#: from its flags and the row: the name, with the VM and the files sent, is what can differ.
_DRY_NAMES = {
    OWNER_CMD: "owner check",
    MKTEMP_CMD: "staging dir",
    IDLE_HOLD_ON_CMD: "idle-stop hold",
    IDLE_HOLD_OFF_CMD: "hold released",
    IN_USE_CMD: "idle check",
    SERVICE_INSTALL_CMD: "service install + doctor",
    SERVICE_INSTALL_IDLE_CMD: "service install --keep-codex + start + doctor",
    SERVICE_UNINSTALL_CMD: "service uninstall",
    DOCTOR_CMD: "doctor",
    CODEX_STATUS_CMD: "zab status",
    CODEX_RESTART_CMD: "codex daemon restart",
    BRIDGE_STOP_CMD: "bridge stop",
    BRIDGE_START_CMD: "bridge start",
    BRIDGE_START_NB_CMD: "bridge start (no wait)",
    GATE_CLOSE_CMD: "gate closed",
    GATE_OPEN_CMD: "gate opened",
    GATE_RM_CMD: "gate file removed",
    HEAL_ON_CMD: "restart timer set",
    HEAL_OFF_CMD: "restart timer removed",
    BRIDGE_STATE_CMD: "bridge state",
    IDLE_STOP_OFF_CMD: "idle stop removed",
    IDLE_STOP_PROBE_CMD: "idle-stop probe",
    SPARE_TIMER_OFF_CMD: "spare's idle stop removal",
    WARM_OFF_CMD: "warm-up removed",
    warm_on_cmd(DRY_STAGING): "warm-up on",
    apt_cmd(DRY_STAGING): "apt source",
    TRANSCRIPTS_CMD: "claude transcripts",
    LEAN_SHARED_UNDO_CMD: "lean rollback",
    remote_chain(["rm", "-rf", "--", DRY_STAGING]): "staging removed",
    idle_stop_on_cmd(DRY_STAGING): "idle stop installed",
    idle_stop_script_cmd(DRY_STAGING): "idle stop script refreshed",
    lean_shared_on_cmd(DRY_STAGING): "lean-project + shared Mathlib",
    lean_check_cmd(): "lean check",
    lean_reclaim_cmd(False): "lean reclaim report",
    lean_reclaim_cmd(True): "lean reclaim apply",
}
#: The commands built from the row, the release or the staged files: a part of each, in order.
_DRY_PARTS = (
    (f"{ZAB_CONFIG_DIR}/config.toml", "config installed"),
    (f"{ZAB_CONFIG_DIR}/codex.zuliprc", "keys"),
    (" tool install --force ", "zab installed"),
    (INSTRUCTIONS_SCRIPT.name, "agent instructions"),
    (f"{TOOLS_SCRIPT.name} install ", "tools list"),
    (f"{SAGE_SCRIPT.name} install ", "sage wrapper"),
    (f"{AGENT_CLIS_SCRIPT.name} install ", "agent CLIs"),
    (f"echo {DAEMON_MARK}LINK;", "codex daemon read"),
    (" git config --global user.name ", "git identity"),
    (shlex.join(["sudo", "test", "!", "-e"]), "checkout probe"),
)


def dry_name(remote: str) -> str:
    """The short name of a remote command; an unknown one is shown cut, never left out."""
    if remote in _DRY_NAMES:
        return _DRY_NAMES[remote]
    if remote.startswith(ADOPT_CMD):
        return "owner record"
    return next((name for part, name in _DRY_PARTS if part in remote), None) or (
        "ssh " + first_line(remote, 60)
    )


class DryRunner:
    """Answers as a healthy VM would (no SSH at all), and records each command. `lines()`: one
    line per VM, its commands by name in order, each run of `scp` as the files it sends; with
    `verbose`, every argument vector is printed whole as it comes instead. The defaults' probes
    (#704) answer as a new VM does, with no shared Mathlib and no idle-stop timer, so that the
    dry run names every step the defaults may take."""

    def __init__(
        self,
        logins: dict[str, str] | None = None,
        *,
        verbose: bool = False,
        instances: Mapping[str, str] | None = None,
        codex: str = "",
    ) -> None:
        self.calls: list[list[str]] = []
        self.logins = logins or {}  # ip → slug, so the owner check answers as the row's VM
        self.instances = instances or {}  # ip → the instance the waker names for its row
        self.codex = codex  # the release's Codex pin: the VM has it already (`codex_stays`)
        self.verbose = verbose
        self.steps: dict[str, list[tuple[str, str]]] = {}  # host → (kind, name), in order

    def __call__(
        self,
        argv: list[str],
        *,
        timeout_s: float = 120.0,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
    ) -> RunResult:
        self.calls.append(argv)
        if self.verbose:
            print("dry-run:", " ".join(argv[:-1]), repr(argv[-1]) if argv[0] == "ssh" else argv[-1])
        self._record(argv)
        if argv[0] == "ssh" and argv[-1] == OWNER_CMD:
            ip = argv[-3].split("@", 1)[1]
            login = self.logins.get(ip, "")
            record = json.dumps({"slug": login, "github": "", "repo": ""})
            return RunResult(
                0,
                f"{OWNER_MARK}JSON\n{record}\n\n{OWNER_MARK}HOST\nws-{login}\n{OWNER_MARK}END\n",
                "",
            )
        if argv[0] == "ssh" and argv[-1] == MKTEMP_CMD:
            return RunResult(0, DRY_STAGING + "\n", "")
        if argv[0] == "ssh" and argv[-1].startswith(f"echo {DAEMON_MARK}LINK;"):  # no unit
            link = f"{AGENT_HOME}/.local/lib/codex-{self.codex}/bin/codex"
            m = DAEMON_MARK
            return RunResult(0, f"{m}LINK\n{link}\n{m}UNIT\n{DRY_UNIT}\n{m}VERSION\n{m}END\n", "")
        if argv[0] == "ssh" and argv[-1] == BRIDGE_STATE_CMD:
            return RunResult(0, "active\n", "")
        if argv[0] == "ssh" and argv[-1] == CODEX_STATUS_CMD:
            return RunResult(0, json.dumps(DRY_STATUS) + "\n", "")
        if argv[0] == "ssh" and argv[-1] == CODEX_RESTART_CMD:
            return RunResult(0, CODEX_WOULD_RESTART + "\n", "")
        if argv[0] == "ssh" and argv[-1] in (IN_USE_CMD, GATE_CLOSE_CMD):
            answer = DRY_IDLE if argv[-1] == IN_USE_CMD else DRY_GATE
            return RunResult(0, json.dumps(answer) + "\n", "")
        if argv[0] == "ssh" and argv[-1] in (SERVICE_INSTALL_CMD, SERVICE_INSTALL_IDLE_CMD):
            return RunResult(0, '[{"name": "dry-run", "ok": true}]\n', "")
        if argv[0] == "ssh" and f"{SAGE_SCRIPT.name} install " in argv[-1]:
            return RunResult(0, f"{SAGE_IN_PLACE[2]}dry run\n", "")  # no note on every row
        if argv[0] == "ssh" and f"{AGENT_CLIS_SCRIPT.name} install " in argv[-1]:
            return RunResult(0, f"{agent_clis.CURRENT} (dry run)\n", "")  # agent_clis_line's
        if argv[0] == "ssh" and argv[-1].endswith(LEAN_PROJECT_PROBE):
            return RunResult(0, LEAN_NOT_SHARED + "\n", "")
        if argv[0] == "ssh" and argv[-1] == IDLE_STOP_PROBE_CMD:
            vm = self.instances.get(argv[-3].split("@", 1)[1], "")
            return RunResult(0, f"{IDLE_STOP_UNSET}\n{INSTANCE_MARK}{vm}\n", "")
        return RunResult(0, "", "")

    def _record(self, argv: list[str]) -> None:
        """An scp is named by the file as the VM gets it; a bot key also by the directory it
        comes from, so the line shows whose keys go to the VM."""
        if argv[0] == "ssh" and len(argv) >= 3 and "@" in argv[-3]:
            host, step = argv[-3].split("@", 1)[1], ("ssh", dry_name(argv[-1]))
        elif argv[0] == "scp" and len(argv) >= 2 and "@" in argv[-1] and ":" in argv[-1]:
            host, path = argv[-1].split("@", 1)[1].rsplit(":", 1)
            local = pathlib.PurePath(argv[-2])
            name = pathlib.PurePath(path).name
            step = ("scp", f"{local.parent.name}/{name}" if name.endswith(".zuliprc") else name)
        else:
            host, step = "", ("run", first_line(shlex.join(argv), 60))
        self.steps.setdefault(host, []).append(step)

    def lines(self) -> list[str]:
        if self.verbose:
            return []
        out = []
        for host, steps in self.steps.items():
            parts: list[str] = []
            for n, (kind, name) in enumerate(steps):
                if kind == "scp" and n and steps[n - 1][0] == "scp":
                    parts[-1] += f" {name}"
                else:
                    parts.append(f"scp {name}" if kind == "scp" else name)
            who = f"{self.logins.get(host, '?')} ({host})" if host else "local"
            out.append(f"dry-run {who}: {'; '.join(parts)}")
        return out


_OUT = threading.Lock()  # the rows' threads print too: one line at a time


def flushed(line: str) -> None:
    """A line as it comes: `power.StartStop`'s, for the admin bot's progress message (#995), and a
    row's own (`auto_line`), which a kill of the script then leaves whole (#1938)."""
    with _OUT:
        print(line, flush=True)


def main(argv: list[str] | None = None) -> int:
    """The script, SIGTERM caught for its run (`TERMINATED`, #996)."""
    TERMINATED.clear()
    previous = signal.signal(signal.SIGTERM, lambda *_: TERMINATED.set())
    try:
        return _main(argv)
    finally:
        signal.signal(signal.SIGTERM, previous)


def _main(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(
        prog="push_config.py", description="Roll the bridge out to the workshop VMs (README.md §2)."
    )
    parser.add_argument("--roster", required=True)
    # No default release: the config rendered here needs a zab that knows its keys (allow_emails
    # needs #92; codex round 3 on #97), and while the repository is private only a wheel works
    # (the first rollouts). Name the release explicitly. A tag installs from repo_url().
    release = parser.add_mutually_exclusive_group()
    release.add_argument(
        "--tag",
        help="zab release tag, from ZAB_REPO (an https:// or ssh:// URL) or the public repo",
    )
    release.add_argument("--wheel", help="install this wheel (built from the release tag)")
    parser.add_argument("--out-dir", default=str(OUT_DIR), help="where zulip_provision.py wrote")
    parser.add_argument("--only", action="append", metavar="SLUG")
    parser.add_argument("--parallel", type=int, default=8)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="run nothing: name each VM's commands, one line per VM, then the table",
    )
    parser.add_argument(
        "--verbose", action="store_true", help="with --dry-run: print every command whole"
    )
    parser.add_argument("--uninstall", action="store_true", help="the rollback (README.md §6)")
    parser.add_argument("--codex-binary", default=CODEX_BINARY)
    parser.add_argument("--claude-binary", default=CLAUDE_BINARY)
    parser.add_argument(
        "--known-hosts",
        default=str(DEFAULT_KNOWN_HOSTS),
        help="the VMs' host keys as recorded by scan_hosts.py (pinned; nothing else is trusted)",
    )
    parser.add_argument(
        "--adopt-spare",
        action="append",
        default=[],
        metavar="SLUG",
        help="this row's VM is a spare being handed over: rewrite its owner record first "
        "(ORGANIZERS §7.2); its checkout, which provision_repos.py clones next, is pending while "
        "absent",
    )
    parser.add_argument(
        "--claude-raw-log",
        choices=("off", "meta", "content"),
        default="off",
        help="record each Claude turn's raw stream in ~/.local/state/zab/raw/ on the VM: meta "
        "(types and lengths) or content (the lines too: the participant's work); default off",
    )
    parser.add_argument(
        "--claude-steer",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="[backends.claude] steer: a message sent during a Claude turn steers it (issue "
        "#36). On by default (#310); --no-claude-steer turns it off. --claude-steer changes "
        "nothing, except that a release without the key is then refused rather than left off",
    )
    parser.add_argument(
        "--multi-party",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="bridge.multi_party: agents in channels with other participants (issue #35); "
        "--no-multi-party is the fleet-wide kill switch",
    )
    parser.add_argument(
        "--unmentioned",
        choices=UNMENTIONED_RULES,
        help=f"bridge.unmentioned, who gets a message without a mention (SPEC §4.5, #878); "
        f"default {UNMENTIONED} (#1098). A participant's DM !unmentioned overrides it on their "
        "VM. Named, a release without the key is refused rather than left without it",
    )
    parser.add_argument(
        "--claude-effort",
        choices=CLAUDE_EFFORTS,
        default=CLAUDE_EFFORT,
        help=f"the effort new Claude sessions start at; default {CLAUDE_EFFORT} (#1098), Codex's "
        f"is {CODEX_EFFORT}. A participant's !effort changes a session's",
    )
    parser.add_argument(
        "--row-setting",
        action="append",
        default=[],
        metavar="SLUG:KEY=VALUE",
        help="one selected row's own value of a setting, in place of its flag's (#1147; "
        f"repeatable): KEY one of {', '.join(ROW_SETTINGS)}, VALUE as the admin bot's !rollout "
        "takes it. Needs a release",
    )
    parser.add_argument(
        "--refserve-url",
        default=REFSERVE_URL,
        help="the central file server for turn snapshots (SPEC §10.7); '' leaves links off",
    )
    parser.add_argument(
        "--refserve-owner",
        metavar="ORG",
        help="[render] refserve_owner (#693): the GitHub organization that --refserve-url "
        "serves, the workshop's github_org in admin.toml; the bridge publishes snapshots only "
        f"for repositories of it. Default {REFSERVE_OWNER}, the default --refserve-url's. "
        "Needs a release",
    )
    parser.add_argument(
        "--mention-after-s",
        type=int,
        metavar="SECONDS",
        help="[bridge] mention_after_s (SPEC §4.8; #711): a turn that ends after running SECONDS "
        f"or more mentions its owner, so the topic shows @ in Zulip; 0 to {MENTION_AFTER_MAX}, "
        f"0: at any length. The workshop's mention_after_s in admin.toml; default "
        f"{MENTION_AFTER_S}. Needs a release",
    )
    parser.add_argument(
        "--idle-stop",
        type=int,
        metavar="MINUTES",
        help="kept VMs (issue #207): power the VM off after MINUTES with no turn, no message, "
        "load under 0.5 and no login (60 suggested); 0 removes the timer, and records that it "
        "was turned off on purpose (#704). Without --tag/--wheel only this step runs; default: "
        "left as it is, or --idle-stop-default",
    )
    parser.add_argument(
        "--restart-codex",
        action="store_true",
        help="also restart the Codex daemon (before the bridge) when no Codex turn is running: "
        "the first rollout of the per-bot git identity needs it (issue #214); a VM with a "
        "running Codex turn is reported and keeps its daemon",
    )
    parser.add_argument(
        "--if-idle",
        type=int,
        metavar="MINUTES",
        help="with a release (#996): roll out only a VM with no turn, job or login now, no zab "
        "activity for MINUTES, load under 0.5 and no other run's hold; skip any other, unchanged",
    )
    parser.add_argument(
        "--auto-result",
        action="store_true",
        help="with a release: print for each row, as it ends, `auto result: ` and its outcome, "
        "with what it needs from a person, as one JSON line, bounded and redacted, for the admin "
        "bot's summary (#1938); none in a dry run",
    )
    parser.add_argument(
        "--lean-shared",
        action="store_true",
        help="install lean-project and make ~/lean/workspace's Mathlib the VM's one shared, "
        "read-only copy that Lean projects link to (issue #205), then check a Mathlib file and "
        "a comparator run as agent; runs alone without --tag/--wheel",
    )
    parser.add_argument(
        "--lean-reclaim",
        choices=("report", "apply"),
        default="",
        help="private Mathlib copies (about 8 GB each) in the participant's checkouts and topic "
        "worktrees, on the shared pins: report them, or apply: replace each with the shared "
        "link (only when no turn runs; projects lean or lake is working in are skipped). Needs "
        "lean-project (--lean-shared, here or before)",
    )
    parser.add_argument(
        "--lean-shared-default",
        action="store_true",
        help="with a release (#704): --lean-shared on each VM whose Mathlib isn't shared yet; "
        "a VM that has it is only probed (no timing), one with no Lean workspace is noted",
    )
    parser.add_argument(
        "--idle-stop-default",
        type=int,
        metavar="MINUTES",
        help="with a release (#704): --idle-stop MINUTES on each VM with no idle-stop timer whose "
        "waker is on (--has-waker), unless its idle stop was turned off on purpose (--idle-stop "
        "0); a timer that is on keeps its minutes and gets this release's idle_stop.py (#655); "
        "every other VM is left as it is",
    )
    parser.add_argument(
        "--has-waker",
        action="append",
        default=[],
        metavar="SLUG[=INSTANCE]",
        help="this row's VM is opted in to the waker (repeatable; `all`: every selected row): "
        "--idle-stop-default turns idle stop on there alone; with =INSTANCE, the waker's "
        "instance ID for the row, only on the VM that is that instance",
    )
    add_start_stopped(parser)
    args = parser.parse_args(argv)
    if args.restart_codex and (args.uninstall or not (args.tag or args.wheel)):
        parser.error("--restart-codex needs a release (--tag or --wheel)")
    if args.if_idle is not None and (args.uninstall or not (args.tag or args.wheel)):
        parser.error("--if-idle needs a release (--tag or --wheel)")
    if args.if_idle is not None and not 1 <= args.if_idle <= 1440:
        parser.error("--if-idle takes 1 to 1440 minutes")
    if args.auto_result and (args.uninstall or not (args.tag or args.wheel)):
        parser.error("--auto-result needs a release (--tag or --wheel)")
    if args.if_idle is not None and args.adopt_spare:
        parser.error("--if-idle can't be combined with --adopt-spare: a spare runs no bridge")
    if args.if_idle is not None and args.codex_binary != CODEX_BINARY:  # #1203
        parser.error(
            "--if-idle can't be combined with --codex-binary: its check that the rollout leaves "
            f"the VM's Codex as it is reads {CODEX_BINARY}, and the service step would restart a "
            "daemon running another"
        )
    if args.if_idle is not None and args.restart_codex:  # Codex round 7
        parser.error(
            "--if-idle can't be combined with --restart-codex: a Codex sub-agent can run in the "
            "daemon with no turn of zab's, and the restart would end it"
        )
    if args.if_idle is not None and args.lean_reclaim == "apply":  # Codex round 5
        parser.error(
            "--if-idle can't be combined with --lean-reclaim apply: its own check and stop of "
            "the bridge, after the gate is opened again, could cut a turn"
        )
    mention_after_s = MENTION_AFTER_S if args.mention_after_s is None else args.mention_after_s
    if not 0 <= mention_after_s <= MENTION_AFTER_MAX:
        parser.error(f"--mention-after-s takes 0 to {MENTION_AFTER_MAX} seconds")
    if args.mention_after_s is not None and (args.uninstall or not (args.tag or args.wheel)):
        parser.error("--mention-after-s needs a release (--tag or --wheel): it is written there")
    refserve_owner = REFSERVE_OWNER if args.refserve_owner is None else args.refserve_owner
    if not GITHUB_OWNER.fullmatch(refserve_owner):
        parser.error("--refserve-owner must be a GitHub organization's name")
    if args.refserve_owner is not None and (args.uninstall or not (args.tag or args.wheel)):
        parser.error("--refserve-owner needs a release (--tag or --wheel): it is written there")
    if args.idle_stop is not None and (args.idle_stop < 0 or 0 < args.idle_stop < IDLE_STOP_MIN):
        parser.error(f"--idle-stop takes at least {IDLE_STOP_MIN} minutes (0 removes the timer)")
    if args.idle_stop is not None and args.uninstall:
        parser.error("--idle-stop can't be combined with --uninstall")
    if (args.lean_shared or args.lean_reclaim) and args.uninstall:
        parser.error("--lean-shared and --lean-reclaim can't be combined with --uninstall")
    defaults = args.lean_shared_default or args.idle_stop_default is not None
    if defaults and (args.uninstall or not (args.tag or args.wheel)):
        parser.error("the defaults (--lean-shared-default, --idle-stop-default) need a release")
    if args.lean_shared_default and args.lean_shared:
        parser.error("give --lean-shared or --lean-shared-default, not both")
    if args.idle_stop_default is not None and args.idle_stop is not None:
        parser.error("give --idle-stop or --idle-stop-default, not both")
    if args.idle_stop_default is not None and args.idle_stop_default < IDLE_STOP_MIN:
        parser.error(f"--idle-stop-default takes at least {IDLE_STOP_MIN} minutes")
    bad = [w for w in args.has_waker if "=" in w and not INSTANCE_RE.fullmatch(w.partition("=")[2])]
    if bad:
        parser.error(f"--has-waker takes SLUG or SLUG=i-<instance ID>, not {bad[0]!r}")
    if "all" in (w.lower() for w in args.has_waker) and len(args.has_waker) > 1:
        parser.error("--has-waker all names every selected row: give it alone")
    # a slug given twice would keep its last value, and a bare one drops the instance check
    # (review round 3 of #705)
    given = [w.lower().partition("=")[0] for w in args.has_waker]
    twice = next((s for s in given if given.count(s) > 1), None)
    if twice is not None:
        parser.error(f"--has-waker names {twice} twice: give each row once")
    if args.has_waker and args.idle_stop_default is None:
        parser.error("--has-waker only says where --idle-stop-default applies")
    if args.row_setting and (args.uninstall or not (args.tag or args.wheel)):
        parser.error("--row-setting needs a release (--tag or --wheel): it is written there")
    steps_only = (
        args.idle_stop is not None or args.lean_shared or bool(args.lean_reclaim)
    ) and not (args.tag or args.wheel)
    if not args.uninstall and not steps_only and not (args.tag or args.wheel):
        parser.error("name the release: --tag vX (public repository) or --wheel PATH")
    if args.refserve_url and (
        not args.refserve_url.startswith("https://") or any(c.isspace() for c in args.refserve_url)
    ):
        parser.error("--refserve-url must be an https:// URL (or '' for none)")

    try:
        rows = select_rows(load_roster(args.roster), args.only)
        pairs = [w.lower().partition("=") for w in args.has_waker if w.lower() != "all"]
        named = {slug: instance for slug, _, instance in pairs}
        select_rows(load_roster(args.roster), list(named))  # an unknown slug is an error too
    except ValueError as exc:
        print(f"roster: {exc}", file=sys.stderr)
        return 1
    try:  # where each VM named by its instance answers now (#917); a dry run connects nowhere
        addresses = Placeholders() if args.dry_run else lookup(args, rows)
    except ValueError as exc:
        print(f"refusing: {exc}", file=sys.stderr)
        return 2
    try:
        own = row_settings(args.row_setting, {slug_of(r) for r in rows})
    except ValueError as exc:
        print(f"refusing: {exc}", file=sys.stderr)
        return 2
    if "all" in (w.lower() for w in args.has_waker):
        named = {slug_of(r): "" for r in rows}
    woken = list(named)
    multi_party: bool | None = args.multi_party
    no_release = args.uninstall or steps_only  # nothing installed: no release config to read
    try:
        source = None if no_release else artifact_config(args.wheel, args.tag)
    except WheelRefused as exc:  # its words name the remedy (#1273)
        print(f"refusing: {exc}", file=sys.stderr)
        return 2
    except ReleaseRefused as exc:  # the release's own file, in the bot's words (#1364)
        print(exc, file=sys.stderr)
        return 2
    if not no_release and args.wheel and os.path.isfile(args.wheel):
        if source is None:
            # a wheel that is there, whose zab/config.py can't be read: a copy whose directory
            # lists none, or one this user can't read. The bot refuses it in these words, with
            # its remedy (`kept.lacking`, `kept.unreadable`), where the tag's here couldn't help
            # (#1343's review, B1)
            print(
                f"cannot read zab/config.py of the wheel {pathlib.Path(args.wheel).name}: "
                f"{another_copy(args.wheel)}",
                file=sys.stderr,
            )
            return 2
    if not no_release and source is None:
        # unknown is not "absent" (codex on #167): without the release's config, neither
        # writing the key nor leaving it out is safe
        what = f"the wheel {args.wheel}" if args.wheel else f"the tag {args.tag}"
        print(
            f"cannot read zab/config.py of {what}: fetch the tag (git fetch --tags) or pass "
            "the release's --wheel",
            file=sys.stderr,
        )
        return 2
    try:
        pins = None if no_release else release_pins(args.wheel, args.tag)
        models = {} if no_release else release_models(args.wheel, args.tag)
        idle = args.if_idle is not None and not no_release  # its daemon check's (#996)
        revision = release_revision(args.wheel, args.tag) if idle else None
        rendering = (
            release_revision(args.wheel, args.tag, name="CODEX_DAEMON_RENDERING") if idle else None
        )
        never = idle_refusal(release_keeps_codex(args.wheel, args.tag), rendering) if idle else ""
    except WheelRefused as exc:  # the wheel's, not the release's file alone (#1273)
        print(f"refusing: {exc}", file=sys.stderr)
        return 2
    except ReleaseRefused as exc:  # its file doesn't parse, in the bot's words (#1364)
        print(exc, file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"the release's zab/pins.py: {exc}", file=sys.stderr)
        return 2
    if never:  # before any VM is reached or started (#1435)
        print(f"refusing: {never}", file=sys.stderr)
        return 2
    # what a release has, read once for every row (Codex round 2 on #1152)
    support = {
        "multi-party": supports_multi_party(source),
        "steer": supports_claude_steer(source),
        "unmentioned": supports_unmentioned(source),
    }
    if not no_release and not support["multi-party"]:
        if not args.multi_party:
            print(
                "note: --no-multi-party changes nothing: the release being installed has no "
                "multi-party feature (bridge.multi_party)",
                file=sys.stderr,
            )
        multi_party = None

    def inherited(key: str) -> bool:
        """A selected row may take the flag's value of `key`: no `--row-setting` of its own, or
        none given at all."""
        return not own or any(key not in own.get(slug_of(r), {}) for r in rows)

    claude_steer: bool | None = args.claude_steer is not False  # on unless --no-claude-steer
    if not no_release and not support["steer"]:
        if args.claude_steer and inherited("steer"):  # named: never rolled out silently without
            print(
                "--claude-steer: the release being installed has no [backends.claude] steer key",
                file=sys.stderr,
            )
            return 2
        claude_steer = None
    unmentioned: str | None = args.unmentioned or UNMENTIONED
    if not no_release and not support["unmentioned"]:
        if args.unmentioned and inherited("unmentioned"):  # named, as --claude-steer
            print(
                "--unmentioned: the release being installed has no bridge.unmentioned key",
                file=sys.stderr,
            )
            return 2
        unmentioned = None
    if not no_release:
        print(multi_party_line(multi_party))
        print(unmentioned_line(unmentioned, multi_party))
        print(claude_steer_line(claude_steer))
        print(mention_after_line(mention_after_s))
        selected = {slug_of(r) for r in rows}
        for line in default_lines(args.lean_shared_default, args.idle_stop_default, selected,
                                  selected & set(woken)):  # fmt: skip
            print(line)
        print(agent_clis_line(pins))
        print(default_models_line(models))
        print(default_efforts_line(args.claude_effort))
        print(raw_log_line(args.claude_raw_log))
    opts = Options(
        tag=args.tag,
        dry_run=args.dry_run,
        wheel=args.wheel,
        out_dir=pathlib.Path(args.out_dir),
        codex_binary=args.codex_binary,
        claude_binary=args.claude_binary,
        uninstall=args.uninstall,
        known_hosts=args.known_hosts,
        addresses=addresses,
        adopt_spares=frozenset(args.adopt_spare),
        refserve_url=args.refserve_url.rstrip("/"),
        refserve_owner=refserve_owner,
        multi_party=multi_party,
        unmentioned=unmentioned,
        claude_effort=args.claude_effort,
        claude_raw_log=args.claude_raw_log,
        claude_steer=claude_steer,
        idle_stop=args.idle_stop,
        restart_codex=args.restart_codex,
        if_idle=args.if_idle,
        auto_result=args.auto_result,
        daemon_revision=revision,
        agent_pins=pins,
        default_models=models,
        worktree_hook=not no_release and supports_worktree_post_create(source),
        mention_after_s=mention_after_s,
        lean_shared=args.lean_shared,
        lean_reclaim=args.lean_reclaim,
        lean_shared_default=args.lean_shared_default,
        idle_stop_default=args.idle_stop_default or 0,
        has_waker=named,
    )
    try:
        per_row = {slug: row_options(opts, mine, support) for slug, mine in own.items()}
    except ValueError as exc:
        print(f"--row-setting {exc}", file=sys.stderr)
        return 2
    for slug, mine in own.items():  # after the lines of the flags, as the release reads them
        print(row_settings_line(slug, mine, per_row[slug]))
    # each row's host in the dry run: its instance (#917, `Placeholders`), else its address
    hosts = {slug_of(r): instance_of(r) or r.get("ip", "") for r in rows}
    dry = (
        DryRunner(
            {host: slug for slug, host in hosts.items() if host},
            verbose=args.verbose,
            instances={host: named.get(slug, "") for slug, host in hosts.items() if host},
            codex=pins.codex if pins else "",
        )
        if args.dry_run
        else None
    )
    # one per run: a connect that fails is retried only to a VM that answered in it (#1009)
    runner: Runner = dry or run_runner(subprocess_runner)
    window = None
    if args.start_stopped is not None:  # #995: power.StartStop, never in a dry run
        try:
            ended = {"cancelled": TERMINATED.is_set, "sleep": TERMINATED.wait}  # SIGTERM's
            window = None if args.dry_run else start_stop(
                args, rows, runner, log=flushed, addresses=opts.addresses, **ended)  # fmt: skip
        except ValueError as exc:
            print(f"refusing: {exc}", file=sys.stderr)
            return 2
        print(start_stopped_line(args.start_stopped), flush=True)
        if window is not None and window.off:
            print(f"start/stop off: {window.off}; stopped VMs are not started", flush=True)
        elif window is not None and window.halted:  # #1031: an earlier workshop's run halted
            print(f"start/stop halted: {window.halted}; stopped VMs are not started", flush=True)

    def vm(row: dict[str, str]) -> VmResult:
        def work() -> VmResult:
            mine = per_row.get(slug_of(row), opts)
            return (steps_vm if steps_only else rollout_vm)(row, mine, runner)

        if window is None:
            return work()

        def refused(why: str) -> VmResult:
            done = VmResult(slug=slug_of(row), host=row.get("host", ""), failures=[why])
            if slug_of(row) in window.shared:  # refused before any start (#917): its kind
                done.refused = start_refusal_kind(window.raised.get(slug_of(row)))
            return done

        if TERMINATED.is_set():  # never a VM started that no row will stop again (#996)
            return refused(f"not started: {GOT_SIGTERM}")
        return window.around(row, work, refused)

    said: set[str] = set()  # the rows whose lines are out (#1938)

    def say(r: VmResult) -> VmResult:
        if args.auto_result and not args.dry_run and r.slug not in said:
            cell = window.cells.get(r.slug, "") if window is not None and not window.off else ""
            flushed(auto_line(r, per_row.get(r.slug, opts), cell))
            said.add(r.slug)
        return r

    results = run_parallel(
        rows,
        lambda row: say(vm(row)),  # as each row ends, its VM stopped again: its cell is final
        parallel=1 if args.dry_run else args.parallel,
        on_error=lambda row, exc: VmResult(
            slug=slug_of(row),
            host=row.get("host", ""),
            failures=[f"{type(exc).__name__}: {exc}"],
        ),
    )
    for line in dry.lines() if dry else []:
        print(line)
    power = dict(window.cells) if window is not None and not window.off else None
    print(render(results, uninstall=args.uninstall, steps_only=steps_only, power=power))
    if window is not None and window.summary():
        print("\n" + window.summary())
    skipped = [r for r in results if r.skipped and not r.failures]  # #996: not failures
    bad = [r for r in results if not r.ok and not (r.skipped and not r.failures)]
    pending = [
        f"{len(vms)} VM(s) ok, {what} pending: expected until {until}"
        for what, vms, until in (
            ("sign-in", [r for r in results if r.ok and r.sign_in_pending], PENDING_SIGN_IN),
            ("owner", [r for r in results if r.ok and r.owner_pending], PENDING_OWNER),
            ("project", [r for r in results if r.ok and r.project_pending], PENDING_PROJECT),
        )
        if vms
    ]
    if pending and not no_release:
        print("\n" + "\n".join(pending))
    if skipped:
        print(f"\n{len(skipped)} VM(s) skipped: nothing was installed there; roll them out again "
              "later")  # fmt: skip
    kept = [r for r in results if r.daemon_kept]  # not skipped: installed (#1350)
    if kept:
        print(f"\n{len(kept)} {KEPT_LINE}")
    if bad:
        print(f"\n{len(bad)} VM(s) failed", file=sys.stderr)
    # a run cut short by SIGTERM never succeeds, its rows skipped or not: a refused probe reads
    # as a use unread, which skips a row (Codex round 5)
    ended = TERMINATED.is_set()
    if ended:
        print(f"\nthe run ended early: {GOT_SIGTERM}", file=sys.stderr)
    for r in results:  # of a row that raised, say
        say(r)
    if window is not None and window.tripped:  # #1031: a plan's later workshops start none
        return HALTED_FAILED_EXIT if bad or ended else HALTED_EXIT
    return 1 if bad or ended else 0


if __name__ == "__main__":
    raise SystemExit(main())

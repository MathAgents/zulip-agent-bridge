"""What the installed zab offers, asked of the build itself (reviewer on #286), and what the
agents' instructions installed with it tell them (#448).

A scenario skips only when its feature is not installed, never because the feature misbehaved:
these probes import the installed package with its own Python (the `uv tool` environment
behind `~agent/.local/bin/zab`) and print one fact. A probe that can't run raises: an unknown
build is an error, not a skip. Fixed code, run as `agent`, with no input but the snippet.
"""

from __future__ import annotations

import re

#: The installed zab's Python: the tool environment `~/.local/bin/zab` links to, else uv's
#: default tool directory. $1 is a fixed snippet of this module.
PROBE = r"""for py in "$(dirname "$(readlink -f /home/agent/.local/bin/zab)")/python" \
    /home/agent/.local/share/uv/tools/zulip-agent-bridge/bin/python; do
  if [ -x "$py" ]; then exec "$py" -c "$1"; fi
done
echo "no installed zab" >&2
exit 127
"""

VERSION = "import zab; print(zab.__version__)"
#: `!vm` (#204) at all, and its redesign (#278-#281: a line per resource, `VM: CPU …%`)
HAS_VM = "import importlib.util as u; print(u.find_spec('zab.tools.vmstat') is not None)"
VM_LINES = "import zab.tools.vmstat as v; print(hasattr(v, 'resources'))"
#: ... with CPU use in CPUs, never a percentage (#441: `1.4 of 8 CPUs`, `2.1 CPUs`)
VM_CPUS = "import zab.tools.vmstat as v; print(hasattr(v, 'cpus_text'))"
#: `!tools` (#475): the VM's list of its software, answered by the bridge
HAS_TOOLS = "import importlib.util as u; print(u.find_spec('zab.core.software') is not None)"
#: `zab sentinel`'s unit, which `zab service install` writes (#204): DM `!vm` and `!restart`
#: are then the sentinel's
HAS_SENTINEL_UNIT = "from zab.commands import service as s; print(hasattr(s, 'SENTINEL'))"
#: ... and `zab doctor`'s `<bot>:sentinel` checks (#588)
HAS_SENTINEL_CHECK = "from zab.commands import doctor as d; print(hasattr(d, 'sentinel_checks'))"
#: Commands as people type them (#709): `!Login`, "`!login`", a leading mention in a DM
HAS_COMMAND_TEXT = (
    "import importlib.util as u; print(u.find_spec('zab.core.command_text') is not None)"
)
#: `!fork` (#202): the help text lists it once the command exists
HAS_FORK = "from zab.core import commands as c; print('!fork' in c.HELP)"
#: ... and its report back to the parent topic and the parent's next input (#202 step 4)
HAS_FORK_REPORT = "import zab.core.peer_context as p; print(hasattr(p, 'fork_context'))"
#: ... and one `!fork` that both bots get forks both into one topic (#712)
HAS_FORK_BOTH = "import zab.core.fork as f; print(hasattr(f, 'fork_of_message'))"
#: `!new` where the bot has a session in the topic: an answer, never "Unknown command" (#985)
NEW_WITH_SESSION = "from zab.core import commands as c; print(hasattr(c, 'new_with_session'))"
#: ... ending "then mention me", answered for the topic where every bot an unmentioned one
#: reaches has a session, and in a DM, that it works in a channel topic (#987)
NEW_IN_DM = "from zab.core import commands as c; print(hasattr(c, 'new_in_dm'))"
#: `!btw` (#716): the help text lists it once the command exists, and each backend answers
#: side questions once it implements them
HAS_BTW = "from zab.core import commands as c; print('!btw' in c.HELP)"
SIDE_QUESTIONS = {
    "claude": "from zab.backends.claude import ClaudeBackend as B; "
    "print(getattr(B.capabilities, 'side_question', False))",
    "codex": "from zab.backends.codex import CodexBackend as B; print(hasattr(B, 'side_question'))",
}
#: ... and Claude's keeps its session's tools, every use refused (#1096)
CLAUDE_SIDE_TOOLS_REFUSED = (
    "import zab.backends.claude as c; print(hasattr(c, 'side_question_settings'))"
)
#: Each Claude session's own auto-memory directory (#1113)
CLAUDE_TOPIC_MEMORY = "import zab.backends.claude as c; print(hasattr(c, 'memory_dir'))"
#: file-server links to a rendered source file keep their `#L` line anchor (#448)
LINE_ANCHORS = "import zab.render.links as l; print(hasattr(l, 'SERVED_LINE_EXT'))"
#: `zab share` (#710): share links, which the file server serves once it is updated too.
HAS_SHARE = "import importlib.util as u; print(u.find_spec('zab.tools.share') is not None)"
#: `zab share --live` (#1109): live links, which the file server serves once it is updated too.
HAS_LIVE = "import zab.tools.share as s; print(hasattr(s, 'share_live'))"
#: An answer's snapshot holds only what it links (#1596), on any file server.
NARROW_SNAPSHOTS = "import zab.workspace.git as g; print(hasattr(g, 'PAGE_FOLDER_EXT'))"
#: ... and `zab share --revoke` takes an answer's link, `--revoke-answers` all of them (#1596)
REVOKE_ANSWERS = "import zab.tools.share as s; print(hasattr(s, 'revoke_answers'))"
#: Sub-agents across a turn's end (#660): Claude's stdin stays open while a background
#: sub-agent runs (#814); a Codex turn that ends with one running says so (#822); and `!stop`
#: stops a Codex thread's sub-agents (#825)
CLAUDE_SUBAGENT_STDIN = (
    "import zab.backends.claude as c; print(hasattr(c, 'SUBAGENT_IDLE_CLOSE_S'))"
)
CODEX_SUBAGENT_NOTE = "import zab.backends.codex_events as e; print(hasattr(e, 'subagent_note'))"
CODEX_SUBAGENT_STOP = (
    "from zab.backends.codex import CodexBackend as B; print(hasattr(B, '_stop_subagents'))"
)
#: `!stop` with no turn running stops the sub-agents an ended Codex turn left running (#851)
#: ... and finds one among the daemon's loaded threads, across a bridge restart (#858)
CODEX_LOADED_STOP = (
    "from zab.backends.codex import CodexBackend as B; print(hasattr(B, '_loaded_subagents'))"
)
CODEX_IDLE_STOP = "from zab.core.session import SessionActor as A; print(hasattr(A, 'stop_idle'))"

#: The agents' instructions, as push_config installs them with `agent_instructions.py`: the
#: organizers' block of this file, between its markers (`START`, `END` there).
INSTRUCTIONS = "/home/agent/.codex/AGENTS.md"
MANAGED = re.compile(r"<!-- zab:managed:start -->\n(.*?)<!-- zab:managed:end -->", re.S)
#: #448's line of `workshop/ami/files/agent-instructions.md`: files render on the file server,
#: and a line can be linked
FILES_RENDER = re.compile(r"Markdown renders as on GitHub.*?#L\d", re.S)
#: #668's line: Claude Code's warning on a background sub-agent is about its findings, so the
#: notes are still due while it runs
NOTES_WHILE_WAITING = re.compile(r"That is about its findings, not its\s+progress")
#: #1180's line: an answer that gives a share or live link makes it the one to click
SHARE_LINK_CLICKED = re.compile(r"make\s+that\s+link\s+the\s+one\s+to\s+click")


#: `zab job start --help` of the installed zab, as `agent` (#655): background jobs, and with
#: `--no-report` in it, report turns when a job ends (#655 part 5)
JOB_HELP = ["/home/agent/.local/bin/zab", "job", "start", "--help"]


def _source(needle: str) -> str:
    """A probe: whether the installed package's source holds `needle`, a fixed phrase that
    only the part it names writes."""
    return (
        "import pathlib, zab; d = pathlib.Path(zab.__file__).parent; "
        f"print(any({needle!r} in p.read_text(errors='ignore') for p in d.rglob('*.py')))"
    )


#: #655's later parts, by a phrase only each writes: the watcher's log event (SPEC §7.14,
#: `job_ended`, part 4, #940), the report turn's request (Appendix A.3, part 5, #942), the reply
#: to `!stop jobs` with none running (part 6a, #934), and topic `!status`'s line of a running
#: job (part 6b, #941)
JOB_WATCHER = _source("job_ended")
JOB_REPORTS = _source("report the result to the user briefly")
JOB_STOP_NAME = _source("No background job is running here.")
JOB_STATUS = _source(" · running since ")
#: #1097: the short jobs' threshold, recorded in `job.json` (SPEC §7.14)
JOB_SHORT = _source("report_after_s")


def job_help(vm) -> str:
    """The installed `zab job start --help`, "" when the build has no `zab job`: argparse
    refuses the word (exit 2, "invalid choice"). Anything else that fails (SSH, a timeout,
    `sudo`) raises, as every probe's does: an unknown build is an error, not a skip (#935's
    review, B6)."""
    res = vm.run(vm.as_agent(*JOB_HELP), check=False, timeout=60)
    if res.ok:
        return res.stdout
    if res.returncode == 2 and "invalid choice" in f"{res.stderr or ''}{res.stdout or ''}":
        return ""
    raise RuntimeError(
        f"zab job start --help: exit {res.returncode}: {(res.stderr or res.stdout)[-200:]!r}"
    )


def ask(vm, snippet: str) -> str:
    """The installed zab's answer to `snippet`; RuntimeError when it can't be asked."""
    argv = ["sudo", "-u", "agent", "-H", "bash", "-c", PROBE, "bash", snippet]
    res = vm.run(argv, check=False, timeout=120)
    if not res.ok:
        raise RuntimeError(f"cannot ask the installed zab: {(res.stderr or res.stdout)[-200:]}")
    return res.stdout.strip()


def has(vm, snippet: str) -> bool:
    answer = ask(vm, snippet)
    if answer not in ("True", "False"):
        raise RuntimeError(f"unexpected answer from the installed zab: {answer[:100]!r}")
    return answer == "True"


def instructions(vm) -> str:
    """The organizers' block of the installed instructions, "" when the file has none;
    RuntimeError when it can't be read."""
    argv = ["sudo", "-u", "agent", "-H", "cat", "--", INSTRUCTIONS]
    res = vm.run(argv, check=False, timeout=60)
    if not res.ok:
        raise RuntimeError(f"cannot read {INSTRUCTIONS}: {(res.stderr or res.stdout)[-200:]}")
    # Without markers the file is the AMI's copy of the organizers' text (workshop/ami/build.sh),
    # which push_config has not yet replaced: no rollout's instructions, so "" (not told). An
    # e2e deploy always runs push_config, and the wheel probe of `files_render` sees the build.
    block = MANAGED.search(res.stdout)
    return block.group(1) if block else ""


def files_render(vm) -> list[str]:
    """What the installed build tells participants about the file server's rendering (#448):
    its instructions say files render, its bridge links lines there; empty when it predates
    both."""
    told = []
    if FILES_RENDER.search(instructions(vm)):
        told.append("the agents' instructions say files render")
    if has(vm, LINE_ANCHORS):
        told.append("the bridge links lines (#L) there")
    return told

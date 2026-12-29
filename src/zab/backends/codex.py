"""Codex backend using the pinned app-server protocol (SPEC §8)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import random
import shlex
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from zab import pins
from zab.backends.codex_events import EventMapper, error_info, item_info, turn_summary
from zab.backends.codex_rpc import CodexRpc, Recheck, RpcError
from zab.backends.codex_settings import ModelCatalog
from zab.backends.codex_usage import snapshot
from zab.config import BackendConfig
from zab.core import presentation as view
from zab.core import types as t
from zab.core.reason import must_verify
from zab.core.settings import reset_fields, with_resets
from zab.core.watchdog import waiting
from zab.render.redact import redact_secrets

PIN = pins.CODEX_VERSION  # zab/pins.py: the release moves it, a rollout applies it (SPEC §8.3)
#: Why a thread another client loaded is refused (§5.5): its shells run in that client's
#: environment. After a boot or wake, typically a terminal's `codex resume` that loaded it before
#: the topic's next message (#632); the app-server unloads it once no client holds it and no turn
#: runs. The loader may also be this bridge before a restart, which the check can't tell apart
#: (an `!attach` soon after a restart, a thread loaded before #830: review of #854, N3).
REFUSED = (
    "Codex thread is already loaded with an unverified git identity, by another client such "
    "as a terminal's codex, or by this bridge before it restarted: quit that client if any, "
    "wait a minute after any turn there ends, then send !status, or the !attach or !fork again "
    "(or restart the app-server when all its turns are idle)"
)
#: A turn that isn't sent, since the thread's load closed before it could be (`start_turn`)
CLOSED = "Codex closed this session's thread before your message went in; use !status to retry."
#: How long a thread's next use waits for the app-server to finish closing it (`_until_closed`,
#: #1646), and how often it looks. A turn's start waits under the admission gate's lock, for which
#: `zab gate close` waits `admission.CLOSE_WAIT_S` (60 s): well under that.
CLOSING_WAIT_S, CLOSING_LOOK_S = 30.0, 1.0
#: How long Codex has to say whether a thread has its load's mark (`_loaded_with`, #1794). Seen on
#: the test VM (0.177.3, Dec 24): under 3 ms, but the first time after a load, which waits for the
#: thread's MCP servers: 0.7 s, and 1.0 s beside one that never got ready.
MARK_WAIT_S = 30.0
#: Threads asked of `thread/list` at once, as #858's probe asked, live (DECISIONS, 2026-11-05),
#: and turns of `thread/turns/list` where one turn is looked for.
THREAD_PAGE = 100
SOURCES = [
    "cli",
    "vscode",
    "exec",
    "appServer",
    "subAgent",
    "subAgentReview",
    "subAgentCompact",
    "subAgentThreadSpawn",
    "subAgentOther",
    "unknown",
]
#: `SandboxPolicy.type` (a response) to `SandboxMode` (a request), for the modes zab sets.
SANDBOX_MODES = {
    "readOnly": "read-only",
    "workspaceWrite": "workspace-write",
    "dangerFullAccess": "danger-full-access",
}
#: `!btw` (#716, SPEC §8.10): the side question's frame, as developer instructions and on its
#: input (0.157.1 doesn't reliably apply new instructions to a copied history, §8.4).
SIDE_QUESTION_FRAME = (
    "This is a side question from your user (`!btw`), asked while you work. Answer it in one "
    "reply from what this conversation already holds: the messages, your replies and the tool "
    "results so far. Don't run commands, edit files, search or call any tool for it: answer "
    "only from the conversation, and say so if it doesn't tell. The question and your answer "
    "stay out of the conversation, and your work goes on as it was."
)
#: The items a side question's turn may have; any other (a command, a file change, a tool
#: call, a web search, a sub-agent) stops it: the read-only sandbox is only the floor. A hook's
#: prompt is text the hook's own run added, not a call of the turn's (review of #739).
SIDE_ITEMS = frozenset(
    {"userMessage", "hookPrompt", "agentMessage", "reasoning", "plan", "contextCompaction"}
)
#: What a side question's fork runs without (`config` on `thread/fork`; the keys of
#: `codex-rs/core/config.schema.json` at rust-v0.157.1): the apps (connectors) and web search
#: here, and every MCP server, plugin and app of the cwd's effective config by name
#: (`_side_config`). `features.apps = false` drops the built-in `codex_apps` MCP server, which
#: 0.157.1 registers for a ChatGPT sign-in whenever that feature is on (its default), whatever
#: `apps._default` says (review of #739).
SIDE_CONFIG = {"apps._default.enabled": False, "features.apps": False, "web_search": "disabled"}
#: How much of the running turn a side question is told, newest kept (`_progress`).
PROGRESS_ITEMS, PROGRESS_CHARS, PROGRESS_ITEM_CHARS = 50, 6000, 600
#: How many pages of `mcpServerStatus/list` a side question reads; more left refuses it.
SIDE_MCP_PAGES = 10
#: `!stop` (#660): how long stopping a thread's sub-agents may take before the thread's own
#: `turn/interrupt` goes out anyway, the page size of `thread/loaded/list` (#858), how deep
#: below the thread the stop follows them, and how many threads it reads at a time.
SUBAGENT_STOP_S, SUBAGENT_LIST_LIMIT, SUBAGENT_MAX_DEPTH = 10.0, 100, 8
SUBAGENT_READS = 8
#: The one approval policy the bridge sends Codex (SPEC §7.6, #1520): no turn of its own asks
#: before it runs a command.
NEVER = "never"
#: What a session with another policy gets, instead of running without asking (`never_asks`):
#: why, what the bridge didn't do, and how to go on.
ASKS = (
    "This session's approval policy is {policy}, but zab no longer lets Codex ask you before it "
    "runs commands: the policy has to be `never`. So the bridge {outcome}"
)
GO_ON = "that starts a session in which Codex runs commands without asking you."
NOT_STARTED = (
    f"started nothing. Mention me with `!new --approval never` and your message: {GO_ON} If you "
    "didn't choose the policy with `--approval`, this agent's config does: whoever set it up can "
    'write `approval = "never"` there.'
)
NOT_FORKED = f"made no fork. Mention me with `!new --approval never` in a new topic: {GO_ON}"
NOT_RUN = (
    "ran nothing, and Codex didn't get your message. Mention me with `!new --approval never` and "
    f"the message in a new topic, or here after `!detach`: {GO_ON} `!session` shows how to go on "
    "with this one in a terminal."
)


def never_asks(approval: str | None, outcome: str, refusal: type[Exception]) -> str:
    """`NEVER`, for a session whose policy it is. One set to another, or to none (`""`: Codex's
    own setting then holds, which may be to ask), is refused: run without asking, it would do
    what its owner had forbidden (SPEC §7.6, §12; #1520). `approval` is the one zab stores, never
    the one Codex reports for the thread, which another client can change between the report and
    the request (Codex rounds 1 and 2 on #1727)."""
    if approval == NEVER:
        return NEVER
    policy = view.code(approval[:40]) if approval else "none (Codex's own setting holds)"
    raise refusal(ASKS.format(policy=policy, outcome=outcome))


def device_code_reply(url: str, code: str) -> str:
    """`!login`'s message (SPEC §4.6): the ChatGPT setting as ChatGPT names it ("Security and
    login", "Enable device code sign-in for Codex…", as of Nov 1, 2026), then the link and code,
    and that nothing goes back into the DM: the bridge answers ✅ when the daemon reports the
    sign-in (#709, as "Start here" says)."""
    return (
        "First, in ChatGPT's settings, under **Security and login**, turn on device code sign-in "
        f"for Codex (*Enable device code sign-in for Codex*). Then open {url} and enter {code}. "
        "Nothing to send back here: I'll answer ✅ when you're done."
    )


def refused_as_closing(exc: RpcError, native_id: str) -> bool:
    """Whether the app-server refused `thread/resume` because it is closing that very thread
    (seen on the test VM on 2026-12-23, the pin 0.177.3, #1646). `-32600` alone covers many
    refusals."""
    return (
        exc.method == "thread/resume"
        and exc.code == -32600
        and str(exc).startswith(f"thread {native_id} is closing;")
    )


@dataclass
class Closing:
    """One close of a thread that its next uses wait for (`_until_closed`, #1646), and what
    those that still wait say once it is no longer noted: that it closed, unless one of them
    gave up."""

    ended: str = "closed"


class CodexBackend:
    kind = "codex"

    def __init__(self, name: str, config: BackendConfig) -> None:
        self.name = name
        self.config = config
        self.home = str(
            Path(config.codex_home or os.environ.get("CODEX_HOME", "~/.codex")).expanduser()
        )
        self.capabilities = t.Capabilities(
            steer=True,
            live_attach=config.connect == "daemon",
            rename=True,
            fork=True,  # thread/fork, verified on 0.157.1 (#202, DECISIONS 2026-10-10)
            side_question=True,  # `!btw`: an ephemeral thread/fork, one read-only turn (#716)
            stop_subagents=True,  # `!stop` with no turn: the loaded threads, loads nothing
        )
        # `!btw` (#716): the messages of each side question's ephemeral thread, by thread id,
        # and the threads of the last ones answered, whose stragglers are dropped
        self.side: dict[str, asyncio.Queue[dict[str, Any]]] = {}
        self.side_ended: deque[str] = deque(maxlen=64)
        self.side_cleanups: set[asyncio.Future[Any]] = set()  # for forks that answered late
        self.rpc: CodexRpc | None = None
        self.mapper = EventMapper()
        self.queue: asyncio.Queue[t.BackendEvent] = asyncio.Queue()
        self.task: asyncio.Task | None = None
        self.ready = asyncio.Event()
        self.settings: dict[str, t.SessionSettings] = {}
        self.defaults: dict[str, t.SessionSettings] = {}
        self.catalog = ModelCatalog()
        self.observed: dict[str, t.SessionSettings] = {}
        # The sandbox a thread's start or resume reported, for a fork whose parent has no
        # explicit one: a native fork inherits none (#202, DECISIONS 2026-10-10).
        self.sandboxes: dict[str, str | None] = {}
        self.settings_pending: dict[str, t.SessionSettings] = {}
        # The threads this backend started: only their defaults (`_remember_defaults`) are known
        # to be Codex's own, not what an older thread last ran on (#1588)
        self.created: set[str] = set()
        self.specs: dict[str, t.SessionSpec] = {}
        self.pending_context: dict[str, str] = {}
        self.own_turns: set[tuple[str, str]] = set()
        self.starting: set[str] = set()
        self.load_locks: dict[str, asyncio.Lock] = {}  # `_loading`
        # The threads whose resume was refused as closing and that nothing has shown closed yet
        # (#1646): opened unloaded, and waited for at their next use (`_until_closed`). Whatever
        # shows one closed drops it: `thread/closed`, a read `notLoaded`, a resume accepted
        self.closing: dict[str, Closing] = {}
        # The threads this connection sent `thread/resume` for, the identity check passed
        # (#632): a load that failed after it, or was cancelled, is retried as the bridge's own.
        # Also the threads it started or forked, which nothing else vouches for once `!attach`
        # passes no record (#830). Each with the identity it sent (`identity_marker`).
        self.resumed: dict[str, dict[str, str] | str] = {}
        # The threads whose last resume was answered and of which no `thread/closed` was handled
        # since: one handled before the answer tells of an earlier load (`_resume`, #1626). Not
        # `resumed`, which that one drops too: a terminal may have made the load that answers
        self.answered: set[str] = set()
        # The threads this connection holds and may run a turn in, each with the `load_mark` its
        # load has: the one it was given (start, fork) or was read to have (`_resume`). Any other
        # thread is resumed and read first (`_load`)
        self.checked: dict[str, str] = {}
        # By a thread whose load's mark is being read, its events since the resume: if the bridge
        # leaves it, it is another client's, and the end of a turn begun there would go unheard
        self.withheld: dict[str, list[t.BackendEvent]] = {}
        # The threads whose identity `_load` reported (`_announce`) in this process
        self.announced: set[str] = set()
        # The run of the app-server this connection reaches (`app_server_instance`, #830): a
        # record of an applied identity vouches only for a load in this run
        self.instance: str | None = None
        self.pending_requests: dict[str, list[dict[str, Any]]] = {}
        self.client_ids: set[str] = set()
        self.usage_observations: dict[str, tuple[dict[str, Any], float]] = {}
        self.login_events: asyncio.Queue[dict[str, Any] | None] | None = None

    async def start(self) -> None:
        if not self.task:
            self.task = asyncio.create_task(self._run())
        await asyncio.sleep(0)

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
            self.task = None
        self.ready.clear()

    async def _run(self) -> None:
        delay = 1
        while True:
            rpc = CodexRpc()
            try:
                await rpc.connect(
                    home=self.home,
                    socket=self.config.socket,
                    binary=self.config.binary or "codex",
                    spawn=self.config.connect == "spawn",
                )
                logging.getLogger(__name__).info(
                    "Connected: %s; home=%s", rpc.identity.get("userAgent", "Codex"), self.home
                )
                self.rpc = rpc
                self.instance = rpc.instance
                self.observed.clear()
                # a new connection: whatever is loaded is checked again
                self.resumed.clear()
                self.checked.clear()
                self.mapper.reconnected()  # sub-agents' states: unknown now (#660)
                self.catalog = ModelCatalog()
                self.ready.set()
                delay = 1
                self.queue.put_nowait(t.BackendStatus(session_id="", up=True))
                while True:
                    message = await rpc.incoming.get()
                    if "disconnected" in message:
                        raise t.BackendUnavailable(message["disconnected"])
                    if "id" in message:
                        await self._asked(message)
                    elif (side := message.get("params", {}).get("threadId")) in self.side:
                        self.side[side].put_nowait(message)  # a side question's (#716)
                    elif side in self.side_ended:
                        pass  # its stragglers (`thread/closed`): no history, no event
                    elif message["method"] == "thread/settings/updated":
                        p = message["params"]
                        values = p["threadSettings"]
                        self.observed[p["threadId"]] = t.SessionSettings(
                            model=values["model"], effort=values.get("effort")
                        )
                        self._remember_sandbox(p["threadId"], values.get("sandboxPolicy"))
                    elif message["method"] == "account/login/completed":
                        if self.login_events is not None:
                            self.login_events.put_nowait(message["params"])
                    elif message["method"] == "serverRequest/resolved":
                        raw_id = message["params"]["requestId"]
                        for pending in self.pending_requests.values():
                            pending[:] = [m for m in pending if m["id"] != raw_id]
                    else:
                        if message["method"] == "thread/tokenUsage/updated":
                            params = message["params"]
                            self.usage_observations[params["threadId"]] = (
                                params["tokenUsage"],
                                time.time(),
                            )
                        elif message["method"] == "thread/closed":  # unloaded: no longer ours
                            self.resumed.pop(message["params"]["threadId"], None)
                            self.answered.discard(message["params"]["threadId"])
                            self.closing.pop(message["params"]["threadId"], None)
                        elif message["method"] == "thread/status/changed" and self._unloaded(
                            message["params"]
                        ):
                            # every unload, also one no `thread/closed` tells of: another client's
                            # archiving ends this connection's hold (0.177.3's source, #1794)
                            self.answered.discard(message["params"]["threadId"])
                            self.checked.pop(message["params"]["threadId"], None)
                        for event in self.mapper.notification(
                            message["method"], message.get("params", {})
                        ):
                            if (
                                isinstance(event, t.ItemCompleted)
                                and event.item.kind == t.ItemKind.USER_MESSAGE
                            ):
                                if event.item.client_id not in self.client_ids:
                                    event = replace(event, item=replace(event.item, client_id=None))
                            if isinstance(event, t.TurnStarted) and not event.moved:
                                observed = self.observed.get(event.session_id)
                                if observed:
                                    event = replace(
                                        event, model=observed.model, effort=observed.effort
                                    )
                            held = self.withheld.get(event.session_id)
                            (self.queue.put_nowait if held is None else held.append)(event)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.queue.put_nowait(
                    t.BackendStatus(session_id="", up=False, message=type(exc).__name__)
                )
            finally:
                if self.login_events is not None:
                    self.login_events.put_nowait(None)
                self.ready.clear()
                self.rpc = None
                self.pending_requests.clear()
                await rpc.close()
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))  # noqa: S311
            delay = min(60, delay * 2)

    async def usage(self, session_id: str) -> t.Usage:
        limits, limits_observed = None, None
        try:
            async with asyncio.timeout(5):
                limits = await self._call("account/rateLimits/read")
            limits_observed = time.time()
        except Exception as exc:
            logging.getLogger(__name__).warning("Usage limits read failed: %s", type(exc).__name__)
        tokens, observed = self.usage_observations.get(session_id, ({}, None))
        return snapshot(tokens, observed, limits, limits_observed)

    def events(self) -> AsyncIterator[t.BackendEvent]:
        return self._events()

    async def _events(self) -> AsyncIterator[t.BackendEvent]:
        while True:
            yield await self.queue.get()

    async def _call(self, method: str, **params: Any) -> dict[str, Any]:
        if not self.rpc or not self.rpc.up:
            raise t.BackendUnavailable("Codex daemon unavailable")
        return await self.rpc.call(method, params)

    async def _start_call(self, recheck: Recheck, **params: Any) -> dict[str, Any]:
        """`_call` of a `turn/start`, with what must still hold when it is sent again."""
        if not self.rpc or not self.rpc.up:
            raise t.BackendUnavailable("Codex daemon unavailable")
        return await self.rpc.call("turn/start", params, recheck=recheck)

    async def _kept_call(
        self, method: str, recheck: Recheck | None = None, **params: Any
    ) -> dict[str, Any]:
        """`_call` without the RPC's deadline: a side question's fork or turn, whose answer
        `_kept` cleans up however late it comes (codex round 4 on #739)."""
        if not self.rpc or not self.rpc.up:
            raise t.BackendUnavailable("Codex daemon unavailable")
        return await self.rpc.call(method, params, keep=True, recheck=recheck)

    async def _asked(self, message: dict[str, Any]) -> None:
        """A request of Codex's to its client (SPEC §7.6, §8.5): none is passed on to Zulip. One
        of the bridge's own turn is declined, an approval among them, which a turn begun before
        #1520 may still ask for. One of any other turn is its own client's to answer."""
        assert self.rpc
        method, p = message["method"], message.get("params", {})
        sid, tid = p.get("threadId", ""), p.get("turnId", "")
        side = sid in self.side or sid in self.side_ended  # a side question never asks (#716)
        if not side and (sid, tid) not in self.own_turns:
            if sid in self.starting:
                self.pending_requests.setdefault(sid, []).append(message)
            return
        answer: dict[str, Any] = {"error": {"code": -32601, "message": "not supported by zab"}}
        if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            answer = {"result": {"decision": "decline"}}
        await self.rpc.send({"id": message["id"], **answer})
        if sid in self.side:  # declined, never shown; one after the answer, too
            self.side[sid].put_nowait({"method": "zab/declined", "params": {"request": method}})
        if side:
            return
        logging.getLogger(__name__).warning(
            "Codex asked (%s) in a turn of the bridge's: declined", method, extra={"session": sid}
        )
        self.queue.put_nowait(  # nothing failed for the user: information (#677)
            t.Notice(
                session_id=sid,
                level="info",
                message="Codex asked for something the bridge can't do from Zulip "
                f"({view.code(str(method))}), so the bridge declined it. Codex was told and "
                "can carry on.",
            )
        )

    def _info(self, thread: dict[str, Any], settings: t.SessionSettings) -> t.SessionInfo:
        sid = thread["id"]
        resume = f"CODEX_HOME={shlex.quote(self.home)} codex resume {shlex.quote(sid)}"
        return t.SessionInfo(
            native_id=sid,
            cwd=thread["cwd"],
            settings=settings,
            resume_hint=resume,
            title=thread.get("name"),
            preview=thread.get("preview"),
            updated_at=thread.get("updatedAt"),
        )

    async def _identity_config(self, spec: t.SessionSpec) -> dict:
        # Resolve the cwd's effective layers through Codex, without opening config files.
        # Never replace the user's existing secret exclusions or unrelated overrides.
        result = await self._call("config/read", cwd=spec.cwd, includeLayers=False)
        return identity_config(spec, result["config"].get("shell_environment_policy") or {})

    async def create_session(self, spec: t.SessionSpec) -> t.SessionInfo:
        never_asks(spec.settings.approval, NOT_STARTED, ValueError)
        if spec.settings.model is not None or spec.settings.effort is not None:
            if await self.catalog.load_for(self, spec.settings.model) is not None:
                self.catalog.validate(spec.settings, t.SessionSettings(), t.SessionSettings())
        params = {
            "config": await self._identity_config(spec),
            "cwd": spec.cwd,
            "serviceName": "zab",
            "developerInstructions": spec.context_prompt,
        }
        for field, key in (
            ("model", "model"),
            ("approval", "approvalPolicy"),
            ("sandbox", "sandbox"),
        ):
            if value := getattr(spec.settings, field):
                selected = self.catalog.find(value) if field == "model" else None
                params[key] = selected["model"] if selected else value
        response = await self._call("thread/start", **params)
        spec = remember_identity(spec, self.instance, mark := load_mark(spec))
        info = self._info(response["thread"], spec.settings)
        self.resumed[info.native_id] = identity_marker(spec)  # loaded by this connection
        self.checked[info.native_id] = mark
        self.settings[info.native_id] = spec.settings
        self.created.add(info.native_id)
        self._remember_defaults(info.native_id, response, spec.settings)
        self.specs[info.native_id] = spec
        self.mapper.totals[info.native_id] = {}
        await self.rename(info.native_id, spec.name)
        return info

    async def open_session(self, native_id: str, spec: t.SessionSpec) -> t.SessionInfo:
        """Reopen a session (SPEC §7.8.1, §8.4): `thread/resume` when the app-server holds the
        thread loaded, as a turn still running across a bridge restart needs; a thread it
        doesn't hold is only read, and loaded at its next use (#632). Each loaded thread runs
        its own stdio MCP servers (on the VMs, a `lean-lsp-mcp` of about 54 MB), and the
        app-server holds none after a boot or wake: resuming every session then loaded one per
        Codex session the VM ever had.

        A thread still loaded, as after a restart of the bridge alone, is resumed with its ID
        alone if it was loaded for this very session (`load_mark`, #1794). Given `config` or
        `developerInstructions`, Codex shuts an idle one without a client down and loads it again:
        2.04 s on the test VM with 0.177.3, and what its turns left running ends. A round takes the
        reopens one after the other, those with something to do first (`Reopen.turn`).

        Unloaded, `thread/read` says `notLoaded` and `thread/turns/list` reads the rollout,
        both without loading it on 0.157.1, where a turn the app-server lost reads
        `interrupted`: the snapshot a resume would give. The thread joins `mapper.closed`,
        which `start_turn`, `fork_session`, `side_question` and `update_settings` load first
        (`_load`). A read that fails, or a turn in progress (another client loaded it
        meanwhile), resumes it now, as before.

        A thread the app-server is closing, idle and without a client for a minute, as after a
        restart of the bridge alone, still reads loaded, and its resume is refused
        (`refused_as_closing`, #1646). It is opened as an unloaded one, at once: the resume isn't
        sent again, and the round of the other sessions' reopens doesn't wait. Another open while
        it closes, a reopen or an `!attach`, finds it loaded with no record to vouch for it, and
        is refused (§5.5)."""
        async with self._loading(native_id):
            return await self._open(native_id, spec)

    @contextlib.asynccontextmanager
    async def _loading(self, native_id: str) -> AsyncIterator[None]:
        """One open or load of a thread at a time (#632): a second one, such as a `!btw` while
        the first turn after a wake loads the thread, would find it loaded by the first and,
        were it still in `mapper.closed`, refuse it as another client's."""
        async with self.load_locks.setdefault(native_id, asyncio.Lock()):
            try:
                yield
            finally:  # it failed or was cancelled before the mark was read
                if native_id in self.checked:  # open before, and still
                    self._tell(native_id)
                # Else not even that the session's own turn ended: the answer may have come while
                # the bridge was away, and the next open's snapshot has both, and settles the turn
                self.withheld.pop(native_id, None)

    def _tell(self, native_id: str) -> None:
        for event in self.withheld.pop(native_id, ()):
            self.queue.put_nowait(event)

    async def _load(self, native_id: str, spec: t.SessionSpec, *, wait: bool = True) -> None:
        """At its next use, load a thread `open_session` read unloaded or the server closed,
        then report the identity it is now loaded with (`_announce`), at once: whatever its
        caller does next may fail (a refused `!effort`, a fork without a completed turn, a
        `turn/start` error), and the thread's later uses load nothing, so nothing else would
        report it (codex round 2 on #818). A settings change reports again after it.

        `wait`: for a thread still closing (`_until_closed`), before the lock, so that a load
        that doesn't wait isn't held up by one that does. A `!fork` doesn't (`fork_session`)."""
        if wait:
            await self._until_closed(native_id)
        async with self._loading(native_id):
            if self._unchecked(native_id):
                await self._resume(native_id, spec)
                self._announce(native_id, self.settings[native_id])

    async def _until_closed(self, native_id: str) -> None:
        """Wait, `CLOSING_WAIT_S` at most, for a thread opened while the app-server was closing
        it (#1646) to read `notLoaded`, or for its `thread/closed`. No resume has been sent for
        this use yet. Whatever ends the wait, `_resume` then checks the thread as one of unknown
        identity (§5.5): still closing, or loaded by another client since, it is refused, and
        `!status` tries again.

        Uses that wait side by side, a turn and a `!btw`, stop together: the first to give up
        ends the wait of all, and each logs why. A thread whose first read says `notLoaded` had
        closed before this use: nothing was waited for, and nothing is logged."""
        if (close := self.closing.get(native_id)) is None:
            return
        started, looked, outcome = time.monotonic(), False, None
        try:
            async with asyncio.timeout(CLOSING_WAIT_S):  # a read that stalls included
                while native_id in self.closing:
                    if self._unloaded(await self._read(native_id)):
                        outcome = "closed"
                        break
                    looked = True
                    await waiting(asyncio.sleep(CLOSING_LOOK_S))
        except TimeoutError:
            if native_id in self.closing:  # its `thread/closed` may have come while a read stalled
                close.ended = "not closed"
        except RpcError:
            outcome = "unknown, its read was refused"
            if native_id in self.closing:
                close.ended = outcome
        self.closing.pop(native_id, None)
        if outcome == "closed" and not looked:
            return
        logging.getLogger(__name__).info(
            "Waited %.1f s for thread %s to close: %s",
            time.monotonic() - started,
            native_id,
            outcome or close.ended,
        )

    def _unchecked(self, native_id: str) -> bool:
        """Whether the thread may be loaded by anyone, or not at all: no turn of the bridge's runs
        in it before a resume has read its load's mark (`_load`, #1794)."""
        return native_id in self.mapper.closed or native_id not in self.checked

    def _announce(self, native_id: str, settings: t.SessionSettings) -> None:
        """`SessionChanged` with the session's settings, which the core persists: after the
        bridge's own load, its `applied_git_identity` (§5.5), which the unloaded open didn't
        record, so that a restart of the bridge alone trusts the thread the bridge loaded and
        checks one another client loaded first (review of #818). Again after a settings change,
        so that an announcement still queued never overwrites it with older settings."""
        self.announced.add(native_id)
        self.queue.put_nowait(t.SessionChanged(session_id=native_id, settings=settings))

    async def _read(self, native_id: str) -> dict[str, Any]:
        """The thread without its turns, which loads nothing."""
        return (await self._call("thread/read", threadId=native_id, includeTurns=False))["thread"]

    @staticmethod
    def _unloaded(thread: dict[str, Any]) -> bool:
        return (thread.get("status") or {}).get("type") == "notLoaded"

    async def _ended_turns(self, native_id: str) -> list[dict[str, Any]] | None:
        """The thread's last turns, which reading loads nothing for; None if one is in progress."""
        turns = await self._call(
            "thread/turns/list",
            threadId=native_id,
            limit=2,
            sortDirection="desc",
            itemsView="summary",
        )
        running = any(turn["status"] == "inProgress" for turn in turns["data"])
        return None if running else turns["data"]

    async def _open(self, native_id: str, spec: t.SessionSpec) -> t.SessionInfo:
        thread = turns = None
        try:
            thread = await self._read(native_id)
            if self._unloaded(thread):
                self.closing.pop(native_id, None)
                turns = await self._ended_turns(native_id)
        except RpcError:  # no rollout yet, …: resumed, as before
            turns = None
        if turns is None:
            try:
                return await self._resume(native_id, spec)
            except RpcError as exc:
                if thread is None or not refused_as_closing(exc, native_id):
                    raise
                self.closing.setdefault(native_id, Closing())
                with contextlib.suppress(RpcError):
                    turns = await self._ended_turns(native_id)
                if turns is None:
                    raise
                logging.getLogger(__name__).info(
                    "Codex is closing thread %s: opened without resuming it", native_id
                )
        # Its spec (owned turns, client ids) is the one `_load` resumes it with. No identity is
        # recorded as applied (§5.5): whoever loads the thread first sets its environment, maybe
        # a terminal's client, and a persisted record would vouch for that load after a restart
        # of the bridge alone (review of #818). `_load` reports it once the bridge has loaded it.
        spec = replace(spec, settings=without_record(spec.settings))
        info = self._info(thread, spec.settings)
        self._listed(info, turns)
        self.mapper.active.pop(native_id, None)
        # No defaults, pending settings or sandbox until a resume reports the resolved ones
        # (`_remember_defaults` sets the defaults once): `thread/read` gives the persisted
        # model and effort, or null "when unavailable" (codex round 1 on #818). They are shown
        # meanwhile (`observed`, which every resume replaces), but not where the next turn is
        # sent another: a value the topic stores, or a reset's (#1588), and no effort of a model
        # it won't run on. What is sent or validated is read only after the load (`start_turn`,
        # `fork_session`, `side_question`, `update_settings`).
        shown = {"model": thread.get("model"), "effort": thread.get("reasoningEffort")}
        marked = reset_fields(spec.settings)
        if "model" in marked or spec.settings.model not in (None, shown["model"]):
            shown = {"model": None, "effort": None}
        if spec.settings.effort is not None:
            shown["effort"] = None
        self.observed[native_id] = t.SessionSettings(**shown | marked)
        self.settings[native_id] = spec.settings
        self.specs[native_id] = spec
        if spec.context_prompt:
            self.pending_context[native_id] = spec.context_prompt
        self.mapper.closed.add(native_id)
        return info

    @staticmethod
    def _listed(info: t.SessionInfo, turns: list[dict[str, Any]]) -> None:
        """The preview, and the running and last ended turns, from `thread/turns/list`."""
        users = [
            item
            for turn in turns
            for item in reversed(turn.get("items", []))
            if item["type"] == "userMessage"
        ]
        if users:
            info.preview = item_info(users[0]).text
        for turn in turns:
            if turn["status"] == "inProgress":
                info.active_turn_id = turn["id"]
            elif info.last_turn is None:
                info.last_turn = turn_summary(turn)

    async def _resume(self, native_id: str, spec: t.SessionSpec) -> t.SessionInfo:
        """`thread/resume`, then the snapshot: the thread is loaded, and this connection gets
        its events. Under `_loading`."""
        revision = self.mapper.revisions.get(native_id, 0)
        # Restore only proven bridge-owned turns before resume can replay their requests.
        self.own_turns.update(
            (native_id, tid) for tid in spec.settings.extra.get("owned_turn_ids", [])
        )
        self.client_ids.update(spec.settings.extra.get("client_ids", []))
        # Loaded threads ignore resume's shell_environment_policy on 0.157.1.
        # Never silently use a participant's identity or interrupt another client.
        # The config first: between the check and the resume only the resume's send is left,
        # for another client to load the thread in (review of #818, N1). So the resume is sent
        # once (`SENT_ONCE`), and the list is asked for whole, without a `limit`: a retry of a
        # later page would leave the first one seconds old (#1592).
        config = await self._identity_config(spec)
        # The mark of a load for this session, and the one that the thread's load may have
        mark = known = load_mark(spec)
        response = None
        if vouched := self._vouched(native_id, spec):
            known = self._known_mark(native_id, spec)
        else:
            cursor = None
            while True:
                page = await self._call("thread/loaded/list", cursor=cursor)
                if native_id in page["data"]:
                    if self._unchecked(native_id):
                        # held by a resume that was given up, Codex would never unload it
                        await self._leave(native_id)
                    # This thread only: the daemon is up, and its other threads reopen.
                    raise t.SessionRefused(REFUSED)
                cursor = page.get("nextCursor")
                if not cursor:
                    break
        how = "resumed as it is"
        if vouched and known == mark:  # which ends nothing that runs in it (#1794)
            response = await self._sent_resume(native_id, spec)
            if not await self._loaded_with(native_id, mark):
                await self._leave(native_id)  # else Codex ignores the configuration
                revision, response = self.mapper.revisions.get(native_id, 0), None
        if response is None:
            given: dict[str, Any] = {"config": config}
            if spec.context_prompt:
                # Also install the bridge instructions when attaching a native CLI thread.
                given["developerInstructions"] = spec.context_prompt
            response = await self._sent_resume(native_id, spec, **given)
            # Codex ignores both where a turn runs or a client holds the thread. Then only a load
            # for the session that the thread was `!attach`ed from will do, by its mark (§5.6)
            if await self._loaded_with(native_id, mark):
                how, known = "loaded for this session", mark
            elif known != mark and await self._loaded_with(native_id, known):
                how = "joined as it is, loaded for the session it was attached from"
            else:
                await self._leave(native_id)
                raise t.SessionRefused(REFUSED)
        self._tell(native_id)
        logging.getLogger(__name__).info("Codex thread %s: %s", native_id, how)
        spec = remember_identity(spec, self.instance, known)
        info = self._info(response["thread"], spec.settings)
        turns = await self._call(
            "thread/turns/list",
            threadId=native_id,
            limit=2,
            sortDirection="desc",
            itemsView="summary",
        )
        self._listed(info, turns["data"])
        if native_id in self.answered:
            self.mapper.closed.discard(native_id)
            self.checked[native_id] = known
        else:  # closed again meanwhile: its next use checks and loads it (`mapper.closed`), and no
            # record of this load is stored, to vouch for whoever loads the thread since (#1626)
            info.settings = without_record(spec.settings)
            spec = replace(spec, settings=info.settings)
        if self.mapper.revisions.get(native_id, 0) != revision:
            info.active_turn_id = self.mapper.active.get(native_id)
            # A turn whose completion the stream handled during this call, and which the list
            # shows still running or not at all, is taken as newer than the list: report it,
            # or recovery ends it as no longer active and drops its answer (§7.8.1). The
            # revision guard leaves out completions handled before the call. A turn that fell
            # off the list's two entries, behind two newer ones from another client within
            # this one call, is not told apart; recovery matches turns by id, so no answer
            # is ever given to another turn.
            seen, done = self.mapper.completed.get(native_id, (0, None))
            listed = {turn["id"] for turn in turns["data"] if turn["status"] != "inProgress"}
            if done and seen > revision and done.turn_id not in listed:
                info.last_turn = done
        elif info.active_turn_id:
            self.mapper.active[native_id] = info.active_turn_id
        else:
            self.mapper.active.pop(native_id, None)
        self.own_turns.update(
            (native_id, tid) for tid in spec.settings.extra.get("owned_turn_ids", [])
        )
        self.client_ids.update(spec.settings.extra.get("client_ids", []))
        self._remember_defaults(native_id, response, spec.settings)
        self.settings[native_id] = spec.settings
        self.specs[native_id] = spec
        # 0.157.1 accepts resume developerInstructions but does not reliably inject
        # them into existing history. Use the §8.4 first-input fallback as well.
        if spec.context_prompt:
            self.pending_context[native_id] = spec.context_prompt
        return info

    async def _sent_resume(
        self, native_id: str, spec: t.SessionSpec, **given: Any
    ) -> dict[str, Any]:
        """The `thread/resume` itself, and what its answer or its refusal says of the load."""
        held = self.resumed.get(native_id)
        self.resumed[native_id] = identity_marker(spec)
        self.withheld.setdefault(native_id, [])
        try:
            response = await self._call(
                "thread/resume", threadId=native_id, excludeTurns=True, **given
            )
        except RpcError as exc:
            if refused_as_closing(exc, native_id):
                # Whoever loads the thread once it has closed, no earlier load vouches for it,
                # neither this connection's nor the stored record's, whatever this caller does
                # next and though no `thread/closed` may come (#1646): `_vouched`
                self.mapper.closed.add(native_id)
                self.resumed.pop(native_id, None)
                # Nor after a restart of the bridge in this run of the app-server: the core
                # stores the settings without the record (the review of #1690, N1). An
                # `!attach` brings none, and has no stored session of its own yet.
                if (bare := without_record(spec.settings)) != spec.settings:
                    self._announce(native_id, bare)
            # else refused: loaded by this connection only if it held it before (review of
            # #854, N2), and no `thread/closed` dropped it while the resume waited (#1626)
            elif held is None:
                self.resumed.pop(native_id, None)
            elif native_id in self.resumed:
                self.resumed[native_id] = held
            raise
        self.closing.pop(native_id, None)  # loaded now, whatever the calls below do
        self.answered.add(native_id)  # a `thread/closed` handled from here on is this load's
        return response

    async def _loaded_with(self, native_id: str, mark: str) -> bool:
        """Whether the thread, as it is loaded now, has the `load_mark`: Codex lists a thread's MCP
        servers by the configuration it was loaded with, and starts none for it (seen on the test
        VM, 0.177.3, #1794). Asked by its name alone, whatever its `runtimeStatus`, and with
        `serverName`: a listing of all may connect to servers. An error, an answer that can't be
        read and none within `MARK_WAIT_S` count as no mark."""
        try:
            async with asyncio.timeout(MARK_WAIT_S):
                page = await self._call(
                    "mcpServerStatus/list",
                    threadId=native_id,
                    serverName=mark,
                    detail="toolsAndAuthOnly",
                )
            return mark in [server["name"] for server in page["data"]]
        except (RpcError, TimeoutError, KeyError, TypeError) as exc:
            logging.getLogger(__name__).info(
                "Codex thread %s: its load's mark can't be read (%s)", native_id, type(exc).__name__
            )
            return False

    async def _leave(self, native_id: str) -> None:
        """Hold the thread no more: whoever it belongs to keeps it, and Codex may load it again.
        A turn that began since the resume isn't told: its end wouldn't be heard."""
        self.checked.pop(native_id, None)
        try:
            with contextlib.suppress(RpcError):
                await self._call("thread/unsubscribe", threadId=native_id)
        finally:
            self.mapper.heard.pop(native_id, None)
            events = self.withheld.get(native_id, [])  # up to when Codex had handled that
            began = {event.turn_id for event in events if isinstance(event, t.TurnStarted)}
            events[:] = [e for e in events if getattr(e, "turn_id", "") not in began]

    def _known_mark(self, native_id: str, spec: t.SessionSpec) -> str:
        """The mark that the load of a vouched thread should have: as this connection read it, else
        by the spec's record, else this session's own. A release before #1794 recorded none, and
        none of its loads has one: the record alone vouches for no load."""
        if not self._unchecked(native_id):
            return self.checked[native_id]
        return spec.settings.extra.get(MARK) or load_mark(spec)

    def _vouched(self, native_id: str, spec: t.SessionSpec) -> bool:
        """Whether a load of the thread the app-server may hold is taken for the bridge's own,
        with the spec's identity (§5.5); if not, `_resume` checks it as an unknown one, refused
        when it is loaded. What a vouched one is loaded with is read all the same
        (`_loaded_with`, #1794).

        - A thread this connection started or forked, or resumed after the check, is loaded by
          the bridge, also when the resume failed or was cancelled after it went out (review
          of #818): retried with the identity it sent. With another one (a
          bot of the same backend attaching it), it is checked, and refused.
        - A thread this connection doesn't hold (opened unloaded, closed by the server, or its
          resume refused as closing, #1646) may have been loaded since by another client, in
          its own environment (#632).
        - Otherwise the spec's record says what the bridge's load applied, and in which run of
          the app-server (`applied_instance`). A record from an earlier boot or run of the
          daemon, or from before #830, vouches for nothing: that run's loads are gone, and the
          thread's first loader since may be a terminal's client (#830). Only the spec's record
          counts, not one held from before: `!attach` passes none (§8.7), so a detached
          session's thread is checked, whatever loaded it since the detach."""
        if (applied := self.resumed.get(native_id)) is not None:
            return applied == identity_marker(spec)
        extra = spec.settings.extra
        return (
            native_id not in self.mapper.closed
            and self.instance is not None
            and extra.get("applied_instance") == self.instance
            and extra.get("applied_git_identity") == identity_marker(spec)
        )

    async def fork_session(self, native_id: str, spec: t.SessionSpec) -> t.SessionInfo:
        """An independent child thread through the parent's last ended turn (#202, SPEC §8.8).

        The boundary is the parent's newest turn no longer in progress (completed, or ended by
        `!stop` or a restart: DECISIONS, "The fork boundary"), read with `thread/turns/list`;
        `thread/fork` copies through it as `lastTurnId`, so a turn running meanwhile stays out.
        A native fork inherits neither model, effort nor sandbox (DECISIONS, 2026-10-10): the
        child gets the parent's effective settings with the spec's explicit values on top, model,
        approval and sandbox on the fork itself, then on each of its turns as the parent's own
        turns send them, effort included (`ThreadForkParams` has no effort). A sandbox the parent
        runs with without having set it goes on the fork only; an approval other than `never`,
        or none, is refused (`never_asks`). The parent is only read: no resume beyond the
        reopen its own next turn would make, no rename, setting or turn.
        """
        parent = self.specs.get(native_id)
        if parent is None:
            raise ValueError("The session to fork from isn't open.")
        # As start_turn would, with its own spec, but without the wait for a thread still closing
        # (#1646): a `!fork` runs in the bot's message handler, and the wait would hold up the
        # messages of its other topics. The load's check refuses a thread still loaded (§8.6).
        await self._load(native_id, parent, wait=False)
        listed = await self._call(
            "thread/turns/list",
            threadId=native_id,
            limit=2,  # one turn at most is in progress
            sortDirection="desc",
            itemsView="notLoaded",
        )
        last = next((turn["id"] for turn in listed["data"] if turn["status"] != "inProgress"), None)
        if last is None:
            raise ValueError("There is no completed turn to fork from yet.")
        await self._settle_resets(native_id)  # as its next turn would (#1588)
        base = self.effective_settings(native_id) or t.SessionSettings()
        given = spec.settings
        # the parent's own policy first: one that asks makes no fork, whatever the child is given
        never_asks(self._stored_policy(native_id), NOT_FORKED, ValueError)
        settings = t.SessionSettings(
            model=given.model or base.model,
            effort=given.effort or base.effort,
            approval=never_asks(given.approval or NEVER, NOT_FORKED, ValueError),
            sandbox=given.sandbox or base.sandbox,
        )
        if settings.sandbox:
            self._sandbox_policy(settings.sandbox)  # refused before anything is created
        # A sandbox the parent runs with without having set it goes on the fork alone, where the
        # server builds the whole policy from the mode and config.toml as for thread/start; on
        # the child's turns a bare `sandboxPolicy` type would drop its network access and
        # writable roots (review of #568). Its turns send what the parent's own turns send.
        fallback = {"sandbox": self.sandboxes.get(native_id)}
        params: dict[str, Any] = {
            "threadId": native_id,
            "lastTurnId": last,
            "cwd": spec.cwd,
            "excludeTurns": True,
            "config": await self._identity_config(spec),  # the child commits as the agent (#214)
            "developerInstructions": spec.context_prompt,
        }
        for field, key in (
            ("model", "model"),
            ("approval", "approvalPolicy"),
            ("sandbox", "sandbox"),
        ):
            if value := getattr(settings, field) or fallback.get(field):
                params[key] = value
        response = await self._call("thread/fork", **params)
        spec = replace(spec, settings=settings)
        spec = remember_identity(spec, self.instance, mark := load_mark(spec))
        info = self._info(response["thread"], spec.settings)
        child = info.native_id
        self.resumed[child] = identity_marker(spec)  # loaded by this connection
        self.checked[child] = mark
        self.settings[child] = spec.settings
        self._remember_defaults(child, response, spec.settings)
        self.specs[child] = spec
        # No zero usage baseline, as for a resumed thread (open_session): the child's totals may
        # include the history it copied, which its first turn must not count (review of #568).
        if spec.context_prompt:
            # As for a resumed thread: the history is the parent's, so the bridge context also
            # goes with the first input (§8.4 fallback).
            self.pending_context[child] = spec.context_prompt
        await self.rename(child, spec.name)
        return info

    async def side_question(self, native_id: str, question: str, *, timeout_s: float) -> str:
        """`!btw` (#716, SPEC §8.10): an ephemeral `thread/fork` through the last ended turn,
        then one turn on it, read-only, approval `never`, with the session's model and effort.

        The fork copies through the newest turn not in progress, as `fork_session` does; a
        running turn can't be copied (`lastTurnId`), so what it has done so far is told in the
        frame (`_progress`). The fork's messages go to the side question, never to the event
        stream or the parent's bookkeeping; an approval it asks for is declined, and an item
        other than `SIDE_ITEMS` stops the turn. Then the fork is unsubscribed and forgotten.
        """
        parent = self.specs.get(native_id)
        if parent is None:
            raise ValueError("This session isn't open yet; send !btw again in a moment.")
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        child = turn = None
        answered = False
        try:
            async with asyncio.timeout(timeout_s):
                await self._load(native_id, parent)  # as its next turn would
                listed = await self._call(
                    "thread/turns/list",
                    threadId=native_id,
                    limit=2,  # one turn at most is in progress
                    sortDirection="desc",
                    itemsView="notLoaded",
                )
                turns = listed["data"]
                last = next((x["id"] for x in turns if x["status"] != "inProgress"), None)
                if last is None:
                    raise ValueError("There is no completed turn to ask about yet.")
                running = next((x["id"] for x in turns if x["status"] == "inProgress"), None)
                frame = SIDE_QUESTION_FRAME + (await self._progress(native_id, running))
                await self._settle_resets(native_id)
                settings = self.effective_settings(native_id) or t.SessionSettings()
                instructions = "\n\n".join(filter(None, (parent.context_prompt, frame)))
                params: dict[str, Any] = {
                    "threadId": native_id,
                    "lastTurnId": last,
                    "ephemeral": True,  # "should not be materialized on disk" (0.157.1)
                    "excludeTurns": True,
                    "cwd": parent.cwd,
                    "approvalPolicy": "never",
                    "sandbox": "read-only",
                    "developerInstructions": instructions,
                    "config": await self._side_config(parent.cwd),  # no MCP servers, …
                }
                if settings.model:
                    params["model"] = settings.model
                fork = asyncio.ensure_future(self._kept_call("thread/fork", **params))
                made = await self._kept(fork, lambda r: self._end_side(r["thread"]["id"], None))
                child = made["thread"]["id"]
                self.side[child] = queue
                await self._check_side_mcp(child)  # before any turn: fail closed
                start: dict[str, Any] = {
                    "threadId": child,
                    "input": self._input(t.UserInput(text=question, client_id=""), frame),
                    "approvalPolicy": "never",
                    "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
                }
                if settings.model:
                    start["model"] = settings.model
                if settings.effort:
                    start["effort"] = settings.effort
                thread: str = child

                async def still_off(_: RpcError) -> None:  # overloaded: checked again (#1626)
                    await self._check_side_mcp(thread)

                begun = asyncio.ensure_future(self._kept_call("turn/start", still_off, **start))
                started = await self._kept(begun, lambda r: self._end_side(thread, r["turn"]["id"]))
                turn = started["turn"]["id"]
                answer = await self._side_answer(queue)
                answered = True
                return answer
        finally:
            if child is not None:
                await self._end_side(child, None if answered else turn)

    async def _side_config(self, cwd: str) -> dict[str, Any]:
        """`SIDE_CONFIG`, and `enabled = false` for every MCP server, plugin and app entry the
        cwd's effective config names (`config/read`, as for the identity policy): MCP tools run
        outside the exec sandbox, and the item that shows one arrives once the call has gone
        out (review of #739). A plugin may bring MCP servers, hooks and skills of its own, and
        an app entry may turn an app on over `_default`. A name a dotted key can't address
        refuses the side question, rather than leave it on. These tables are no typed field of
        `config/read`'s answer: a server that leaves them out turns nothing off, which
        `_check_side_mcp` then catches. What was found is logged (names only, SPEC §14)."""
        config = (await self._call("config/read", cwd=cwd, includeLayers=False))["config"]
        overrides: dict[str, Any] = dict(SIDE_CONFIG)
        found: dict[str, list[str]] = {}
        for table in ("mcp_servers", "plugins", "apps"):
            names = [
                n for n in config.get(table) or {} if not (table == "apps" and n == "_default")
            ]
            found[table] = names
            for name in names:
                if not name or "." in name:
                    raise ValueError(
                        f"A side question can't turn off this agent's {table} entry "
                        f"{view.code(name)}, so the bridge didn't ask it."
                    )
                overrides[f"{table}.{name}.enabled"] = False
        logging.getLogger(__name__).info(
            "Side question config: config/read %s mcp_servers; off: %s",
            "reported" if "mcp_servers" in config else "did not report",
            "; ".join(f"{table} {', '.join(names) or '-'}" for table, names in found.items()),
            extra={"event": "side_question_config"},
        )
        return overrides

    async def _check_side_mcp(self, child: str) -> None:
        """Fail closed (review of #739): the fork's MCP servers as `mcpServerStatus/list`
        reports them for its thread; any that isn't `disabled` (running, starting, not started
        yet, failed, unknown) refuses the side question before its turn, as does a listing
        that can't be read. Logged with each server's state (names only)."""
        servers: list[dict[str, Any]] = []
        cursor = None
        try:
            for _ in range(SIDE_MCP_PAGES):
                page = await self._call(
                    "mcpServerStatus/list", threadId=child, detail="toolsAndAuthOnly", cursor=cursor
                )
                servers += page.get("data", [])
                if not (cursor := page.get("nextCursor")):
                    break
            else:  # pages left unread: an incomplete listing proves nothing (codex on #739)
                raise RuntimeError("incomplete listing")
        except Exception as exc:
            raise ValueError(
                "The bridge couldn't check that this agent's MCP servers are off for the side "
                f"question ({type(exc).__name__}), so it didn't ask it."
            ) from exc
        states = {str(s.get("name")): s.get("runtimeStatus") for s in servers}
        logging.getLogger(__name__).info(
            "Side question MCP servers: %s",
            ", ".join(f"{name}={state}" for name, state in states.items()) or "none",
            extra={"event": "side_question_mcp"},
        )
        on = {name: state for name, state in states.items() if state != "disabled"}
        if on:
            listed = ", ".join(
                f"{view.code(name)} ({state or 'unknown'})" for name, state in on.items()
            )
            raise ValueError(
                f"This agent's MCP servers aren't off for the side question: {listed}, so the "
                "bridge didn't ask it."
            )

    async def _kept(
        self, call: asyncio.Future[dict[str, Any]], late: Callable[[dict[str, Any]], Awaitable[Any]]
    ) -> dict[str, Any]:
        """`call`'s result. Should the side question give up first (its timeout, a shutdown),
        the request goes on, and `late` runs on its result once it comes: the fork or turn the
        server made is still stopped and unsubscribed (codex round 2 on #739). Also when the
        request has just answered and the cancel wins the race to wake this task: the callback
        then runs at once, and `_late` skips a request that failed (codex round 3)."""
        try:
            return await asyncio.shield(call)
        except BaseException:
            call.add_done_callback(lambda done: self._late(done, late))
            raise

    def _late(
        self, done: asyncio.Future[dict[str, Any]], late: Callable[[dict[str, Any]], Awaitable[Any]]
    ) -> None:
        if done.cancelled() or done.exception() is not None:
            return  # nothing was made, or the daemon is gone
        task = asyncio.ensure_future(late(done.result()))
        self.side_cleanups.add(task)
        task.add_done_callback(self.side_cleanups.discard)

    async def _side_answer(self, queue: asyncio.Queue[dict[str, Any]]) -> str:
        """The side question's last agent message once its turn completes; ValueError with a
        user-facing reason for a tool the turn reached for, or a turn that didn't complete."""
        text, error = "", None
        while True:
            message = await queue.get()
            method, p = message["method"], message.get("params", {})
            item = p.get("item") or {}
            if method == "item/started" and item.get("type") not in SIDE_ITEMS:
                raise ValueError(
                    f"Codex reached for a tool ({view.code(str(item.get('type')))}) to answer "
                    "the side question, so the bridge stopped it; ask in the conversation."
                )
            if method == "item/completed" and item.get("type") == "agentMessage":
                text = item.get("text") or text
            elif method == "error":
                error = error_info(p.get("error")) or error
            elif method == "turn/completed":
                status = p["turn"]["status"]
                if status == "completed":
                    return text
                error = error_info(p["turn"].get("error")) or error
                if error is not None and error.kind == t.ErrorKind.AUTH:
                    raise ValueError(
                        "This agent isn't connected to your ChatGPT subscription yet: send me "
                        "!login in a direct message."
                    )
                detail = redact_secrets(error.message.replace("\x00", "")).strip() if error else ""
                line = (detail.splitlines() or [status])[0][:300]
                raise ValueError(view.side_failure("codex", error.kind if error else status, line))

    async def _progress(self, sid: str, turn_id: str | None) -> str:
        """What the running turn has done so far, in words, for a side question's frame: the
        user's messages and the agent's whole, the rest by title, newest kept. "" when there is
        no running turn or its items can't be read."""
        if turn_id is None:
            return ""
        try:
            page = await self._call(
                "thread/items/list",
                threadId=sid,
                turnId=turn_id,
                limit=PROGRESS_ITEMS,
                sortDirection="desc",
            )
            infos = [item_info(entry["item"], completed=False) for entry in page.get("data", [])]
        except Exception as exc:  # the answer goes on through the last ended turn
            logging.getLogger(__name__).info("Side question progress: %s", type(exc).__name__)
            return ""
        lines, left = [], PROGRESS_CHARS
        for info in infos:  # newest first
            if info.kind == t.ItemKind.REASONING:
                continue
            who = {t.ItemKind.USER_MESSAGE: "your user", t.ItemKind.AGENT_MESSAGE: "you"}
            body = info.text if info.kind in who else info.title
            line = f"- {who.get(info.kind, info.kind.value)}: {' '.join((body or '').split())}"
            line = line[:PROGRESS_ITEM_CHARS]
            if len(line) > left:
                break
            lines.append(line)
            left -= len(line) + 1
        if not lines:
            return ""
        return (
            "\n\nThe turn still running in the conversation, which this copy doesn't hold, has "
            "done this so far (the bridge's summary, oldest first):\n" + "\n".join(reversed(lines))
        )

    async def _end_side(self, child: str, turn: str | None) -> None:
        """Stop the side question's turn if it still runs, unsubscribe from its ephemeral
        thread (best effort), and forget it: nothing of it stays in this backend's state. Each
        call has its own limit and failure: a turn that ended meanwhile may refuse its
        interrupt, and the unsubscribe is tried anyway (codex round 1 on #739)."""
        calls = [("thread/unsubscribe", {"threadId": child})]
        if turn is not None:
            calls.insert(0, ("turn/interrupt", {"threadId": child, "turnId": turn}))
        for method, params in calls:
            try:
                async with asyncio.timeout(10):
                    await self._call(method, **params)
            except Exception as exc:
                logging.getLogger(__name__).info("Side question %s: %s", method, type(exc).__name__)
        self.side.pop(child, None)
        self.side_ended.append(child)
        for state in (
            self.observed,
            self.sandboxes,
            self.usage_observations,
            self.mapper.active,
            self.mapper.revisions,
            self.mapper.totals,
            self.mapper.completed,
        ):
            state.pop(child, None)
        self.mapper.closed.discard(child)

    async def lookup_session(self, native_id: str, turn: str | None = None) -> t.SessionInfo | None:
        """Read native metadata without opening a thread (SPEC §8.7), and `turn` in the list of
        its turns (§7.8.1), which loads nothing either, whoever holds the thread."""
        try:
            result = await self._call("thread/read", threadId=native_id, includeTurns=False)
        except RpcError as exc:
            if exc.code == -32600 and str(exc).startswith(
                ("thread not loaded:", "invalid thread id:")
            ):
                return None
            raise
        info = self._info(result["thread"], self.settings.get(native_id, t.SessionSettings()))
        cursor = newest = None
        while turn and not (info.active_turn_id or info.last_turn):
            page = await self._call(
                "thread/turns/list",
                threadId=native_id,
                limit=THREAD_PAGE,
                sortDirection="desc",
                itemsView="notLoaded",
                **({"cursor": cursor} if cursor else {}),
            )
            newest = newest or next(iter(page["data"]), None)
            self._listed(info, [listed for listed in page["data"] if listed["id"] == turn])
            if not (cursor := page.get("nextCursor")):
                break
        ended = not newest or newest["id"] != turn or newest.get("completedAt")
        if not ended and newest["status"] == "interrupted":
            # An error that Codex reports beside a running turn sets `systemError` until the next
            # turn, and the list then says `interrupted` of the one that runs on: the newest, with
            # no time of its end, which a turn really interrupted has. Asked after the list, as an
            # error may have come since the first read.
            result = await self._call("thread/read", threadId=native_id, includeTurns=False)
            if (result["thread"].get("status") or {}).get("type") == "systemError":
                info.active_turn_id, info.last_turn = turn, None
        return info

    async def list_sessions(self, cwd: str | None, limit: int = 20) -> list[t.SessionInfo]:
        """The `limit` threads updated last (SPEC §8.7), asked for in pages (`THREAD_PAGE`)."""
        threads: list[dict[str, Any]] = []
        cursor = None
        while len(threads) < limit:
            page = await self._call(
                "thread/list",
                cwd=cwd,
                limit=min(limit - len(threads), THREAD_PAGE),
                sortKey="updated_at",
                sourceKinds=SOURCES,
                **({"cursor": cursor} if cursor else {}),
            )
            threads += page["data"]
            cursor = page.get("nextCursor")
            if not cursor or not page["data"]:
                break
        return [self._info(x, t.SessionSettings()) for x in threads]

    @staticmethod
    def _input(value: t.UserInput, context: str = "") -> list[dict[str, str]]:
        text = (
            f"<zab-context>\n{context}\n</zab-context>\n\n{value.text}" if context else value.text
        )
        parts = [{"type": "text", "text": text}]
        parts.extend(
            {"type": "localImage", "path": a.path}
            for a in value.attachments
            if a.mime_type.startswith("image/")
        )
        return parts

    async def start_turn(self, session_id: str, turn_input: t.UserInput) -> str:
        if self._unchecked(session_id):  # opened unloaded, or closed since (#632)
            await self._load(session_id, self.specs[session_id])
        marked = await self._settle_resets(session_id)
        settings = self.effective_settings(session_id) or self.settings[session_id]
        approval = never_asks(self._stored_policy(session_id), NOT_RUN, t.SessionRefused)
        params = {
            k: v
            for k, v in {
                "model": settings.model,
                "effort": settings.effort,
                "approvalPolicy": approval,
            }.items()
            if v
        }
        if settings.sandbox:
            params["sandboxPolicy"] = self._sandbox_policy(settings.sandbox)
        # closed while the thread loaded or the resets settled: as in the pause below (#1626). One
        # that is read only once the request is on its way can't be helped
        if self._unchecked(session_id):
            raise t.SessionRefused(CLOSED)
        # What the turn is given persists for the thread's later turns: `!model` answers it, and
        # the turn's status names it, whether or not Codex sends `thread/settings/updated` (#1588)
        sent = {k: params[k] for k in ("model", "effort") if k in params}
        seen = self.observed.get(session_id, t.SessionSettings())
        self.observed[session_id] = replace(seen, **sent)
        self.client_ids.add(turn_input.client_id)
        self.starting.add(session_id)

        async def still_loaded(overloaded: RpcError) -> None:
            # closed in the pause, the thread may be another client's load by now, in its
            # environment (§5.5, #1626): the turn's next try loads it, checked (`_load`)
            if self._unchecked(session_id):
                raise overloaded

        try:
            result = await self._start_call(
                still_loaded,
                threadId=session_id,
                clientUserMessageId=turn_input.client_id,
                input=self._input(turn_input, self.pending_context.get(session_id, "")),
                **params,
            )
            self.pending_context.pop(session_id, None)
            if marked.keys() <= sent.keys():  # else no catalog: the next turn tries the reset again
                self.settings_pending.pop(session_id, None)
                if marked:
                    ran = with_resets(self.settings[session_id], {})
                    self.settings[session_id] = ran
                    if session_id in self.specs:
                        self.specs[session_id] = replace(self.specs[session_id], settings=ran)
                    self._announce(session_id, ran)
            tid = result["turn"]["id"]
            self.own_turns.add((session_id, tid))
            self.mapper.active[session_id] = tid
            self.starting.discard(session_id)
            for message in self.pending_requests.pop(session_id, []):
                try:
                    await self._asked(message)
                except Exception as exc:  # the turn runs all the same: its prompt isn't sent again
                    logging.getLogger(__name__).warning(
                        "Declining a request failed: %s", type(exc).__name__
                    )
            return tid
        finally:
            self.starting.discard(session_id)
            self.pending_requests.pop(session_id, None)

    async def steer(self, session_id: str, turn_id: str, turn_input: t.UserInput) -> None:
        """Refused where `start_turn` would be (§7.6): the turn may be a terminal's, which runs
        its commands without asking. The core holds the message, and its own turn says why."""
        never_asks(self._stored_policy(session_id), NOT_RUN, t.SteerRejected)
        self.client_ids.add(turn_input.client_id)
        try:
            await self._call(
                "turn/steer",
                threadId=session_id,
                expectedTurnId=turn_id,
                clientUserMessageId=turn_input.client_id,
                input=self._input(turn_input, self.pending_context.get(session_id, "")),
            )
            self.pending_context.pop(session_id, None)
        except RpcError as exc:
            raise t.SteerRejected(str(exc)) from exc

    async def interrupt(self, session_id: str) -> None:
        """Stop the thread's turn (§8.4) and its sub-agents' (#660 case 3): the thread's own
        `turn/interrupt` doesn't reach them (codex-rs 0.157.1; DECISIONS, 2026-11-05).

        The running sub-agents its events told of go first, so that their `turn/completed`
        comes before the thread's, whose answer then doesn't call them running. Then the
        thread's turn, if one runs, and in any case any further one the daemon's loaded
        threads show running under it, which a bridge restart left untracked (#858): also
        when the thread's turn ended meanwhile, or its interrupt is refused, which is raised
        after that (Codex round 2 on #825). Each sub-agent step has `SUBAGENT_STOP_S`, and its
        failure never holds back or fails the thread's own stop: it is logged, and a sub-agent
        the events track that still runs is in the turn's answer, whose note says to send
        `!stop` (#822; Codex round 1 on #851)."""
        stopped: set[tuple[str, str]] = set()  # (thread, turn): a resumed one is stopped again
        tid = self.mapper.active.get(session_id)  # the turn that is meant (#1805)
        await self._stop_subagents(session_id, stopped, listed=False, turn_id=tid)
        refused: Exception | None = None
        if tid and self.mapper.active.get(session_id) == tid:  # else it has ended meanwhile
            try:
                await self._call("turn/interrupt", threadId=session_id, turnId=tid)
            except Exception as exc:  # e.g. RpcError: the turn just ended
                refused = exc
        await self._stop_subagents(session_id, stopped, listed=True, turn_id=tid)
        if refused is not None:
            raise refused

    async def stop_subagents(self, native_id: str) -> t.SubagentStop:
        """`!stop` with no turn of the session running (#847): `interrupt`'s second pass
        alone, which needs no loaded thread and loads none (the thread of a session reopened
        unloaded stays so, #632), and no turn of the thread. The number of sub-agent turns
        it interrupted. When any step failed (the daemon down, a read, a sub-agent's lookup or
        its interrupt while its turn runs) or the tree goes past the cap, one may still run:
        `unseen` with what it stopped, or `BackendUnavailable` if it stopped none (Codex round
        1 on #851, round 2 on #861).

        First the thread's own status, from `thread/read` with `includeTurns: false`, which
        loads nothing (DECISIONS, 2026-11-05): `active` is a turn the core doesn't drive, such
        as a terminal client's on a thread it loaded (§8.6), whose sub-agents are that turn's,
        so nothing is stopped (`TurnElsewhere`; review of #851). That read has
        `SUBAGENT_STOP_S`, as the walk does: a hung daemon never holds the session for the
        call's own timeout (review round 2 of #851). Such a turn may start during the walk, so the
        status is read again before each interrupt (#1626): the turn to interrupt was found
        before that read, so it is none that a turn starting after it spawns. Once one runs, the
        rest is left alone: `TurnElsewhere`, or `unseen` with what was stopped before it.

        Live, `thread/list` lists no sub-agent thread (DECISIONS, 2026-11-05, #858): the
        loaded threads, all read, hold every running sub-agent, one started before the
        bridge's last restart included: `unseen` only when not all could be read."""
        try:
            async with asyncio.timeout(SUBAGENT_STOP_S):
                await self._no_turn_elsewhere(native_id)
        except (RpcError, TimeoutError) as exc:
            raise t.BackendUnavailable("Codex's thread could not be read") from exc
        interrupted, complete = await self._stop_subagents(native_id, set(), listed=True, idle=True)
        if not complete and not interrupted:
            raise t.BackendUnavailable("Codex's sub-agents could not all be stopped or checked")
        # what it stopped, and that one may still run (Codex round 2 on #861)
        return t.SubagentStop(len(interrupted), unseen=not complete)

    async def _no_turn_elsewhere(self, native_id: str) -> None:
        """`TurnElsewhere` if the thread, which runs no turn of the core's, is `active`."""
        if ((await self._read(native_id)).get("status") or {}).get("type") == "active":
            raise t.TurnElsewhere(native_id)

    async def _stop_subagents(
        self,
        session_id: str,
        stopped: set[tuple[str, str]],
        *,
        listed: bool,
        idle: bool = False,
        turn_id: str | None = None,
    ) -> tuple[list[str], bool]:
        """Interrupt the running turn of each sub-agent of the thread, at any depth up to
        `SUBAGENT_MAX_DEPTH`, unless `stopped` has that very turn: the thread runs on during
        the first pass and can resume a sub-agent it stopped, with a new turn (Codex round 4
        on #825). The tree is every spawn the threads' events reported
        (`EventMapper.subagents`: an interrupt or a message names no sub-agent), and with
        `listed` also the relations the daemon's loaded threads give (`_loaded_subagents`,
        #858), whatever each one's state: a running grandchild can sit under an idle child
        (Codex on #825). Activity matters only for the interrupt: a sub-agent the events show
        running, or whose read says `active`, is asked for its turn in progress. A sub-agent
        thread that is itself an open session, attached in another topic, is left to that
        topic's `!stop`, and so is all below it
        (review of #825). Its exec sessions run on: Codex ends them only when a thread shuts
        down (DECISIONS, 2026-11-05). The sub-agent threads whose turn it interrupted, and
        whether every step got through: a sub-agent whose turn couldn't be looked up, or whose
        interrupt was refused while its turn runs, may run on (Codex round 1 on #851), and
        each is logged. `idle`: no turn of the core's runs on the thread, and one that starts
        there ends the walk (`stop_subagents`). Else `turn_id` is the thread's turn that is
        stopped, and another that runs there, such as a terminal's, ends the walk (#1805)."""
        log = logging.getLogger(__name__)
        interrupted: list[str] = []
        try:
            async with asyncio.timeout(SUBAGENT_STOP_S):
                edges = {parent: list(kids) for parent, kids in self.mapper.subagents.items()}
                active: set[str] = set()
                pairs, complete = (
                    await self._loaded_subagents(session_id, SUBAGENT_STOP_S / 2)
                    if listed
                    else ([], True)
                )
                for parent, child, busy in pairs:
                    edges.setdefault(parent, []).append(child)
                    if busy:
                        active.add(child)
                queue, visited = [(session_id, 0)], {session_id}
                while queue:
                    parent, depth = queue.pop(0)
                    if depth >= SUBAGENT_MAX_DEPTH:
                        if edges.get(parent):  # deeper than the cap: not walked (review of #861)
                            complete = False
                            log.warning("Sub-agents of %s: deeper than the cap", session_id)
                        continue
                    running = self.mapper.running_subagents(parent)
                    for child in dict.fromkeys(edges.get(parent, [])):
                        if child in visited:  # a cycle, or a child listed twice
                            continue
                        visited.add(child)
                        if child in self.specs:  # another topic's session (`!attach`)
                            continue
                        queue.append((child, depth + 1))
                        turn = self.mapper.active.get(child)
                        try:
                            if turn is None and (child in active or child in running):
                                turn = await self._running_turn(child)
                            if turn and (child, turn) not in stopped:
                                if idle:
                                    await self._no_turn_elsewhere(session_id)
                                elif self.mapper.active.get(session_id) not in (None, turn_id):
                                    return interrupted, False  # the sub-agent may be that turn's
                                stopped.add((child, turn))
                                if await self._interrupted(child, turn):
                                    interrupted.append(child)
                        except RpcError as exc:
                            complete = False
                            log.warning(
                                "Sub-agent %s of %s not stopped: %s",
                                child,
                                session_id,
                                type(exc).__name__,
                            )
        except Exception as exc:  # deliberate breadth: never in the way of the thread's stop
            if isinstance(exc, t.TurnElsewhere) and not interrupted:
                raise
            log.warning("Sub-agents of %s not all stopped: %s", session_id, type(exc).__name__)
            return interrupted, False
        return interrupted, complete

    async def _interrupted(self, thread_id: str, turn_id: str) -> bool:
        """`turn/interrupt` for a sub-agent's turn: True once sent. A refusal is a turn that
        just ended only if the thread's newest turn isn't in progress any more (False);
        otherwise, or if that lookup fails, it is raised."""
        try:
            await self._call("turn/interrupt", threadId=thread_id, turnId=turn_id)
        except RpcError:
            if await self._running_turn(thread_id) is None:
                return False
            raise
        return True

    async def _loaded_subagents(
        self, root: str, budget_s: float
    ) -> tuple[list[tuple[str, str, bool]], bool]:
        """Each loaded thread that is a sub-agent: `thread/loaded/list`, every page, then
        `thread/read` of each (`includeTurns: false`, which loads nothing), whose
        `parentThreadId` is set only on a sub-agent (the pinned schema). A running
        sub-agent's turn keeps its thread loaded, so these hold every one the stop has to
        reach, one no event of this connection told of included (after a bridge restart);
        `thread/list` lists none (both 2026-11-05 rows of DECISIONS, #858). Its parent, its id,
        and whether it is `active`. Only `parentThreadId` makes an edge: a thread's
        `sessionId` is its whole tree's, beyond the topic's thread when that is itself a
        sub-agent, and a thread without a parent is no sub-agent (Codex round 1 on #861).

        An idle sub-agent between the root and a running one may be unloaded: its read gives
        the next edge up, a level at a time, `SUBAGENT_MAX_DEPTH` levels at most; a chain
        still going then makes the pass incomplete, as a failed read does (review of #861).
        Reads go `SUBAGENT_READS` at a time. A topic's own session (`specs`) isn't read: the
        walk leaves it, and what is below it, to its own `!stop`. Whether every read got
        through within `budget_s`."""
        pairs: list[tuple[str, str, bool]] = []
        started, ids, failed = time.monotonic(), [], 0
        gate = asyncio.Semaphore(SUBAGENT_READS)
        # each thread as its read completes: past the budget, what was read still counts
        # (Codex round 2 on #861), and the stop interrupts what it gives
        threads: dict[str, dict[str, Any]] = {}

        async def read(thread_id: str) -> None:
            nonlocal failed
            async with gate:
                try:
                    result = await self._call("thread/read", threadId=thread_id, includeTurns=False)
                except RpcError:
                    failed += 1
                    return
            threads[thread_id] = result["thread"]

        try:
            async with asyncio.timeout(budget_s):
                cursor: str | None = None
                cursors: set[str] = set()
                while True:
                    page = await self._call(
                        "thread/loaded/list",
                        limit=SUBAGENT_LIST_LIMIT,
                        **({"cursor": cursor} if cursor else {}),
                    )
                    ids += page.get("data") or []
                    cursor = page.get("nextCursor")
                    if not cursor or cursor in cursors:
                        break
                    cursors.add(cursor)
                fresh = [i for i in dict.fromkeys(ids) if i not in self.specs]
                for _ in range(SUBAGENT_MAX_DEPTH + 1):  # the loaded ones, then their ancestors
                    if not fresh:
                        break
                    await asyncio.gather(*map(read, fresh))
                    fresh = list(
                        dict.fromkeys(
                            up
                            for thread_id in fresh
                            if (up := (threads.get(thread_id) or {}).get("parentThreadId"))
                            and up != root
                            and up not in threads
                            and up not in self.specs
                        )
                    )
                if fresh:  # a chain deeper than the cap: what is above it is unknown
                    failed += 1
        except (RpcError, TimeoutError) as exc:
            logging.getLogger(__name__).warning(
                "Loaded threads read in part (%d): %s", len(threads), type(exc).__name__
            )
            failed += 1
        for thread_id, thread in list(threads.items()):
            if parent := thread.get("parentThreadId"):
                busy = (thread.get("status") or {}).get("type") == "active"
                pairs.append((parent, thread_id, busy))
        logging.getLogger(__name__).info(
            "Loaded threads read: %d, %d sub-agents, %.2f s%s",
            len(ids),
            len(pairs),
            time.monotonic() - started,
            f", {failed} failed" if failed else "",
            extra={"event": "subagent_loaded"},
        )
        return pairs, not failed

    async def _running_turn(self, thread_id: str) -> str | None:
        """The id of the thread's turn in progress, from its newest turn; RpcError if the
        lookup fails, never taken for none running (Codex round 1 on #851)."""
        result = await self._call(
            "thread/turns/list",
            threadId=thread_id,
            limit=1,
            sortDirection="desc",
            itemsView="notLoaded",
        )
        turns = result.get("data") or []
        return turns[0]["id"] if turns and turns[0].get("status") == "inProgress" else None

    @staticmethod
    def _sandbox_policy(mode: str) -> dict[str, str]:
        types = {
            "read-only": "readOnly",
            "workspace-write": "workspaceWrite",
            "danger-full-access": "dangerFullAccess",
        }
        if mode not in types:
            raise ValueError("unsupported Codex sandbox policy")
        return {"type": types[mode]}

    def _remember_defaults(
        self, sid: str, response: dict[str, Any], overrides: t.SessionSettings
    ) -> None:
        resolved = t.SessionSettings(
            model=response.get("model"), effort=response.get("reasoningEffort")
        )
        self.observed[sid] = resolved
        self._remember_sandbox(sid, response.get("sandbox"))
        marked = reset_fields(overrides)
        if sid not in self.defaults:
            # a reset's own values (#1588), not the thread's, which it leaves behind
            own = replace(resolved, **marked)
            self.defaults[sid] = t.SessionSettings(
                model=own.model if overrides.model is None else None,
                effort=own.effort if overrides.effort is None else None,
            )
        if (marked and sid not in self.settings_pending) or any(
            getattr(overrides, key) is not None
            and getattr(overrides, key) != getattr(resolved, key)
            for key in ("model", "effort")
        ):
            pending = self.catalog.effective(overrides, self.defaults[sid])
            known = {f: value for f, value in marked.items() if value}
            self.settings_pending[sid] = replace(pending, **known)

    async def _settle_resets(self, sid: str) -> dict[str, str | None]:
        """Before a turn, a fork or a side question: the fields marked as reset (#1588), with the
        catalog's defaults for them in `settings_pending` where they aren't known yet: the
        reset found no catalog. With none now either, a fork is given none, and Codex starts it on
        its own defaults."""
        marked = reset_fields(self.settings.get(sid, t.SessionSettings()))
        pending = self.settings_pending.get(sid)
        if marked and pending and not (pending.model and pending.effort):
            if await self.catalog.load(self) is not None:
                default = self.defaults.get(sid, t.SessionSettings())
                self.settings_pending[sid] = self.catalog.effective(pending, default)
        return marked

    def _remember_sandbox(self, sid: str, sandbox: Any) -> None:
        """The sandbox mode a thread runs with, from its start or resume response or a
        `thread/settings/updated`: a fork's when its parent has none set (#202)."""
        self.sandboxes[sid] = (
            SANDBOX_MODES.get(sandbox.get("type")) if isinstance(sandbox, dict) else None
        )

    def _stored_policy(self, sid: str) -> str | None:
        """What `never_asks` judges a session by (§7.6). Not from `effective_settings`, which can
        be a pending model or effort change, with the policy of when that was made."""
        return self.settings.get(sid, t.SessionSettings()).approval

    def effective_settings(self, session_id: str) -> t.SessionSettings | None:
        settings = self.settings.get(session_id)
        if settings is None:
            return None
        if session_id in self.settings_pending:
            return replace(self.settings_pending[session_id])
        observed = self.observed.get(session_id)
        if observed and observed.model:  # an effort not known is that model's, not the default's
            settings = replace(settings, model=observed.model)
        effective = self.catalog.effective(
            settings, self.defaults.get(session_id, t.SessionSettings())
        )
        if observed and session_id not in self.settings_pending:
            effective = replace(
                effective,
                model=observed.model or effective.model,
                effort=observed.effort or effective.effort,
            )
        return effective

    async def update_settings(
        self, session_id: str, settings: t.SessionSettings
    ) -> t.SessionSettings:
        if settings.sandbox:
            self._sandbox_policy(settings.sandbox)
        field, value = self._changed(session_id, settings)
        if (
            session_id in self.mapper.closed
            and session_id not in self.defaults
            and session_id in self.specs
        ):
            # Opened unloaded and never resumed here (#632): a change, and a later reset to
            # the session's own model or effort, are resolved against what a resume reports,
            # as they were when every session was resumed at the start (codex round 1 on #818).
            # A value Codex can't take is refused before that load, and a thread another client
            # holds refuses an unmentioned command as quietly as a wrong value (§4.5; review of
            # #818). The load reports the identity it applied whatever follows, and an accepted
            # change is reported after that (codex round 2 on #818).
            await self._precheck(field, value)
            try:
                await self._load(session_id, self.specs[session_id])
            except t.SessionRefused as exc:
                if must_verify.get():
                    raise t.InvalidSetting(field, value, [], str(exc)) from exc
                raise
        previous = self.settings.get(session_id, t.SessionSettings())
        current = self.effective_settings(session_id)
        default = self.defaults.get(session_id, t.SessionSettings())
        marked = reset_fields(settings)
        fresh = {f for f, value in marked.items() if value is None}
        again = {f for f in fresh - reset_fields(previous).keys() if getattr(previous, f) is None}
        if again and session_id not in self.created:
            # A reset of a field stored as not set, on a thread from before this process, may
            # follow one that a restart lost: what the thread ran on is no default (#1588)
            known = {f: None for f in ("model", "effort") if f in again or "model" in again}
            default = replace(default, **known)
        candidate = settings
        # An effort-only change must keep a terminal-selected (or pending) model.
        if settings.model == previous.model and current and current.model:
            if "model" not in fresh:
                candidate = replace(settings, model=current.model)
            previous = replace(previous, model=current.model)
        if await self.catalog.load_for(self, candidate.model) is not None:
            candidate = self.catalog.validate(candidate, previous, default)
        elif must_verify.get():
            # An unmentioned `!model`/`!effort` (#713): unverified, it may be Claude's value.
            raise t.InvalidSetting(field, value, [], "Codex's model list is unavailable.")
        accepted = replace(
            settings,
            model=candidate.model if settings.model is not None else None,
            effort=candidate.effort,
            extra=dict(settings.extra),
        )
        accepted.extra |= {k: previous.extra[k] for k in APPLIED if k in previous.extra}
        pending = self.catalog.effective(candidate, default)
        if "model" in marked and accepted.effort is None:
            marked["effort"] = None  # the model's, resolved with it
            if pending.model is None:  # no catalog, and no default known: nor is its effort
                pending = replace(pending, effort=None)
        accepted = with_resets(accepted, {f: getattr(pending, f) for f in marked})
        self.settings[session_id] = accepted
        if again:
            self.defaults[session_id] = default
        self.settings_pending[session_id] = pending
        if session_id in self.specs:
            self.specs[session_id] = replace(self.specs[session_id], settings=accepted)
        if session_id in self.announced:  # after any announcement still queued (`_announce`)
            self._announce(session_id, accepted)
        return accepted

    def _changed(self, session_id: str, settings: t.SessionSettings) -> tuple[str, str | None]:
        """The field a `!model` or `!effort` changes, and its new value."""
        original = self.settings.get(session_id, t.SessionSettings())
        field = "model" if settings.model != original.model else "effort"
        return field, settings.model if field == "model" else settings.effort

    async def _precheck(self, field: str, value: str | None) -> None:
        """Before a `!model` or `!effort` loads its thread (review of #818): a value no model
        of the catalog takes is refused, and so, for an unmentioned command (`must_verify`), is
        one without a catalog, as `update_settings` refuses them after it. A reset passes."""
        if value is None:
            return
        models = await self.catalog.load_for(self, value if field == "model" else None)
        if models is None:
            if must_verify.get():
                raise t.InvalidSetting(field, value, [], "Codex's model list is unavailable.")
            return
        if field == "model" and self.catalog.find(value) is None:
            raise t.InvalidSetting("model", value, sorted({m["model"] for m in models}))
        efforts = {e["reasoningEffort"] for m in models for e in m["supportedReasoningEfforts"]}
        if field == "effort" and value not in efforts:
            raise t.InvalidSetting("effort", value, sorted(efforts))

    async def rename(self, session_id: str, name: str) -> None:
        await self._call("thread/name/set", threadId=session_id, name=name.removeprefix("✔ "))

    def workspace(self, root: str, cwd: str) -> t.Workspace:
        from zab.workspace.local import LocalWorkspace

        return LocalWorkspace(root, cwd)

    async def login(
        self,
        account: str | None,
        send: Callable[[str], Awaitable[None]],
        receive: Callable[[float], Awaitable[str | None]],
    ) -> bool:
        if self.login_events is not None or account is not None:
            return False  # One Codex account/home; named accounts are Claude-only.
        rpc = self.rpc
        if rpc is None or not rpc.up:
            raise t.BackendUnavailable("Codex daemon unavailable")
        events: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.login_events = events  # Install before start: completion can race the response.
        login_id = None
        completed = False
        start = asyncio.create_task(rpc.call("account/login/start", {"type": "chatgptDeviceCode"}))
        try:
            result = await asyncio.shield(start)
            login_id = result["loginId"]
            await send(device_code_reply(result["verificationUrl"], result["userCode"]))
            while (event := await events.get()) is not None:
                if event.get("loginId") == login_id:
                    completed = True
                    return event["success"] is True
            return False
        finally:
            try:
                # Cancellation may arrive before start returns its ID. Finish that RPC
                # (transport-bounded) so its newly allocated flow can still be cancelled.
                if login_id is None:
                    with contextlib.suppress(Exception):
                        login_id = (await start)["loginId"]
                if login_id and not completed:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(
                            rpc.call("account/login/cancel", {"loginId": login_id}), 10
                        )
            finally:
                self.login_events = None

    async def signed_in(self) -> bool | None:
        """Whether the daemon has an account (#687): the doctor's `codex:login`, a local
        `account/read` that refreshes no token; None when the daemon can't answer. A daemon
        still connecting (a VM just woken) is waited for, as long as the caller allows."""
        await self.ready.wait()
        try:
            account = await self._call("account/read", refreshToken=False)
        except (t.BackendUnavailable, RpcError):
            return None
        return account.get("account") is not None

    async def doctor(self) -> list[t.Check]:
        results = []
        try:
            account = await self._call("account/read", refreshToken=False)
            results.extend(
                [
                    t.Check(name="codex:connection", ok=True, detail=self.home),
                    t.Check(
                        name="codex:login",
                        ok=account.get("account") is not None,
                        detail="signed in"
                        if account.get("account") is not None
                        else "not signed in: send !login to this bot in a direct message",
                    ),
                ]
            )
        except (t.BackendUnavailable, RpcError):
            results.append(t.Check(name="codex:connection", ok=False, detail="daemon unavailable"))
        env = dict(os.environ, CODEX_HOME=self.home)
        for key in ("OPENAI_API_KEY", "CODEX_ACCESS_TOKEN"):
            env.pop(key, None)
        for name, argv in (
            ("version", [self.config.binary or "codex", "--version"]),
            ("daemons", ["pgrep", "-u", str(os.getuid()), "-fc", r"(^|/)codex app-server( |$)"]),
        ):
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv,
                    env=env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                output, _ = await asyncio.wait_for(proc.communicate(), 5)
                value = output.decode().strip()
                if name == "version":
                    results.append(
                        t.Check(
                            name="codex:version",
                            ok=proc.returncode == 0,
                            warning=value != f"codex-cli {PIN}",
                            detail=f"{value}; pinned {PIN}",
                        )
                    )
                else:
                    count = int(value)
                    results.append(
                        t.Check(
                            name="codex:daemons",
                            ok=True,
                            warning=count > 1,
                            detail=f"{count} app-server processes; verify separate homes",
                        )
                    )
            except (OSError, ValueError, TimeoutError):
                results.append(
                    t.Check(
                        name=f"codex:{name}",
                        ok=name == "daemons",
                        warning=name == "daemons",
                        detail="check unavailable",
                    )
                )
            finally:
                if proc and proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        return results


#: The record of what the bridge's own load applied to a thread (§5.5): the identity, the run of
#: the app-server it was loaded in (#830), and the load's mark (`load_mark`, #1794).
MARK = "applied_mark"
APPLIED = ("applied_git_identity", "applied_instance", MARK)
GIT_KEYS = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
BOT_KEY = "ZAB_BOT"  # the session's bot, for `zab history` (issue #248)
SESSION_KEY = "ZAB_SESSION"  # the session's id, for `zab job` (issue #655; SPEC §5.6)


def identity_marker(spec: t.SessionSpec) -> dict[str, str] | str:
    who = spec.git_identity
    return {"name": who.name, "email": who.email} if who else "off"


def load_mark(spec: t.SessionSpec) -> str:
    """The name of a load for this session (#1794, §8.4): that of an MCP server, always disabled,
    which `identity_config` gives a thread together with the session's environment, so a thread
    loaded with one has the other. Codex tells it when asked (`CodexBackend._loaded_with`)."""
    of = json.dumps([identity_marker(spec), spec.bot, spec.session], sort_keys=True)
    return f"zab-load-{hashlib.sha256(of.encode()).hexdigest()[:16]}"


def remember_identity(spec: t.SessionSpec, instance: str | None, mark: str) -> t.SessionSpec:
    """Record only after start/resume succeeded; core persists returned settings. With the run
    of the app-server that loaded the thread (`app_server_instance`, #830), the only one whose
    load the record vouches for, and the mark that load has."""
    record = {
        "applied_git_identity": identity_marker(spec),
        "applied_instance": instance,
        MARK: mark,
    }
    return replace(spec, settings=replace(spec.settings, extra=spec.settings.extra | record))


def without_record(settings: t.SessionSettings) -> t.SessionSettings:
    return replace(settings, extra={k: v for k, v in settings.extra.items() if k not in APPLIED})


def identity_config(spec: t.SessionSpec, policy: dict | None = None) -> dict:
    # config/read reports unset policy fields as explicit null, not as missing keys.
    policy = policy or {}
    who = spec.git_identity
    values = dict(policy.get("set") or {})
    if who:
        values.update(zip(GIT_KEYS, (who.name, who.email, who.name, who.email), strict=True))
    if spec.bot:
        values[BOT_KEY] = spec.bot
    if spec.session:
        values[SESSION_KEY] = spec.session
    # Explicit overrides apply after exclusions; off also strips inherited identity, no bot
    # strips an inherited ZAB_BOT, and no session an inherited ZAB_SESSION (#655). A thread
    # that is already loaded keeps the environment it was loaded with (DECISIONS, 2026-10-11).
    # Unlike an unknown git identity, that is not refused for ZAB_BOT: it only picks a default
    # (any agent may pass `zab history --bot`), and without it `zab history` takes the only bot
    # or asks for --bot, naming each bot's backend. Nor for ZAB_SESSION: the bridge checks a
    # job's session itself, and a job with a stale one is unattached (SPEC §7.14).
    return {
        f"mcp_servers.{load_mark(spec)}": {"command": "true", "enabled": False},
        "shell_environment_policy.set": values,
        "shell_environment_policy.exclude": list(
            dict.fromkeys([*(policy.get("exclude") or []), *GIT_KEYS, BOT_KEY, SESSION_KEY])
        ),
    }

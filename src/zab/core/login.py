"""Ephemeral owner DM login flow (SPEC §4.6; D24)."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any

from zab.core import admission
from zab.core import types as t
from zab.core.addressing import without_typed_address
from zab.core.command_text import as_command
from zab.core.reason import asked_by

if TYPE_CHECKING:
    from zab.core.bridge import BotBridge

TIMEOUT = 600
# A !login that arrives while the backend is still connecting (Codex's daemon right after a
# deploy) waits this long for it, retrying every READY_POLL seconds, instead of failing.
READY_WAIT = 60
READY_POLL = 2
NAMES = {"codex": "Codex", "claude": "Claude"}
#: A `!login` while the admission gate is closed (SPEC §7.4.1, #1196): it waits for the gate.
GATED = (
    "⏳ Waiting: zab is being updated on this VM. Your sign-in begins once it's back, in a minute "
    "or so."
)
#: ... and the bridge stopped for the update before the sign-in began
RESTARTED = "zab restarted for its update before your sign-in began: send !login again."
#: An owner's command while the gate holds the sign-in back: no code to paste yet
WAITING = "Your sign-in waits for zab's update on this VM: send !login cancel to stop it."


class Login:
    def __init__(self, bridge: BotBridge) -> None:
        self.bridge = bridge
        self.owner: int | None = None
        self.task: asyncio.Task | None = None
        #: the owner's replies, each with its message ID (`receive`)
        self.inbox: asyncio.Queue[tuple[int, str]] = asyncio.Queue()
        #: the ID of the bot's last DM of the sign-in, its prompt: a code is a reply newer than
        #: it (#1223, Codex on #1214); Zulip's message IDs only grow. A DM of the backend's whose
        #: answer has no ID fails the sign-in, never lets every reply count (Codex on #1254)
        self.floor = 0
        self.seen: set[int] = set()
        self.began = False  # the sign-in passed the admission gate (`admitted`)
        self.stopping = False  # the bridge stops (`close(stopping=True)`)

    async def send(self, uid: int, text: str) -> int | None:
        """The DM, and its message ID where Zulip gives one."""
        sent = await self.bridge.poster.call(
            lambda: self.bridge.client.request(
                "POST", "messages", type="private", to=[uid], content=text
            )
        )
        mid = sent.get("id") if isinstance(sent, dict) else None
        return mid if type(mid) is int else None

    async def handle(self, message: dict[str, Any]) -> bool:
        uid = message["sender_id"]
        # Fail closed for group DMs; never relay a login code from a group.
        if message["type"] != "private" or {
            r["id"] for r in message.get("display_recipient", [])
        } != {uid, self.bridge.router.user_id}:
            return False
        text = message["content"]
        router = self.bridge.router
        # `@claude !login` (#713), then `!Login`, "`!login`", `@**Bot** !login` (#709). A pasted
        # code is no command, and comes as `without_typed_address` gives it: `@claude CODE`, `CODE`
        command = as_command(without_typed_address(text, router.kind), router.mention)
        parts = command.split()
        # `cancel` in any case and spacing too: `!login  Cancel` (review of #725)
        cancel = [p.casefold() for p in parts] == ["!login", "cancel"]
        if uid == self.owner:
            if message["id"] not in self.seen:
                self.seen.add(message["id"])
                if cancel:
                    if self.task and not self.task.cancelling():
                        self.task.cancel()
                elif command.startswith("!"):
                    if not self.bridge.sentinel_answers(message):  # `!vm`, `!restart` (#204)
                        await self.send(
                            uid,
                            "A login is in progress: paste the code here, or send !login cancel."
                            if self.began
                            else WAITING,  # behind the gate (review of #1214, N4)
                        )
                else:  # `@claude CODE` passes on `CODE`
                    self.inbox.put_nowait((message["id"], command))
            return True
        if not parts or parts[0] != "!login":
            return False
        if self.task:
            await self.send(uid, "❌ A login is already in progress.")
        elif len(parts) > 2 or cancel:
            await self.send(uid, "❌ No login started. Use !login [account].")
        else:
            self.owner = uid
            self.seen = {message["id"]}
            self.task = asyncio.create_task(self.run(uid, parts[1] if len(parts) == 2 else None))
            # Enter the try/finally before a subsequent DM/shutdown can cancel it.
            await asyncio.sleep(0)
        return True

    async def receive(self, timeout_s: float) -> str | None:
        """The owner's next reply sent after the bot's prompt (`floor`), within `timeout_s`: one
        sent before it, an "ok" to the gate's note handled late while the listener lagged, say,
        can't be its code (#1223, Codex on #1214)."""
        deadline = asyncio.get_running_loop().time() + timeout_s
        while True:
            left = deadline - asyncio.get_running_loop().time()
            try:
                mid, text = await asyncio.wait_for(self.inbox.get(), max(left, 0))
            except TimeoutError:
                return None
            if mid > self.floor:
                return text

    def agent(self) -> str:
        backend = self.bridge.bot.backend
        return NAMES.get(self.bridge.config.backends[backend].kind, backend)

    async def attempt(self, uid: int, account: str | None) -> bool | None:
        """One backend login; None when the backend is not connected yet, which its methods
        signal with BackendUnavailable (types.BackendStatus) before anything was sent."""
        sent = False

        async def send(text: str) -> None:
            nonlocal sent
            sent = True
            mid = await self.send(uid, text)
            if mid is None:  # no floor to tell a code by: the attempt fails (Codex on #1254)
                raise RuntimeError("the sign-in's message has no ID")
            self.floor = max(self.floor, mid)

        try:
            # bool: None is reserved for "not connected"; a backend that returned None after
            # relaying a code must not be retried (review of #288).
            return bool(await self.bridge.backend.login(account, send, self.receive))
        except t.BackendUnavailable:
            if sent:
                raise  # it went down during the sign-in: a failure like any other
            return None

    async def login(self, uid: int, account: str | None) -> bool | None:
        """The backend's login, after waiting up to READY_WAIT for it to connect; None if it
        never did."""
        deadline = asyncio.get_running_loop().time() + READY_WAIT
        waited = False
        while (ok := await self.attempt(uid, account)) is None:
            if asyncio.get_running_loop().time() >= deadline:
                return None
            if not waited:
                waited = True
                await self.send(
                    uid,
                    f"⏳ {self.agent()} isn't connected yet; it's probably still starting. "
                    "The sign-in begins as soon as it is, within a minute.",
                )
            await asyncio.sleep(READY_POLL)
            # Anything sent before the sign-in began can't be its code.
            while not self.inbox.empty():
                self.inbox.get_nowait()
        return ok

    async def admitted(self, uid: int, account: str | None) -> bool | None:
        """`login`, under the admission gate's mark for a sign-in (SPEC §7.4.1, #1196), which
        `zab gate close` reads, so that a rollout of idle VMs skips this one. While the gate is
        closed: one note, then a look every `admission.POLL_S`, and the sign-in begins once it
        opens (or goes stale)."""
        gate = admission.Gate(self.bridge.store.state_dir)
        told = False
        while True:
            async with gate.signing_in() as open_:
                if open_:
                    self.began = True
                    # what the owner sent while the gate held it back can't be its code, such as
                    # an "ok" to the note (Codex and the review of #1214, B1), as `login`'s own
                    # wait for the backend drops it
                    while not self.inbox.empty():
                        self.inbox.get_nowait()
                    return await self.login(uid, account)
            if not told:
                told = True
                await self.send(uid, GATED)
            await asyncio.sleep(admission.POLL_S)

    async def run(self, uid: int, account: str | None) -> None:
        ok: bool | None = False
        restarted = False
        try:
            async with asyncio.timeout(TIMEOUT):
                ok = await self.admitted(uid, account)
        except asyncio.CancelledError:
            # the bridge stopped while the gate held the sign-in back: a rollout's stop
            restarted, ok = self.stopping and not self.began, False
        except Exception:
            # Backend failures may contain the pasted authorization code. Never log them.
            ok = False
        if restarted:
            reply = RESTARTED
        elif ok is None:
            reply = (
                f"⏳ {self.agent()} still isn't connected, so the sign-in didn't start. "
                "Send !login again in a minute."
            )
        else:
            reply = "✅ connected" if ok else "❌ Login failed or cancelled."
        try:
            with contextlib.suppress(Exception):
                await self.send(uid, reply)
        finally:
            try:
                with contextlib.suppress(Exception), asked_by("!login"):
                    await self.bridge.backend.doctor()
            finally:
                self.bridge.forget_sign_in()  # its routing asks again (#713)
                self.owner = self.task = None
                self.inbox = asyncio.Queue()
                self.floor = 0
                self.seen.clear()
                self.began = self.stopping = False

    async def close(self, *, stopping: bool = False) -> None:
        """End the sign-in under way. `stopping`: the bridge stops (`BotBridge.close`), and a
        sign-in the gate still holds back is told to send `!login` again; not when its owner
        left the allowlist (Codex on #1214)."""
        if self.task:
            self.stopping = stopping
            if not self.task.cancelling():
                self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                from zab.core.watchdog import waiting

                await waiting(self.task)

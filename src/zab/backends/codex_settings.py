"""Model discovery and settings validation (SPEC §7.9, §8.4): Codex's catalog, read again
once it is `CATALOG_TTL_S` old, or names no model asked for, and forgotten with the connection."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from zab.core import types as t

if TYPE_CHECKING:
    from zab.backends.codex import CodexBackend


#: How long a read of `model/list` is used before it is read again (#1061): Codex refreshes its
#: own catalog from OpenAI's models endpoint every 5 minutes (0.157.1, `models-manager`), so a
#: model released after the bridge connected is listed within about that long.
CATALOG_TTL_S = 300.0
#: After a failed read, the last good list is used this long before an expired copy is read
#: again (the review of #1210): a daemon that fails or stalls costs a command its 2 s timeout at
#: most once a minute, and a refusal (`load_for`) still reads once.
RETRY_S = 60.0


class ModelCatalog:
    def __init__(self) -> None:
        self.connection: object = None
        self.models: list[dict[str, Any]] | None = None
        self.read_at: float | None = None  # `time.monotonic()` at the last good read
        self.tried_at: float | None = None  # ... at the last read begun, whatever came of it
        self.lock = asyncio.Lock()

    async def load(
        self, backend: CodexBackend, *, fresh: bool = False
    ) -> list[dict[str, Any]] | None:
        """The catalog: the last good read while it is younger than `CATALOG_TTL_S`, or a read
        failed less than `RETRY_S` ago, and `fresh` is false; else `model/list` read again. A
        failed read keeps the last good list of this connection; with none, None, and settings
        are accepted unvalidated (fail open), and each use reads again."""
        try:
            async with asyncio.timeout(2), self.lock:
                rpc = backend.rpc
                if rpc is not self.connection:
                    self.connection, self.models = rpc, None
                    self.read_at = self.tried_at = None
                now = time.monotonic()
                young = self.read_at is not None and now - self.read_at < CATALOG_TTL_S
                held = self.tried_at is not None and now - self.tried_at < RETRY_S
                if self.models is not None and not fresh and (young or held):
                    return self.models
                self.tried_at = now
                models, seen = [], set()
                cursor = None
                while True:
                    response = await backend._call("model/list", includeHidden=True, cursor=cursor)
                    page = response["data"]
                    if not isinstance(page, list):
                        raise ValueError("invalid catalog")
                    for model in page:
                        # Fail open on a malformed catalog, never on a half-loaded one.
                        if not all(
                            isinstance(model[k], str)
                            for k in ("id", "model", "defaultReasoningEffort")
                        ):
                            raise ValueError("invalid model")
                        for effort in model["supportedReasoningEfforts"]:
                            if not isinstance(effort["reasoningEffort"], str):
                                raise ValueError("invalid effort")
                    models.extend(page)
                    cursor = response.get("nextCursor")
                    if cursor is None:
                        break
                    if cursor in seen:
                        raise ValueError("repeated catalog cursor")
                    seen.add(cursor)
                if not models or backend.rpc is not rpc:
                    raise ValueError("catalog unavailable")
                self.models, self.read_at = models, time.monotonic()
                return models
        except Exception as exc:
            if self.models is not None and backend.rpc is self.connection:
                logging.getLogger(__name__).warning(
                    "model/list unavailable; keeping the last list (%s)", type(exc).__name__
                )
                return self.models
            logging.getLogger(__name__).warning(
                "model/list unavailable; accepting settings without validation (%s)",
                type(exc).__name__,
            )
            return None

    async def load_for(
        self, backend: CodexBackend, model: str | None
    ) -> list[dict[str, Any]] | None:
        """`load`, read again at once when it doesn't list `model` and this call hasn't tried a
        read yet, whatever came of one: a model released since the last read is accepted, a
        refusal lists the models of now (#1061), and a command makes one attempt at most, so a
        failing daemon costs it one timeout (Codex on #1210)."""
        before = self.tried_at
        models = await self.load(backend)
        if models is not None and model is not None and self.find(model) is None:
            if self.tried_at == before:  # no read tried by this call already
                models = await self.load(backend, fresh=True)
        return models

    def find(self, name: str | None) -> dict[str, Any] | None:
        return next(
            (
                m
                for m in self.models or []
                if (name in (m["id"], m["model"]) if name is not None else m.get("isDefault"))
            ),
            None,
        )

    def validate(
        self, settings: t.SessionSettings, previous: t.SessionSettings, default: t.SessionSettings
    ) -> t.SessionSettings:
        selected = self.find(settings.model or default.model)
        if selected is None:
            if settings.model is not None:
                raise t.InvalidSetting(
                    "model", settings.model, sorted({m["model"] for m in self.models or []})
                )
            return settings  # No known default: do not guess which effort list applies.
        valid = [e["reasoningEffort"] for e in selected["supportedReasoningEfforts"]]
        if settings.effort is not None and settings.effort not in valid:
            if settings.model != previous.model and settings.effort == previous.effort:
                return replace(settings, effort=None)
            raise t.InvalidSetting("effort", settings.effort, valid)
        return settings

    def effective(
        self, settings: t.SessionSettings, default: t.SessionSettings
    ) -> t.SessionSettings:
        selected = self.find(settings.model or default.model)
        model = selected["model"] if selected else settings.model or default.model
        effort = settings.effort
        if effort is None:
            effort = default.effort if model == default.model else None
            if effort is None and selected:
                effort = selected["defaultReasoningEffort"]
        return replace(settings, model=model, effort=effort)

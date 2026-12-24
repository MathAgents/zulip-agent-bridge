"""Codex's model catalog expires (#1061, SPEC §7.9, §8.4): the backend reads `model/list` again
once its copy is `CATALOG_TTL_S` old, and before it refuses a model its copy doesn't list, so a
model released after the bridge connected is taken. A failed read keeps the last good list.
Against the scripted app-server (SPEC §15.2), whose catalog a test changes."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

import pytest

from zab.backends import codex_settings
from zab.backends.codex import CodexBackend
from zab.config import BackendConfig
from zab.core import types as t
from zab.testing.fake_codex import FakeAppServer

pytestmark = pytest.mark.contract


@contextlib.asynccontextmanager
async def connected(tmp_path) -> AsyncIterator[tuple[FakeAppServer, CodexBackend, str]]:
    """The fake, a backend connected to it, and a session whose catalog was read once."""
    fake = FakeAppServer(str(tmp_path))
    path = str(tmp_path / "s.sock")
    async with fake.serve(path):
        backend = CodexBackend(
            "c", BackendConfig(kind="codex", codex_home=str(tmp_path), socket=path)
        )
        await backend.start()
        try:
            await asyncio.wait_for(backend.ready.wait(), 5)
            spec = t.SessionSpec(
                cwd=str(tmp_path), name="n", settings=t.SessionSettings(approval="never")
            )
            sid = (await backend.create_session(spec)).native_id
            await backend.update_settings(sid, t.SessionSettings(model="gpt-other"))
            assert len(fake.requests("model/list")) == 1
            yield fake, backend, sid
        finally:
            await backend.close()


def age(backend: CodexBackend, seconds: float) -> None:
    """The catalog's copy, as read `seconds` ago, and its last attempt with it."""
    assert backend.catalog.read_at is not None and backend.catalog.tried_at is not None
    backend.catalog.read_at -= seconds
    backend.catalog.tried_at -= seconds


def tried(backend: CodexBackend, seconds: float) -> None:
    """The catalog's last attempt, made `seconds` ago."""
    assert backend.catalog.tried_at is not None
    backend.catalog.tried_at -= seconds


async def test_a_copy_younger_than_its_bound_is_used_and_an_older_one_read_again(tmp_path):
    async with connected(tmp_path) as (fake, backend, sid):
        await backend.update_settings(sid, t.SessionSettings(model="gpt-fake"))
        assert len(fake.requests("model/list")) == 1  # listed: the copy serves
        fake.models.append("gpt-new")
        age(backend, codex_settings.CATALOG_TTL_S + 1)
        # an effort change reads nothing new of a model, but the copy has expired
        await backend.update_settings(sid, t.SessionSettings(model="gpt-fake", effort="high"))
        assert len(fake.requests("model/list")) == 2
        assert backend.catalog.find("gpt-new") is not None
        accepted = await backend.update_settings(sid, t.SessionSettings(model="gpt-new"))
        assert accepted.model == "gpt-new"
        assert len(fake.requests("model/list")) == 2


async def test_a_model_the_copy_lacks_is_looked_up_before_it_is_refused(tmp_path):
    async with connected(tmp_path) as (fake, backend, sid):
        fake.models.append("gpt-new")  # released after the read, well within its bound
        accepted = await backend.update_settings(sid, t.SessionSettings(model="gpt-new"))
        assert accepted.model == "gpt-new"
        assert len(fake.requests("model/list")) == 2
        # a model that isn't there at all is refused, with the list of now, after one read
        with pytest.raises(t.InvalidSetting) as refused:
            await backend.update_settings(sid, t.SessionSettings(model="banana"))
        assert refused.value.valid == ["gpt-fake", "gpt-new", "gpt-other"]
        assert len(fake.requests("model/list")) == 3
        # `!new --model` takes one released since, as `!model` does
        fake.models.append("gpt-newer")
        spec = t.SessionSpec(
            cwd=str(tmp_path),
            name="m",
            settings=t.SessionSettings(approval="never", model="gpt-newer"),
        )
        await backend.create_session(spec)
        assert fake.requests("thread/start")[-1]["model"] == "gpt-newer"


async def test_a_failed_read_keeps_the_last_good_list(tmp_path, caplog):
    async with connected(tmp_path) as (fake, backend, sid):
        fake.refuse_model_list = True
        age(backend, codex_settings.CATALOG_TTL_S + 1)
        # the expired copy can't be read again: its list still validates, both ways, and the
        # refusal tried one read, not a second at once (Codex on #1210)
        with pytest.raises(t.InvalidSetting) as refused:
            await backend.update_settings(sid, t.SessionSettings(model="banana"))
        assert refused.value.valid == ["gpt-fake", "gpt-other"]
        assert len(fake.requests("model/list")) == 2
        accepted = await backend.update_settings(sid, t.SessionSettings(model="gpt-fake"))
        assert accepted.model == "gpt-fake"
        assert len(fake.requests("model/list")) == 2  # within `RETRY_S` of the failed read
        # a refusal still reads once, then the next minute's use reads again
        with pytest.raises(t.InvalidSetting):
            await backend.update_settings(sid, t.SessionSettings(model="banana"))
        assert len(fake.requests("model/list")) == 3
        tried(backend, codex_settings.RETRY_S + 1)
        await backend.update_settings(sid, t.SessionSettings(model="gpt-fake", effort="high"))
        assert len(fake.requests("model/list")) == 4
        assert "keeping the last list" in caplog.text
        assert "without validation" not in caplog.text
        assert "models unavailable" not in caplog.text  # the error's type only
        # once Codex answers again, the next read takes the list of then
        fake.refuse_model_list = False
        fake.models.append("gpt-new")
        accepted = await backend.update_settings(sid, t.SessionSettings(model="gpt-new"))
        assert accepted.model == "gpt-new"


async def test_without_a_good_list_settings_are_accepted_unvalidated(tmp_path):
    fake = FakeAppServer(str(tmp_path))
    fake.refuse_model_list = True
    path = str(tmp_path / "s.sock")
    async with fake.serve(path):
        backend = CodexBackend(
            "c", BackendConfig(kind="codex", codex_home=str(tmp_path), socket=path)
        )
        await backend.start()
        try:
            await asyncio.wait_for(backend.ready.wait(), 5)
            sid = (
                await backend.create_session(
                    t.SessionSpec(
                        cwd=str(tmp_path), name="n", settings=t.SessionSettings(approval="never")
                    )
                )
            ).native_id
            accepted = await backend.update_settings(sid, t.SessionSettings(model="banana"))
            assert accepted.model == "banana"  # fail open, as before #1061
        finally:
            await backend.close()

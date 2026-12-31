"""For every test of the files host's server."""

import os

import pytest


@pytest.fixture(autouse=True)
def _no_system_wide_sync(monkeypatch):
    """`Store.record_revoked` ends with `os.sync()`, which waits for every other process's writes
    on the machine too: nothing here reads what it does (#1606, the review of #1643, N6). The
    test of its order puts a fake of its own in its place."""
    monkeypatch.setattr(os, "sync", lambda: None)


@pytest.fixture(autouse=True)
def _ample_disk(ample_disk):
    """Whatever the temporary folder's disk has free (`tests/conftest.py`)."""

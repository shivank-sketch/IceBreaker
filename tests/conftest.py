"""Test-suite-wide fixtures."""

from __future__ import annotations

import pytest

from icebreaker import cache as cache_module


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    """Give every test its own cache file so connectors that go through the
    default cache singleton (GitHub, web_search) don't pollute each other or
    leak entries into the developer's real .cache/icebreaker.db."""
    monkeypatch.setattr(cache_module, "_singleton", None)
    monkeypatch.setenv("CACHE_DB_PATH", str(tmp_path / "cache.db"))
    yield
    monkeypatch.setattr(cache_module, "_singleton", None)

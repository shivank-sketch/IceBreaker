"""Tests for the SQLite cache."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from icebreaker.cache import Cache, default_db_path


@pytest.fixture
def cache(tmp_path: Path) -> Cache:
    return Cache(tmp_path / "test.db")


def test_get_returns_none_for_missing_key(cache: Cache) -> None:
    assert cache.get("nope") is None


def test_set_then_get_roundtrips_dict(cache: Cache) -> None:
    cache.set("k", {"a": 1, "b": [2, 3]}, ttl_seconds=60)
    assert cache.get("k") == {"a": 1, "b": [2, 3]}


def test_set_then_get_roundtrips_list(cache: Cache) -> None:
    cache.set("k", [1, "two", {"three": 3}], ttl_seconds=60)
    assert cache.get("k") == [1, "two", {"three": 3}]


def test_overwrite_replaces_value(cache: Cache) -> None:
    cache.set("k", "first", ttl_seconds=60)
    cache.set("k", "second", ttl_seconds=60)
    assert cache.get("k") == "second"


def test_expired_entry_returns_none(cache: Cache) -> None:
    # ttl=1s; sleep 1.1s to cross the boundary deterministically.
    cache.set("k", "v", ttl_seconds=1)
    time.sleep(1.1)
    assert cache.get("k") is None


def test_zero_or_negative_ttl_does_not_store(cache: Cache) -> None:
    cache.set("k", "v", ttl_seconds=0)
    assert cache.get("k") is None
    cache.set("k", "v", ttl_seconds=-5)
    assert cache.get("k") is None


def test_uncacheable_value_is_silently_skipped(cache: Cache) -> None:
    # Sets are not JSON-serializable. We don't want this to raise: the cache
    # is best-effort, and a raise here would break the connector.
    cache.set("k", {1, 2, 3}, ttl_seconds=60)
    assert cache.get("k") is None


def test_delete_removes_key(cache: Cache) -> None:
    cache.set("k", "v", ttl_seconds=60)
    cache.delete("k")
    assert cache.get("k") is None


def test_purge_expired_returns_count(cache: Cache) -> None:
    cache.set("alive", "v", ttl_seconds=60)
    cache.set("dead1", "v", ttl_seconds=1)
    cache.set("dead2", "v", ttl_seconds=1)
    time.sleep(1.1)
    n = cache.purge_expired()
    assert n == 2
    assert cache.get("alive") == "v"


def test_creates_parent_directory(tmp_path: Path) -> None:
    nested = tmp_path / "deep" / "nested" / "path" / "cache.db"
    Cache(nested)
    assert nested.parent.exists()


def test_default_db_path_honors_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CACHE_DB_PATH", "/tmp/whatever.db")
    assert default_db_path() == "/tmp/whatever.db"


def test_default_db_path_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CACHE_DB_PATH", raising=False)
    assert default_db_path() == ".cache/icebreaker.db"

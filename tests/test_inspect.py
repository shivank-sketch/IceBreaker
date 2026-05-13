"""Tests for the per-source data inspection mode.

Goal: prove the pipeline can render per-source facts and dump a structured
JSON of what each source contributed, without calling the summarizer LLM.

Uses fixture connectors so the test never touches the network.
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from rich.console import Console

from icebreaker.inspect_renderer import (
    build_inspect_payload,
    default_inspect_path,
    render_inspect,
    write_inspect_json,
)
from icebreaker.models import Fact, IdentitySet, SourceData
from icebreaker.orchestrator import Orchestrator


# ---------- Fixture connectors -----------------------------------------


class _FakeGitHub:
    name = "github"

    def supports(self, identity: IdentitySet) -> bool:
        return bool(identity.github_username)

    async def fetch(self, identity: IdentitySet) -> SourceData:
        return SourceData(
            source=self.name,
            facts=[
                Fact(
                    kind="Bio",
                    content="Engineer working on dev tools.",
                    source=self.name,
                    raw_url=f"https://github.com/{identity.github_username}",
                    confidence=1.0,
                ),
                Fact(
                    kind="Activity",
                    content="Pushed to acme/widget: refactor cache layer",
                    source=self.name,
                    raw_url="https://github.com/acme/widget",
                    date=datetime(2026, 5, 1, tzinfo=timezone.utc),
                    confidence=0.9,
                ),
            ],
        )


class _FakeHackerNews:
    name = "hackernews"

    def supports(self, identity: IdentitySet) -> bool:
        return bool(identity.full_name)

    async def fetch(self, identity: IdentitySet) -> SourceData:
        return SourceData(
            source=self.name,
            facts=[
                Fact(
                    kind="Mention",
                    content="HN (42 pts): Show HN: open-source cache thing",
                    source=self.name,
                    raw_url="https://news.ycombinator.com/item?id=12345",
                    confidence=0.71,
                )
            ],
        )


class _FakeEmpty:
    """Connector that supports identity but returns no facts (should be filtered)."""

    name = "empty_source"

    def supports(self, identity: IdentitySet) -> bool:
        return True

    async def fetch(self, identity: IdentitySet) -> SourceData:
        return SourceData(source=self.name, facts=[])


class _FakeUnsupported:
    """Connector that doesn't support the identity (should not be called)."""

    name = "wikipedia"

    def supports(self, identity: IdentitySet) -> bool:
        return False

    async def fetch(self, identity: IdentitySet) -> SourceData:
        raise AssertionError("must not be called for unsupported identities")


# ---------- Fixtures -----------------------------------------


@pytest.fixture
def identity() -> IdentitySet:
    return IdentitySet(
        full_name="Jane Doe",
        company="Acme",
        github_username="janedoe",
        linkedin_url="https://linkedin.com/in/janedoe",
        twitter_handle="janedoe",
        bio_snippet="Jane Doe is a staff engineer at Acme working on caches.",
        confidence="medium",
    )


# ---------- Orchestrator + inspect end-to-end -----------------------------------------


async def test_orchestrator_collects_per_source_data(identity: IdentitySet) -> None:
    """End-to-end: orchestrator returns one SourceData per hit, filters empties."""
    orch = Orchestrator(
        connectors=[_FakeGitHub(), _FakeHackerNews(), _FakeEmpty(), _FakeUnsupported()],
        timeout_seconds=2.0,
    )
    results = await orch.run(identity)

    # Empties are filtered out by orchestrator (r.facts truthy check).
    # Unsupported never runs.
    sources = sorted(r.source for r in results)
    assert sources == ["github", "hackernews"]
    gh = next(r for r in results if r.source == "github")
    assert len(gh.facts) == 2
    assert {f.kind for f in gh.facts} == {"Bio", "Activity"}


def test_inspect_payload_shape(identity: IdentitySet) -> None:
    """The JSON dump captures identity + every fact's metadata."""
    source_data = [
        SourceData(
            source="github",
            facts=[
                Fact(
                    kind="Bio",
                    content="Engineer.",
                    source="github",
                    raw_url="https://github.com/janedoe",
                    confidence=1.0,
                )
            ],
        ),
    ]
    missed = ["wikipedia", "googlenews"]

    payload = build_inspect_payload(identity, source_data, missed)

    assert payload["identity"]["full_name"] == "Jane Doe"
    assert payload["identity"]["bio_snippet"].startswith("Jane Doe")
    assert payload["sources_hit"] == ["github"]
    assert payload["sources_missed"] == ["wikipedia", "googlenews"]
    assert len(payload["sources"]) == 1

    src = payload["sources"][0]
    assert src["source"] == "github"
    assert src["fact_count"] == 1
    fact = src["facts"][0]
    assert fact["kind"] == "Bio"
    assert fact["raw_url"] == "https://github.com/janedoe"
    assert fact["confidence"] == 1.0
    assert fact["date"] is None

    # Must be JSON-serializable.
    serialized = json.dumps(payload)
    assert "Jane Doe" in serialized


def test_inspect_payload_with_dated_fact(identity: IdentitySet) -> None:
    """Dates serialize to ISO strings."""
    source_data = [
        SourceData(
            source="github",
            facts=[
                Fact(
                    kind="Activity",
                    content="Pushed.",
                    source="github",
                    raw_url="https://github.com/acme/widget",
                    date=datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc),
                    confidence=0.9,
                )
            ],
        )
    ]
    payload = build_inspect_payload(identity, source_data, [])
    assert payload["sources"][0]["facts"][0]["date"].startswith("2026-05-01T12:00:00")


def test_write_inspect_json_roundtrip(identity: IdentitySet, tmp_path: Path) -> None:
    """Write + re-read the JSON dump."""
    source_data = [
        SourceData(
            source="hackernews",
            facts=[
                Fact(
                    kind="Mention",
                    content="HN (5 pts): something",
                    source="hackernews",
                    raw_url="https://news.ycombinator.com/item?id=1",
                    confidence=0.55,
                )
            ],
        )
    ]
    payload = build_inspect_payload(identity, source_data, [])
    out = tmp_path / "inspect.json"
    write_inspect_json(payload, out)

    reloaded = json.loads(out.read_text(encoding="utf-8"))
    assert reloaded["sources"][0]["source"] == "hackernews"
    assert reloaded["identity"]["full_name"] == "Jane Doe"


def test_render_inspect_terminal_output(identity: IdentitySet) -> None:
    """The terminal render must not crash and must mention every source."""
    source_data = [
        SourceData(
            source="github",
            facts=[
                Fact(
                    kind="Bio",
                    content="Engineer.",
                    source="github",
                    raw_url="https://github.com/janedoe",
                    confidence=1.0,
                )
            ],
        ),
        SourceData(
            source="hackernews",
            facts=[
                Fact(
                    kind="Mention",
                    content="HN: cache thing",
                    source="hackernews",
                    raw_url="https://news.ycombinator.com/item?id=1",
                    confidence=0.7,
                )
            ],
        ),
    ]
    buf = io.StringIO()
    console = Console(file=buf, force_terminal=False, width=120)
    render_inspect(identity, source_data, ["wikipedia"], console=console)
    output = buf.getvalue()

    # Identity panel
    assert "Jane Doe" in output
    assert "janedoe" in output
    # Per-source panels
    assert "github" in output
    assert "hackernews" in output
    # Fact content
    assert "Engineer" in output
    assert "cache thing" in output
    # Summary table mentions the miss
    assert "wikipedia" in output


def test_render_inspect_handles_no_sources(identity: IdentitySet) -> None:
    """No-data run still renders a clear message instead of crashing."""
    buf = io.StringIO()
    console = Console(file=buf, force_terminal=False, width=120)
    render_inspect(identity, [], ["github", "hackernews"], console=console)
    output = buf.getvalue()
    assert "No source returned any data" in output


def test_default_inspect_path_in_cache_dir(tmp_path: Path) -> None:
    """The default path goes under the cache dir with a timestamp filename."""
    p = default_inspect_path(cache_dir=tmp_path)
    assert p.parent == tmp_path
    assert p.name.startswith("inspect-")
    assert p.suffix == ".json"

"""Tests for the Dossier stage.

DossierBuilder is the synthesis step between aggregated facts and the
opener-writing Summarizer. We mock llm.complete and check that the parser
correctly turns model JSON into a Dossier dataclass, gracefully handles
malformed output, and skips out when there are no facts.
"""

from __future__ import annotations

import json
from unittest.mock import patch

from icebreaker.dossier import DossierBuilder
from icebreaker.models import Dossier, Fact, IdentitySet


def _fact(kind: str, content: str, source: str = "github", conf: float = 0.8) -> Fact:
    return Fact(
        kind=kind, content=content, source=source, raw_url=f"https://{source}.test", confidence=conf
    )


async def test_no_facts_returns_empty_dossier() -> None:
    out = await DossierBuilder().build([], IdentitySet(full_name="Jane Doe"))
    assert isinstance(out, Dossier)
    assert out.profile == ""
    assert out.key_points == []


async def test_well_formed_response_parses_into_dossier() -> None:
    facts = [
        _fact("Role", "Senior engineer at Acme"),
        _fact("Bio", "Engineer focused on caching systems."),
        _fact("Activity", "Published a blog post on cache invalidation"),
    ]
    fake = json.dumps({
        "profile": "Jane Doe is a senior engineer at Acme focused on caching systems.",
        "key_points": [
            {"text": "Senior engineer at Acme.", "fact_indices": [0]},
            {"text": "Writes about cache invalidation.", "fact_indices": [2]},
        ],
        "uncertainties": [],
        "tone_hints": ["technical", "writes long-form"],
        "source_fact_indices": [0, 1, 2],
    })
    with patch("icebreaker.dossier.llm.complete", return_value=fake):
        out = await DossierBuilder().build(
            facts, IdentitySet(full_name="Jane Doe", company="Acme")
        )
    assert "senior engineer at Acme" in out.profile
    assert len(out.key_points) == 2
    assert out.tone_hints == ["technical", "writes long-form"]
    assert set(out.source_fact_indices) == {0, 1, 2}


async def test_uncertainties_surface_contradictions() -> None:
    """If sources contradict, the dossier should record it."""
    facts = [
        _fact("Role", "Engineer at Acme"),
        _fact("Role", "Engineer at Globex", source="search"),
    ]
    fake = json.dumps({
        "profile": "Jane Doe is an engineer; current employer unclear.",
        "key_points": [{"text": "Engineering background.", "fact_indices": [0, 1]}],
        "uncertainties": [
            {"text": "Sources disagree on current employer (Acme vs Globex).",
             "fact_indices": [0, 1]}
        ],
        "tone_hints": [],
        "source_fact_indices": [0, 1],
    })
    with patch("icebreaker.dossier.llm.complete", return_value=fake):
        out = await DossierBuilder().build(facts, IdentitySet(full_name="Jane Doe"))
    assert len(out.uncertainties) == 1
    assert "Acme vs Globex" in out.uncertainties[0]


async def test_invalid_fact_indices_are_dropped() -> None:
    facts = [_fact("Bio", "Engineer.")]
    fake = json.dumps({
        "profile": "Jane Doe is an engineer.",
        "key_points": [
            {"text": "Engineer.", "fact_indices": [0, 99, "bad"]},  # 99 + bad ignored
        ],
        "uncertainties": [],
        "tone_hints": [],
        "source_fact_indices": [0, 42],
    })
    with patch("icebreaker.dossier.llm.complete", return_value=fake):
        out = await DossierBuilder().build(facts, IdentitySet(full_name="Jane Doe"))
    assert out.source_fact_indices == [0]


async def test_malformed_json_yields_empty_dossier_not_crash() -> None:
    facts = [_fact("Bio", "Engineer.")]
    with patch("icebreaker.dossier.llm.complete", return_value="not json at all"):
        out = await DossierBuilder().build(facts, IdentitySet(full_name="Jane Doe"))
    assert out.profile == ""
    assert out.key_points == []


async def test_code_fenced_json_is_handled() -> None:
    """The prompt says no markdown, but models sometimes add fences anyway."""
    facts = [_fact("Bio", "Engineer.")]
    fake = (
        "```json\n"
        + json.dumps({
            "profile": "Jane Doe is an engineer.",
            "key_points": [{"text": "Engineer.", "fact_indices": [0]}],
            "uncertainties": [],
            "tone_hints": [],
            "source_fact_indices": [0],
        })
        + "\n```"
    )
    with patch("icebreaker.dossier.llm.complete", return_value=fake):
        out = await DossierBuilder().build(facts, IdentitySet(full_name="Jane Doe"))
    assert "Jane Doe is an engineer" in out.profile


async def test_summarizer_consumes_dossier() -> None:
    """End-to-end: Summarizer should incorporate the dossier into its prompt."""
    from icebreaker.summarizer import Summarizer

    captured: dict[str, str] = {}

    async def fake_complete(*, system, user, fast, max_tokens):
        captured["user"] = user
        return json.dumps({
            "hooks": [{"text": "Quick callback to your caching post.", "fact_indices": [0]}],
            "talking_points": [],
            "angles": [],
            "watch_outs": [],
            "questions": [],
        })

    facts = [_fact("Activity", "Wrote a post on cache invalidation")]
    dossier = Dossier(
        profile="Jane Doe is an engineer focused on caching.",
        key_points=["Cache expertise."],
        uncertainties=[],
        tone_hints=["technical"],
        source_fact_indices=[0],
    )
    with patch("icebreaker.summarizer.llm.complete", side_effect=fake_complete):
        out = await Summarizer().summarize(facts, scenario="pitch", dossier=dossier)

    assert "DOSSIER" in captured["user"]
    assert "caching" in captured["user"]
    assert "tone_hints" not in captured["user"]  # we render as plain text, not key=val
    assert "Tone hints: technical" in captured["user"]
    assert len(out) == 1
    assert out[0].category == "hook"

"""Tests for the structured Scenario model + PromptParser extraction.

The parser must:
  - Return a Scenario whose fields match what the model JSON said.
  - Default relationship/tone to "unknown" when not stated.
  - Return None for scenario if the prompt has no scenario signal at all.
  - Tolerate malformed JSON from the model without crashing.

The Summarizer must consume the structured Scenario and surface its fields
into the prompt (so the LLM can pick an opener archetype).
"""

from __future__ import annotations

import json
from unittest.mock import patch

from icebreaker.models import Dossier, Fact, Scenario
from icebreaker.prompt_parser import PromptParser
from icebreaker.summarizer import Summarizer, _format_scenario


def _f(kind, content, source="github", conf=0.8) -> Fact:
    return Fact(
        kind=kind, content=content, source=source, raw_url=f"https://{source}.test", confidence=conf
    )


async def test_parser_retries_with_deep_when_fast_returns_no_name() -> None:
    """Llama-3.1-8B (fast) sometimes drops the name even when one is in
    the prompt — verified live 2026-05-13. Parser must retry with the
    deep model so the rest of the pipeline doesn't cascade-fail with a
    null name."""
    fast_response = json.dumps({"name": None, "company": "Coditation"})
    deep_response = json.dumps({
        "name": "Shivank Prajapati",
        "company": "Coditation",
        "scenario_summary": "pitch AI products",
    })

    with patch(
        "icebreaker.prompt_parser.llm.complete",
        side_effect=[fast_response, deep_response],
    ) as mock_llm:
        p = await PromptParser().parse(
            "Shivank Prajapati at Coditation -- pitching AI products"
        )

    assert p.full_name == "Shivank Prajapati"
    assert p.company == "Coditation"
    # Both calls should have happened: fast first, then deep retry.
    assert mock_llm.await_count == 2
    # The second call must use the deep model (fast=False).
    assert mock_llm.await_args_list[1].kwargs.get("fast") is False


async def test_parser_does_not_retry_when_fast_succeeds() -> None:
    """If the fast model returns a name on the first call, no retry."""
    response = json.dumps({"name": "Patrick McKenzie", "company": "Stripe"})

    with patch(
        "icebreaker.prompt_parser.llm.complete", return_value=response
    ) as mock_llm:
        p = await PromptParser().parse("Patrick McKenzie at Stripe")

    assert p.full_name == "Patrick McKenzie"
    assert mock_llm.await_count == 1


async def test_parser_does_not_retry_when_text_lacks_name_pattern() -> None:
    """For all-lowercase prompts (where there's no CapitalCase name to
    spot), the heuristic decides retry is not worth the token. Fast
    model's null-name answer is accepted as-is."""
    response = json.dumps({"name": None, "company": "Acme"})

    with patch(
        "icebreaker.prompt_parser.llm.complete", return_value=response
    ) as mock_llm:
        p = await PromptParser().parse("someone at acme")

    assert p.full_name is None
    assert mock_llm.await_count == 1


async def test_parser_extracts_event_and_relationship() -> None:
    fake = json.dumps({
        "name": "Patrick McKenzie",
        "company": "Stripe",
        "scenario_summary": "Pitch API observability tooling.",
        "event_context": "Stripe Sessions conference",
        "mutual_context": "met at the conference",
        "pitching": "API observability tooling",
        "relationship": "met-once",
        "tone": "professional",
        "github_username": None,
        "linkedin_url": None,
        "twitter_handle": None,
    })
    with patch("icebreaker.prompt_parser.llm.complete", return_value=fake):
        p = await PromptParser().parse(
            "Met Patrick McKenzie at the Stripe Sessions conference -- we sell API observability."
        )
    assert p.full_name == "Patrick McKenzie"
    assert p.company == "Stripe"
    assert isinstance(p.scenario, Scenario)
    assert p.scenario.event_context == "Stripe Sessions conference"
    assert p.scenario.relationship == "met-once"
    assert p.scenario.tone == "professional"
    assert p.scenario.pitching == "API observability tooling"


async def test_parser_defaults_to_unknown_relationship_when_absent() -> None:
    fake = json.dumps({
        "name": "Jane Doe",
        "company": None,
        "scenario_summary": None,
        "event_context": None,
        "mutual_context": None,
        "pitching": None,
        "relationship": "unknown",
        "tone": "unknown",
        "github_username": None,
        "linkedin_url": None,
        "twitter_handle": None,
    })
    with patch("icebreaker.prompt_parser.llm.complete", return_value=fake):
        p = await PromptParser().parse("Jane Doe")
    # No scenario signal -> scenario is None.
    assert p.scenario is None


async def test_parser_coerces_invalid_enum_to_unknown() -> None:
    """If the model invents an enum value we don't recognize, fall back to unknown."""
    fake = json.dumps({
        "name": "Jane Doe",
        "company": "Acme",
        "scenario_summary": "Pitch X.",
        "event_context": None,
        "mutual_context": None,
        "pitching": "X",
        "relationship": "friendly-acquaintance",  # not in our enum
        "tone": "stoic",  # not in our enum
        "github_username": None,
        "linkedin_url": None,
        "twitter_handle": None,
    })
    with patch("icebreaker.prompt_parser.llm.complete", return_value=fake):
        p = await PromptParser().parse("Jane Doe at Acme -- pitching X")
    assert p.scenario is not None
    assert p.scenario.relationship == "unknown"
    assert p.scenario.tone == "unknown"


async def test_parser_handles_malformed_json() -> None:
    with patch("icebreaker.prompt_parser.llm.complete", return_value="not json"):
        p = await PromptParser().parse("Patrick McKenzie at Stripe")
    assert p.full_name is None
    assert p.scenario is None


def test_format_scenario_with_structured_fields() -> None:
    s = Scenario(
        raw="Pitch observability",
        event_context="Stripe Sessions",
        mutual_context="met at the conference",
        pitching="observability tooling",
        relationship="met-once",
        tone="professional",
    )
    out = _format_scenario(s)
    assert "relationship: met-once" in out
    assert "tone: professional" in out
    assert "event_context: Stripe Sessions" in out
    assert "pitching: observability tooling" in out


def test_format_scenario_drops_unknown_fields() -> None:
    s = Scenario(raw="x", relationship="unknown", tone="unknown")
    out = _format_scenario(s)
    assert "relationship" not in out
    assert "tone" not in out


def test_format_scenario_backwards_compat_string() -> None:
    """A bare string still works (for older callers)."""
    out = _format_scenario("just pitch them")
    assert "SCENARIO" in out
    assert "just pitch them" in out


def test_format_scenario_none_returns_empty() -> None:
    assert _format_scenario(None) == ""


async def test_summarizer_passes_scenario_archetype_into_prompt() -> None:
    """If scenario says relationship=met-once + event, the user message must
    carry that info -- without it the LLM can't pick the callback archetype."""
    captured: dict[str, str] = {}

    async def fake(*, system, user, fast, max_tokens):
        captured["user"] = user
        return json.dumps({
            "hooks": [{"text": "Good to chat at Stripe Sessions.", "fact_indices": [0]}],
            "talking_points": [],
            "angles": [],
            "watch_outs": [],
            "questions": [],
        })

    facts = [_f("Bio", "Patrick is a writer at Stripe")]
    dossier = Dossier(profile="Patrick is a writer at Stripe.", key_points=["Writer"])
    scenario = Scenario(
        raw="Pitch API observability",
        event_context="Stripe Sessions",
        relationship="met-once",
        tone="professional",
        pitching="API observability tooling",
    )
    with patch("icebreaker.summarizer.llm.complete", side_effect=fake):
        out = await Summarizer().summarize(facts, scenario=scenario, dossier=dossier)

    msg = captured["user"]
    assert "relationship: met-once" in msg
    assert "event_context: Stripe Sessions" in msg
    assert "tone: professional" in msg
    assert len(out) == 1

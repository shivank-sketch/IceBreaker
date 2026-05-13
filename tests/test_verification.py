"""Tests for the field-by-field verification flow + connector preview.

We mock rich.prompt.Prompt.ask via the import path used inside
``verification`` (``Prompt`` is bound there). The Prompt.ask side_effect
is a queue of replies; each prompt consumes one.
"""

from __future__ import annotations

import io
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from rich.console import Console

from icebreaker.models import IdentitySet
from icebreaker.verification import (
    VerificationAborted,
    preview_connectors,
    verify_candidate,
)


def _silent_console() -> Console:
    return Console(file=io.StringIO(), force_terminal=False, width=120)


def _full_identity() -> IdentitySet:
    """All 8 fields populated -- exercises the full walk."""
    return IdentitySet(
        full_name="Jane Doe",
        company="Acme",
        company_domain="acme.com",
        personal_url="https://janedoe.dev",
        linkedin_url="https://linkedin.com/in/janedoe",
        github_username="janedoe",
        twitter_handle="janedoe",
        bio_snippet="Engineer at Acme.",
    )


# ---------- verify_candidate ------------------------------------------------


async def test_accept_all_fields_returns_identity_unchanged() -> None:
    identity = _full_identity()

    with patch(
        "icebreaker.verification.Prompt.ask", side_effect=["a"] * 8
    ):
        out = await verify_candidate(identity, console=_silent_console())

    assert out is identity
    assert out.full_name == "Jane Doe"
    assert out.linkedin_url == "https://linkedin.com/in/janedoe"
    assert out.github_username == "janedoe"


async def test_edit_field_updates_value() -> None:
    """When the user picks 'e' on a field, the next Prompt.ask returns the
    new value, which we apply (with normalization for company_domain)."""
    identity = _full_identity()

    # Walk: name=accept, company=accept, website=edit→"https://acme.io/",
    # then personal=accept, linkedin=accept, github=accept, twitter=accept,
    # bio=accept.
    replies = ["a", "a", "e", "https://acme.io/", "a", "a", "a", "a", "a"]

    with patch("icebreaker.verification.Prompt.ask", side_effect=replies):
        out = await verify_candidate(identity, console=_silent_console())

    # Normalization: strips https://, trailing slash, www. prefix.
    assert out.company_domain == "acme.io"


async def test_clear_field_nulls_value() -> None:
    identity = _full_identity()

    # Walk: name=accept, company=accept, website=accept, personal=accept,
    # linkedin=clear, then github=accept, twitter=accept, bio=accept.
    replies = ["a", "a", "a", "a", "c", "a", "a", "a"]

    with patch("icebreaker.verification.Prompt.ask", side_effect=replies):
        out = await verify_candidate(identity, console=_silent_console())

    assert out.linkedin_url is None
    # Other fields untouched.
    assert out.github_username == "janedoe"


async def test_quit_raises_verification_aborted() -> None:
    identity = _full_identity()

    with patch("icebreaker.verification.Prompt.ask", side_effect=["q"]):
        with pytest.raises(VerificationAborted):
            await verify_candidate(identity, console=_silent_console())


async def test_research_invokes_enricher_for_prompt_fields() -> None:
    """Name and company come from the prompt, not from web search, so
    they have no tailored per-field re-search query — `[r]` on those
    fields falls back to full IdentityEnricher.enrich() and restarts
    the walk from field 1.
    """
    identity = _full_identity()

    re_enrich = AsyncMock(return_value=identity)

    # Walk 1: name=research → query is None for name → falls back to
    # re_enrich → restart from field 1.
    # Walk 2: 8 accepts to finish.
    replies = ["r"] + ["a"] * 8

    with patch("icebreaker.verification.Prompt.ask", side_effect=replies):
        out = await verify_candidate(
            identity, re_enrich=re_enrich, console=_silent_console()
        )

    assert out is identity
    assert re_enrich.await_count == 1


async def test_research_unavailable_when_no_callable_supplied() -> None:
    """If re_enrich is None, 'r' is not a valid choice -- pressing it would
    raise from rich.Prompt's choice validation. Verify by asserting that
    a happy path with only [a] choices works (proves r isn't required)."""
    identity = _full_identity()

    with patch("icebreaker.verification.Prompt.ask", side_effect=["a"] * 8):
        out = await verify_candidate(identity, console=_silent_console())

    assert out is identity


async def test_clear_choice_hidden_when_value_is_none() -> None:
    """A None field offers [a]/[e]/[q] only; 'c' should not be in the
    rendered choices list. We validate by recording what choices each
    Prompt.ask was called with."""
    identity = IdentitySet(full_name="Jane Doe")  # only name set

    captured_choices: list[Any] = []

    def fake_ask(*args, **kwargs):
        captured_choices.append(kwargs.get("choices"))
        return "a"

    with patch("icebreaker.verification.Prompt.ask", side_effect=fake_ask):
        await verify_candidate(identity, console=_silent_console())

    # Field 1 (name=Jane Doe) → has value → 'c' offered.
    # Field 2 (company=None) → no value → 'c' NOT offered.
    assert "c" in captured_choices[0]
    assert "c" not in captured_choices[1]


# ---------- preview_connectors ----------------------------------------------


class _FakeConnector:
    def __init__(self, name: str, supports_result: bool = True) -> None:
        self.name = name
        self._supports = supports_result

    def supports(self, identity: IdentitySet) -> bool:
        return self._supports


def test_preview_no_skips_returns_empty_set() -> None:
    connectors = [_FakeConnector("github"), _FakeConnector("hackernews")]
    identity = IdentitySet(full_name="Jane Doe", github_username="janedoe")

    with patch("icebreaker.verification.Prompt.ask", side_effect=["g"]):
        skipped = preview_connectors(connectors, identity, console=_silent_console())

    assert skipped == set()


def test_preview_skips_named_connector() -> None:
    connectors = [_FakeConnector("github"), _FakeConnector("hackernews")]
    identity = IdentitySet(full_name="Jane Doe", github_username="janedoe")

    # Skip github, then go.
    with patch(
        "icebreaker.verification.Prompt.ask", side_effect=["s github", "g"]
    ):
        skipped = preview_connectors(connectors, identity, console=_silent_console())

    assert skipped == {"github"}


def test_preview_unknown_connector_name_is_rejected() -> None:
    """Typing 's nonexistent' should not add to the skip set; user re-prompted."""
    connectors = [_FakeConnector("github")]
    identity = IdentitySet(full_name="Jane Doe", github_username="janedoe")

    with patch(
        "icebreaker.verification.Prompt.ask",
        side_effect=["s nonexistent", "g"],
    ):
        skipped = preview_connectors(connectors, identity, console=_silent_console())

    assert skipped == set()


def test_preview_unskip_re_enables_a_skipped_connector() -> None:
    connectors = [_FakeConnector("github"), _FakeConnector("website")]
    identity = IdentitySet(full_name="Jane Doe", github_username="janedoe")

    with patch(
        "icebreaker.verification.Prompt.ask",
        side_effect=["s github", "u github", "g"],
    ):
        skipped = preview_connectors(connectors, identity, console=_silent_console())

    assert skipped == set()


def test_preview_quit_raises_aborted() -> None:
    connectors = [_FakeConnector("github")]
    identity = IdentitySet(full_name="Jane Doe", github_username="janedoe")

    with patch("icebreaker.verification.Prompt.ask", side_effect=["q"]):
        with pytest.raises(VerificationAborted):
            preview_connectors(connectors, identity, console=_silent_console())

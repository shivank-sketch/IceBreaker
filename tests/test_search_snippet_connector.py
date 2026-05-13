"""Tests for the SearchSnippetConnector.

Goal: prove the bio snippet we gathered during enrichment becomes a citable
Fact, so a blocked LinkedIn direct-fetch doesn't lose data we already have.
"""

from __future__ import annotations

from icebreaker.connectors.search_snippet import SearchSnippetConnector
from icebreaker.models import IdentitySet


async def test_supports_when_bio_present() -> None:
    c = SearchSnippetConnector()
    assert c.supports(IdentitySet(bio_snippet="Some text"))
    assert not c.supports(IdentitySet())


async def test_emits_bio_fact_with_linkedin_citation() -> None:
    identity = IdentitySet(
        full_name="Neeraj Jain",
        company="Coditation",
        bio_snippet="Neeraj Jain AI/ML Engineer at Digivate Labs ...",
        linkedin_url="https://in.linkedin.com/in/neeraj-jain-95b06b175",
    )
    sd = await SearchSnippetConnector().fetch(identity)
    assert sd is not None
    assert sd.source == "web_search"
    assert len(sd.facts) == 1
    f = sd.facts[0]
    assert f.kind == "Bio"
    assert "Neeraj Jain" in f.content
    assert f.raw_url == identity.linkedin_url
    # Confidence is intentionally low (< 0.9) so aggregator flags this as
    # unconfirmed when it's the only Bio source.
    assert f.confidence < 0.6


async def test_falls_back_to_company_domain_citation() -> None:
    identity = IdentitySet(
        bio_snippet="Some bio",
        company_domain="acme.com",
    )
    sd = await SearchSnippetConnector().fetch(identity)
    assert sd is not None
    assert sd.facts[0].raw_url == "https://acme.com/"


async def test_empty_bio_returns_none() -> None:
    sd = await SearchSnippetConnector().fetch(IdentitySet(bio_snippet="   "))
    assert sd is None

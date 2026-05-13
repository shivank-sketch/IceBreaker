"""Tests for the company_domain resolution path.

Resolution order during enrichment:
  1. Explicit identity.company_domain (CLI/HITL override) -- never overwritten.
  2. Email work-domain (skipping personal providers).
  3. Web search: first non-third-party host whose hostname contains
     a company token.
  4. Slug fallback ('{slug}.com') -- often wrong; HITL is what catches it.
"""

from __future__ import annotations

from unittest.mock import patch

from icebreaker.connectors.website import CompanyWebsiteConnector
from icebreaker.identity_enricher import IdentityEnricher
from icebreaker.models import IdentitySet
from icebreaker.web_search import SearchResult


async def test_email_workdomain_wins_over_slug() -> None:
    identity = IdentitySet(
        full_name="Jane Doe",
        company="Coditation Systems",
        email="jane@coditation.com",
    )
    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=None
    ):
        ws.is_configured.return_value = False
        out = await IdentityEnricher().enrich(identity)
    assert out.company_domain == "coditation.com"


async def test_personal_email_is_ignored() -> None:
    identity = IdentitySet(
        full_name="Jane Doe",
        company="Coditation",
        email="jane@gmail.com",
    )
    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=None
    ):
        ws.is_configured.return_value = False
        out = await IdentityEnricher().enrich(identity)
    assert out.company_domain == "coditation.com"  # slug fallback


async def test_web_search_finds_correct_company_homepage() -> None:
    """Even when the slug guess (coditationsystems.com) is wrong, the web
    search result for coditation.com should win because slug fallback
    only fires if nothing earlier set the domain."""
    identity = IdentitySet(full_name="Neeraj Jain", company="Coditation Systems")

    results = [
        SearchResult(
            title="Neeraj Jain | LinkedIn",
            url="https://linkedin.com/in/neeraj-jain",
            snippet="Engineer.",
        ),
        SearchResult(
            title="Coditation",
            url="https://coditation.com/",
            snippet="Coditation builds AI-native data systems.",
        ),
    ]

    async def fake_search(query, max_results=10):
        return results

    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=None
    ):
        ws.is_configured.return_value = True
        ws.WebSearchConfigError = Exception
        ws.search = fake_search
        out = await IdentityEnricher().enrich(identity)

    assert out.company_domain == "coditation.com"


async def test_web_search_skips_third_party_hosts() -> None:
    """LinkedIn/Crunchbase results must NOT be picked as company_domain."""
    identity = IdentitySet(full_name="Jane Doe", company="Acme")

    results = [
        SearchResult(
            title="Acme on LinkedIn",
            url="https://linkedin.com/company/acme",
            snippet="Acme company page.",
        ),
        SearchResult(
            title="Acme on Crunchbase",
            url="https://www.crunchbase.com/organization/acme",
            snippet="...",
        ),
    ]

    async def fake_search(query, max_results=10):
        return results

    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=None
    ):
        ws.is_configured.return_value = True
        ws.WebSearchConfigError = Exception
        ws.search = fake_search
        out = await IdentityEnricher().enrich(identity)

    assert out.company_domain == "acme.com"  # falls through to slug


async def test_slug_fallback_when_nothing_else_works() -> None:
    identity = IdentitySet(full_name="Jane Doe", company="Acme Inc")

    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=None
    ):
        ws.is_configured.return_value = False
        out = await IdentityEnricher().enrich(identity)

    assert out.company_domain == "acme.com"


async def test_apex_match_beats_starts_with_match() -> None:
    """Among multiple non-third-party hosts, prefer the one whose
    registrable name IS the company token over one that merely starts
    with it. Concretely: coditation.com beats coditationsystems.com."""
    identity = IdentitySet(full_name="Jane Doe", company="Coditation Systems")

    results = [
        SearchResult(
            title="Coditation Systems",
            url="https://coditationsystems.com/about",
            snippet="The systems division of something.",
        ),
        SearchResult(
            title="Coditation",
            url="https://coditation.com/",
            snippet="Coditation builds AI-native data systems.",
        ),
    ]

    async def fake_search(query, max_results=10):
        return results

    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=None
    ):
        ws.is_configured.return_value = True
        ws.WebSearchConfigError = Exception
        ws.search = fake_search
        out = await IdentityEnricher().enrich(identity)

    assert out.company_domain == "coditation.com"


async def test_generic_suffix_alone_does_not_false_match_host() -> None:
    """A host like ibm-systems.com must NOT match a "Coditation Systems"
    company query just because both contain "systems". The previous
    `any(tok in host)` rule did exactly this."""
    identity = IdentitySet(full_name="Jane Doe", company="Coditation Systems")

    results = [
        SearchResult(
            title="IBM Systems Magazine",
            url="https://ibm-systems-magazine.com/article",
            snippet="Article about systems.",
        ),
    ]

    async def fake_search(query, max_results=10):
        return results

    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=None
    ):
        ws.is_configured.return_value = True
        ws.WebSearchConfigError = Exception
        ws.search = fake_search
        out = await IdentityEnricher().enrich(identity)

    # No web result matches a distinctive company token → falls to slug,
    # which produces coditation.com (single distinctive token).
    assert out.company_domain == "coditation.com"


async def test_slug_fallback_only_fires_for_single_distinctive_token() -> None:
    """For multi-token brands like "Acme Open Source", we don't know how
    to slug-guess a domain, so return None and let HITL fill it in."""
    identity = IdentitySet(full_name="Jane Doe", company="Acme Open Source")

    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=None
    ):
        ws.is_configured.return_value = False
        out = await IdentityEnricher().enrich(identity)

    # Three distinctive tokens (acme, open, source), no single best
    # guess → None.
    assert out.company_domain is None


def test_score_host_apex_beats_startswith_beats_contains() -> None:
    from icebreaker.identity_enricher import _score_host

    assert _score_host("coditation.com", ["coditation"]) == 5  # apex
    assert _score_host("coditationblog.com", ["coditation"]) == 3  # startswith
    assert _score_host("ibm-coditation-news.com", ["coditation"]) == 1  # contains
    assert _score_host("unrelated.com", ["coditation"]) == 0


def test_score_host_handles_subdomains() -> None:
    """Registrable name is the second-to-last part, so subdomains don't
    confuse the matcher."""
    from icebreaker.identity_enricher import _score_host

    assert _score_host("blog.coditation.com", ["coditation"]) == 5
    assert _score_host("docs.api.coditation.io", ["coditation"]) == 5


async def test_explicit_domain_is_not_overwritten() -> None:
    """If caller (or HITL edit) sets company_domain, enrichment leaves it alone."""
    identity = IdentitySet(
        full_name="Jane Doe",
        company="Coditation Systems",
        company_domain="coditation.com",
        email="jane@somethingelse.com",
    )
    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=None
    ):
        ws.is_configured.return_value = False
        out = await IdentityEnricher().enrich(identity)
    assert out.company_domain == "coditation.com"


# ----- Website connector consumes identity.company_domain --------------


def test_website_connector_supports_only_with_domain() -> None:
    c = CompanyWebsiteConnector()
    assert c.supports(IdentitySet(company_domain="acme.com"))
    assert not c.supports(IdentitySet(company="Acme"))  # no domain resolved
    assert not c.supports(IdentitySet())

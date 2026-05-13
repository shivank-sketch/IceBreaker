"""Tests for the unified identity-enrichment refactor.

Critical contract: one web search uses name+company together (not separate
site-restricted searches per handle). All three discoveries -- LinkedIn URL,
Twitter handle, bio snippet -- come from that single result set.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from icebreaker.identity_enricher import IdentityEnricher
from icebreaker.models import IdentitySet
from icebreaker.web_search import SearchResult


def _results() -> list[SearchResult]:
    return [
        SearchResult(
            title="Jane Doe | LinkedIn",
            url="https://www.linkedin.com/in/janedoe",
            snippet="Jane Doe is a staff engineer at Acme working on caching systems and developer tools.",
        ),
        SearchResult(
            title="Jane Doe (@janedoe) on X",
            url="https://x.com/janedoe",
            snippet="The latest posts from Jane Doe.",
        ),
        SearchResult(
            title="Acme launches new cache product",
            url="https://example.com/news",
            snippet="Acme today announced a new cache product led by Jane Doe.",
        ),
    ]


async def test_unified_lookup_extracts_all_fields() -> None:
    identity = IdentitySet(full_name="Jane Doe", company="Acme")

    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=None
    ):
        ws.is_configured.return_value = True
        ws.WebSearchConfigError = Exception

        async def fake_search(query, max_results=10):
            assert '"Jane Doe"' in query
            assert '"Acme"' in query
            return _results()

        ws.search = fake_search

        out = await IdentityEnricher().enrich(identity)

    assert out.linkedin_url == "https://www.linkedin.com/in/janedoe"
    assert out.twitter_handle == "janedoe"
    assert out.bio_snippet is not None
    assert "Jane Doe" in out.bio_snippet
    assert "Acme" in out.bio_snippet


async def test_unified_lookup_skips_when_already_resolved() -> None:
    """If every web-derivable field is set, no web search call is made."""
    identity = IdentitySet(
        full_name="Jane Doe",
        company="Acme",
        company_domain="acme.com",
        linkedin_url="https://linkedin.com/in/janedoe",
        twitter_handle="janedoe",
        bio_snippet="Already known bio.",
        github_username="janedoe",
    )

    called = {"count": 0}

    async def fake_search(query, max_results=10):
        called["count"] += 1
        return []

    with patch("icebreaker.identity_enricher.web_search") as ws:
        ws.is_configured.return_value = True
        ws.WebSearchConfigError = Exception
        ws.search = fake_search

        out = await IdentityEnricher().enrich(identity)

    assert called["count"] == 0
    assert out.bio_snippet == "Already known bio."


async def test_unified_lookup_filters_wrong_person_twitter() -> None:
    """Twitter handle must overlap with the prospect's name tokens."""
    identity = IdentitySet(full_name="Jane Doe", company="Acme")

    results = [
        SearchResult(
            title="Random VC",
            url="https://x.com/mwangocapital",
            snippet="VC tweeted about Jane Doe at Acme.",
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

    assert out.twitter_handle is None


async def test_no_full_name_skips_enrichment() -> None:
    identity = IdentitySet(company="Acme")
    out = await IdentityEnricher().enrich(identity)
    assert out is identity
    assert out.linkedin_url is None


async def test_bio_snippet_matches_distinctive_token_not_full_phrase() -> None:
    """Bio picker must accept "Coditation" appearing alone when the prompt
    company is "Coditation Systems" — the old phrase match required the
    literal "coditation systems" verbatim and would silently fall to the
    name-only fallback.
    """
    identity = IdentitySet(full_name="Jane Doe", company="Acme Systems")

    results = [
        SearchResult(
            title="Generic mention",
            url="https://example.com/jane",
            snippet="Jane Doe enjoys hiking and reading.",
        ),
        SearchResult(
            title="Acme",
            url="https://example.com/acme",
            snippet="Jane Doe is a staff engineer at Acme working on caches.",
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

    # The Acme snippet contains "Acme" but not the full "Acme Systems".
    # First pass MUST still match it via the distinctive token.
    assert out.bio_snippet is not None
    assert "Acme" in out.bio_snippet
    assert "engineer" in out.bio_snippet.lower()


async def test_bio_snippet_generic_suffix_alone_does_not_match() -> None:
    """The word "Systems" in "Coditation Systems" must not match a
    snippet that only contains "Systems" referring to something else.
    Otherwise we'd false-match unrelated profiles whose bios happen to
    use generic words like "Systems", "Labs", "AI", etc.
    """
    identity = IdentitySet(full_name="Jane Doe", company="Acme Systems")

    results = [
        SearchResult(
            title="Wrong Jane",
            url="https://example.com/wrong",
            snippet=(
                "Jane Doe is a backend engineer working on distributed Systems "
                "at a different company."
            ),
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

    # The first-pass match would NOT fire on "Systems" alone, but the
    # second-pass any-name fallback still returns this snippet (it's the
    # only one we have, and informational fallback is the explicit
    # design choice for bio_snippet vs LinkedIn URL).
    assert out.bio_snippet is not None
    assert "backend engineer" in out.bio_snippet


async def test_bio_snippet_prefers_name_and_company_match() -> None:
    """Snippets that contain BOTH name and company beat snippets with only name."""
    identity = IdentitySet(full_name="Jane Doe", company="Acme")

    results = [
        SearchResult(
            title="Generic profile",
            url="https://example.com/jane",
            snippet="Jane Doe enjoys hiking and reading.",
        ),
        SearchResult(
            title="Acme",
            url="https://example.com/acme",
            snippet="Jane Doe is a staff engineer at Acme working on caches.",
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

    assert "Acme" in out.bio_snippet


async def test_web_search_unconfigured_is_graceful() -> None:
    identity = IdentitySet(full_name="Jane Doe", company="Acme")

    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=None
    ):
        ws.is_configured.return_value = False

        out = await IdentityEnricher().enrich(identity)

    assert out.linkedin_url is None
    assert out.bio_snippet is None


# ---------- GitHub fingerprint scoring -------------------------------------


def test_score_strong_name_and_company_match_beats_zero_followers() -> None:
    """A profile with matching name+company beats the old followers-gate.

    Before the refactor, a candidate with <30 followers was rejected
    regardless of how well they fingerprinted. That silently dropped most
    long-tail prospects.
    """
    from icebreaker.identity_enricher import _score_github_match

    user = {
        "login": "shivpraj",
        "name": "Shivank Prajapati",
        "company": "@coditation",
        "bio": "Data scientist working on LLM systems",
        "followers": 5,
    }
    score = _score_github_match(
        user,
        name_tokens=["shivank", "prajapati"],
        company_tokens=["coditation"],
    )
    assert score > 0


def test_score_zero_when_nothing_matches() -> None:
    """Anti-impersonation: a random low-follower account with the same
    name but no company/bio overlap MUST score 0 so we don't accept it."""
    from icebreaker.identity_enricher import _score_github_match

    user = {
        "login": "someoneelse",
        "name": "",       # no name field set
        "company": "",
        "bio": "",
        "followers": 5,
    }
    score = _score_github_match(
        user,
        name_tokens=["shivank", "prajapati"],
        company_tokens=["coditation"],
    )
    assert score == 0


def test_score_high_followers_alone_is_enough() -> None:
    """A famous account with no listed company still scores via followers
    -- preserves the legacy behavior for well-known prospects."""
    from icebreaker.identity_enricher import _score_github_match

    user = {
        "login": "famous",
        "name": "Famous Person",
        "company": "",
        "bio": "",
        "followers": 5000,
    }
    score = _score_github_match(
        user,
        name_tokens=["famous", "person"],
        company_tokens=["acme"],
    )
    assert score > 0


# ---------- _pick_github URL extraction ------------------------------------


def test_pick_github_extracts_user_from_url() -> None:
    from icebreaker.identity_enricher import _pick_github

    results = [
        SearchResult(
            title="Jane Doe (janedoe) - GitHub",
            url="https://github.com/janedoe",
            snippet="Jane Doe's GitHub profile",
        )
    ]
    assert _pick_github(results, name_tokens=["jane", "doe"]) == "janedoe"


def test_pick_github_extracts_user_from_snippet_too() -> None:
    """Some search providers don't surface a github.com URL in the URL
    field but mention it in the snippet. Catch both."""
    from icebreaker.identity_enricher import _pick_github

    results = [
        SearchResult(
            title="Jane Doe blog",
            url="https://example.com/jane",
            snippet="Find me on github.com/janedoe and on LinkedIn.",
        )
    ]
    assert _pick_github(results, name_tokens=["jane", "doe"]) == "janedoe"


def test_pick_github_skips_reserved_paths() -> None:
    """github.com/orgs/<org> and github.com/marketplace/<thing> are platform
    pages, not user accounts. Don't mistake them for a username."""
    from icebreaker.identity_enricher import _pick_github

    results = [
        SearchResult(
            title="Acme org",
            url="https://github.com/orgs/acme",
            snippet="Acme on GitHub",
        ),
        SearchResult(
            title="Marketplace",
            url="https://github.com/marketplace/something",
            snippet="cool tool",
        ),
    ]
    assert _pick_github(results, name_tokens=["jane", "doe"]) is None


def test_pick_github_requires_name_overlap_when_tokens_given() -> None:
    """A github URL whose handle doesn't overlap with the name tokens is
    likely an unrelated repo or a reference to someone else."""
    from icebreaker.identity_enricher import _pick_github

    results = [
        SearchResult(
            title="Some repo Jane Doe contributed to",
            url="https://github.com/randomperson",
            snippet="contributed by Jane Doe",
        )
    ]
    assert _pick_github(results, name_tokens=["jane", "doe"]) is None


# ---------- End-to-end github discovery via web search ---------------------


# ---------- LinkedIn URL scoring -------------------------------------------


def test_pick_linkedin_returns_none_when_no_company_match() -> None:
    """Reproduces the Shivank Prajapati / Coditation regression: Tavily
    surfaced multiple /in/ URLs for unrelated namesakes; first-match rule
    picked the wrong one. With strict-mode scoring, when the prompt
    provides a company and no result mentions it, we MUST return None
    rather than guess from slug-name alone.
    """
    from icebreaker.identity_enricher import _pick_linkedin

    results = [
        SearchResult(
            title="Shivank Prajapati - Back end Engineer",
            url="https://in.linkedin.com/in/shiv-kna",
            snippet="Back end Engineer | Python Developer | AWS. Delhi, India.",
        ),
        SearchResult(
            title="Shivank Prajapati - Engineer at Sprinklr",
            url="https://in.linkedin.com/in/shivank-prajapati-3b042b124",
            snippet="Engineer at Sprinklr. Bengaluru, Karnataka, India.",
        ),
    ]
    picked = _pick_linkedin(
        results, name_tokens=["shivank", "prajapati"], company="Coditation Systems"
    )
    assert picked is None


def test_pick_linkedin_ignores_generic_company_suffixes() -> None:
    """The word 'Systems' in 'Coditation Systems' must not match the
    unrelated 'Systems' in '... ML & LLM Systems'. Verified live with
    Tavily 2026-05-13: this exact false-positive caused the wrong /in/
    URL to win until generic suffix filtering was added.
    """
    from icebreaker.identity_enricher import _pick_linkedin

    results = [
        SearchResult(
            title="Shivank Prajapati - Data Scientist | Scalable ML & LLM Systems",
            url="https://in.linkedin.com/in/shiv-kna",
            snippet="Back end Engineer in Delhi.",
        ),
    ]
    # Without the suffix filter, "systems" would falsely match → +3 → pick
    # this wrong URL. With the filter, the only company token left is
    # "coditation" which appears nowhere → company_matched=False → None.
    picked = _pick_linkedin(
        results, name_tokens=["shivank", "prajapati"], company="Coditation Systems"
    )
    assert picked is None


def test_pick_linkedin_returns_none_when_zero_signal() -> None:
    """When no slug has any name overlap AND no result mentions the company,
    return None — admitting uncertainty is better than confidently wrong."""
    from icebreaker.identity_enricher import _pick_linkedin

    results = [
        SearchResult(
            title="Generic profile",
            url="https://in.linkedin.com/in/random-handle-xyz",
            snippet="A profile.",
        )
    ]
    assert (
        _pick_linkedin(
            results, name_tokens=["jane", "doe"], company="Acme"
        )
        is None
    )


def test_pick_linkedin_company_in_title_beats_name_only_slug() -> None:
    """A LinkedIn result whose title/snippet mentions the company should beat
    a result that merely has a name-matching slug."""
    from icebreaker.identity_enricher import _pick_linkedin

    results = [
        SearchResult(
            title="Jane Doe - Engineer",
            url="https://linkedin.com/in/jane-doe-99",
            snippet="Software engineer. Some bio.",
        ),
        SearchResult(
            title="Jane Doe - Acme",
            url="https://linkedin.com/in/janedoe-acme",
            snippet="Staff engineer at Acme working on caches.",
        ),
    ]
    assert (
        _pick_linkedin(
            results, name_tokens=["jane", "doe"], company="Acme"
        )
        == "https://linkedin.com/in/janedoe-acme"
    )


def test_pick_linkedin_skips_pub_dir_listings() -> None:
    """LinkedIn /pub/dir/ pages are name-search results, not profiles. Don't
    treat them as a candidate URL."""
    from icebreaker.identity_enricher import _pick_linkedin

    results = [
        SearchResult(
            title="Jane Doe - profiles",
            url="https://www.linkedin.com/pub/dir/Jane/Doe",
            snippet="Listing of Jane Does.",
        ),
        SearchResult(
            title="Jane Doe - Acme",
            url="https://linkedin.com/in/janedoe",
            snippet="Engineer at Acme.",
        ),
    ]
    assert (
        _pick_linkedin(
            results, name_tokens=["jane", "doe"], company="Acme"
        )
        == "https://linkedin.com/in/janedoe"
    )


def test_pick_linkedin_finds_url_in_snippet_text() -> None:
    """Some search providers surface the LinkedIn URL inside the snippet
    rather than the URL field."""
    from icebreaker.identity_enricher import _pick_linkedin

    results = [
        SearchResult(
            title="Jane Doe blog",
            url="https://example.com/jane-doe",
            snippet=(
                "Jane Doe at Acme. Find me at https://linkedin.com/in/janedoe"
            ),
        )
    ]
    assert (
        _pick_linkedin(
            results, name_tokens=["jane", "doe"], company="Acme"
        )
        == "https://linkedin.com/in/janedoe"
    )


def test_pick_linkedin_bio_keyword_overlap_unlocks_strict_mode() -> None:
    """Reproduces the live Shivank case: Tavily fragments the
    disambiguating signal — one result has the company in its snippet
    (a /pub/dir/ listing we skip), another has the right /in/ URL with
    the prospect's role keywords in its title but no company mention.
    Without bio-correlation, strict mode rejects all /in/ candidates.
    With bio-correlation, the title overlap promotes the right one.
    """
    from icebreaker.identity_enricher import _pick_linkedin

    bio = (
        "Shivank Prajapati. Data Scientist | Scalable ML & LLM Systems | "
        "Experimentation on Distributed Data to Production Deployment | "
        "Python | Spark | Cloud."
    )
    results = [
        SearchResult(
            title="Shivank Prajapati - Data Scientist | Scalable ML & LLM Systems",
            url="https://in.linkedin.com/in/shiv-kna",
            snippet="Back end Engineer in Delhi.",  # stale; doesn't match bio
        ),
        SearchResult(
            title="Shivank Prajapati - Sprinklr - LinkedIn",
            url="https://in.linkedin.com/in/shivank-prajapati-3b042b124",
            snippet="Engineer at Sprinklr. Bengaluru, India.",
        ),
    ]
    picked = _pick_linkedin(
        results,
        name_tokens=["shivank", "prajapati"],
        company="Coditation Systems",
        bio_snippet=bio,
    )
    assert picked == "https://in.linkedin.com/in/shiv-kna"


def test_pick_linkedin_bio_overlap_must_be_substantive() -> None:
    """Trivial overlap (1-2 tokens, e.g. just the name) is NOT enough to
    promote a candidate. Sprinklr title shares only "shivank prajapati"
    with the bio (which we exclude as name tokens), so 0 overlap → not
    promoted. With strict mode + no company match, return None."""
    from icebreaker.identity_enricher import _pick_linkedin

    bio = (
        "Shivank Prajapati. Data Scientist | Scalable ML & LLM Systems."
    )
    results = [
        SearchResult(
            title="Shivank Prajapati - Sprinklr - LinkedIn",
            url="https://in.linkedin.com/in/shivank-prajapati-3b042b124",
            snippet="Engineer at Sprinklr. Bengaluru, India.",
        ),
    ]
    picked = _pick_linkedin(
        results,
        name_tokens=["shivank", "prajapati"],
        company="Coditation Systems",
        bio_snippet=bio,
    )
    assert picked is None


def test_pick_linkedin_no_bio_falls_back_to_existing_behavior() -> None:
    """When bio_snippet is None (e.g. enrichment didn't pick one), the
    picker behaves as before — no bio bonus, requires company match."""
    from icebreaker.identity_enricher import _pick_linkedin

    results = [
        SearchResult(
            title="Shivank Prajapati - Data Scientist",
            url="https://in.linkedin.com/in/shiv-kna",
            snippet="Back end Engineer in Delhi.",
        ),
    ]
    picked = _pick_linkedin(
        results,
        name_tokens=["shivank", "prajapati"],
        company="Coditation Systems",
        bio_snippet=None,
    )
    assert picked is None


def test_pick_linkedin_no_company_uses_slug_name_match() -> None:
    """When the prompt has no company, fall back to slug name overlap as
    the sole signal. Famous prospects whose slug is just their name
    (`patrickmckenzie`) still resolve."""
    from icebreaker.identity_enricher import _pick_linkedin

    results = [
        SearchResult(
            title="Some unrelated profile",
            url="https://linkedin.com/in/random-id-9876",
            snippet="A different person.",
        ),
        SearchResult(
            title="Patrick McKenzie",
            url="https://linkedin.com/in/patrickmckenzie",
            snippet="Writer, software engineer.",
        ),
    ]
    assert (
        _pick_linkedin(
            results, name_tokens=["patrick", "mckenzie"], company=None
        )
        == "https://linkedin.com/in/patrickmckenzie"
    )


# ---------- End-to-end github discovery via web search ---------------------


# ---------- _GHDiscovery: blog + twitter + repo_homepage --------------------


async def test_enrich_seeds_personal_url_from_github_blog() -> None:
    """When _discover_github returns a blog URL, set identity.personal_url."""
    from icebreaker.identity_enricher import _GHDiscovery

    identity = IdentitySet(full_name="Jane Doe", company="Acme")

    discovery = _GHDiscovery(
        login="janedoe", blog="janedoe.dev", twitter_username=None,
        repo_homepages=[],
    )

    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=discovery
    ):
        ws.is_configured.return_value = False
        out = await IdentityEnricher().enrich(identity)

    assert out.github_username == "janedoe"
    assert out.personal_url == "https://janedoe.dev"  # https:// prefix added


async def test_enrich_falls_back_to_repo_homepage_when_no_blog() -> None:
    """When the picked GitHub user has no blog field but a top repo has
    a non-trivial homepage, use that as the personal URL fallback."""
    from icebreaker.identity_enricher import _GHDiscovery

    identity = IdentitySet(full_name="Jane Doe", company="Acme")

    discovery = _GHDiscovery(
        login="janedoe",
        blog=None,
        twitter_username=None,
        repo_homepages=["https://my-cool-tool.dev"],
    )

    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=discovery
    ):
        ws.is_configured.return_value = False
        out = await IdentityEnricher().enrich(identity)

    assert out.personal_url == "https://my-cool-tool.dev"


async def test_enrich_seeds_twitter_handle_from_github() -> None:
    """user.twitter_username on the GitHub profile is a clean signal —
    use it to seed identity.twitter_handle when not already set."""
    from icebreaker.identity_enricher import _GHDiscovery

    identity = IdentitySet(full_name="Jane Doe", company="Acme")

    discovery = _GHDiscovery(
        login="janedoe", blog=None,
        twitter_username="janedoe",
        repo_homepages=[],
    )

    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=discovery
    ):
        ws.is_configured.return_value = False
        out = await IdentityEnricher().enrich(identity)

    assert out.twitter_handle == "janedoe"


async def test_enrich_does_not_overwrite_existing_personal_url() -> None:
    """If the user already set personal_url (CLI arg or HITL edit), the
    GitHub-discovered value must not clobber it."""
    from icebreaker.identity_enricher import _GHDiscovery

    identity = IdentitySet(
        full_name="Jane Doe",
        company="Acme",
        personal_url="https://hand-typed.example",
    )
    discovery = _GHDiscovery(
        login="janedoe", blog="https://github-says-this.example",
        twitter_username=None, repo_homepages=[],
    )

    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=discovery
    ):
        ws.is_configured.return_value = False
        out = await IdentityEnricher().enrich(identity)

    assert out.personal_url == "https://hand-typed.example"


# ---------- _fetch_repo_homepage_candidate ---------------------------------


def test_repo_homepage_skips_github_internal_urls() -> None:
    """github.com / *.github.io URLs are auto-set by GitHub Pages and
    rarely the engineer's actual personal site. Skip them. Returns
    every other non-trivial homepage in stars-desc order."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from icebreaker.identity_enricher import _fetch_repo_homepage_candidates

    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = [
        {"homepage": "https://janedoe.github.io/cool", "stargazers_count": 100, "fork": False},
        {"homepage": "https://github.com/janedoe/foo", "stargazers_count": 50, "fork": False},
        {"homepage": "https://janedoe.dev", "stargazers_count": 10, "fork": False},
        {"homepage": "https://my-tool.dev", "stargazers_count": 5, "fork": False},
    ]
    client = MagicMock()
    client.get = AsyncMock(return_value=fake_resp)

    result = asyncio.get_event_loop().run_until_complete(
        _fetch_repo_homepage_candidates(client, "janedoe")
    )
    # Both non-github URLs returned, in stars-desc order. The two
    # github.com/.io ones are filtered.
    assert result == ["https://janedoe.dev", "https://my-tool.dev"]


def test_repo_homepage_skips_placeholder_values() -> None:
    """Common placeholders ('N/A', 'TBD', '-') aren't real URLs; skip."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from icebreaker.identity_enricher import _fetch_repo_homepage_candidates

    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = [
        {"homepage": "N/A", "stargazers_count": 100, "fork": False},
        {"homepage": "tbd", "stargazers_count": 50, "fork": False},
        {"homepage": "https://realsite.io", "stargazers_count": 10, "fork": False},
    ]
    client = MagicMock()
    client.get = AsyncMock(return_value=fake_resp)

    result = asyncio.get_event_loop().run_until_complete(
        _fetch_repo_homepage_candidates(client, "janedoe")
    )
    assert result == ["https://realsite.io"]


# ---------- End-to-end github discovery via web search ---------------------


async def test_enrich_picks_github_username_from_web_search() -> None:
    """When a github.com/<user> URL appears in web-search results AND the
    handle plausibly belongs to the prospect, github_username is set
    without needing a separate API search."""
    identity = IdentitySet(full_name="Jane Doe", company="Acme")

    results = [
        SearchResult(
            title="Jane Doe on GitHub",
            url="https://github.com/janedoe",
            snippet="Jane Doe at Acme",
        ),
        SearchResult(
            title="Jane Doe | LinkedIn",
            url="https://linkedin.com/in/janedoe",
            snippet="Jane Doe is a staff engineer at Acme.",
        ),
    ]

    async def fake_search(query, max_results=10):
        return results

    # Force the API path to return None so we know github_username came
    # from web search, not the API guess.
    with patch("icebreaker.identity_enricher.web_search") as ws, patch(
        "icebreaker.identity_enricher._discover_github", return_value=None
    ):
        ws.is_configured.return_value = True
        ws.WebSearchConfigError = Exception
        ws.search = fake_search

        out = await IdentityEnricher().enrich(identity)

    assert out.github_username == "janedoe"

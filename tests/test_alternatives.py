"""Tests for the per-field alternatives extractors and HITL numeric-pick.

These exercise the "show other candidates Tavily returned, let user pick
by number" UX added to address the wrong-LinkedIn case where the picker
chose one of several Shivank Prajapati profiles.
"""

from __future__ import annotations

import io
from unittest.mock import patch

from rich.console import Console

from icebreaker.alternatives import (
    bio_alternatives,
    field_search_query,
    github_alternatives_from_search,
    github_user_alternatives,
    linkedin_alternatives,
    personal_url_alternatives,
    twitter_alternatives,
    website_alternatives,
)
from icebreaker.models import IdentitySet
from icebreaker.verification import verify_candidate
from icebreaker.web_search import SearchResult


def _silent_console() -> Console:
    return Console(file=io.StringIO(), force_terminal=False, width=160)


# ---------- Extractors -----------------------------------------------------


def test_linkedin_alternatives_excludes_current_pick() -> None:
    results = [
        SearchResult(
            title="A", url="https://linkedin.com/in/aaa", snippet="bio A"
        ),
        SearchResult(
            title="B", url="https://linkedin.com/in/bbb", snippet="bio B"
        ),
    ]
    alts = linkedin_alternatives(results, current="https://linkedin.com/in/aaa")
    assert len(alts) == 1
    assert alts[0].value == "https://linkedin.com/in/bbb"
    assert alts[0].label == "B"
    assert alts[0].detail == "bio B"


def test_linkedin_alternatives_dedupes() -> None:
    results = [
        SearchResult(title="A1", url="https://linkedin.com/in/aaa", snippet="x"),
        SearchResult(title="A2", url="https://linkedin.com/in/aaa", snippet="y"),
        SearchResult(title="B", url="https://linkedin.com/in/bbb", snippet="z"),
    ]
    alts = linkedin_alternatives(results, current=None)
    urls = [a.value for a in alts]
    assert urls == ["https://linkedin.com/in/aaa", "https://linkedin.com/in/bbb"]


def test_linkedin_alternatives_skips_pub_dir_listings() -> None:
    """`/pub/dir/` URLs are search-result listings, not profiles."""
    results = [
        SearchResult(
            title="dir", url="https://linkedin.com/pub/dir/Foo/Bar", snippet=""
        ),
        SearchResult(title="A", url="https://linkedin.com/in/aaa", snippet=""),
    ]
    alts = linkedin_alternatives(results, current=None)
    assert [a.value for a in alts] == ["https://linkedin.com/in/aaa"]


def test_twitter_alternatives_filters_by_name_overlap() -> None:
    """Twitter handles must contain a name token to be surfaced."""
    results = [
        SearchResult(title="random VC", url="https://x.com/mwangocapital", snippet=""),
        SearchResult(title="Jane", url="https://x.com/janedoe", snippet=""),
    ]
    alts = twitter_alternatives(results, current=None, name_tokens=["jane", "doe"])
    assert [a.value for a in alts] == ["janedoe"]


def test_website_alternatives_uses_company_token_match() -> None:
    """Same scoring rule as the picker: distinctive company token must
    appear in the registrable name."""
    results = [
        SearchResult(title="real", url="https://acme.com", snippet=""),
        SearchResult(title="other", url="https://other-systems.com", snippet=""),
    ]
    alts = website_alternatives(results, current=None, company="Acme Systems")
    assert [a.value for a in alts] == ["acme.com"]


def test_bio_alternatives_filters_by_name_in_snippet() -> None:
    results = [
        SearchResult(
            title="A", url="https://x.com/a",
            snippet="Jane Doe is an engineer at Acme working on caches.",
        ),
        SearchResult(
            title="B", url="https://x.com/b",
            snippet="Some unrelated person doing other things.",
        ),
    ]
    alts = bio_alternatives(results, current=None, full_name="Jane Doe")
    assert len(alts) == 1
    assert "Jane Doe" in alts[0].value


def test_github_alternatives_from_search_extracts_from_urls() -> None:
    results = [
        SearchResult(
            title="janedoe github", url="https://github.com/janedoe", snippet=""
        ),
    ]
    alts = github_alternatives_from_search(
        results, current=None, name_tokens=["jane", "doe"]
    )
    assert [a.value for a in alts] == ["janedoe"]


# ---------- personal_url + github user-search alternatives ----------------


def test_personal_url_alternatives_excludes_current_pick() -> None:
    candidates = [
        "https://janedoe.dev",
        "https://my-tool.dev",
        "https://other.io",
    ]
    alts = personal_url_alternatives(candidates, current="https://janedoe.dev")
    assert [a.value for a in alts] == [
        "https://my-tool.dev", "https://other.io"
    ]


def test_personal_url_alternatives_dedupes() -> None:
    candidates = ["https://x.dev", "https://x.dev", "https://y.dev"]
    alts = personal_url_alternatives(candidates, current=None)
    assert [a.value for a in alts] == ["https://x.dev", "https://y.dev"]


def test_github_user_alternatives_renders_profile_summary() -> None:
    """Each rejected GitHub user-search candidate is shown with name +
    company + followers so the user can compare to the picked one."""
    user_dicts = [
        {
            "login": "first",
            "name": "Jane First",
            "company": "@CompanyA",
            "bio": "Builds X",
            "followers": 100,
        },
        {
            "login": "second",
            "name": "Jane Second",
            "company": None,
            "bio": None,
            "followers": 5,
        },
    ]
    alts = github_user_alternatives(user_dicts, current="first")
    assert [a.value for a in alts] == ["second"]
    assert "Jane Second" in alts[0].label
    assert "5★" in alts[0].label
    # Empty bio falls back to a placeholder so the line isn't blank.
    assert alts[0].detail == "(no bio set)"


def test_github_user_alternatives_excludes_current() -> None:
    user_dicts = [
        {"login": "a", "name": "A", "followers": 0},
        {"login": "b", "name": "B", "followers": 0},
    ]
    alts = github_user_alternatives(user_dicts, current="a")
    assert [a.value for a in alts] == ["b"]


# ---------- Per-field search query ----------------------------------------


def test_field_search_query_linkedin() -> None:
    identity = IdentitySet(full_name="Jane Doe", company="Acme")
    q = field_search_query("linkedin_url", identity)
    assert q is not None
    assert "site:linkedin.com" in q
    assert "Jane Doe" in q
    assert "Acme" in q


def test_field_search_query_twitter_uses_x_or_twitter() -> None:
    identity = IdentitySet(full_name="Jane Doe", company="Acme")
    q = field_search_query("twitter_handle", identity)
    assert q is not None
    assert "site:x.com" in q or "site:twitter.com" in q


def test_field_search_query_returns_none_for_prompt_fields() -> None:
    """Name and company come from the prompt, not from search — no
    tailored query is meaningful."""
    identity = IdentitySet(full_name="Jane Doe", company="Acme")
    assert field_search_query("full_name", identity) is None
    assert field_search_query("company", identity) is None


# ---------- HITL numeric pick ---------------------------------------------


async def test_numeric_pick_replaces_field_value() -> None:
    """When the user types '1' on a field with alternatives, the field
    value is replaced with that alternative's value."""
    identity = IdentitySet(
        full_name="Jane Doe",
        company="Acme",
        linkedin_url="https://linkedin.com/in/wrong",
    )
    search_results = [
        SearchResult(
            title="The right one", url="https://linkedin.com/in/janedoe",
            snippet="Jane Doe at Acme",
        ),
    ]

    # Walk: name=accept, company=accept, website=accept, personal=accept,
    # linkedin: pick 1 (replaces value), then accept on the same field
    # (since pick stays on the field), github=accept, twitter=accept,
    # bio=accept.
    replies = ["a", "a", "a", "a", "1", "a", "a", "a", "a"]

    with patch("icebreaker.verification.Prompt.ask", side_effect=replies):
        out = await verify_candidate(
            identity,
            search_results=search_results,
            console=_silent_console(),
        )

    assert out.linkedin_url == "https://linkedin.com/in/janedoe"


async def test_numeric_pick_stays_on_field_for_re_confirm() -> None:
    """Picking an alternative doesn't auto-advance — the user gets one
    more chance to look at the chosen value before moving on. Because
    alternatives are re-extracted (excluding the current pick) after
    each selection, the *list* shrinks each time the user picks."""
    identity = IdentitySet(
        full_name="Jane Doe",
        company="Acme",
        linkedin_url="https://linkedin.com/in/aaa",
    )
    search_results = [
        SearchResult(title="B", url="https://linkedin.com/in/bbb", snippet=""),
        SearchResult(title="C", url="https://linkedin.com/in/ccc", snippet=""),
    ]

    # Walk through 4 fields with accept. Then on linkedin:
    #   - alternatives initially = [bbb, ccc] (excluding aaa)
    #   - pick "1" → linkedin = bbb, stay (now alternatives = [ccc])
    #   - pick "1" → linkedin = ccc, stay (now alternatives = [bbb])
    #   - accept → advance.
    # Then 3 more accepts (github, twitter, bio).
    replies = ["a", "a", "a", "a", "1", "1", "a", "a", "a", "a"]

    with patch("icebreaker.verification.Prompt.ask", side_effect=replies):
        out = await verify_candidate(
            identity,
            search_results=search_results,
            console=_silent_console(),
        )

    assert out.linkedin_url == "https://linkedin.com/in/ccc"

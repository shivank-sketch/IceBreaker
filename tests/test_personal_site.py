"""Tests for PersonalSiteConnector."""

from __future__ import annotations

import httpx
import respx

from icebreaker.connectors.personal_site import PersonalSiteConnector
from icebreaker.models import IdentitySet


def test_supports_only_with_personal_url() -> None:
    c = PersonalSiteConnector()
    assert c.supports(IdentitySet(personal_url="https://janedoe.dev"))
    assert not c.supports(IdentitySet(github_username="janedoe"))
    assert not c.supports(IdentitySet())


@respx.mock
async def test_emits_topic_fact_from_homepage_body() -> None:
    """Trafilatura extracts the article body; we wrap it as a Topic fact."""
    respx.get("https://janedoe.dev").mock(
        return_value=httpx.Response(
            200,
            text=(
                "<html><body><article>"
                "<h1>Notes from Jane</h1>"
                "<p>I write about scaling distributed systems and the joy "
                "of small tools. Most recent post: rebuilding my note-taking "
                "stack on top of SQLite with a tiny Python wrapper.</p>"
                "</article></body></html>"
            ),
        )
    )

    sd = await PersonalSiteConnector().fetch(
        IdentitySet(personal_url="https://janedoe.dev")
    )
    assert sd is not None
    assert len(sd.facts) == 1
    fact = sd.facts[0]
    assert fact.kind == "Topic"
    assert "Personal site:" in fact.content
    assert "scaling distributed systems" in fact.content
    assert fact.source == "personal_site"


@respx.mock
async def test_falls_back_to_meta_description_when_no_article_body() -> None:
    """Pages without a trafilatura-extractable article body fall back to
    og:description. Use empty body so trafilatura definitely returns None."""
    respx.get("https://janedoe.dev").mock(
        return_value=httpx.Response(
            200,
            text=(
                '<html><head>'
                '<meta property="og:description" '
                'content="Engineer working on data tools."/>'
                '</head><body></body></html>'
            ),
        )
    )

    sd = await PersonalSiteConnector().fetch(
        IdentitySet(personal_url="https://janedoe.dev")
    )
    assert sd is not None
    assert len(sd.facts) == 1
    assert "Engineer working on data tools" in sd.facts[0].content


@respx.mock
async def test_returns_none_on_404_without_capture_raw() -> None:
    respx.get("https://janedoe.dev").mock(return_value=httpx.Response(404))

    sd = await PersonalSiteConnector(capture_raw=False).fetch(
        IdentitySet(personal_url="https://janedoe.dev")
    )
    assert sd is None


@respx.mock
async def test_404_surfaces_as_raw_only_with_capture_raw() -> None:
    """When --raw is on, even a 404 should produce a SourceData with the
    outcome captured so the user can see WHY it missed."""
    respx.get("https://janedoe.dev").mock(return_value=httpx.Response(404))

    sd = await PersonalSiteConnector(capture_raw=True).fetch(
        IdentitySet(personal_url="https://janedoe.dev")
    )
    assert sd is not None
    assert sd.facts == []
    assert sd.raw is not None
    assert sd.raw["outcome"] == "http_404"
    assert sd.raw["status"] == 404


@respx.mock
async def test_capture_raw_includes_html_on_success() -> None:
    respx.get("https://janedoe.dev").mock(
        return_value=httpx.Response(
            200,
            text="<html><body><p>Hi I am Jane.</p></body></html>",
        )
    )

    sd = await PersonalSiteConnector(capture_raw=True).fetch(
        IdentitySet(personal_url="https://janedoe.dev")
    )
    assert sd is not None
    assert sd.raw is not None
    assert sd.raw["outcome"] == "ok"
    assert "Hi I am Jane" in sd.raw["html"]

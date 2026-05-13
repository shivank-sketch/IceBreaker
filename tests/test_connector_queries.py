"""Tests that connectors use the FULL identity context (name + company)
in their search queries, not just name alone.

This guards the contract: 'do not search separately by name vs company;
use all the info together' -- the connectors are responsible for combining
the resolved identity into precise queries that target the right candidate.
"""

from __future__ import annotations

import httpx
import respx

from icebreaker.connectors.googlenews import GoogleNewsConnector
from icebreaker.connectors.hackernews import HackerNewsConnector
from icebreaker.models import IdentitySet


@respx.mock
async def test_hackernews_includes_company_in_query() -> None:
    identity = IdentitySet(full_name="Jane Doe", company="Acme")

    route = respx.get("https://hn.algolia.com/api/v1/search").mock(
        return_value=httpx.Response(200, json={"hits": []})
    )

    await HackerNewsConnector().fetch(identity)

    assert route.called
    sent_query = route.calls.last.request.url.params.get("query")
    assert '"Jane Doe"' in sent_query
    assert '"Acme"' in sent_query


@respx.mock
async def test_hackernews_falls_back_to_name_when_no_company() -> None:
    identity = IdentitySet(full_name="Jane Doe")

    route = respx.get("https://hn.algolia.com/api/v1/search").mock(
        return_value=httpx.Response(200, json={"hits": []})
    )

    await HackerNewsConnector().fetch(identity)

    sent_query = route.calls.last.request.url.params.get("query")
    assert '"Jane Doe"' in sent_query
    assert "Acme" not in sent_query


@respx.mock
async def test_googlenews_includes_company_in_query() -> None:
    identity = IdentitySet(full_name="Jane Doe", company="Acme")

    route = respx.get("https://news.google.com/rss/search").mock(
        return_value=httpx.Response(
            200,
            text='<?xml version="1.0"?><rss><channel></channel></rss>',
        )
    )

    await GoogleNewsConnector().fetch(identity)

    assert route.called
    sent_query = route.calls.last.request.url.params.get("q") or ""
    assert "Jane Doe" in sent_query
    assert "Acme" in sent_query
    assert "when:90d" in sent_query

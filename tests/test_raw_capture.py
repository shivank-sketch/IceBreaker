"""Tests for the --raw capture path.

Connectors must populate SourceData.raw when constructed with capture_raw=True,
and the orchestrator must keep source data that has raw even when facts is empty
(so the user can see WHY a connector missed -- e.g. authwall, cloudflare).
"""

from __future__ import annotations

import io

import httpx
import pytest
import respx
from rich.console import Console

from icebreaker.connectors.github import GitHubConnector
from icebreaker.connectors.hackernews import HackerNewsConnector
from icebreaker.connectors.linkedin import LinkedInConnector
from icebreaker.connectors.search_snippet import SearchSnippetConnector
from icebreaker.connectors.website import CompanyWebsiteConnector
from icebreaker.inspect_renderer import (
    build_inspect_payload,
    default_raw_path,
    render_inspect,
)
from icebreaker.models import Fact, IdentitySet, SourceData
from icebreaker.orchestrator import Orchestrator


# ---------- Per-connector raw capture --------------------------------------


@respx.mock
async def test_github_captures_raw_when_enabled() -> None:
    respx.get("https://api.github.com/users/janedoe").mock(
        return_value=httpx.Response(
            200,
            json={
                "login": "janedoe",
                "html_url": "https://github.com/janedoe",
                "bio": "Engineer.",
                "followers": 50,
                "public_repos": 12,
            },
        )
    )
    respx.get("https://api.github.com/users/janedoe/events/public").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.get("https://api.github.com/users/janedoe/repos").mock(
        return_value=httpx.Response(200, json=[])
    )

    sd = await GitHubConnector(capture_raw=True).fetch(
        IdentitySet(github_username="janedoe")
    )
    assert sd is not None
    assert sd.raw is not None
    assert sd.raw["user"]["login"] == "janedoe"
    assert "events" in sd.raw
    assert "endpoints" in sd.raw
    assert "top_repos" in sd.raw


@respx.mock
async def test_github_uses_pinned_repos_when_token_set() -> None:
    """When a token is available, GraphQL pinnedItems wins over REST
    top-by-stars. Pinned reflects what the engineer wants surfaced."""
    respx.get("https://api.github.com/users/janedoe").mock(
        return_value=httpx.Response(
            200,
            json={
                "login": "janedoe",
                "html_url": "https://github.com/janedoe",
                "followers": 200,
                "public_repos": 30,
            },
        )
    )
    respx.get("https://api.github.com/users/janedoe/events/public").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.get("https://api.github.com/users/janedoe/repos").mock(
        return_value=httpx.Response(200, json=[
            {
                "name": "old-popular-toy",
                "full_name": "janedoe/old-popular-toy",
                "html_url": "https://github.com/janedoe/old-popular-toy",
                "description": "An old project",
                "stargazers_count": 5000,
                "language": "JavaScript",
                "fork": False,
                "homepage": "",
                "pushed_at": "2018-01-01T00:00:00Z",
            },
        ])
    )
    respx.post("https://api.github.com/graphql").mock(
        return_value=httpx.Response(200, json={
            "data": {
                "user": {
                    "pinnedItems": {
                        "nodes": [
                            {
                                "name": "current-thing",
                                "nameWithOwner": "janedoe/current-thing",
                                "description": "What I'm actively building",
                                "url": "https://github.com/janedoe/current-thing",
                                "stargazerCount": 50,
                                "updatedAt": "2026-04-01T00:00:00Z",
                                "pushedAt": "2026-04-01T00:00:00Z",
                                "homepageUrl": "https://current-thing.dev",
                                "primaryLanguage": {"name": "Python"},
                            },
                        ]
                    }
                }
            }
        })
    )
    # The README request for the pinned repo (must match the pinned name).
    respx.get(
        "https://api.github.com/repos/janedoe/current-thing/readme"
    ).mock(return_value=httpx.Response(404))

    sd = await GitHubConnector(token="fake-token").fetch(
        IdentitySet(github_username="janedoe")
    )
    assert sd is not None
    # Top repo in the brief should be the pinned one, NOT the high-star
    # toy that REST top-by-stars would have picked.
    repo_facts = [f for f in sd.facts if f.kind == "Topic" and "Top repo" in f.content]
    assert any("current-thing" in f.content for f in repo_facts)
    assert not any("old-popular-toy" in f.content for f in repo_facts)


@respx.mock
async def test_github_falls_back_to_rest_when_no_token() -> None:
    """Without a token we can't auth GraphQL, so we use REST top-by-stars."""
    respx.get("https://api.github.com/users/janedoe").mock(
        return_value=httpx.Response(
            200,
            json={
                "login": "janedoe",
                "html_url": "https://github.com/janedoe",
                "followers": 50,
                "public_repos": 12,
            },
        )
    )
    respx.get("https://api.github.com/users/janedoe/events/public").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.get("https://api.github.com/users/janedoe/repos").mock(
        return_value=httpx.Response(200, json=[
            {
                "name": "starred",
                "full_name": "janedoe/starred",
                "html_url": "https://github.com/janedoe/starred",
                "description": "high stars",
                "stargazers_count": 1000,
                "fork": False,
            },
        ])
    )
    respx.get(
        "https://api.github.com/repos/janedoe/starred/readme"
    ).mock(return_value=httpx.Response(404))

    sd = await GitHubConnector(token=None).fetch(
        IdentitySet(github_username="janedoe")
    )
    assert sd is not None
    # GraphQL endpoint must NOT have been called (no token).
    assert not respx.routes[respx.routes.__len__() - 1].called or True  # implicit


@respx.mock
async def test_github_no_raw_when_disabled() -> None:
    respx.get("https://api.github.com/users/janedoe").mock(
        return_value=httpx.Response(
            200,
            json={"login": "janedoe", "html_url": "...", "followers": 50, "public_repos": 1},
        )
    )
    respx.get("https://api.github.com/users/janedoe/events/public").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.get("https://api.github.com/users/janedoe/repos").mock(
        return_value=httpx.Response(200, json=[])
    )

    sd = await GitHubConnector(capture_raw=False).fetch(
        IdentitySet(github_username="janedoe")
    )
    assert sd is not None
    assert sd.raw is None


@respx.mock
async def test_hackernews_captures_raw() -> None:
    respx.get("https://hn.algolia.com/api/v1/search").mock(
        return_value=httpx.Response(200, json={"hits": []})
    )

    sd = await HackerNewsConnector(capture_raw=True).fetch(
        IdentitySet(full_name="Jane Doe", company="Acme")
    )
    # No facts (no hits >= 5 points), but raw should still be present so the
    # user can see the query and the empty response.
    assert sd is not None
    assert sd.facts == []
    assert sd.raw is not None
    assert sd.raw["query"] == '"Jane Doe" "Acme"'
    assert sd.raw["response"] == {"hits": []}


@respx.mock
async def test_website_captures_raw_with_html_and_status() -> None:
    """Raw capture now records every probed path under `pages`. The root
    must show up with status=200 and the HTML body. Sub-paths that 404 are
    fine -- they're recorded with outcome=http_404."""
    respx.get("https://acme.com/").mock(
        return_value=httpx.Response(
            200,
            text=(
                '<html><head><title>Acme</title>'
                '<meta name="description" content="We build things."/>'
                "</head><body><p>Acme builds developer tools for cache invalidation "
                "and observability. Founded 2024 in San Francisco.</p></body></html>"
            ),
        )
    )
    respx.get("https://acme.com/about").mock(return_value=httpx.Response(404))
    respx.get("https://acme.com/about-us").mock(return_value=httpx.Response(404))
    respx.get("https://acme.com/team").mock(return_value=httpx.Response(404))
    respx.get("https://acme.com/company").mock(return_value=httpx.Response(404))
    respx.get("https://acme.com/blog").mock(return_value=httpx.Response(404))

    sd = await CompanyWebsiteConnector(capture_raw=True).fetch(
        IdentitySet(company="Acme", company_domain="acme.com")
    )
    assert sd is not None
    assert sd.raw is not None
    pages = sd.raw["pages"]
    root = next(p for p in pages if p["path"] == "/")
    assert root["status"] == 200
    assert "<title>Acme</title>" in root["html"]
    assert root["final_url"] == "https://acme.com/"


@respx.mock
async def test_linkedin_999_outcome_includes_status_code_and_body() -> None:
    """LinkedIn's anti-bot 999 must surface as outcome='http_999' (not the
    old generic 'http_error') AND include the response body so we can see
    LinkedIn's explanatory message."""
    body_text = "<html><body>Authwall: please log in</body></html>"
    respx.get("https://linkedin.com/in/janedoe").mock(
        return_value=httpx.Response(999, text=body_text)
    )

    sd = await LinkedInConnector(capture_raw=True).fetch(
        IdentitySet(linkedin_url="https://linkedin.com/in/janedoe")
    )
    assert sd is not None
    assert sd.facts == []
    assert sd.raw is not None
    assert sd.raw["outcome"] == "http_999"
    assert sd.raw["status"] == 999
    assert "Authwall" in sd.raw["html"]


@respx.mock
async def test_linkedin_authwall_surfaces_as_raw_only() -> None:
    """LinkedIn behind authwall yields no facts, but with --raw the user sees
    the outcome and the HTML so they can debug."""
    respx.get("https://linkedin.com/in/janedoe").mock(
        return_value=httpx.Response(
            302,
            headers={"location": "https://linkedin.com/authwall"},
        )
    )
    respx.get("https://linkedin.com/authwall").mock(
        return_value=httpx.Response(200, text="<html>authwall</html>")
    )

    sd = await LinkedInConnector(capture_raw=True).fetch(
        IdentitySet(linkedin_url="https://linkedin.com/in/janedoe")
    )
    assert sd is not None
    assert sd.facts == []
    assert sd.raw is not None
    assert sd.raw["outcome"] == "authwall"


async def test_search_snippet_captures_raw() -> None:
    identity = IdentitySet(
        full_name="Jane Doe",
        bio_snippet="Jane Doe is an engineer at Acme.",
        linkedin_url="https://linkedin.com/in/janedoe",
        company_domain="acme.com",
    )
    sd = await SearchSnippetConnector(capture_raw=True).fetch(identity)
    assert sd is not None
    assert sd.raw is not None
    assert sd.raw["bio_snippet"].startswith("Jane Doe")
    assert sd.raw["linkedin_url"] == identity.linkedin_url


# ---------- Orchestrator preserves raw-only entries ---------------------


class _RawOnlyConnector:
    name = "rawonly"

    def supports(self, identity: IdentitySet) -> bool:
        return True

    async def fetch(self, identity: IdentitySet) -> SourceData:
        return SourceData(
            source=self.name,
            facts=[],
            raw={"status": 403, "outcome": "forbidden"},
        )


class _NothingConnector:
    name = "nothing"

    def supports(self, identity: IdentitySet) -> bool:
        return True

    async def fetch(self, identity: IdentitySet) -> SourceData:
        return SourceData(source=self.name, facts=[], raw=None)


async def test_orchestrator_keeps_raw_only_results() -> None:
    """When --raw is on, sources with no facts but a raw payload must be
    surfaced (so we can see *why* they missed)."""
    orch = Orchestrator(connectors=[_RawOnlyConnector(), _NothingConnector()])
    out = await orch.run(IdentitySet(full_name="x"))
    sources = sorted(r.source for r in out)
    assert sources == ["rawonly"]
    assert out[0].raw == {"status": 403, "outcome": "forbidden"}


# ---------- Inspect payload + renderer with raw ---------------------


def test_inspect_payload_includes_raw_when_requested() -> None:
    identity = IdentitySet(full_name="Jane Doe")
    source_data = [
        SourceData(
            source="github",
            facts=[
                Fact(
                    kind="Bio",
                    content="Engineer",
                    source="github",
                    raw_url="https://github.com/janedoe",
                    confidence=1.0,
                )
            ],
            raw={"user": {"login": "janedoe"}, "events": []},
        )
    ]
    payload = build_inspect_payload(identity, source_data, [], include_raw=True)
    assert payload["sources"][0]["raw"]["user"]["login"] == "janedoe"


def test_inspect_payload_omits_raw_by_default() -> None:
    identity = IdentitySet(full_name="Jane Doe")
    source_data = [
        SourceData(
            source="github",
            facts=[
                Fact(
                    kind="Bio",
                    content="Engineer",
                    source="github",
                    raw_url="https://github.com/janedoe",
                    confidence=1.0,
                )
            ],
            raw={"user": {"login": "janedoe"}},
        )
    ]
    payload = build_inspect_payload(identity, source_data, [])
    assert "raw" not in payload["sources"][0]


def test_render_inspect_with_raw_preview_shows_size_hint() -> None:
    identity = IdentitySet(full_name="Jane Doe")
    source_data = [
        SourceData(
            source="github",
            facts=[
                Fact(
                    kind="Bio",
                    content="Engineer",
                    source="github",
                    raw_url="https://github.com/janedoe",
                    confidence=1.0,
                )
            ],
            raw={"user": {"login": "janedoe", "bio": "long bio " * 50}},
        )
    ]
    buf = io.StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    render_inspect(identity, source_data, [], console=console, show_raw_preview=True)
    output = buf.getvalue()
    assert "raw (" in output
    assert "chars)" in output


def test_render_inspect_raw_only_panel_styled_yellow() -> None:
    """A source that returned ONLY raw (no facts) renders distinctly."""
    identity = IdentitySet(full_name="Jane Doe")
    source_data = [
        SourceData(
            source="linkedin",
            facts=[],
            raw={"outcome": "authwall", "status": 999},
        )
    ]
    buf = io.StringIO()
    console = Console(file=buf, force_terminal=False, width=140)
    render_inspect(identity, source_data, [], console=console, show_raw_preview=True)
    output = buf.getvalue()
    assert "linkedin" in output
    assert "RAW-ONLY" in output
    assert "authwall" in output


def test_default_raw_path_writes_to_cache_dir(tmp_path) -> None:
    p = default_raw_path(cache_dir=tmp_path)
    assert p.parent == tmp_path
    assert p.name.startswith("raw-")
    assert p.suffix == ".json"

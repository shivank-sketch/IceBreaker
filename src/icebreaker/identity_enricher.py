"""Augment an IdentitySet by auto-discovering missing handles.

GitHub username via api.github.com/search/users (no API key needed).
LinkedIn URL and Twitter/X handle via the web_search module (Tavily / Brave).
These run in parallel before the orchestrator fans out, so connectors that
gate on those fields become useful even when the user only gave a name.
"""

import asyncio
import os
import re
from urllib.parse import urlparse

import httpx

from . import web_search
from .models import IdentitySet

_GH_SEARCH = "https://api.github.com/search/users"
_LINKEDIN_RE = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+")
_TWITTER_RE = re.compile(r"https?://(?:twitter\.com|x\.com)/([A-Za-z0-9_]{1,15})(?:[/?#]|$)")
_TWITTER_RESERVED = {"i", "home", "explore", "search", "compose", "messages", "notifications", "settings"}


class IdentityEnricher:
    def __init__(self, github_token: str | None = None) -> None:
        self.github_token = github_token

    async def enrich(self, identity: IdentitySet) -> IdentitySet:
        if not identity.full_name:
            return identity

        gh_task = (
            asyncio.create_task(
                _discover_github(identity.full_name, identity.company, self.github_token)
            )
            if not identity.github_username
            else None
        )

        ws_configured = web_search.is_configured()

        li_task = (
            asyncio.create_task(_discover_linkedin_url(identity.full_name, identity.company))
            if (not identity.linkedin_url and ws_configured)
            else None
        )

        tw_task = (
            asyncio.create_task(_discover_twitter_handle(identity.full_name, identity.company))
            if (not identity.twitter_handle and ws_configured)
            else None
        )

        tasks = [t for t in (gh_task, li_task, tw_task) if t is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        if gh_task and gh_task.done() and not gh_task.exception():
            r = gh_task.result()
            if r:
                identity.github_username = r
        if li_task and li_task.done() and not li_task.exception():
            r = li_task.result()
            if r:
                identity.linkedin_url = r
        if tw_task and tw_task.done() and not tw_task.exception():
            r = tw_task.result()
            if r:
                identity.twitter_handle = r

        return identity


async def _discover_github(
    full_name: str, company: str | None, token: str | None
) -> str | None:
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    query = f'"{full_name}" in:fullname'
    if company:
        query += f' "{company}"'

    try:
        async with httpx.AsyncClient(timeout=5.0, headers=headers) as client:
            resp = await client.get(
                _GH_SEARCH, params={"q": query, "per_page": "5", "sort": "followers"}
            )
            if resp.status_code != 200:
                return None
            items = resp.json().get("items") or []
            if not items:
                return None

            best = items[0]
            user_resp = await client.get(best.get("url"))
            if user_resp.status_code != 200:
                return None
            user = user_resp.json()
            followers = user.get("followers") or 0
            if followers < 30:
                return None
            return user.get("login")
    except httpx.HTTPError:
        return None


async def _discover_linkedin_url(full_name: str, company: str | None) -> str | None:
    parts = [f'"{full_name}"']
    if company:
        parts.append(f'"{company}"')
    query = "site:linkedin.com/in " + " ".join(parts)

    try:
        results = await web_search.search(query, max_results=5)
    except (web_search.WebSearchConfigError, httpx.HTTPError):
        return None

    for r in results:
        m = _LINKEDIN_RE.search(r.url)
        if m:
            return m.group(0)
        m = _LINKEDIN_RE.search(r.snippet or "")
        if m:
            return m.group(0)
    return None


async def _discover_twitter_handle(full_name: str, company: str | None) -> str | None:
    parts = [f'"{full_name}"']
    if company:
        parts.append(f'"{company}"')
    query = "(site:x.com OR site:twitter.com) " + " ".join(parts)

    try:
        results = await web_search.search(query, max_results=8)
    except (web_search.WebSearchConfigError, httpx.HTTPError):
        return None

    name_tokens = [t.lower() for t in full_name.split() if len(t) >= 3]
    if not name_tokens:
        return None

    for r in results:
        m = _TWITTER_RE.search(r.url + " ")
        if not m:
            continue
        handle = m.group(1)
        if handle.lower() in _TWITTER_RESERVED:
            continue
        handle_low = handle.lower()
        if any(tok in handle_low for tok in name_tokens):
            return handle
    return None


def github_token_from_env() -> str | None:
    return os.environ.get("GITHUB_TOKEN") or None

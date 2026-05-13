"""Provider-agnostic web search.

This is the same approach LLM products use under the hood: a real Search API
with an API key, returning clean JSON. Programmatic scraping of search-engine
HTML pages (Google/Bing/DDG) is blocked nowadays; the API path is what works.

Configure via environment variables:

  WEB_SEARCH_PROVIDER  one of: tavily, brave
                       (if unset: auto-detect by which *_API_KEY is present)

  TAVILY_API_KEY       free, no credit card -- tavily.com
  BRAVE_API_KEY        free 2K/month, requires CC verification -- api-dashboard.search.brave.com
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass

import httpx

from .cache import Cache, get_default_cache

# Search results for "who is X at Y" don't churn minute-to-minute. A day is
# long enough to absorb most retry/iteration loops cheaply, short enough that
# breaking news / job changes still surface on the next-day re-run.
_SEARCH_CACHE_TTL_SECONDS = 24 * 60 * 60

PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "tavily": {
        "endpoint": "https://api.tavily.com/search",
        "env_key": "TAVILY_API_KEY",
    },
    "brave": {
        "endpoint": "https://api.search.brave.com/res/v1/web/search",
        "env_key": "BRAVE_API_KEY",
    },
}

_AUTO_DETECT_ORDER = ["tavily", "brave"]


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str


class WebSearchConfigError(RuntimeError):
    pass


def is_configured() -> bool:
    try:
        _resolve()
        return True
    except WebSearchConfigError:
        return False


def provider_name() -> str:
    try:
        name, _, _ = _resolve()
        return name
    except WebSearchConfigError:
        return "(unconfigured)"


async def search(
    query: str, max_results: int = 5, *, cache: Cache | None = None
) -> list[SearchResult]:
    name, endpoint, api_key = _resolve()
    cache = cache if cache is not None else get_default_cache()
    cache_key = f"web_search:{name}:{max_results}:{query}"
    cached = cache.get(cache_key)
    if isinstance(cached, list):
        return [
            SearchResult(
                title=r.get("title", ""),
                url=r.get("url", ""),
                snippet=r.get("snippet", ""),
            )
            for r in cached
            if isinstance(r, dict)
        ]

    if name == "tavily":
        results = await _tavily(endpoint, api_key, query, max_results)
    elif name == "brave":
        results = await _brave(endpoint, api_key, query, max_results)
    else:
        raise WebSearchConfigError(f"Unknown provider: {name}")

    cache.set(
        cache_key, [asdict(r) for r in results], ttl_seconds=_SEARCH_CACHE_TTL_SECONDS
    )
    return results


def _resolve() -> tuple[str, str, str]:
    explicit = (os.environ.get("WEB_SEARCH_PROVIDER") or "").strip().lower()
    if explicit:
        if explicit not in PROVIDER_PRESETS:
            raise WebSearchConfigError(
                f"WEB_SEARCH_PROVIDER={explicit!r} is not a known provider. "
                f"Pick one of: {', '.join(PROVIDER_PRESETS)}"
            )
        name = explicit
    else:
        name = _auto_detect()
        if name is None:
            raise WebSearchConfigError(
                "No web search provider configured. Set TAVILY_API_KEY (free, no CC, "
                "tavily.com) or BRAVE_API_KEY in .env."
            )

    preset = PROVIDER_PRESETS[name]
    api_key = os.environ.get(preset["env_key"])
    if not api_key:
        raise WebSearchConfigError(
            f"WEB_SEARCH_PROVIDER={name} but {preset['env_key']} is not set in .env."
        )
    return name, preset["endpoint"], api_key


def _auto_detect() -> str | None:
    for n in _AUTO_DETECT_ORDER:
        if os.environ.get(PROVIDER_PRESETS[n]["env_key"]):
            return n
    return None


async def _tavily(
    endpoint: str, api_key: str, query: str, max_results: int
) -> list[SearchResult]:
    payload = {
        "query": query,
        "max_results": max_results,
        "search_depth": "basic",
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.post(endpoint, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()

    out: list[SearchResult] = []
    for r in data.get("results") or []:
        out.append(
            SearchResult(
                title=(r.get("title") or "").strip(),
                url=(r.get("url") or "").strip(),
                snippet=(r.get("content") or "").strip(),
            )
        )
    return out


async def _brave(
    endpoint: str, api_key: str, query: str, max_results: int
) -> list[SearchResult]:
    headers = {
        "X-Subscription-Token": api_key,
        "Accept": "application/json",
    }
    params = {"q": query, "count": str(max_results)}
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.get(endpoint, params=params, headers=headers)
        resp.raise_for_status()
        data = resp.json()

    out: list[SearchResult] = []
    for r in (data.get("web") or {}).get("results") or []:
        out.append(
            SearchResult(
                title=(r.get("title") or "").strip(),
                url=(r.get("url") or "").strip(),
                snippet=(r.get("description") or "").strip(),
            )
        )
    return out

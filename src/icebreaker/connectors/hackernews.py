from datetime import datetime

import httpx

from ..models import Fact, IdentitySet, SourceData

_API = "https://hn.algolia.com/api/v1/search"


class HackerNewsConnector:
    name = "hackernews"

    def __init__(self, capture_raw: bool = False) -> None:
        self.capture_raw = capture_raw

    def supports(self, identity: IdentitySet) -> bool:
        return bool(identity.full_name)

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        name = identity.full_name
        if not name:
            return None

        if identity.company:
            query = f'"{name}" "{identity.company}"'
        else:
            query = f'"{name}"'
        params = {"query": query, "tags": "story", "hitsPerPage": "10"}

        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get(_API, params=params)
            resp.raise_for_status()
            data = resp.json()

        facts: list[Fact] = []
        for hit in data.get("hits", []):
            title = hit.get("title")
            if not title:
                continue
            points = hit.get("points") or 0
            if points < 5:
                continue
            url = hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
            created = hit.get("created_at")
            facts.append(
                Fact(
                    kind="Mention",
                    content=f"HN ({points} pts): {title}",
                    source=self.name,
                    raw_url=url,
                    date=_parse_iso(created),
                    confidence=min(1.0, 0.5 + points / 200),
                )
            )
            if len(facts) >= 3:
                break

        raw = None
        if self.capture_raw:
            raw = {
                "endpoint": _API,
                "query": query,
                "params": params,
                "response": data,
            }
        if not facts and not raw:
            return None
        return SourceData(source=self.name, facts=facts, raw=raw)


def _parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None

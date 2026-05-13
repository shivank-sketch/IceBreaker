import asyncio
import html
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus
from xml.etree import ElementTree as ET

import httpx

from ..models import Fact, IdentitySet, SourceData

_RSS = "https://news.google.com/rss/search"
_MAX_AGE_DAYS = 365


class GoogleNewsConnector:
    name = "googlenews"

    def __init__(self, capture_raw: bool = False) -> None:
        self.capture_raw = capture_raw

    def supports(self, identity: IdentitySet) -> bool:
        return bool(identity.full_name)

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        name = identity.full_name
        if not name:
            return None

        if identity.company:
            q = quote_plus(f'"{name}" "{identity.company}" when:90d')
        else:
            q = quote_plus(f'"{name}" when:90d')
        url = f"{_RSS}?q={q}&hl=en-US&gl=US&ceid=US:en"

        async with httpx.AsyncClient(
            timeout=6.0, follow_redirects=True, headers={"User-Agent": "icebreaker/0.0.1"}
        ) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            xml = resp.text

            try:
                root = ET.fromstring(xml)
            except ET.ParseError:
                return None

            cutoff = datetime.now(timezone.utc) - timedelta(days=_MAX_AGE_DAYS)
            name_terms = _name_terms(name)
            candidates: list[tuple[str, str, str | None, datetime | None]] = []
            for item in root.findall("./channel/item"):
                title = html.unescape((item.findtext("title") or "").strip())
                link = (item.findtext("link") or "").strip()
                pub = item.findtext("pubDate")
                source_name = html.unescape((item.findtext("source") or "").strip())
                if not title or not link:
                    continue

                title_lower = title.lower()
                if not any(term in title_lower for term in name_terms):
                    continue

                date = _parse_rfc822(pub)
                if date and date < cutoff:
                    continue

                candidates.append((title, link, source_name, date))
                if len(candidates) >= 5:
                    break

            if not candidates:
                return None

            resolved_urls = await asyncio.gather(
                *(_resolve_redirect(client, link) for _, link, _, _ in candidates),
                return_exceptions=True,
            )

        facts: list[Fact] = []
        for (title, original, source_name, date), resolved in zip(candidates, resolved_urls):
            final_url = resolved if isinstance(resolved, str) and resolved else original
            display = f"{source_name}: {title}" if source_name else title
            facts.append(
                Fact(
                    kind="Mention",
                    content=display[:200],
                    source=self.name,
                    raw_url=final_url,
                    date=date,
                    confidence=0.7,
                )
            )

        raw = None
        if self.capture_raw:
            raw = {
                "feed_url": url,
                "rss_xml": xml,
                "candidates": [
                    {
                        "title": t,
                        "link": link,
                        "source": src,
                        "date": d.isoformat() if d else None,
                    }
                    for (t, link, src, d) in candidates
                ],
            }
        if not facts and not raw:
            return None
        return SourceData(source=self.name, facts=facts, raw=raw)


def _name_terms(full_name: str) -> list[str]:
    parts = [p.strip().lower() for p in full_name.split() if len(p.strip()) >= 3]
    if len(parts) >= 2:
        return [parts[-1], full_name.lower()]
    return [full_name.lower()] if full_name else []


def _parse_rfc822(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return parsedate_to_datetime(s)
    except (TypeError, ValueError):
        return None


async def _resolve_redirect(client: httpx.AsyncClient, url: str) -> str | None:
    try:
        resp = await client.head(url, timeout=3.0)
        final = str(resp.url)
        if "news.google.com" not in final:
            return final
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("location")
            if loc and "news.google.com" not in loc:
                return loc
    except httpx.HTTPError:
        return None
    return None

"""LinkedIn public-preview connector (no login, no browser).

LinkedIn renders an SEO-friendly preview of profile pages with og:* meta tags
that include name + headline + a short description. That's enough to seed the
briefing for most prospects. Deeper fields (About, full experience, activity)
require login -- handled separately by linkedin_browser.py if you want them.
"""

import html
import re

import httpx

from ..models import Fact, IdentitySet, SourceData

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}

_META_RE = re.compile(
    r'<meta\s+[^>]*?(?:name|property)\s*=\s*["\'](?P<key>[^"\']+)["\'][^>]*?'
    r'content\s*=\s*["\'](?P<val>[^"\']*)["\']',
    re.IGNORECASE,
)


class LinkedInConnector:
    name = "linkedin"

    def supports(self, identity: IdentitySet) -> bool:
        return bool(identity.linkedin_url)

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        url = identity.linkedin_url
        if not url:
            return None

        try:
            async with httpx.AsyncClient(
                timeout=8.0, headers=_HEADERS, follow_redirects=True
            ) as client:
                resp = await client.get(url)
                if resp.status_code >= 400:
                    return None
                body = resp.text
        except httpx.HTTPError:
            return None

        if "authwall" in str(resp.url).lower():
            return None

        meta = _collect_meta(body)
        og_title = meta.get("og:title") or meta.get("twitter:title")
        og_desc = (
            meta.get("og:description")
            or meta.get("twitter:description")
            or meta.get("description")
        )

        facts: list[Fact] = []
        if og_title:
            cleaned_title = _clean(og_title)
            cleaned_title = re.sub(r"\s*\|\s*LinkedIn\s*$", "", cleaned_title)
            if cleaned_title:
                facts.append(
                    Fact(
                        kind="Role",
                        content=f"LinkedIn: {cleaned_title}",
                        source=self.name,
                        raw_url=str(resp.url),
                        confidence=0.95,
                    )
                )

        if og_desc:
            cleaned_desc = _clean(og_desc)
            if _looks_useful(cleaned_desc):
                facts.append(
                    Fact(
                        kind="Bio",
                        content=f"LinkedIn preview: {cleaned_desc[:300]}",
                        source=self.name,
                        raw_url=str(resp.url),
                        confidence=0.7,
                    )
                )

        return SourceData(source=self.name, facts=facts, raw=None) if facts else None


def _collect_meta(body: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _META_RE.finditer(body):
        key = m.group("key").lower()
        if key not in out:
            out[key] = m.group("val")
    return out


def _clean(s: str) -> str:
    s = html.unescape(s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


_FILLER_TERMS = (
    "dynamically communicate",
    "proactively envisioned",
    "credibly innovate",
    "synergistically",
    "lorem ipsum",
)


def _looks_useful(text: str) -> bool:
    if not text or len(text) < 20:
        return False
    low = text.lower()
    if any(term in low for term in _FILLER_TERMS):
        return False
    return True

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

    def __init__(self, capture_raw: bool = False) -> None:
        self.capture_raw = capture_raw

    def supports(self, identity: IdentitySet) -> bool:
        return bool(identity.linkedin_url)

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        url = identity.linkedin_url
        if not url:
            return None

        status: int | None = None
        final_url: str | None = None
        body: str | None = None
        try:
            async with httpx.AsyncClient(
                timeout=8.0, headers=_HEADERS, follow_redirects=True
            ) as client:
                resp = await client.get(url)
                status = resp.status_code
                final_url = str(resp.url)
                # Capture the body even on error -- LinkedIn's 999 page has
                # explanatory text ("Authwall", rate-limit messages) that
                # helps debugging. Keep capped to avoid blowing up raw dumps.
                try:
                    body = resp.text
                except Exception:
                    body = None
                if status >= 400:
                    return _maybe_raw_only_li(
                        self.capture_raw,
                        url,
                        status,
                        final_url,
                        body,
                        None,
                        f"http_{status}",
                    )
        except httpx.HTTPError as e:
            return _maybe_raw_only_li(
                self.capture_raw,
                url,
                status,
                final_url,
                None,
                None,
                f"http_exception:{type(e).__name__}",
            )

        if "authwall" in (final_url or "").lower():
            return _maybe_raw_only_li(
                self.capture_raw, url, status, final_url, body, None, "authwall"
            )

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
                        raw_url=final_url or url,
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
                        raw_url=final_url or url,
                        confidence=0.7,
                    )
                )

        raw: dict | None = None
        if self.capture_raw:
            raw = {
                "url": url,
                "final_url": final_url,
                "status": status,
                "meta": meta,
                "html": body,
                "outcome": "ok",
            }
        if not facts and not raw:
            return None
        return SourceData(source=self.name, facts=facts, raw=raw)


def _maybe_raw_only_li(
    capture: bool,
    url: str,
    status: int | None,
    final_url: str | None,
    body: str | None,
    meta: dict | None,
    outcome: str,
) -> "SourceData | None":
    if not capture:
        return None
    return SourceData(
        source=LinkedInConnector.name,
        facts=[],
        raw={
            "url": url,
            "final_url": final_url,
            "status": status,
            "html": body,
            "meta": meta,
            "outcome": outcome,
        },
    )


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

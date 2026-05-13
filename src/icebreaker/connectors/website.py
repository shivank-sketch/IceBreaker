"""Company website connector.

Reads the prospect's company site as text, not just meta tags. Walks a small
set of high-signal paths (/, /about, /team, /blog) and uses trafilatura to
extract the article body of each. That gives the dossier paragraphs of real
context (what the company actually does, who works there, what they ship)
instead of the SEO-friendly one-liner from <meta description>.

Identity.company_domain is resolved upstream by IdentityEnricher (email,
web search, or slug fallback) and confirmed by HITL, so this connector is
a pure consumer.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

import httpx
import trafilatura

from ..models import Fact, IdentitySet, SourceData

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
}

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_META_RE = re.compile(
    r'<meta\s+[^>]*?(?:name|property)\s*=\s*["\'](?P<key>[^"\']+)["\'][^>]*?'
    r'content\s*=\s*["\'](?P<val>[^"\']*)["\']',
    re.IGNORECASE,
)

# Paths we try on the company site. /  always; the rest opportunistically.
# Ordered by signal-value-per-byte.
_EXTRA_PATHS = ("/about", "/about-us", "/team", "/company", "/blog")

# How much extracted text to keep per page. Enough to seed a dossier paragraph
# without bloating the LLM prompt.
_MAX_BODY_CHARS = 1200


@dataclass
class _PageResult:
    path: str
    final_url: str
    status: int | None
    html: str | None
    body_text: str | None
    outcome: str  # "ok", "http_404", "http_exception:...", "skipped"


class CompanyWebsiteConnector:
    name = "website"

    def __init__(self, capture_raw: bool = False) -> None:
        self.capture_raw = capture_raw

    def supports(self, identity: IdentitySet) -> bool:
        return bool(identity.company_domain)

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        domain = identity.company_domain
        if not domain:
            return None
        domain = _normalize_domain(domain)
        if not domain:
            return None

        async with httpx.AsyncClient(
            timeout=5.0, headers=_HEADERS, follow_redirects=True
        ) as client:
            root = await _fetch_path(client, domain, "/")
            # Only try sub-paths if root succeeded -- otherwise the domain
            # is dead and probing more paths just wastes time.
            extras: list[_PageResult] = []
            if root.status and 200 <= root.status < 400 and root.html:
                results = await asyncio.gather(
                    *(_fetch_path(client, domain, p) for p in _EXTRA_PATHS),
                    return_exceptions=True,
                )
                extras = [r for r in results if isinstance(r, _PageResult)]

        all_pages = [root] + extras
        facts = _build_facts(all_pages, source=self.name)
        raw = _build_raw(all_pages) if self.capture_raw else None

        if not facts and not raw:
            return None
        return SourceData(source=self.name, facts=facts, raw=raw)


async def _fetch_path(
    client: httpx.AsyncClient, domain: str, path: str
) -> _PageResult:
    url = f"https://{domain}{path}"
    try:
        resp = await client.get(url)
    except httpx.HTTPError as e:
        return _PageResult(
            path=path,
            final_url=url,
            status=None,
            html=None,
            body_text=None,
            outcome=f"http_exception:{type(e).__name__}",
        )

    final_url = str(resp.url)
    status = resp.status_code
    if status >= 400:
        return _PageResult(
            path=path,
            final_url=final_url,
            status=status,
            html=None,
            body_text=None,
            outcome=f"http_{status}",
        )

    try:
        html = resp.text
    except Exception:
        html = None

    body_text = _extract_body(html) if html else None
    return _PageResult(
        path=path,
        final_url=final_url,
        status=status,
        html=html,
        body_text=body_text,
        outcome="ok",
    )


def _extract_body(html: str) -> str | None:
    """Run trafilatura on raw HTML and clamp to _MAX_BODY_CHARS."""
    if not html:
        return None
    try:
        text = trafilatura.extract(
            html,
            include_comments=False,
            include_tables=False,
            no_fallback=False,
            favor_recall=False,
        )
    except Exception:
        return None
    if not text:
        return None
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) <= _MAX_BODY_CHARS:
        return text
    return text[:_MAX_BODY_CHARS].rsplit(" ", 1)[0] + "…"


def _build_facts(pages: list[_PageResult], *, source: str) -> list[Fact]:
    """Turn page extractions into Topic facts.

    Priorities:
      - homepage body (trafilatura) at high confidence
      - sub-page bodies (about/team/blog) at slightly lower confidence
      - if NO body text extracted anywhere, fall back to <meta description>
        or <title> from the homepage so we still emit something
    """
    facts: list[Fact] = []
    root = pages[0] if pages else None

    if root and root.body_text:
        facts.append(
            Fact(
                kind="Topic",
                content=f"Company site (homepage): {root.body_text}",
                source=source,
                raw_url=root.final_url,
                confidence=0.85,
            )
        )

    for page in pages[1:]:
        if page.outcome != "ok" or not page.body_text:
            continue
        label = page.path.lstrip("/").replace("-", " ") or "page"
        facts.append(
            Fact(
                kind="Topic",
                content=f"Company site ({label}): {page.body_text}",
                source=source,
                raw_url=page.final_url,
                confidence=0.78,
            )
        )

    if facts:
        return facts

    # Fallback: no trafilatura body anywhere. Use meta description / title
    # from the root page so we at least emit *something*.
    if root and root.html:
        description = _extract_description(root.html)
        title = _extract_title(root.html)
        if description:
            facts.append(
                Fact(
                    kind="Topic",
                    content=f"Company site says: {description[:300]}",
                    source=source,
                    raw_url=root.final_url,
                    confidence=0.6,
                )
            )
        elif title:
            facts.append(
                Fact(
                    kind="Topic",
                    content=f"Company site title: {title[:200]}",
                    source=source,
                    raw_url=root.final_url,
                    confidence=0.5,
                )
            )
    return facts


def _build_raw(pages: list[_PageResult]) -> dict:
    return {
        "pages": [
            {
                "path": p.path,
                "final_url": p.final_url,
                "status": p.status,
                "outcome": p.outcome,
                "has_body": bool(p.body_text),
                "body_chars": len(p.body_text or ""),
                "body_text": p.body_text,
                "html": p.html,
            }
            for p in pages
        ]
    }


def _normalize_domain(value: str) -> str | None:
    s = value.strip().lower()
    if not s:
        return None
    s = re.sub(r"^https?://", "", s)
    s = s.split("/", 1)[0]
    if s.startswith("www."):
        s = s[4:]
    return s or None


def _extract_title(html: str) -> str | None:
    m = _TITLE_RE.search(html)
    if not m:
        return None
    return _clean(m.group(1))


def _extract_description(html: str) -> str | None:
    candidates: dict[str, str] = {}
    for m in _META_RE.finditer(html):
        key = m.group("key").lower()
        val = m.group("val").strip()
        if not val:
            continue
        if key in ("description", "og:description", "twitter:description"):
            candidates[key] = _clean(val)
    return (
        candidates.get("og:description")
        or candidates.get("description")
        or candidates.get("twitter:description")
    )


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()

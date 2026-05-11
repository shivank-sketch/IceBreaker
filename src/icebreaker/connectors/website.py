import re

import httpx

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


class CompanyWebsiteConnector:
    name = "website"

    def supports(self, identity: IdentitySet) -> bool:
        return bool(_candidate_domain(identity))

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        domain = _candidate_domain(identity)
        if not domain:
            return None

        url = f"https://{domain}/"
        try:
            async with httpx.AsyncClient(
                timeout=5.0, headers=_HEADERS, follow_redirects=True
            ) as client:
                resp = await client.get(url)
                if resp.status_code >= 400:
                    return None
                html = resp.text
        except httpx.HTTPError:
            return None

        title = _extract_title(html)
        description = _extract_description(html)
        if not title and not description:
            return None

        facts: list[Fact] = []
        if description:
            facts.append(
                Fact(
                    kind="Topic",
                    content=f"Company site says: {description[:300]}",
                    source=self.name,
                    raw_url=str(resp.url),
                    confidence=0.75,
                )
            )
        elif title:
            facts.append(
                Fact(
                    kind="Topic",
                    content=f"Company site title: {title[:200]}",
                    source=self.name,
                    raw_url=str(resp.url),
                    confidence=0.55,
                )
            )

        return SourceData(source=self.name, facts=facts, raw=None) if facts else None


def _candidate_domain(identity: IdentitySet) -> str | None:
    if identity.email and "@" in identity.email:
        d = identity.email.split("@", 1)[1].strip().lower()
        if "." in d and d not in _PERSONAL_DOMAINS:
            return d
    if identity.company:
        slug = re.sub(r"[^a-z0-9]", "", identity.company.lower())
        slug = re.sub(r"(inc|llc|ltd|corp|gmbh|co)$", "", slug)
        if slug:
            return f"{slug}.com"
    return None


_PERSONAL_DOMAINS = {
    "gmail.com",
    "yahoo.com",
    "outlook.com",
    "hotmail.com",
    "icloud.com",
    "proton.me",
    "protonmail.com",
}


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

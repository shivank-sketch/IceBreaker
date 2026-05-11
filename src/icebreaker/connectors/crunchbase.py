import json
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

_JSON_LD_RE = re.compile(
    r'<script\s+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_META_DESC_RE = re.compile(
    r'<meta\s+[^>]*?property\s*=\s*["\']og:description["\'][^>]*?'
    r'content\s*=\s*["\']([^"\']+)["\']',
    re.IGNORECASE,
)


class CrunchbaseConnector:
    name = "crunchbase"

    def supports(self, identity: IdentitySet) -> bool:
        return bool(identity.company)

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        slug = _slug(identity.company or "")
        if not slug:
            return None
        url = f"https://www.crunchbase.com/organization/{slug}"

        try:
            async with httpx.AsyncClient(
                timeout=5.0, headers=_HEADERS, follow_redirects=True
            ) as client:
                resp = await client.get(url)
                if resp.status_code != 200:
                    return None
                html = resp.text
        except httpx.HTTPError:
            return None

        if "captcha" in html.lower()[:5000] or "challenge-platform" in html.lower()[:5000]:
            return None

        facts: list[Fact] = []

        ld = _extract_jsonld_org(html)
        if ld:
            name = ld.get("name") or identity.company
            description = (ld.get("description") or "").strip()
            founded = ld.get("foundingDate")
            bits: list[str] = []
            if name:
                bits.append(name)
            if founded:
                bits.append(f"founded {founded}")
            if description:
                bits.append(description)
            content = " - ".join(bits)
            if content:
                facts.append(
                    Fact(
                        kind="Topic",
                        content=f"Crunchbase: {content[:350]}",
                        source=self.name,
                        raw_url=url,
                        confidence=0.7,
                    )
                )

        if not facts:
            m = _META_DESC_RE.search(html)
            if m:
                desc = m.group(1).strip()
                if desc:
                    facts.append(
                        Fact(
                            kind="Topic",
                            content=f"Crunchbase: {desc[:300]}",
                            source=self.name,
                            raw_url=url,
                            confidence=0.6,
                        )
                    )

        return SourceData(source=self.name, facts=facts, raw=None) if facts else None


def _slug(company: str) -> str:
    s = company.lower().strip()
    s = re.sub(r"[\.,]", "", s)
    s = re.sub(r"\s+(inc|llc|ltd|corp|gmbh|co)\.?$", "", s)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s


def _extract_jsonld_org(html: str) -> dict | None:
    for match in _JSON_LD_RE.finditer(html):
        raw = match.group(1).strip()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        candidates = data if isinstance(data, list) else [data]
        for entry in candidates:
            if not isinstance(entry, dict):
                continue
            etype = entry.get("@type")
            if etype in ("Organization", "Corporation") or (
                isinstance(etype, list) and any(t in etype for t in ("Organization", "Corporation"))
            ):
                return entry
    return None

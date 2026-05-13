"""Personal site connector.

Probes the prospect's personal URL (typically auto-discovered from their
GitHub ``blog`` field, or HITL-edited) and extracts the homepage body via
trafilatura. A personal blog or portfolio is usually higher-signal than
the company website for what an engineer specifically cares about — their
own writing reveals interests and projects beyond the day job.

Reuses ``website.py``'s extraction helpers so behaviour is consistent
with the company-site probe; this connector just adapts the labelling
and the identity attribute it consumes.
"""

from __future__ import annotations

import httpx

from ..models import Fact, IdentitySet, SourceData
from .website import _HEADERS, _extract_body, _extract_description, _extract_title


class PersonalSiteConnector:
    name = "personal_site"

    def __init__(self, capture_raw: bool = False) -> None:
        self.capture_raw = capture_raw

    def supports(self, identity: IdentitySet) -> bool:
        return bool(identity.personal_url)

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        url = (identity.personal_url or "").strip()
        if not url:
            return None

        status: int | None = None
        final_url: str | None = None
        html: str | None = None
        try:
            async with httpx.AsyncClient(
                timeout=5.0, headers=_HEADERS, follow_redirects=True
            ) as client:
                resp = await client.get(url)
                status = resp.status_code
                final_url = str(resp.url)
                if status >= 400:
                    return _maybe_raw_only(
                        self.capture_raw, url, status, final_url, None,
                        f"http_{status}",
                    )
                try:
                    html = resp.text
                except Exception:
                    html = None
        except httpx.HTTPError as e:
            return _maybe_raw_only(
                self.capture_raw, url, status, final_url, None,
                f"http_exception:{type(e).__name__}",
            )

        if not html:
            return _maybe_raw_only(
                self.capture_raw, url, status, final_url, None, "no_html"
            )

        facts: list[Fact] = []
        body = _extract_body(html)
        if body:
            facts.append(
                Fact(
                    kind="Topic",
                    content=f"Personal site: {body}",
                    source=self.name,
                    raw_url=final_url or url,
                    confidence=0.85,
                )
            )
        else:
            # Fallback chain: og:description, then <title>. Same shape as
            # CompanyWebsiteConnector's last-resort pass.
            description = _extract_description(html)
            title = _extract_title(html)
            if description:
                facts.append(
                    Fact(
                        kind="Topic",
                        content=f"Personal site says: {description[:300]}",
                        source=self.name,
                        raw_url=final_url or url,
                        confidence=0.6,
                    )
                )
            elif title:
                facts.append(
                    Fact(
                        kind="Topic",
                        content=f"Personal site title: {title[:200]}",
                        source=self.name,
                        raw_url=final_url or url,
                        confidence=0.5,
                    )
                )

        raw: dict | None = None
        if self.capture_raw:
            raw = {
                "url": url,
                "final_url": final_url,
                "status": status,
                "html": html,
                "outcome": "ok",
            }
        if not facts and not raw:
            return None
        return SourceData(source=self.name, facts=facts, raw=raw)


def _maybe_raw_only(
    capture: bool,
    url: str,
    status: int | None,
    final_url: str | None,
    html: str | None,
    outcome: str,
) -> SourceData | None:
    if not capture:
        return None
    return SourceData(
        source=PersonalSiteConnector.name,
        facts=[],
        raw={
            "url": url,
            "final_url": final_url,
            "status": status,
            "html": html,
            "outcome": outcome,
        },
    )

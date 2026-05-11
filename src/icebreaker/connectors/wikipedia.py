import httpx

from ..models import Fact, IdentitySet, SourceData

_SEARCH = "https://en.wikipedia.org/w/rest.php/v1/search/page"
_SUMMARY = "https://en.wikipedia.org/api/rest_v1/page/summary/{title}"
_HEADERS = {"User-Agent": "icebreaker/0.0.1 (sales briefing tool)"}


class WikipediaConnector:
    name = "wikipedia"

    def supports(self, identity: IdentitySet) -> bool:
        return bool(identity.full_name or identity.company)

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        facts: list[Fact] = []

        async with httpx.AsyncClient(timeout=6.0, headers=_HEADERS) as client:
            if identity.full_name:
                person_fact = await _lookup(
                    client,
                    query=identity.full_name,
                    fact_kind="Bio",
                    source=self.name,
                    context_terms=_terms(identity),
                )
                if person_fact:
                    facts.append(person_fact)

            if identity.company:
                company_fact = await _lookup(
                    client,
                    query=identity.company,
                    fact_kind="Topic",
                    source=self.name,
                    context_terms=None,
                )
                if company_fact:
                    facts.append(company_fact)

        return SourceData(source=self.name, facts=facts, raw=None) if facts else None


def _terms(identity: IdentitySet) -> list[str]:
    out: list[str] = []
    if identity.company:
        out.append(identity.company.lower())
    if identity.github_username:
        out.append(identity.github_username.lower())
    return out


async def _lookup(
    client: httpx.AsyncClient,
    query: str,
    fact_kind: str,
    source: str,
    context_terms: list[str] | None,
) -> Fact | None:
    try:
        sresp = await client.get(_SEARCH, params={"q": query, "limit": "5"})
        if sresp.status_code != 200:
            return None
        pages = sresp.json().get("pages", [])
    except (httpx.HTTPError, ValueError):
        return None

    for page in pages:
        title = page.get("title")
        if not title:
            continue
        try:
            r = await client.get(_SUMMARY.format(title=title.replace(" ", "_")))
        except httpx.HTTPError:
            continue
        if r.status_code != 200:
            continue
        data = r.json()
        if data.get("type") == "disambiguation":
            continue
        extract = (data.get("extract") or "").strip()
        if not extract:
            continue

        if context_terms:
            haystack = (extract + " " + (data.get("description") or "")).lower()
            if not any(term in haystack for term in context_terms):
                continue

        url = (data.get("content_urls") or {}).get("desktop", {}).get("page") or ""
        return Fact(
            kind=fact_kind,
            content=extract[:400],
            source=source,
            raw_url=url or f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}",
            confidence=0.85,
        )
    return None

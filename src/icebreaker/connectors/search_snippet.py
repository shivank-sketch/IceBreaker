"""Surface the unified web-search excerpt as a citable fact.

Provenance honesty: IdentityEnricher ran one web search (Tavily/Brave) to
discover LinkedIn URL + Twitter handle + bio snippet. The snippet is rich
data, but it came from the SAME search that resolved the identity -- it is
NOT an independent confirmation. We expose it as a citable Fact (so the
summarizer can cite something) but with these honesty controls:

  - source = "web_search" (was "search") -- makes the SERP origin obvious
    in the rendered citation, not a separate-source-like label.
  - confidence = 0.55 -- below the aggregator's 0.9 flag threshold, so the
    aggregator will set flagged=True on this Bio fact when no other source
    confirms it. The dossier prompt then treats it as unconfirmed instead
    of asserting it as ground truth.
"""

from ..models import Fact, IdentitySet, SourceData


class SearchSnippetConnector:
    name = "web_search"

    def __init__(self, capture_raw: bool = False) -> None:
        self.capture_raw = capture_raw

    def supports(self, identity: IdentitySet) -> bool:
        return bool(identity.bio_snippet)

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        snippet = (identity.bio_snippet or "").strip()
        if not snippet:
            return None

        citation = (
            identity.linkedin_url
            or (f"https://{identity.company_domain}/" if identity.company_domain else "")
            or "https://www.google.com/search"
        )

        raw: dict | None = None
        if self.capture_raw:
            raw = {
                "bio_snippet": snippet,
                "citation": citation,
                "linkedin_url": identity.linkedin_url,
                "company_domain": identity.company_domain,
            }

        return SourceData(
            source=self.name,
            facts=[
                Fact(
                    kind="Bio",
                    content=f"Web search excerpt: {snippet[:400]}",
                    source=self.name,
                    raw_url=citation,
                    confidence=0.55,
                )
            ],
            raw=raw,
        )

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal


RelationshipKind = Literal["cold", "warm-intro", "met-once", "existing", "unknown"]
ToneKind = Literal["casual", "professional", "formal", "unknown"]


@dataclass
class Scenario:
    """Structured outreach context.

    `raw` is the original free-text scenario from the user prompt -- always
    preserved so the LLM can fall back on it if structured fields miss
    something. The structured fields steer opener archetypes:
      - relationship='met-once' + event_context -> openers callback the event
      - relationship='cold' -> grounded-in-public-fact openers
      - tone='formal' vs 'casual' shifts diction
    """
    raw: str | None = None
    event_context: str | None = None
    mutual_context: str | None = None
    pitching: str | None = None
    relationship: RelationshipKind = "unknown"
    tone: ToneKind = "unknown"


@dataclass
class ProspectInput:
    email: str | None = None
    full_name: str | None = None
    company: str | None = None
    linkedin_url: str | None = None
    twitter_handle: str | None = None
    github_username: str | None = None
    domain: str | None = None
    scenario: Scenario | None = None


@dataclass
class IdentitySet:
    linkedin_url: str | None = None
    email: str | None = None
    full_name: str | None = None
    company: str | None = None
    company_domain: str | None = None
    github_username: str | None = None
    twitter_handle: str | None = None
    bio_snippet: str | None = None
    # Personal site / blog (e.g. patio11.com). Distinct from company_domain.
    # Auto-discovered from GitHub user.blog when present; HITL-editable.
    personal_url: str | None = None
    confidence: Literal["high", "medium", "low"] = "low"


FactKind = Literal["Role", "Activity", "Achievement", "Topic", "Mention", "Bio"]


@dataclass
class Fact:
    kind: FactKind
    content: str
    source: str
    raw_url: str
    date: datetime | None = None
    confidence: float = 1.0
    # Set by the aggregator after cross-source clustering. n_sources==1 means
    # only one source has stated this; for identity-critical kinds (Role/Bio)
    # a single-source low-confidence claim is `flagged`, and the dossier
    # stage is primed to treat flagged facts as unconfirmed.
    n_sources: int = 1
    sources: list[str] = field(default_factory=list)
    flagged: bool = False


@dataclass
class SourceData:
    source: str
    facts: list[Fact] = field(default_factory=list)
    raw: dict | None = None


@dataclass
class Dossier:
    """Synthesized profile produced before openers are written.

    The dossier exists so the summarizer writes from a coherent narrative,
    not a disjoint bullet list. It also surfaces contradictions / wrong-person
    facts that the raw aggregator can't filter out.
    """
    profile: str = ""
    key_points: list[str] = field(default_factory=list)
    uncertainties: list[str] = field(default_factory=list)
    tone_hints: list[str] = field(default_factory=list)
    # Fact indices (into the aggregated fact list) that the dossier drew on.
    source_fact_indices: list[int] = field(default_factory=list)


BriefSection = Literal["hook", "talking_point", "angle", "watch_out", "question"]


@dataclass
class IceBreaker:
    text: str
    category: BriefSection = "hook"
    evidence: list[Fact] = field(default_factory=list)


@dataclass
class Brief:
    prospect: IdentitySet
    facts: list[Fact]
    ice_breakers: list[IceBreaker]
    sources_hit: list[str]
    sources_missed: list[str]
    generated_at: datetime
    confidence: Literal["high", "medium", "low"]
    dossier: Dossier | None = None

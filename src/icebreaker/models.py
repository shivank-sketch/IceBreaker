from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal


@dataclass
class ProspectInput:
    email: str | None = None
    full_name: str | None = None
    company: str | None = None
    linkedin_url: str | None = None
    twitter_handle: str | None = None
    github_username: str | None = None
    domain: str | None = None
    scenario: str | None = None


@dataclass
class IdentitySet:
    linkedin_url: str | None = None
    email: str | None = None
    full_name: str | None = None
    company: str | None = None
    github_username: str | None = None
    twitter_handle: str | None = None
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


@dataclass
class SourceData:
    source: str
    facts: list[Fact] = field(default_factory=list)
    raw: dict | None = None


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

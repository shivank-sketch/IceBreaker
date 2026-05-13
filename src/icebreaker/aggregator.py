"""Aggregator: cluster facts across sources, surface cross-source agreement.

The old behavior was a prefix-string dedup that left near-duplicates
("Engineer at Acme" vs "Engineer, Acme Inc") as separate facts and treated
3-source agreement identically to 1-source claims. That made it impossible
downstream to distinguish confirmed truth from a single source's hallucination.

This aggregator:
  - Clusters facts within each kind using fuzzy similarity (difflib).
  - Within a cluster, keeps the highest-confidence representative.
  - Sets n_sources = number of distinct sources contributing to the cluster.
  - Combines confidence via 1 - product(1 - c_i) (probabilistic OR).
  - Flags identity-critical kinds (Role, Bio) that are stated by only one
    source with confidence < FLAG_THRESHOLD. The dossier stage treats
    flagged facts as unconfirmed.

No new deps; pure stdlib (`difflib`).
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from .models import Fact, SourceData

# Two strings with fuzzy similarity >= this are considered the same claim.
# Calibrated against examples like "Engineer at Acme" vs "Engineer, Acme Inc"
# which should cluster but "Engineer at Acme" vs "Engineer at Globex" should not.
_CLUSTER_THRESHOLD = 0.72

# A Role/Bio fact from a single source with confidence below this is flagged.
_FLAG_THRESHOLD = 0.9

# Identity-critical kinds: when stated by only one source we treat the claim
# as unconfirmed (the dossier prompt is primed to handle the `flagged` field).
_IDENTITY_CRITICAL = {"Role", "Bio"}

_KIND_RANK = {
    "Bio": 0,
    "Role": 1,
    "Achievement": 2,
    "Activity": 3,
    "Mention": 4,
    "Topic": 5,
}


class Aggregator:
    def normalize(self, source_data: list[SourceData]) -> list[Fact]:
        # Flatten while preserving order; later we cluster within each kind.
        all_facts: list[Fact] = []
        for sd in source_data:
            all_facts.extend(sd.facts)

        # Group by kind, cluster within kind.
        by_kind: dict[str, list[Fact]] = {}
        for f in all_facts:
            by_kind.setdefault(f.kind, []).append(f)

        out: list[Fact] = []
        for kind, facts in by_kind.items():
            clusters = _cluster(facts)
            for cluster in clusters:
                out.append(_merge_cluster(cluster))

        out.sort(key=_sort_key)
        return out


def _cluster(facts: list[Fact]) -> list[list[Fact]]:
    """Greedy single-pass clustering: each fact joins the first existing
    cluster whose representative is similar enough; otherwise it starts
    a new cluster. Order: highest confidence first, so the cluster
    representative is the strongest claim."""
    facts_sorted = sorted(facts, key=lambda f: -f.confidence)
    clusters: list[list[Fact]] = []
    for f in facts_sorted:
        placed = False
        norm_f = _normalize_for_match(f.content)
        for cluster in clusters:
            rep = cluster[0]
            if _similar(norm_f, _normalize_for_match(rep.content)):
                cluster.append(f)
                placed = True
                break
        if not placed:
            clusters.append([f])
    return clusters


def _merge_cluster(cluster: list[Fact]) -> Fact:
    """Merge a cluster of near-duplicate facts into one canonical Fact.

    - content/raw_url/date come from the highest-confidence member.
    - source field stays as the primary source (for renderer compatibility).
    - sources collects the deduped list of all contributing sources.
    - n_sources = len(distinct sources).
    - confidence = probabilistic-OR over members ( 1 - prod(1 - c) ).
    - flagged = True iff kind in IDENTITY_CRITICAL and n_sources == 1
                and confidence < _FLAG_THRESHOLD.
    """
    primary = cluster[0]  # already the highest-confidence member
    distinct_sources: list[str] = []
    seen: set[str] = set()
    for f in cluster:
        if f.source not in seen:
            distinct_sources.append(f.source)
            seen.add(f.source)

    combined_conf = 1.0
    for f in cluster:
        combined_conf *= 1.0 - max(0.0, min(1.0, f.confidence))
    combined_conf = 1.0 - combined_conf

    n_sources = len(distinct_sources)
    flagged = (
        primary.kind in _IDENTITY_CRITICAL
        and n_sources == 1
        and combined_conf < _FLAG_THRESHOLD
    )

    return Fact(
        kind=primary.kind,
        content=primary.content,
        source=primary.source,
        raw_url=primary.raw_url,
        date=primary.date,
        confidence=round(combined_conf, 3),
        n_sources=n_sources,
        sources=distinct_sources,
        flagged=flagged,
    )


def _similar(a: str, b: str) -> bool:
    """Cheap-but-good similarity check.

    Fast paths:
      - identical normalized strings: trivially same
      - one is a prefix of the other (>=20 chars overlap): same
    Falls back to SequenceMatcher.ratio() for the general case.
    """
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) >= 20 and len(b) >= 20:
        short, long_ = (a, b) if len(a) <= len(b) else (b, a)
        if long_.startswith(short[: min(len(short), 40)]):
            return True
    return SequenceMatcher(None, a, b).ratio() >= _CLUSTER_THRESHOLD


def _normalize_for_match(s: str) -> str:
    """Lowercase, drop punctuation/whitespace runs. Used only for clustering;
    the canonical Fact keeps its original content."""
    s = s.lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _sort_key(f: Fact) -> tuple[int, float, float]:
    kind_rank = _KIND_RANK.get(f.kind, 9)
    ts = f.date.timestamp() if f.date else 0.0
    return (kind_rank, -f.confidence, -ts)

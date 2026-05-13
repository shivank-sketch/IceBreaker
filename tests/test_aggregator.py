"""Tests for the fuzzy-clustering Aggregator.

Key contract: facts about the same claim from different sources cluster into
a single Fact with n_sources > 1 and combined confidence. Identity-critical
(Role/Bio) facts supported by only one source with low confidence get flagged
so the dossier stage knows to treat them as unconfirmed.
"""

from __future__ import annotations

from icebreaker.aggregator import Aggregator
from icebreaker.models import Fact, SourceData


def _fact(kind, content, source, conf=0.8) -> Fact:
    return Fact(
        kind=kind, content=content, source=source,
        raw_url=f"https://{source}.test", confidence=conf,
    )


def test_near_duplicate_role_facts_cluster() -> None:
    """Two near-identical Role claims from different sources merge into one
    Fact with n_sources=2 and combined confidence."""
    data = [
        SourceData(source="linkedin", facts=[_fact("Role", "Senior engineer at Acme", "linkedin", 0.7)]),
        SourceData(source="website", facts=[_fact("Role", "Senior Engineer, Acme Inc.", "website", 0.7)]),
    ]
    out = Aggregator().normalize(data)
    roles = [f for f in out if f.kind == "Role"]
    assert len(roles) == 1, f"expected 1 merged role, got {len(roles)}: {[f.content for f in roles]}"
    r = roles[0]
    assert r.n_sources == 2
    assert set(r.sources) == {"linkedin", "website"}
    # Combined confidence: 1 - (1-0.7)(1-0.7) = 0.91
    assert 0.89 <= r.confidence <= 0.92
    assert not r.flagged  # multi-source confirmation


def test_distinct_role_facts_do_not_cluster() -> None:
    """Different employers must NOT merge."""
    data = [
        SourceData(source="linkedin", facts=[_fact("Role", "Engineer at Acme", "linkedin", 0.8)]),
        SourceData(source="search", facts=[_fact("Role", "Engineer at Globex Corporation", "search", 0.8)]),
    ]
    out = Aggregator().normalize(data)
    roles = [f for f in out if f.kind == "Role"]
    assert len(roles) == 2


def test_single_source_role_with_low_confidence_is_flagged() -> None:
    """Role/Bio claim from a single source at confidence < 0.9 -> flagged."""
    data = [
        SourceData(source="search", facts=[_fact("Role", "Founder of SonicLinker", "search", 0.65)]),
    ]
    out = Aggregator().normalize(data)
    r = out[0]
    assert r.kind == "Role"
    assert r.n_sources == 1
    assert r.flagged is True


def test_single_source_role_with_high_confidence_is_not_flagged() -> None:
    data = [
        SourceData(source="linkedin", facts=[_fact("Role", "Senior PM at Stripe", "linkedin", 0.95)]),
    ]
    out = Aggregator().normalize(data)
    assert out[0].flagged is False


def test_topic_facts_never_flagged_even_single_source() -> None:
    """Topic is not identity-critical, so single-source Topic claims are fine."""
    data = [
        SourceData(source="website", facts=[_fact("Topic", "We build cache systems", "website", 0.5)]),
    ]
    out = Aggregator().normalize(data)
    assert out[0].flagged is False


def test_cross_kind_does_not_cluster() -> None:
    """Similar text in different kinds stays separate."""
    data = [
        SourceData(source="github", facts=[_fact("Bio", "Engineer at Acme", "github", 0.8)]),
        SourceData(source="search", facts=[_fact("Role", "Engineer at Acme", "search", 0.8)]),
    ]
    out = Aggregator().normalize(data)
    # Should be two facts, different kinds.
    assert sorted({f.kind for f in out}) == ["Bio", "Role"]


def test_three_sources_pushes_confidence_high() -> None:
    """Probabilistic-OR over three 0.6 sources gets us above 0.93."""
    data = [
        SourceData(source="a", facts=[_fact("Role", "Engineer at Acme", "a", 0.6)]),
        SourceData(source="b", facts=[_fact("Role", "Engineer, Acme Inc", "b", 0.6)]),
        SourceData(source="c", facts=[_fact("Role", "Engineer (Acme)", "c", 0.6)]),
    ]
    out = Aggregator().normalize(data)
    roles = [f for f in out if f.kind == "Role"]
    assert len(roles) == 1
    assert roles[0].n_sources == 3
    # 1 - 0.4^3 = 0.936
    assert roles[0].confidence >= 0.93


def test_sort_order_prioritizes_bio_then_role() -> None:
    data = [
        SourceData(source="website", facts=[
            _fact("Topic", "Something about company", "website", 0.7),
        ]),
        SourceData(source="github", facts=[
            _fact("Bio", "Engineer.", "github", 0.9),
            _fact("Role", "PM at Acme", "github", 0.85),
        ]),
    ]
    out = Aggregator().normalize(data)
    assert out[0].kind == "Bio"
    assert out[1].kind == "Role"
    assert out[-1].kind == "Topic"


def test_same_source_duplicate_does_not_inflate_n_sources() -> None:
    """If one source contributes two near-identical facts, n_sources is still 1
    (we count DISTINCT sources, not facts)."""
    data = [
        SourceData(source="website", facts=[
            _fact("Topic", "We build cache systems for enterprises", "website", 0.7),
            _fact("Topic", "We build cache systems for enterprise customers", "website", 0.65),
        ]),
    ]
    out = Aggregator().normalize(data)
    assert len(out) == 1
    assert out[0].n_sources == 1

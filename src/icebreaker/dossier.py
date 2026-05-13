"""Synthesize a coherent prospect dossier before openers are written.

This is the missing layer between raw facts and the summarizer. Without it,
the LLM that writes openers gets a disjoint bullet list and produces openers
that read like bullet-list paraphrase. With it, the opener-writing LLM is
working from a synthesized human profile that has already:

  - Picked a single coherent current role / company (resolved contradictions)
  - Skipped facts that look like a different person with the same name
  - Surfaced uncertainties so the next stage can avoid claims it shouldn't make
  - Produced 3-5 distinctive bullets and 1-3 tone hints

The dossier is its own LLM call (deep model) so the next stage can be cheaper
and more focused. Output is strict JSON.
"""

from __future__ import annotations

import json
import re

from . import llm
from .models import Dossier, Fact, IdentitySet

_SYSTEM = """You are a senior B2B sales analyst preparing a candidate dossier for a colleague who will write outreach.

You receive:
- A numbered list of FACTS gathered from public sources about a prospect (and possibly their company). Each fact has a kind (Bio/Role/Activity/Achievement/Topic/Mention) and a source.
- The IDENTITY we resolved (name, company, handles, etc.) -- this is what the colleague is targeting.

Sources may contradict, contain outdated information, or describe a different person with the same name. Your job is to synthesize, not just list.

Each fact line shows: kind, contributing sources, n (number of distinct sources agreeing), confidence, and optionally "FLAGGED". A FLAGGED fact is identity-critical (Role/Bio) supported by only ONE source -- treat its claim as unconfirmed and surface it in uncertainties rather than asserting it in the profile.

Produce a strict-JSON dossier with these fields:

- "profile": ONE coherent paragraph (3-5 sentences, max ~120 words) describing who the prospect is right now: current role, company, focus areas, notable recent activity. Read like a colleague's briefing, NOT a fact list. Resolve contradictions by trusting the most-cited or highest-confidence source. If you can't resolve, omit the conflicting claim from the prose entirely.

- "key_points": 3-5 concise bullets (each ~12-20 words) of the most distinctive things about this prospect: focus areas, expertise, recent shipped work, public stances, notable affiliations. Each bullet MUST cite at least one fact_index it draws from.

- "uncertainties": List of short notes about contradictions, unconfirmed claims, or facts that look like a different person. Empty list if everything aligns. Each entry MUST cite the fact_indices that caused the uncertainty.

- "tone_hints": 1-3 short descriptors (1-3 words each) of how the prospect comes across publicly. Examples: "technical", "writes long-form", "early-career", "industry veteran", "ML-focused", "founder-mode", "academic". Only use what facts support.

- "source_fact_indices": Union of all fact indices you actually drew on across profile + key_points.

Hard rules:
- The CURRENT employer dominates: prefer the most-cited or highest-confidence Role fact. Treat the IDENTITY.company as a strong prior but NOT absolute -- if 3+ facts say the prospect actually works somewhere else, surface that in uncertainties.
- If a fact clearly describes a different person (wrong industry, wrong location, wrong era), call it out in uncertainties and SKIP it from the prose.
- Do NOT write openers, talking points, or sales advice. That is the next stage's job.
- Output strict JSON only. No prose outside the JSON. No markdown fences.

Schema:
{
  "profile": "...",
  "key_points":      [{"text": "...", "fact_indices": [0, 2]}, ...],
  "uncertainties":   [{"text": "...", "fact_indices": [3]}, ...],
  "tone_hints":      ["...", "..."],
  "source_fact_indices": [0, 1, 2, 3]
}"""


class DossierBuilder:
    async def build(
        self, facts: list[Fact], identity: IdentitySet
    ) -> Dossier:
        if not facts:
            return Dossier()

        bullets = "\n".join(_format_fact_line(i, f) for i, f in enumerate(facts))
        ident_block = _identity_to_text(identity)
        user_msg = (
            f"IDENTITY (what we're targeting):\n{ident_block}\n\n"
            f"FACTS:\n{bullets}\n\n"
            "Produce the JSON dossier now."
        )

        text = await llm.complete(
            system=_SYSTEM, user=user_msg, fast=False, max_tokens=1200
        )
        payload = _extract_json(text) or {}
        return _payload_to_dossier(payload, fact_count=len(facts))


def _format_fact_line(i: int, f: Fact) -> str:
    sources = ",".join(f.sources) if f.sources else f.source
    flag = " FLAGGED" if f.flagged else ""
    return (
        f"[{i}] ({f.kind}, sources=[{sources}], n={f.n_sources}, "
        f"conf={f.confidence:.2f}{flag}) {f.content}"
    )


def _identity_to_text(identity: IdentitySet) -> str:
    lines: list[str] = []
    if identity.full_name:
        lines.append(f"name: {identity.full_name}")
    if identity.company:
        lines.append(f"company: {identity.company}")
    if identity.company_domain:
        lines.append(f"website: {identity.company_domain}")
    if identity.linkedin_url:
        lines.append(f"linkedin: {identity.linkedin_url}")
    if identity.github_username:
        lines.append(f"github: @{identity.github_username}")
    if identity.twitter_handle:
        lines.append(f"twitter: @{identity.twitter_handle}")
    if identity.bio_snippet:
        snippet = identity.bio_snippet[:300].replace("\n", " ")
        lines.append(f"bio snippet (from web search): {snippet}")
    return "\n".join(lines) if lines else "(no identity resolved)"


def _payload_to_dossier(payload: dict, *, fact_count: int) -> Dossier:
    profile = (payload.get("profile") or "").strip()

    def _coerce_indices(value) -> list[int]:
        if not isinstance(value, list):
            return []
        return [
            i for i in value
            if isinstance(i, int) and 0 <= i < fact_count
        ]

    key_points: list[str] = []
    cited: set[int] = set()
    for item in payload.get("key_points") or []:
        if not isinstance(item, dict):
            continue
        text = (item.get("text") or "").strip()
        if not text:
            continue
        indices = _coerce_indices(item.get("fact_indices"))
        key_points.append(text)
        cited.update(indices)

    uncertainties: list[str] = []
    for item in payload.get("uncertainties") or []:
        if not isinstance(item, dict):
            continue
        text = (item.get("text") or "").strip()
        if not text:
            continue
        indices = _coerce_indices(item.get("fact_indices"))
        cited.update(indices)
        uncertainties.append(text)

    tone_hints = [
        t.strip() for t in (payload.get("tone_hints") or [])
        if isinstance(t, str) and t.strip()
    ][:3]

    explicit_basis = _coerce_indices(payload.get("source_fact_indices"))
    source_indices = sorted(set(explicit_basis) | cited)

    return Dossier(
        profile=profile,
        key_points=key_points,
        uncertainties=uncertainties,
        tone_hints=tone_hints,
        source_fact_indices=source_indices,
    )


def _extract_json(text: str) -> dict | None:
    text = text.strip()
    if text.startswith("```"):
        # Strip code fences if the model added them despite instructions.
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None

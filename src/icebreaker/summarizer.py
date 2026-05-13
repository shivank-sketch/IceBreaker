"""Two-stage briefing writer.

The Summarizer takes:
  - A Dossier (synthesized profile + key points + uncertainties + tone hints)
  - The original facts list (still needed for citations)
  - An optional scenario string

and produces the structured briefing (hooks / talking_points / angles /
watch_outs / questions). The dossier exists so the LLM here writes from a
coherent narrative, not a disjoint fact list -- this is what makes the
openers stop sounding robotic.

When no dossier is available (e.g. zero facts), we fall back to writing
openers directly from facts so the pipeline still degrades gracefully.
"""

import json
import re

from . import llm
from .models import Dossier, Fact, IceBreaker, Scenario

_SYSTEM = """You are a senior B2B sales rep writing a one-page briefing for a colleague who is about to reach out to a prospect.

You receive:
- A DOSSIER: synthesized profile + key points + uncertainties + tone hints, already built from public-source facts. This is your PRIMARY ground truth.
- A FACTS list: the original sourced facts. Use these ONLY for citation -- every briefing line must cite the fact_indices it draws from.
- A SCENARIO: structured outreach context with relationship (cold / warm-intro / met-once / existing), event_context, mutual_context, pitching, and tone.

CHOOSE THE OPENER ARCHETYPE BASED ON SCENARIO.relationship + tone:
- "met-once" + an event_context -> CALLBACK opener: reference the shared event directly ("Good to chat at <event>..." style, but vary the verb -- no clichés).
- "warm-intro" -> NAME-DROP opener: reference the mutual context.
- "existing" -> CONTINUITY opener: reference what they last shipped/discussed.
- "cold" -> GROUNDED opener: anchor on the prospect's most specific recent fact -- not a generic compliment.
- tone="casual" -> contractions, light verbs, no "I hope this finds you well".
- tone="formal" -> precise, full-sentence diction, but still not robotic.

Write the briefing in strict JSON with these sections:

- "hooks": 2 conversational openers, 1 sentence each (max ~25 words). Reference a SPECIFIC fact via fact_indices. Sound human, curious, grounded. NO LLM cliches ("I came across", "I noticed", "love your work", "hope you're well", "saw your post", "your impressive work"). Match the dossier's tone_hints AND the scenario's tone.
- "talking_points": 4-5 concrete observations the rep can weave in. Tied to evidence, not advice or generalities.
- "angles": 1-2 strategic angles connecting the prospect's work to scenario.pitching. Be specific about WHICH of their interests connects to WHICH of your offerings.
- "watch_outs": 1-2 things to avoid (public stance the prospect has taken, competitor relationship, recent loss). Include any uncertainties from the dossier ("unconfirmed that they still work at X"). Return [] if nothing warrants it.
- "questions": 2-3 open-ended questions that bridge naturally to the pitch.

Rules:
- Every entry MUST cite at least one fact_index. Empty fact_indices are forbidden.
- IGNORE facts the dossier marked as "different person" or "unconfirmed contradictions" -- those exist in uncertainties for a reason.
- If facts are sparse, write fewer items rather than padding with generic content.
- Tone follows dossier.tone_hints. Technical prospect -> drop the warmth, stay precise. Founder -> mention the company directly. Industry veteran -> assume context.
- Output strict JSON, no prose, no markdown.

Schema:
{
  "hooks":          [{"text": "...", "fact_indices": [0, 2]}, ...],
  "talking_points": [{"text": "...", "fact_indices": [1]}, ...],
  "angles":         [{"text": "...", "fact_indices": [3]}, ...],
  "watch_outs":     [{"text": "...", "fact_indices": [4]}, ...],
  "questions":      [{"text": "...", "fact_indices": [0, 5]}, ...]
}"""


_CATEGORY_FIELDS = [
    ("hooks", "hook"),
    ("talking_points", "talking_point"),
    ("angles", "angle"),
    ("watch_outs", "watch_out"),
    ("questions", "question"),
]


class Summarizer:
    async def summarize(
        self,
        facts: list[Fact],
        scenario: Scenario | str | None = None,
        dossier: Dossier | None = None,
    ) -> list[IceBreaker]:
        if not facts:
            return []

        bullets = "\n".join(
            f"[{i}] ({f.kind}, source={f.source}) {f.content}" for i, f in enumerate(facts)
        )

        dossier_block = _format_dossier(dossier)
        scenario_block = _format_scenario(scenario)
        user_msg = (
            f"{dossier_block}{scenario_block}FACTS (for citation):\n{bullets}\n\n"
            "Produce the JSON briefing now."
        )

        text = await llm.complete(system=_SYSTEM, user=user_msg, fast=False, max_tokens=1500)
        payload = _extract_json(text) or {}

        out: list[IceBreaker] = []
        for json_key, category in _CATEGORY_FIELDS:
            for item in payload.get(json_key, []) or []:
                line = (item.get("text") or "").strip()
                if not line:
                    continue
                indices = item.get("fact_indices") or []
                evidence = [
                    facts[i] for i in indices if isinstance(i, int) and 0 <= i < len(facts)
                ]
                out.append(IceBreaker(text=line, category=category, evidence=evidence))
        return out


def _format_scenario(scenario: Scenario | str | None) -> str:
    if scenario is None:
        return ""
    # Backwards-compat: a bare string is treated as the raw scenario text.
    if isinstance(scenario, str):
        s = scenario.strip()
        return f"SCENARIO:\n{s}\n\n" if s else ""

    lines: list[str] = []
    if scenario.raw:
        lines.append(f"summary: {scenario.raw}")
    if scenario.event_context:
        lines.append(f"event_context: {scenario.event_context}")
    if scenario.mutual_context:
        lines.append(f"mutual_context: {scenario.mutual_context}")
    if scenario.pitching:
        lines.append(f"pitching: {scenario.pitching}")
    if scenario.relationship and scenario.relationship != "unknown":
        lines.append(f"relationship: {scenario.relationship}")
    if scenario.tone and scenario.tone != "unknown":
        lines.append(f"tone: {scenario.tone}")
    if not lines:
        return ""
    return "SCENARIO:\n" + "\n".join(lines) + "\n\n"


def _format_dossier(dossier: Dossier | None) -> str:
    if dossier is None or not (dossier.profile or dossier.key_points):
        return ""
    parts: list[str] = ["DOSSIER (synthesized profile -- this is your ground truth):"]
    if dossier.profile:
        parts.append(f"Profile: {dossier.profile}")
    if dossier.key_points:
        parts.append("Key points:")
        for kp in dossier.key_points:
            parts.append(f"  - {kp}")
    if dossier.uncertainties:
        parts.append("Uncertainties (do NOT assert these as fact):")
        for u in dossier.uncertainties:
            parts.append(f"  - {u}")
    if dossier.tone_hints:
        parts.append(f"Tone hints: {', '.join(dossier.tone_hints)}")
    return "\n".join(parts) + "\n\n"


def _extract_json(text: str) -> dict | None:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None

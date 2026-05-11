import json
import re

from . import llm
from .models import Fact, IceBreaker

_SYSTEM = """You are a senior B2B sales rep preparing a one-page briefing for a colleague who is about to reach out to a prospect.

You receive:
- A numbered list of FACTS about the prospect (and possibly their company), each tagged with kind and source.
- An optional SCENARIO describing what the colleague wants to pitch.

Produce a structured briefing in JSON with these sections:

- "hooks": 2 conversational openers (1 sentence each, max ~25 words). Reference a specific fact. Sound human, curious, and grounded -- not LLM-flavored. Avoid cliches like "I came across", "I noticed", "love your work", "hope you're well".
- "talking_points": 4-5 bullet points the rep can weave into the conversation. Each is a concrete observation tied to evidence -- not advice, not generalities.
- "angles": 1-2 strategic angles for the conversation given the scenario. Connect the prospect's interests/activity to the scenario's offering.
- "watch_outs": 1-2 things to avoid or be careful about (e.g., a stance the prospect has taken publicly, a competitor relationship, a recent loss). If nothing in the facts warrants a watch-out, return an empty list.
- "questions": 2-3 questions the rep can ask that bridge naturally to the pitch. Open-ended, specific to the prospect.

Rules:
- Every entry MUST cite at least one fact_index it draws from. Empty fact_indices are not allowed.
- IGNORE facts that look unrelated to the prospect (e.g., obituaries about a different person with the same name, off-topic mentions).
- If facts are sparse, return fewer items rather than padding with generic content.
- Output strict JSON, no prose, no markdown:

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
        self, facts: list[Fact], scenario: str | None = None
    ) -> list[IceBreaker]:
        if not facts:
            return []

        bullets = "\n".join(
            f"[{i}] ({f.kind}, source={f.source}) {f.content}" for i, f in enumerate(facts)
        )
        scenario_block = (
            f"SCENARIO:\n{scenario.strip()}\n\n" if scenario and scenario.strip() else ""
        )
        user_msg = (
            f"{scenario_block}FACTS:\n{bullets}\n\n"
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


def _extract_json(text: str) -> dict | None:
    text = text.strip()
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

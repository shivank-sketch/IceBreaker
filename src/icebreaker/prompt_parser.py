"""Parse free-text prospect prompts into structured ProspectInput + Scenario.

The free-text prompt carries everything: who, where (company), why (pitch),
and crucially HOW the user knows them (cold reach, mutual intro, met at an
event). The summarizer needs all of this to pick an opener archetype that
doesn't feel robotic -- "met him at the event" should produce a callback
opener, "cold" should produce a context-grounded one.

We do this in a single LLM call returning strict JSON.
"""

import json
import re

from . import llm
from .models import ProspectInput, RelationshipKind, Scenario, ToneKind

_SYSTEM = """You extract structured prospect information from a free-text description used for sales prospecting.

Return strict JSON with these fields (use null when not stated, except where defaults are specified):

Identity:
- "name":            full name of the person being researched
- "company":         company they are associated with
- "github_username": if explicitly given (no leading @, no URL)
- "linkedin_url":    full URL if given
- "twitter_handle":  handle without @ if given

Scenario (how the user knows them and what to pitch):
- "scenario_summary": one short sentence describing what the salesperson wants to discuss/pitch.
- "event_context":   if the prompt mentions an event, conference, ceremony, meeting, panel, or similar, name it briefly (e.g. "annual data scientist meet"). Else null.
- "mutual_context":  if the prompt mentions HOW they know each other or already interacted (e.g. "met him at X", "introduced by Y", "exchanged a chat"). Else null.
- "pitching":        what the user wants to pitch / sell / propose, in a short phrase.
- "relationship":    one of "cold" (no prior contact), "warm-intro" (mutual connection), "met-once" (already met in person), "existing" (existing customer/contact), or "unknown" if not clear.
- "tone":            one of "casual", "professional", "formal", or "unknown". Infer from the prompt's diction and context (event-ceremony -> professional/formal; "ping him" -> casual).

Rules:
- If the input is JUST a name with no other context, fill name, leave the rest null, relationship="cold", tone="unknown".
- If the input mentions a company without a clear person, fill company and leave name null.
- Do not invent values. If unsure, return null (or "unknown" for the enum fields).
- Output strict JSON only, no prose, no markdown.

Example input: "Met Patrick McKenzie at the Stripe Sessions conference -- we sell API observability and want to pitch them."
Example output:
{"name": "Patrick McKenzie", "company": "Stripe", "scenario_summary": "Pitch API observability tooling.", "event_context": "Stripe Sessions conference", "mutual_context": "met at the conference", "pitching": "API observability tooling", "relationship": "met-once", "tone": "professional", "github_username": null, "linkedin_url": null, "twitter_handle": null}"""


_VALID_RELATIONSHIPS: set[RelationshipKind] = {
    "cold", "warm-intro", "met-once", "existing", "unknown"
}
_VALID_TONES: set[ToneKind] = {"casual", "professional", "formal", "unknown"}


class PromptParser:
    async def parse(self, raw: str) -> ProspectInput:
        text = (raw or "").strip()
        if not text:
            return ProspectInput()

        body = await llm.complete(system=_SYSTEM, user=text, fast=True, max_tokens=400)
        data = _extract_json(body) or {}

        # The fast model (Llama 3.1 8B on Groq) is non-deterministic and
        # sometimes returns name=null for a prompt that obviously contains
        # one. Verified live 2026-05-13: same prompt parsed correctly on
        # one run, returned name=null on the next. The whole enrichment
        # cascade falls apart without a name (no GitHub search, no person
        # web search, no LinkedIn pick), so pay for one retry with the
        # deep model when it looks like there ought to be a name.
        if not _clean(data.get("name")) and _looks_like_has_name(text):
            body2 = await llm.complete(
                system=_SYSTEM, user=text, fast=False, max_tokens=400
            )
            data2 = _extract_json(body2) or {}
            if _clean(data2.get("name")):
                data = data2

        scenario = _build_scenario(text, data)

        return ProspectInput(
            full_name=_clean(data.get("name")),
            company=_clean(data.get("company")),
            scenario=scenario,
            github_username=_clean(data.get("github_username")),
            linkedin_url=_clean(data.get("linkedin_url")),
            twitter_handle=_clean(data.get("twitter_handle")),
        )


# Heuristic: at least two consecutive capitalized words. Catches "Shivank
# Prajapati" and "Patrick McKenzie" without requiring strict casing rules.
# Lowercase prompts ("shivank prajapati at coditation") will not match;
# they're parsed once and accepted as-is — retry would just spend another
# token on the same input.
_NAME_SHAPED_RE = re.compile(r"\b[A-Z][a-z]+\s+[A-Z][a-z]+\b")


def _looks_like_has_name(text: str) -> bool:
    return bool(_NAME_SHAPED_RE.search(text))


def _build_scenario(raw_text: str, data: dict) -> Scenario | None:
    summary = _clean(data.get("scenario_summary"))
    event = _clean(data.get("event_context"))
    mutual = _clean(data.get("mutual_context"))
    pitching = _clean(data.get("pitching"))
    relationship = _coerce_relationship(data.get("relationship"))
    tone = _coerce_tone(data.get("tone"))

    if not any([summary, event, mutual, pitching]) and relationship == "unknown" and tone == "unknown":
        return None

    # The "raw" prefers the model's compact summary if present, else the full prompt.
    return Scenario(
        raw=summary or raw_text,
        event_context=event,
        mutual_context=mutual,
        pitching=pitching,
        relationship=relationship,
        tone=tone,
    )


def _coerce_relationship(v: object) -> RelationshipKind:
    if isinstance(v, str) and v in _VALID_RELATIONSHIPS:
        return v  # type: ignore[return-value]
    return "unknown"


def _coerce_tone(v: object) -> ToneKind:
    if isinstance(v, str) and v in _VALID_TONES:
        return v  # type: ignore[return-value]
    return "unknown"


def _clean(v: object) -> str | None:
    if not isinstance(v, str):
        return None
    s = v.strip()
    return s or None


def _extract_json(text: str) -> dict | None:
    text = text.strip()
    if text.startswith("```"):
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

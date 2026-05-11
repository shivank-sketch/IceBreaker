import json
import re

from . import llm
from .models import ProspectInput

_SYSTEM = """You extract structured prospect information from a free-text description used for sales prospecting.

From the input, return JSON with these fields (use null when not stated):
- "name":            full name of the person being researched
- "company":         company they are associated with
- "scenario":        what the salesperson wants to discuss/pitch, in one short sentence
- "github_username": if explicitly given (no leading @, no URL)
- "linkedin_url":    full URL if given
- "twitter_handle":  handle without @ if given

Rules:
- If the input is JUST a name with no other context, fill name and leave the rest null.
- If the input mentions a company without a clear person, fill company and leave name null.
- Do not invent values. If unsure, return null for that field.
- Output strict JSON only, no prose.

Example input: "Reach out to Patrick McKenzie at Stripe -- we sell API observability and want to pitch them."
Example output:
{"name": "Patrick McKenzie", "company": "Stripe", "scenario": "Pitch API observability tooling.", "github_username": null, "linkedin_url": null, "twitter_handle": null}"""


class PromptParser:
    async def parse(self, raw: str) -> ProspectInput:
        text = (raw or "").strip()
        if not text:
            return ProspectInput()

        body = await llm.complete(system=_SYSTEM, user=text, fast=True, max_tokens=300)
        data = _extract_json(body) or {}

        return ProspectInput(
            full_name=_clean(data.get("name")),
            company=_clean(data.get("company")),
            scenario=_clean(data.get("scenario")),
            github_username=_clean(data.get("github_username")),
            linkedin_url=_clean(data.get("linkedin_url")),
            twitter_handle=_clean(data.get("twitter_handle")),
        )


def _clean(v: object) -> str | None:
    if not isinstance(v, str):
        return None
    s = v.strip()
    return s or None


def _extract_json(text: str) -> dict | None:
    text = text.strip()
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

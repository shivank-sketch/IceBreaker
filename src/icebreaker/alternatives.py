"""Per-field alternative-candidate extraction for HITL verification.

When the identity enricher picks ONE value for a field (LinkedIn URL,
Twitter handle, etc.), the other candidates Tavily returned are silently
discarded. The user can't tell what was rejected — and when the picker
chose wrong, they have no way to swap to a known-correct alternative
without typing the URL by hand.

Each ``*_alternatives()`` function in this module re-derives candidates
from the raw search-results list and returns them shaped uniformly as
``Candidate(value, label, detail)``. The HITL field walk renders these
as numbered options the user can pick from.

The current pick is excluded from the returned list — no point showing
the user what they already have.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

from .identity_enricher import (
    _GITHUB_RESERVED,
    _GITHUB_USER_RE,
    _LINKEDIN_RE,
    _TWITTER_RE,
    _TWITTER_RESERVED,
    _company_tokens,
    _hostname,
    _is_third_party,
)


# Cap how many alternatives we surface per field. The HITL panel becomes
# unscannable above ~5 and Tavily rarely returns more useful candidates
# beyond that anyway.
_MAX_ALTERNATIVES = 5


@dataclass
class Candidate:
    value: str   # the field-typed value (URL, handle, domain, snippet text)
    label: str   # one-line label shown next to the number
    detail: str  # secondary line — usually the search snippet

    def __post_init__(self) -> None:
        # Trim aggressively so the panel stays readable.
        self.label = (self.label or "").strip()[:120]
        self.detail = (self.detail or "").strip().replace("\n", " ")[:200]


def linkedin_alternatives(results, current: str | None) -> list[Candidate]:
    """All `/in/<slug>` URLs in the result set, minus the current pick."""
    out: list[Candidate] = []
    seen: set[str] = set()
    for r in results:
        for source in (r.url or "", r.snippet or ""):
            for m in _LINKEDIN_RE.finditer(source):
                url = m.group(0)
                if "/in/" not in url:
                    continue
                if url in seen or url == current:
                    continue
                seen.add(url)
                out.append(Candidate(
                    value=url,
                    label=r.title or url,
                    detail=r.snippet or "",
                ))
                if len(out) >= _MAX_ALTERNATIVES:
                    return out
    return out


def twitter_alternatives(
    results, current: str | None, name_tokens: list[str]
) -> list[Candidate]:
    """Twitter / X handles found in result URLs.

    Filters reserved paths (i, home, etc.) and — when name_tokens are
    given — keeps only handles whose lowercase contains a name token.
    Same heuristic as the picker, just doesn't stop at the first match.
    """
    out: list[Candidate] = []
    seen: set[str] = set()
    for r in results:
        for m in _TWITTER_RE.finditer(r.url or ""):
            handle = m.group(1)
            if handle.lower() in _TWITTER_RESERVED:
                continue
            if handle == current:
                continue
            if handle in seen:
                continue
            if name_tokens and not any(
                tok in handle.lower() for tok in name_tokens
            ):
                continue
            seen.add(handle)
            out.append(Candidate(
                value=handle,
                label=r.title or f"@{handle}",
                detail=r.snippet or "",
            ))
            if len(out) >= _MAX_ALTERNATIVES:
                return out
    return out


def website_alternatives(
    results, current: str | None, company: str | None
) -> list[Candidate]:
    """Non-third-party hosts in the result set, scored against the
    company tokens. Excludes the currently-picked domain."""
    tokens = _company_tokens(company)
    if not tokens:
        return []
    out: list[Candidate] = []
    seen: set[str] = set()
    for r in results:
        host = _hostname(r.url or "")
        if not host or _is_third_party(host):
            continue
        if host == current or host in seen:
            continue
        # Match the picker's logic: hostname must contain a distinctive
        # company token. Generic suffix matches are filtered out.
        host_low = host.lower()
        if not any(tok in host_low for tok in tokens):
            continue
        seen.add(host)
        out.append(Candidate(
            value=host,
            label=r.title or host,
            detail=r.snippet or "",
        ))
        if len(out) >= _MAX_ALTERNATIVES:
            return out
    return out


def bio_alternatives(
    results, current: str | None, full_name: str
) -> list[Candidate]:
    """Snippets that contain the prospect's name, minus the current pick.

    Useful when the picker chose a snippet from a wrong-namesake's row.
    """
    name_low = (full_name or "").lower()
    out: list[Candidate] = []
    seen: set[str] = set()
    for r in results:
        snippet = (r.snippet or "").strip()
        if len(snippet) < 30:
            continue
        if name_low and name_low not in snippet.lower():
            continue
        truncated = snippet[:400]
        if truncated == current or truncated in seen:
            continue
        seen.add(truncated)
        out.append(Candidate(
            value=truncated,
            label=r.title or (r.url or "")[:120],
            detail=r.url or "",
        ))
        if len(out) >= _MAX_ALTERNATIVES:
            return out
    return out


def personal_url_alternatives(
    candidates: list[str], current: str | None
) -> list[Candidate]:
    """All non-trivial personal-URL candidates discovered during
    enrichment (GitHub user.blog + each non-trivial repo `homepage`).
    Excludes the currently-picked URL."""
    out: list[Candidate] = []
    seen: set[str] = set()
    for url in candidates or []:
        if not url or url == current or url in seen:
            continue
        seen.add(url)
        out.append(Candidate(
            value=url,
            label=url,
            detail="(from GitHub profile / repo homepages)",
        ))
        if len(out) >= _MAX_ALTERNATIVES:
            return out
    return out


def github_user_alternatives(
    user_dicts: list[dict], current: str | None
) -> list[Candidate]:
    """All GitHub user-search candidates we considered (top 5 by API
    relevance), minus whichever the picker chose. Each candidate's
    profile name + company + bio is shown so the user can compare which
    one is actually the prospect."""
    out: list[Candidate] = []
    seen: set[str] = set()
    for u in user_dicts or []:
        login = (u.get("login") or "").strip()
        if not login or login == current or login in seen:
            continue
        seen.add(login)
        name = (u.get("name") or "").strip()
        company = (u.get("company") or "").strip()
        bio = (u.get("bio") or "").strip()
        followers = u.get("followers") or 0

        label_bits: list[str] = []
        if name:
            label_bits.append(name)
        if company:
            label_bits.append(company)
        label_bits.append(f"{followers}★")
        label = " · ".join(label_bits)

        out.append(Candidate(
            value=login,
            label=label or login,
            detail=bio or "(no bio set)",
        ))
        if len(out) >= _MAX_ALTERNATIVES:
            return out
    return out


def github_alternatives_from_search(
    results, current: str | None, name_tokens: list[str]
) -> list[Candidate]:
    """github.com/<user> URLs found in web-search result URLs/snippets.

    This is a cheaper proxy for "alternative GitHub accounts to consider"
    than re-querying the GitHub API. For the API-based discovery, the
    enricher already picked the best fingerprint; surfacing other
    user-search hits would mean another API round-trip — defer to the
    [r]e-search action on this field.
    """
    out: list[Candidate] = []
    seen: set[str] = set()
    for r in results:
        for source in (r.url or "", r.snippet or ""):
            for m in _GITHUB_USER_RE.finditer(source):
                handle = m.group(1)
                if handle.lower() in _GITHUB_RESERVED:
                    continue
                if handle == current or handle in seen:
                    continue
                if name_tokens and not any(
                    tok in handle.lower() for tok in name_tokens
                ):
                    continue
                seen.add(handle)
                out.append(Candidate(
                    value=handle,
                    label=r.title or f"github.com/{handle}",
                    detail=r.snippet or "",
                ))
                if len(out) >= _MAX_ALTERNATIVES:
                    return out
    return out


# ---------- Per-field tailored search query for [r]e-search ----------------


def field_search_query(attr: str, identity) -> str | None:
    """Tailored web-search query when the user hits [r]e-search on a
    specific field. Different from the broad name+company query the
    initial enrichment used — designed to surface candidates that the
    broader search missed.

    Returns None when re-search isn't useful for this field (e.g. fields
    that come from the prompt, not from search).
    """
    name = (identity.full_name or "").strip()
    company = (identity.company or "").strip()
    if not name and not company:
        return None

    if attr == "linkedin_url":
        return f'"{name}" "{company}" site:linkedin.com' if company else f'"{name}" site:linkedin.com'
    if attr == "twitter_handle":
        return f'"{name}" "{company}" (site:x.com OR site:twitter.com)' if company else f'"{name}" (site:x.com OR site:twitter.com)'
    if attr == "github_username":
        return f'"{name}" site:github.com'
    if attr == "company_domain":
        # Search for the company on its own (no person) — different ranking.
        return f'"{company}" official site' if company else None
    if attr == "personal_url":
        return f'"{name}" personal site OR blog' if name else None
    if attr == "bio_snippet":
        # Re-running the broad query with more results could surface a
        # better bio. The initial query was the same shape; bumping
        # max_results in the searcher is the actual helper.
        parts = []
        if name:
            parts.append(f'"{name}"')
        if company:
            parts.append(f'"{company}"')
        return " ".join(parts) if parts else None
    return None

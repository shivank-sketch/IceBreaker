"""Augment an IdentitySet by auto-discovering missing handles + company domain.

Two parallel tasks run during enrichment:
1. GitHub username via api.github.com/search/users (no API key needed).
2. ONE unified web search using name+company together, from which we extract:
   - LinkedIn URL
   - Twitter/X handle
   - Bio snippet (used to fingerprint the candidate for HITL)
   - Company domain (best non-third-party host matching a company token)

Slug-based domain derivation is a last-resort fallback. The whole point of
unified resolution is that downstream connectors fetch by anchor (URL/domain/
handle), and the HITL step lets the user correct any anchor we got wrong --
so we never spend tokens on the wrong candidate or the wrong website.
"""

import asyncio
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

from . import web_search
from .models import IdentitySet

_GH_SEARCH = "https://api.github.com/search/users"
_LINKEDIN_RE = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+")
_TWITTER_RE = re.compile(r"https?://(?:twitter\.com|x\.com)/([A-Za-z0-9_]{1,15})(?:[/?#\s]|$)")
_TWITTER_RESERVED = {
    "i", "home", "explore", "search", "compose", "messages",
    "notifications", "settings", "intent", "share", "hashtag",
}
# Common company suffixes that aren't distinctive enough to disambiguate
# search results. Without this filter, "Coditation Systems" tokenizes to
# ["coditation", "systems"] and the generic "systems" matches unrelated
# results like "ML & LLM Systems" -- verified 2026-05-13 with Tavily for
# Shivank/Coditation, where this caused the wrong /in/ URL to win.
#
# Deliberately NOT in this list: "ai", "ml", "data", "cloud", "io", "app".
# These are core brand identifiers for many real companies (Mistral AI,
# OpenAI, MongoDB, etc.) and filtering them would break domain/identity
# resolution for the AI-native cohort.
_GENERIC_COMPANY_TOKENS = {
    "inc", "llc", "ltd", "corp", "corporation", "gmbh", "co", "company",
    "holdings", "group", "partners", "capital", "ventures", "global",
    "international", "the", "systems", "solutions", "services",
    "technologies", "technology", "tech", "software", "labs", "lab",
    "studios", "studio",
}


def _company_tokens(company: str | None) -> list[str]:
    """Tokenize a company name into distinctive tokens (length >= 3, not a
    generic suffix). Shared by every picker that disambiguates results."""
    if not company:
        return []
    raw = re.split(r"[^a-z0-9]+", company.lower())
    return [t for t in raw if len(t) >= 3 and t not in _GENERIC_COMPANY_TOKENS]


# Common English stopwords that slip through a length>=4 filter.
# Deliberately small -- the length threshold does most of the work.
_BIO_STOPWORDS = frozenset({
    "with", "from", "that", "this", "have", "been", "into", "onto", "over",
    "than", "then", "what", "when", "where", "which", "while", "would",
    "should", "could", "their", "there", "these", "those", "your", "yours",
    "about", "after", "before", "between", "during", "within", "without",
    "more", "most", "some", "such", "very", "much", "also", "just", "like",
    "only", "many", "each", "every", "both",
})


def _distinctive_tokens(text: str, exclude: frozenset[str] = frozenset()) -> set[str]:
    """Lowercase alpha tokens of length >= 4 from ``text``, minus stopwords
    and any caller-supplied exclusions. Used to score bio-keyword overlap
    between an already-picked bio_snippet and a candidate's title/snippet.
    """
    tokens = re.findall(r"[a-z]+", text.lower())
    return {
        t for t in tokens
        if len(t) >= 4 and t not in _BIO_STOPWORDS and t not in exclude
    }

# github.com path segments that are platform pages, not usernames.
_GITHUB_RESERVED = {
    "orgs", "marketplace", "topics", "features", "pricing", "about",
    "contact", "sponsors", "customer-stories", "team", "enterprise",
    "explore", "trending", "collections", "events", "security",
    "readme", "site", "settings", "notifications", "issues", "pulls",
    "search", "login", "join", "new", "codespaces", "copilot",
}
# Match both full URLs (https://github.com/janedoe) and bare references
# (github.com/janedoe) -- snippets often drop the protocol.
_GITHUB_USER_RE = re.compile(
    r"(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))(?:[/?#\s]|$)"
)

_PERSONAL_EMAIL_DOMAINS = {
    "gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com",
    "proton.me", "protonmail.com", "live.com", "aol.com",
}

# Domains we never want to treat as the "company website".
_THIRD_PARTY_HOSTS = (
    "linkedin.com", "twitter.com", "x.com", "facebook.com", "instagram.com",
    "youtube.com", "github.com", "wikipedia.org", "crunchbase.com",
    "news.google.com", "news.ycombinator.com", "medium.com", "substack.com",
    "bloomberg.com", "techcrunch.com", "forbes.com", "reuters.com",
    "google.com", "bing.com", "duckduckgo.com", "yahoo.com",
    "indeed.com", "glassdoor.com", "zoominfo.com", "rocketreach.co",
    "pitchbook.com", "owler.com", "apollo.io",
)


@dataclass
class _UnifiedLookup:
    linkedin_url: str | None
    twitter_handle: str | None
    bio_snippet: str | None
    company_domain: str | None
    github_username: str | None


@dataclass
class _GHDiscovery:
    """What we learn about a prospect when their GitHub login is found.

    `blog` is the user.blog field (typed by the user). `twitter_username`
    is the GitHub-listed Twitter handle (separate signal from web-search
    Twitter discovery). `repo_homepages` is every non-trivial `homepage`
    URL from the user's top public repos (was a single value pre-2026-05-13;
    now a list so HITL can show all of them as personal-URL alternatives).
    `all_user_search_candidates` is every API user-search hit we considered
    (top 5 by relevance), full profile dicts. The picker chose the best;
    HITL surfaces the rest as alternatives so the user can swap when the
    fingerprint scoring picked wrong.
    """
    login: str
    blog: str | None = None
    twitter_username: str | None = None
    repo_homepages: list[str] = field(default_factory=list)
    all_user_search_candidates: list[dict] = field(default_factory=list)


class IdentityEnricher:
    def __init__(self, github_token: str | None = None) -> None:
        self.github_token = github_token
        # Captured raw web-search results from the last enrich() run, so the
        # HITL field walk can render alternatives ("here are the other
        # /in/ URLs Tavily returned — pick one"). Reset each enrich call.
        self.last_search_results: list = []
        # Personal-URL candidates discovered during enrichment, in
        # priority order: GitHub user.blog first, then each non-trivial
        # repo `homepage` field. HITL surfaces these as alternatives so
        # the user can pick a different personal site than the picker did.
        self.last_personal_url_candidates: list[str] = []
        # All GitHub user-search candidates we considered (top 5 by
        # follower-sorted relevance), with their full profile dicts.
        # The picker chose one; HITL shows the others as alternatives so
        # the user can swap when the fingerprint scoring picked wrong.
        self.last_github_candidates: list[dict] = []

    async def enrich(self, identity: IdentitySet) -> IdentitySet:
        if not identity.full_name and not identity.company:
            return identity

        # Cheap, no-network derivation: pull company_domain from email if present.
        if not identity.company_domain and identity.email:
            d = _domain_from_email(identity.email)
            if d:
                identity.company_domain = d

        gh_task = (
            asyncio.create_task(
                _discover_github(identity.full_name, identity.company, self.github_token)
            )
            if (identity.full_name and not identity.github_username)
            else None
        )

        ws_configured = web_search.is_configured()
        needs_web = (
            not identity.linkedin_url
            or not identity.twitter_handle
            or not identity.bio_snippet
            or not identity.company_domain
        )
        web_task = (
            asyncio.create_task(
                _unified_web_lookup(identity.full_name, identity.company)
            )
            if (ws_configured and needs_web and identity.full_name)
            else None
        )

        tasks = [t for t in (gh_task, web_task) if t is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        if gh_task and gh_task.done() and not gh_task.exception():
            r = gh_task.result()
            if r:
                identity.github_username = r.login
                # Stash the rejected user-search candidates so HITL can
                # render them as alternatives ("here are the other
                # 'Shivank Prajapati's GitHub returned, with their
                # name/company/bio for comparison").
                self.last_github_candidates = r.all_user_search_candidates
                # Personal URL priority: explicit user.blog wins; else fall
                # back to the FIRST non-trivial repo `homepage` field. The
                # rest stay available as alternatives for HITL pickup.
                candidates = [r.blog] if r.blog else []
                candidates.extend(r.repo_homepages)
                self.last_personal_url_candidates = [
                    _normalize_blog_url(c) for c in candidates if c
                ]
                if not identity.personal_url and self.last_personal_url_candidates:
                    identity.personal_url = self.last_personal_url_candidates[0]
                # GitHub's twitter_username is a clean signal — the user
                # typed it on their own profile. Beats inferring from
                # web search results.
                if not identity.twitter_handle and r.twitter_username:
                    identity.twitter_handle = r.twitter_username

        if web_task and web_task.done() and not web_task.exception():
            info, raw_results = web_task.result()
            self.last_search_results = raw_results
            if info:
                if not identity.linkedin_url and info.linkedin_url:
                    identity.linkedin_url = info.linkedin_url
                if not identity.twitter_handle and info.twitter_handle:
                    identity.twitter_handle = info.twitter_handle
                if not identity.bio_snippet and info.bio_snippet:
                    identity.bio_snippet = info.bio_snippet
                if not identity.company_domain and info.company_domain:
                    identity.company_domain = info.company_domain
                # Web-search-derived github_username wins over the API guess --
                # a published github.com/<user> URL is a stronger signal than
                # a fingerprint match on a search result.
                if not identity.github_username and info.github_username:
                    identity.github_username = info.github_username

        # Last-resort fallback: derive a domain from the company name slug.
        # Often wrong for multi-word companies -- HITL is what catches that.
        if not identity.company_domain and identity.company:
            identity.company_domain = _slug_to_domain(identity.company)

        return identity


async def _discover_github(
    full_name: str | None, company: str | None, token: str | None
) -> _GHDiscovery | None:
    """Resolve a GitHub username from full name + (optional) company.

    Strategy: search the API for users matching the name, then fetch the top
    candidates' profiles in parallel and score each by name/company/bio
    fingerprint. The best fingerprint wins; raw follower count is only a
    weak tiebreaker.

    Returns a ``_GHDiscovery`` with login + the supporting identity bits
    we can extract from the picked profile (blog, twitter_username, and a
    repo `homepage` candidate from the user's top non-fork repos for the
    personal-URL fallback). Returns None when no candidate qualifies.

    The previous implementation hard-gated on followers >= 30, which silently
    dropped most working engineers (long-tail prospects).
    """
    if not full_name:
        return None
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    # We deliberately search by name only -- adding the company as a free
    # search term forces GitHub to AND it against login/email/bio/fullname,
    # which 0-results most long-tail prospects (verified 2026-05-13:
    # `"Shivank Prajapati" "Coditation"` → 0; `"Shivank Prajapati"` → 1).
    # The scorer below uses the company to disambiguate among candidates.
    query = f'"{full_name}" in:fullname'

    name_tokens = [t.lower() for t in full_name.split() if len(t) >= 3]
    company_tokens = (
        [
            t.lower()
            for t in re.split(r"[^a-z0-9]+", (company or "").lower())
            if len(t) >= 3
        ]
        if company
        else []
    )

    try:
        async with httpx.AsyncClient(timeout=6.0, headers=headers) as client:
            resp = await client.get(
                _GH_SEARCH, params={"q": query, "per_page": "10", "sort": "followers"}
            )
            if resp.status_code != 200:
                return None
            items = resp.json().get("items") or []
            if not items:
                return None

            candidates = items[:5]
            profile_responses = await asyncio.gather(
                *(client.get(c.get("url")) for c in candidates if c.get("url")),
                return_exceptions=True,
            )

            best_user: dict | None = None
            best_score = 0
            all_users: list[dict] = []
            for resp_or_exc in profile_responses:
                if isinstance(resp_or_exc, Exception):
                    continue
                if resp_or_exc.status_code != 200:
                    continue
                user = resp_or_exc.json()
                all_users.append(user)
                score = _score_github_match(user, name_tokens, company_tokens)
                if score > best_score:
                    best_score = score
                    best_user = user

            # Require at least *some* fingerprint signal. A score of 0 means
            # the candidate's name field is empty AND their listed company /
            # bio don't reference our target company AND they have <30
            # followers -- not enough to claim it's the right person.
            if best_score == 0 or best_user is None:
                return None

            login = best_user.get("login")
            if not login:
                return None

            blog = (best_user.get("blog") or "").strip() or None
            twitter = (best_user.get("twitter_username") or "").strip() or None

            # One extra call: scan the picked user's top non-fork repos for
            # non-trivial `homepage` fields. Engineers often point a
            # personal-project repo at their personal site. Returns ALL
            # such URLs (not just the first) so HITL can render them as
            # alternatives. Only fires for the winning candidate; cheap.
            repo_homepages = await _fetch_repo_homepage_candidates(client, login)

            return _GHDiscovery(
                login=login,
                blog=blog,
                twitter_username=twitter,
                repo_homepages=repo_homepages,
                all_user_search_candidates=all_users,
            )
    except httpx.HTTPError:
        return None


async def _fetch_repo_homepage_candidates(
    client: httpx.AsyncClient, login: str
) -> list[str]:
    """Fetch the user's top non-fork repos; return ALL non-trivial
    ``homepage`` URLs in stars-desc order. Skips github.com / *.github.io
    values (auto-set, rarely the engineer's personal site) and
    placeholders like 'N/A' / 'TBD'. De-duped.
    """
    try:
        resp = await client.get(
            f"https://api.github.com/users/{login}/repos",
            params={"sort": "updated", "per_page": "10"},
        )
    except httpx.HTTPError:
        return []
    if resp.status_code != 200:
        return []
    try:
        repos = resp.json()
    except Exception:
        return []
    if not isinstance(repos, list):
        return []

    own = [r for r in repos if isinstance(r, dict) and not r.get("fork", False)]
    own.sort(key=lambda r: -(r.get("stargazers_count") or 0))

    out: list[str] = []
    seen: set[str] = set()
    for repo in own:
        homepage = (repo.get("homepage") or "").strip()
        if not homepage:
            continue
        low = homepage.lower()
        if low in {"n/a", "none", "tbd", "-"}:
            continue
        if "github.com" in low or "github.io" in low:
            continue
        if not homepage.startswith(("http://", "https://")):
            homepage = f"https://{homepage}"
        if homepage in seen:
            continue
        seen.add(homepage)
        out.append(homepage)
    return out


def _score_github_match(
    user: dict, name_tokens: list[str], company_tokens: list[str]
) -> int:
    """Score how well a GitHub profile matches the prospect.

    Name match is the dominant signal because the API search already
    constrains by name, but the search is fuzzy -- many candidates share
    a name. Company match is the second-strongest signal: most engineers
    list their employer, and that uniquely disambiguates within a name.
    Followers is a weak tiebreaker only.
    """
    score = 0
    profile_name = (user.get("name") or "").lower()
    profile_company = (user.get("company") or "").lower()
    profile_bio = (user.get("bio") or "").lower()

    if name_tokens and profile_name:
        matches = sum(1 for tok in name_tokens if tok in profile_name)
        if matches == len(name_tokens):
            score += 3
        elif matches >= 1:
            score += 1

    if company_tokens and profile_company:
        if any(tok in profile_company for tok in company_tokens):
            score += 3

    if company_tokens and profile_bio:
        if any(tok in profile_bio for tok in company_tokens):
            score += 2

    followers = user.get("followers") or 0
    if followers >= 100:
        score += 2
    elif followers >= 30:
        score += 1

    return score


async def _unified_web_lookup(
    full_name: str | None, company: str | None
) -> tuple[_UnifiedLookup | None, list]:
    """One web search using name+company together.

    Returns ``(parsed_info, raw_results)`` so the caller can both consume
    the picked values AND keep the raw results around (HITL needs them
    to show "other candidates Tavily returned").
    """
    if not full_name and not company:
        return None, []
    parts: list[str] = []
    if full_name:
        parts.append(f'"{full_name}"')
    if company:
        parts.append(f'"{company}"')
    query = " ".join(parts)

    try:
        results = await web_search.search(query, max_results=10)
    except (web_search.WebSearchConfigError, httpx.HTTPError):
        return None, []

    if not results:
        return None, []

    name_tokens = (
        [t.lower() for t in full_name.split() if len(t) >= 3] if full_name else []
    )

    # Pick bio FIRST so we can pass its distinctive keywords into the
    # LinkedIn scorer. Crucial for prospects whose Tavily entries split
    # the disambiguating signal across rows -- e.g. one result has the
    # company in its snippet while another has the right /in/ URL with
    # the prospect's role keywords in its title (verified live with
    # Shivank/Coditation: only `/in/shiv-kna` had "Data Scientist |
    # Scalable ML & LLM Systems" in its title, matching the bio).
    bio_snippet = _pick_bio_snippet(results, full_name or "", company)
    linkedin_url = _pick_linkedin(
        results, name_tokens, company, bio_snippet=bio_snippet
    )
    twitter_handle = _pick_twitter(results, name_tokens)
    company_domain = _pick_company_domain(results, company)
    github_username = _pick_github(results, name_tokens)

    if not any(
        (linkedin_url, twitter_handle, bio_snippet, company_domain, github_username)
    ):
        return None, results

    return _UnifiedLookup(
        linkedin_url=linkedin_url,
        twitter_handle=twitter_handle,
        bio_snippet=bio_snippet,
        company_domain=company_domain,
        github_username=github_username,
    ), results


def _pick_linkedin(
    results,
    name_tokens: list[str],
    company: str | None,
    *,
    bio_snippet: str | None = None,
) -> str | None:
    """Pick the /in/<slug> URL most likely to belong to the prospect.

    The previous implementation returned the first /in/ URL it found,
    which confidently linked the wrong person whenever multiple people
    share a name (verified 2026-05-13: searching "Shivank Prajapati
    Coditation" surfaced four /in/ URLs for unrelated people; first-
    match picked a Delhi backend engineer).

    Strategy:
      - When the prompt provides a company, require at least one search
        result to mention a *distinctive* company token in its title or
        snippet — OR carry substantive keyword overlap with the
        already-picked bio_snippet. Otherwise return None — admitting
        "we don't know" beats linking the wrong namesake.
      - When the prompt has no company, fall back to slug name-token
        overlap (e.g. `patrickmckenzie` ⊃ "patrick"+"mckenzie"). Famous
        prospects whose handle is just their name still resolve.

    The bio_snippet path closes the case where Tavily fragments the
    disambiguating signal across results (the right /in/ URL has the
    prospect's role keywords in its title, but the company is mentioned
    only in a separate /pub/dir/ listing we'd otherwise ignore).
    """
    company_was_given = bool((company or "").strip())
    company_tokens = _company_tokens(company)
    bio_tokens = (
        _distinctive_tokens(
            bio_snippet,
            exclude=frozenset(name_tokens) if name_tokens else frozenset(),
        )
        if bio_snippet
        else None
    )

    seen: set[str] = set()
    candidates: list[tuple[str, int, bool]] = []  # (url, score, verified)
    for r in results:
        for source in (r.url or "", r.snippet or ""):
            for m in _LINKEDIN_RE.finditer(source):
                url = m.group(0)
                if "/in/" not in url:
                    continue  # /pub/dir/ etc are listings, not profiles
                if url in seen:
                    continue
                seen.add(url)
                score, verified = _score_linkedin_match(
                    r, url, name_tokens, company_tokens, bio_tokens=bio_tokens
                )
                candidates.append((url, score, verified))

    if not candidates:
        return None

    if company_was_given and company_tokens:
        # Strict path: only accept candidates with disambiguating evidence
        # (company match OR strong bio-keyword overlap). The HITL panel and
        # --linkedin-url flag exist for the case where nothing qualifies.
        eligible = [c for c in candidates if c[2]]
        if not eligible:
            return None
        eligible.sort(key=lambda c: -c[1])
        return eligible[0][0]

    # No company info to verify against — fall back to slug name overlap.
    candidates.sort(key=lambda c: -c[1])
    best_url, best_score, _ = candidates[0]
    if best_score == 0:
        return None
    return best_url


def _score_linkedin_match(
    result,
    url: str,
    name_tokens: list[str],
    company_tokens: list[str],
    *,
    bio_tokens: set[str] | None = None,
) -> tuple[int, bool]:
    """Score how likely a LinkedIn URL belongs to the prospect.

    Returns (score, verified). The boolean is the load-bearing signal
    for the strict-mode caller — True when we have any disambiguating
    evidence beyond name (direct company mention, OR strong bio
    keyword overlap with the candidate's title/snippet).
    """
    score = 0
    verified = False
    title = (result.title or "").lower()
    snippet = (result.snippet or "").lower()

    for tok in company_tokens:
        if tok in title:
            score += 3
            verified = True
            break
        if tok in snippet:
            score += 2
            verified = True
            break

    # Bio-keyword overlap with the candidate's text. Substantive shared
    # vocabulary (>=3 distinctive tokens) is treated as strong as a
    # company-name match — it's how we recover when Tavily doesn't
    # surface the company in the right /in/ result's snippet but DOES
    # capture the prospect's role keywords in the title.
    if bio_tokens:
        candidate_tokens = _distinctive_tokens(title + " " + snippet)
        overlap = bio_tokens & candidate_tokens
        if len(overlap) >= 3:
            score += 3
            verified = True
        elif len(overlap) >= 1:
            score += 1

    if name_tokens:
        slug = url.split("/in/", 1)[-1].rstrip("/").split("?")[0].lower()
        matches = sum(1 for tok in name_tokens if tok in slug)
        if matches and matches == len(name_tokens):
            score += 2
        elif matches:
            score += 1

    return score, verified


def _pick_github(results, name_tokens: list[str]) -> str | None:
    """Find a github.com/<user> URL in search results that plausibly belongs
    to the prospect.

    Heuristic: extract the first path segment after github.com, skip
    platform pages (orgs/marketplace/etc), and require either (a) the
    handle contains a token from the prospect's name, or (b) we have no
    name tokens at all. Without the name overlap a prospect search for
    "Jane Doe" could surface someone else's repo URL on the first page.
    """
    for r in results:
        for source_field in (r.url or "", r.snippet or ""):
            for m in _GITHUB_USER_RE.finditer(source_field):
                handle = m.group(1)
                if handle.lower() in _GITHUB_RESERVED:
                    continue
                if not name_tokens:
                    return handle
                handle_low = handle.lower()
                if any(tok in handle_low for tok in name_tokens):
                    return handle
    return None


def _pick_twitter(results, name_tokens: list[str]) -> str | None:
    if not name_tokens:
        return None
    for r in results:
        m = _TWITTER_RE.search(r.url or "")
        if not m:
            continue
        handle = m.group(1)
        if handle.lower() in _TWITTER_RESERVED:
            continue
        handle_low = handle.lower()
        if any(tok in handle_low for tok in name_tokens):
            return handle
    return None


def _pick_bio_snippet(results, full_name: str, company: str | None) -> str | None:
    """Pick the best descriptive snippet about the prospect.

    First pass prefers snippets that contain BOTH the prospect's name AND
    a distinctive company token. The previous implementation used a
    phrase-match (`"coditation systems" in snippet`) which was too strict
    for multi-word companies — verified live: even when "Coditation"
    appeared in a snippet, the literal "Coditation Systems" did not, so
    the first-pass match never fired and we silently fell to the
    name-only fallback. We now tokenize the company name, drop generic
    suffixes (`_GENERIC_COMPANY_TOKENS`), and match if any distinctive
    token appears.

    Second pass keeps the any-snippet-with-name fallback so we still
    return *something* informational when no result happens to mention
    the company in its preview text.
    """
    name_low = full_name.lower()
    company_tokens = _company_tokens(company)

    for r in results:
        snippet = (r.snippet or "").strip()
        if len(snippet) < 30:
            continue
        snip_low = snippet.lower()
        if name_low and name_low not in snip_low:
            continue
        if company_tokens and not any(tok in snip_low for tok in company_tokens):
            continue
        return snippet[:400]

    for r in results:
        snippet = (r.snippet or "").strip()
        if len(snippet) >= 30 and (not name_low or name_low in snippet.lower()):
            return snippet[:400]

    return None


def _pick_company_domain(results, company: str | None) -> str | None:
    """Find the company's homepage URL from search results.

    Scores each non-third-party host by how its registrable name aligns
    with the prospect's company tokens:
      apex match  ("coditation" == "coditation")     → +5
      starts-with ("coditationblog" starts "coditation") → +3
      contains    ("ibm-coditation" contains "coditation") → +1

    This means `coditation.com` beats `coditationsystems.com` beats
    `ibm-coditation-news.com` for the same company query — a real
    behavioural improvement over the previous "first containing host
    wins" rule.
    """
    company_tokens = _company_tokens(company)
    if not company_tokens:
        return None

    best_host: str | None = None
    best_score = 0
    for r in results:
        host = _hostname(r.url or "")
        if not host or _is_third_party(host):
            continue
        score = _score_host(host, company_tokens)
        if score > best_score:
            best_score = score
            best_host = host
    return best_host if best_score > 0 else None


def _score_host(host: str, company_tokens: list[str]) -> int:
    """Score how well a hostname matches the prospect's company.

    Looks at the registrable name (second-level part for *.com,
    *.io, *.ai, etc.). Multi-suffix TLDs like *.co.uk are not handled —
    internal CLI use is almost all single-suffix.
    """
    parts = host.split(".")
    if len(parts) < 2:
        return 0
    bare = parts[-2].lower()
    score = 0
    for tok in company_tokens:
        if bare == tok:
            score += 5
        elif bare.startswith(tok):
            score += 3
        elif tok in bare:
            score += 1
    return score


def _hostname(url: str) -> str | None:
    if not url:
        return None
    try:
        p = urlparse(url)
    except ValueError:
        return None
    host = (p.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host or None


def _is_third_party(host: str) -> bool:
    return any(host == tp or host.endswith("." + tp) for tp in _THIRD_PARTY_HOSTS)


def _domain_from_email(email: str) -> str | None:
    if not email or "@" not in email:
        return None
    d = email.split("@", 1)[1].strip().lower()
    if "." not in d:
        return None
    if d in _PERSONAL_EMAIL_DOMAINS:
        return None
    return d


def _normalize_blog_url(value: str) -> str | None:
    """GitHub stores user.blog as raw user-typed text. Most engineers type
    "patio11.com" or "https://www.foo.com" — both common. We add the
    https:// prefix when missing so downstream connectors can fetch it
    without further parsing."""
    s = value.strip()
    if not s:
        return None
    if not s.startswith(("http://", "https://")):
        s = f"https://{s}"
    return s


def _slug_to_domain(company: str) -> str | None:
    """Last-resort domain guess from the company name.

    Only fires when the company has exactly ONE distinctive token after
    filtering generic suffixes. Multi-token brands like "Coditation
    Systems" can't be reliably guessed (the previous `concat-everything`
    fallback produced `coditationsystems.com` when the real domain was
    `coditation.com`), so we return None and let the HITL panel /
    `--linkedin-url` flag fill it in.
    """
    tokens = _company_tokens(company)
    if len(tokens) != 1:
        return None
    return f"{tokens[0]}.com"


def github_token_from_env() -> str | None:
    return os.environ.get("GITHUB_TOKEN") or None

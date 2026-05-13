"""GitHub connector.

Pulls three layers of signal for a resolved github_username:
  1. Profile (bio, listed company, follower count) -- the static identity.
  2. Top 3 repos by stars: name, description, language, and a short README
     excerpt. This is the "what they actually ship" signal -- a stronger
     fingerprint than the bio.
  3. Recent public events: pushes, PRs, issues, repo creations. The "what
     they're doing right now" signal.
"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime

import httpx

from ..cache import Cache, get_default_cache
from ..models import Fact, IdentitySet, SourceData

_API = "https://api.github.com"
_GRAPHQL = "https://api.github.com/graphql"
# Bumped from 600 → 1500 chars on 2026-05-13: the dossier benefits from
# more context per top repo, and the cache absorbs the size cost.
_README_MAX_CHARS = 1500
# Activity feeds change on the hour scale; bios/repos move slowly. 6h is a
# pragmatic middle: a sales rep researching the same prospect twice in a
# morning won't pay twice, but yesterday's snapshot won't dominate today.
_CACHE_TTL_SECONDS = 6 * 60 * 60

_PINNED_QUERY = """
query($login: String!) {
  user(login: $login) {
    pinnedItems(first: 6, types: [REPOSITORY]) {
      nodes {
        ... on Repository {
          name
          nameWithOwner
          description
          url
          stargazerCount
          updatedAt
          pushedAt
          homepageUrl
          primaryLanguage { name }
        }
      }
    }
  }
}
""".strip()


class GitHubConnector:
    name = "github"

    def __init__(
        self,
        token: str | None = None,
        capture_raw: bool = False,
        cache: Cache | None = None,
    ) -> None:
        self.token = token
        self.capture_raw = capture_raw
        self.cache = cache if cache is not None else get_default_cache()

    def supports(self, identity: IdentitySet) -> bool:
        return identity.github_username is not None

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        username = identity.github_username
        if not username:
            return None

        bundle = self._cache_get(username)
        if bundle is None:
            bundle = await self._collect(username)
            if bundle is None:
                return None
            self._cache_set(username, bundle)

        facts = _build_facts(bundle, self.name)

        raw = None
        if self.capture_raw:
            raw = {
                "endpoints": {
                    "user": f"{_API}/users/{username}",
                    "events": f"{_API}/users/{username}/events/public",
                    "repos": f"{_API}/users/{username}/repos",
                },
                "user": bundle["user"],
                "events": bundle["events"],
                "top_repos": bundle["top_repos"],
                "readmes": bundle["readmes"],
            }
        return SourceData(source=self.name, facts=facts, raw=raw)

    async def _collect(self, username: str) -> dict | None:
        """Fetch the GitHub responses in parallel. Returns None on 404.

        When a token is available we also fire a GraphQL pinnedItems
        query — pinned repos reflect what the engineer actively wants
        you to see, more curated than top-by-stars (which often surfaces
        old viral toy projects). REST top-by-stars is the fallback for
        unauth'd runs and for users with no pinned items.
        """
        headers = {"Accept": "application/vnd.github+json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        async with httpx.AsyncClient(headers=headers, timeout=6.0) as client:
            user_resp = await client.get(f"{_API}/users/{username}")
            if user_resp.status_code == 404:
                return None
            user_resp.raise_for_status()
            user = user_resp.json()

            events_task = client.get(f"{_API}/users/{username}/events/public")
            repos_task = client.get(
                f"{_API}/users/{username}/repos",
                params={"sort": "updated", "per_page": "30"},
            )
            pinned_task = (
                _fetch_pinned_via_graphql(client, username)
                if self.token
                else None
            )

            tasks = [events_task, repos_task]
            if pinned_task is not None:
                tasks.append(pinned_task)
            results = await asyncio.gather(*tasks, return_exceptions=True)
            events_resp = results[0]
            repos_resp = results[1]
            pinned_repos = (
                results[2]
                if pinned_task is not None and not isinstance(results[2], Exception)
                else []
            )

            events = (
                events_resp.json()
                if not isinstance(events_resp, Exception)
                and events_resp.status_code == 200
                else []
            )
            all_repos = (
                repos_resp.json()
                if not isinstance(repos_resp, Exception)
                and repos_resp.status_code == 200
                else []
            )
            top_repos = (
                pinned_repos
                if pinned_repos
                else _pick_top_repos(all_repos, limit=3)
            )

            readme_results = await asyncio.gather(
                *(_fetch_readme(client, r["full_name"]) for r in top_repos),
                return_exceptions=True,
            )
        # Exceptions can't round-trip through JSON; collapse to None so the
        # cache can store the bundle.
        readmes = [r if isinstance(r, str) else None for r in readme_results]
        return {
            "user": user,
            "events": events,
            "top_repos": top_repos,
            "readmes": readmes,
        }

    def _cache_get(self, username: str) -> dict | None:
        value = self.cache.get(_cache_key(username))
        if isinstance(value, dict) and "user" in value:
            return value
        return None

    def _cache_set(self, username: str, bundle: dict) -> None:
        self.cache.set(_cache_key(username), bundle, ttl_seconds=_CACHE_TTL_SECONDS)


def _cache_key(username: str) -> str:
    return f"github:user:{username.lower()}"


def _build_facts(bundle: dict, source: str) -> list[Fact]:
    user = bundle["user"]
    events = bundle["events"]
    top_repos = bundle["top_repos"]
    readmes = bundle["readmes"]

    username = user.get("login") or ""
    profile_url = user.get("html_url") or f"https://github.com/{username}"

    facts: list[Fact] = []
    if user.get("bio"):
        facts.append(
            Fact(
                kind="Bio",
                content=user["bio"].strip(),
                source=source,
                raw_url=profile_url,
            )
        )
    if user.get("company"):
        facts.append(
            Fact(
                kind="Role",
                content=f"Listed company on GitHub: {user['company'].strip()}",
                source=source,
                raw_url=profile_url,
            )
        )
    public_repos = user.get("public_repos") or 0
    followers = user.get("followers") or 0
    if public_repos or followers:
        facts.append(
            Fact(
                kind="Achievement",
                content=f"GitHub presence: {public_repos} public repos, {followers} followers",
                source=source,
                raw_url=profile_url,
                confidence=0.7,
            )
        )

    for repo, readme in zip(top_repos, readmes):
        repo_url = repo.get("html_url") or f"https://github.com/{repo.get('full_name','')}"
        desc = (repo.get("description") or "").strip()
        language = (repo.get("language") or "").strip()
        stars = repo.get("stargazers_count") or 0
        updated = _parse_iso(repo.get("pushed_at") or repo.get("updated_at"))

        pieces: list[str] = []
        header = f"{repo.get('name','?')}"
        if stars:
            header += f" ({stars}★)"
        if language:
            header += f" [{language}]"
        pieces.append(header)
        if desc:
            pieces.append(desc)
        if isinstance(readme, str) and readme.strip():
            pieces.append(f"README: {readme.strip()}")

        content = " — ".join(pieces)
        if len(content) > 50:
            facts.append(
                Fact(
                    kind="Topic",
                    content=f"Top repo: {content}",
                    source=source,
                    raw_url=repo_url,
                    date=updated,
                    confidence=0.8 if desc or isinstance(readme, str) else 0.6,
                )
            )

    for ev in events[:15]:
        fact = _event_to_fact(ev, source)
        if fact:
            facts.append(fact)
        if sum(1 for f in facts if f.kind == "Activity") >= 5:
            break

    return facts


async def _fetch_pinned_via_graphql(
    client: httpx.AsyncClient, username: str
) -> list[dict]:
    """GraphQL pinned-items query, mapped to the same dict shape REST uses
    so downstream code (`_build_facts`, `_fetch_readme`, etc.) stays
    unchanged. Returns [] on any failure or when the user has no pins.
    """
    try:
        resp = await client.post(
            _GRAPHQL,
            json={"query": _PINNED_QUERY, "variables": {"login": username}},
        )
    except httpx.HTTPError:
        return []
    if resp.status_code != 200:
        return []
    try:
        data = resp.json()
    except Exception:
        return []
    nodes = (
        ((data or {}).get("data") or {}).get("user") or {}
    ).get("pinnedItems", {}).get("nodes") or []

    out: list[dict] = []
    for n in nodes:
        if not isinstance(n, dict) or not n.get("nameWithOwner"):
            continue
        out.append(_graphql_node_to_repo_dict(n))
    return out


def _graphql_node_to_repo_dict(node: dict) -> dict:
    return {
        "name": node.get("name"),
        "full_name": node.get("nameWithOwner"),
        "description": node.get("description"),
        "html_url": node.get("url"),
        "stargazers_count": node.get("stargazerCount") or 0,
        "updated_at": node.get("updatedAt"),
        "pushed_at": node.get("pushedAt"),
        "homepage": node.get("homepageUrl"),
        "language": (node.get("primaryLanguage") or {}).get("name"),
        "fork": False,
    }


def _pick_top_repos(repos: list[dict], *, limit: int) -> list[dict]:
    """Filter out forks; sort by stars desc, then recent push."""
    filtered = [r for r in repos if not r.get("fork", False)]
    filtered.sort(
        key=lambda r: (
            -(r.get("stargazers_count") or 0),
            -_iso_ts(r.get("pushed_at") or r.get("updated_at")),
        )
    )
    return filtered[:limit]


def _iso_ts(s: str | None) -> float:
    d = _parse_iso(s)
    return d.timestamp() if d else 0.0


async def _fetch_readme(client: httpx.AsyncClient, full_name: str) -> str | None:
    """Pull the repo's README and clip to _README_MAX_CHARS of body text."""
    if not full_name:
        return None
    try:
        resp = await client.get(f"{_API}/repos/{full_name}/readme")
    except httpx.HTTPError:
        return None
    if resp.status_code != 200:
        return None
    try:
        data = resp.json()
    except Exception:
        return None
    encoded = data.get("content") or ""
    encoding = data.get("encoding") or ""
    if encoding != "base64" or not encoded:
        return None
    try:
        raw = base64.b64decode(encoded).decode("utf-8", errors="replace")
    except Exception:
        return None
    cleaned = _clean_readme(raw)
    if not cleaned:
        return None
    if len(cleaned) <= _README_MAX_CHARS:
        return cleaned
    return cleaned[:_README_MAX_CHARS].rsplit(" ", 1)[0] + "…"


def _clean_readme(text: str) -> str:
    import re

    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)  # images
    text = re.sub(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)", "", text)  # badge links
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)  # heading hashes
    text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)  # code fences
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _event_to_fact(ev: dict, source: str) -> Fact | None:
    etype = ev.get("type")
    repo = (ev.get("repo") or {}).get("name") or ""
    payload = ev.get("payload") or {}
    created = ev.get("created_at")
    date = _parse_iso(created)
    repo_url = f"https://github.com/{repo}" if repo else "https://github.com"

    if etype == "PushEvent":
        commits = payload.get("commits") or []
        if not commits:
            return None
        msg = (commits[0].get("message") or "").splitlines()[0][:140]
        if not msg:
            return None
        return Fact(
            kind="Activity",
            content=f"Pushed to {repo}: {msg}",
            source=source,
            raw_url=repo_url,
            date=date,
        )
    if etype == "PullRequestEvent":
        pr = payload.get("pull_request") or {}
        title = (pr.get("title") or "")[:140]
        action = payload.get("action") or "updated"
        if not title:
            return None
        return Fact(
            kind="Activity",
            content=f"{action.capitalize()} PR in {repo}: {title}",
            source=source,
            raw_url=pr.get("html_url") or repo_url,
            date=date,
        )
    if etype == "IssuesEvent":
        issue = payload.get("issue") or {}
        title = (issue.get("title") or "")[:140]
        action = payload.get("action") or "updated"
        if not title:
            return None
        return Fact(
            kind="Activity",
            content=f"{action.capitalize()} issue in {repo}: {title}",
            source=source,
            raw_url=issue.get("html_url") or repo_url,
            date=date,
        )
    if etype == "CreateEvent" and payload.get("ref_type") == "repository":
        return Fact(
            kind="Activity",
            content=f"Created repository {repo}",
            source=source,
            raw_url=repo_url,
            date=date,
        )
    return None


def _parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None

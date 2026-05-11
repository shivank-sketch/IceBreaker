from datetime import datetime

import httpx

from ..models import Fact, IdentitySet, SourceData

_API = "https://api.github.com"


class GitHubConnector:
    name = "github"

    def __init__(self, token: str | None = None) -> None:
        self.token = token

    def supports(self, identity: IdentitySet) -> bool:
        return identity.github_username is not None

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        username = identity.github_username
        if not username:
            return None

        headers = {"Accept": "application/vnd.github+json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        async with httpx.AsyncClient(headers=headers, timeout=6.0) as client:
            user_resp = await client.get(f"{_API}/users/{username}")
            if user_resp.status_code == 404:
                return None
            user_resp.raise_for_status()
            user = user_resp.json()

            events_resp = await client.get(f"{_API}/users/{username}/events/public")
            events = events_resp.json() if events_resp.status_code == 200 else []

        facts: list[Fact] = []
        profile_url = user.get("html_url", f"https://github.com/{username}")

        if user.get("bio"):
            facts.append(
                Fact(
                    kind="Bio",
                    content=user["bio"].strip(),
                    source=self.name,
                    raw_url=profile_url,
                )
            )
        if user.get("company"):
            facts.append(
                Fact(
                    kind="Role",
                    content=f"Listed company on GitHub: {user['company'].strip()}",
                    source=self.name,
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
                    source=self.name,
                    raw_url=profile_url,
                    confidence=0.7,
                )
            )

        for ev in events[:15]:
            fact = _event_to_fact(ev, self.name)
            if fact:
                facts.append(fact)
            if sum(1 for f in facts if f.kind == "Activity") >= 5:
                break

        return SourceData(source=self.name, facts=facts, raw=None)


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

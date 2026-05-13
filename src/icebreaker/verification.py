"""Human-in-the-loop verification — field-by-field walk + connector preview.

Two interactive gates between identity resolution and connector fetch:

  1. ``verify_candidate()`` walks each identity field one at a time. For
     each field the user can:
        [a]ccept    keep the current value, advance
        [e]dit      type a new value, advance
        [r]e-search re-run identity enrichment with current edits applied;
                    walk restarts from field 1 so cascading changes show
        [c]lear     null the field, advance (hidden when value is None)
        [q]uit      abort the run

  2. ``preview_connectors()`` shows the exact URL or query each connector
     will fire and lets the user skip individual sources before they run.

Both are bypassed by ``--no-verify`` or auto-skipped if stdin isn't a TTY.
"""

from __future__ import annotations

import sys
from typing import Awaitable, Callable

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
from rich.text import Text

from . import web_search
from .alternatives import (
    Candidate,
    bio_alternatives,
    field_search_query,
    github_alternatives_from_search,
    github_user_alternatives,
    linkedin_alternatives,
    personal_url_alternatives,
    twitter_alternatives,
    website_alternatives,
)
from .models import IdentitySet


# (attr_on_IdentitySet, label_for_user, short_key_for_actions)
_FIELDS: list[tuple[str, str, str]] = [
    ("full_name", "Name", "name"),
    ("company", "Company", "company"),
    ("company_domain", "Website", "website"),
    ("personal_url", "Personal site", "personal"),
    ("linkedin_url", "LinkedIn", "linkedin"),
    ("github_username", "GitHub", "github"),
    ("twitter_handle", "Twitter/X", "twitter"),
    ("bio_snippet", "Bio snippet", "bio"),
]

# Fields that come straight from the user's prompt (not auto-discovery).
_PRIMARY_FIELDS = {"full_name", "company"}


class VerificationAborted(RuntimeError):
    """User rejected the candidate or aborted at some HITL gate."""


# ---------------------------------------------------------------------------
# Field-by-field identity verification
# ---------------------------------------------------------------------------


async def verify_candidate(
    identity: IdentitySet,
    *,
    re_enrich: Callable[[IdentitySet], Awaitable[IdentitySet]] | None = None,
    search_results: list | None = None,
    personal_url_candidates: list[str] | None = None,
    github_candidates: list[dict] | None = None,
    console: Console | None = None,
) -> IdentitySet:
    """Walk each identity field interactively. Returns the (possibly edited)
    identity once the user has confirmed every field.

    ``re_enrich`` is the async function used as a fallback when the
    user hits [r] on a field that doesn't have a tailored per-field
    search query (e.g. name / company come from the prompt).

    ``search_results`` is the raw web-search result list captured by
    enrichment. It powers two pieces of UX:
      1. Per-field "other candidates" displayed under the value, so the
         user can pick a different one by number instead of re-typing
         it from scratch.
      2. Per-field [r]e-search, which fires a tailored Tavily query
         (e.g. ``site:linkedin.com``) and merges new candidates into
         the alternatives list — without re-running everything.
    """
    c = console or Console()
    user_set: set[str] = set()
    results: list = list(search_results or [])
    personal_candidates: list[str] = list(personal_url_candidates or [])
    gh_candidates: list[dict] = list(github_candidates or [])

    c.print(_intro_panel())

    while True:
        idx = 0
        while idx < len(_FIELDS):
            attr, label, _ = _FIELDS[idx]
            alts = _alternatives_for(
                attr, identity, results,
                personal_candidates=personal_candidates,
                gh_candidates=gh_candidates,
            )
            action, picked_value = _prompt_field(
                identity, attr, label, idx + 1, len(_FIELDS),
                alternatives=alts,
                user_set=user_set,
                re_enrich_available=re_enrich is not None,
                console=c,
            )
            if action == "quit":
                raise VerificationAborted(
                    "User aborted verification. Re-run with a different "
                    "prompt or pass --no-verify to skip."
                )
            if action == "pick":
                # User selected one of the numbered alternatives. Apply
                # the value and stay on this field so they can confirm
                # / pick again / move on with [a].
                setattr(identity, attr, picked_value)
                user_set.add(attr)
                continue
            if action == "research":
                new_results = await _research_field(attr, identity, console=c)
                if new_results:
                    # Merge new results in front of existing so the new
                    # candidates surface first in the alternatives list.
                    results = _dedupe_results(new_results + results)
                    c.print(
                        f"  [cyan]Added {len(new_results)} fresh candidate(s) "
                        f"for {label}.[/]\n"
                    )
                    # Re-pick the field from the updated result set.
                    _re_pick_field(attr, identity, results)
                elif re_enrich is not None and field_search_query(attr, identity) is None:
                    # Falls back to full re-enrichment for fields like name /
                    # company that don't have a tailored search query.
                    c.print("[cyan]Re-running full enrichment...[/]")
                    identity = await re_enrich(identity)
                    user_set.clear()
                    c.print("[cyan]Done. Restarting walk.[/]")
                    idx = 0
                    break
                else:
                    c.print(f"  [dim]No new candidates surfaced for {label}.[/]\n")
                continue  # stay on this field
            # action == "accept" / "edit" / "clear" → advance to next
            idx += 1
        else:
            # `else` of the `while` clause runs only when the loop exits
            # normally (no break). `idx == len(_FIELDS)` here means the
            # walk completed through every field.
            return identity


def _prompt_field(
    identity: IdentitySet,
    attr: str,
    label: str,
    idx: int,
    total: int,
    *,
    alternatives: list[Candidate],
    user_set: set[str],
    re_enrich_available: bool,
    console: Console,
) -> tuple[str, str | None]:
    """Prompt the user about ONE field.

    Returns ``(action, picked_value)``. ``action`` is one of:
      "accept" / "edit" / "research" / "clear" / "pick" / "quit".
    ``picked_value`` is the chosen alternative's value when action is
    "pick", else None. Caller is responsible for setting the value on
    the identity (so action handling stays in one place).
    """
    while True:
        value = getattr(identity, attr, None)
        source = _source_label(attr, value, user_set)
        console.print(
            _field_panel(label, idx, total, attr, value, source, alternatives)
        )

        choices = ["a", "e"]
        # Numeric choices for picking an alternative by index. Tracked
        # separately so we can map them back to the candidate list.
        for i in range(1, len(alternatives) + 1):
            choices.append(str(i))
        if field_search_query(attr, identity) is not None or re_enrich_available:
            choices.append("r")
        if value is not None:
            choices.append("c")
        choices.append("q")

        console.print(_legend(choices, len(alternatives)))

        choice = Prompt.ask(
            "  >",
            choices=choices,
            default="a",
            show_default=False,
            console=console,
        )

        if choice == "a":
            return "accept", None
        if choice == "q":
            return "quit", None
        if choice == "r":
            return "research", None
        if choice == "c":
            setattr(identity, attr, None)
            user_set.add(attr)
            console.print(f"  [red]✗ {label} cleared[/]\n")
            return "clear", None
        if choice == "e":
            new_value = Prompt.ask(
                f"  new {label}",
                default=str(value) if value else "",
                console=console,
            )
            cleaned = _normalize(attr, new_value.strip())
            setattr(identity, attr, cleaned or None)
            user_set.add(attr)
            console.print(
                f"  [green]✓ {label} = {cleaned or '(cleared)'}[/]\n"
            )
            return "edit", None
        # Numeric: pick alternative #N
        if choice.isdigit():
            n = int(choice)
            if 1 <= n <= len(alternatives):
                picked = alternatives[n - 1]
                console.print(
                    f"  [green]✓ {label} ← option {n}: {picked.value[:80]}[/]\n"
                )
                return "pick", picked.value


def _intro_panel() -> Panel:
    body = Text(
        "Walk through each resolved field one-by-one. Accept the value, edit "
        "it, clear it, or trigger a re-search to re-run enrichment with your "
        "edits applied. Catch wrong anchors here — they silently poison the "
        "brief if they reach the connectors.",
        style="dim italic",
    )
    return Panel(
        body,
        title="[bold white on yellow]  CANDIDATE VERIFICATION  [/]",
        border_style="yellow",
        padding=(1, 2),
    )


def _field_panel(
    label: str,
    idx: int,
    total: int,
    attr: str,
    value: str | None,
    source: str,
    alternatives: list[Candidate],
) -> Panel:
    table = Table.grid(padding=(0, 2))
    table.add_column(style="dim cyan", no_wrap=True, justify="right")
    table.add_column(overflow="fold")

    table.add_row("value:", _format_value(attr, value))
    table.add_row("source:", Text(source, style="dim"))

    if alternatives:
        table.add_row("", Text(""))  # spacer
        table.add_row(
            "alternatives:",
            Text("(pick by number to override)", style="dim italic"),
        )
        for i, c in enumerate(alternatives, start=1):
            num = Text(f"[{i}]", style="bold yellow")
            line = Text()
            line.append(num)
            line.append(" ")
            line.append(c.value, style="cyan")
            line.append("\n    ")
            line.append(c.label, style="white")
            if c.detail and c.detail != c.label:
                line.append("\n    ")
                line.append(c.detail, style="dim")
            table.add_row("", line)

    return Panel(
        table,
        title=f"[bold yellow]Field {idx}/{total}: {label}[/]",
        border_style="yellow",
        padding=(1, 2),
    )


def _legend(choices: list[str], num_alternatives: int) -> Text:
    """Render the action key. Numeric choices collapse to '[1-N] pick' for
    readability instead of listing every individual digit."""
    word_for = {
        "a": "accept",
        "e": "edit",
        "r": "re-search",
        "c": "clear",
        "q": "quit",
    }
    legend = Text()
    for ch in choices:
        if ch.isdigit():
            continue  # render once below
        legend.append(f"[{ch}]", style="bold yellow")
        legend.append(f"{word_for[ch]}  ", style="dim")
    if num_alternatives > 0:
        legend.append(f"[1-{num_alternatives}]", style="bold yellow")
        legend.append("pick alt  ", style="dim")
    return legend


def _alternatives_for(
    attr: str,
    identity: IdentitySet,
    results: list,
    *,
    personal_candidates: list[str] | None = None,
    gh_candidates: list[dict] | None = None,
) -> list[Candidate]:
    """Per-field alternative candidates for HITL pickup.

    Most fields draw alternatives from raw web-search results; GitHub
    user_search and personal_url draw from sidecar lists captured by
    the enricher (the rejected API candidates and the full set of repo
    homepages, respectively).
    """
    name = (identity.full_name or "")
    name_tokens = [t.lower() for t in name.split() if len(t) >= 3]

    if attr == "personal_url":
        return personal_url_alternatives(
            personal_candidates or [], identity.personal_url
        )
    if attr == "github_username":
        # Merge two sources: the rejected API user-search candidates
        # (rich: name/company/bio), plus any github.com URLs found in
        # web-search results. API candidates are higher-signal so listed
        # first.
        api_alts = github_user_alternatives(
            gh_candidates or [], identity.github_username
        )
        web_alts = github_alternatives_from_search(
            results, identity.github_username, name_tokens
        )
        # De-dupe by login.
        seen = {a.value for a in api_alts}
        merged = list(api_alts)
        for a in web_alts:
            if a.value not in seen:
                merged.append(a)
                seen.add(a.value)
        return merged[:5]

    if not results:
        return []

    if attr == "linkedin_url":
        return linkedin_alternatives(results, identity.linkedin_url)
    if attr == "twitter_handle":
        return twitter_alternatives(
            results, identity.twitter_handle, name_tokens
        )
    if attr == "company_domain":
        return website_alternatives(
            results, identity.company_domain, identity.company
        )
    if attr == "bio_snippet":
        return bio_alternatives(results, identity.bio_snippet, name)
    return []


def _re_pick_field(attr: str, identity: IdentitySet, results: list) -> None:
    """Re-run the field's picker on the (possibly expanded) result set.
    Updates identity in-place. Used after [r]e-search merges new results."""
    # Avoid circular dependency at module load — import inside the function.
    from .identity_enricher import (
        _company_tokens,
        _distinctive_tokens,
        _pick_bio_snippet,
        _pick_company_domain,
        _pick_linkedin,
        _pick_twitter,
    )

    name = identity.full_name or ""
    name_tokens = [t.lower() for t in name.split() if len(t) >= 3]
    company_tokens = _company_tokens(identity.company)
    bio_tokens = (
        _distinctive_tokens(
            identity.bio_snippet,
            exclude=frozenset(name_tokens) if name_tokens else frozenset(),
        )
        if identity.bio_snippet
        else None
    )

    if attr == "linkedin_url":
        identity.linkedin_url = _pick_linkedin(
            results, name_tokens, identity.company, bio_snippet=identity.bio_snippet
        )
    elif attr == "twitter_handle":
        identity.twitter_handle = _pick_twitter(results, name_tokens)
    elif attr == "company_domain":
        identity.company_domain = _pick_company_domain(results, identity.company)
    elif attr == "bio_snippet":
        identity.bio_snippet = _pick_bio_snippet(results, name, identity.company)
    # github_username and personal_url need their own API/fetch paths;
    # not re-picked here.


async def _research_field(
    attr: str, identity: IdentitySet, *, console: Console
) -> list:
    """Run a tailored Tavily query for ONE field. Returns new
    SearchResult list (may be empty). Caller merges with existing."""
    query = field_search_query(attr, identity)
    if query is None:
        return []
    if not web_search.is_configured():
        console.print(
            "  [dim](web search not configured — re-search needs "
            "TAVILY_API_KEY or BRAVE_API_KEY in .env)[/]\n"
        )
        return []
    try:
        console.print(f"  [cyan]Searching: {query!r}...[/]")
        return await web_search.search(query, max_results=10)
    except Exception as e:
        console.print(f"  [red]Search failed: {e}[/]\n")
        return []


def _dedupe_results(results: list) -> list:
    """Remove duplicates by URL while preserving order (first occurrence wins)."""
    seen: set[str] = set()
    out = []
    for r in results:
        key = (r.url or "") + "::" + (r.title or "")
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def _source_label(attr: str, value: str | None, user_set: set[str]) -> str:
    if attr in user_set:
        return "user-set (this session)"
    if value is None:
        return "(not found by enrichment)"
    if attr in _PRIMARY_FIELDS:
        return "from prompt"
    return "auto-discovered"


def _format_value(attr: str, value: str | None) -> Text:
    if not value:
        return Text("(none)", style="dim red")
    if attr == "twitter_handle":
        return Text(f"@{value}", style="white")
    if attr == "bio_snippet":
        return Text(value, style="white italic")
    if attr == "company_domain":
        return Text(value, style="cyan")
    return Text(value, style="white")


def _normalize(attr: str, value: str) -> str:
    """Field-specific cleanup applied to user-typed input."""
    if not value:
        return ""
    if attr == "twitter_handle":
        value = value.lstrip("@")
        if "/" in value:
            value = value.rstrip("/").rsplit("/", 1)[-1]
        return value
    if attr == "company_domain":
        value = value.lower()
        if value.startswith("https://"):
            value = value[8:]
        elif value.startswith("http://"):
            value = value[7:]
        value = value.split("/", 1)[0]
        if value.startswith("www."):
            value = value[4:]
        return value
    return value


# ---------------------------------------------------------------------------
# Connector preview
# ---------------------------------------------------------------------------


def preview_connectors(
    connectors: list,
    identity: IdentitySet,
    *,
    console: Console | None = None,
) -> set[str]:
    """Show what each connector will fetch and let the user skip individual
    sources. Returns the set of connector names to skip (caller filters).
    """
    c = console or Console()
    skipped: set[str] = set()

    while True:
        c.print(_preview_panel(connectors, identity, skipped))
        c.print(
            Text.assemble(
                ("[g]", "bold yellow"), ("o  ", "dim"),
                ("[s] ", "bold yellow"), ("<name>  ", "dim"),
                ("[u]nskip ", "bold yellow"), ("<name>  ", "dim"),
                ("[q]", "bold yellow"), ("uit", "dim"),
            )
        )
        raw = Prompt.ask("  >", default="g", show_default=False, console=c).strip().lower()

        if raw in ("g", ""):
            return skipped
        if raw == "q":
            raise VerificationAborted("User aborted at connector preview.")
        if raw.startswith("s ") or raw.startswith("s\t"):
            name = raw[1:].strip()
            if not _toggle(name, connectors, skipped, add=True, console=c):
                continue
        elif raw.startswith("u ") or raw.startswith("u\t"):
            name = raw[1:].strip()
            if name in skipped:
                skipped.discard(name)
                c.print(f"  [green]✓ Re-enabled {name}[/]\n")
            else:
                c.print(f"  [dim]{name} wasn't skipped[/]\n")
        else:
            c.print(
                "  [dim]Type 'g' to proceed, 's <name>' to skip a source, "
                "'u <name>' to re-enable, 'q' to abort.[/]\n"
            )


def _toggle(
    name: str,
    connectors: list,
    skipped: set[str],
    *,
    add: bool,
    console: Console,
) -> bool:
    valid = {co.name for co in connectors}
    if name not in valid:
        console.print(
            f"  [red]Unknown connector: {name!r}. "
            f"Known: {', '.join(sorted(valid))}[/]\n"
        )
        return False
    if add:
        skipped.add(name)
        console.print(f"  [red]✗ Skipping {name}[/]\n")
    return True


def _preview_panel(connectors, identity: IdentitySet, skipped: set[str]) -> Panel:
    table = Table.grid(padding=(0, 2))
    table.add_column(no_wrap=True)
    table.add_column(style="bold cyan", no_wrap=True)
    table.add_column(overflow="fold")

    for co in connectors:
        if co.name in skipped:
            mark = Text("✗", style="bold red")
            preview = Text("(skipped — will not fetch)", style="dim red")
        elif not co.supports(identity):
            mark = Text("·", style="dim")
            preview = Text(_describe(co.name, identity, supported=False), style="dim")
        else:
            mark = Text("✓", style="green")
            preview = Text(_describe(co.name, identity, supported=True), style="white")
        table.add_row(mark, co.name, preview)

    return Panel(
        table,
        title="[bold yellow]Sources to fetch (preview)[/]",
        border_style="yellow",
        padding=(1, 2),
    )


def _describe(name: str, identity: IdentitySet, *, supported: bool) -> str:
    """Short human-readable description of what this connector will hit."""
    if not supported:
        return _why_unsupported(name, identity)

    if name == "github":
        return f"github.com/{identity.github_username} (profile + top repos + events)"
    if name == "linkedin":
        return identity.linkedin_url or "(no URL)"
    if name == "website":
        return f"https://{identity.company_domain}/ + /about /team /company /blog"
    if name == "personal_site":
        return identity.personal_url or "(no URL)"
    if name == "crunchbase":
        return f"crunchbase.com/organization/<slug-of-{identity.company!r}>"
    if name == "wikipedia":
        return f"REST search: {identity.full_name!r}"
    if name == "hackernews":
        q = f'"{identity.full_name}"'
        if identity.company:
            q += f' "{identity.company}"'
        return f"HN Algolia: {q}"
    if name == "googlenews":
        q = identity.full_name or ""
        if identity.company:
            q += f" {identity.company}"
        return f"Google News RSS: {q!r}"
    if name == "web_search":
        return "(no fetch — synthesizes a Bio fact from identity.bio_snippet)"
    return "(no preview available)"


def _why_unsupported(name: str, identity: IdentitySet) -> str:
    if name == "github" and not identity.github_username:
        return "(skipped: no GitHub username)"
    if name == "linkedin" and not identity.linkedin_url:
        return "(skipped: no LinkedIn URL)"
    if name == "website" and not identity.company_domain:
        return "(skipped: no company domain)"
    if name == "crunchbase" and not identity.company:
        return "(skipped: no company)"
    if name == "web_search" and not identity.bio_snippet:
        return "(skipped: no bio_snippet)"
    if name == "personal_site" and not identity.personal_url:
        return "(skipped: no personal URL)"
    return "(skipped: missing required identity fields)"


# ---------------------------------------------------------------------------


def is_tty() -> bool:
    """True iff stdin is interactive — both HITL gates need a real terminal."""
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False

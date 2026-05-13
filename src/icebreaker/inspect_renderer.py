"""Per-source data inspection.

Renders what each connector returned in its own panel + dumps a structured
JSON of every fact (kind, content, url, confidence, date, source) so the
user can see exactly what data each source is contributing -- before the
summarizer LLM gets called. Useful for:
  - debugging why a particular source returned nothing
  - confirming you're not wasting LLM tokens on irrelevant data
  - comparing how richly different sources cover the same prospect
"""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rich.console import Console, Group
from rich.padding import Padding
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from .models import IdentitySet, SourceData


def render_inspect(
    identity: IdentitySet,
    source_data: list[SourceData],
    sources_missed: list[str],
    *,
    console: Console | None = None,
    show_raw_preview: bool = False,
) -> None:
    c = console or Console()
    c.print(_identity_panel(identity))
    c.print()

    if not source_data:
        c.print(
            Panel(
                "[red]No source returned any data.[/]",
                title="[bold]PER-SOURCE INSPECTION[/]",
                border_style="red",
            )
        )
        return

    c.print(Rule("[bold white]PER-SOURCE DATA[/]", style="dim white"))
    c.print()
    for sd in source_data:
        c.print(_source_panel(sd, show_raw_preview=show_raw_preview))
        c.print()

    c.print(_summary_table(source_data, sources_missed))


def build_inspect_payload(
    identity: IdentitySet,
    source_data: list[SourceData],
    sources_missed: list[str],
    *,
    include_raw: bool = False,
) -> dict[str, Any]:
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "identity": _identity_to_dict(identity),
        "sources_hit": [sd.source for sd in source_data if sd.facts],
        "sources_missed": list(sources_missed),
        "sources": [_source_to_dict(sd, include_raw=include_raw) for sd in source_data],
    }


def write_inspect_json(payload: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")


def default_inspect_path(cache_dir: Path | None = None) -> Path:
    base = cache_dir or Path(".cache")
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return base / f"inspect-{ts}.json"


def default_raw_path(cache_dir: Path | None = None) -> Path:
    base = cache_dir or Path(".cache")
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return base / f"raw-{ts}.json"


def _identity_panel(identity: IdentitySet) -> Panel:
    table = Table.grid(padding=(0, 2))
    table.add_column(style="dim cyan", no_wrap=True, justify="right")
    table.add_column(no_wrap=False)

    rows: list[tuple[str, str | None]] = [
        ("Name", identity.full_name),
        ("Company", identity.company),
        ("Website", identity.company_domain),
        ("LinkedIn", identity.linkedin_url),
        ("GitHub", identity.github_username),
        ("Twitter/X", f"@{identity.twitter_handle}" if identity.twitter_handle else None),
        ("Email", identity.email),
        ("Bio snippet", identity.bio_snippet),
        ("Confidence", identity.confidence),
    ]
    for label, value in rows:
        if value:
            table.add_row(f"{label}:", Text(str(value), style="white"))
        else:
            table.add_row(f"{label}:", Text("(none)", style="dim red"))

    return Panel(
        table,
        title="[bold white on blue]  IDENTITY USED FOR FETCH  [/]",
        border_style="bright_blue",
        padding=(1, 2),
    )


def _source_panel(sd: SourceData, *, show_raw_preview: bool = False) -> Panel:
    rows: list = []

    if not sd.facts:
        rows.append(Text("(no facts returned)", style="dim red"))
    else:
        table = Table.grid(padding=(0, 1))
        table.add_column(style="cyan", no_wrap=True)
        table.add_column(no_wrap=False)
        table.add_column(style="dim yellow", no_wrap=True)
        table.add_column(style="dim", no_wrap=True)

        for f in sd.facts:
            kind_cell = Text(f"[{f.kind}]", style="bold cyan")
            content = _truncate(f.content, 110)
            conf_cell = Text(f"conf={f.confidence:.2f}", style="dim yellow")
            url_cell = Text(_short_url(f.raw_url, 60), style="dim")
            table.add_row(kind_cell, content, conf_cell, url_cell)
        rows.append(table)

    if show_raw_preview and sd.raw is not None:
        preview, size = _raw_preview(sd.raw)
        rows.append(Rule(style="dim"))
        rows.append(Text(f"raw ({size}): {preview}", style="dim italic"))

    border = "green" if sd.facts else "yellow"
    title_color = "green" if sd.facts else "yellow"
    label = "HIT" if sd.facts else "RAW-ONLY"
    title = (
        f"[bold white on {title_color}]  source: {sd.source}  [/]  "
        f"[dim]({len(sd.facts)} facts · {label})[/]"
    )
    return Panel(
        Padding(Group(*rows), (0, 1)),
        title=title,
        border_style=border,
        padding=(0, 1),
    )


def _raw_preview(raw: Any) -> tuple[str, str]:
    """Return (one-line preview, size hint) for a raw payload."""
    try:
        serialized = json.dumps(raw, default=str)
    except TypeError:
        serialized = str(raw)
    size = f"{len(serialized):,} chars"
    preview = serialized.replace("\n", " ").replace("\r", " ")[:160]
    if len(serialized) > 160:
        preview += "…"
    return preview, size


def _summary_table(
    source_data: list[SourceData], sources_missed: list[str]
) -> Group:
    table = Table(title=None, show_header=True, header_style="bold dim white")
    table.add_column("Source", style="bold white")
    table.add_column("Status", style="white")
    table.add_column("Facts", justify="right", style="white")
    table.add_column("Kinds", style="dim")

    for sd in source_data:
        kinds = sorted({f.kind for f in sd.facts})
        if sd.facts:
            status_text = Text("HIT", style="bold green")
        else:
            status_text = Text("RAW-ONLY", style="bold yellow")
        table.add_row(
            sd.source,
            status_text,
            str(len(sd.facts)),
            ", ".join(kinds) if kinds else "—",
        )
    for name in sources_missed:
        table.add_row(name, Text("MISS", style="dim red"), "0", "—")

    return Group(
        Rule("[bold white]SUMMARY[/]", style="dim white"),
        Padding(table, (0, 2)),
    )


def _identity_to_dict(identity: IdentitySet) -> dict[str, Any]:
    return {
        "full_name": identity.full_name,
        "company": identity.company,
        "company_domain": identity.company_domain,
        "email": identity.email,
        "linkedin_url": identity.linkedin_url,
        "github_username": identity.github_username,
        "twitter_handle": identity.twitter_handle,
        "bio_snippet": identity.bio_snippet,
        "confidence": identity.confidence,
    }


def _source_to_dict(sd: SourceData, *, include_raw: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "source": sd.source,
        "fact_count": len(sd.facts),
        "facts": [
            {
                "kind": f.kind,
                "content": f.content,
                "raw_url": f.raw_url,
                "confidence": f.confidence,
                "date": f.date.isoformat() if f.date else None,
                "source": f.source,
            }
            for f in sd.facts
        ],
    }
    if include_raw:
        out["raw"] = sd.raw
    return out


def _truncate(s: str, n: int) -> str:
    s = (s or "").replace("\n", " ").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _short_url(url: str, n: int) -> str:
    if not url:
        return ""
    if "news.google.com/rss/articles/" in url:
        return "via news.google.com"
    if len(url) <= n:
        return url
    return url[: n - 1] + "…"


def _safe_asdict(obj: Any) -> Any:
    if is_dataclass(obj):
        return asdict(obj)
    return obj

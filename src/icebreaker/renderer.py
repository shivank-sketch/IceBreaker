import sys

from rich.console import Console, Group
from rich.padding import Padding
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from .models import Brief, Dossier, IceBreaker

_SECTION_STYLES: list[tuple[str, str, str]] = [
    ("hook", "HOOKS", "bold cyan"),
    ("talking_point", "TALKING POINTS", "bold green"),
    ("angle", "SUGGESTED ANGLES", "bold magenta"),
    ("watch_out", "WATCH-OUTS", "bold yellow"),
    ("question", "QUESTIONS TO ASK", "bold blue"),
]

_CONFIDENCE_STYLES = {
    "high": "bold green",
    "medium": "bold yellow",
    "low": "bold red",
}


class TerminalRenderer:
    def render(self, brief: Brief) -> None:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except (AttributeError, OSError):
            pass
        console = Console()

        console.print(_build_header(brief))
        console.print()
        if brief.dossier and (brief.dossier.profile or brief.dossier.key_points):
            console.print(_build_dossier_block(brief.dossier))
            console.print()
        console.print(_build_facts_block(brief))
        console.print()

        if brief.ice_breakers:
            grouped = _group_by_category(brief.ice_breakers)
            for category, header, style in _SECTION_STYLES:
                items = grouped.get(category, [])
                if not items:
                    continue
                console.print(Rule(f"[{style}]{header}[/]", style="dim white"))
                console.print(_build_section_items(items))
                console.print()
        else:
            console.print(Rule("[bold red]NO BRIEFING GENERATED[/]", style="dim red"))

        console.print(Rule(style="dim"))


def _build_header(brief: Brief) -> Panel:
    p = brief.prospect
    name = p.full_name or p.email or p.github_username or "Unknown prospect"

    title_line = Text()
    title_line.append(name.upper(), style="bold white")
    if p.company:
        title_line.append("  ·  ", style="dim")
        title_line.append(p.company, style="bold white")
    if p.github_username:
        title_line.append("  ·  ", style="dim")
        title_line.append(f"@{p.github_username}", style="dim cyan")

    confidence_style = _CONFIDENCE_STYLES.get(brief.confidence, "white")
    meta = Text()
    meta.append("confidence ", style="dim")
    meta.append(brief.confidence, style=confidence_style)
    meta.append("  ·  ", style="dim")
    meta.append(f"{len(brief.facts)} facts", style="white")
    meta.append("  ·  ", style="dim")
    meta.append(
        f"{len(brief.sources_hit)}/{len(brief.sources_hit) + len(brief.sources_missed)} sources hit",
        style="white",
    )

    sources_line = Text()
    sources_line.append("hit:    ", style="dim")
    sources_line.append(
        ", ".join(brief.sources_hit) if brief.sources_hit else "(none)",
        style="green",
    )
    if brief.sources_missed:
        sources_line.append("\nmissed: ", style="dim")
        sources_line.append(", ".join(brief.sources_missed), style="dim red")

    timestamp = Text(
        brief.generated_at.strftime("%Y-%m-%d %H:%M UTC"), style="dim italic"
    )

    body = Group(title_line, "", meta, "", sources_line, "", timestamp)

    return Panel(
        body,
        title="[bold white on blue]  ICEBREAK BRIEF  [/]",
        border_style="bright_blue",
        padding=(1, 2),
    )


def _build_dossier_block(dossier: Dossier) -> Group:
    rows: list = []
    if dossier.profile:
        rows.append(Padding(Text(dossier.profile, style="white"), (0, 2)))
    if dossier.key_points:
        rows.append(Text(""))
        kp_table = Table.grid(padding=(0, 1))
        kp_table.add_column(style="bold green", no_wrap=True)
        kp_table.add_column(no_wrap=False)
        for kp in dossier.key_points:
            kp_table.add_row("•", Text(kp, style="white"))
        rows.append(Padding(kp_table, (0, 2)))
    if dossier.uncertainties:
        rows.append(Text(""))
        u_table = Table.grid(padding=(0, 1))
        u_table.add_column(style="bold yellow", no_wrap=True)
        u_table.add_column(no_wrap=False)
        for u in dossier.uncertainties:
            u_table.add_row("!", Text(u, style="yellow"))
        rows.append(Padding(u_table, (0, 2)))
    if dossier.tone_hints:
        rows.append(Text(""))
        tone_line = Text("  tone: ", style="dim")
        tone_line.append(", ".join(dossier.tone_hints), style="dim italic cyan")
        rows.append(tone_line)
    return Group(
        Rule("[bold white]DOSSIER[/]", style="dim white"),
        *rows,
    )


def _build_facts_block(brief: Brief) -> Group:
    if not brief.facts:
        return Group(Rule("[bold dim]FACTS[/]", style="dim"), Padding("(none gathered)", (0, 4)))

    table = Table.grid(padding=(0, 1))
    table.add_column(style="dim cyan", no_wrap=True)
    table.add_column(no_wrap=False)
    table.add_column(style="dim", no_wrap=True)

    for f in brief.facts[:10]:
        kind_cell = Text(f"[{f.kind}]", style="cyan")
        content = _truncate(f.content, 80)
        source_cell = Text(f"({f.source})", style="dim italic")
        table.add_row(kind_cell, content, source_cell)

    return Group(
        Rule("[bold white]FACTS[/]", style="dim white"),
        Padding(table, (0, 2)),
    )


def _build_section_items(items: list[IceBreaker]) -> Padding:
    table = Table.grid(padding=(0, 1))
    table.add_column(style="bold white", no_wrap=True, justify="right")
    table.add_column()

    for i, item in enumerate(items, 1):
        cell = Text()
        cell.append(item.text + "\n", style="white")
        cites = _format_citations(item)
        if cites:
            cell.append(cites, style="dim cyan italic")
        table.add_row(f"{i}.", cell)
        table.add_row("", "")

    return Padding(table, (0, 2))


def _format_citations(item: IceBreaker) -> str:
    if not item.evidence:
        return ""
    seen: set[str] = set()
    parts: list[str] = []
    for ev in item.evidence:
        url = ev.raw_url
        if url in seen:
            continue
        seen.add(url)
        parts.append(f"{ev.source} → {_short_url(url)}")
        if len(parts) >= 3:
            break
    return "src: " + "  |  ".join(parts)


def _short_url(url: str, n: int = 70) -> str:
    if "news.google.com/rss/articles/" in url:
        return "via news.google.com"
    if len(url) <= n:
        return url
    return url[: n - 1] + "…"


def _group_by_category(items: list[IceBreaker]) -> dict[str, list[IceBreaker]]:
    out: dict[str, list[IceBreaker]] = {}
    for it in items:
        out.setdefault(it.category, []).append(it)
    return out


def _truncate(s: str, n: int) -> str:
    s = s.replace("\n", " ").strip()
    return s if len(s) <= n else s[: n - 1] + "…"

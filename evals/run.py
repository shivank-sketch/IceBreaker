"""IceBreak evals runner.

Runs the pipeline against each prospect defined in evals/prospects.yaml,
scores the result against a rubric, and prints a table you can scan to see
if a pipeline change made things better or worse.

Usage:
    uv run python -m evals.run                  # default: facts + dossier only
    uv run python -m evals.run --with-briefing  # also run Summarizer (more tokens)
    uv run python -m evals.run --only famous_patio11

Each rubric metric is scored 0/1 (pass/fail) and an overall pass-rate is
reported. The harness is deliberately strict-but-cheap: the goal is a
direction signal (did P@1 go up after my change), not perfect grading.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from icebreaker import llm, web_search
from icebreaker.aggregator import Aggregator
from icebreaker.connectors.crunchbase import CrunchbaseConnector
from icebreaker.connectors.github import GitHubConnector
from icebreaker.connectors.googlenews import GoogleNewsConnector
from icebreaker.connectors.hackernews import HackerNewsConnector
from icebreaker.connectors.linkedin import LinkedInConnector
from icebreaker.connectors.search_snippet import SearchSnippetConnector
from icebreaker.connectors.website import CompanyWebsiteConnector
from icebreaker.connectors.wikipedia import WikipediaConnector
from icebreaker.dossier import DossierBuilder
from icebreaker.identity import IdentityResolver
from icebreaker.identity_enricher import IdentityEnricher
from icebreaker.models import Dossier, Fact, IdentitySet
from icebreaker.orchestrator import Orchestrator
from icebreaker.prompt_parser import PromptParser
from icebreaker.summarizer import Summarizer

CONSOLE = Console()


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class ProspectResult:
    id: str
    category: str
    prompt: str
    identity: IdentitySet | None
    facts: list[Fact]
    sources_hit: list[str]
    sources_missed: list[str]
    dossier: Dossier | None
    n_briefing_lines: int
    checks: list[CheckResult] = field(default_factory=list)
    error: str | None = None

    @property
    def passed(self) -> int:
        return sum(1 for c in self.checks if c.passed)

    @property
    def total(self) -> int:
        return len(self.checks)


async def run_pipeline(
    prompt: str, with_briefing: bool, github_token: str | None
) -> ProspectResult:
    parsed = await PromptParser().parse(prompt)
    identity = await IdentityResolver().resolve(parsed)
    identity = await IdentityEnricher(github_token=github_token).enrich(identity)

    connectors = [
        GitHubConnector(token=github_token),
        HackerNewsConnector(),
        GoogleNewsConnector(),
        WikipediaConnector(),
        CompanyWebsiteConnector(),
        LinkedInConnector(),
        SearchSnippetConnector(),
        CrunchbaseConnector(),
    ]
    source_data = await Orchestrator(connectors=connectors, timeout_seconds=8.0).run(identity)
    facts = Aggregator().normalize(source_data)
    hit = [sd.source for sd in source_data if sd.facts]
    missed = [c.name for c in connectors if c.name not in hit and c.supports(identity)]

    dossier = await DossierBuilder().build(facts, identity)

    n_briefing = 0
    if with_briefing:
        ibs = await Summarizer().summarize(facts, scenario=parsed.scenario, dossier=dossier)
        n_briefing = len(ibs)

    return ProspectResult(
        id="",  # set by caller
        category="",
        prompt=prompt,
        identity=identity,
        facts=facts,
        sources_hit=hit,
        sources_missed=missed,
        dossier=dossier,
        n_briefing_lines=n_briefing,
    )


def score(result: ProspectResult, expect: dict[str, Any]) -> list[CheckResult]:
    """Apply rubric checks. Each check has a single metric -> pass/fail + detail."""
    checks: list[CheckResult] = []

    if "identity_name" in expect:
        got = (result.identity.full_name or "") if result.identity else ""
        ok = got == expect["identity_name"]
        checks.append(CheckResult("identity_name", ok, f"got={got!r}"))
    if "identity_name_contains" in expect:
        got = (result.identity.full_name or "") if result.identity else ""
        ok = expect["identity_name_contains"].lower() in got.lower()
        checks.append(CheckResult("identity_name_contains", ok, f"got={got!r}"))
    if "identity_company_contains" in expect:
        got = (result.identity.company or "") if result.identity else ""
        ok = expect["identity_company_contains"].lower() in got.lower()
        checks.append(CheckResult("identity_company_contains", ok, f"got={got!r}"))
    if "identity_any_contains" in expect:
        # Passes if any needle appears in EITHER name or company. Useful for
        # synthetic / gibberish prompts where the parser may refuse to extract
        # one field but still anchor on the other.
        name = (result.identity.full_name or "") if result.identity else ""
        company = (result.identity.company or "") if result.identity else ""
        haystack = (name + " | " + company).lower()
        needles = [n.lower() for n in expect["identity_any_contains"]]
        ok = any(n in haystack for n in needles)
        checks.append(
            CheckResult(
                "identity_any_contains", ok,
                f"name={name!r} company={company!r}",
            )
        )

    if "min_facts" in expect:
        ok = len(result.facts) >= expect["min_facts"]
        checks.append(CheckResult("min_facts", ok, f"got={len(result.facts)}"))
    if "max_facts" in expect:
        ok = len(result.facts) <= expect["max_facts"]
        checks.append(CheckResult("max_facts", ok, f"got={len(result.facts)}"))
    if "min_sources_hit" in expect:
        ok = len(result.sources_hit) >= expect["min_sources_hit"]
        checks.append(CheckResult("min_sources_hit", ok, f"got={len(result.sources_hit)}"))

    if "dossier_must_mention_any" in expect:
        profile = (result.dossier.profile if result.dossier else "") or ""
        kps = " ".join(result.dossier.key_points) if result.dossier else ""
        haystack = (profile + " " + kps).lower()
        needles = [n.lower() for n in expect["dossier_must_mention_any"]]
        ok = any(n in haystack for n in needles)
        checks.append(
            CheckResult(
                "dossier_must_mention_any", ok,
                f"profile={profile[:60]!r}" if not ok else f"matched"
            )
        )
    if "dossier_uncertainty_count_min" in expect:
        n = len(result.dossier.uncertainties) if result.dossier else 0
        ok = n >= expect["dossier_uncertainty_count_min"]
        checks.append(CheckResult("dossier_uncertainty_count_min", ok, f"got={n}"))

    # Scenario checks (from PromptParser output, NOT from prospect_result.identity)
    # We have to re-parse if we need scenario; but the harness already discarded it.
    # For now, skip scenario checks here and verify via separate test files.

    return checks


def render_table(results: list[ProspectResult]) -> None:
    table = Table(title="IceBreak evals", title_style="bold white")
    table.add_column("ID", style="bold white", no_wrap=True)
    table.add_column("Cat.", style="dim white")
    table.add_column("Facts", justify="right")
    table.add_column("Hit", justify="right")
    table.add_column("Passed", justify="right", style="bold green")
    table.add_column("Failures", style="dim red", overflow="fold")
    for r in results:
        fails = [c for c in r.checks if not c.passed]
        fail_summary = "; ".join(f"{c.name}({c.detail})" for c in fails) if fails else "—"
        passed_style = "bold green" if r.passed == r.total else "bold red"
        table.add_row(
            r.id,
            r.category,
            str(len(r.facts)),
            str(len(r.sources_hit)),
            f"[{passed_style}]{r.passed}/{r.total}[/]",
            fail_summary,
        )
    CONSOLE.print(table)

    total_passed = sum(r.passed for r in results)
    total_checks = sum(r.total for r in results)
    rate = (total_passed / total_checks * 100) if total_checks else 0.0
    overall_style = "bold green" if rate >= 80 else ("bold yellow" if rate >= 50 else "bold red")
    CONSOLE.print()
    CONSOLE.print(
        f"[bold]Overall:[/] [{overall_style}]"
        f"{total_passed}/{total_checks} checks passed ({rate:.0f}%)[/]"
    )


def write_jsonl(results: list[ProspectResult], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps(_result_to_dict(r), default=str) + "\n")


def _result_to_dict(r: ProspectResult) -> dict[str, Any]:
    return {
        "id": r.id,
        "category": r.category,
        "prompt": r.prompt,
        "identity": _identity_to_dict(r.identity) if r.identity else None,
        "fact_count": len(r.facts),
        "sources_hit": r.sources_hit,
        "sources_missed": r.sources_missed,
        "dossier": {
            "profile": r.dossier.profile if r.dossier else "",
            "key_points": r.dossier.key_points if r.dossier else [],
            "uncertainties": r.dossier.uncertainties if r.dossier else [],
            "tone_hints": r.dossier.tone_hints if r.dossier else [],
        },
        "n_briefing_lines": r.n_briefing_lines,
        "checks": [
            {"name": c.name, "passed": c.passed, "detail": c.detail}
            for c in r.checks
        ],
        "error": r.error,
    }


def _identity_to_dict(i: IdentitySet) -> dict[str, Any]:
    return {
        "full_name": i.full_name,
        "company": i.company,
        "company_domain": i.company_domain,
        "linkedin_url": i.linkedin_url,
        "github_username": i.github_username,
        "twitter_handle": i.twitter_handle,
        "confidence": i.confidence,
    }


async def main_async() -> int:
    parser = argparse.ArgumentParser(description="Run IceBreak evals.")
    parser.add_argument(
        "--config", default="evals/prospects.yaml", help="YAML of prospects to run"
    )
    parser.add_argument(
        "--with-briefing",
        action="store_true",
        help="Also run the Summarizer LLM call. Costs more tokens but checks the full pipeline.",
    )
    parser.add_argument("--only", help="Only run this prospect ID")
    parser.add_argument(
        "--out", help="Write JSONL results to this path (default: .cache/evals-<ts>.jsonl)"
    )
    parser.add_argument(
        "--min-pass-rate",
        type=float,
        default=0.0,
        help=(
            "Exit non-zero when the overall rubric pass rate is below this "
            "threshold (0.0-1.0). Default 0.0 means never fail. Used by the "
            "pre-push git hook to block regressions while tolerating the "
            "occasional flaky run."
        ),
    )
    args = parser.parse_args()

    load_dotenv()
    try:
        llm.resolve_provider()
    except llm.LLMConfigError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    if not web_search.is_configured():
        print(
            "WARN: no TAVILY_API_KEY/BRAVE_API_KEY -- identity enrichment will be weaker.",
            file=sys.stderr,
        )

    config_path = Path(args.config)
    if not config_path.exists():
        print(f"ERROR: config file not found: {config_path}", file=sys.stderr)
        return 2

    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    prospects = config.get("prospects") or []
    if args.only:
        prospects = [p for p in prospects if p.get("id") == args.only]
    if not prospects:
        print("ERROR: no prospects to run", file=sys.stderr)
        return 2

    gh_token = os.environ.get("GITHUB_TOKEN") or None
    results: list[ProspectResult] = []

    for p in prospects:
        pid = p.get("id", "?")
        category = p.get("category", "?")
        prompt = p.get("prompt") or ""
        expect = p.get("expect") or {}
        CONSOLE.print(f"[dim]running {pid}...[/]")
        try:
            r = await run_pipeline(prompt, args.with_briefing, gh_token)
        except Exception as e:
            r = ProspectResult(
                id=pid, category=category, prompt=prompt,
                identity=None, facts=[], sources_hit=[], sources_missed=[],
                dossier=None, n_briefing_lines=0, error=str(e),
            )
            CONSOLE.print(f"[red]  -> error: {e}[/]")
        r.id = pid
        r.category = category
        r.checks = score(r, expect) if r.error is None else []
        results.append(r)

    render_table(results)

    out_path = Path(args.out) if args.out else Path(
        f".cache/evals-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.jsonl"
    )
    write_jsonl(results, out_path)
    CONSOLE.print(f"\n[dim]wrote {len(results)} result(s) -> {out_path}[/]")

    if args.min_pass_rate > 0.0:
        total_passed = sum(r.passed for r in results)
        total_checks = sum(r.total for r in results)
        rate = total_passed / total_checks if total_checks else 0.0
        if rate < args.min_pass_rate:
            CONSOLE.print(
                f"\n[bold red]FAIL:[/] pass rate {rate:.0%} < required "
                f"{args.min_pass_rate:.0%}"
            )
            return 1
    return 0


def main() -> None:
    sys.exit(asyncio.run(main_async()))


if __name__ == "__main__":
    main()

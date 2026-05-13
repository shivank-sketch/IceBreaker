import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from . import llm, web_search
from .aggregator import Aggregator
from .browser import BrowserSession
from .connectors.crunchbase import CrunchbaseConnector
from .connectors.crunchbase_browser import CrunchbaseBrowserConnector
from .connectors.github import GitHubConnector
from .connectors.googlenews import GoogleNewsConnector
from .connectors.hackernews import HackerNewsConnector
from .connectors.linkedin import LinkedInConnector
from .connectors.personal_site import PersonalSiteConnector
from .connectors.search_snippet import SearchSnippetConnector
from .connectors.website import CompanyWebsiteConnector
from .connectors.wikipedia import WikipediaConnector
from .identity import IdentityResolver
from .identity_enricher import IdentityEnricher
from .inspect_renderer import (
    build_inspect_payload,
    default_inspect_path,
    default_raw_path,
    render_inspect,
    write_inspect_json,
)
from .dossier import DossierBuilder
from .models import Brief, Fact
from .orchestrator import Orchestrator
from .prompt_parser import PromptParser
from .renderer import TerminalRenderer
from .summarizer import Summarizer
from .verification import (
    VerificationAborted,
    is_tty,
    preview_connectors,
    verify_candidate,
)


async def run(
    raw_prompt: str,
    github_override: str | None,
    linkedin_override: str | None,
    browse: bool,
    inspect: bool,
    no_verify: bool,
    capture_raw: bool,
) -> None:
    try:
        llm.resolve_provider()
    except llm.LLMConfigError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(2)

    print(f"[llm] using {llm.provider_name()}", file=sys.stderr)
    github_token = os.environ.get("GITHUB_TOKEN") or None

    print(f"[1/5] Parsing prompt: {raw_prompt!r}", file=sys.stderr)
    parsed = await PromptParser().parse(raw_prompt)

    if github_override:
        parsed.github_username = github_override
    if linkedin_override:
        parsed.linkedin_url = linkedin_override

    if not parsed.full_name and not parsed.company:
        print(
            "ERROR: Could not extract a person name or company from the prompt. "
            "Try something like: \"Patrick McKenzie at Stripe -- pitching observability\"",
            file=sys.stderr,
        )
        sys.exit(2)

    print(
        f"      -> name={parsed.full_name!r} company={parsed.company!r}",
        file=sys.stderr,
    )
    if parsed.scenario:
        sc = parsed.scenario
        bits: list[str] = []
        if sc.relationship and sc.relationship != "unknown":
            bits.append(f"relationship={sc.relationship}")
        if sc.tone and sc.tone != "unknown":
            bits.append(f"tone={sc.tone}")
        if sc.event_context:
            bits.append(f"event={sc.event_context!r}")
        if sc.pitching:
            bits.append(f"pitching={sc.pitching!r}")
        if bits:
            print(f"      -> scenario: {' | '.join(bits)}", file=sys.stderr)

    identity = await IdentityResolver().resolve(parsed)

    ws_provider = web_search.provider_name()
    print(
        f"[2/5] Resolving candidate via unified search "
        f"(GitHub API + web search [{ws_provider}], name+company together)...",
        file=sys.stderr,
    )
    enricher = IdentityEnricher(github_token=github_token)
    identity = await enricher.enrich(identity)
    if identity.github_username:
        print(f"      -> github={identity.github_username!r}", file=sys.stderr)
    if identity.linkedin_url:
        print(f"      -> linkedin={identity.linkedin_url!r}", file=sys.stderr)
    if identity.twitter_handle:
        print(f"      -> twitter=@{identity.twitter_handle}", file=sys.stderr)
    if identity.company_domain:
        print(f"      -> website={identity.company_domain!r}", file=sys.stderr)
    if identity.personal_url:
        print(f"      -> personal={identity.personal_url!r}", file=sys.stderr)
    if identity.bio_snippet:
        snippet_preview = identity.bio_snippet[:120].replace("\n", " ")
        print(f"      -> bio={snippet_preview!r}", file=sys.stderr)
    if not web_search.is_configured() and not identity.linkedin_url:
        print(
            "      (no TAVILY_API_KEY/BRAVE_API_KEY set; LinkedIn/X auto-discovery skipped)",
            file=sys.stderr,
        )

    # ----- Human-in-the-loop verification -----
    skip_connectors: set[str] = set()
    if not no_verify:
        if not is_tty():
            print(
                "      (stdin is not a TTY; skipping HITL verification. "
                "Use --no-verify to silence this.)",
                file=sys.stderr,
            )
        else:
            re_enricher = IdentityEnricher(github_token=github_token).enrich
            try:
                identity = await verify_candidate(
                    identity,
                    re_enrich=re_enricher,
                    search_results=enricher.last_search_results,
                    personal_url_candidates=enricher.last_personal_url_candidates,
                    github_candidates=enricher.last_github_candidates,
                )
            except VerificationAborted as e:
                print(f"ERROR: {e}", file=sys.stderr)
                sys.exit(3)

    browser: BrowserSession | None = None
    if browse:
        print("[browse] launching Edge with persistent profile...", file=sys.stderr)
        try:
            browser = await BrowserSession().start()
        except Exception as e:
            print(f"[browse] failed to launch Edge: {e}", file=sys.stderr)
            print("[browse] continuing without browser scraping.", file=sys.stderr)
            browser = None

    connectors = [
        GitHubConnector(token=github_token, capture_raw=capture_raw),
        HackerNewsConnector(capture_raw=capture_raw),
        GoogleNewsConnector(capture_raw=capture_raw),
        WikipediaConnector(capture_raw=capture_raw),
        CompanyWebsiteConnector(capture_raw=capture_raw),
        PersonalSiteConnector(capture_raw=capture_raw),
        LinkedInConnector(capture_raw=capture_raw),
        SearchSnippetConnector(capture_raw=capture_raw),
    ]
    if browser is not None:
        connectors.append(
            CrunchbaseBrowserConnector(session=browser, capture_raw=capture_raw)
        )
    else:
        connectors.append(CrunchbaseConnector(capture_raw=capture_raw))

    timeout = 60.0 if browser is not None else 8.0

    if not no_verify and is_tty():
        try:
            skip_connectors = preview_connectors(connectors, identity)
        except VerificationAborted as e:
            if browser is not None:
                await browser.close()
            print(f"ERROR: {e}", file=sys.stderr)
            sys.exit(3)
    if skip_connectors:
        connectors = [c for c in connectors if c.name not in skip_connectors]

    try:
        n_active = sum(1 for c in connectors if c.supports(identity))
        print(
            f"[3/5] Fetching from {n_active} sources (timeout {int(timeout)}s)...",
            file=sys.stderr,
        )
        orchestrator = Orchestrator(connectors=connectors, timeout_seconds=timeout)
        source_data = await orchestrator.run(identity)
    finally:
        if browser is not None:
            await browser.close()

    hit = [sd.source for sd in source_data if sd.facts]
    missed = [c.name for c in connectors if c.name not in hit and c.supports(identity)]

    if capture_raw:
        raw_payload = build_inspect_payload(
            identity, source_data, missed, include_raw=True
        )
        raw_path = default_raw_path()
        try:
            write_inspect_json(raw_payload, raw_path)
            print(f"[raw] Wrote raw per-source dump to {raw_path}", file=sys.stderr)
        except OSError as e:
            print(f"[raw] WARN: could not write raw dump: {e}", file=sys.stderr)

    if inspect:
        print(
            f"[inspect] Got data from {len(source_data)} source(s); "
            "skipping summarizer LLM call.",
            file=sys.stderr,
        )
        render_inspect(identity, source_data, missed, show_raw_preview=capture_raw)
        payload = build_inspect_payload(
            identity, source_data, missed, include_raw=capture_raw
        )
        out_path = default_inspect_path()
        try:
            write_inspect_json(payload, out_path)
            print(f"[inspect] Wrote structured dump to {out_path}", file=sys.stderr)
        except OSError as e:
            print(f"[inspect] WARN: could not write JSON dump: {e}", file=sys.stderr)
        return

    facts = Aggregator().normalize(source_data)
    print(
        f"[4/6] Got {len(facts)} facts from {len(source_data)} source(s).",
        file=sys.stderr,
    )

    print("[5/6] Synthesizing dossier...", file=sys.stderr)
    dossier = await DossierBuilder().build(facts, identity)
    if dossier.profile:
        preview = dossier.profile[:160].replace("\n", " ")
        print(f"      -> {preview}{'…' if len(dossier.profile) > 160 else ''}", file=sys.stderr)
    if dossier.uncertainties:
        for u in dossier.uncertainties:
            print(f"      ! uncertainty: {u}", file=sys.stderr)

    print("[6/6] Generating briefing...", file=sys.stderr)
    ice_breakers = await Summarizer().summarize(
        facts, scenario=parsed.scenario, dossier=dossier
    )

    brief = Brief(
        prospect=identity,
        facts=facts,
        ice_breakers=ice_breakers,
        sources_hit=hit,
        sources_missed=missed,
        generated_at=datetime.now(timezone.utc),
        confidence=_compute_confidence(hit, facts),
        dossier=dossier,
    )
    TerminalRenderer().render(brief)


def _compute_confidence(sources_hit: list[str], facts: list[Fact]) -> str:
    n_sources = len(sources_hit)
    n_facts = len(facts)
    has_bio = any(f.kind == "Bio" for f in facts)
    if n_sources >= 3 or n_facts >= 8 or (has_bio and n_sources >= 2):
        return "high"
    if n_sources >= 2 or n_facts >= 4 or has_bio:
        return "medium"
    return "low"


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(
        description=(
            "Generate a sales briefing for a prospect. "
            'Input is a free-text prompt, e.g. "Patrick McKenzie at Stripe -- pitching observability".'
        )
    )
    parser.add_argument(
        "prompt",
        nargs="*",
        help='Free-text prospect description (quote it: "Name at Company -- scenario")',
    )
    parser.add_argument("--github", help="Override: GitHub username")
    parser.add_argument("--linkedin-url", dest="linkedin_url", help="Override: LinkedIn URL")
    parser.add_argument(
        "--browse",
        action="store_true",
        help=(
            "Open Microsoft Edge with persistent profile to scrape Crunchbase "
            "(blocked by Cloudflare for plain HTTP). On first run, solve the "
            "Cloudflare challenge in the Edge window; cookies persist in "
            ".cache/edge-profile/ for later runs. LinkedIn is fetched via plain "
            "HTTP using public meta tags -- no login required."
        ),
    )
    parser.add_argument(
        "--inspect",
        action="store_true",
        help=(
            "Diagnostic mode: run the pipeline, render per-source facts in tables, "
            "and write a structured JSON dump to .cache/inspect-<timestamp>.json. "
            "Skips the summarizer LLM call -- useful for seeing what each source "
            "contributes without spending tokens."
        ),
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help=(
            "Skip the HITL candidate verification prompt. Required for "
            "non-interactive / scripted runs. Defaults to interactive verification."
        ),
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help=(
            "Capture the raw response from each connector (HTML, JSON, RSS, "
            "scraped text, etc.) and dump to .cache/raw-<timestamp>.json. "
            "Combine with --inspect to also see a raw preview line in each "
            "per-source panel. Useful for debugging which sources returned "
            "which payloads -- including MISS sources, which surface their "
            "outcome (authwall / cloudflare_challenge / http_error)."
        ),
    )
    args = parser.parse_args()

    raw = " ".join(args.prompt).strip()
    if not raw:
        parser.error("provide a free-text prospect prompt as the first argument")

    asyncio.run(
        run(
            raw,
            args.github,
            args.linkedin_url,
            args.browse,
            args.inspect,
            args.no_verify,
            args.raw,
        )
    )


if __name__ == "__main__":
    main()

import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone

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
from .connectors.website import CompanyWebsiteConnector
from .connectors.wikipedia import WikipediaConnector
from .identity import IdentityResolver
from .identity_enricher import IdentityEnricher
from .models import Brief, Fact
from .orchestrator import Orchestrator
from .prompt_parser import PromptParser
from .renderer import TerminalRenderer
from .summarizer import Summarizer


async def run(
    raw_prompt: str,
    github_override: str | None,
    linkedin_override: str | None,
    browse: bool,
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
            "Try something like: \"Patrick McKenzie at Stripe -- pitching API observability\"",
            file=sys.stderr,
        )
        sys.exit(2)

    print(
        f"      -> name={parsed.full_name!r} company={parsed.company!r} "
        f"scenario={parsed.scenario!r}",
        file=sys.stderr,
    )

    identity = await IdentityResolver().resolve(parsed)

    ws_provider = web_search.provider_name()
    print(
        f"[2/5] Enriching identity (GitHub via api, LinkedIn/X via web search [{ws_provider}])...",
        file=sys.stderr,
    )
    identity = await IdentityEnricher(github_token=github_token).enrich(identity)
    if identity.github_username:
        print(f"      -> github={identity.github_username!r}", file=sys.stderr)
    if identity.linkedin_url:
        print(f"      -> linkedin={identity.linkedin_url!r}", file=sys.stderr)
    if identity.twitter_handle:
        print(f"      -> twitter=@{identity.twitter_handle}", file=sys.stderr)
    if not web_search.is_configured() and not identity.linkedin_url:
        print(
            "      (no TAVILY_API_KEY/BRAVE_API_KEY set; LinkedIn/X auto-discovery skipped)",
            file=sys.stderr,
        )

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
        GitHubConnector(token=github_token),
        HackerNewsConnector(),
        GoogleNewsConnector(),
        WikipediaConnector(),
        CompanyWebsiteConnector(),
        LinkedInConnector(),
    ]
    if browser is not None:
        connectors.append(CrunchbaseBrowserConnector(session=browser))
    else:
        connectors.append(CrunchbaseConnector())

    timeout = 60.0 if browser is not None else 8.0

    try:
        print(
            f"[3/5] Fetching from {sum(1 for c in connectors if c.supports(identity))} sources"
            f" (timeout {int(timeout)}s)...",
            file=sys.stderr,
        )
        orchestrator = Orchestrator(connectors=connectors, timeout_seconds=timeout)
        source_data = await orchestrator.run(identity)
    finally:
        if browser is not None:
            await browser.close()

    facts = Aggregator().normalize(source_data)
    print(
        f"[4/5] Got {len(facts)} facts from {len(source_data)} source(s).",
        file=sys.stderr,
    )

    print("[5/5] Generating briefing...", file=sys.stderr)
    ice_breakers = await Summarizer().summarize(facts, scenario=parsed.scenario)

    hit = [sd.source for sd in source_data]
    missed = [c.name for c in connectors if c.name not in hit and c.supports(identity)]

    brief = Brief(
        prospect=identity,
        facts=facts,
        ice_breakers=ice_breakers,
        sources_hit=hit,
        sources_missed=missed,
        generated_at=datetime.now(timezone.utc),
        confidence=_compute_confidence(hit, facts),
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
    args = parser.parse_args()

    raw = " ".join(args.prompt).strip()
    if not raw:
        parser.error("provide a free-text prospect prompt as the first argument")

    asyncio.run(run(raw, args.github, args.linkedin_url, args.browse))


if __name__ == "__main__":
    main()

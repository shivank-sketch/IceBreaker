"""LinkedIn connector that uses an Edge browser with persistent cookies.

First run: the user logs in manually in the visible Edge window.
Subsequent runs: cookies persist in .cache/edge-profile, no interaction needed.
"""

import sys

from playwright.async_api import TimeoutError as PWTimeout

from ..browser import BrowserSession
from ..models import Fact, IdentitySet, SourceData

_LOGIN_WAIT_SECONDS = 240
_PROFILE_LOAD_MS = 25_000


class LinkedInBrowserConnector:
    name = "linkedin"

    def __init__(self, session: BrowserSession | None) -> None:
        self.session = session

    def supports(self, identity: IdentitySet) -> bool:
        return self.session is not None and bool(identity.linkedin_url)

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        if not self.session or not identity.linkedin_url:
            return None
        url = identity.linkedin_url

        page = await self.session.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=_PROFILE_LOAD_MS)
            await _wait_until_profile_visible(page, identity.linkedin_url)

            name = await _text(page, "h1")
            headline = await _text(page, "div.text-body-medium")
            location = await _text(
                page, "span.text-body-small.inline.t-black--light.break-words"
            )
            about = await _section_text(page, "#about")
            experience = await _section_text(page, "#experience")

            facts: list[Fact] = []
            if headline:
                facts.append(
                    Fact(
                        kind="Role",
                        content=f"LinkedIn headline: {headline}",
                        source=self.name,
                        raw_url=url,
                        confidence=0.95,
                    )
                )
            if name and location:
                facts.append(
                    Fact(
                        kind="Bio",
                        content=f"{name} -- {location}",
                        source=self.name,
                        raw_url=url,
                        confidence=0.9,
                    )
                )
            if about:
                facts.append(
                    Fact(
                        kind="Bio",
                        content=f"LinkedIn About: {about[:600]}",
                        source=self.name,
                        raw_url=url,
                        confidence=0.85,
                    )
                )
            if experience:
                facts.append(
                    Fact(
                        kind="Activity",
                        content=f"LinkedIn experience: {experience[:500]}",
                        source=self.name,
                        raw_url=url,
                        confidence=0.8,
                    )
                )

            return SourceData(source=self.name, facts=facts, raw=None) if facts else None
        finally:
            await page.close()


async def _wait_until_profile_visible(page, target_url: str) -> None:
    try:
        await page.wait_for_selector("h1", timeout=8_000)
        return
    except PWTimeout:
        pass

    cur_url = page.url
    if "/login" in cur_url or "authwall" in cur_url or "checkpoint" in cur_url:
        print(
            f"\n[linkedin] Please log in to LinkedIn in the Edge window, then return to {target_url}.",
            file=sys.stderr,
        )
        print(
            "[linkedin] Waiting up to 4 minutes for login to complete...",
            file=sys.stderr,
        )
        try:
            await page.wait_for_url(
                lambda u: "/in/" in u and "login" not in u and "authwall" not in u,
                timeout=_LOGIN_WAIT_SECONDS * 1000,
            )
        except PWTimeout:
            return
        try:
            await page.wait_for_selector("h1", timeout=15_000)
        except PWTimeout:
            return


async def _text(page, selector: str) -> str | None:
    try:
        el = await page.query_selector(selector)
        if not el:
            return None
        txt = (await el.inner_text()).strip()
        return txt or None
    except Exception:
        return None


async def _section_text(page, anchor_selector: str) -> str | None:
    try:
        anchor = await page.query_selector(anchor_selector)
        if not anchor:
            return None
        section = await anchor.evaluate_handle("e => e.closest('section')")
        if not section:
            return None
        txt = await section.evaluate("e => e.innerText")
        if not isinstance(txt, str):
            return None
        cleaned = " ".join(line.strip() for line in txt.splitlines() if line.strip())
        return cleaned or None
    except Exception:
        return None

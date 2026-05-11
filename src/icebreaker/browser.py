"""Edge browser session with persistent cookies for human-in-the-loop scraping.

Used by LinkedIn and Crunchbase connectors to scrape pages that block
unauthenticated/headless requests. On the first run the user logs into
LinkedIn and solves the Crunchbase Cloudflare challenge in a visible Edge
window; cookies are persisted in `.cache/edge-profile/` and reused on later
runs (no further interaction needed until the cookies expire).
"""

from __future__ import annotations

from pathlib import Path

from playwright.async_api import (
    BrowserContext,
    Page,
    Playwright,
    async_playwright,
)

_PROFILE_DIR = Path(".cache") / "edge-profile"
_VIEWPORT = {"width": 1280, "height": 900}


class BrowserSession:
    def __init__(self, profile_dir: Path = _PROFILE_DIR, headless: bool = False) -> None:
        self.profile_dir = profile_dir
        self.headless = headless
        self._pw: Playwright | None = None
        self._ctx: BrowserContext | None = None

    async def start(self) -> "BrowserSession":
        if self._ctx is not None:
            return self
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = await async_playwright().start()
        self._ctx = await self._pw.chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir.resolve()),
            channel="msedge",
            headless=self.headless,
            viewport=_VIEWPORT,
            args=["--disable-blink-features=AutomationControlled"],
        )
        return self

    async def new_page(self) -> Page:
        if self._ctx is None:
            raise RuntimeError("BrowserSession.start() was not called")
        return await self._ctx.new_page()

    async def close(self) -> None:
        if self._ctx is not None:
            try:
                await self._ctx.close()
            except Exception:
                pass
            self._ctx = None
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
            self._pw = None

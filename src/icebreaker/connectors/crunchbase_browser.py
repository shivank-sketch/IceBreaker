"""Crunchbase connector that uses the persistent Edge session.

Cloudflare blocks the plain HTTP path (verified: free scraping is impossible).
With a real browser, the user can solve the Cloudflare challenge once; the
clearance cookie persists in the Edge profile and unblocks subsequent runs.
"""

import re
import sys

from playwright.async_api import TimeoutError as PWTimeout

from ..browser import BrowserSession
from ..models import Fact, IdentitySet, SourceData

_CHALLENGE_WAIT_SECONDS = 180
_LOAD_TIMEOUT_MS = 30_000


class CrunchbaseBrowserConnector:
    name = "crunchbase"

    def __init__(
        self, session: BrowserSession | None, capture_raw: bool = False
    ) -> None:
        self.session = session
        self.capture_raw = capture_raw

    def supports(self, identity: IdentitySet) -> bool:
        return self.session is not None and bool(identity.company)

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        if not self.session:
            return None
        slug = _slug(identity.company or "")
        if not slug:
            return None
        url = f"https://www.crunchbase.com/organization/{slug}"

        page = await self.session.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=_LOAD_TIMEOUT_MS)
            ok = await _wait_past_challenge(page)
            if not ok:
                return None

            try:
                await page.wait_for_selector("h1, profile-name, [class*='profile-name']", timeout=8_000)
            except PWTimeout:
                return None

            name = await _text(page, "h1")
            description = await _meta(page, "og:description") or await _meta(page, "description")
            visible_text = await _safe_inner_text(page, "main") or ""

            founded = _extract_founded(visible_text)
            hq = _extract_headquarters(visible_text)
            employees = _extract_employees(visible_text)

            facts: list[Fact] = []
            bits: list[str] = []
            if name:
                bits.append(name)
            if founded:
                bits.append(f"founded {founded}")
            if hq:
                bits.append(f"HQ {hq}")
            if employees:
                bits.append(f"~{employees} employees")
            header_line = " · ".join(bits)
            if header_line:
                facts.append(
                    Fact(
                        kind="Topic",
                        content=f"Crunchbase: {header_line}",
                        source=self.name,
                        raw_url=url,
                        confidence=0.85,
                    )
                )
            if description:
                facts.append(
                    Fact(
                        kind="Topic",
                        content=f"Crunchbase tagline: {description[:300]}",
                        source=self.name,
                        raw_url=url,
                        confidence=0.8,
                    )
                )

            raw: dict | None = None
            if self.capture_raw:
                raw = {
                    "url": url,
                    "name": name,
                    "description": description,
                    "founded": founded,
                    "headquarters": hq,
                    "employees": employees,
                    "visible_text": visible_text,
                }
            if not facts and not raw:
                return None
            return SourceData(source=self.name, facts=facts, raw=raw)
        finally:
            await page.close()


async def _wait_past_challenge(page) -> bool:
    body = (await _safe_inner_text(page, "body") or "").lower()
    if "just a moment" in body or "verify you are human" in body or "challenge" in body:
        print(
            "\n[crunchbase] Cloudflare challenge -- please solve it in the Edge window. "
            "Waiting up to 3 minutes...",
            file=sys.stderr,
        )
        try:
            await page.wait_for_function(
                "() => !document.body.innerText.toLowerCase().includes('just a moment') "
                "&& !document.body.innerText.toLowerCase().includes('verify you are human')",
                timeout=_CHALLENGE_WAIT_SECONDS * 1000,
            )
            await page.wait_for_load_state("networkidle", timeout=15_000)
        except PWTimeout:
            return False
    return True


async def _text(page, selector: str) -> str | None:
    try:
        el = await page.query_selector(selector)
        if not el:
            return None
        txt = (await el.inner_text()).strip()
        return txt or None
    except Exception:
        return None


async def _safe_inner_text(page, selector: str) -> str | None:
    try:
        el = await page.query_selector(selector)
        if not el:
            return None
        return await el.inner_text()
    except Exception:
        return None


async def _meta(page, key: str) -> str | None:
    try:
        sel = f"meta[property='{key}'], meta[name='{key}']"
        el = await page.query_selector(sel)
        if not el:
            return None
        val = await el.get_attribute("content")
        return (val or "").strip() or None
    except Exception:
        return None


def _slug(company: str) -> str:
    s = company.lower().strip()
    s = re.sub(r"[\.,]", "", s)
    s = re.sub(r"\s+(inc|llc|ltd|corp|gmbh|co)\.?$", "", s)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s


def _extract_founded(text: str) -> str | None:
    m = re.search(r"Founded\s*(?:Date)?\s*[:\-]?\s*(\d{4})", text, re.IGNORECASE)
    return m.group(1) if m else None


def _extract_headquarters(text: str) -> str | None:
    m = re.search(r"Headquarters\s*Regions?\s*[:\-]?\s*([A-Za-z ,'\-]+?)(?:\n|\.)", text)
    if m:
        return m.group(1).strip()
    m = re.search(r"Headquarters\s*[:\-]\s*([A-Za-z ,'\-]+?)(?:\n|\.)", text)
    return m.group(1).strip() if m else None


def _extract_employees(text: str) -> str | None:
    m = re.search(r"Number of Employees\s*[:\-]?\s*([\d,\-+]+)", text, re.IGNORECASE)
    return m.group(1) if m else None

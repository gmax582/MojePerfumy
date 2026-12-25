"""Wspólne narzędzia pomocnicze dla parserów HTML w pakiecie `src.enrichment`."""

from __future__ import annotations

import re

from bs4 import BeautifulSoup, FeatureNotFound

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_STRONG_CF_MARKERS: tuple[str, ...] = (
    "attention required! | cloudflare",
    "cf-challenge",
    "__cf_chl_",
    "enable javascript and cookies",
    "verify you are human",
)
_TITLE_BLOCK_MARKERS: tuple[str, ...] = (
    "just a moment...",
    "just a moment…",
    "access denied",
    "too many requests",
    "attention required!",
    "cloudflare",
)


def make_soup(html: str) -> BeautifulSoup:
    """Parsuje HTML przez `lxml`, z bezpiecznym fallbackiem na wbudowany `html.parser`."""
    try:
        return BeautifulSoup(html, "lxml")
    except FeatureNotFound:
        return BeautifulSoup(html, "html.parser")


def is_soft_blocked(html: str) -> bool:
    """Wykrywa strony blokady Cloudflare / CAPTCHA / 429 zwracane ze statusem HTTP 200."""
    if not html:
        return False
    head_low = html[:4000].lower()
    if any(marker in head_low for marker in _STRONG_CF_MARKERS):
        return True
    m_title = _TITLE_RE.search(html[:16000].lower())
    if m_title is not None:
        title_txt = m_title.group(1)
        if any(marker in title_txt for marker in _TITLE_BLOCK_MARKERS):
            return True
    return len(html) < 8192 and ("access denied" in head_low or "too many requests" in head_low)

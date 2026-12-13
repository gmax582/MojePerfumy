"""Wspólne narzędzia pomocnicze dla parserów HTML w pakiecie `src.enrichment`."""

from __future__ import annotations

from bs4 import BeautifulSoup, FeatureNotFound

SOFT_BLOCK_MARKERS: tuple[str, ...] = (
    "just a moment...",
    "attention required! | cloudflare",
    "cf-challenge",
    "enable javascript and cookies",
    "access denied",
    "too many requests",
    "verify you are human",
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
    return any(marker in head_low for marker in SOFT_BLOCK_MARKERS)

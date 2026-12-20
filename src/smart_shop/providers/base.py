"""Marketplace provider protocol and shared parsing helpers."""

from __future__ import annotations

import re
from typing import Protocol
from urllib.parse import urlparse

from smart_shop.models import Marketplace, Product, ProductDetails, SortBy

_PRICE_CLEAN_RE = re.compile(r"[^\d.,-]")
_NUMBER_RE = re.compile(r"-?\d+(?:[.,]\d+)?")

_MARKETPLACE_DOMAIN_RULES: tuple[tuple[Marketplace, tuple[str, ...]], ...] = (
    ("mercadolivre", ("mercadolivre.com.br", "mercadolivre.com", "mercadolibre.com", "meli.la")),
    ("shopee", ("shopee.com.br", "shopee.com", "shp.ee")),
    ("amazon", ("amazon.com.br", "amazon.com", "amzn.to", "a.co")),
    ("aliexpress", ("aliexpress.com", "aliexpress.us", "s.click.aliexpress.com")),
)

_MARKETPLACE_NAME_RULES: tuple[tuple[Marketplace, tuple[str, ...]], ...] = (
    ("mercadolivre", ("mercado livre", "mercadolivre", "mercado libre", "mercadolibre")),
    ("shopee", ("shopee",)),
    ("amazon", ("amazon",)),
    ("aliexpress", ("aliexpress", "ali express")),
)


class MarketplaceProvider(Protocol):
    """Protocol implemented by marketplace search providers."""

    async def search(
        self,
        query: str,
        *,
        marketplaces: list[Marketplace],
        min_price: float | None = None,
        max_price: float | None = None,
        sort_by: SortBy = "best_value",
        free_shipping: bool = False,
        limit: int = 10,
    ) -> list[Product]: ...

    async def get_item_details(self, marketplace: Marketplace, product_id: str) -> ProductDetails: ...


def parse_brl_price(raw: str | float | int | None) -> float | None:
    """Parse BRL or US-formatted prices into a float.

    Examples:
        "R$ 1.299,90" -> 1299.9
        "1.299" -> 1299.0
        "1299,50" -> 1299.5
        "1299.90" -> 1299.9
        "R$ 49,90 - R$ 79,90" -> 49.9
        None -> None
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return round(val, 2) if val >= 0 else None

    text = str(raw).strip()
    if not text:
        return None

    # For price ranges, keep the first segment.
    if " - " in text or "–" in text or " a " in text.lower():
        text = re.split(r"\s[-–]\s|\s+a\s+", text, maxsplit=1, flags=re.IGNORECASE)[0]

    cleaned = _PRICE_CLEAN_RE.sub("", text)
    if not cleaned:
        return None

    has_dot = "." in cleaned
    has_comma = "," in cleaned

    try:
        if has_dot and has_comma:
            # Determine which separator is the decimal mark by its rightmost position.
            if cleaned.rfind(",") > cleaned.rfind("."):
                normalized = cleaned.replace(".", "").replace(",", ".")
            else:
                normalized = cleaned.replace(",", "")
            value = float(normalized)
        elif has_comma:
            parts = cleaned.split(",")
            if len(parts) == 2 and len(parts[1]) in (1, 2):
                normalized = f"{parts[0]}.{parts[1]}"
            elif all(len(p) == 3 for p in parts[1:]):
                normalized = "".join(parts)
            else:
                normalized = cleaned.replace(",", ".")
            value = float(normalized)
        elif has_dot:
            parts = cleaned.split(".")
            if len(parts) > 2:
                # Multiple dots are thousands separators (e.g. 1.299.000)
                if len(parts[-1]) in (1, 2):
                    normalized = "".join(parts[:-1]) + "." + parts[-1]
                else:
                    normalized = "".join(parts)
            elif len(parts) == 2 and len(parts[1]) == 3 and len(parts[0]) >= 1:
                # e.g. "1.299" in BRL formatting means 1299
                normalized = "".join(parts)
            else:
                normalized = cleaned
            value = float(normalized)
        else:
            match = _NUMBER_RE.search(cleaned)
            if not match:
                return None
            value = float(match.group(0))
    except ValueError:
        return None

    if value < 0:
        return None
    return round(value, 2)


def parse_int_count(raw: str | int | float | None) -> int | None:
    """Parse counts like '1,2 mil', '+500', '1.234', or 42 into an int."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    if isinstance(raw, float):
        return int(raw) if raw >= 0 else None

    text = str(raw).strip().lower()
    if not text:
        return None

    multiplier = 1
    if "mil" in text or re.search(r"\d\s*k\b", text):
        multiplier = 1000

    match = re.search(r"\d+(?:[.,]\d+)?", text)
    if not match:
        return None
    num_str = match.group(0)
    if multiplier == 1000:
        num_str = num_str.replace(",", ".")
        try:
            return int(float(num_str) * multiplier)
        except ValueError:
            return None

    digits = re.sub(r"[^\d]", "", num_str)
    return int(digits) if digits else None


def normalize_marketplace_name(source: str | None, url: str | None = None) -> Marketplace | None:
    """Map a merchant name or URL strictly to one of the 4 supported marketplaces."""
    if url:
        try:
            host = (urlparse(url).hostname or "").lower()
        except ValueError:
            host = ""
        if host:
            for mp, domains in _MARKETPLACE_DOMAIN_RULES:
                if any(host == d or host.endswith(f".{d}") for d in domains):
                    return mp
            # Fallback for country-TLD variants of mercadolivre/mercadolibre/shopee/aliexpress
            for mp, prefix in (
                ("mercadolivre", "mercadolivre."),
                ("mercadolivre", "mercadolibre."),
                ("shopee", "shopee."),
                ("aliexpress", "aliexpress."),
            ):
                if host.startswith(prefix) or f".{prefix}" in host:
                    return mp

    if source:
        lower = source.strip().lower()
        for mp, keywords in _MARKETPLACE_NAME_RULES:
            if any(k in lower for k in keywords):
                return mp

    return None


def compute_discount_pct(price: float | None, original_price: float | None) -> float | None:
    """Calculate discount percentage when both prices are valid."""
    if price is None or original_price is None or original_price <= price or original_price <= 0:
        return None
    return round(((original_price - price) / original_price) * 100.0, 1)

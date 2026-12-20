"""Core hybrid marketplace search, filtering, deduplication, and ranking engine."""

from __future__ import annotations

import asyncio
import logging
import math
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from smart_shop.config import Settings
from smart_shop.models import (
    ALL_MARKETPLACES,
    ComparisonResponse,
    Marketplace,
    Product,
    ProductDetails,
    SearchResponse,
    SortBy,
)
from smart_shop.providers.mercadolivre import MercadoLivreError, MercadoLivreProvider
from smart_shop.providers.serp import SerpProvider, SerpProviderError

logger = logging.getLogger(__name__)

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _normalize_url(url: str) -> str:
    try:
        parts = urlsplit(url.strip())
        # Strip query tracking parameters and fragments for deduplication
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), "", ""))
    except ValueError:
        return url.strip().lower()


def _title_key(title: str) -> str:
    cleaned = _NON_ALNUM_RE.sub(" ", title.lower()).strip()
    return " ".join(cleaned.split()[:10])


def _normalize_marketplaces(marketplaces: list[str] | None) -> list[Marketplace]:
    if not marketplaces:
        return list(ALL_MARKETPLACES)
    valid: list[Marketplace] = []
    for raw in marketplaces:
        key = raw.strip().lower().replace(" ", "")
        if key in ("ml", "mercadolibre", "mercadolivre"):
            mp: Marketplace = "mercadolivre"
        elif key in ("shopee",):
            mp = "shopee"
        elif key in ("amazon", "amazonbr"):
            mp = "amazon"
        elif key in ("aliexpress", "ali"):
            mp = "aliexpress"
        else:
            continue
        if mp not in valid:
            valid.append(mp)
    return valid or list(ALL_MARKETPLACES)


def _rank_products(products: list[Product], sort_by: SortBy) -> list[Product]:
    if not products:
        return []

    if sort_by == "relevance":
        return list(products)

    if sort_by == "price_asc":
        return sorted(
            products,
            key=lambda p: (p.price_brl is None, p.price_brl if p.price_brl is not None else float("inf")),
        )

    if sort_by == "price_desc":
        return sorted(
            products,
            key=lambda p: (p.price_brl is None, -(p.price_brl if p.price_brl is not None else 0.0)),
        )

    if sort_by == "rating":
        return sorted(
            products,
            key=lambda p: (
                p.rating is None,
                -(p.rating if p.rating is not None else 0.0),
                -(p.reviews_count or p.sold_count or 0),
                p.price_brl if p.price_brl is not None else float("inf"),
            ),
        )

    # best_value: weighted blend of normalized price competitiveness, rating, and social proof
    prices = [p.price_brl for p in products if p.price_brl is not None and p.price_brl > 0]
    min_p = min(prices) if prices else 0.0
    max_p = max(prices) if prices else 0.0
    price_span = max_p - min_p

    def value_score(p: Product) -> float:
        if p.price_brl is None or p.price_brl <= 0:
            price_score = 0.25
        elif price_span <= 0:
            price_score = 1.0
        else:
            price_score = 1.0 - ((p.price_brl - min_p) / price_span)

        rating_score = (p.rating / 5.0) if (p.rating is not None and p.rating > 0) else 0.65

        engagement = (p.reviews_count or 0) + (p.sold_count or 0)
        proof_score = min(1.0, math.log10(engagement + 1) / 3.0) if engagement > 0 else 0.2

        shipping_bonus = 0.08 if p.free_shipping else 0.0
        return (0.50 * price_score) + (0.30 * rating_score) + (0.20 * proof_score) + shipping_bonus

    return sorted(products, key=value_score, reverse=True)


class ShoppingEngine:
    """Orchestrates Mercado Livre API and SerpAPI/SearchAPI.io providers."""

    def __init__(
        self,
        settings: Settings,
        *,
        ml_provider: MercadoLivreProvider | None = None,
        serp_provider: SerpProvider | None = None,
    ) -> None:
        self._settings = settings
        self.ml = ml_provider if ml_provider is not None else MercadoLivreProvider(settings)
        self.serp = serp_provider if serp_provider is not None else SerpProvider(settings)

    def provider_status(self) -> dict[str, Any]:
        """Return configuration status of each provider and marketplace."""
        ml_api = self.ml.is_configured
        serp_ok = self.serp.is_configured
        return {
            "mercadolivre_official_api": ml_api,
            "serp_aggregator": serp_ok,
            "serp_backend": self.serp.backend,
            "marketplaces": {
                "mercadolivre": "official_api" if ml_api else ("serp" if serp_ok else "unconfigured"),
                "shopee": "serp" if serp_ok else "unconfigured",
                "amazon": "serp" if serp_ok else "unconfigured",
                "aliexpress": "serp" if serp_ok else "unconfigured",
            },
            "gemini_configured": bool(self._settings.gemini_api_key),
            "gemini_model": self._settings.gemini_model,
            "telegram_configured": bool(self._settings.telegram_bot_token),
        }

    def _deduplicate(self, products: list[Product]) -> list[Product]:
        seen_urls: set[str] = set()
        seen_titles: set[tuple[Marketplace, str]] = set()
        deduped: list[Product] = []

        for product in products:
            norm_url = _normalize_url(product.url)
            tkey = (product.marketplace, _title_key(product.title))
            if norm_url in seen_urls or tkey in seen_titles:
                continue
            seen_urls.add(norm_url)
            seen_titles.add(tkey)
            deduped.append(product)
        return deduped

    def _filter_products(
        self,
        products: list[Product],
        *,
        min_price: float | None = None,
        max_price: float | None = None,
        free_shipping: bool = False,
    ) -> list[Product]:
        filtered: list[Product] = []
        for p in products:
            if min_price is not None and (p.price_brl is None or p.price_brl < min_price):
                continue
            if max_price is not None and (p.price_brl is None or p.price_brl > max_price):
                continue
            if free_shipping and p.free_shipping is not True:
                continue
            filtered.append(p)
        return filtered

    async def search_products(
        self,
        query: str,
        *,
        marketplaces: list[str] | None = None,
        min_price: float | None = None,
        max_price: float | None = None,
        sort_by: SortBy = "best_value",
        free_shipping: bool = False,
        limit: int = 10,
    ) -> SearchResponse:
        requested = _normalize_marketplaces(marketplaces)
        clean_query = query.strip()
        if not clean_query:
            return SearchResponse(
                query=query,
                results=[],
                sources_used=[],
                warnings=["Query cannot be empty."],
            )

        warnings: list[str] = []
        sources_used: list[str] = []
        tasks: list[tuple[str, asyncio.Future[list[Product]] | Any]] = []

        serp_targets: list[Marketplace] = []
        for mp in requested:
            if mp == "mercadolivre" and self.ml.is_configured:
                tasks.append(
                    (
                        "mercadolivre_api",
                        self.ml.search(
                            clean_query,
                            marketplaces=["mercadolivre"],
                            min_price=min_price,
                            max_price=max_price,
                            sort_by=sort_by,
                            free_shipping=free_shipping,
                            limit=max(limit, 10),
                        ),
                    )
                )
            else:
                serp_targets.append(mp)

        if serp_targets:
            if self.serp.is_configured:
                tasks.append(
                    (
                        f"serp:{self.serp.backend}",
                        self.serp.search(
                            clean_query,
                            marketplaces=serp_targets,
                            min_price=min_price,
                            max_price=max_price,
                            sort_by=sort_by,
                            free_shipping=free_shipping,
                            limit=max(limit, 10),
                        ),
                    )
                )
            else:
                missing = ", ".join(serp_targets)
                warnings.append(
                    f"No SERP key configured (SERPAPI_API_KEY / SEARCHAPI_API_KEY); skipping: {missing}."
                )

        if not tasks:
            return SearchResponse(
                query=clean_query,
                results=[],
                sources_used=[],
                warnings=warnings or ["No marketplace providers are configured."],
            )

        outcomes = await asyncio.gather(*(coro for _, coro in tasks), return_exceptions=True)

        raw_products: list[Product] = []
        for (source_name, _), outcome in zip(tasks, outcomes):
            if isinstance(outcome, BaseException):
                logger.warning("Provider %s failed: %s", source_name, outcome)
                warnings.append(f"{source_name} error: {outcome}")
                continue
            sources_used.append(source_name)
            raw_products.extend(outcome)

        deduped = self._deduplicate(raw_products)
        filtered = self._filter_products(
            deduped,
            min_price=min_price,
            max_price=max_price,
            free_shipping=free_shipping,
        )
        ranked = _rank_products(filtered, sort_by)
        capped = ranked[: max(1, min(int(limit), 30))]

        return SearchResponse(
            query=clean_query,
            results=capped,
            sources_used=sources_used,
            warnings=warnings,
        )

    async def compare_product(
        self,
        product_name: str,
        *,
        marketplaces: list[str] | None = None,
        max_per_marketplace: int = 3,
    ) -> ComparisonResponse:
        requested = _normalize_marketplaces(marketplaces)
        search_res = await self.search_products(
            product_name,
            marketplaces=list(requested),
            sort_by="price_asc",
            limit=30,
        )

        by_marketplace: dict[str, list[Product]] = {}
        for mp in requested:
            items = [p for p in search_res.results if p.marketplace == mp]
            if items:
                by_marketplace[mp] = items[: max(1, min(int(max_per_marketplace), 10))]

        priced = [p for p in search_res.results if p.price_brl is not None and p.price_brl > 0]
        cheapest = min(priced, key=lambda p: p.price_brl or float("inf")) if priced else None

        rated = [p for p in search_res.results if p.rating is not None and p.rating > 0]
        best_rated = (
            max(
                rated,
                key=lambda p: (
                    p.rating or 0.0,
                    p.reviews_count or p.sold_count or 0,
                    -(p.price_brl or 0.0),
                ),
            )
            if rated
            else None
        )

        return ComparisonResponse(
            product_name=product_name.strip(),
            by_marketplace=by_marketplace,
            cheapest=cheapest,
            best_rated=best_rated,
            warnings=search_res.warnings,
        )

    async def get_product_details(self, marketplace: str, product_id: str) -> ProductDetails:
        normalized = _normalize_marketplaces([marketplace])[0]
        if normalized == "mercadolivre":
            if not self.ml.is_configured:
                raise MercadoLivreError("Mercado Livre official API credentials are not configured.")
            return await self.ml.get_item_details("mercadolivre", product_id)

        if self.serp.is_configured:
            return await self.serp.get_item_details(normalized, product_id)

        raise SerpProviderError(
            f"No configured provider supports detailed lookup for {normalized} ({product_id})."
        )

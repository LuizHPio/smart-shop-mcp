"""SerpAPI / SearchAPI.io provider targeting Brazilian Google Shopping & Amazon BR."""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Literal

import httpx

from smart_shop.config import Settings
from smart_shop.models import Marketplace, Product, ProductDetails, SortBy
from smart_shop.providers.base import (
    compute_discount_pct,
    normalize_marketplace_name,
    parse_brl_price,
    parse_int_count,
)

logger = logging.getLogger(__name__)

_ENDPOINTS: dict[Literal["serpapi", "searchapi"], str] = {
    "serpapi": "https://serpapi.com/search.json",
    "searchapi": "https://www.searchapi.io/api/v1/search",
}


class SerpProviderError(RuntimeError):
    """Raised when the configured SERP aggregator returns an error."""


class SerpProvider:
    """Hybrid search provider backed by SerpAPI or SearchAPI.io."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 20.0,
    ) -> None:
        self._settings = settings
        self._external_client = client
        self._timeout = timeout

    @property
    def backend(self) -> Literal["serpapi", "searchapi"] | None:
        return self._settings.serp_backend

    @property
    def is_configured(self) -> bool:
        return self._settings.has_serp

    async def _get_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._external_client is not None:
            return self._external_client, False
        return httpx.AsyncClient(timeout=self._timeout), True

    async def _fetch(self, params: dict[str, Any]) -> dict[str, Any]:
        backend = self.backend
        api_key = self._settings.active_serp_api_key
        if backend is None or not api_key:
            raise SerpProviderError("Neither SERPAPI_API_KEY nor SEARCHAPI_API_KEY is configured.")

        endpoint = _ENDPOINTS[backend]
        req_params = {**params, "api_key": api_key}

        client, owns_client = await self._get_client()
        try:
            resp = await client.get(endpoint, params=req_params)
            if resp.status_code >= 400:
                raise SerpProviderError(
                    f"{backend} returned {resp.status_code}: {resp.text[:300]}"
                )
            data = resp.json()
            if isinstance(data, dict) and data.get("error"):
                raise SerpProviderError(f"{backend} error: {data['error']}")
            return data
        finally:
            if owns_client:
                await client.aclose()

    def _stable_id(self, marketplace: Marketplace, raw_id: str | None, url: str) -> str:
        if raw_id:
            return str(raw_id).strip()
        digest = hashlib.sha1(url.encode("utf-8", errors="ignore")).hexdigest()[:12]
        return f"{marketplace}:{digest}"

    def _detect_free_shipping(self, item: dict[str, Any]) -> bool | None:
        delivery = item.get("delivery") or item.get("shipping")
        if not delivery:
            return None
        if isinstance(delivery, dict):
            delivery_text = " ".join(str(v) for v in delivery.values() if v)
        else:
            delivery_text = str(delivery)
        lower = delivery_text.lower()
        if any(token in lower for token in ("frete grátis", "frete gratis", "free delivery", "free shipping")):
            return True
        if "r$" in lower or "frete" in lower:
            return False
        return None

    def _parse_shopping_item(
        self,
        item: dict[str, Any],
        allowed: set[Marketplace],
    ) -> Product | None:
        source = str(item.get("source") or item.get("merchant") or item.get("seller") or "")
        url = str(
            item.get("product_link")
            or item.get("link")
            or item.get("url")
            or item.get("merchant_link")
            or ""
        ).strip()
        title = str(item.get("title") or "").strip()
        if not title or not url:
            return None

        marketplace = normalize_marketplace_name(source, url)
        if marketplace is None or marketplace not in allowed:
            return None

        price = parse_brl_price(item.get("extracted_price"))
        if price is None:
            price = parse_brl_price(item.get("price"))

        original_price = parse_brl_price(item.get("extracted_old_price"))
        if original_price is None:
            original_price = parse_brl_price(item.get("old_price"))

        rating_raw = item.get("rating")
        rating: float | None = None
        if rating_raw is not None:
            try:
                rating = round(float(str(rating_raw).replace(",", ".")), 2)
            except ValueError:
                rating = None

        reviews_count = parse_int_count(item.get("reviews"))
        raw_id = item.get("product_id") or item.get("position_id") or item.get("id")
        thumbnail = item.get("thumbnail") or item.get("image")

        condition = item.get("second_hand_condition") or item.get("condition")
        if condition:
            condition = str(condition).lower()

        return Product(
            id=self._stable_id(marketplace, str(raw_id) if raw_id else None, url),
            title=title,
            price_brl=price,
            original_price_brl=original_price,
            discount_pct=compute_discount_pct(price, original_price),
            marketplace=marketplace,
            seller=source or None,
            rating=rating,
            reviews_count=reviews_count,
            sold_count=None,
            free_shipping=self._detect_free_shipping(item),
            condition=condition,
            url=url,
            thumbnail_url=str(thumbnail) if thumbnail else None,
        )

    def _parse_amazon_item(self, item: dict[str, Any]) -> Product | None:
        title = str(item.get("title") or "").strip()
        url = str(item.get("link") or item.get("link_clean") or "").strip()
        if not title or not url:
            return None

        price_obj = item.get("price")
        price: float | None = None
        if isinstance(price_obj, dict):
            price = parse_brl_price(price_obj.get("value") or price_obj.get("raw"))
        else:
            price = parse_brl_price(item.get("extracted_price") or price_obj)

        orig_obj = item.get("price_strikethrough") or item.get("old_price")
        if isinstance(orig_obj, dict):
            original_price = parse_brl_price(orig_obj.get("value") or orig_obj.get("raw"))
        else:
            original_price = parse_brl_price(item.get("extracted_old_price") or orig_obj)

        rating_raw = item.get("rating")
        rating: float | None = None
        if rating_raw is not None:
            try:
                rating = round(float(str(rating_raw).replace(",", ".")), 2)
            except ValueError:
                rating = None

        reviews_count = parse_int_count(item.get("reviews") or item.get("ratings_total"))
        bought_past = parse_int_count(item.get("bought_last_month"))
        asin = item.get("asin") or item.get("id")
        is_prime = bool(item.get("is_prime")) if item.get("is_prime") is not None else None
        free_shipping = True if is_prime else self._detect_free_shipping(item)

        return Product(
            id=self._stable_id("amazon", str(asin) if asin else None, url),
            title=title,
            price_brl=price,
            original_price_brl=original_price,
            discount_pct=compute_discount_pct(price, original_price),
            marketplace="amazon",
            seller="Amazon BR",
            rating=rating,
            reviews_count=reviews_count,
            sold_count=bought_past,
            free_shipping=free_shipping,
            condition="new",
            url=url,
            thumbnail_url=str(item.get("thumbnail")) if item.get("thumbnail") else None,
        )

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
    ) -> list[Product]:
        allowed = set(marketplaces)
        if not allowed:
            return []

        params: dict[str, Any] = {
            "engine": "google_shopping",
            "q": query,
            "gl": "br",
            "hl": "pt",
            "location": "Brazil",
            "num": max(20, min(int(limit) * 4, 60)),
        }
        if min_price is not None and self.backend == "serpapi":
            params["tbs"] = self._build_serpapi_tbs(min_price, max_price)
        elif max_price is not None and self.backend == "serpapi":
            params["tbs"] = self._build_serpapi_tbs(min_price, max_price)

        data = await self._fetch(params)
        raw_items = data.get("shopping_results") or []

        results: list[Product] = []
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            parsed = self._parse_shopping_item(raw, allowed)
            if parsed is not None:
                results.append(parsed)

        # Supplement Amazon BR if requested and Google Shopping yielded fewer than 3 hits.
        amazon_count = sum(1 for p in results if p.marketplace == "amazon")
        if "amazon" in allowed and amazon_count < 3:
            try:
                amazon_items = await self._search_amazon_br(query)
                results.extend(amazon_items)
            except SerpProviderError as exc:
                logger.warning("Amazon BR supplement failed: %s", exc)

        return results

    def _build_serpapi_tbs(self, min_price: float | None, max_price: float | None) -> str:
        parts = ["mr:1", "price:1"]
        if min_price is not None:
            parts.append(f"ppr_min:{int(min_price)}")
        if max_price is not None:
            parts.append(f"ppr_max:{int(max_price)}")
        return ",".join(parts)

    async def _search_amazon_br(self, query: str) -> list[Product]:
        params: dict[str, Any] = {
            "engine": "amazon",
            "amazon_domain": "amazon.com.br",
        }
        if self.backend == "serpapi":
            params["k"] = query
        else:
            params["q"] = query

        data = await self._fetch(params)
        raw_items = data.get("organic_results") or data.get("results") or []
        products: list[Product] = []
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            parsed = self._parse_amazon_item(raw)
            if parsed is not None:
                products.append(parsed)
        return products

    async def get_item_details(self, marketplace: Marketplace, product_id: str) -> ProductDetails:
        if marketplace == "amazon" and len(product_id) == 10 and product_id.isalnum():
            data = await self._fetch(
                {
                    "engine": "amazon_product",
                    "asin": product_id,
                    "amazon_domain": "amazon.com.br",
                }
            )
            prod = data.get("product_results") or {}
            title = str(prod.get("title") or product_id)
            url = str(prod.get("link") or f"https://www.amazon.com.br/dp/{product_id}")
            price = parse_brl_price(prod.get("extracted_price") or prod.get("price"))
            original_price = parse_brl_price(prod.get("extracted_old_price") or prod.get("old_price"))
            return ProductDetails(
                id=product_id,
                title=title,
                price_brl=price,
                original_price_brl=original_price,
                discount_pct=compute_discount_pct(price, original_price),
                marketplace="amazon",
                seller="Amazon BR",
                rating=float(prod["rating"]) if prod.get("rating") is not None else None,
                reviews_count=parse_int_count(prod.get("reviews")),
                url=url,
                thumbnail_url=prod.get("thumbnails", [None])[0]
                if isinstance(prod.get("thumbnails"), list)
                else None,
                description=str(prod.get("description"))[:2000] if prod.get("description") else None,
                attributes={
                    str(k): str(v)
                    for k, v in (prod.get("product_details") or {}).items()
                    if isinstance(prod.get("product_details"), dict)
                },
            )

        raise SerpProviderError(
            f"Detailed lookup is not supported via {self.backend} for {marketplace} item '{product_id}'."
        )

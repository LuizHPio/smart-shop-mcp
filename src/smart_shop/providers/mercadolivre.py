"""Official Mercado Livre (MLB) REST API provider with automatic OAuth token refresh."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from smart_shop.config import Settings
from smart_shop.models import Marketplace, Product, ProductDetails, SortBy
from smart_shop.providers.base import compute_discount_pct, parse_brl_price, parse_int_count

logger = logging.getLogger(__name__)

ML_API_BASE = "https://api.mercadolibre.com"

_SORT_MAP: dict[SortBy, str] = {
    "price_asc": "price_asc",
    "price_desc": "price_desc",
    "relevance": "relevance",
    "best_value": "relevance",
    "rating": "relevance",
}


class MercadoLivreError(RuntimeError):
    """Raised when the Mercado Livre API returns an unrecoverable error."""


class MercadoLivreProvider:
    """Async client for Mercado Livre Brazil (`sites/MLB`)."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._settings = settings
        self._external_client = client
        self._timeout = timeout
        self._access_token: str | None = (
            settings.mercadolivre_access_token.strip()
            if settings.mercadolivre_access_token and settings.mercadolivre_access_token.strip()
            else None
        )
        self._refresh_token: str | None = (
            settings.mercadolivre_refresh_token.strip()
            if settings.mercadolivre_refresh_token and settings.mercadolivre_refresh_token.strip()
            else None
        )
        self._refresh_lock = asyncio.Lock()

    @property
    def is_configured(self) -> bool:
        return bool(self._access_token or self._can_refresh)

    @property
    def _can_refresh(self) -> bool:
        return bool(
            self._settings.mercadolivre_client_id
            and self._settings.mercadolivre_client_secret
            and self._refresh_token
        )

    async def _get_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._external_client is not None:
            return self._external_client, False
        return httpx.AsyncClient(timeout=self._timeout), True

    async def _refresh_access_token(self, client: httpx.AsyncClient) -> str:
        async with self._refresh_lock:
            if not self._can_refresh:
                raise MercadoLivreError(
                    "Mercado Livre token expired and refresh credentials are not configured."
                )
            resp = await client.post(
                f"{ML_API_BASE}/oauth/token",
                data={
                    "grant_type": "refresh_token",
                    "client_id": self._settings.mercadolivre_client_id,
                    "client_secret": self._settings.mercadolivre_client_secret,
                    "refresh_token": self._refresh_token,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if resp.status_code >= 400:
                raise MercadoLivreError(
                    f"Mercado Livre OAuth refresh failed ({resp.status_code}): {resp.text[:300]}"
                )
            data = resp.json()
            new_token = data.get("access_token")
            if not new_token:
                raise MercadoLivreError("Mercado Livre OAuth refresh response lacked access_token.")
            self._access_token = new_token
            if data.get("refresh_token"):
                self._refresh_token = data["refresh_token"]
            logger.info("Refreshed Mercado Livre OAuth access token.")
            return new_token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        client, owns_client = await self._get_client()
        try:
            if not self._access_token and self._can_refresh:
                await self._refresh_access_token(client)

            if not self._access_token:
                raise MercadoLivreError("Mercado Livre access token is not configured.")

            url = f"{ML_API_BASE}{path}"
            headers = {"Authorization": f"Bearer {self._access_token}"}
            resp = await client.request(method, url, params=params, headers=headers)

            if resp.status_code == 401 and self._can_refresh:
                logger.info("Mercado Livre returned 401; attempting OAuth refresh.")
                await self._refresh_access_token(client)
                headers = {"Authorization": f"Bearer {self._access_token}"}
                resp = await client.request(method, url, params=params, headers=headers)

            if resp.status_code >= 400:
                raise MercadoLivreError(
                    f"Mercado Livre API {path} failed ({resp.status_code}): {resp.text[:300]}"
                )
            return resp.json()
        finally:
            if owns_client:
                await client.aclose()

    def _parse_item(self, item: dict[str, Any]) -> Product | None:
        item_id = str(item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        url = str(item.get("permalink") or "").strip()
        if not item_id or not title or not url:
            return None

        price = parse_brl_price(item.get("price"))
        original_price = parse_brl_price(item.get("original_price"))
        discount_pct = compute_discount_pct(price, original_price)

        shipping = item.get("shipping") or {}
        free_shipping = shipping.get("free_shipping")
        if free_shipping is not None:
            free_shipping = bool(free_shipping)

        seller_info = item.get("seller") or {}
        seller = (
            seller_info.get("nickname")
            or item.get("official_store_name")
            or (f"Official Store {item['official_store_id']}" if item.get("official_store_id") else None)
        )

        # Reviews/rating may appear under `reviews` depending on endpoint response
        reviews = item.get("reviews") or {}
        rating = reviews.get("rating_average")
        if rating is not None:
            try:
                rating = round(float(rating), 2)
            except (TypeError, ValueError):
                rating = None
        reviews_count = parse_int_count(reviews.get("total"))
        sold_count = parse_int_count(item.get("sold_quantity"))

        condition_raw = item.get("condition")
        condition = str(condition_raw).lower() if condition_raw else None

        thumbnail = item.get("thumbnail") or item.get("secure_thumbnail")
        if isinstance(thumbnail, str) and thumbnail.startswith("http://"):
            thumbnail = "https://" + thumbnail[len("http://") :]

        return Product(
            id=item_id,
            title=title,
            price_brl=price,
            original_price_brl=original_price,
            discount_pct=discount_pct,
            marketplace="mercadolivre",
            seller=str(seller) if seller else None,
            rating=rating,
            reviews_count=reviews_count,
            sold_count=sold_count,
            free_shipping=free_shipping,
            condition=condition,
            url=url,
            thumbnail_url=str(thumbnail) if thumbnail else None,
        )

    async def search(
        self,
        query: str,
        *,
        marketplaces: list[Marketplace] | None = None,
        min_price: float | None = None,
        max_price: float | None = None,
        sort_by: SortBy = "best_value",
        free_shipping: bool = False,
        limit: int = 10,
    ) -> list[Product]:
        if marketplaces is not None and "mercadolivre" not in marketplaces:
            return []

        params: dict[str, Any] = {
            "q": query,
            "limit": max(1, min(int(limit), 50)),
            "sort": _SORT_MAP.get(sort_by, "relevance"),
        }
        if min_price is not None or max_price is not None:
            lo = f"{min_price:.2f}" if min_price is not None else "*"
            hi = f"{max_price:.2f}" if max_price is not None else "*"
            params["price"] = f"{lo}-{hi}"
        if free_shipping:
            params["shipping_cost"] = "free"

        data = await self._request("GET", "/sites/MLB/search", params=params)
        products: list[Product] = []
        for raw in data.get("results") or []:
            parsed = self._parse_item(raw)
            if parsed is not None:
                products.append(parsed)
        return products

    async def get_item_details(self, marketplace: Marketplace, product_id: str) -> ProductDetails:
        if marketplace != "mercadolivre":
            raise MercadoLivreError(f"Unsupported marketplace for MercadoLivreProvider: {marketplace}")

        item = await self._request("GET", f"/items/{product_id}")
        base = self._parse_item(item)
        if base is None:
            raise MercadoLivreError(f"Could not parse Mercado Livre item {product_id}.")

        description: str | None = None
        try:
            desc_data = await self._request("GET", f"/items/{product_id}/description")
            plain = desc_data.get("plain_text")
            if plain:
                description = str(plain).strip()[:2000]
        except MercadoLivreError:
            description = None

        attributes: dict[str, Any] = {}
        for attr in item.get("attributes") or []:
            name = attr.get("name")
            value = attr.get("value_name")
            if name and value:
                attributes[str(name)] = str(value)

        return ProductDetails(
            **base.model_dump(),
            description=description,
            available_quantity=parse_int_count(item.get("available_quantity")),
            warranty=str(item["warranty"]) if item.get("warranty") else None,
            attributes=attributes,
        )

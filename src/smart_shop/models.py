from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Marketplace = Literal["mercadolivre", "shopee", "amazon", "aliexpress"]
SortBy = Literal["best_value", "price_asc", "price_desc", "rating", "relevance"]

ALL_MARKETPLACES: tuple[Marketplace, ...] = (
    "mercadolivre",
    "shopee",
    "amazon",
    "aliexpress",
)

MARKETPLACE_LABELS: dict[Marketplace, str] = {
    "mercadolivre": "Mercado Livre",
    "shopee": "Shopee",
    "amazon": "Amazon BR",
    "aliexpress": "AliExpress",
}


class Product(BaseModel):
    """Normalized product listing across Brazilian marketplaces."""

    id: str
    title: str
    price_brl: float | None = None
    original_price_brl: float | None = None
    discount_pct: float | None = None
    marketplace: Marketplace
    seller: str | None = None
    rating: float | None = None
    reviews_count: int | None = None
    sold_count: int | None = None
    free_shipping: bool | None = None
    condition: str | None = None
    url: str
    thumbnail_url: str | None = None


class ProductDetails(Product):
    """Extended product information fetched on demand."""

    description: str | None = None
    available_quantity: int | None = None
    warranty: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class SearchResponse(BaseModel):
    """Result payload returned by `search_products`."""

    query: str
    results: list[Product] = Field(default_factory=list)
    sources_used: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ComparisonResponse(BaseModel):
    """Result payload returned by `compare_product`."""

    product_name: str
    by_marketplace: dict[str, list[Product]] = Field(default_factory=dict)
    cheapest: Product | None = None
    best_rated: Product | None = None
    warnings: list[str] = Field(default_factory=list)

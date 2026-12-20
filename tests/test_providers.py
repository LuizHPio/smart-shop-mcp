from __future__ import annotations

import httpx
import pytest
import respx

from smart_shop.config import Settings
from smart_shop.providers.base import (
    compute_discount_pct,
    normalize_marketplace_name,
    parse_brl_price,
    parse_int_count,
)
from smart_shop.providers.mercadolivre import ML_API_BASE, MercadoLivreProvider
from smart_shop.providers.serp import SerpProvider


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("R$ 1.299,90", 1299.90),
        ("R$ 49,90", 49.90),
        ("1.299", 1299.00),
        ("1299,50", 1299.50),
        ("1299.90", 1299.90),
        ("R$ 49,90 - R$ 79,90", 49.90),
        (250, 250.00),
        (199.95, 199.95),
        ("", None),
        (None, None),
        ("Grátis", None),
        (True, None),
    ],
)
def test_parse_brl_price(raw, expected):
    assert parse_brl_price(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1,2 mil", 1200),
        ("+500", 500),
        ("1.234", 1234),
        ("2k", 2000),
        (42, 42),
        (None, None),
        ("", None),
    ],
)
def test_parse_int_count(raw, expected):
    assert parse_int_count(raw) == expected


@pytest.mark.parametrize(
    ("source", "url", "expected"),
    [
        ("Mercado Livre", "https://produto.mercadolivre.com.br/MLB-123", "mercadolivre"),
        ("Loja Qualquer", "https://meli.la/abc", "mercadolivre"),
        ("Shopee Brasil", "https://shopee.com.br/item-1", "shopee"),
        ("Amazon.com.br", "https://www.amazon.com.br/dp/B012345678", "amazon"),
        ("AliExpress", "https://pt.aliexpress.com/item/123.html", "aliexpress"),
        ("Loja Obscura", "https://lojaobscura.com.br/produto", None),
        ("", "https://example.com", None),
    ],
)
def test_normalize_marketplace_name(source, url, expected):
    assert normalize_marketplace_name(source, url) == expected


def test_compute_discount_pct():
    assert compute_discount_pct(80.0, 100.0) == 20.0
    assert compute_discount_pct(100.0, 100.0) is None
    assert compute_discount_pct(120.0, 100.0) is None
    assert compute_discount_pct(None, 100.0) is None


@respx.mock
async def test_mercadolivre_search_and_401_refresh():
    settings = Settings(
        _env_file=None,
        mercadolivre_access_token="expired-token",
        mercadolivre_client_id="client-id",
        mercadolivre_client_secret="client-secret",
        mercadolivre_refresh_token="refresh-1",
    )
    provider = MercadoLivreProvider(settings)

    search_route = respx.get(f"{ML_API_BASE}/sites/MLB/search")
    search_route.side_effect = [
        httpx.Response(401, json={"message": "expired"}),
        httpx.Response(
            200,
            json={
                "results": [
                    {
                        "id": "MLB123456",
                        "title": "Fone Anker Soundcore Q30",
                        "price": 349.90,
                        "original_price": 499.90,
                        "permalink": "https://produto.mercadolivre.com.br/MLB-123456",
                        "thumbnail": "http://http2.mlstatic.com/thumb.jpg",
                        "condition": "new",
                        "sold_quantity": 250,
                        "shipping": {"free_shipping": True},
                        "seller": {"nickname": "ANKER_OFICIAL"},
                        "reviews": {"rating_average": 4.8, "total": 120},
                    }
                ]
            },
        ),
    ]
    refresh_route = respx.post(f"{ML_API_BASE}/oauth/token").mock(
        return_value=httpx.Response(
            200,
            json={"access_token": "fresh-token", "refresh_token": "refresh-2"},
        )
    )

    items = await provider.search("Anker Soundcore Q30", free_shipping=True, limit=5)

    assert refresh_route.called
    assert search_route.call_count == 2
    assert search_route.calls[1].request.headers["authorization"] == "Bearer fresh-token"
    assert len(items) == 1
    p = items[0]
    assert p.id == "MLB123456"
    assert p.marketplace == "mercadolivre"
    assert p.price_brl == 349.90
    assert p.discount_pct == 30.0
    assert p.free_shipping is True
    assert p.rating == 4.8
    assert p.reviews_count == 120
    assert p.sold_count == 250
    assert p.thumbnail_url == "https://http2.mlstatic.com/thumb.jpg"


@respx.mock
async def test_serpapi_filters_to_trusted_marketplaces_and_supplements_amazon():
    settings = Settings(_env_file=None, serpapi_api_key="serp-test-key")
    provider = SerpProvider(settings)

    respx.get("https://serpapi.com/search.json").side_effect = [
        httpx.Response(
            200,
            json={
                "shopping_results": [
                    {
                        "title": "Fone QCY HT05",
                        "source": "Shopee",
                        "product_link": "https://shopee.com.br/qcy-ht05",
                        "price": "R$ 189,90",
                        "extracted_price": 189.9,
                        "rating": 4.9,
                        "reviews": 1500,
                        "delivery": "Frete grátis",
                    },
                    {
                        "title": "Fone QCY HT05 Caro",
                        "source": "Loja Desconhecida Caríssima",
                        "product_link": "https://lojacara.com.br/qcy-ht05",
                        "price": "R$ 799,00",
                        "extracted_price": 799.0,
                    },
                    {
                        "title": "Fone QCY HT05 Ali",
                        "source": "AliExpress",
                        "product_link": "https://pt.aliexpress.com/item/100500.html",
                        "price": "R$ 149,50",
                        "rating": 4.7,
                        "reviews": 800,
                    },
                ]
            },
        ),
        # Amazon BR supplement because Google Shopping returned 0 Amazon items
        httpx.Response(
            200,
            json={
                "organic_results": [
                    {
                        "asin": "B09XYZ1234",
                        "title": "QCY HT05 MeloBuds ANC",
                        "link": "https://www.amazon.com.br/dp/B09XYZ1234",
                        "price": {"value": 219.9, "raw": "R$ 219,90"},
                        "rating": 4.6,
                        "ratings_total": 320,
                        "is_prime": True,
                    }
                ]
            },
        ),
    ]

    results = await provider.search(
        "QCY HT05",
        marketplaces=["shopee", "aliexpress", "amazon"],
        limit=10,
    )
    marketplaces_found = {p.marketplace for p in results}
    assert marketplaces_found == {"shopee", "aliexpress", "amazon"}
    assert all("lojacara" not in p.url for p in results)
    amazon_item = next(p for p in results if p.marketplace == "amazon")
    assert amazon_item.id == "B09XYZ1234"
    assert amazon_item.free_shipping is True


@respx.mock
async def test_searchapi_backend():
    settings = Settings(_env_file=None, searchapi_api_key="searchapi-test-key")
    provider = SerpProvider(settings)
    assert provider.backend == "searchapi"

    route = respx.get("https://www.searchapi.io/api/v1/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "shopping_results": [
                    {
                        "title": "Teclado Mecânico Akko",
                        "source": "Mercado Livre",
                        "link": "https://www.mercadolivre.com.br/teclado-akko",
                        "price": "R$ 299,90",
                        "rating": 4.9,
                        "reviews": 210,
                    },
                    {
                        "title": "Teclado Aleatório",
                        "source": "SiteRuim",
                        "link": "https://siteruim.com.br/akko",
                        "price": "R$ 999,00",
                    },
                ]
            },
        )
    )

    results = await provider.search("Teclado Akko", marketplaces=["mercadolivre"])
    assert route.called
    assert len(results) == 1
    assert results[0].marketplace == "mercadolivre"
    assert results[0].price_brl == 299.90

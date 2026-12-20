from __future__ import annotations

from unittest.mock import AsyncMock

from smart_shop.config import Settings
from smart_shop.engine import ShoppingEngine
from smart_shop.models import Product
from smart_shop.providers.mercadolivre import MercadoLivreError


def _make_product(
    pid: str,
    title: str,
    price: float,
    marketplace: str,
    *,
    rating: float | None = 4.5,
    reviews: int | None = 100,
    free_shipping: bool | None = True,
    url: str | None = None,
) -> Product:
    return Product(
        id=pid,
        title=title,
        price_brl=price,
        marketplace=marketplace,  # type: ignore[arg-type]
        rating=rating,
        reviews_count=reviews,
        free_shipping=free_shipping,
        url=url or f"https://{marketplace}.example.com/{pid}",
    )


async def test_engine_parallel_merge_dedup_filter_and_rank():
    settings = Settings(
        _env_file=None,
        mercadolivre_access_token="ml-tok",
        serpapi_api_key="serp-key",
    )
    ml_mock = AsyncMock()
    ml_mock.is_configured = True
    ml_mock.search.return_value = [
        _make_product(
            "MLB1",
            "Mouse Logitech G305",
            229.0,
            "mercadolivre",
            rating=4.9,
            reviews=1200,
            free_shipping=True,
            url="https://produto.mercadolivre.com.br/MLB1?tracking=1",
        ),
        _make_product(
            "MLB1-DUP",
            "Mouse Logitech G305",
            229.0,
            "mercadolivre",
            url="https://produto.mercadolivre.com.br/MLB1?tracking=2",
        ),
        _make_product(
            "MLB-EXP",
            "Mouse Logitech G305 Edição Cara",
            499.0,
            "mercadolivre",
        ),
    ]

    serp_mock = AsyncMock()
    serp_mock.is_configured = True
    serp_mock.backend = "serpapi"
    serp_mock.search.return_value = [
        _make_product("SH1", "Mouse Logitech G305 Shopee", 199.0, "shopee", rating=4.8, reviews=500),
        _make_product("AM1", "Mouse Logitech G305 Amazon", 249.0, "amazon", rating=4.9, reviews=2000, free_shipping=False),
    ]

    engine = ShoppingEngine(settings, ml_provider=ml_mock, serp_provider=serp_mock)

    res = await engine.search_products(
        "Logitech G305",
        max_price=300.0,
        free_shipping=True,
        sort_by="price_asc",
    )

    assert "mercadolivre_api" in res.sources_used
    assert "serp:serpapi" in res.sources_used
    assert res.warnings == []
    assert [p.id for p in res.results] == ["SH1", "MLB1"]


async def test_engine_handles_provider_failure_gracefully():
    settings = Settings(
        _env_file=None,
        mercadolivre_access_token="ml-tok",
        serpapi_api_key="serp-key",
    )
    ml_mock = AsyncMock()
    ml_mock.is_configured = True
    ml_mock.search.side_effect = MercadoLivreError("rate limited")

    serp_mock = AsyncMock()
    serp_mock.is_configured = True
    serp_mock.backend = "serpapi"
    serp_mock.search.return_value = [
        _make_product("AM1", "Kindle 11", 499.0, "amazon", rating=4.9, reviews=3000)
    ]

    engine = ShoppingEngine(settings, ml_provider=ml_mock, serp_provider=serp_mock)
    res = await engine.search_products("Kindle 11")

    assert len(res.results) == 1
    assert res.results[0].id == "AM1"
    assert any("mercadolivre_api" in w for w in res.warnings)


async def test_engine_compare_and_fallback_to_serp_for_ml():
    settings = Settings(_env_file=None, serpapi_api_key="serp-key")
    ml_mock = AsyncMock()
    ml_mock.is_configured = False

    serp_mock = AsyncMock()
    serp_mock.is_configured = True
    serp_mock.backend = "serpapi"
    serp_mock.search.return_value = [
        _make_product("MLB1", "Anker Q30 ML", 360.0, "mercadolivre", rating=4.9, reviews=900),
        _make_product("ALI1", "Anker Q30 Ali", 290.0, "aliexpress", rating=4.7, reviews=400),
        _make_product("AM1", "Anker Q30 Amazon", 399.0, "amazon", rating=4.8, reviews=1500),
    ]

    engine = ShoppingEngine(settings, ml_provider=ml_mock, serp_provider=serp_mock)
    status = engine.provider_status()
    assert status["marketplaces"]["mercadolivre"] == "serp"
    assert not ml_mock.search.called

    comp = await engine.compare_product("Anker Soundcore Q30")
    assert comp.cheapest is not None
    assert comp.cheapest.id == "ALI1"
    assert comp.best_rated is not None
    assert comp.best_rated.id == "MLB1"
    assert set(comp.by_marketplace.keys()) == {"mercadolivre", "aliexpress", "amazon"}


async def test_engine_best_value_ranking_prefers_fair_price_and_rating():
    settings = Settings(_env_file=None, serpapi_api_key="serp-key")
    ml_mock = AsyncMock()
    ml_mock.is_configured = False

    serp_mock = AsyncMock()
    serp_mock.is_configured = True
    serp_mock.backend = "serpapi"
    serp_mock.search.return_value = [
        _make_product("BAD", "Fone Caro", 900.0, "amazon", rating=3.2, reviews=5, free_shipping=False),
        _make_product("GOOD", "Fone Justo", 220.0, "shopee", rating=4.9, reviews=2000, free_shipping=True),
    ]

    engine = ShoppingEngine(settings, ml_provider=ml_mock, serp_provider=serp_mock)
    res = await engine.search_products("Fone", sort_by="best_value")
    assert [p.id for p in res.results] == ["GOOD", "BAD"]

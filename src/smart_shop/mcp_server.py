"""MCP server (mcp 2.x MCPServer) exposing Brazilian marketplace shopping tools."""

from __future__ import annotations

import argparse
from typing import Any

from mcp.server.mcpserver import MCPServer

from smart_shop.config import get_settings
from smart_shop.engine import ShoppingEngine
from smart_shop.models import SortBy


def create_mcp_server(engine: ShoppingEngine | None = None) -> MCPServer:
    """Create and configure the MCP server with all shopping tools."""
    shop_engine = engine if engine is not None else ShoppingEngine(get_settings())
    mcp = MCPServer("smart-shop-br")

    @mcp.tool()
    async def search_products(
        query: str,
        marketplaces: list[str] | None = None,
        min_price: float | None = None,
        max_price: float | None = None,
        sort_by: SortBy = "best_value",
        free_shipping: bool = False,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Search products on trusted Brazilian marketplaces (mercadolivre, shopee, amazon, aliexpress).

        Args:
            query: Search keywords in Portuguese or English (e.g. "fone bluetooth ANC QCY").
            marketplaces: Optional subset of ["mercadolivre", "shopee", "amazon", "aliexpress"].
            min_price: Minimum price in BRL.
            max_price: Maximum price in BRL.
            sort_by: One of "best_value", "price_asc", "price_desc", "rating", "relevance".
            free_shipping: If true, keep only offers with free shipping.
            limit: Maximum number of results to return (1-30).
        """
        resp = await shop_engine.search_products(
            query,
            marketplaces=marketplaces,
            min_price=min_price,
            max_price=max_price,
            sort_by=sort_by,
            free_shipping=free_shipping,
            limit=limit,
        )
        return resp.model_dump()

    @mcp.tool()
    async def compare_product(
        product_name: str,
        marketplaces: list[str] | None = None,
        max_per_marketplace: int = 3,
    ) -> dict[str, Any]:
        """Compare the same product model side by side across Mercado Livre, Shopee, Amazon BR, and AliExpress.

        Args:
            product_name: Exact model or product name to compare (e.g. "Anker Soundcore Q30").
            marketplaces: Optional subset of marketplaces to include.
            max_per_marketplace: Top offers to keep per marketplace (1-10).
        """
        resp = await shop_engine.compare_product(
            product_name,
            marketplaces=marketplaces,
            max_per_marketplace=max_per_marketplace,
        )
        return resp.model_dump()

    @mcp.tool()
    async def get_product_details(marketplace: str, product_id: str) -> dict[str, Any]:
        """Fetch detailed specs, description, and seller/warranty info for a specific listing.

        Args:
            marketplace: Marketplace name (e.g. "mercadolivre" or "amazon").
            product_id: Listing ID (e.g. "MLB123456789" or Amazon ASIN "B0XXXXXXXX").
        """
        details = await shop_engine.get_product_details(marketplace, product_id)
        return details.model_dump()

    @mcp.tool()
    async def provider_status() -> dict[str, Any]:
        """Report which marketplace providers and API keys are currently configured."""
        return shop_engine.provider_status()

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="smart-shop-mcp",
        description="Smart Shop BR FastMCP server (stdio or Streamable HTTP).",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="MCP transport mode (default: stdio).",
    )
    args = parser.parse_args()

    mcp = create_mcp_server()
    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()

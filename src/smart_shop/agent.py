"""Gemini Interactions API shopping agent with tool-calling loop and multimodal input."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from typing import Any

from google import genai

from smart_shop.config import Settings
from smart_shop.engine import ShoppingEngine

logger = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 5

SYSTEM_INSTRUCTION = """You are Smart Shop BR, a concise, sharp shopping assistant for Brazil.
Your job is to help the user find fair-priced, trustworthy products ONLY on these 4 marketplaces:
- Mercado Livre (mercadolivre)
- Shopee (shopee)
- Amazon BR (amazon)
- AliExpress (aliexpress)

Rules:
1. Always call `search_products` or `compare_product` before recommending products or prices. Never invent URLs, ratings, or prices.
2. When the user sends a photo of a product, identify the product/model and immediately search for fair-priced offers on the 4 marketplaces.
3. When the user sends a voice note, understand what they want in Portuguese or English and execute the search directly.
4. Reply in the same language the user used (usually Portuguese for Brazilian shoppers).
5. Show prices in BRL (e.g. R$ 249,90). Flag when an AliExpress listing is international and may include import taxes (Remessa Conforme / ICMS / imposto de importação) so the user can compare fairly against local stock.
6. Warn about suspiciously cheap listings, accessories masquerading as the main product, or low-rated sellers.
7. Keep responses mobile-friendly and scannable: lead with the best value pick, list 3–5 curated options with price, marketplace, shipping/rating, and direct clickable markdown links `[ver oferta](URL)`.
8. If a tool returns warnings about unconfigured providers, briefly mention which sources were unavailable.
"""

SHOPPING_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "search_products",
        "description": (
            "Search for products on trusted Brazilian marketplaces "
            "(mercadolivre, shopee, amazon, aliexpress). Returns normalized prices in BRL, "
            "ratings, shipping info, and direct URLs."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search keywords (e.g. 'fone bluetooth ANC QCY HT05').",
                },
                "marketplaces": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["mercadolivre", "shopee", "amazon", "aliexpress"],
                    },
                    "description": "Optional subset of marketplaces to query.",
                },
                "min_price": {
                    "type": "number",
                    "description": "Minimum price in BRL.",
                },
                "max_price": {
                    "type": "number",
                    "description": "Maximum price in BRL.",
                },
                "sort_by": {
                    "type": "string",
                    "enum": ["best_value", "price_asc", "price_desc", "rating", "relevance"],
                    "description": "Sort order for results. Defaults to best_value.",
                },
                "free_shipping": {
                    "type": "boolean",
                    "description": "If true, keep only offers with free shipping.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max number of results to return (1-30). Defaults to 10.",
                },
            },
            "required": ["query"],
        },
    },
    {
        "type": "function",
        "name": "compare_product",
        "description": (
            "Compare the same exact product model side by side across Mercado Livre, "
            "Shopee, Amazon BR, and AliExpress to find the cheapest and best-rated offers."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "product_name": {
                    "type": "string",
                    "description": "Exact product model name (e.g. 'Anker Soundcore Q30').",
                },
                "marketplaces": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["mercadolivre", "shopee", "amazon", "aliexpress"],
                    },
                    "description": "Optional subset of marketplaces to compare.",
                },
                "max_per_marketplace": {
                    "type": "integer",
                    "description": "Top offers per marketplace (1-10). Defaults to 3.",
                },
            },
            "required": ["product_name"],
        },
    },
    {
        "type": "function",
        "name": "get_product_details",
        "description": "Fetch full details, description, warranty, and attributes for a specific listing.",
        "parameters": {
            "type": "object",
            "properties": {
                "marketplace": {
                    "type": "string",
                    "enum": ["mercadolivre", "shopee", "amazon", "aliexpress"],
                    "description": "Marketplace identifier.",
                },
                "product_id": {
                    "type": "string",
                    "description": "Listing ID (e.g. 'MLB123456789' or Amazon ASIN).",
                },
            },
            "required": ["marketplace", "product_id"],
        },
    },
    {
        "type": "function",
        "name": "provider_status",
        "description": "Check which marketplace APIs and search aggregators are currently configured.",
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
]


class ShoppingAgent:
    """Multi-turn Gemini agent using the Interactions API (`client.interactions.create`)."""

    def __init__(
        self,
        settings: Settings,
        engine: ShoppingEngine,
        *,
        client: Any | None = None,
    ) -> None:
        self._settings = settings
        self._engine = engine
        self._client = client
        self._sessions: dict[str, str] = {}

    def _get_client(self) -> Any:
        if self._client is None:
            if not self._settings.gemini_api_key:
                raise RuntimeError("GEMINI_API_KEY is not configured.")
            self._client = genai.Client(api_key=self._settings.gemini_api_key)
        return self._client

    def reset_chat(self, chat_id: str | int) -> None:
        """Clear stored conversation state for a chat."""
        self._sessions.pop(str(chat_id), None)

    def get_previous_interaction_id(self, chat_id: str | int) -> str | None:
        return self._sessions.get(str(chat_id))

    async def _execute_tool(self, name: str, arguments: dict[str, Any] | None) -> str:
        args = arguments or {}
        try:
            if name == "search_products":
                result = await self._engine.search_products(
                    query=str(args.get("query", "")),
                    marketplaces=args.get("marketplaces"),
                    min_price=args.get("min_price"),
                    max_price=args.get("max_price"),
                    sort_by=args.get("sort_by", "best_value"),
                    free_shipping=bool(args.get("free_shipping", False)),
                    limit=int(args.get("limit", 10)),
                )
                return json.dumps(result.model_dump(), ensure_ascii=False)

            if name == "compare_product":
                result = await self._engine.compare_product(
                    product_name=str(args.get("product_name", "")),
                    marketplaces=args.get("marketplaces"),
                    max_per_marketplace=int(args.get("max_per_marketplace", 3)),
                )
                return json.dumps(result.model_dump(), ensure_ascii=False)

            if name == "get_product_details":
                result = await self._engine.get_product_details(
                    marketplace=str(args.get("marketplace", "")),
                    product_id=str(args.get("product_id", "")),
                )
                return json.dumps(result.model_dump(), ensure_ascii=False)

            if name == "provider_status":
                return json.dumps(self._engine.provider_status(), ensure_ascii=False)

            return json.dumps({"error": f"Unknown tool: {name}"}, ensure_ascii=False)
        except Exception as exc:
            logger.exception("Tool %s failed", name)
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    def _build_initial_input(
        self,
        text: str | None,
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
        audio_bytes: bytes | None = None,
        audio_mime_type: str = "audio/ogg",
    ) -> str | list[dict[str, Any]]:
        if image_bytes is None and audio_bytes is None:
            return text or ""

        parts: list[dict[str, Any]] = []
        if text:
            parts.append({"type": "text", "text": text})
        elif image_bytes is not None:
            parts.append(
                {
                    "type": "text",
                    "text": (
                        "Identify the product in this image and search for fair-priced offers "
                        "across Mercado Livre, Shopee, Amazon BR, and AliExpress."
                    ),
                }
            )
        elif audio_bytes is not None:
            parts.append(
                {
                    "type": "text",
                    "text": "Listen to this voice message and fulfill the shopping request.",
                }
            )

        if image_bytes is not None:
            parts.append(
                {
                    "type": "image",
                    "mime_type": image_mime_type,
                    "data": base64.b64encode(image_bytes).decode("ascii"),
                }
            )
        if audio_bytes is not None:
            parts.append(
                {
                    "type": "audio",
                    "mime_type": audio_mime_type,
                    "data": base64.b64encode(audio_bytes).decode("ascii"),
                }
            )
        return parts

    async def _create_interaction(
        self,
        *,
        interaction_input: str | list[dict[str, Any]],
        previous_interaction_id: str | None = None,
    ) -> Any:
        client = self._get_client()
        kwargs: dict[str, Any] = {
            "model": self._settings.gemini_model,
            "input": interaction_input,
            "tools": SHOPPING_TOOLS,
            "system_instruction": SYSTEM_INSTRUCTION,
        }
        if previous_interaction_id:
            kwargs["previous_interaction_id"] = previous_interaction_id

        return await asyncio.to_thread(client.interactions.create, **kwargs)

    async def reply(
        self,
        chat_id: str | int,
        text: str | None = None,
        *,
        image_bytes: bytes | None = None,
        image_mime_type: str = "image/jpeg",
        audio_bytes: bytes | None = None,
        audio_mime_type: str = "audio/ogg",
    ) -> str:
        """Process a user turn (text, photo, or voice note) and return the final text reply."""
        key = str(chat_id)
        prev_id = self._sessions.get(key)
        initial_input = self._build_initial_input(
            text,
            image_bytes=image_bytes,
            image_mime_type=image_mime_type,
            audio_bytes=audio_bytes,
            audio_mime_type=audio_mime_type,
        )

        interaction = await self._create_interaction(
            interaction_input=initial_input,
            previous_interaction_id=prev_id,
        )
        if getattr(interaction, "id", None):
            self._sessions[key] = interaction.id

        for _ in range(MAX_TOOL_ROUNDS):
            steps = getattr(interaction, "steps", None) or []
            function_calls = [s for s in steps if getattr(s, "type", None) == "function_call"]
            if not function_calls:
                break

            tool_results: list[dict[str, Any]] = []
            for call in function_calls:
                raw_args = getattr(call, "arguments", None)
                if isinstance(raw_args, str):
                    try:
                        parsed_args = json.loads(raw_args)
                    except json.JSONDecodeError:
                        parsed_args = {}
                elif isinstance(raw_args, dict):
                    parsed_args = raw_args
                else:
                    parsed_args = {}

                output_json = await self._execute_tool(call.name, parsed_args)
                tool_results.append(
                    {
                        "type": "function_result",
                        "name": call.name,
                        "call_id": call.id,
                        "result": output_json,
                    }
                )

            interaction = await self._create_interaction(
                interaction_input=tool_results,
                previous_interaction_id=interaction.id,
            )
            if getattr(interaction, "id", None):
                self._sessions[key] = interaction.id

        output_text = getattr(interaction, "output_text", None)
        if output_text and str(output_text).strip():
            return str(output_text).strip()
        return "Não consegui gerar uma resposta agora. Tente reformular sua busca."

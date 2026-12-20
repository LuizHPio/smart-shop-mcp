from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import respx
from fastapi.testclient import TestClient

from smart_shop.agent import SHOPPING_TOOLS, SYSTEM_INSTRUCTION, ShoppingAgent
from smart_shop.app import create_app
from smart_shop.config import Settings
from smart_shop.engine import ShoppingEngine
from smart_shop.mcp_server import create_mcp_server
from smart_shop.models import Product, SearchResponse
from smart_shop.telegram_bot import TelegramBotHandler, markdown_to_telegram_html


async def test_mcp_server_registers_all_tools_and_executes():
    engine = AsyncMock(spec=ShoppingEngine)
    engine.provider_status.return_value = {"serp_aggregator": True}
    engine.search_products.return_value = SearchResponse(
        query="ssd 1tb",
        results=[
            Product(
                id="AMZ1",
                title="SSD Kingston 1TB",
                price_brl=349.0,
                marketplace="amazon",
                url="https://www.amazon.com.br/dp/AMZ1",
            )
        ],
        sources_used=["serp:serpapi"],
        warnings=[],
    )

    mcp = create_mcp_server(engine)
    tools = await mcp.list_tools()
    tool_names = {t.name for t in tools}
    assert tool_names == {
        "search_products",
        "compare_product",
        "get_product_details",
        "provider_status",
    }

    result = await mcp.call_tool("search_products", {"query": "ssd 1tb", "max_price": 400})
    engine.search_products.assert_awaited_once()
    assert "SSD Kingston 1TB" in str(result)


async def test_agent_interactions_tool_loop_repasses_tools_and_uses_steps():
    settings = Settings(_env_file=None, gemini_api_key="gem-key", gemini_model="gemini-4-hydrogen")
    engine = AsyncMock(spec=ShoppingEngine)
    engine.search_products.return_value = SearchResponse(
        query="QCY HT05",
        results=[
            Product(
                id="SH1",
                title="QCY HT05",
                price_brl=189.9,
                marketplace="shopee",
                url="https://shopee.com.br/qcy-ht05",
            )
        ],
        sources_used=["serp:serpapi"],
        warnings=[],
    )

    recorded_calls: list[dict] = []

    def fake_create(**kwargs):
        recorded_calls.append(kwargs)
        if len(recorded_calls) == 1:
            return SimpleNamespace(
                id="int_1",
                status="requires_action",
                steps=[
                    SimpleNamespace(type="thought", summary=[]),
                    SimpleNamespace(
                        type="function_call",
                        id="fc_1",
                        name="search_products",
                        arguments={"query": "QCY HT05", "max_price": 250},
                    ),
                ],
                output_text=None,
            )
        return SimpleNamespace(
            id="int_2",
            status="completed",
            steps=[SimpleNamespace(type="model_output", content=[])],
            output_text="Melhor opção: **QCY HT05** por R$ 189,90 na Shopee.",
        )

    fake_client = MagicMock()
    fake_client.interactions.create.side_effect = fake_create

    agent = ShoppingAgent(settings, engine, client=fake_client)
    answer = await agent.reply(chat_id=42, text="quero um QCY HT05 até 250")

    assert "189,90" in answer
    assert len(recorded_calls) == 2

    # Turn 1 checks
    c1 = recorded_calls[0]
    assert c1["model"] == "gemini-4-hydrogen"
    assert c1["tools"] == SHOPPING_TOOLS
    assert c1["system_instruction"] == SYSTEM_INSTRUCTION
    assert c1["input"] == "quero um QCY HT05 até 250"

    # Turn 2 checks (tools + system_instruction re-passed, previous_interaction_id, function_result)
    c2 = recorded_calls[1]
    assert c2["previous_interaction_id"] == "int_1"
    assert c2["tools"] == SHOPPING_TOOLS
    assert c2["system_instruction"] == SYSTEM_INSTRUCTION
    assert isinstance(c2["input"], list)
    fr = c2["input"][0]
    assert fr["type"] == "function_result"
    assert fr["name"] == "search_products"
    assert fr["call_id"] == "fc_1"
    payload = json.loads(fr["result"])
    assert payload["results"][0]["id"] == "SH1"

    # Session ID updated for follow-up turn
    assert agent.get_previous_interaction_id(42) == "int_2"
    agent.reset_chat(42)
    assert agent.get_previous_interaction_id(42) is None


async def test_agent_multimodal_image_and_audio_payload():
    settings = Settings(_env_file=None, gemini_api_key="gem-key")
    engine = AsyncMock(spec=ShoppingEngine)
    captured: list[dict] = []

    def fake_create(**kwargs):
        captured.append(kwargs)
        return SimpleNamespace(id="int_mm", steps=[], output_text="Encontrei!")

    fake_client = MagicMock()
    fake_client.interactions.create.side_effect = fake_create

    agent = ShoppingAgent(settings, engine, client=fake_client)
    img = b"\xff\xd8\xfffakejpg"
    aud = b"OggSfakeaudio"

    await agent.reply(
        chat_id=7,
        text="acha mais barato",
        image_bytes=img,
        audio_bytes=aud,
    )

    content = captured[0]["input"]
    assert isinstance(content, list)
    assert content[0] == {"type": "text", "text": "acha mais barato"}
    assert content[1] == {
        "type": "image",
        "mime_type": "image/jpeg",
        "data": base64.b64encode(img).decode("ascii"),
    }
    assert content[2] == {
        "type": "audio",
        "mime_type": "audio/ogg",
        "data": base64.b64encode(aud).decode("ascii"),
    }


def test_markdown_to_telegram_html():
    md = "Veja **Fone <Pro>** por R$ 199: [ver oferta](https://shopee.com.br/a?x=1&y=2) `SKU1`"
    out = markdown_to_telegram_html(md)
    assert "<b>Fone &lt;Pro&gt;</b>" in out
    assert '<a href="https://shopee.com.br/a?x=1&amp;y=2">ver oferta</a>' in out
    assert "<code>SKU1</code>" in out


@respx.mock
async def test_telegram_commands_and_allowlist():
    settings = Settings(
        _env_file=None,
        telegram_bot_token="123:ABC",
        telegram_allowed_user_ids="999",
    )
    engine = AsyncMock(spec=ShoppingEngine)
    engine.provider_status.return_value = {
        "gemini_model": "gemini-4-hydrogen",
        "gemini_configured": True,
        "mercadolivre_official_api": False,
        "serp_backend": "serpapi",
        "marketplaces": {
            "mercadolivre": "serp",
            "shopee": "serp",
            "amazon": "serp",
            "aliexpress": "serp",
        },
    }
    agent = AsyncMock(spec=ShoppingAgent)
    bot = TelegramBotHandler(settings, agent, engine)

    send_route = respx.post("https://api.telegram.org/bot123:ABC/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    respx.post("https://api.telegram.org/bot123:ABC/sendChatAction").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )

    # Unauthorized user is silently ignored
    await bot.handle_update({"message": {"chat": {"id": 1}, "from": {"id": 111}, "text": "/status"}})
    assert not send_route.called

    # Authorized /status
    await bot.handle_update({"message": {"chat": {"id": 1}, "from": {"id": 999}, "text": "/status"}})
    assert send_route.call_count == 1
    body = json.loads(send_route.calls[0].request.content)
    assert "gemini-4-hydrogen" in body["text"]

    # Authorized /new resets chat
    await bot.handle_update({"message": {"chat": {"id": 1}, "from": {"id": 999}, "text": "/new"}})
    agent.reset_chat.assert_called_once_with(1)


def test_fastapi_health_webhook_secret_and_mcp_auth():
    settings = Settings(
        _env_file=None,
        telegram_bot_token="123:ABC",
        telegram_webhook_secret="top-secret",
        mcp_api_key="mcp-secret",
    )
    engine = ShoppingEngine(settings)
    agent = AsyncMock(spec=ShoppingAgent)
    bot = AsyncMock(spec=TelegramBotHandler)
    app = create_app(settings, engine=engine, agent=agent, bot=bot)

    with TestClient(app) as client:
        r_health = client.get("/health")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"

        r_bad_secret = client.post("/telegram/webhook", json={"update_id": 1})
        assert r_bad_secret.status_code == 403

        r_ok = client.post(
            "/telegram/webhook",
            json={"update_id": 2},
            headers={"X-Telegram-Bot-Api-Secret-Token": "top-secret"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json() == {"ok": True}
        bot.handle_update.assert_awaited_once_with({"update_id": 2})

        r_mcp_unauth = client.post("/mcp", json={})
        assert r_mcp_unauth.status_code == 401

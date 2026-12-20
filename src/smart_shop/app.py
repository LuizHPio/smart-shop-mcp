"""FastAPI app combining Telegram webhook and remote Streamable HTTP FastMCP endpoint."""

from __future__ import annotations

import hmac
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from smart_shop.agent import ShoppingAgent
from smart_shop.config import Settings, get_settings
from smart_shop.engine import ShoppingEngine
from smart_shop.mcp_server import create_mcp_server
from smart_shop.telegram_bot import TelegramBotHandler

logger = logging.getLogger(__name__)


class _BearerAuthMiddleware:
    """ASGI middleware protecting the mounted /mcp endpoint when MCP_API_KEY is set."""

    def __init__(self, app: Any, api_key: str) -> None:
        self.app = app
        self._api_key = api_key

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            headers = {k.lower(): v for k, v in scope.get("headers") or []}
            auth = headers.get(b"authorization", b"").decode("latin-1")
            expected = f"Bearer {self._api_key}"
            if not hmac.compare_digest(auth, expected):
                response = JSONResponse({"detail": "Unauthorized"}, status_code=401)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(
    settings: Settings | None = None,
    *,
    engine: ShoppingEngine | None = None,
    agent: ShoppingAgent | None = None,
    bot: TelegramBotHandler | None = None,
) -> FastAPI:
    cfg = settings if settings is not None else get_settings()
    shop_engine = engine if engine is not None else ShoppingEngine(cfg)
    shop_agent = agent if agent is not None else ShoppingAgent(cfg, shop_engine)
    telegram_bot = bot if bot is not None else TelegramBotHandler(cfg, shop_agent, shop_engine)

    mcp = create_mcp_server(shop_engine)
    mcp_http_app = mcp.streamable_http_app(streamable_http_path="/")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with mcp.session_manager.run():
            yield

    app = FastAPI(
        title="Smart Shop BR",
        version="0.1.0",
        lifespan=lifespan,
    )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "providers": shop_engine.provider_status()}

    @app.post("/telegram/webhook")
    async def telegram_webhook(
        request: Request,
        background_tasks: BackgroundTasks,
        x_telegram_bot_api_secret_token: str | None = Header(default=None),
    ) -> dict[str, bool]:
        if cfg.telegram_webhook_secret:
            supplied = x_telegram_bot_api_secret_token or ""
            if not hmac.compare_digest(supplied, cfg.telegram_webhook_secret):
                raise HTTPException(status_code=403, detail="Invalid Telegram webhook secret.")

        update = await request.json()
        background_tasks.add_task(telegram_bot.handle_update, update)
        return {"ok": True}

    mounted_mcp: Any = mcp_http_app
    if cfg.mcp_api_key and cfg.mcp_api_key.strip():
        mounted_mcp = _BearerAuthMiddleware(mcp_http_app, cfg.mcp_api_key.strip())
    app.mount("/mcp", mounted_mcp)

    app.state.settings = cfg
    app.state.engine = shop_engine
    app.state.agent = shop_agent
    app.state.bot = telegram_bot
    app.state.mcp = mcp
    return app


app = create_app()

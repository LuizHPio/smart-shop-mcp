from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Gemini API
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-4-hydrogen"

    # Telegram Bot
    telegram_bot_token: str | None = None
    telegram_webhook_secret: str | None = None
    telegram_allowed_user_ids: str = ""

    # Mercado Livre official API
    mercadolivre_access_token: str | None = None
    mercadolivre_client_id: str | None = None
    mercadolivre_client_secret: str | None = None
    mercadolivre_refresh_token: str | None = None

    # SerpAPI / SearchAPI.io aggregator
    serpapi_api_key: str | None = None
    searchapi_api_key: str | None = None

    # Optional Bearer auth for remote Streamable HTTP /mcp endpoint
    mcp_api_key: str | None = None

    # Server
    port: int = 8080
    log_level: str = "INFO"

    @property
    def allowed_telegram_ids(self) -> set[int]:
        ids: set[int] = set()
        for raw in self.telegram_allowed_user_ids.split(","):
            token = raw.strip()
            if not token:
                continue
            try:
                ids.add(int(token))
            except ValueError:
                continue
        return ids

    @property
    def has_mercadolivre(self) -> bool:
        has_token = bool(self.mercadolivre_access_token and self.mercadolivre_access_token.strip())
        has_refresh = bool(
            self.mercadolivre_client_id
            and self.mercadolivre_client_secret
            and self.mercadolivre_refresh_token
        )
        return has_token or has_refresh

    @property
    def serp_backend(self) -> Literal["serpapi", "searchapi"] | None:
        if self.serpapi_api_key and self.serpapi_api_key.strip():
            return "serpapi"
        if self.searchapi_api_key and self.searchapi_api_key.strip():
            return "searchapi"
        return None

    @property
    def has_serp(self) -> bool:
        return self.serp_backend is not None

    @property
    def active_serp_api_key(self) -> str | None:
        if self.serp_backend == "serpapi":
            return self.serpapi_api_key.strip() if self.serpapi_api_key else None
        if self.serp_backend == "searchapi":
            return self.searchapi_api_key.strip() if self.searchapi_api_key else None
        return None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

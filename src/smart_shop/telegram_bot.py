"""Telegram Bot handler (webhook & local long-polling) backed by ShoppingAgent."""

from __future__ import annotations

import asyncio
import html
import logging
import re
from typing import Any

import httpx

from smart_shop.agent import ShoppingAgent
from smart_shop.config import Settings, get_settings
from smart_shop.engine import ShoppingEngine

logger = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"
MAX_MESSAGE_LEN = 4000

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
_MD_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_MD_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")


def markdown_to_telegram_html(text: str) -> str:
    """Convert common Markdown formatting into safe Telegram HTML."""
    # Placeholders protect HTML tags inserted during conversion from escaping.
    tokens: list[str] = []

    def stash(html_fragment: str) -> str:
        idx = len(tokens)
        tokens.append(html_fragment)
        return f"\x00TGTOK{idx}\x00"

    def replace_link(match: re.Match[str]) -> str:
        label = html.escape(match.group(1), quote=False)
        url = html.escape(match.group(2), quote=True)
        return stash(f'<a href="{url}">{label}</a>')

    def replace_code(match: re.Match[str]) -> str:
        return stash(f"<code>{html.escape(match.group(1), quote=False)}</code>")

    working = _MD_CODE_RE.sub(replace_code, text)
    working = _MD_LINK_RE.sub(replace_link, working)
    working = html.escape(working, quote=False)
    working = _MD_BOLD_RE.sub(r"<b>\1</b>", working)
    working = _MD_ITALIC_RE.sub(r"<i>\1</i>", working)

    for idx, fragment in enumerate(tokens):
        working = working.replace(f"\x00TGTOK{idx}\x00", fragment)
    return working


def chunk_text(text: str, max_len: int = MAX_MESSAGE_LEN) -> list[str]:
    """Split long replies on newline/space boundaries to respect Telegram limits."""
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    remaining = text
    while len(remaining) > max_len:
        split_at = remaining.rfind("\n", 0, max_len)
        if split_at <= 0:
            split_at = remaining.rfind(" ", 0, max_len)
        if split_at <= 0:
            split_at = max_len
        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


class TelegramBotHandler:
    """Handles Telegram updates from either webhooks or long polling."""

    def __init__(
        self,
        settings: Settings,
        agent: ShoppingAgent,
        engine: ShoppingEngine,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._settings = settings
        self._agent = agent
        self._engine = engine
        self._external_client = client
        self._timeout = timeout

    @property
    def _token(self) -> str:
        if not self._settings.telegram_bot_token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured.")
        return self._settings.telegram_bot_token.strip()

    def _api_url(self, method: str) -> str:
        return f"{TELEGRAM_API_BASE}/bot{self._token}/{method}"

    def _file_url(self, file_path: str) -> str:
        return f"{TELEGRAM_API_BASE}/file/bot{self._token}/{file_path}"

    async def _get_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._external_client is not None:
            return self._external_client, False
        return httpx.AsyncClient(timeout=self._timeout), True

    def is_user_allowed(self, user_id: int | None) -> bool:
        allowed = self._settings.allowed_telegram_ids
        if not allowed:
            return True
        return user_id is not None and user_id in allowed

    async def send_chat_action(self, chat_id: int, action: str = "typing") -> None:
        client, owns = await self._get_client()
        try:
            await client.post(
                self._api_url("sendChatAction"),
                json={"chat_id": chat_id, "action": action},
            )
        except httpx.HTTPError as exc:
            logger.debug("sendChatAction failed: %s", exc)
        finally:
            if owns:
                await client.aclose()

    async def send_message(self, chat_id: int, text: str) -> None:
        client, owns = await self._get_client()
        try:
            for chunk in chunk_text(text):
                html_body = markdown_to_telegram_html(chunk)
                resp = await client.post(
                    self._api_url("sendMessage"),
                    json={
                        "chat_id": chat_id,
                        "text": html_body,
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                    },
                )
                if resp.status_code == 400:
                    logger.warning(
                        "Telegram rejected HTML formatting (%s); retrying plain text.",
                        resp.text[:200],
                    )
                    await client.post(
                        self._api_url("sendMessage"),
                        json={
                            "chat_id": chat_id,
                            "text": chunk,
                            "disable_web_page_preview": True,
                        },
                    )
        finally:
            if owns:
                await client.aclose()

    async def download_file(self, file_id: str) -> bytes:
        client, owns = await self._get_client()
        try:
            meta = await client.get(self._api_url("getFile"), params={"file_id": file_id})
            meta.raise_for_status()
            file_path = meta.json().get("result", {}).get("file_path")
            if not file_path:
                raise RuntimeError(f"Telegram getFile returned no file_path for {file_id}.")
            blob = await client.get(self._file_url(file_path))
            blob.raise_for_status()
            return blob.content
        finally:
            if owns:
                await client.aclose()

    def _format_status(self) -> str:
        status = self._engine.provider_status()
        lines = [
            "**Status do Smart Shop BR**",
            f"- Modelo Gemini: `{status['gemini_model']}` ({'OK' if status['gemini_configured'] else 'falta GEMINI_API_KEY'})",
            f"- Mercado Livre API oficial: {'ativa' if status['mercadolivre_official_api'] else 'não configurada (usa SERP se disponível)'}",
            f"- Agregador SERP: {status['serp_backend'] or 'não configurado'}",
            "",
            "**Marketplaces:**",
        ]
        for mp, mode in status["marketplaces"].items():
            lines.append(f"- {mp}: `{mode}`")
        return "\n".join(lines)

    async def handle_update(self, update: dict[str, Any]) -> None:
        message = update.get("message") or update.get("edited_message")
        if not isinstance(message, dict):
            return

        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if not isinstance(chat_id, int):
            return

        from_user = message.get("from") or {}
        user_id = from_user.get("id") if isinstance(from_user.get("id"), int) else None
        if not self.is_user_allowed(user_id):
            logger.warning("Ignoring message from unauthorized Telegram user_id=%s", user_id)
            return

        text = str(message.get("text") or message.get("caption") or "").strip()
        command = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""

        if command in ("/start", "/help"):
            await self.send_message(
                chat_id,
                (
                    "**Smart Shop BR**\n"
                    "Me diga o que você quer comprar (texto, áudio ou foto) e eu pesquiso "
                    "preços justos no **Mercado Livre**, **Shopee**, **Amazon BR** e **AliExpress**.\n\n"
                    "Comandos:\n"
                    "- /new — começar uma nova conversa\n"
                    "- /status — ver quais marketplaces estão ativos\n"
                    "- /help — mostrar esta ajuda\n\n"
                    "Ex: *fone bluetooth over-ear com ANC até R$ 350*"
                ),
            )
            return

        if command == "/new":
            self._agent.reset_chat(chat_id)
            await self.send_message(chat_id, "Conversa reiniciada! O que você está procurando agora?")
            return

        if command == "/status":
            await self.send_message(chat_id, self._format_status())
            return

        photos = message.get("photo")
        voice = message.get("voice")
        audio = message.get("audio")

        image_bytes: bytes | None = None
        audio_bytes: bytes | None = None
        audio_mime = "audio/ogg"

        if not text and not photos and not voice and not audio:
            return

        await self.send_chat_action(chat_id, "typing")
        try:
            if isinstance(photos, list) and photos:
                best_photo = max(photos, key=lambda p: p.get("file_size") or 0)
                if best_photo.get("file_id"):
                    image_bytes = await self.download_file(str(best_photo["file_id"]))

            if isinstance(voice, dict) and voice.get("file_id"):
                audio_bytes = await self.download_file(str(voice["file_id"]))
                audio_mime = str(voice.get("mime_type") or "audio/ogg")
            elif isinstance(audio, dict) and audio.get("file_id"):
                audio_bytes = await self.download_file(str(audio["file_id"]))
                audio_mime = str(audio.get("mime_type") or "audio/mpeg")

            reply_text = await self._agent.reply(
                chat_id,
                text or None,
                image_bytes=image_bytes,
                audio_bytes=audio_bytes,
                audio_mime_type=audio_mime,
            )
            await self.send_message(chat_id, reply_text)
        except Exception as exc:
            logger.exception("Failed handling Telegram update for chat_id=%s", chat_id)
            await self.send_message(
                chat_id,
                f"Ocorreu um erro ao buscar ofertas: `{exc}`",
            )

    async def run_polling(self, *, poll_timeout: int = 30) -> None:
        """Run local long-polling loop for testing without a public HTTPS URL."""
        offset = 0
        logger.info("Starting Telegram long polling...")
        async with httpx.AsyncClient(timeout=poll_timeout + 15) as client:
            self._external_client = client
            try:
                while True:
                    try:
                        resp = await client.get(
                            self._api_url("getUpdates"),
                            params={"offset": offset, "timeout": poll_timeout},
                        )
                        resp.raise_for_status()
                        payload = resp.json()
                        for update in payload.get("result") or []:
                            update_id = update.get("update_id")
                            if isinstance(update_id, int):
                                offset = update_id + 1
                            await self.handle_update(update)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning("Polling error: %s; retrying in 3s", exc)
                        await asyncio.sleep(3)
            finally:
                self._external_client = None


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = get_settings()
    engine = ShoppingEngine(settings)
    agent = ShoppingAgent(settings, engine)
    bot = TelegramBotHandler(settings, agent, engine)
    try:
        asyncio.run(bot.run_polling())
    except KeyboardInterrupt:
        logger.info("Telegram polling stopped.")


if __name__ == "__main__":
    main()

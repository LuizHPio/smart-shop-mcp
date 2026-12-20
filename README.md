# Smart Shop BR (`smart-shop-mcp`)

A Brazilian marketplace shopping assistant that searches **only** trustworthy marketplaces — **Mercado Livre**, **Shopee**, **Amazon BR**, and **AliExpress** — instead of overpriced, random stores.

It exposes the same hybrid search engine in two ways:
1. **MCP Server (`FastMCP`)** — `stdio` (for Antigravity / Gemini CLI) and `Streamable HTTP` at `/mcp` (for remote MCP clients).
2. **Telegram Bot** — Powered by the **Gemini Interactions API** (`google-genai>=3.8.0`), supporting text, voice notes, and product photos right on your phone.

---

## \$0 Setup Guide

### 1. Get your free keys
1. **Gemini API Key (`GEMINI_API_KEY`)**: Generate a free API key at [Google AI Studio](https://aistudio.google.com/apikey) (default model: `gemini-4-hydrogen`).
2. **Telegram Bot Token (`TELEGRAM_BOT_TOKEN`)**: Open `@BotFather` in Telegram, send `/newbot`, and copy the token.
   - *(Recommended)* Restrict the bot to your account by setting `TELEGRAM_ALLOWED_USER_IDS` (get your numeric ID from `@userinfobot`).
3. **Search Aggregator (`SERPAPI_API_KEY` or `SEARCHAPI_API_KEY`)**: Sign up for a free tier on [SerpAPI](https://serpapi.com/) or [SearchAPI.io](https://www.searchapi.io/). This powers **Shopee**, **Amazon BR**, and **AliExpress** (and acts as a fallback for Mercado Livre until you add OAuth tokens).
4. **Mercado Livre Official API *(Optional)***: Create a free app at [Mercado Livre Developers](https://developers.mercadolivre.com.br/) and set:
   - `MERCADOLIVRE_ACCESS_TOKEN`
   - `MERCADOLIVRE_CLIENT_ID`
   - `MERCADOLIVRE_CLIENT_SECRET`
   - `MERCADOLIVRE_REFRESH_TOKEN` (enables automatic token refresh when the 6h token expires)

---

### 2. Local installation

```bash
cd smart-shop-mcp
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# Edit .env with your keys
```

Run the unit tests:
```bash
pytest -v
```

---

### 3. Use on your phone right away (local polling)

No public URL needed for testing:
```bash
python -m smart_shop.telegram_bot
```
Open your bot in Telegram and try:
- `fone bluetooth over-ear com ANC até R$ 350`
- Send a **voice note** asking for a product
- Send a **photo** of a product to find cheaper listings across the 4 marketplaces
- `/status` to see which marketplaces/providers are active
- `/new` to reset the conversation

---

### 4. Connect the MCP Server to Antigravity / Gemini CLI

Add this to your `mcp_config.json` (or Gemini CLI `settings.json`):

```json
{
  "mcpServers": {
    "smart-shop-br": {
      "command": "/home/luiz-henrique/Documents/Projetos/smart-shop-mcp/.venv/bin/python",
      "args": ["-m", "smart_shop.mcp_server"],
      "env": {
        "SERPAPI_API_KEY": "your-serpapi-key",
        "MERCADOLIVRE_ACCESS_TOKEN": "optional-ml-token"
      }
    }
  }
}
```

Exposed MCP tools:
- `search_products(query, marketplaces, min_price, max_price, sort_by, free_shipping, limit)`
- `compare_product(product_name, marketplaces, max_per_marketplace)`
- `get_product_details(marketplace, product_id)`
- `provider_status()`

---

### 5. Deploy 24/7 for \$0 on Google Cloud Run

The FastAPI app serves:
- `GET /health`
- `POST /telegram/webhook`
- `/mcp` (Streamable HTTP MCP endpoint; protected by `Authorization: Bearer <MCP_API_KEY>` if `MCP_API_KEY` is set)

Deploy with the Google Cloud CLI:
```bash
gcloud run deploy smart-shop-br \
  --source . \
  --region southamerica-east1 \
  --allow-unauthenticated \
  --set-env-vars "GEMINI_MODEL=gemini-4-hydrogen" \
  --set-env-vars "GEMINI_API_KEY=YOUR_KEY" \
  --set-env-vars "TELEGRAM_BOT_TOKEN=YOUR_BOT_TOKEN" \
  --set-env-vars "TELEGRAM_WEBHOOK_SECRET=SOME_RANDOM_SECRET" \
  --set-env-vars "TELEGRAM_ALLOWED_USER_IDS=YOUR_TELEGRAM_ID" \
  --set-env-vars "SERPAPI_API_KEY=YOUR_SERP_KEY"
```

Then register the Telegram webhook pointing to your Cloud Run URL:
```bash
curl -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/setWebhook" \
  -d "url=https://YOUR-CLOUD-RUN-URL/telegram/webhook" \
  -d "secret_token=SOME_RANDOM_SECRET"
```

*(For production, prefer storing API keys in Google Secret Manager and passing them with `--set-secrets`.)*

# DealFinder

A small self-hosted deal hunter for German marketplaces. It runs searches on a
schedule, scores listings with heuristic scam rules and an optional
OpenAI-compatible LLM, and sends the good ones to Telegram — with inline buttons
to ignore, mark as scam, pause a search or mute alerts.

Designed to run on a Raspberry Pi 4 (arm64, low RAM, no headless browser) as a
native [YunoHost](https://yunohost.org) app behind SSO, using a single Python
process: FastAPI + APScheduler + SQLite.

## Status

Work in progress, built milestone by milestone — see the plan.

## Features

- Sources: Kleinanzeigen.de, eBay.de (official Browse API), mydealz.de,
  Facebook Marketplace (logged out), Geizhals.de (reference price), generic shop
  product URLs (JSON-LD/OpenGraph).
- Per-search modes: `price_limit`, `ai`, `both`.
- Heuristic scam scoring with configurable weights plus optional AI judgement.
- Telegram alerts with inline actions, mute, pause and quiet hours.
- Statistics page: offers, prices and local market demand per search.
- Web UI with no build step: Jinja2 + HTMX + Pico.css.

## Requirements

Python 3.11+ (3.12 recommended). No Node, no headless browser.

## Local development

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # optional, edit paths
python -m app                 # http://127.0.0.1:8000
```

The database is created and migrated automatically on first start, under
`./data` by default.

Run the tests:

```bash
pytest -q
```

## First usable version: try it with your Telegram bot

1. Start the app (see above) and open <http://127.0.0.1:8000>.
2. Create a bot: message [@BotFather](https://t.me/BotFather), send `/newbot`,
   keep the token (`123456:ABC…`).
3. Find your chat ID: send any message to your new bot, then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` and read
   `"chat":{"id":…}` (or message [@userinfobot](https://t.me/userinfobot)).
4. In **Settings → Telegram** paste the token and chat ID, tick
   *Enable Telegram alerts*, **Save settings**, then press
   **Send test message**. A message should arrive within a second.
5. In **Searches → New search** create one, e.g.
   - query `rtx 4070`, max price `450`, interval `15`, mode `price_limit`
   - sources: *Kleinanzeigen.de*
   - exclude keywords `defekt, mining, suche`
6. Press **▶︎ Run** on the search row. This is a dry run: it fetches, scores
   and shows what *would* be sent, without saving listings or alerting.
7. Enable the search. The scheduler runs it within ~90 seconds, then every
   `interval` minutes (minimum 5, plus jitter).

Alerts have buttons: **✅ Interested**, **🙈 Ignore**, **🚩 Scam** (also blocks
the seller), **⏸ Pause search**, **🔕 1h / 8h / 24h**. Bot commands:
`/status`, `/mute 8h`, `/unmute`, `/pause`, `/resume`. Quiet hours and
drop-vs-digest behaviour live in **Settings → Notifications**.

What a first run can and cannot do without an AI key: it fetches search pages,
fetches at most 12 detail pages per run (cheapest candidates first), applies
keyword/price/condition filters, scores scam heuristics, looks up a reference
price, and notifies on the price gate.

### Sources

| Source | How it works | Notes |
|---|---|---|
| Kleinanzeigen.de | HTML search + detail pages | Full scam heuristics; ≥5 min interval |
| eBay.de | Official Browse API | Needs App ID/Cert ID; fixed price + auction; seller feedback |
| mydealz.de | Public RSS feed (`/rss/new`) | Filtered locally by your query; shop deals, no classifieds scam rules |
| Facebook Marketplace | Logged-out HTML pages with embedded JSON | Needs a PLZ; no login/browser; optional paid Apify fallback |
| Shop product URL | One or more URLs in the query field | JSON-LD → OpenGraph → microdata; Amazon best effort |

Geizhals is kept as a placeholder: it answers with a Cloudflare challenge, so the
reference chain in Settings is used instead.

### Facebook Marketplace

The Facebook source is **logged out only**. It does not log in, store cookies,
use a proxy, solve CAPTCHAs or start a headless browser. If Facebook shows a
login wall, checkpoint or consent wall, the source is marked blocked and pauses
through the normal backoff mechanism. No attempt is made to get around it.

- It reads the newest results of the normal Marketplace search (at most 40 per
  run, usually about 24 from Facebook's first page).
- A postal code is required: either on the search itself or as the default PLZ
  in **Settings → Facebook Marketplace**. The PLZ is resolved to the nearest
  Facebook city page with a bundled GeoNames extract.
- Seller names are never stored. Seller ids are kept only as a salted SHA-256
  hash, together with join date and rating count/average for the scam rules.
- **Optional paid fallback:** if an Apify token is set, mode `auto` retries the
  same search through `apify/facebook-marketplace-scraper` when HTTP is blocked
  or the page layout breaks. Mode `apify` always uses Apify. A daily run cap and
  an item limit protect the budget. The actor currently costs roughly $6.20 per
  1,000 listings on the free Apify plan and less on paid plans (about
  $0.50–6 per 1,000 depending on plan and actor).
- **Legal:** Meta's terms prohibit automated collection. Meta v. Bright Data
  (2024) concerned logged-out public data, but this is not legal advice. Use the
  source for personal, moderate use only.

## AI judge

Settings → AI judge: any OpenAI-compatible endpoint (base URL, key, model).
Examples: `https://api.openai.com/v1`, `https://openrouter.ai/api/v1`,
`http://127.0.0.1:11434/v1` for Ollama. Press **Test AI connection** after
saving.

For every candidate that survives the cheap filters (and is not already a hard
scam), the judge receives the search intent + hint, the listing and seller, the
reference prices and the rule findings, and must answer strict JSON:

```json
{"matches_request": true, "product_identified": "RTX 4070 Super 12GB",
 "deal_score": 78, "scam_risk": 12, "fair_price_estimate": 520,
 "reasoning": "Guter Preis für eine Karte mit Rechnung."}
```

### OpenCode Go / Console

Settings → AI judge:

| Field | Value |
|---|---|
| Base URL | `https://opencode.ai/inference/go/openai/v1` |
| API key | `oc_sk_…` from **Console → Account → Personal API keys** (workspace with Go) |
| Model | the ID from the [Go model list](https://opencode.ai/console/go#models), **without** the `opencode-go/` prefix, e.g. `deepseek-v4.1-flash`, `glm-5.3-flash`, `minimax-m3.1-flash` |
| Input price | e.g. `0.15` (USD / 1M tokens) |
| Output price | e.g. `0.60` |

The client identifies itself as `DealFinder/<version>` and sends a stable
`x-opencode-session` header, which Go asks clients for. Press **Test AI
connection**.

Go is intended for coding-agent traffic; a marketplace classifier is not that,
so it may be rate-limited. If you hit that, use the Console pay-as-you-go
endpoint (`https://opencode.ai/inference/openai/v1` with credits) or another
OpenAI-compatible provider. Do not paste the `opencode-go/` provider prefix into
the model field — the API expects the bare model ID.

Guard rails:

- **Budget** — a daily call cap and optional USD budget. Enter your provider's
  input/output price per 1M tokens so the USD budget can be enforced; otherwise
  only the call cap applies.
- **Cache** — one verdict per listing + search intent + model, kept in SQLite.
  A dry run therefore does not pay twice for the same listing.
- **Fallback** — API errors, timeouts, non-JSON output and exhausted budgets
  fall back to the price gate + rules; the run is not marked failed.
- **Privacy** — the listing text (title, description up to 1800 chars, seller
  info) is sent to the endpoint you configure. Nothing is sent unless AI is
  enabled.

Mode `both` means *both* gates must pass: the price must be at or below the
limit **and** the AI deal score must reach the minimum. `ai` ignores the price
gate, `price_limit` ignores the AI.

## Statistics

**Statistics** (in the top navigation) shows what your searches have seen over
the last 7, 30, 90, 180 or 365 days, for all searches or one search:

- **Offers** — real sale listings, with a per-search count and daily activity.
- **Market demand** — Kleinanzeigen wanted ads (“Suche …”, “Gesucht”, “WTB”)
  that the pipeline filters out. The demand index is wanted ads per 100
  Kleinanzeigen offers; sources without wanted ads are supply-only and show
  “not measured”.
- **Prices** — min, p25, median, p75 and max of offer prices per search, a
  shared range bar to compare searches, and a median-price trend.
- **Outcome** — alerts sent, scam drops and filtered listings.

Listings are stored once and attributed to the search that first saw them.
Individual product price history is still available from the 📈 button on a
find.

## Price history and rule tuning

- The 📈 button on a find opens a server-rendered SVG chart of every price seen
  for the same product key, with the median line and the raw observations.
- **Tuning** compares your manual feedback (✅ fine / 🚩 scam from Telegram or
  the Finds page) with the rules that fired. Two or more consistent marks on a
  rule produce a suggestion (“missed scams, raise the weight” or “false
  positives, lower it”). Weights are never changed automatically.

## Reference prices

Per search, at most once a week and at most three lookups per run:

1. **eBay Browse API** — new-condition, fixed-price offers in Germany, with the
   App ID / Cert ID from Settings. Official API, most reliable.
2. **Amazon.de search** — best effort, one request, captcha/consent pages are
   treated as a normal provider failure.
3. **Rolling medians** — the used-market median of listings already seen for the
   same product key. Needs ~4 samples before it is used.

The used median is what scam rules compare against (a used item at 40–70 % of
the new price is normal); the external new price acts as a conservative ceiling
and as context for the AI. Geizhals and idealo currently answer with a Cloudflare
challenge and are therefore not used.

## Configuration

Only bootstrap settings (data dir, port, log level) come from the environment.
Everything else — Telegram token and chat ID, AI endpoint and key, eBay keys,
Facebook/Apify settings, scam-rule weights, quiet hours — is entered in the web
UI and stored in the SQLite database inside the data directory. No secrets
belong in this repo.

Environment variables (see `app/config.py`):

| Variable | Default | Meaning |
|---|---|---|
| `DEALFINDER_DATA_DIR` | `./data` | SQLite DB, logs, backups |
| `DEALFINDER_HOST` | `127.0.0.1` | bind address |
| `DEALFINDER_PORT` | `8000` | bind port |
| `DEALFINDER_ROOT_PATH` | *(empty)* | sub-path when served behind a reverse proxy |
| `DEALFINDER_LOG_LEVEL` | `INFO` | log level |

## Scraping etiquette

Searches run at most every 5 minutes, with jitter. Requests are rate-limited per
host, and 403/429 responses trigger exponential backoff that pauses the source
instead of hammering it. Scraping marketplace pages may violate their terms of
service — use this for your own, personal, moderate use.

## License

MIT — see `LICENSE`. This project adapts code from
[Homura3/kleinanzeigen-telegram-bot](https://github.com/Homura3/kleinanzeigen-telegram-bot)
(MIT); see `NOTICE`.

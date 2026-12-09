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
  Geizhals.de (reference price), generic shop product URLs (JSON-LD/OpenGraph).
- Per-search modes: `price_limit`, `ai`, `both`.
- Heuristic scam scoring with configurable weights plus optional AI judgement.
- Telegram alerts with inline actions, mute, pause and quiet hours.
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

What a first run can and cannot do without an AI key: it fetches Kleinanzeigen
search pages, fetches at most 12 detail pages per run (cheapest candidates
first), applies keyword/price/condition filters, scores scam heuristics, and
notifies on the price gate. The rolling median price reference only starts
working after a few listings of the same product have been seen. AI scoring,
Geizhals references, eBay, mydealz and the shop watcher come in later
milestones.

## Configuration

Only bootstrap settings (data dir, port, log level) come from the environment.
Everything else — Telegram token and chat ID, AI endpoint and key, eBay keys,
scam-rule weights, quiet hours — is entered in the web UI and stored in the
SQLite database inside the data directory. No secrets belong in this repo.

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

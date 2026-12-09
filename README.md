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

# DealFinder — handoff

Status as of 2026-12-09. This file is for resuming work in a fresh session; it
contains no secrets.

## Repositories and versions

| Repo | URL | Version |
|---|---|---|
| App | https://github.com/robosatsfan/dealfinder | tag `v0.1.9` |
| YunoHost package | https://github.com/robosatsfan/dealfinder_ynh | `0.1.9~ynh1` |

- 177 tests pass (`pytest -q`).
- The package pins the app's GitHub tag tarball + SHA-256; upgrading the app
  means a new tag, then bumping `manifest.toml` in the package.
- The app repo `main` may contain commits after the pinned tag (e.g. this file);
  only tags matter for the package.

## What it is

One Python process on a Raspberry Pi 4 behind YunoHost SSO: FastAPI + Jinja2 +
HTMX + Pico.css, APScheduler, python-telegram-bot v21, SQLite. It hunts deals on
Kleinanzeigen, eBay, mydealz, Facebook Marketplace (logged out) and shop product
URLs, scores scam risk with weighted rules plus an optional OpenAI-compatible
LLM, and alerts via Telegram.

Deployment paths on the Pi:

- install dir: `/var/www/dealfinder` (venv in `venv/`)
- data dir: `/home/yunohost.app/dealfinder` (SQLite `dealfinder.db`, logs)
- service: `dealfinder` (systemd, hardened, `MemoryMax=300M`)
- logs: `/var/log/dealfinder/dealfinder.log`, `journalctl -u dealfinder`

## Current configuration (last known)

- **AI judge:** Google Gemini free tier. Base URL
  `https://generativelanguage.googleapis.com/v1beta/openai/`, model
  `gemini-3.8-flash`, prices 0/0, 100 calls/day. Test passed (“answered, 24
  tokens”). A 503 from Google is transient; the pipeline falls back to
  price + rules.
- **Telegram:** configured on the Pi (token + chat ID saved), test message
  sent.
- **Sources:** Kleinanzeigen is the main live source. eBay needs App ID/Cert ID
  in Settings. mydealz uses its public RSS feed. Facebook Marketplace needs a
  PLZ (per search or the default PLZ in Settings) and uses logged-out HTTP; an
  optional Apify token enables the paid fallback. Shop mode expects product URLs
  in the search query. Geizhals is unreachable (Cloudflare) and intentionally
  not scraped.
- **Reference price chain:** eBay Browse API → Amazon search → rolling medians.
- **Mode `both`:** price limit **and** AI deal score must pass.

## Fixes already shipped

- `v0.1.3`: Alembic migrations work when installed in site-packages (the first
  Pi install failed with `KeyError: 'formatters'`), plus SPDX license metadata.
- `dealfinder_ynh 0.1.3~ynh2`: nginx passes the `/dealfinder` prefix upstream;
  previously `/static/*` 404'd and the UI was unstyled.
- `v0.1.4`: AI client sends `User-Agent: DealFinder/<version>` and
  `x-opencode-session`, required by OpenCode Go.
- `v0.1.5`: Statistics page (`/stats`) with per-search offers, price
  percentiles/range bars/trend, and a local demand index built from
  Kleinanzeigen wanted ads. Server-rendered SVG bar chart, no new dependencies
  or migrations.
- `v0.1.6`: Facebook Marketplace source (logged-out HTTP, PLZ → city page via
  GeoNames + Facebook GraphQL, seller-id hashing, detail fetching) and an
  optional paid Apify fallback with daily run cap. Adds `geo_cache` and
  `apify_usage` tables plus Facebook/Apify settings. Telegram sends now pass
  photo and text options separately (`LinkPreviewOptions` instead of the
  deprecated `disable_web_page_preview`); a photo failure falls back to text and
  a throwing send leaves the listing as `new` instead of `notified`.
- `v0.1.7`: ship the bundled GeoNames PLZ extract in the release tarball (the
  old `data/` ignore rule also matched `app/data/`, so v0.1.6 could not resolve
  any postal code) and queue Facebook geo/Apify cache writes until after the run
  instead of writing through a second SQLite connection ("database is locked").
- `v0.1.8`: create the seller hash salt at startup and before a run, never from
  inside it (the v0.1.7 Pi failed every Facebook run with
  `UPDATE settings ... database is locked`). `log_event()` calls without a
  session are queued while a run is active and written after the run releases
  the lock.
- `v0.1.9`: relevance filter for Facebook results. Every model number in the
  search query must appear in the title (stronger variants like "3090 Ti" pass;
  a searched "Ti"/"Super" must be present), so fuzzy Facebook results for other
  GPU models are dropped before detail pages and scoring.

## Known issues / deliberate choices

- The YunoHost package is **not in the app catalog**; install by URL. The
  package linter passes everything except catalog membership.
- Only installation was verified on the real Pi. Upgrade, backup and restore
  were simulated on x86; a real backup/restore test on the Pi is still open.
- No automatic retry/backoff for AI 429/5xx (graceful fallback only). An
  optional `0.1.5` could add retries and a configurable timeout.
- Free AI tiers may use prompts to improve their products; listings contain
  seller names/locations.
- Geizhals/idealo are behind Cloudflare. The user chose manual checks instead
  of bypassing; do not add screenshot/OCR circumvention.
- Facebook: the `doc_id` for the city-page lookup may change; the JSON layout
  can change without notice; and logged-out access may get a login wall
  depending on IP or region. In those cases the source backs off (or uses Apify
  when configured). Never add login/cookies/CAPTCHA solving or a browser.
- Not in the YunoHost catalog, no CI workflows configured.

## Common commands

```bash
# upgrade the app package (rebuilds venv)
sudo yunohost app upgrade dealfinder -u https://github.com/robosatsfan/dealfinder_ynh

# installed version / settings
sudo yunohost app info dealfinder
sudo yunohost app setting dealfinder --list

# logs
sudo journalctl -u dealfinder -f
sudo tail -f /var/log/dealfinder/dealfinder.log

# backup / restore
sudo yunohost backup create --apps dealfinder
sudo yunohost backup restore <archive> --apps dealfinder

# local development
cd /home/ustafa/projects/dealfinder
. .venv/bin/activate
python -m app          # http://127.0.0.1:8000
pytest -q
```

## Code map

- `app/sources/` — kleinazeigen.py, ebay.py, mydealz.py, facebook.py,
  facebook_apify.py, geo.py (PLZ → city page), shop_generic.py, amazon.py
  (reference only), http.py (polite client), parsing.py
- `app/pipeline/` — runner.py (fetch→filter→details→score→decide→notify),
  filters.py, normalize.py, scam_rules.py, reference_price.py, ai_judge.py,
  decide.py, tuning.py
- `app/notify/` — telegram.py, commands.py, digest.py
- `app/web/` — routes, Jinja templates, vendored Pico.css + HTMX, charts.py
- `app/db/` — SQLModel models, Alembic migrations, session/engine
- `tests/` — fixture-based parser tests, pipeline/scam/decision/AI/reference
  tests, web smoke tests

## Suggested next steps

1. Let searches run for a few days, then review the new **Statistics** page
   (`/stats`); use ✅/🚩 feedback so the Tuning page can suggest weight changes.
2. Add eBay API keys (free at developer.ebay.com) to improve the reference
   price and enable the eBay source.
3. Test a real backup/restore on the Pi.
4. Optional: automatic AI retry/backoff and configurable timeout.

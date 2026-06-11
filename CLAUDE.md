# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```cmd
# Setup
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt

# Run (always run manually in a terminal — never start via background tasks)
python main.py

# Tests
python -m pytest tests/ -v
python -m pytest tests/test_parser.py -v
python -m pytest tests/test_analyzer.py -v
```

## Architecture

Single-process app: one `asyncio` event loop runs the Telegram bot (polling) and the OLX scheduler concurrently.

```
main.py
  └── asyncio.run(_main())
        ├── bot.build_application()   → polling loop
        └── scheduler.run_forever()   → scan loop (10–15 min interval)
              ├── parser.scrape_search()
              ├── db.*
              ├── analyzer.analyze()
              └── bot.send_notification()
```

**Data flow for each scan cycle** (`scheduler._process_search`):
1. `parser.scrape_search(url)` — calls OLX REST API, returns `list[AdItem]`
2. For each item: `db.ad_exists()` → if new, `db.save_ad()`; if seen, capture `db.get_last_price()` then `db.update_price_if_changed()`
3. **Price-drop re-alert**: if a *seen + already-notified* ad's price dropped ≥ `PRICE_DROP_THRESHOLD`, call `bot.send_price_drop()` (this path bypasses the `was_notified` skip below)
4. Skip first-time notification if `db.was_notified()` or `db.is_hidden()`
5. `db.get_recent_titled_prices()` → `analyzer.comparable_prices()` (token-overlap match) → `analyzer.analyze()` → if `result.is_good`, `bot.send_notification()` + `db.mark_notified()`

## Module responsibilities

| File | Role |
|---|---|
| `config.py` | Loads `.env` via `python-dotenv`, exposes typed constants, `setup_logging()` with rotating file handler |
| `db.py` | All SQLite access via `get_conn()` context manager (auto-commit/rollback). No ORM. |
| `parser.py` | OLX REST API client with exponential backoff (403/429/503), UA rotation. Public API: `scrape_search(url) → list[AdItem]` — never raises. |
| `analyzer.py` | Pure functions, no I/O. `analyze()` returns `AnalysisResult`; `comparable_prices()` does token-overlap product matching for the rolling average. |
| `bot.py` | Command handlers, inline callbacks, `send_notification()` / `send_price_drop()` (share `_send_card()` with photo→text fallback), `build_application()`. Access guard via `@private`. |
| `scheduler.py` | `run_forever(bot)` — infinite async loop. `run_once(bot)` — single scan cycle, safe to call directly for testing. |
| `main.py` | Entrypoint only — wires `db.init_db()`, `build_application()`, `run_forever()`. |

## Parser — OLX REST API

OLX.kz is a React SPA — HTML scraping doesn't work. Listings come from the REST API:

```
GET https://www.olx.kz/api/v1/offers/
```

`_url_to_api_params(url)` converts a user-provided OLX search URL into API query params:
- `/q-{query}/` path segment → `query`
- `search[filter_float_price:to]` → `filter_float_price:to`
- `search[filter_enum_*][0]` → `filter_enum_*[0]`
- `city_id`, `region_id`, `dist` → passed through directly

**Pagination:** `scrape_search(url, max_pages=3)` fetches up to `MAX_PAGES` pages (default 3, configurable in `.env`), using `offset` increments of 50. Stops early if a page returns fewer than 50 results. Deduplicates by `ad_id` across pages.

**City/region filtering:** pass `city_id=<id>` and `dist=<km>` as URL query params in the search URL stored in the DB. Known IDs: Астана = `87`. The `/add` bot command auto-injects `city_id` and `dist` via `_inject_geo()` if not already present — defaults from `DEFAULT_CITY_ID` and `DEFAULT_DIST_KM` in config.

Example search URL with Astana + 100km radius:
```
https://www.olx.kz/d/q-iphone/?city_id=87&dist=100&search[filter_float_price:to]=50000&search[order]=created_at:desc
```

Price is nested in the `params` array under `key == "price"`, at `value.value` (numeric). `arranged=true` means negotiable — stored as `None`.

## Database schema

Five tables in `olx_hunter.db`:
- `searches` — tracked search configs (url, price range, discount threshold, active flag)
- `ads` — unique ads by `ad_id` (PK), with `normalized_title` for similarity matching
- `price_history` — one row per price observation; new row added only when price changes
- `notifications_sent` — deduplication log; `was_notified(ad_id)` checks this
- `user_actions` — stores `hidden` / `bought` actions from inline buttons

## Key conventions

- **Never run `python main.py` as a background task** — Telegram allows only one polling connection per bot token; multiple instances cause `Conflict` errors that are hard to recover from. Always run manually in a terminal.
- **`scrape_search()` never raises** — returns `[]` on any failure so the scheduler continues with the next search
- **Blocking I/O in executor**: `await loop.run_in_executor(None, scrape_search, url, MAX_PAGES)` in `scheduler.py` keeps the event loop unblocked
- **Access control**: every bot command handler is decorated with `@private` — rejects any `chat_id != MY_CHAT_ID`
- **`send_notification()` / `send_price_drop()` return `bool`** — `mark_notified()` is only called on `True`; if Telegram is down the ad retries on the next scan cycle
- **Photo→text fallback**: `_send_card()` tries `send_photo` first; if Telegram can't fetch the OLX CDN URL it falls back to `send_message` so the listing is never lost
- **`/add` auto-injects geo** — `_inject_geo()` appends `city_id` and `dist` to any URL that doesn't already have them, using `DEFAULT_CITY_ID` / `DEFAULT_DIST_KM` from config
- **Price normalization**: prices displayed with space thousands separator (`1 500 000 тг`); stored as raw `float` in DB
- **Product similarity (the discount engine)**: `comparable_prices()` in `analyzer.py` matches ads by **token overlap**, not substring. Two titles are "the same product" if they share ≥2 significant tokens (stopwords + 1-char dropped) AND Jaccard ≥ 0.3. This is what makes the rolling average meaningful — a plain `LIKE %title%` matched almost nothing. Tune via `_MIN_SHARED_TOKENS`, `_MIN_JACCARD`, `_STOPWORDS`.
- **Price-drop re-alerts**: an already-notified ad is re-sent (reason `price_drop`) when its price falls ≥ `PRICE_DROP_THRESHOLD`. Naturally debounced — compares against the *previous recorded* price, which only updates when the price actually changes.
- **Discount accuracy**: rolling average is computed from ads the bot has seen itself — meaningful only after ~1–2 weeks of data accumulation
- **Chart rendering**: `matplotlib` with `Agg` backend (non-interactive), rendered to `io.BytesIO`, sent as PNG via `bot.send_photo()`

## Environment variables

Required: `TELEGRAM_TOKEN`, `MY_CHAT_ID`

Optional (have defaults):

| Variable | Default | Description |
|---|---|---|
| `POLL_INTERVAL_MIN` | `10` | Min minutes between scans |
| `POLL_INTERVAL_MAX` | `15` | Max minutes between scans |
| `DEFAULT_DISCOUNT_THRESHOLD` | `30.0` | % below avg to trigger discount alert |
| `PRICE_DROP_THRESHOLD` | `15.0` | % drop on a seen ad to trigger a re-alert |
| `ROLLING_AVG_DAYS` | `14` | Days of history for rolling average |
| `DEFAULT_CITY_ID` | `87` | City ID auto-applied by `/add` (87 = Астана) |
| `DEFAULT_DIST_KM` | `100` | Radius in km auto-applied by `/add` |
| `MAX_PAGES` | `3` | Pages fetched per search cycle (50 ads/page) |

## Adding a new bot command

1. Write `async def cmd_foo(update, context)` in `bot.py`, decorated with `@private`
2. Register it in `build_application()`: `app.add_handler(CommandHandler("foo", cmd_foo))`
3. Add to the `/help` text in `cmd_help()`

## Adding a new search manually (via Python)

```python
import db
db.init_db()
sid = db.add_search("Название", "https://www.olx.kz/d/q-запрос/?city_id=87&dist=100&search[filter_float_price:to]=70000")
db.update_search_prices(sid, 0, 70000)
```

# File Map

## Core Application

### `app.py`
- **Purpose:** Flask web server + background scanner orchestration
- **Key Functions:**
  - `scanner_loop()` — Main background thread, cycles through games/bundles
  - `/api/games` — Returns filtered/sorted game list
  - `/api/events` — SSE stream for real-time updates
  - `/api/scanner/start`, `/api/scanner/stop` — Control scanner
  - `load_cache()`, `save_cache()` — Atomic JSON persistence
- **Responsibilities:** HTTP routing, thread management, event broadcasting

### `scraper.py`
- **Purpose:** Steam API interaction and data enrichment
- **Key Classes:** `SteamScraper`
- **Key Methods:**
  - `get_all_game_appids()` — Fetch pages of game IDs from Steam search
  - `enrich_game()` — Full pipeline: get price → fetch cards → calculate ROI
  - `_get_price_kzt()` / `get_prices_kzt_batch()` — Store prices in KZT (one / 50 games)
  - `_market_query()` — Steam Market query actions (2026 Market frontend)
  - `_get_card_data()` — cards of a game, price of the 3 cheapest (history capped by the
    cheapest listing → best bid) and the instant price from their buy orders
  - `_get_card_history()` — 30-day median and volume via `actions/QueryPriceHistory`
  - `_get_card_order_counts()` — best bid/ask and order counts via `orderbook/Load`
  - `_realistic_stat()` / `_instant_card_price()` — listing cap / sell-at-once price
  - `calc_roi()` — ROI with card drops formula and `market_net_proceeds()` fees
  - `calc_instant_roi()` — the same ROI by the instant price (None when unknown)
  - `process_bundle()` — Parse bundle page, enumerate contained games
- **Responsibilities:** Web scraping, data validation, realistic pricing

### `templates/index.html`
- **Purpose:** Single-page web interface
- **Key Sections:**
  - Header with live stats (total games, profitable count, avg ROI)
  - Scanner status bar (phase, checked count, current game name)
  - Controls (type filter, sort, price/ROI range)
  - Stats grid (totals, best ROI)
  - Main table with expandable bundle rows
  - CSS (dark terminal theme)
  - JavaScript (SSE connection, table rendering, filtering)
- **Responsibilities:** UI rendering, real-time updates via SSE, user interactions

## Configuration & Data

### `requirements.txt`
- Python dependencies: Flask, requests, BeautifulSoup4, lxml

### `data/games_cache.json`
- Persistent storage of games and bundles
- Atomic writes (write to `.tmp`, then rename)
- Survives app crashes

### `data/card_cache.json`
- Card summaries per game (and card details once opened), stamped with the pricing model

### `.gitignore` (implicit)
- `data/` directory (user data)
- `.venv/` (virtual environment)
- `__pycache__/` (Python cache)

## Documentation

### `.ai/` directory
- `current-task.md` — What we're working on right now
- `architecture.md` — System design and data flow
- `decisions.md` — Design choices and why
- `known-issues.md` — Bugs and limitations
- `ai-changelog.md` — AI work history
- `project-summary.md` — High-level overview

## Deployment

### No special files yet
- App runs on any Python 3.10+ with Flask
- For production: replace Flask dev server with Gunicorn/Waitress
- Could add `Procfile` for Railway/Heroku
- Could add `requirements-lock.txt` for reproducible installs

## Tests

### `tests/`
- `test_scraper_pricing.py` — fees, Market search/history/order book parsing, card pricing
  fallbacks, batch Store prices, NSFW descriptors (Steam calls replaced by fakes)
- `test_app.py` — cache load/recompute/quarantine, write guard, `/api/games` params,
  `price_one_game`, re-pricing order, price refresh, SSE overflow, card-details cache
- Run: `python -m unittest discover -s tests` (stdlib only, works on temp files)

## Missing/Future

- Logging (only print statements)
- Database (currently JSON — fine for <5000 items)
- Docker (could add if needed)

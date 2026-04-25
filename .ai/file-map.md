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
  - `_get_price_usd()` — Steam Store API for game price
  - `_get_card_data()` — List all cards for a game, fetch history for each
  - `_get_card_history()` — Steam Market history endpoint (NEW)
  - `calc_roi()` — ROI calculation with card drops formula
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

## Missing/Future

- Tests (none yet)
- Logging (only print statements)
- Database (currently JSON — fine for <5000 items)
- Docker (could add if needed)

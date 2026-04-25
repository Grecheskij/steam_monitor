# Architecture Overview

## Data Flow

```
Steam Store API
       ↓
get_all_game_appids() → [appid, name] tuples
       ↓
enrich_game(appid) →
    ├─ _get_price_usd(appid) → real price from Steam
    ├─ _get_card_data(appid) →
    │   ├─ GET /market/search/render/ → list all cards
    │   ├─ For each card: _get_card_history() → 30-day median + volume
    │   └─ Filter by volume (discard low-volume manipulated cards)
    └─ calc_roi() → ROI % based on realistic prices
       ↓
    Save to cache + push SSE event
       ↓
Browser receives /api/events stream
       ↓
HTML renders new rows with animation
```

## Key Components

### Backend (`app.py`)

- **Flask server** (port 5000)
- **Scanner thread** (`scanner_loop()`) — runs in background, never blocks web requests
- **SSE endpoint** (`/api/events`) — streams game_found, bundle_found, status events
- **REST API** — `/api/games`, `/api/stats`, `/api/scanner/start`, `/api/scanner/stop`
- **Cache management** — atomic JSON writes to prevent corruption

### Scraper (`scraper.py`)

- **SteamScraper class** — handles all Steam API calls with rate-limit backoff
- **Real price detection** — uses `_get_card_history()` to fetch actual 30-day median prices
- **Bundle support** — can parse bundle pages and enumerate contained games
- **Game enrichment pipeline** — `enrich_game()` validates price → cards → ROI in one go

### Frontend (`templates/index.html`)

- **Status bar** — shows current scanner phase, checked count, found count
- **Controls** — filter by type (all/games/bundles), sort by ROI/price/volume
- **Live table** — tbody updates on SSE events, new rows animate in
- **Bundle expand** — click bundle row to see contained games and their individual ROI
- **Real-time stats** — totals, profitability count, average ROI update live

## Rate Limiting

Steam throttles requests after ~100 calls in quick succession. Scraper handles this:
- 0.6s–1.2s delays between requests
- 429 errors trigger 30s wait with exponential backoff
- Respects rate limits gracefully (doesn't crash)

## Storage

```
data/
└── games_cache.json
    ├── games: [{ appid, name, price, card_count, avg_card_price, avg_volume, liquid, roi, ... }]
    ├── bundles: [{ appid, name, price, game_count, games: [...], roi, ... }]
    └── last_updated: ISO timestamp
```

**Atomic writes:** Write to `.tmp` file first, then `os.replace()` — prevents partial/corrupt JSON on crash.

## Threading Model

- **Main thread:** Flask request handler, SSE connections
- **Scanner thread:** 1 background thread that runs continuously
  - Sleeps are intentional (Steam API backoff, not blocking)
  - Pushes events to queue that SSE sends to all connected clients
  - Can be stopped cleanly via `/api/scanner/stop`

**No race conditions:** 
- Cache accessed under lock
- Queue is thread-safe
- JSON writes are atomic

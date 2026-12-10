# Architecture Overview

All prices are in **KZT**: Store requests use `cc=kz`, Market requests `currency=37`.

## Data Flow

```
Steam Store search (infinite=1)
       ↓
scanner_loop(): get_all_game_appids() → [appid, name]
       ↓  new appid only
_get_price_kzt(appid) + _get_nsfw_status(appid)      (Store appdetails)
       ↓
saved with pricing_status="pending", appid added to pricing_queue
       ↓  SSE game_found
pricing_loop()  (own thread, one game every ~17 s: 8 s pause + 7 Market requests)
    ├─ every 3 h: refresh_game_prices() → appdetails for 50 games per request
    ├─ next_pricing_appid():
    │     1. old-model estimates with ROI ≥ 40%   (priority band)
    │     2. pricing_queue (new games, retries after rate limits)
    │     3. estimates older than 7 days or from an older model
    └─ price_one_game() → SteamScraper._get_card_data(appid):
          ├─ Market actions/Search          → normal cards, cheapest first
          ├─ for the 3 cheapest listed cards:
          │     actions/QueryPriceHistory   → 30-day weighted median + volume
          │     orderbook/Load              → median capped by the cheapest listing;
          │                                   best buy order (price if nothing sold,
          │                                   and the instant price)
          └─ _summarize_card_stats()         → avg_card_price, liquid, instant_card_price
       ↓
calc_roi(): drops = ceil(cards / 2); income = drops × market_net_proceeds(price)
calc_instant_roi(): the same with the instant price (None when not every card has a buyer)
       ↓
save cache + SSE game_updated  (bulk changes: one data_changed)
       ↓
Browser: /api/events → table updates
```

Steam Market query actions are plain GETs:
`https://steamcommunity.com/market/<page>?q=<action>&qp=<JSON array of args>` with header
`x-valve-request-type: queryAction`; the answer is `{"data": ..., "metrics": ...}`.

## Key Components

### Backend (`app.py`)

- **Flask server** — `127.0.0.1:5000` by default (`HOST`, `PORT`, `STEAM_MONITOR_DEBUG`);
  other devices reach it through Tailscale Serve, never hosting abroad (decision 16)
- **Scanner thread** (`scanner_loop()`) — discovers games, never prices cards itself
- **Pricing thread** (`pricing_loop()`) — card pricing queue, background re-pricing,
  periodic game price refresh; started lazily by `ensure_pricing_thread()`
- **SSE endpoint** (`/api/events`) — per-client queue (200 events)
- **REST API** — `/api/games`, `/api/stats`, `/api/lookup`, `/api/games/<appid>/cards`,
  `/api/games/<appid>/status`, `/api/scanner/start|stop|status|clear`,
  `/api/pricing/status|refresh`
- **Write guard** — `reject_cross_site_writes()` refuses cross-site POSTs

### Launcher (`launcher.pyw`, Windows)

- Desktop shortcuts from `create_shortcuts.ps1`; starts `app.py` with `.venv` `pythonw`
  in the project folder, PID in `data/app.pid`, output in `data/app.log`; `--stop` ends it.
  The app itself is unchanged

### Scraper (`scraper.py`)

- **SteamScraper** — Steam calls with rate-limit handling and per-endpoint cooldowns
- **`market_net_proceeds()`** — seller income after Steam's 5% + 10% fees (5 ₸ minimum each)
- **`PRICING_MODEL_VERSION`** — bump when the pricing method changes; old estimates are redone
- **Bundle support** — `process_bundle()` still parses bundle pages, but discovery finds
  no bundles at the moment (see known issues)

### Frontend (`templates/index.html`)

- **Status bar** — scanner phase, pricing queue, "Обновляю цены игр", rate-limit cooldown
- **Controls** — type, sort (incl. name), ROI and price sliders (debounced), list search
- **Live table** — per-item SSE updates; `data_changed`/`resync` reload the list;
  renders wait while a status dropdown has focus
- **Card details** — per card: 30-day median, best buy order, lowest listing, sales,
  buy orders, listings, 90-day chart
- **Old estimates** — ROI dimmed with `≈` when `pricing_model` is older than the server's
- **Instant ROI** — «сразу X%» under the ROI; sortable as "ROI сразу"
- **Narrow screens** — `@media` blocks at the end of the `<style>`: below 1120 px rows,
  card details and bundle contents become cards; below 900 px the header and controls
  compact; below 600 px the tiles wrap (decision 17)

## SSE Events

| Event | When | Client action |
|-------|------|---------------|
| `status`, `checking`, `done`, `error` | scanner progress | status bar |
| `game_found`, `bundle_found` | new item | buffered insert (2 s) |
| `game_updated` | one game changed | merge into the list |
| `pricing_status` | pricing loop state | status bar |
| `data_changed` | many games changed (`reason`: `prices`, `pricing_reset`) | reload list |
| `resync` | this client's queue overflowed | reload list, stats, pricing status |
| `ping` | every 20 s idle | — |

## Rate Limiting

- Market: ~1 s between requests, 8 s between games; HTTP 429 or envelope `eResult`
  25/84 → 10-minute cooldown for that endpoint, 15-minute pause of the pricing loop
- Store: 0.35–1 s between requests; price refresh = 1 request per 50 games

## Storage

```
data/
├── games_cache.json
│   ├── games: [{ appid, name, price, discount, card_count, avg_card_price, avg_volume,
│   │             liquid, drops, card_income, roi, instant_card_price, instant_roi,
│   │             pricing_status, pricing_model,
│   │             pricing_updated_at, price_checked_at, user_status, nsfw, ... }]
│   ├── user_statuses: { "<appid>": "owned" | "want" | "skip" }   (kept by "✕ Очистить")
│   ├── bundles: [...]
│   ├── pricing_queue: [appid, ...]
│   └── currency: "KZT", last_updated
└── card_cache.json
    └── items: { "<appid>": { summary, status, fetched_at, model, details?, details_model? } }
```

**Atomic writes:** write `.tmp`, then `os.replace()`. A corrupt file is moved aside to
`<file>.corrupt-<timestamp>`, never deleted.

## Threading Model

- **Request threads** (Flask `threaded=True`) and **SSE generators**
- **Scanner thread** and **pricing thread**
- `_cache_lock` (RLock) guards every read-modify-write of `games_cache.json` in memory;
  network calls run outside it. API responses serialize copies taken under the lock.
- `_card_cache_lock`, `pricing_lock`, `scanner_lock`, `_sse_clients_lock` guard their own state.

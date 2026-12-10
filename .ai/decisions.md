# Design Decisions & Rationale

## 1. Real-time Updates via SSE, Not Polling

**Decision:** Use Server-Sent Events for live game updates instead of frontend polling

**Why:**
- ✅ Instant feedback (no 30s lag waiting for next poll)
- ✅ Low bandwidth (one-way, no heartbeat overhead)
- ✅ Simpler than WebSockets for this use case
- ❌ Polling would spam API every 5s = bad UX

**Trade-off:** Requires persistent connections, but Flask handles this easily with threading

---

## 2. Background Thread for Scanning, Not Scheduled Tasks

**Decision:** Single daemon thread continuously scans, doesn't restart between requests

**Why:**
- ✅ Doesn't block web requests (threaded)
- ✅ Can scan 2000+ games per cycle without user waiting
- ✅ Natural progress (find a game → push event → user sees immediately)
- ❌ Requires thread-safe cache access

**Alternative considered:** APScheduler (external task queue) — rejected as overkill for single thread

---

## 3. JSON Cache, Not Database

**Decision:** Use `data/games_cache.json` instead of SQLite/PostgreSQL

**Why:**
- ✅ No schema migrations needed
- ✅ Easy to inspect/backup (plain text)
- ✅ Atomic writes protect against corruption
- ✅ <5000 items fits in memory easily
- ❌ No querying (we load all items and filter in memory)

**Upgrade path:** If >50k games, switch to SQLite with same JSON structure as schema

---

## 4. Steam Market Price History, Not Current Listings

**Decision:** Use 30-day weighted median + volume check instead of current `sell_price`

**Why:**
- ✅ Detects price manipulation (Summer Sale card at $5 one listing)
- ✅ Reflects real liquidity (cards with <5 sales/30d are dead)
- ✅ Prevents buying games with unsellable cards
- ❌ Slower (1 API call per card per game, ~3-5s per game)

**Updated 2026-12-10 (session 6):** Steam rebuilt the Market in 2026. The old
`/market/search/render/` returns 404, anonymous `/market/pricehistory/` returns 400,
and listing pages no longer carry `Market_LoadOrderSpread`. All Market reads now go
through the frontend's "query actions" (`SteamScraper._market_query`):
`GET /market/<page>?q=<action>&qp=<json args>` with header `x-valve-request-type: queryAction`.
Used actions: `actions/Search` (cards of a game, cheapest first), `actions/QueryPriceHistory`
(KZT history, `ecurrency` 37) and `orderbook/Load` (best bid/ask, order counts).

**Fallback order for a card's price:** 30-day sales median, capped by today's cheapest
listing when that is lower → best buy order (bid, marked `estimated`, never "liquid") →
nothing. A listing can only **lower** a price, never set or raise one: the old "listing
estimate" fallback stored inflated prices as finished results (VOI: 149.6 ₸ listing
estimate vs 65 ₸ real median, ROI 156% vs 65%).

**Why the cap (model 3):** the median trails a falling market. VOI on 2026-12-10: median
65.07 ₸, cheapest listing 56 ₸, best bid 44 ₸ — ROI 65.5% by median, 55.2% now.

**Instant ROI:** the same conservative rule applied to the best buy orders of the sampled
cards: what selling every drop at once pays. Known only when every sampled card has a
buyer of at least 15 ₸; otherwise it is left empty, not guessed.

**Cost:** every sampled card now gets its order book, one extra `orderbook/Load` per card
(7 Market requests per game instead of about 4). A rate-limit answer from the order book
pauses pricing like one from the price history.

---

## 10. Queued ROI Pricing, Not Inline Scanner Pricing

**Decision:** Scanner discovery saves games with `pricing_status="pending"` and a separate background pricing loop calculates card ROI from `pricing_queue`

**Why:**
- ✅ Steam Market rate limits should not be stored as real `0%` ROI
- ✅ Discovery can continue while Market pricing is cooling down
- ✅ Pending/rate-limited games survive restarts through `games_cache.json`
- ✅ Card details opened in the UI are cached in `data/card_cache.json` and update the main table
- ❌ Full ROI coverage is slower, but the table distinguishes unknown ROI from real zero ROI

**UI rule:** `0.0%` means completed calculation with zero ROI. Pending/rate-limited pricing is displayed as `—`.

---

## 5. Atomic File Writes (Temp → Rename)

**Decision:** Write JSON to `.tmp` file, then `os.replace()` instead of direct overwrite

**Why:**
- ✅ Prevents corruption on app crash mid-write
- ✅ No corrupted JSON that breaks next load
- ✅ Minimal overhead (one extra syscall)
- ❌ Slightly more code

**Experience:** Fixed this after early data loss from direct writes

---

## 6. UTF-8 Encoding Explicitly

**Decision:** Always specify `encoding="utf-8"` in `open()` calls

**Why:**
- ✅ Windows defaults to cp1252 (breaks on Japanese/Chinese game names)
- ✅ Cross-platform consistency (Linux/Mac default to UTF-8, Windows doesn't)
- ❌ One extra parameter every time

**Lessons:** Hit this bug when Scanner found "召唤之王" (Chinese game)

---

## 7. Bundle Expand UI (Not Separate Tab)

**Decision:** Bundles shown in table, click to expand and see contained games inline

**Why:**
- ✅ One unified view (games + bundles in same list)
- ✅ Can see bundle ROI vs individual game ROI immediately
- ✅ Easier to compare (both in same table)
- ❌ More DOM manipulation

---

## 8. No Authentication (Local App)

**Decision:** No login, no API key protection

**Why:**
- ✅ Designed for local development (localhost:5000)
- ✅ No user data stored (only games/bundles, not usernames)
- ✅ If deployed, behind corporate firewall or auth reverse proxy
- ⚠️ Don't expose 5000 to public internet without protection
- ✅ Cross-site writes from other websites are blocked (see decision 14)
- ✅ Remote access goes through Tailscale Serve, tailnet devices only (see decision 16)

---

## 9. Separate .ai/ Directory for AI Context

**Decision:** All project memory in `.ai/` for easy pickup by new AI sessions

**Why:**
- ✅ Next AI chat can be productive immediately
- ✅ Avoids reading old conversation logs
- ✅ Structured format (specific files per topic)
- ✅ Can be committed to git (not secrets)

---

## 11. Real Steam Fee Schedule, Not a Flat 0.87

**Decision:** `market_net_proceeds()` reproduces Steam's fees — 5% Steam + 10% publisher,
each computed on the seller's net, floored, and never below a minimum (5 ₸ in KZT,
read from a live listing: buyer 56 ₸ = net 46 + 5 + 5).

**Why:**
- ✅ Cheap cards lose far more than 13%: a 26.7 ₸ card nets 16.7 ₸ (62.5%), not 23.2 ₸
- ✅ Most cards in this app cost 15–60 ₸, exactly where the minimum fee dominates
- ❌ If Steam changes the KZT minimum, `MARKET_FEE_MINIMUM_KZT` must follow

Cached ROI is recomputed from stored prices on every load (`recompute_cached_rois`),
so formula fixes reach old data without re-fetching.

---

## 12. Versioned Pricing Model and Background Re-pricing

**Decision:** Every finished estimate is stamped with `pricing_model`
(`PRICING_MODEL_VERSION` in `scraper.py`). The pricing loop, when its queue is empty,
re-prices finished games that are older than `CARD_PRICING_TTL_SECONDS` (7 days) or
were priced by an older model. Old-model estimates with ROI ≥ `PRIORITY_REPRICE_MIN_ROI`
(40%, the UI's yellow/green bands) go **before** the new-games queue.

Game prices are refreshed separately: `refresh_game_prices()` re-reads all KZT prices
every `PRICE_REFRESH_INTERVAL_SECONDS` (3 h) with one Store request per 50 games
(`appdetails?appids=a,b,...&filters=price_overview`) and recomputes ROI from the
stored card price.

**Why — volatility vs cost:**
- Game prices change with every sale and are cheap to read (50 per request) → refresh often
- Card prices drift slowly and cost several rate-limited Market requests → refresh weekly
- On 2026-12-10, 1517 of 2197 cached game prices (69%) had changed since September

A failed background refresh keeps the previous estimate visible and retries later;
it never replaces a known estimate with "pending". Card details have their own
`details_model` stamp, so a summary-only re-price does not make old details look current.

**Model history:** 1 — old endpoints, flat `× 0.87`; 2 — 2026 Market API, real fees,
no listing prices; 3 — listing cap and instant ROI (see decision 4).

**UI rule:** an ROI from an older model is dimmed and prefixed with `≈` (tooltip explains).
Under a current ROI the table shows the instant ROI as «сразу X%» when it is known.

**Health signal:** `pricing_state` tracks `last_attempt_at` and `last_success_at` (reset to
start-up time). When attempts keep failing for 6 h the status bar turns red and says that
Steam Market is down or changed its API. Before, a total Market failure showed only as
«ошибка» in single rows.

---

## 13. Bulk SSE Events: `data_changed` and `resync`

**Decision:** Per-item events (`game_found`, `game_updated`, ...) stay as they were.
Operations that touch many games send a single `data_changed` event instead
(`reason`: `prices` or `pricing_reset`); the client reloads the list (debounced).
If a client's queue (200 events) overflows, the server drains it and sends `resync`
instead of dropping the client.

**Why:** "↻ ROI" used to send one `game_updated` per game (2197); the 201st overflowed
the queue and `push_event` silently removed the client — the tab kept receiving pings
from its generator but no more updates.

---

## 14. Localhost Write Guard and Safe Defaults

**Decision:** `reject_cross_site_writes()` refuses non-GET requests whose
`Sec-Fetch-Site` is not `same-origin`/`none` or whose `Origin` host differs from the
request host. The server binds to `127.0.0.1` by default; the Werkzeug debugger is
opt-in (`STEAM_MONITOR_DEBUG=1`); `HOST`/`PORT` come from the environment.

**Why:** Any website open in the same browser could POST to `localhost:5000/api/scanner/clear`
and wipe the cache with the user's "Купил" marks. `debug=True` exposes an interactive
debugger that runs code from the browser — fatal with `HOST=0.0.0.0`.

**Also:** a corrupt cache file is moved aside to `<file>.corrupt-<timestamp>` instead of
being deleted, because it holds user statuses.

---

## 15. User Statuses Outlive "✕ Очистить"

**Decision:** "Купил / Хочу / Не хочу" are stored twice in `games_cache.json`: on each game
(`user_status`, what the UI reads) and in `user_statuses` (appid → status), which
"✕ Очистить" keeps. `normalize_cache()` runs on every load and save: a game's non-empty
status is recorded in the map, and a game without one (a newly found game) gets it from
the map. The status route removes the map entry when a status is cleared.

**Why:** statuses are the user's decisions, not scan results; clearing exists to rescan
prices, not to forget what the user owns. A separate file was not needed: the map
lives in the same atomically written cache, and old caches seed it from their games.

---

## 16. Runs on a Kazakh IP; Phones Reach It via Tailscale Serve

**Decision:** the app runs on the user's PC in Kazakhstan, bound to `127.0.0.1:5000`.
Other devices open it through `tailscale serve --bg 5000` at `https://<pc>.<tailnet>.ts.net`,
which only the user's tailnet devices can reach. No cloud hosting abroad (chosen by the
user on 2026-12-10 over a VPS in Kazakhstan).

**Why:**
- The Steam Market answers anonymous requests in the currency of the caller's IP country
  and ignores `country`, `currency` and `cc`; a third `qp` argument is a 400. Checked on
  2026-12-10: the same order book gave 44/56 ₸ from the PC and $0.09/$0.12 from a server
  abroad, even with `country=KZ&currency=37`. The app drops non-KZT Market answers, so on
  Railway/Render (US, EU, Singapore) no card would get a price. The store honors `cc=kz`.
- Converting USD back to KZT was rejected: Steam rounds dollar prices to a cent (~5 ₸), so
  on 9–12¢ cards each price can be off by up to ~5%; it also adds an exchange-rate source.
- Tailscale Serve keeps the app on localhost (no firewall rule, no public port, HTTPS) and
  passes the phone's Host header through (`ipn/ipnlocal/serve.go`: `r.Out.Host = r.In.Host`),
  so the write guard (decision 14) accepts the phone's same-origin writes and still blocks
  other sites. Covered by `test_phone_through_tailscale_serve_can_write`.

**Don't:** use `tailscale funnel` — it publishes the app to the internet without auth.

---

## 17. Narrow Screens: CSS-Only Cards

**Decision:** below 1120 px (where the ~1100 px table stops fitting) every game or bundle
row is laid out as a card with CSS grid areas; cell labels come from `::before` rules keyed
to the column position. The markup and `renderTable()` are unchanged, so live updates,
the status dropdown, card details and the bundle expand logic work the same on phones.

**Why:** phones reach the app through Tailscale (decision 16); a CSS-only layout cannot
break the SSE rendering path. Wider screens keep the original table.

**Keep in sync:** the `nth-child` rules follow the column order of `<thead>`/`renderTable()`,
`renderCardDetailsContent()` and `renderBundleGames()`. Adding or moving a column means
updating the matching rules in the `@media (max-width: 1120px)` block.

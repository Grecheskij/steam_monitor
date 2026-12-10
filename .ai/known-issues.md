# Known Issues & Limitations

## Critical Issues (Fix if Encountered)

### Steam Market Rebuilt in 2026 (FIXED in session 6, watch it)
- **Was:** `/market/search/render/` → 404, anonymous `/market/pricehistory/` → 400, listing
  pages without `Market_LoadOrderSpread`. With the old code every game would end as `error`.
  (The cache was last saved on 2026-09-15, so the app had apparently not run since.)
- **Fix:** Market reads use the new frontend query actions (`_market_query`, decision 4).
- **Risk:** These actions are undocumented. If pricing breaks again, first check that
  `actions/Search`, `actions/QueryPriceHistory` and `orderbook/Load` still answer
  (`{"data": ...}`); `tests/test_scraper_pricing.py` pins the expected response shapes.
- **Early warning:** the status bar turns red after 6 h of attempts without one success.
- **Fees can vary now:** since 2026-11-23 developers may set a custom Market fee for their
  items. The model assumes 10% + 5 ₸ minimum for the publisher part (verified on one live
  card listing); if card fees start to differ, read the fee per item instead.

### Stale Game Prices (FIXED in session 6)
- **Was:** A game's price was read once at discovery and never again. Ended discounts kept
  games at the top (Bulb Boy 175 → 1750 ₸). 69% of cached prices had changed.
- **Fix:** `refresh_game_prices()` every 3 h, 50 games per Store request (decision 12).

### Inflated ROI from Listing Estimates and Flat Fee (FIXED in session 6)
- **Was:** On rate limits the card price fell back to the cheapest listing (converted from
  USD) and was stored as a finished result; income used a flat `× 0.87`.
- **Fix:** Listings are never a price; fees follow Steam's schedule; old estimates are
  re-priced in the background, highest ROI first, and shown with `≈` until then.

### Lost Live Updates After "↻ ROI" (FIXED in session 6)
- **Was:** One SSE event per game overflowed the 200-event client queue; the client was
  silently dropped and the table stopped updating until reload.
- **Fix:** One `data_changed` event; overflow sends `resync` (decision 13).

### Cross-Site Wipe and Debugger Exposure (FIXED in session 6)
- **Was:** Any website could POST to `localhost:5000/api/scanner/clear`; `debug=True` always.
- **Fix:** Cross-site write guard, `127.0.0.1` default, debugger opt-in (decision 14).

### Concurrent Cache Writes (FIXED in session 6)
- **Was:** The scanner, the pricing thread and request handlers read-modify-wrote the shared
  cache without a common lock; `list.sort()` empties the list while it runs, so a
  concurrent `json.dump` could save a truncated game list.
- **Fix:** Every read-modify-write holds `_cache_lock`; API responses serialize snapshots.

### JSON Cache Corruption (FIXED)
- **Was:** Direct file writes could be interrupted, leaving corrupt JSON
- **Fix:** Now uses atomic `write to .tmp → os.replace()` pattern
- **Mitigation:** A corrupt file is moved aside to `data/games_cache.json.corrupt-<timestamp>`
  (it holds your "Купил" marks) and the app starts with an empty cache. Repair or restore
  that file by hand instead of deleting it.

### Windows Encoding on Game Names (FIXED)
- **Was:** Games with Asian characters (召唤之王) crashed scanner
- **Fix:** All `open()` calls now explicitly use `encoding="utf-8"`
- **Mitigation:** Already fixed in current code

---

## Performance Issues (Known, By Design)

### Scanner Slowness (Intentional)
- **Symptom:** Takes 30+ minutes to scan 2000 games, not instant results
- **Reason:** Steam API rate limits force ~1s delays between requests, plus each game needs 2–3 Steam calls (price + cards + history)
- **Not a bug:** This is how fast Steam allows
- **Optimization:** Can reduce delay slightly if Steam doesn't throttle us

### SSE Connection Drops on Long Wait
- **Symptom:** If scanner idle for >30min, browser might close connection
- **Fix:** SSE reconnects automatically with exponential backoff
- **Mitigation:** Server sends "ping" keep-alive events every 20s

---

## Data Quality Issues

### Price Manipulation (Now Better Detected)
- **Symptom:** Games show 500%+ ROI
- **Root Cause:** One expensive card listing at $5, but real trades are at $0.05
- **Fix:** `_get_card_history()` now filters by volume (< 5 sales/30d = ignore)
- **Remaining:** Can't detect all manipulation patterns (e.g., if 10+ fake sales at high price)

### 30-Day Median Lags a Falling Market (FIXED in session 6, pricing model 3)
- **Symptom:** ROI used the 30-day median, but today's market can be lower. VOI on
  2026-12-10: cheapest card median 65.07 ₸, lowest listing 56 ₸, best buy order 44 ₸.
- **Fix:** price = min(30-day median, lowest listing); the instant ROI by best buy
  orders is shown under the ROI as «сразу X%». VOI checked live: ROI 65.5% → 55.2%,
  instant 40.8%.
- **Cost:** one extra `orderbook/Load` per sampled card.
- **Remaining:** the instant ROI is empty when one of the sampled cards has no buy order.

### Bundle Discovery Returns Nothing (OPEN)
- **Symptom:** `get_bundle_ids_from_page()` finds 0 bundles (the bundles page redirects);
  `bundles` in the cache is empty.
- **Proposal:** discover bundles through `IStoreBrowseService` or the Store search
  filtered to bundles (verify the filter id first), not the old bundles page.

### Bundle Data Incomplete
- **Symptom:** Some bundles show 0 games detected
- **Cause:** Steam bundle page HTML structure varies, sometimes game list isn't in `data-ds-appid`
- **Workaround:** Bundles still show aggregate ROI, just can't expand
- **Fix:** Would need to scrape each game in bundle individually (slow)

### Cards with No Sales This Month
- **Symptom:** Card has no 30-day median
- **Cause:** No trades in 30 days (dead market)
- **Behavior (session 6):** the best buy order is used if it is at least 15 ₸ — that is a
  price you can actually sell at instantly. Such games are never marked liquid. Without a
  buy order the card has no price (`no_price`), and its cards are not counted.

---

## Known Limitations (Not Bugs)

### No Foil Card Support
- **Current:** Only normal cards, foils filtered out
- **Reason:** Foils are rare, low volume, not worth complexity
- **Could fix:** Remove foil filter, but most games have <5 foil trades

### Single Region (Kazakhstan, KZT)
- **Current:** Game prices are read with `cc=kz`, card prices in KZT (`currency=37`);
  constants `STEAM_COUNTRY_CODE`, `STEAM_CURRENCY_ID` in `scraper.py`
- **Impact:** Another region needs other constants and a new cache (currency is checked on load)
- **Note:** The KZT market fee minimum (5 ₸) is region-specific too

### Bundles Don't Include DLC Card Bundles
- **Current:** Only bundles from `/store.steampowered.com/bundles/` tab
- **Missing:** DLC bundles, event bundles (temporal, removed after event)
- **Reason:** Harder to enumerate without being on Steam's bundle feed
- **Impact:** Some arbitrage opportunities missed

### No Historical ROI Tracking
- **Current:** Cache only stores latest prices, no time-series
- **Missing:** Can't see if a game's ROI improved/worsened over time
- **Could add:** Store `(timestamp, price, avg_card_price)` per game

---

## Deployment Gotchas

### Hosting Outside Kazakhstan Leaves Every Game Without ROI (Steam behavior)
- **Symptom:** on a server abroad no card gets a price; the log shows
  `[pricehistory] got currency 1, expected 37; ignoring`
- **Cause:** the Steam Market answers anonymous requests in the currency of the caller's IP
  country and ignores `country`, `currency` and `cc`. Checked 2026-12-10: the same order book
  gave 44/56 ₸ from the PC and $0.09/$0.12 from abroad, even with `country=KZ&currency=37`.
  Game prices are fine: the store honors `cc=kz`
- **Fix:** run on a Kazakh IP — the user's PC with Tailscale Serve (decision 16) or a VPS in
  Kazakhstan. Railway and Render have no Kazakh region

### No Production Server Config
- **Current:** Runs on Flask dev server (fine for localhost)
- **Issue:** Flask dev server not suitable for internet exposure
- **Fix if deploying:** Use Gunicorn/Waitress + reverse proxy (nginx)

### Environment Variables
- **Current:** `HOST` (default `127.0.0.1`), `PORT` (default `5000`),
  `STEAM_MONITOR_DEBUG=1` turns on the Werkzeug debugger (never with a public `HOST`)
- **No authentication:** publishing the app needs an auth proxy in front of it

### "✕ Очистить" Wiped User Statuses (FIXED in session 6)
- **Was:** Clearing the cache also deleted "Купил / Хочу / Не хочу" marks (the real cache
  held 41 «Купил» and 1 «Не хочу» on 2026-12-10)
- **Fix:** statuses live in `user_statuses` (appid → status) inside `games_cache.json`;
  clearing keeps the map, and a game found again gets its status back (decision 15)
- **Remaining:** a status of a game that is not in the list cannot be changed until the
  game is found again

### No Monitoring/Logging
- **Current:** Only `print()` statements
- **Issue:** Can't diagnose issues after-the-fact
- **Could add:** Python logging to file, error notifications

### No Rate Limit Awareness (Steam Might Change)
- **Current:** 1s delays are empirically safe
- **Risk:** Steam could tighten throttling without notice
- **Mitigation:** App will slow down but won't break (handles 429s gracefully)

---

## UI/UX Known Issues

### No Narrow-Screen Layout (FIXED in session 6)
- **Was:** on a 375 px phone the games table was ~1290 px wide and ROI needed sideways
  scrolling; the header kept its fixed 52 px height while its stats wrapped, so the update
  time spilled over the status bar. Even at 1280 px the ROI column was cut: `.game-name` is
  an inline span, so its `max-width:210px` and ellipsis never applied and the longest name
  made the "Игра" column ~565 px wide
- **Fix:** `.game-name` is `inline-block` (names truncate at 210 px, full name in `title`);
  CSS-only `@media` blocks turn rows into cards below 1120 px (decision 17)
- **Checked 2026-12-10** at 375×812, 844×390, 1024, 1119/1121 and 1280 px on a data copy:
  no sideways scrolling, card details, status change and a test bundle work; the desktop
  table is unchanged apart from the truncated names

### Bundle Expand Shows All Games, Even Paid Ones
- **Symptom:** "Contain 3 games with cards" but expand shows 5 (2 without cards)
- **Current behavior:** All games in bundle are shown
- **Could improve:** Hide games with 0 cards or show badge

### No Duplicate Detection Across Cycles
- **Symptom:** If scanner runs twice, might add same game twice (unlikely, but not prevented)
- **Cause:** No uniqueness constraint on appid in JSON
- **Impact:** Minimal (UI filters dups by appid anyway)
- **Fix:** Add `seen_appids` set to scanner_loop (already does this)

### Stats Don't Update Live (Until Next Refresh)
- **Symptom:** Find new game, but "Games Found" stat doesn't change immediately
- **Cause:** `/api/stats` is called separately from SSE events
- **Fix:** Push stats with game_found event (minor optimization)

# Known Issues & Limitations

## Critical Issues (Fix if Encountered)

### JSON Cache Corruption (FIXED)
- **Was:** Direct file writes could be interrupted, leaving corrupt JSON
- **Fix:** Now uses atomic `write to .tmp → os.replace()` pattern
- **Mitigation:** If you see `json.JSONDecodeError` on startup, delete `data/games_cache.json`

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

### Bundle Data Incomplete
- **Symptom:** Some bundles show 0 games detected
- **Cause:** Steam bundle page HTML structure varies, sometimes game list isn't in `data-ds-appid`
- **Workaround:** Bundles still show aggregate ROI, just can't expand
- **Fix:** Would need to scrape each game in bundle individually (slow)

### Cards with No Sales This Month
- **Symptom:** Card shows $0.00 price
- **Cause:** No trades in 30 days (truly dead market)
- **Behavior:** ROI calculated as 0, game filtered out
- **This is correct:** Unsellable cards shouldn't count

---

## Known Limitations (Not Bugs)

### No Foil Card Support
- **Current:** Only normal cards, foils filtered out
- **Reason:** Foils are rare, low volume, not worth complexity
- **Could fix:** Remove foil filter, but most games have <5 foil trades

### No Regional Pricing
- **Current:** Always requests USD prices from Steam
- **Reason:** Simplification (Kazakhstan market != USD market)
- **Impact:** ROI% might be different in other regions
- **Could fix:** Add region parameter, recalculate all prices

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

### No Production Server Config
- **Current:** Runs on Flask dev server (fine for localhost)
- **Issue:** Flask dev server not suitable for internet exposure
- **Fix if deploying:** Use Gunicorn/Waitress + reverse proxy (nginx)

### No Environment Variables Yet
- **Current:** Hardcoded `port=5000`, no config file
- **Fix if needed:** Add `.env` support or `config.py`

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

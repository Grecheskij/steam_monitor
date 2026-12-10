# AI Work History & Changes Made

## Session 1: Initial Setup & Prototype (Dates unknown)

### Completed
- Created Flask app with basic REST API
- Implemented basic Steam scraper (price + card count)
- Built HTML table UI with dark theme
- Manual "Refresh" button triggering batch scrape

### Known Limitations at This Point
- Scraper was slow (blocking web requests)
- UI showed only latest batch results, not continuous scanning
- Prices were current listings only (vulnerable to manipulation)

---

## Session 2: Real-time Streaming & Background Scanner

### Completed
- ✅ Moved scraping to background thread (`scanner_loop()`)
- ✅ Implemented SSE (`/api/events`) for live updates
- ✅ New rows animate in as found (no page refresh)
- ✅ Scanner status bar shows current game + counters
- ✅ Can start/stop scanner via API

### Fixed Issues
- Removed /api/refresh bottleneck
- Browser no longer waits for 30min scan to complete

---

## Session 3: Price Manipulation Detection

### Completed
- ✅ Implemented `_get_card_history()` method
- ✅ Uses Steam Market `pricehistory` endpoint for 30-day data
- ✅ Calculates weighted median price (not current listing)
- ✅ Filters illiquid cards (< 5 sales / 30 days)
- ✅ Returns realistic `avg_card_price` for ROI calculation

### Example Fix
**Before:**
```
Game: "Summer Sale"
Card listing price: $5.00 (1 listing)
Calculated ROI: 3800% (fake!)
```

**After:**
```
Game: "Summer Sale"
30-day median: $0.05 (actual trades)
Volume per card: 2 sales (illiquid!)
Calculated ROI: 2% (realistic, game filtered out)
```

### Changed Files
- `scraper.py` — Added `_get_card_history()` and updated `_get_card_data()`

---

## Session 4: Windows Encoding & Cache Corruption Fixes

### Completed
- ✅ Fixed `encoding="utf-8"` in all file open() calls
- ✅ Implemented atomic writes (temp → rename)
- ✅ Graceful corruption recovery in `load_cache()`

### Fixed Issues
- Scanner crash on games with Chinese/Japanese names (e.g., "召唤之王")
- JSON corruption if app crashed mid-write
- Windows cp1252 encoding breaking on non-ASCII characters

### Changed Files
- `app.py` — Updated `load_cache()` and `save_cache()`

---

## Session 5: Project Documentation

### Completed
- Created `.ai/` directory structure for AI context
- Wrote comprehensive documentation
- Documented all decisions, known issues, architecture

### Deliverables
1. `CLAUDE.md` — AI guidelines
2. `.ai/project-summary.md` — High-level overview
3. `.ai/architecture.md` — System design
4. `.ai/current-task.md` — What we're doing now
5. `.ai/file-map.md` — File responsibilities
6. `.ai/decisions.md` — Why we chose each approach
7. `.ai/known-issues.md` — Bugs & limitations
8. `.ai/ai-changelog.md` — This file

---

## Session 6: Audit and Pricing Repair After the Steam Market Rebuild (2026-12-10)

Full report: `.ai/audit-2026-12-10.md`.

### Found (verified against live Steam and the cached data)
- The old code could no longer price any card: Steam's rebuilt Market answers its endpoints
  with 404/400. The cache was last saved on 2026-09-15; 774 games waited in the queue
- Top ROIs were listing estimates (VOI 156% → 65.5% after re-pricing from real sales)
- Flat `× 0.87` fee overstated income on cheap cards (26.7 ₸ card: 23.2 ₸ → really 16.7 ₸)
- Game prices were never refreshed: 1517 of 2197 (69%) had changed; average ROI 23.7% → 13.3%
- Concurrency races on the shared cache, cross-site POST could wipe data, debugger always on,
  "↻ ROI" silently cut the browser off live updates, corrupt cache was deleted

### Completed
- ✅ Market access via query actions: search, price history, order book (`_market_query`)
- ✅ Price fallback: 30-day median → best buy order; listings never priced
- ✅ Real fee schedule `market_net_proceeds()`; cached ROI recomputed on load
- ✅ Game price refresh every 3 h in batches of 50
- ✅ `pricing_model` versioning, background re-pricing (priority band ROI ≥ 40%, TTL 7 days),
  failed refresh keeps the previous estimate
- ✅ `_cache_lock` around all read-modify-write, snapshot reads, write guard, safe defaults
- ✅ SSE: `data_changed` for bulk changes, `resync` on overflow (existing events unchanged)
- ✅ UI: `≈` for old estimates, "Макс. запрос" column, status dropdown survives live updates,
  debounced search/sliders, out-of-order responses ignored, sort by name works
- ✅ Health signal: the status bar turns red after 6 h of pricing attempts without a success
- ✅ Pricing model 3 (approved by the user): card price = min(30-day median, cheapest
  listing); instant ROI by best buy orders, shown as «сразу X%» and sortable. VOI live:
  ROI 65.5% → 55.2%, instant 40.8%. Costs one extra `orderbook/Load` per sampled card
- ✅ "✕ Очистить" keeps «Купил / Хочу / Не хочу» in `user_statuses` (approved by the
  user); a game found again gets its status back. The «Лучший ROI» tile resets after a clear
- ✅ Hosting checked: the Market answers in the currency of the caller's IP country, so on
  Railway/Render (no Kazakh region) every game would stay without ROI. Phones reach the PC
  through Tailscale Serve instead (decision 16, the user's choice); README's Railway/Render
  steps are replaced with the reason
- ✅ Narrow screens (approved by the user): below 1120 px each row is a card, CSS only
  (decision 17). Long names now truncate at 210 px as the styles intended, which also
  stops the ROI column being cut at 1280 px
- ✅ 81 offline unit tests (`tests/`), checked against deliberately broken copies
- ✅ One-click start on Windows (approved by the user): `launcher.pyw` starts `app.py`
  with `pythonw` (no console), waits for `/api/stats`, opens the browser; `--stop` kills
  only the PID it saved in `data/app.pid` and only if it is a Python process. Output goes to
  `data/app.log`. One desktop shortcut: when its server already runs, it asks open/stop.
  `create_shortcuts.ps1` (UTF-8 with BOM for Windows PowerShell 5) makes it. Checked on a
  data copy: start, no console window, open/cancel/stop answers, log
- ✅ Docs: decisions 4, 11–17; known issues; architecture; this file

### Changed Files
- `scraper.py`, `app.py`, `templates/index.html`, `tests/*`, `.ai/*`, `README.md`

---

## Future Potential Work

### Performance Improvements
- [ ] Cache card history locally (avoid re-fetching same game)
- [ ] Parallel card history fetches (currently serial, ~5s per game)
- [ ] Batch Steam API calls (if API allows)

### Features
- [ ] Display card liquidity badge (green = good, yellow = risky)
- [ ] Show 30-day price graph per card
- [ ] Filter by "only liquid" cards
- [ ] Export to CSV

### Infrastructure
- [ ] Add Python logging (not just print)
- [ ] Docker image for easy deployment
- [ ] Database migration (SQLite) if >50k games
- [ ] GitHub Actions CI/CD

### Data Quality
- [ ] Better bundle game enumeration
- [ ] Support regional pricing (not just USD)
- [ ] Historical ROI tracking (time-series)
- [ ] Detect more manipulation patterns

---

## Testing Notes

When adding features, test:
1. **Bundle expand** — Click several bundles, check game list renders
2. **Real-time updates** — Start scanner, watch "Found X" counter increment in real-time
3. **Filter logic** — Try all sort/filter combos, no crashes
4. **Windows encoding** — Ensure games with non-ASCII names don't crash scanner
5. **Cache recovery** — Delete `data/games_cache.json` mid-scan, app should recover gracefully

---

## Questions for Next AI Session

When you take over:
- Ask about the current deployment plan
- Clarify if we want historical ROI tracking
- Check if user wants regional pricing support
- Understand SLA for scanner speed (30min/2000 games ok?)

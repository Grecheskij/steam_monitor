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

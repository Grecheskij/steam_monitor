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

**Compromise:** Still falls back to current price if history unavailable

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

---

## 9. Separate .ai/ Directory for AI Context

**Decision:** All project memory in `.ai/` for easy pickup by new AI sessions

**Why:**
- ✅ Next AI chat can be productive immediately
- ✅ Avoids reading old conversation logs
- ✅ Structured format (specific files per topic)
- ✅ Can be committed to git (not secrets)

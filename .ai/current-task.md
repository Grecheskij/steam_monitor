# Current Task

## What We're Doing Now

**Session 6 (2026-12-10): pricing pipeline repaired after the 2026 Steam Market rebuild.**
Full audit and rationale: `.ai/audit-2026-12-10.md`.

The goal stays the same as in session 3: ROI must reflect what the cards actually sell
for, not one manipulated listing. What changed:

- Steam rebuilt the Market; the old endpoints (`search/render`, anonymous `pricehistory`,
  `itemordershistogram`) are dead. `scraper.py` now reads the Market through frontend
  query actions (`_market_query`): `actions/Search`, `actions/QueryPriceHistory`,
  `orderbook/Load`.
- Card price = 30-day sales median of the cheapest sampled cards, capped by today's
  cheapest listing when the market fell (pricing model 3); for cards nobody bought in
  30 days, the best buy order. A listing alone is never a price.
- Instant ROI («сразу X%» under the ROI): every drop sold to the best buy orders at once.
- Seller income uses Steam's real fee schedule (`market_net_proceeds`), not `× 0.87`.
- Game prices are refreshed every 3 h in batches of 50 (`refresh_game_prices`).
- Finished estimates carry `pricing_model`; old-model and week-old estimates are re-priced
  in the background, old high-ROI ones first. The UI dims them with `≈` until then.
- Cache access is locked, cross-site writes are refused, debug is opt-in, bulk changes
  send one `data_changed` SSE event, a lagging client gets `resync`.
- The status bar turns red after 6 h of pricing attempts without a single success.
- "✕ Очистить" keeps «Купил / Хочу / Не хочу» (`user_statuses`); a game found again
  gets its status back.

### Files to Know

- **`scraper.py`** — `market_net_proceeds`, `_market_query`, `_search_normal_cards`,
  `_get_card_history`, `_get_card_order_counts`, `_get_card_data`, `get_prices_kzt_batch`
- **`app.py`** — pricing loop: `next_pricing_appid` (priority band → queue → stale),
  `price_one_game`, `refresh_game_prices`, `recompute_cached_rois`, write guard
- **`templates/index.html`** — `data_changed`/`resync` handling, "≈" for old estimates,
  «сразу X%» under the ROI, "Макс. запрос" column in card details, renders wait while a
  status select is focused
- **`tests/`** — offline unit tests (`python -m unittest discover -s tests`)

### Testing This

1. `python -m unittest discover -s tests` — 79 offline tests, no network
2. Run the app on a **copy** of `data/` (see `.ai/audit-2026-12-10.md`, section 12) and
   watch the log: `[prices] refreshed N games`, then games re-priced with `pricing_model: 3`
3. Open a game's card details: median, best buy order, lowest listing, 30-day sales;
   a card priced by its listing says `listing < median`

### Next Steps (decide before implementing)

- Bundle discovery through a working Steam source (currently finds 0 bundles)
- Telegram alert when a liquid game crosses an ROI threshold

### Don't Touch

- The SSE streaming system (new events are additive; existing ones unchanged)
- Bundle expand logic (working)
- Windows encoding fixes (UTF-8 is set)
- Rate limiting delays (intentional for Steam API)

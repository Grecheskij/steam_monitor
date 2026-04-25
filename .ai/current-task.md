# Current Task

## What We're Doing Now

Implementing **card sales history detection** to filter out price-manipulated listings.

### Problem We're Solving

Games like "Summer Sale" show ROI 3800% because one listing is at $5, but:
- Real 30-day sales are at $0.05
- Only 1–2 actual trades happened at high price
- If you sell, you get $0.05, not $5 — ROI is fake

### Solution Implemented

**`_get_card_history()` method:**
- Fetches Steam Market `pricehistory` endpoint for each card
- Gets weighted median price of all trades in last 30 days
- Counts total volume traded
- Filters cards with < 5 sales/30d (illiquid, manipulated)
- Returns realistic `avg_card_price` based on actual trades

### Files to Know

- **`scraper.py`** — Contains the `_get_card_history()` and updated `_get_card_data()` methods
- **`app.py`** — No changes needed for this feature (cache structure still compatible)
- **`index.html`** — May want to display `avg_volume` or `liquid` flag later (optional)

### Testing This

1. Scan a game you know is manipulated (check Steam Market manually)
2. Compare `avg_card_price` in our table vs Steam Market listing price
3. Should be much lower and realistic

### Next Steps (Optional)

- Display "liquidity" badge (green = liquid, yellow = low volume)
- Show 30-day volume graph per card
- Filter entire sets by liquidity (checkbox "Only liquid cards")

### Don't Touch

- The SSE streaming system (working perfectly)
- Bundle expand logic (working)
- Windows encoding fixes (UTF-8 is set)
- Rate limiting delays (intentional for Steam API)

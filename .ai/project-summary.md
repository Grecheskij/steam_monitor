# Steam Card ROI Monitor - Project Summary

## What is this?

A real-time web application that continuously scans Steam for games with trading cards, calculates which ones can be profitably "arbited" using card sales on the Steam Market, and displays results with live updates.

**Core Value:** Find games where card sales nearly or completely cover the game's cost.

## Example

Prices are in KZT (the user's Steam region is Kazakhstan).

- Buy a game for 250 ₸ with 5 trading cards → 3 card drops (half the set, rounded up)
- The cheapest cards sold for a 56 ₸ median over the last 30 days
- The seller gets 46 ₸ per card: Steam takes 5 ₸ and the publisher 5 ₸ (minimum fees)
- Income 3 × 46 = 138 ₸ → ROI 55.2% of the game's price

## Key Features

- **Real-time scanner** — background thread continuously checks Steam for new cheap games
- **Live updates** — uses Server-Sent Events (SSE) to push new games to browser instantly
- **Smart filtering** — uses 30-day sales history (not inflated listing prices) to detect realistic card prices
- **Bundle analysis** — expands to show which games in a bundle have cards
- **Persistent storage** — SQLite-compatible JSON cache with atomic writes

## Tech Stack

- **Backend:** Python Flask + threading
- **Scraper:** requests + BeautifulSoup for parsing Steam Market
- **Frontend:** Vanilla JS + HTML/CSS (dark theme, terminal aesthetic)
- **Storage:** JSON cache in `data/games_cache.json` (atomic writes to prevent corruption)
- **APIs Used:** Steam Store API, Steam Market API

## Current State

- ✅ Scans thousands of games per cycle
- ✅ Real-time updates via SSE
- ✅ Detects price manipulation (filters low-volume cards)
- ✅ Bundles working (can expand to see card breakdown)
- ✅ Windows UTF-8 encoding fixed
- 🖥️ Runs on a PC in Kazakhstan; phones reach it via Tailscale (hosting abroad can't price cards)

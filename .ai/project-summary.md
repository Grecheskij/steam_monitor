# Steam Card ROI Monitor - Project Summary

## What is this?

A real-time web application that continuously scans Steam for games with trading cards, calculates which ones can be profitably "arbited" using card sales on the Steam Market, and displays results with live updates.

**Core Value:** Find games where card sales nearly or completely cover the game's cost.

## Example

- Buy game for $0.49 with 5 trading cards
- Cards average $0.10 each on Steam Market
- Drop ~2.5 cards, sell for ~$0.87 after 13% Steam fee
- ~ROI 46% (you get back $0.23 of the $0.49)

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
- 🚀 Ready for deployment

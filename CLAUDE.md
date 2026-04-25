# Claude AI Guidelines for Steam Card ROI Monitor

## Working with this project

**Read this first:** Before starting any work, read `.ai/current-task.md` to understand what we're currently building.

## Key Rules

1. **Don't scan entire repo** — only request files you actually need. Start with `.ai/current-task.md`.
2. **Ask before architectural changes** — this project has specific design decisions (see `.ai/decisions.md`). Don't refactor without asking.
3. **Prefer minimal changes** — if a small fix solves the problem, do that instead of a rewrite.
4. **Check known issues first** — see `.ai/known-issues.md` before implementing. Some problems are already known and being worked on.
5. **Maintain encoding safety** — Windows systems need `encoding="utf-8"` in all file open() calls.
6. **No breaking changes to streaming** — the real-time SSE event system is core to the product. Changes must preserve live updates.

## File Request Pattern

Instead of asking "show me the project", ask specific questions:
- "What's in `scraper.py` for card data handling?"
- "Show me the bundle expand logic in `index.html`"
- "What's the current filtering logic in `app.py`?"

## Common Tasks

- **Fix a bug?** → Read `.ai/known-issues.md` first
- **Add a feature?** → Check `.ai/decisions.md` for existing design patterns
- **Optimize performance?** → Know that rate limiting and delays are intentional (Steam API protection)
- **Deploy somewhere new?** → `.ai/architecture.md` explains the tech stack

## Communication Style

- Be direct. "I see the problem: X causes Y because Z" is better than vague descriptions.
- Propose solutions: "We should change this because..." not just "this could be better"
- Show code diffs when possible, not full file rewrites.

from flask import Flask, render_template, jsonify, request, Response
from scraper import SteamScraper, MIN_MARKET_PRICE_KZT, PRICING_MODEL_VERSION, PRICE_BATCH_SIZE
import json, os, time, threading, queue, re
from datetime import datetime
from urllib.parse import urlparse

app = Flask(__name__)
scraper = SteamScraper()

DATA_FILE = "data/games_cache.json"
CARD_CACHE_FILE = "data/card_cache.json"
CACHE_CURRENCY = "KZT"
CARD_DETAILS_TTL_SECONDS = 15 * 60
PRICING_DELAY_SECONDS = 8
PRICING_RATE_LIMIT_COOLDOWN = 15 * 60
# Card prices drift slowly and cost several Market requests per game; game
# prices change with every sale and cost one Store request per 50 games. So
# card estimates are refreshed weekly while game prices are refreshed often.
CARD_PRICING_TTL_SECONDS = 7 * 24 * 3600
PRICE_REFRESH_INTERVAL_SECONDS = 3 * 3600
MAX_NO_CARDS_RETRIES = 3
# Estimates from an older pricing model with at least this ROI (the UI's yellow
# and green bands) are re-priced before new games: they drive buying decisions.
PRIORITY_REPRICE_MIN_ROI = 40.0
os.makedirs("data", exist_ok=True)

# ---- Shared scanner state ----
scanner = {
    "running":   False,
    "progress":  0,
    "checked":   0,
    "found":     0,
    "status":    "idle",
    "current":   "",
    "phase":     "",
}
scanner_lock = threading.Lock()

# ---- SSE: одна очередь на каждого клиента (фикс #1) ----
_sse_clients: list = []
_sse_clients_lock = threading.Lock()

# ---- In-memory cache (фикс #6: не читать файл при каждом запросе) ----
_cache_memory = None
_cache_lock = threading.RLock()
_card_cache_memory = None
_card_cache_lock = threading.Lock()
_card_details_memory = {}
_card_details_lock = threading.Lock()
_pricing_thread = None
_pricing_thread_lock = threading.Lock()
_pricing_wakeup = threading.Event()
_price_refresh_requested = threading.Event()
pricing_state = {
    "running": False,
    "status": "idle",
    "current": "",
    "queue": 0,
    "cooldown_until": 0,
    # Health signal: the UI warns when attempts keep failing for hours. When a Steam
    # Market change broke every request, only per-row "ошибка" marks showed it.
    "last_attempt_at": 0,
    "last_success_at": 0,
}
pricing_lock = threading.Lock()


PENDING_PRICING_STATUSES = {"pending", "pricing", "rate_limited", "error"}
DONE_PRICING_STATUSES = {"priced", "no_cards", "no_price"}
USER_GAME_STATUSES = {"", "owned", "want", "skip"}


def empty_cache():
    return {
        "currency": CACHE_CURRENCY,
        "games": [],
        "bundles": [],
        "pricing_queue": [],
        # appid -> «Купил / Хочу / Не хочу»; survives "✕ Очистить" (see normalize_cache).
        "user_statuses": {},
        "last_updated": None,
    }


def empty_card_cache():
    return {"currency": CACHE_CURRENCY, "items": {}}


def normalize_cache(data, reset_active_pricing: bool = False):
    data.setdefault("games", [])
    data.setdefault("bundles", [])
    queue_ids = [int(i) for i in data.get("pricing_queue", []) if str(i).isdigit()]
    queued = set(queue_ids)
    statuses = {
        str(key): value
        for key, value in (data.get("user_statuses") or {}).items()
        if str(key).isdigit() and value and value in USER_GAME_STATUSES
    }

    for item in data.get("games", []):
        appid = int(item.get("appid") or 0)
        avg_card_price = float(item.get("avg_card_price") or 0)
        status = item.get("pricing_status")

        if reset_active_pricing and status == "pricing":
            status = "pending"
        if not status:
            status = "priced" if avg_card_price > 0 else "pending"
        if avg_card_price > 0 and status in PENDING_PRICING_STATUSES:
            status = "priced"

        item["pricing_status"] = status
        item.setdefault("pricing_error", "")
        item.setdefault("pricing_attempts", 0)
        item.setdefault("pricing_updated_at", None)
        item.setdefault("pricing_next_attempt_at", None)
        if item.get("user_status") not in USER_GAME_STATUSES:
            item["user_status"] = ""
        else:
            item.setdefault("user_status", "")
        # A game's status is recorded in `user_statuses`, which "✕ Очистить" keeps;
        # a game found again starts without one and gets it back from there.
        if appid and item.get("type") == "game":
            if item["user_status"]:
                statuses[str(appid)] = item["user_status"]
            else:
                item["user_status"] = statuses.get(str(appid), "")

        if (
            appid
            and item.get("type") == "game"
            and item.get("price", 0) > 0
            and status in PENDING_PRICING_STATUSES
            and appid not in queued
        ):
            queue_ids.append(appid)
            queued.add(appid)

    data["pricing_queue"] = queue_ids
    data["user_statuses"] = statuses
    return data


def quarantine_corrupt_file(path: str):
    """Move an unreadable cache aside instead of deleting it: it holds user statuses."""
    backup = f"{path}.corrupt-{datetime.now():%Y%m%d-%H%M%S}"
    try:
        os.replace(path, backup)
        print(f"[cache] Corrupt file moved to {backup}, starting fresh.")
    except OSError as e:
        print(f"[cache] Corrupt file {path} could not be moved aside: {e}")


def update_item_roi(item: dict):
    """Re-derive drops, income, ROI and instant ROI from the item's own prices."""
    price = float(item.get("price") or 0)
    card_count = int(item.get("card_count") or 0)
    roi = scraper.calc_roi(price, card_count, float(item.get("avg_card_price") or 0))
    item.update({
        "drops": roi["drops"],
        "card_income": roi["card_income"],
        "roi": roi["roi"],
        "instant_roi": scraper.calc_instant_roi(price, card_count, item.get("instant_card_price")),
    })


def recompute_cached_rois(data):
    """Re-derive income and ROI from stored prices so formula fixes reach cached games."""
    for item in data.get("games", []):
        if item.get("pricing_status") not in DONE_PRICING_STATUSES:
            continue
        update_item_roi(item)
    data.get("games", []).sort(key=lambda x: x.get("roi", 0) or 0, reverse=True)
    return data


def load_cache():
    global _cache_memory
    with _cache_lock:
        if _cache_memory is not None:
            return _cache_memory
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, encoding="utf-8") as f:
                    data = json.load(f)
                if data.get("currency") != CACHE_CURRENCY:
                    print("[cache] Currency changed, resetting cache.")
                    _cache_memory = empty_cache()
                    return _cache_memory
                normalize_cache(data, reset_active_pricing=True)
                sanitize_cached_market_prices(data)
                recompute_cached_rois(data)
                _cache_memory = data
                return _cache_memory
            except (json.JSONDecodeError, ValueError):
                quarantine_corrupt_file(DATA_FILE)
        _cache_memory = empty_cache()
        return _cache_memory


def save_cache(data):
    global _cache_memory
    with _cache_lock:
        data["currency"] = CACHE_CURRENCY
        normalize_cache(data)
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        try:
            os.replace(tmp, DATA_FILE)
        except PermissionError:
            print("[cache] Atomic replace denied; falling back to direct write.")
            with open(DATA_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        _cache_memory = data


def load_card_cache():
    global _card_cache_memory
    with _card_cache_lock:
        if _card_cache_memory is not None:
            return _card_cache_memory
        if os.path.exists(CARD_CACHE_FILE):
            try:
                with open(CARD_CACHE_FILE, encoding="utf-8") as f:
                    data = json.load(f)
                    if data.get("currency") != CACHE_CURRENCY:
                        _card_cache_memory = empty_card_cache()
                        return _card_cache_memory
                    data.setdefault("items", {})
                    _card_cache_memory = data
                    return _card_cache_memory
            except (json.JSONDecodeError, ValueError):
                quarantine_corrupt_file(CARD_CACHE_FILE)
        _card_cache_memory = empty_card_cache()
        return _card_cache_memory


def save_card_cache(data):
    global _card_cache_memory
    with _card_cache_lock:
        data["currency"] = CACHE_CURRENCY
        data.setdefault("items", {})
        tmp = CARD_CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        try:
            os.replace(tmp, CARD_CACHE_FILE)
        except PermissionError:
            print("[card-cache] Atomic replace denied; falling back to direct write.")
            with open(CARD_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        _card_cache_memory = data


def normalize_text(value: str) -> str:
    return " ".join((value or "").casefold().split())


def sanitize_cached_market_prices(data):
    changed = False
    for item in data.get("games", []):
        try:
            avg_card_price = float(item.get("avg_card_price") or 0)
        except (TypeError, ValueError):
            avg_card_price = 0
        if 0 < avg_card_price < MIN_MARKET_PRICE_KZT:
            item["avg_card_price"] = 0
            item["card_income"] = 0
            item["roi"] = 0
            item["liquid"] = False
            item["pricing_status"] = "pending"
            changed = True
    if changed:
        print("[cache] Ignored impossible sub-minimum KZT card prices from old cache.")
    return data


def update_cached_game_from_card_summary(appid: int, summary: dict):
    with _cache_lock:
        cache = load_cache()
        updated = None
        for item in cache.get("games", []):
            if int(item.get("appid") or 0) != appid:
                continue

            apply_pricing_summary_to_item(item, summary)
            if item.get("pricing_status") in DONE_PRICING_STATUSES:
                remove_from_pricing_queue(cache, appid)
            elif item.get("pricing_status") in PENDING_PRICING_STATUSES:
                enqueue_pricing(appid, cache=cache, save=False)
            updated = dict(item)
            break

        if updated:
            cache["games"].sort(key=lambda x: x.get("roi", 0) or 0, reverse=True)
            cache["last_updated"] = datetime.now().isoformat()
            save_cache(cache)
        return updated


def extract_appid_from_query(query: str):
    query = (query or "").strip()
    if query.isdigit():
        return int(query)
    m = re.search(r"store\.steampowered\.com/app/(\d+)|/app/(\d+)", query)
    if not m:
        return None
    return int(m.group(1) or m.group(2))


def find_cached_game(query: str):
    cache = load_cache()
    query_appid = extract_appid_from_query(query)
    games = cache.get("games", [])

    if query_appid:
        for game in games:
            if game.get("appid") == query_appid:
                return game

    normalized_query = normalize_text(query)
    for game in games:
        if normalize_text(game.get("name", "")) == normalized_query:
            return game
    return None


def find_cache_game_by_appid(cache, appid: int):
    for item in cache.get("games", []):
        if int(item.get("appid") or 0) == int(appid):
            return item
    return None


def pricing_status_for_summary(summary: dict) -> str:
    status = summary.get("pricing_status")
    if status:
        return status
    if summary.get("card_count", 0) <= 0:
        return "no_cards"
    if summary.get("avg_card_price", 0) > 0:
        return "priced"
    return "no_price"


def enqueue_pricing(appid: int, cache=None, save: bool = True):
    with _cache_lock:
        cache = cache or load_cache()
        appid = int(appid or 0)
        if not appid:
            return False

        queue_ids = [int(i) for i in cache.get("pricing_queue", []) if str(i).isdigit()]
        if appid not in queue_ids:
            queue_ids.append(appid)
            cache["pricing_queue"] = queue_ids

        item = find_cache_game_by_appid(cache, appid)
        if item:
            if item.get("pricing_status") not in DONE_PRICING_STATUSES | PENDING_PRICING_STATUSES:
                item["pricing_status"] = "pending"
            item.setdefault("pricing_attempts", 0)
            item.setdefault("pricing_error", "")
        if save:
            save_cache(cache)
            _pricing_wakeup.set()
        return True


def reset_item_pricing(item: dict):
    item.update({
        "card_count": 0,
        "avg_card_price": 0,
        "avg_volume": 0,
        "liquid": False,
        "drops": 0,
        "card_income": 0,
        "roi": 0,
        "instant_card_price": 0,
        "instant_roi": None,
        "pricing_status": "pending",
        "pricing_error": "",
        "pricing_next_attempt_at": None,
    })


def invalidate_card_cache_for_appids(appids):
    appids = {str(int(appid)) for appid in appids if int(appid or 0)}
    if not appids:
        return

    card_cache = load_card_cache()
    items = card_cache.get("items", {})
    changed = False
    for appid in appids:
        if appid in items:
            del items[appid]
            changed = True

    if changed:
        save_card_cache(card_cache)

    with _card_details_lock:
        for appid in appids:
            _card_details_memory.pop(int(appid), None)


def remove_from_pricing_queue(cache, appid: int):
    appid = int(appid or 0)
    cache["pricing_queue"] = [
        int(i) for i in cache.get("pricing_queue", [])
        if int(i) != appid
    ]


def pending_game_item(appid: int, name: str, price: float, discount: int, nsfw: dict | None = None) -> dict:
    nsfw = nsfw or {"nsfw": False, "nsfw_reason": ""}
    return {
        "appid": appid,
        "name": name,
        "type": "game",
        "price": price,
        "discount": discount,
        "card_count": 0,
        "avg_card_price": 0,
        "avg_volume": 0,
        "liquid": False,
        "drops": 0,
        "card_income": 0,
        "roi": 0,
        "pricing_status": "pending",
        "pricing_error": "",
        "pricing_attempts": 0,
        "pricing_updated_at": None,
        "pricing_next_attempt_at": None,
        "user_status": "",
        "nsfw": nsfw["nsfw"],
        "nsfw_reason": nsfw["nsfw_reason"],
        "url": f"https://store.steampowered.com/app/{appid}/",
        "image": f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/header.jpg",
    }


def apply_pricing_summary_to_item(
    item: dict,
    summary: dict,
    status: str | None = None,
    model: int = PRICING_MODEL_VERSION,
):
    """Copy a card summary onto a game; `model` records which pricing method produced it."""
    status = status or pricing_status_for_summary(summary)
    if status in DONE_PRICING_STATUSES:
        item["pricing_model"] = model
    price = float(item.get("price") or 0)
    card_count = int(summary.get("card_count") or item.get("card_count") or 0)
    roi = scraper.calc_roi(price, card_count, float(summary.get("avg_card_price") or 0))
    instant_price = float(summary.get("instant_card_price") or 0)

    item.update({
        "card_count":     summary.get("card_count", item.get("card_count", 0)),
        "avg_card_price": summary.get("avg_card_price", 0),
        "avg_volume":     summary.get("avg_volume", 0),
        "liquid":         summary.get("liquid", False),
        "drops":          roi["drops"],
        "card_income":    roi["card_income"],
        "roi":            roi["roi"],
        "instant_card_price": instant_price,
        "instant_roi":    scraper.calc_instant_roi(price, card_count, instant_price),
        "pricing_status": status,
        "pricing_error":  summary.get("pricing_error", ""),
        "pricing_updated_at": datetime.now().isoformat(),
        "pricing_next_attempt_at": None,
    })


def cache_card_summary(appid: int, summary: dict, details: dict | None = None):
    card_cache = load_card_cache()
    entry = card_cache.get("items", {}).get(str(appid), {})
    entry.update({
        "summary": summary,
        "status": pricing_status_for_summary(summary),
        "fetched_at": datetime.now().isoformat(),
        "model": PRICING_MODEL_VERSION,
    })
    if details is not None:
        entry["details"] = details
        # Details carry their own stamp: a background re-price refreshes only
        # the summary and must not make older details look current.
        entry["details_model"] = PRICING_MODEL_VERSION
    card_cache["items"][str(appid)] = entry
    save_card_cache(card_cache)


def push_event(event_type: str, data: dict):
    """Broadcast SSE event to ALL connected clients (фикс #1)."""
    payload = {"type": event_type, **data}
    with _sse_clients_lock:
        for q in _sse_clients:
            try:
                q.put_nowait(payload)
            except queue.Full:
                # The client fell behind. Dropping it silently left the browser
                # connected (pings kept coming) but deaf to updates; instead drop
                # its backlog and ask it to reload the list.
                try:
                    while True:
                        q.get_nowait()
                except queue.Empty:
                    pass
                q.put_nowait({"type": "resync"})


def card_cache_entry_model(entry: dict) -> int:
    """Pricing model of a card_cache entry; entries written before versioning are model 1."""
    return int((entry or {}).get("model") or 1)


def _iso_timestamp(value) -> float | None:
    try:
        return datetime.fromisoformat(value).timestamp() if value else None
    except (TypeError, ValueError):
        return None


def next_stale_pricing_appid(cache, now: float, min_roi: float | None = None, outdated_only: bool = False):
    """
    Pick a finished game whose card estimate should be redone: priced by an older
    pricing model, or older than CARD_PRICING_TTL_SECONDS. Old models go first,
    then the highest ROI, because those estimates drive buying decisions.
    `outdated_only` and `min_roi` narrow the pick to old-model estimates worth
    redoing before anything else.
    """
    best_key, best_appid = None, None
    for item in cache.get("games", []):
        appid = int(item.get("appid") or 0)
        if not appid or item.get("type") != "game" or float(item.get("price") or 0) <= 0:
            continue
        if item.get("pricing_status") not in DONE_PRICING_STATUSES:
            continue
        retry_at = _iso_timestamp(item.get("pricing_next_attempt_at"))
        if retry_at is not None and retry_at > now:
            continue
        current_model = int(item.get("pricing_model") or 1) >= PRICING_MODEL_VERSION
        if outdated_only and current_model:
            continue
        if min_roi is not None and float(item.get("roi") or 0) < min_roi:
            continue
        updated_at = _iso_timestamp(item.get("pricing_updated_at"))
        fresh = updated_at is not None and now - updated_at < CARD_PRICING_TTL_SECONDS
        if current_model and fresh:
            continue
        key = (current_model, -float(item.get("roi") or 0))
        if best_key is None or key < best_key:
            best_key, best_appid = key, appid
    return best_appid


def next_pricing_appid():
    with _cache_lock:
        cache = load_cache()
        now = time.time()
        cleaned = False

        urgent = next_stale_pricing_appid(cache, now, min_roi=PRIORITY_REPRICE_MIN_ROI, outdated_only=True)
        if urgent:
            return urgent

        for raw_appid in list(cache.get("pricing_queue", [])):
            appid = int(raw_appid)
            item = find_cache_game_by_appid(cache, appid)
            if not item:
                remove_from_pricing_queue(cache, appid)
                cleaned = True
                continue
            if item.get("pricing_status") in DONE_PRICING_STATUSES:
                remove_from_pricing_queue(cache, appid)
                cleaned = True
                continue

            next_attempt = item.get("pricing_next_attempt_at")
            if next_attempt:
                try:
                    if datetime.fromisoformat(next_attempt).timestamp() > now:
                        continue
                except ValueError:
                    item["pricing_next_attempt_at"] = None
                    cleaned = True

            if cleaned:
                save_cache(cache)
            return appid

        if cleaned:
            save_cache(cache)
        # Queue is empty (or cooling down): spend idle time refreshing old estimates.
        return next_stale_pricing_appid(cache, now)


def mark_game_pricing_status(appid: int, status: str, error: str = "", next_attempt_at: str | None = None):
    with _cache_lock:
        cache = load_cache()
        item = find_cache_game_by_appid(cache, appid)
        if not item:
            return None
        item["pricing_status"] = status
        item["pricing_error"] = error
        item["pricing_updated_at"] = datetime.now().isoformat()
        item["pricing_next_attempt_at"] = next_attempt_at
        if status in DONE_PRICING_STATUSES:
            remove_from_pricing_queue(cache, appid)
        elif status in PENDING_PRICING_STATUSES:
            enqueue_pricing(appid, cache=cache, save=False)
        save_cache(cache)
        return dict(item)


def price_one_game(appid: int, pricing_scraper: SteamScraper):
    with _cache_lock:
        cache = load_cache()
        item = find_cache_game_by_appid(cache, appid)
        if not item:
            return None, "missing"

        had_cards = int(item.get("card_count") or 0) > 0
        previous_status = item.get("pricing_status")
        item["pricing_status"] = "pricing"
        item["pricing_attempts"] = int(item.get("pricing_attempts") or 0) + 1
        item["pricing_error"] = ""
        attempts = item["pricing_attempts"]
        save_cache(cache)
        started = dict(item)
    with pricing_lock:
        pricing_state["last_attempt_at"] = time.time()
    push_event("game_updated", {"item": started})

    # Network calls run without the cache lock so the UI and scanner stay responsive.
    summary = pricing_scraper._get_card_data(appid)
    status = pricing_status_for_summary(summary)

    if status == "no_cards" and had_cards and attempts < MAX_NO_CARDS_RETRIES:
        # A game that had cards rarely loses them; an empty search is more likely
        # a Market hiccup, so retry before wiping its estimate.
        status = "error"
        summary = {**summary, "pricing_status": "error", "pricing_error": "Market search returned no cards"}

    if status in {"rate_limited", "error"}:
        retry_delay = PRICING_RATE_LIMIT_COOLDOWN if status == "rate_limited" else 5 * 60
        next_attempt = datetime.fromtimestamp(time.time() + retry_delay).isoformat()
        error = summary.get("pricing_error", "Steam Market rate limit" if status == "rate_limited" else "Pricing error")
        if previous_status in DONE_PRICING_STATUSES:
            # A background refresh failed: keep showing the previous estimate.
            with _cache_lock:
                cache = load_cache()
                item = find_cache_game_by_appid(cache, appid)
                if not item:
                    return None, "missing"
                item["pricing_status"] = previous_status
                item["pricing_error"] = error
                item["pricing_next_attempt_at"] = next_attempt
                save_cache(cache)
                return dict(item), status
        updated = mark_game_pricing_status(appid, status, error, next_attempt)
        return updated, status

    with _cache_lock:
        cache = load_cache()
        item = find_cache_game_by_appid(cache, appid)
        if not item:
            return None, "missing"

        apply_pricing_summary_to_item(item, summary, status=status)
        item["pricing_attempts"] = 0
        if status in DONE_PRICING_STATUSES:
            remove_from_pricing_queue(cache, appid)
        else:
            enqueue_pricing(appid, cache=cache, save=False)
        cache["games"].sort(key=lambda x: x.get("roi", 0) or 0, reverse=True)
        cache["last_updated"] = datetime.now().isoformat()
        save_cache(cache)
        updated = dict(item)
    cache_card_summary(appid, summary)
    if status in DONE_PRICING_STATUSES:
        with pricing_lock:
            pricing_state["last_success_at"] = time.time()
    return updated, status


def refresh_game_prices(price_scraper: SteamScraper) -> int:
    """
    Re-read current KZT prices for every found game (one Store request per 50)
    and recompute ROI from the stored card estimate. Without this a discount
    that ended months ago keeps a game at the top of the list.
    """
    with _cache_lock:
        appids = [
            int(g.get("appid") or 0) for g in load_cache().get("games", [])
            if g.get("type") == "game" and int(g.get("appid") or 0)
        ]
    if not appids:
        return 0

    with pricing_lock:
        pricing_state.update({"status": "prices", "current": f"{len(appids)}"})
    push_pricing_status()

    changed = 0
    for start in range(0, len(appids), PRICE_BATCH_SIZE):
        chunk = appids[start:start + PRICE_BATCH_SIZE]
        try:
            prices = price_scraper.get_prices_kzt_batch(chunk)
        except Exception as e:
            print(f"[prices] refresh stopped at {start}/{len(appids)}: {e}")
            break
        if not prices:
            continue
        now_iso = datetime.now().isoformat()
        with _cache_lock:
            cache = load_cache()
            by_appid = {int(g.get("appid") or 0): g for g in cache.get("games", [])}
            for appid, (price, discount) in prices.items():
                item = by_appid.get(appid)
                if not item:
                    continue
                item["price_checked_at"] = now_iso
                if abs(float(item.get("price") or 0) - price) < 0.01 and int(item.get("discount") or 0) == discount:
                    continue
                item["price"] = price
                item["discount"] = discount
                item["price_updated_at"] = now_iso
                update_item_roi(item)
                changed += 1
            cache["games"].sort(key=lambda x: x.get("roi", 0) or 0, reverse=True)
            cache["last_updated"] = now_iso
            save_cache(cache)

    print(f"[prices] refreshed {len(appids)} games, {changed} changed")
    if changed:
        push_event("data_changed", {"reason": "prices", "changed": changed, "checked": len(appids)})
    return changed


def latest_price_check() -> float:
    """When game prices were last refreshed, so a restart does not refresh them again."""
    with _cache_lock:
        stamps = [_iso_timestamp(g.get("price_checked_at")) for g in load_cache().get("games", [])]
    return max((s for s in stamps if s), default=0.0)


def pricing_loop():
    pricing_scraper = SteamScraper()
    with pricing_lock:
        pricing_state["running"] = True
        # Count silence from start-up, not from the last success before a long downtime.
        pricing_state["last_success_at"] = time.time()
    last_price_refresh = latest_price_check()

    while True:
        try:
            # Store prices are refreshed even while the Market is cooling down:
            # they use a different Steam service and a separate rate limit.
            if _price_refresh_requested.is_set() or time.time() - last_price_refresh >= PRICE_REFRESH_INTERVAL_SECONDS:
                _price_refresh_requested.clear()
                last_price_refresh = time.time()
                refresh_game_prices(pricing_scraper)
                with pricing_lock:
                    pricing_state.update({"status": "idle", "current": ""})
                push_pricing_status()

            with pricing_lock:
                cooldown_until = pricing_state.get("cooldown_until", 0)
            if cooldown_until and time.time() < cooldown_until:
                _pricing_wakeup.wait(timeout=min(30, cooldown_until - time.time()))
                _pricing_wakeup.clear()
                continue

            appid = next_pricing_appid()
            if not appid:
                with pricing_lock:
                    pricing_state.update({"status": "idle", "current": "", "queue": len(load_cache().get("pricing_queue", []))})
                _pricing_wakeup.wait(timeout=10)
                _pricing_wakeup.clear()
                continue

            cache = load_cache()
            current_item = find_cache_game_by_appid(cache, appid) or {}
            with pricing_lock:
                pricing_state.update({
                    "status": "pricing",
                    "current": current_item.get("name", str(appid)),
                    "queue": len(cache.get("pricing_queue", [])),
                })
            push_pricing_status()

            updated, status = price_one_game(appid, pricing_scraper)
            if updated:
                push_event("game_updated", {"item": updated})
            if status == "rate_limited":
                cooldown_until = time.time() + PRICING_RATE_LIMIT_COOLDOWN
                with pricing_lock:
                    pricing_state.update({"status": "rate_limited", "cooldown_until": cooldown_until})
                push_event("pricing_status", {
                    "status": "rate_limited",
                    "cooldown_until": cooldown_until,
                    "queue": len(load_cache().get("pricing_queue", [])),
                })
                _pricing_wakeup.wait(timeout=PRICING_RATE_LIMIT_COOLDOWN)
                _pricing_wakeup.clear()
            else:
                with pricing_lock:
                    pricing_state.update({
                        "status": "waiting",
                        "current": "",
                        "queue": len(load_cache().get("pricing_queue", [])),
                    })
                push_pricing_status()
                time.sleep(PRICING_DELAY_SECONDS)
        except Exception as e:
            print(f"[pricing] error: {e}")
            with pricing_lock:
                pricing_state["status"] = "error"
            time.sleep(10)


def ensure_pricing_thread():
    global _pricing_thread
    with _pricing_thread_lock:
        if _pricing_thread and _pricing_thread.is_alive():
            return
        _pricing_thread = threading.Thread(target=pricing_loop, daemon=True)
        _pricing_thread.start()


def pricing_status_snapshot():
    with pricing_lock:
        payload = dict(pricing_state)
    payload["queue"] = len(load_cache().get("pricing_queue", []))
    return payload


def push_pricing_status():
    push_event("pricing_status", pricing_status_snapshot())


# ---- Background scanner thread ----

def scanner_loop():
    with scanner_lock:
        scanner["running"]  = True
        scanner["status"]   = "scanning"
        scanner["phase"]    = "games"
        scanner["checked"]  = 0
        scanner["found"]    = 0

    with _cache_lock:
        cache = load_cache()
        seen_appids = {g["appid"] for g in cache.get("games", [])}

    page_start = 0
    PAGE_SIZE  = 100
    MAX_PRICE  = 5000.0
    ROUNDS     = 20

    try:
        # ---- Phase 1: scan games ----
        for round_idx in range(ROUNDS):
            if not scanner["running"]:
                break

            with scanner_lock:
                scanner["progress"] = round_idx + 1

            push_event("status", {
                "phase":   "games",
                "page":    round_idx + 1,
                "total":   ROUNDS,
                "checked": scanner["checked"],
                "found":   scanner["found"],
            })

            batch = scraper.get_all_game_appids(page_start, PAGE_SIZE)
            if not batch:
                break

            for appid, name in batch:
                if not scanner["running"]:
                    break

                with scanner_lock:
                    scanner["checked"] += 1
                    scanner["current"]  = name

                push_event("checking", {"name": name, "checked": scanner["checked"]})

                if appid in seen_appids:
                    continue

                price, discount = scraper._get_price_kzt(appid)
                if price <= 0 or price > MAX_PRICE:
                    continue
                nsfw = scraper._get_nsfw_status(appid, name)
                item = pending_game_item(appid, name, price, discount, nsfw)

                card_entry = load_card_cache().get("items", {}).get(str(appid), {})
                cached_summary = card_entry.get("summary")
                if (
                    cached_summary
                    and card_cache_entry_model(card_entry) >= PRICING_MODEL_VERSION
                    and pricing_status_for_summary(cached_summary) in DONE_PRICING_STATUSES
                ):
                    apply_pricing_summary_to_item(item, cached_summary)

                with _cache_lock:
                    cache = load_cache()
                    seen_appids.add(appid)
                    cache["games"].append(item)
                    if item.get("pricing_status") in PENDING_PRICING_STATUSES:
                        enqueue_pricing(appid, cache=cache, save=False)
                    cache["games"].sort(key=lambda x: x.get("roi", 0) or 0, reverse=True)
                    cache["last_updated"] = datetime.now().isoformat()
                    save_cache(cache)
                    found_item = dict(item)
                _pricing_wakeup.set()

                with scanner_lock:
                    scanner["found"] += 1

                push_event("game_found", {
                    "item":  found_item,
                    "found": scanner["found"],
                })
                print(f"  [+] {name} ROI={item['roi']}% {item['price']} KZT")

            page_start += PAGE_SIZE

        # ---- Phase 2: scan bundles ----
        if scanner["running"]:
            with scanner_lock:
                scanner["phase"] = "bundles"

            push_event("status", {"phase": "bundles", "page": 0, "total": 3})

            seen_bundle_ids = {b["appid"] for b in cache.get("bundles", [])}

            for page in range(3):
                if not scanner["running"]:
                    break
                bundle_ids = scraper.get_bundle_ids_from_page(page)
                for bid in bundle_ids:
                    if not scanner["running"]:
                        break
                    if bid in seen_bundle_ids:
                        continue

                    push_event("checking", {"name": f"Bundle {bid}", "checked": scanner["checked"]})

                    b = scraper.process_bundle(bid)
                    if b:
                        seen_bundle_ids.add(bid)
                        with _cache_lock:
                            cache = load_cache()
                            cache["bundles"].append(b)
                            cache["last_updated"] = datetime.now().isoformat()
                            save_cache(cache)
                        push_event("bundle_found", {"item": dict(b)})
                        print(f"  [+] Bundle {b['name']} ROI={b['roi']}%")

        with scanner_lock:
            scanner["status"]  = "done"
            scanner["running"] = False
            scanner["current"] = ""

        push_event("done", {"found": scanner["found"]})

    except Exception as e:
        print(f"[scanner] error: {e}")
        with scanner_lock:
            scanner["status"]  = "error"
            scanner["running"] = False
        push_event("error", {"msg": str(e)})


# ---- Routes ----

@app.before_request
def reject_cross_site_writes():
    """
    Block state-changing requests sent by other websites. Without this any page
    open in the browser could POST to localhost:5000 and wipe the cache,
    including the user's "owned" marks. Same-origin fetches from the UI pass.
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    fetch_site = request.headers.get("Sec-Fetch-Site")
    if fetch_site and fetch_site not in ("same-origin", "none"):
        return jsonify({"ok": False, "message": "Cross-site request blocked"}), 403
    origin = request.headers.get("Origin")
    if origin and urlparse(origin).netloc != request.host:
        return jsonify({"ok": False, "message": "Cross-origin request blocked"}), 403
    return None


def _float_arg(name: str, default: float) -> float:
    try:
        return float(request.args.get(name, default))
    except (TypeError, ValueError):
        return default


def snapshot_items(cache, keys=("games", "bundles")) -> list:
    """Copies of cached items taken under the lock, safe to filter and serialize."""
    with _cache_lock:
        return [dict(item) for key in keys for item in cache.get(key, [])]


@app.route("/")
def index():
    ensure_pricing_thread()
    return render_template("index.html")

@app.route("/api/games")
def get_games():
    ensure_pricing_thread()
    cache = load_cache()
    sort_by     = request.args.get("sort", "roi")
    filter_type = request.args.get("type", "all")
    min_roi     = _float_arg("min_roi", 0)
    max_price   = _float_arg("max_price", 9999)

    keys = []
    if filter_type in ("all", "games"):
        keys.append("games")
    if filter_type in ("all", "bundles"):
        keys.append("bundles")
    items = snapshot_items(cache, keys)

    items = [g for g in items if (g.get("roi", 0) or 0) >= min_roi]
    if max_price < 9999:
        items = [g for g in items if g.get("price", 9999) <= max_price]

    if sort_by == "name":
        items.sort(key=lambda x: str(x.get("name") or "").casefold())
    else:
        reverse = sort_by != "price"
        items.sort(key=lambda x: x.get(sort_by, 0) if isinstance(x.get(sort_by), (int, float)) else 0, reverse=reverse)

    return jsonify({
        "items": items,
        "last_updated": cache.get("last_updated"),
        "total": len(items),
        "currency": CACHE_CURRENCY,
        "pricing_model": PRICING_MODEL_VERSION,
    })

@app.route("/api/stats")
def get_stats():
    ensure_pricing_thread()
    cache = load_cache()
    all_items = snapshot_items(cache)
    if not all_items:
        return jsonify({"total": 0, "profitable": 0, "avg_roi": 0, "pending": 0, "currency": CACHE_CURRENCY})
    completed = [
        g for g in all_items
        if g.get("type") != "game" or g.get("pricing_status") in DONE_PRICING_STATUSES
    ]
    profitable = [g for g in completed if g.get("roi", 0) >= 90]
    avg_roi = sum(g.get("roi", 0) for g in completed) / len(completed) if completed else 0
    pending = len([g for g in all_items if g.get("pricing_status") in PENDING_PRICING_STATUSES])
    return jsonify({
        "total":        len(all_items),
        "profitable":   len(profitable),
        "avg_roi":      round(avg_roi, 1),
        "pending":      pending,
        "priced":       len(completed),
        "last_updated": cache.get("last_updated"),
        "currency":     CACHE_CURRENCY,
    })


@app.route("/api/lookup", methods=["POST"])
def lookup_game():
    payload = request.get_json(silent=True) or {}
    query = str(payload.get("query", "")).strip()
    if not query:
        return jsonify({
            "ok": False,
            "code": "empty_query",
            "message": "Введите название игры, appid или ссылку Steam.",
        }), 400

    cached = find_cached_game(query)
    if cached:
        return jsonify({
            "ok": True,
            "cached": True,
            "item": cached,
            "message": "Игра уже есть в найденном списке, показан сохранённый ROI.",
        })

    lookup_scraper = SteamScraper()
    result = lookup_scraper.lookup_game_roi(query)
    status = 200 if result.get("ok") else 404
    return jsonify(result), status


@app.route("/api/games/<int:appid>/cards")
def get_game_card_details(appid: int):
    refresh = request.args.get("refresh") == "1"
    now = time.time()

    with _card_details_lock:
        cached = _card_details_memory.get(appid)
        if cached and not refresh and now - cached.get("cached_at", 0) < CARD_DETAILS_TTL_SECONDS:
            payload = dict(cached["data"])
            payload["cached"] = True
            return jsonify(payload)

    if not refresh:
        card_entry = load_card_cache().get("items", {}).get(str(appid), {})
        details = card_entry.get("details")
        summary = card_entry.get("summary")
        details_model = int(card_entry.get("details_model") or 1)
        if details and summary and details_model >= PRICING_MODEL_VERSION:
            updated_item = update_cached_game_from_card_summary(appid, summary)
            payload = {
                "ok": True,
                "cached": True,
                "currency": CACHE_CURRENCY,
                "fetched_at": card_entry.get("fetched_at"),
                "summary": summary,
                "item": updated_item,
                **details,
            }
            with _card_details_lock:
                _card_details_memory[appid] = {"cached_at": now, "data": payload}
            return jsonify(payload)

    try:
        detail_scraper = SteamScraper()
        details = detail_scraper.get_card_details(appid)
        summary = detail_scraper.summarize_card_details(details)
        cache_card_summary(appid, summary, details)
        updated_item = update_cached_game_from_card_summary(appid, summary)
    except Exception as e:
        print(f"[card-details] appid={appid} error: {e}")
        return jsonify({
            "ok": False,
            "message": "Не удалось загрузить карточки Steam для этой игры.",
            "currency": CACHE_CURRENCY,
        }), 502

    payload = {
        "ok": True,
        "cached": False,
        "currency": CACHE_CURRENCY,
        "fetched_at": datetime.now().isoformat(),
        "summary": summary,
        "item": updated_item,
        **details,
    }
    with _card_details_lock:
        _card_details_memory[appid] = {"cached_at": now, "data": payload}
    return jsonify(payload)


@app.route("/api/games/<int:appid>/status", methods=["POST"])
def set_game_user_status(appid: int):
    payload = request.get_json(silent=True) or {}
    user_status = str(payload.get("user_status", "") or "").strip()
    if user_status == "none":
        user_status = ""
    if user_status not in USER_GAME_STATUSES:
        return jsonify({"ok": False, "message": "Invalid user_status"}), 400

    with _cache_lock:
        cache = load_cache()
        item = find_cache_game_by_appid(cache, appid)
        if not item:
            return jsonify({"ok": False, "message": "Game not found"}), 404

        item["user_status"] = user_status
        statuses = cache.setdefault("user_statuses", {})
        if user_status:
            statuses[str(appid)] = user_status
        else:
            statuses.pop(str(appid), None)
        cache["last_updated"] = datetime.now().isoformat()
        save_cache(cache)
        updated = dict(item)
    push_event("game_updated", {"item": updated})
    return jsonify({"ok": True, "item": updated})


@app.route("/api/scanner/start", methods=["POST"])
def start_scanner():
    ensure_pricing_thread()
    with scanner_lock:
        if scanner["running"]:
            return jsonify({"ok": False, "msg": "already running"})
    t = threading.Thread(target=scanner_loop, daemon=True)
    t.start()
    return jsonify({"ok": True})

@app.route("/api/scanner/stop", methods=["POST"])
def stop_scanner():
    with scanner_lock:
        scanner["running"] = False
    return jsonify({"ok": True})

@app.route("/api/scanner/status")
def scanner_status():
    ensure_pricing_thread()
    with scanner_lock:
        payload = dict(scanner)
    payload["pricing"] = pricing_status_snapshot()
    return jsonify(payload)


@app.route("/api/pricing/status")
def pricing_status():
    ensure_pricing_thread()
    return jsonify(pricing_status_snapshot())


@app.route("/api/pricing/refresh", methods=["POST"])
def refresh_pricing():
    """Requeue already found games for fresh ROI calculation without wiping results."""
    ensure_pricing_thread()
    with _cache_lock:
        cache = load_cache()
        queue_ids = [int(i) for i in cache.get("pricing_queue", []) if str(i).isdigit()]
        queued = set(queue_ids)
        refreshed_appids = []

        for item in cache.get("games", []):
            if item.get("type") != "game":
                continue
            appid = int(item.get("appid") or 0)
            if not appid or float(item.get("price") or 0) <= 0:
                continue

            reset_item_pricing(item)
            item["pricing_attempts"] = 0
            item["pricing_updated_at"] = None
            if appid not in queued:
                queue_ids.append(appid)
                queued.add(appid)
            refreshed_appids.append(appid)

        cache["pricing_queue"] = queue_ids
        cache["last_updated"] = datetime.now().isoformat()
        save_cache(cache)
        refreshed_set = set(refreshed_appids)
        refreshed_items = [dict(item) for item in cache.get("games", []) if int(item.get("appid") or 0) in refreshed_set]
    invalidate_card_cache_for_appids(refreshed_appids)
    # Game prices go first: they change with every sale and are cheap to fetch.
    _price_refresh_requested.set()
    _pricing_wakeup.set()

    # One reload event instead of thousands of game_updated events: a burst
    # larger than a client's queue used to cut that client off live updates.
    push_event("data_changed", {"reason": "pricing_reset", "queued": len(refreshed_items)})
    push_pricing_status()

    return jsonify({"ok": True, "queued": len(refreshed_appids)})


@app.route("/api/scanner/clear", methods=["POST"])
def clear_data():
    """Wipe found games so the scanner starts fresh; the user's statuses are kept."""
    with scanner_lock:
        if scanner["running"]:
            return jsonify({"ok": False, "msg": "stop scanner first"})
    with _cache_lock:
        empty = empty_cache()
        # Statuses are the user's decisions, not scan results: a game found again
        # gets its «Купил / Хочу / Не хочу» back.
        empty["user_statuses"] = dict(load_cache().get("user_statuses") or {})
        save_cache(empty)  # сбрасывает и _cache_memory тоже
    save_card_cache(empty_card_cache())
    _pricing_wakeup.set()
    push_pricing_status()
    return jsonify({"ok": True, "kept_statuses": len(empty["user_statuses"])})

@app.route("/api/events")
def sse_events():
    """Server-Sent Events — отдельная очередь на каждого клиента (фикс #1)."""
    ensure_pricing_thread()
    my_queue: queue.Queue = queue.Queue(maxsize=200)
    with _sse_clients_lock:
        _sse_clients.append(my_queue)

    def generate():
        try:
            yield "data: {\"type\":\"connected\"}\n\n"
            while True:
                try:
                    event = my_queue.get(timeout=20)
                    yield f"data: {json.dumps(event)}\n\n"
                except queue.Empty:
                    yield "data: {\"type\":\"ping\"}\n\n"
        finally:
            # Клиент закрыл вкладку / отключился — чисто удаляем очередь
            with _sse_clients_lock:
                try:
                    _sse_clients.remove(my_queue)
                except ValueError:
                    pass

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

# legacy compat
@app.route("/api/refresh", methods=["POST"])
def refresh():
    ensure_pricing_thread()
    with scanner_lock:
        if scanner["running"]:
            return jsonify({"success": True, "msg": "scanner already running"})
    t = threading.Thread(target=scanner_loop, daemon=True)
    t.start()
    return jsonify({"success": True})

if __name__ == "__main__":
    # The Werkzeug debugger executes code from the browser: keep it opt-in
    # (STEAM_MONITOR_DEBUG=1) and never combine it with HOST=0.0.0.0.
    app.run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
        debug=os.environ.get("STEAM_MONITOR_DEBUG") == "1",
        threaded=True,
    )

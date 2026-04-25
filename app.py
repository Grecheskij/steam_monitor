from flask import Flask, render_template, jsonify, request, Response
from scraper import SteamScraper
import json, os, time, threading, queue
from datetime import datetime

app = Flask(__name__)
scraper = SteamScraper()

DATA_FILE = "data/games_cache.json"
os.makedirs("data", exist_ok=True)

# ---- Shared scanner state ----
scanner = {
    "running":   False,
    "progress":  0,       # pages scanned
    "checked":   0,       # games checked
    "found":     0,       # games added
    "status":    "idle",  # idle | scanning | done | error
    "current":   "",      # current game being checked
    "phase":     "",      # games | bundles
}
scanner_lock = threading.Lock()
event_queue  = queue.Queue(maxsize=200)  # SSE events


def load_cache():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, ValueError):
            print("[cache] Corrupt cache file, resetting.")
            os.remove(DATA_FILE)
    return {"games": [], "bundles": [], "last_updated": None}

def save_cache(data):
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)  # atomic rename — prevents partial writes

def push_event(event_type: str, data: dict):
    """Push SSE event (drop silently if queue full)."""
    try:
        event_queue.put_nowait({"type": event_type, "data": data})
    except queue.Full:
        pass


# ---- Background scanner thread ----

def scanner_loop():
    """
    Continuously scan Steam for cheap games with trading cards.
    Runs page by page, saves every found game immediately to cache,
    then starts over from a new offset.
    """
    with scanner_lock:
        scanner["running"]  = True
        scanner["status"]   = "scanning"
        scanner["phase"]    = "games"
        scanner["checked"]  = 0
        scanner["found"]    = 0

    cache = load_cache()
    seen_appids = {g["appid"] for g in cache.get("games", [])}

    page_start = 0
    PAGE_SIZE  = 100       # games per search page
    MAX_PRICE  = 10.0      # only care about cheap games
    ROUNDS     = 20        # pages to scan per full cycle (2000 games)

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

                # Skip already known games (update daily at most)
                if appid in seen_appids:
                    continue

                item = scraper.enrich_game(appid, name)
                if item is None:
                    continue
                if item["price"] > MAX_PRICE:
                    continue  # skip expensive — not our strategy

                # Save immediately
                seen_appids.add(appid)
                cache["games"].append(item)
                cache["games"].sort(key=lambda x: x.get("roi", 0), reverse=True)
                cache["last_updated"] = datetime.now().isoformat()
                save_cache(cache)

                with scanner_lock:
                    scanner["found"] += 1

                push_event("game_found", {
                    "item":  item,
                    "found": scanner["found"],
                })
                print(f"  [+] {name} ROI={item['roi']}% ${item['price']}")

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
                        cache["bundles"].append(b)
                        cache["last_updated"] = datetime.now().isoformat()
                        save_cache(cache)
                        push_event("bundle_found", {"item": b})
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

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/games")
def get_games():
    cache = load_cache()
    sort_by     = request.args.get("sort", "roi")
    filter_type = request.args.get("type", "all")
    min_roi     = float(request.args.get("min_roi", 0))
    max_price   = float(request.args.get("max_price", 9999))

    items = []
    if filter_type in ("all", "games"):
        items += cache.get("games", [])
    if filter_type in ("all", "bundles"):
        items += cache.get("bundles", [])

    items = [g for g in items if g.get("roi", 0) >= min_roi]
    if max_price < 9999:
        items = [g for g in items if g.get("price", 9999) <= max_price]

    reverse = sort_by not in ("name", "price")
    items.sort(key=lambda x: x.get(sort_by, 0) or 0, reverse=reverse)

    return jsonify({
        "items": items,
        "last_updated": cache.get("last_updated"),
        "total": len(items),
    })

@app.route("/api/stats")
def get_stats():
    cache = load_cache()
    all_items = cache.get("games", []) + cache.get("bundles", [])
    if not all_items:
        return jsonify({"total": 0, "profitable": 0, "avg_roi": 0})
    profitable = [g for g in all_items if g.get("roi", 0) >= 90]
    avg_roi    = sum(g.get("roi", 0) for g in all_items) / len(all_items)
    return jsonify({
        "total":       len(all_items),
        "profitable":  len(profitable),
        "avg_roi":     round(avg_roi, 1),
        "last_updated": cache.get("last_updated"),
    })

@app.route("/api/scanner/start", methods=["POST"])
def start_scanner():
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
    with scanner_lock:
        return jsonify(dict(scanner))

@app.route("/api/scanner/clear", methods=["POST"])
def clear_data():
    """Wipe cache so scanner starts fresh."""
    with scanner_lock:
        if scanner["running"]:
            return jsonify({"ok": False, "msg": "stop scanner first"})
    save_cache({"games": [], "bundles": [], "last_updated": None})
    return jsonify({"ok": True})

@app.route("/api/events")
def sse_events():
    """Server-Sent Events stream for real-time updates."""
    def generate():
        yield "data: {\"type\":\"connected\"}\n\n"
        while True:
            try:
                event = event_queue.get(timeout=20)
                payload = json.dumps({"type": event["type"], **event["data"]})
                yield f"data: {payload}\n\n"
            except queue.Empty:
                yield "data: {\"type\":\"ping\"}\n\n"  # keep-alive

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

# legacy compat
@app.route("/api/refresh", methods=["POST"])
def refresh():
    with scanner_lock:
        if scanner["running"]:
            return jsonify({"success": True, "msg": "scanner already running"})
    t = threading.Thread(target=scanner_loop, daemon=True)
    t.start()
    return jsonify({"success": True})

if __name__ == "__main__":
    app.run(debug=True, port=5000, threaded=True)

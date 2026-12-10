"""
Offline tests for the Flask app: cache handling, background pricing helpers,
SSE fan-out and the cross-site guard. Every test works on cache files in a
temporary folder; the real data/ folder and Steam are never touched.
Run from the project root: python -m unittest discover -s tests
"""
import glob
import json
import os
import queue
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as app_module  # noqa: E402

SAME_ORIGIN = {"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"}
# What `tailscale serve --bg 5000` hands to 127.0.0.1:5000 for the phone's request: the
# Host header is kept (ipn/ipnlocal/serve.go: r.Out.Host = r.In.Host), X-Forwarded-* added.
TAILSCALE_HOST = "pc.tail1234.ts.net"
TAILSCALE_HEADERS = {
    "Origin": f"https://{TAILSCALE_HOST}",
    "Sec-Fetch-Site": "same-origin",
    "X-Forwarded-Host": TAILSCALE_HOST,
    "X-Forwarded-Proto": "https",
    "X-Forwarded-For": "100.64.0.2",
}


def game(appid, name="Game", price=250.0, card_count=5, avg=56.0, status="priced", roi=None, **extra):
    item = app_module.pending_game_item(appid, name, price, 0)
    item.update({"card_count": card_count, "avg_card_price": avg, "pricing_status": status})
    if roi is not None:
        item["roi"] = roi
    item.update(extra)
    return item


class FakeCardScraper:
    def __init__(self, summary):
        self.summary = summary

    def _get_card_data(self, appid):
        return dict(self.summary)


class FakePriceScraper:
    def __init__(self, prices):
        self.prices = prices
        self.calls = []

    def get_prices_kzt_batch(self, appids):
        appids = list(appids)
        self.calls.append(appids)
        return {a: self.prices[a] for a in appids if a in self.prices}


class AppTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data_file = os.path.join(tmp.name, "games_cache.json")
        self.card_file = os.path.join(tmp.name, "card_cache.json")
        for name, value in (
            ("DATA_FILE", self.data_file),
            ("CARD_CACHE_FILE", self.card_file),
            ("ensure_pricing_thread", lambda: None),
        ):
            patcher = mock.patch.object(app_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.reset_memory()
        self.addCleanup(self.reset_memory)
        app_module._price_refresh_requested.clear()
        self.client = app_module.app.test_client()

    def reset_memory(self):
        app_module._cache_memory = None
        app_module._card_cache_memory = None
        app_module._card_details_memory.clear()
        with app_module._sse_clients_lock:
            app_module._sse_clients.clear()

    def write_cache(self, games, queue_ids=()):
        with open(self.data_file, "w", encoding="utf-8") as f:
            json.dump(
                {"currency": "KZT", "games": games, "bundles": [], "pricing_queue": list(queue_ids)},
                f,
                ensure_ascii=False,
            )
        app_module._cache_memory = None

    def saved_game(self, appid):
        with open(self.data_file, encoding="utf-8") as f:
            data = json.load(f)
        return next(g for g in data["games"] if g["appid"] == appid)

    def listen(self, maxsize=200):
        q = queue.Queue(maxsize=maxsize)
        with app_module._sse_clients_lock:
            app_module._sse_clients.append(q)
        return q

    @staticmethod
    def drain(q):
        events = []
        while True:
            try:
                events.append(q.get_nowait())
            except queue.Empty:
                return events


class CacheLoadTests(AppTestCase):
    def test_cached_roi_is_recomputed_with_current_fees(self):
        self.write_cache([game(10, roi=99.0, card_income=999.0)])
        item = app_module.load_cache()["games"][0]
        self.assertEqual((item["drops"], item["card_income"], item["roi"]), (3, 138.0, 55.2))

    def test_instant_roi_is_derived_on_load(self):
        self.write_cache([game(10, instant_card_price=44.0), game(20)])
        items = {g["appid"]: g for g in app_module.load_cache()["games"]}
        self.assertEqual(items[10]["instant_roi"], 40.8)  # 3 drops x 34 ₸ net / 250 ₸
        self.assertIsNone(items[20]["instant_roi"])

    def test_corrupt_cache_is_moved_aside_not_deleted(self):
        with open(self.data_file, "w", encoding="utf-8") as f:
            f.write("{broken")
        self.assertEqual(app_module.load_cache()["games"], [])
        self.assertFalse(os.path.exists(self.data_file))
        backups = glob.glob(self.data_file + ".corrupt-*")
        self.assertEqual(len(backups), 1)
        with open(backups[0], encoding="utf-8") as f:
            self.assertEqual(f.read(), "{broken")


class CrossSiteTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.write_cache([game(10)])

    def test_cross_site_post_cannot_wipe_data(self):
        r = self.client.post("/api/scanner/clear", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(len(app_module.load_cache()["games"]), 1)

    def test_foreign_origin_is_rejected(self):
        r = self.client.post(
            "/api/games/10/status", json={"user_status": "owned"}, headers={"Origin": "http://evil.example"}
        )
        self.assertEqual(r.status_code, 403)
        self.assertEqual(app_module.load_cache()["games"][0]["user_status"], "")

    def test_same_origin_post_passes(self):
        r = self.client.post("/api/games/10/status", json={"user_status": "owned"}, headers=SAME_ORIGIN)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.saved_game(10)["user_status"], "owned")

    def test_reads_are_not_blocked(self):
        r = self.client.get("/api/stats", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(r.status_code, 200)

    def test_phone_through_tailscale_serve_can_write(self):
        r = self.client.post(
            "/api/games/10/status", json={"user_status": "owned"},
            base_url=f"http://{TAILSCALE_HOST}", headers=TAILSCALE_HEADERS,
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.saved_game(10)["user_status"], "owned")

    def test_other_sites_stay_blocked_behind_tailscale(self):
        headers = dict(TAILSCALE_HEADERS, **{"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
        r = self.client.post("/api/scanner/clear", base_url=f"http://{TAILSCALE_HOST}", headers=headers)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(len(app_module.load_cache()["games"]), 1)


class GamesListTests(AppTestCase):
    def test_bad_numbers_fall_back_to_defaults(self):
        self.write_cache([game(10, name="b"), game(20, name="A")])
        r = self.client.get("/api/games?min_roi=abc&max_price=&sort=name")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([g["name"] for g in r.get_json()["items"]], ["A", "b"])

    def test_sorting_by_text_field_does_not_crash(self):
        self.write_cache([game(10), game(20)])
        self.assertEqual(self.client.get("/api/games?sort=url").status_code, 200)


class PriceOneGameTests(AppTestCase):
    RATE_LIMITED = {
        "card_count": 0, "avg_card_price": 0, "avg_volume": 0, "liquid": False,
        "pricing_status": "rate_limited", "pricing_error": "Steam Market rate limit",
    }

    def test_failed_refresh_keeps_previous_estimate(self):
        self.write_cache([game(10, pricing_model=1)])
        _, status = app_module.price_one_game(10, FakeCardScraper(self.RATE_LIMITED))
        self.assertEqual(status, "rate_limited")
        item = self.saved_game(10)
        self.assertEqual((item["pricing_status"], item["avg_card_price"], item["roi"]), ("priced", 56.0, 55.2))
        self.assertTrue(item["pricing_error"])
        self.assertGreater(datetime.fromisoformat(item["pricing_next_attempt_at"]).timestamp(), time.time())
        # Retried by the stale-refresh pass, not pushed into the new-games queue.
        self.assertNotIn(10, app_module.load_cache()["pricing_queue"])

    def test_cards_vanishing_once_is_retried_not_saved(self):
        self.write_cache([game(10)])
        no_cards = {"card_count": 0, "avg_card_price": 0, "avg_volume": 0, "liquid": False, "pricing_status": "no_cards"}
        _, status = app_module.price_one_game(10, FakeCardScraper(no_cards))
        self.assertEqual(status, "error")
        self.assertEqual(self.saved_game(10)["card_count"], 5)

    def test_new_game_failure_is_queued_for_retry(self):
        self.write_cache([game(10, status="pending", avg=0, card_count=0)], queue_ids=[10])
        _, status = app_module.price_one_game(10, FakeCardScraper(self.RATE_LIMITED))
        self.assertEqual(status, "rate_limited")
        self.assertEqual(self.saved_game(10)["pricing_status"], "rate_limited")
        self.assertIn(10, app_module.load_cache()["pricing_queue"])

    def test_health_timestamps_track_attempts_and_successes(self):
        self.write_cache([game(10, status="pending", avg=0, card_count=0), game(20)], queue_ids=[10])
        with mock.patch.dict(app_module.pricing_state, {"last_attempt_at": 0, "last_success_at": 0}):
            app_module.price_one_game(10, FakeCardScraper(self.RATE_LIMITED))
            self.assertGreater(app_module.pricing_state["last_attempt_at"], 0)
            self.assertEqual(app_module.pricing_state["last_success_at"], 0)
            summary = {"card_count": 5, "avg_card_price": 50.0, "avg_volume": 9, "liquid": True, "pricing_status": "priced"}
            app_module.price_one_game(20, FakeCardScraper(summary))
            self.assertGreater(app_module.pricing_state["last_success_at"], 0)
            self.assertIn("last_success_at", app_module.pricing_status_snapshot())

    def test_success_stamps_model_and_resets_attempts(self):
        self.write_cache([game(10, pricing_model=1, pricing_attempts=2)])
        summary = {"card_count": 6, "avg_card_price": 100.0, "avg_volume": 12, "liquid": True, "pricing_status": "priced"}
        _, status = app_module.price_one_game(10, FakeCardScraper(summary))
        self.assertEqual(status, "priced")
        item = self.saved_game(10)
        self.assertEqual(item["pricing_model"], app_module.PRICING_MODEL_VERSION)
        self.assertEqual(item["pricing_attempts"], 0)
        self.assertEqual(item["roi"], 103.6)  # 3 drops x 86.37 ₸ net / 250 ₸
        with open(self.card_file, encoding="utf-8") as f:
            entry = json.load(f)["items"]["10"]
        self.assertEqual(entry["model"], app_module.PRICING_MODEL_VERSION)

    def test_instant_roi_is_stored_with_the_estimate(self):
        self.write_cache([game(10, status="pending", avg=0, card_count=0)], queue_ids=[10])
        summary = {"card_count": 5, "avg_card_price": 56.0, "instant_card_price": 44.0,
                   "avg_volume": 9, "liquid": True, "pricing_status": "priced"}
        app_module.price_one_game(10, FakeCardScraper(summary))
        item = self.saved_game(10)
        self.assertEqual((item["roi"], item["instant_card_price"], item["instant_roi"]), (55.2, 44.0, 40.8))


class UserStatusTests(AppTestCase):
    def set_status(self, appid, status):
        r = self.client.post(f"/api/games/{appid}/status", json={"user_status": status}, headers=SAME_ORIGIN)
        self.assertEqual(r.status_code, 200)

    def clear(self):
        r = self.client.post("/api/scanner/clear", headers=SAME_ORIGIN)
        self.assertEqual(r.status_code, 200)
        return r.get_json()

    def find_again(self, appid):
        """What the scanner does with a found game: append a fresh item and save."""
        with app_module._cache_lock:
            cache = app_module.load_cache()
            cache["games"].append(app_module.pending_game_item(appid, "Game", 250.0, 0))
            app_module.save_cache(cache)
        return self.saved_game(appid)["user_status"]

    def test_statuses_survive_clear_and_return_with_the_game(self):
        self.write_cache([game(10), game(20), game(30)])
        self.set_status(10, "owned")
        self.set_status(20, "skip")
        self.assertEqual(self.clear()["kept_statuses"], 2)
        self.assertEqual(app_module.load_cache()["games"], [])
        self.assertEqual((self.find_again(10), self.find_again(20), self.find_again(30)), ("owned", "skip", ""))

    def test_changed_and_removed_statuses_are_remembered(self):
        self.write_cache([game(10), game(20)])
        self.set_status(10, "owned")
        self.set_status(10, "want")
        self.set_status(20, "owned")
        self.set_status(20, "none")
        self.clear()
        self.assertEqual((self.find_again(10), self.find_again(20)), ("want", ""))

    def test_statuses_from_an_old_cache_are_kept(self):
        # Caches written before the status map keep statuses on the games only.
        self.write_cache([game(10, user_status="owned"), game(20)])
        self.assertEqual(self.clear()["kept_statuses"], 1)
        self.assertEqual(self.find_again(10), "owned")

    def test_bad_status_map_entries_are_dropped(self):
        with open(self.data_file, "w", encoding="utf-8") as f:
            json.dump({"currency": "KZT", "games": [game(10)], "bundles": [], "pricing_queue": [],
                       "user_statuses": {"10": "want", "abc": "owned", "20": "bogus", "30": ""}}, f)
        cache = app_module.load_cache()
        self.assertEqual(cache["user_statuses"], {"10": "want"})
        self.assertEqual(cache["games"][0]["user_status"], "want")


class StaleRefreshTests(AppTestCase):
    def test_old_model_first_then_highest_roi_then_ttl(self):
        now = time.time()
        fresh = datetime.fromtimestamp(now - 3600).isoformat()
        old = datetime.fromtimestamp(now - 8 * 86400).isoformat()
        later = datetime.fromtimestamp(now + 600).isoformat()
        model = app_module.PRICING_MODEL_VERSION
        cache = {"games": [
            game(1, roi=300, pricing_model=model, pricing_updated_at=fresh),
            game(2, roi=200, pricing_model=model, pricing_updated_at=old),
            game(3, roi=50, pricing_model=1, pricing_updated_at=fresh),
            game(4, roi=80, pricing_model=1, pricing_updated_at=fresh),
            game(5, roi=500, pricing_model=1, pricing_updated_at=fresh, pricing_next_attempt_at=later),
            game(6, roi=900, status="pending", avg=0),
        ]}
        pick = app_module.next_stale_pricing_appid
        self.assertEqual(pick(cache, now), 4)
        for g in cache["games"][2:4]:
            g["pricing_model"] = model
        self.assertEqual(pick(cache, now), 2)
        cache["games"][1]["pricing_updated_at"] = fresh
        self.assertIsNone(pick(cache, now))

    def test_queue_goes_before_low_roi_stale_refresh(self):
        # 20 ₸ cards net 10 ₸: ROI 12%, below the priority band.
        self.write_cache([game(1, avg=20.0, pricing_model=1), game(2, status="pending", avg=0)], queue_ids=[2])
        self.assertEqual(app_module.next_pricing_appid(), 2)

    def test_outdated_high_roi_estimate_goes_before_queue(self):
        # ROI 55.2% from an old-model estimate: may be inflated, redo it first.
        self.write_cache([game(1, pricing_model=1), game(2, status="pending", avg=0)], queue_ids=[2])
        self.assertEqual(app_module.next_pricing_appid(), 1)

    def test_current_model_high_roi_waits_for_ttl(self):
        fresh = datetime.now().isoformat()
        self.write_cache(
            [game(1, pricing_model=app_module.PRICING_MODEL_VERSION, pricing_updated_at=fresh),
             game(2, status="pending", avg=0)],
            queue_ids=[2],
        )
        self.assertEqual(app_module.next_pricing_appid(), 2)

    def test_idle_queue_falls_back_to_stale_games(self):
        self.write_cache([game(1, pricing_model=1)])
        self.assertEqual(app_module.next_pricing_appid(), 1)


class PriceRefreshTests(AppTestCase):
    def test_changed_prices_update_roi_and_order(self):
        self.write_cache([game(10, price=250.0), game(20, price=1000.0)])
        q = self.listen()
        changed = app_module.refresh_game_prices(FakePriceScraper({10: (1250.0, 0), 20: (1000.0, 0)}))
        self.assertEqual(changed, 1)
        games = app_module.load_cache()["games"]
        self.assertEqual([g["appid"] for g in games], [20, 10])
        self.assertEqual((games[1]["price"], games[1]["roi"]), (1250.0, 11.0))
        self.assertTrue(games[1]["price_updated_at"])
        self.assertTrue(games[0]["price_checked_at"])
        self.assertNotIn("price_updated_at", games[0])
        events = self.drain(q)
        data_changed = [e for e in events if e["type"] == "data_changed"]
        self.assertEqual(len(data_changed), 1)
        self.assertEqual((data_changed[0]["reason"], data_changed[0]["changed"]), ("prices", 1))
        self.assertIn("prices", [e.get("status") for e in events if e["type"] == "pricing_status"])

    def test_price_change_updates_instant_roi(self):
        self.write_cache([game(10, instant_card_price=44.0)])
        app_module.refresh_game_prices(FakePriceScraper({10: (500.0, 0)}))
        item = app_module.load_cache()["games"][0]
        self.assertEqual((item["roi"], item["instant_roi"]), (27.6, 20.4))

    def test_games_are_fetched_in_batches(self):
        self.write_cache([game(i) for i in range(1, 121)])
        fake = FakePriceScraper({})
        self.assertEqual(app_module.refresh_game_prices(fake), 0)
        self.assertEqual([len(c) for c in fake.calls], [50, 50, 20])

    def test_last_refresh_time_survives_restart(self):
        self.assertEqual(app_module.latest_price_check(), 0.0)
        checked = datetime.fromtimestamp(time.time() - 600)
        self.write_cache([game(10, price_checked_at=checked.isoformat()), game(20)])
        self.assertAlmostEqual(app_module.latest_price_check(), checked.timestamp(), places=3)

    def test_store_failure_leaves_prices_alone(self):
        class BrokenStore:
            def get_prices_kzt_batch(self, appids):
                raise RuntimeError("store down")

        self.write_cache([game(10)])
        self.assertEqual(app_module.refresh_game_prices(BrokenStore()), 0)
        self.assertEqual(app_module.load_cache()["games"][0]["price"], 250.0)


class EventTests(AppTestCase):
    def test_slow_client_gets_resync_instead_of_silence(self):
        q = self.listen(maxsize=2)
        for n in range(3):
            app_module.push_event("game_updated", {"n": n})
        self.assertIn(q, app_module._sse_clients)
        self.assertEqual(self.drain(q), [{"type": "resync"}])
        app_module.push_event("game_updated", {"n": 3})
        self.assertEqual(self.drain(q), [{"type": "game_updated", "n": 3}])

    def test_roi_reset_sends_one_event_for_all_games(self):
        self.write_cache([game(i) for i in range(1, 301)])
        q = self.listen()
        r = self.client.post("/api/pricing/refresh", headers=SAME_ORIGIN)
        self.assertEqual(r.get_json()["queued"], 300)
        types = [e["type"] for e in self.drain(q)]
        self.assertEqual(types.count("data_changed"), 1)
        self.assertNotIn("game_updated", types)
        self.assertNotIn("resync", types)
        self.assertTrue(app_module._price_refresh_requested.is_set())

    def test_roi_reset_clears_instant_roi(self):
        self.write_cache([game(10, instant_card_price=44.0)])
        self.client.post("/api/pricing/refresh", headers=SAME_ORIGIN)
        item = app_module.load_cache()["games"][0]
        self.assertEqual((item["instant_card_price"], item["instant_roi"]), (0, None))


class CardDetailsCacheTests(AppTestCase):
    def write_card_cache(self, model, details_model=None):
        entry = {
            "summary": {"card_count": 5, "avg_card_price": 56.0, "avg_volume": 10, "liquid": True},
            "details": {"appid": 10, "card_count": 5, "cards": []},
            "fetched_at": datetime.now().isoformat(),
        }
        if model is not None:
            entry["model"] = model
        if details_model is not None:
            entry["details_model"] = details_model
        with open(self.card_file, "w", encoding="utf-8") as f:
            json.dump({"currency": "KZT", "items": {"10": entry}}, f)
        app_module._card_cache_memory = None

    def test_current_model_details_come_from_cache(self):
        self.write_cache([game(10)])
        model = app_module.PRICING_MODEL_VERSION
        self.write_card_cache(model, details_model=model)
        with mock.patch.object(app_module, "SteamScraper", side_effect=AssertionError("no network expected")):
            r = self.client.get("/api/games/10/cards")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["cached"])

    def test_summary_reprice_keeps_old_details_stale(self):
        # Background pricing re-stamped the summary; the details are still old.
        self.write_cache([game(10)])
        self.write_card_cache(app_module.PRICING_MODEL_VERSION)
        self.assert_details_refetched()

    def test_old_model_details_are_fetched_again(self):
        self.write_cache([game(10)])
        self.write_card_cache(None)
        self.assert_details_refetched()

    def test_background_summary_does_not_restamp_details(self):
        self.write_card_cache(None)
        app_module.cache_card_summary(10, {"card_count": 5, "avg_card_price": 60.0, "pricing_status": "priced"})
        entry = app_module.load_card_cache()["items"]["10"]
        self.assertEqual(entry["model"], app_module.PRICING_MODEL_VERSION)
        self.assertNotIn("details_model", entry)

    def assert_details_refetched(self):
        fake = mock.MagicMock()
        fake.get_card_details.return_value = {"appid": 10, "card_count": 5, "cards": []}
        fake.summarize_card_details.return_value = {"card_count": 5, "avg_card_price": 0, "avg_volume": 0, "liquid": False}
        with mock.patch.object(app_module, "SteamScraper", return_value=fake):
            r = self.client.get("/api/games/10/cards")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["cached"])
        fake.get_card_details.assert_called_once_with(10)
        entry = app_module.load_card_cache()["items"]["10"]
        self.assertEqual(entry["details_model"], app_module.PRICING_MODEL_VERSION)


if __name__ == "__main__":
    unittest.main()

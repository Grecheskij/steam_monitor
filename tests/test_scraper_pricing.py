"""
Offline tests for card pricing in scraper.py. Steam is never contacted: the
network helpers (_get, _market_query) are replaced on the instance.
Run from the project root: python -m unittest discover -s tests
"""
import sys
import time
import unittest
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scraper import (  # noqa: E402
    SteamMarketUnavailable,
    SteamScraper,
    market_net_proceeds,
)


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


def http_error(status_code):
    return requests.exceptions.HTTPError(response=FakeResponse({}, status_code))


def card(hash_name, listings=5):
    return {
        "hash_name": hash_name,
        "name": hash_name,
        "sell_listings": listings,
        "sell_price": 0,
        "sell_price_text": "",
        "asset_description": {"type": "Trading Card", "tags": []},
    }


def sold(median, volume):
    """30-day sales stat as _get_card_history returns it."""
    return {"median_price": median, "volume_30d": volume, "has_history": True, "source": "history 30d"}


def book(bid=0.0, ask=0.0):
    """Order book as _get_card_order_counts returns it: best bid and cheapest listing in ₸."""
    orders = {"buy_order_count": 3 if bid else 0, "sell_order_count": 9}
    if bid:
        orders["highest_buy_order"] = bid
    if ask:
        orders["lowest_sell_order"] = ask
    return orders


class MarketFeeTests(unittest.TestCase):
    def test_live_listing_anchor(self):
        # Seen on a live KZT listing: buyer pays 56, seller nets 46 (fees 5 + 5).
        self.assertEqual(market_net_proceeds(56), 46.0)

    def test_market_minimum_price(self):
        self.assertEqual(market_net_proceeds(15), 5.0)

    def test_below_minimum_yields_nothing(self):
        self.assertEqual(market_net_proceeds(10), 0.0)
        self.assertEqual(market_net_proceeds(0), 0.0)
        self.assertEqual(market_net_proceeds(None), 0.0)
        self.assertEqual(market_net_proceeds("abc"), 0.0)

    def test_percentage_fees_for_expensive_cards(self):
        self.assertEqual(market_net_proceeds(100), 86.37)
        self.assertEqual(market_net_proceeds(1000), 869.58)

    def test_net_never_decreases_and_never_exceeds_price(self):
        previous = 0.0
        for minor in range(1500, 200001, 37):
            price = minor / 100
            net = market_net_proceeds(price)
            self.assertGreaterEqual(net, previous, price)
            self.assertLess(net, price, price)
            previous = net

    def test_cheap_card_pays_minimum_fees(self):
        # The old flat 0.87 multiplier credited 23.23 ₸ for a 26.7 ₸ card;
        # with two 5 ₸ minimum fees the seller gets 16.70 ₸.
        self.assertEqual(market_net_proceeds(26.7), 16.7)

    def test_calc_roi_uses_real_fees(self):
        roi = SteamScraper().calc_roi(250, 5, 56)
        self.assertEqual(roi, {"drops": 3, "card_income": 138.0, "roi": 55.2})

    def test_calc_roi_without_price_or_cards(self):
        s = SteamScraper()
        self.assertEqual(s.calc_roi(0, 5, 56)["roi"], 0)
        self.assertEqual(s.calc_roi(250, 0, 56)["roi"], 0)


class MarketSearchTests(unittest.TestCase):
    def setUp(self):
        self.s = SteamScraper()

    def test_usd_row_keeps_cents_only_for_listing_fallback(self):
        row = {
            "strHash": "123-Card A",
            "eCurrency": 1,
            "strMinSellSubtotal": "$0.12",
            "cSellOrders": 42,
            "asset_description": {"name": "Card A", "market_hash_name": "123-Card A"},
        }
        c = self.s._card_from_search_result(row)
        self.assertEqual(c["hash_name"], "123-Card A")
        self.assertEqual(c["name"], "Card A")
        self.assertEqual(c["sell_listings"], 42)
        self.assertEqual(c["sell_price"], 12)
        self.assertEqual(c["sell_price_text"], "")

    def test_kzt_row_becomes_price_text(self):
        row = {"strHash": "123-Card B", "eCurrency": 37, "strMinSellSubtotal": "56,00₸", "cSellOrders": 3}
        c = self.s._card_from_search_result(row)
        self.assertEqual(c["sell_price"], 0)
        self.assertEqual(c["sell_price_text"], "56.00₸")

    def test_search_request_and_foil_filter(self):
        calls = []

        def fake_query(page, action, *args, **kwargs):
            calls.append((page, action, args))
            return {
                "eResult": 1,
                "results": [
                    {"strHash": "1-Normal", "cSellOrders": 2, "asset_description": {"type": "Trading Card"}},
                    {"strHash": "1-Shiny", "cSellOrders": 2, "asset_description": {"type": "Foil Trading Card"}},
                    {"strHash": "", "cSellOrders": 2},
                ],
            }

        self.s._market_query = fake_query
        cards = self.s._search_normal_cards(570)
        self.assertEqual([c["hash_name"] for c in cards], ["1-Normal"])
        page, action, args = calls[0]
        self.assertEqual((page, action), ("actions", "Search"))
        self.assertEqual(args[0]["filters"], {
            "Game": ["app_570"],
            "item_class": ["item_class_2"],
            "cardborder": ["cardborder_0"],
        })
        self.assertEqual(args[0]["price"], {"eCurrency": 37})

    def test_rate_limit_envelope_raises_rate_limited(self):
        self.s._market_query = lambda *a, **k: {"eResult": 84}
        with self.assertRaises(SteamMarketUnavailable) as ctx:
            self.s._search_normal_cards(1)
        self.assertTrue(ctx.exception.rate_limited)

    def test_other_error_envelope_is_not_rate_limit(self):
        self.s._market_query = lambda *a, **k: {"eResult": 2}
        with self.assertRaises(SteamMarketUnavailable) as ctx:
            self.s._search_normal_cards(1)
        self.assertFalse(ctx.exception.rate_limited)

    def test_empty_response_raises(self):
        self.s._market_query = lambda *a, **k: None
        with self.assertRaises(SteamMarketUnavailable):
            self.s._search_normal_cards(1)


class PriceHistoryTests(unittest.TestCase):
    def setUp(self):
        self.s = SteamScraper()
        now = time.time()
        self.prices = [
            {"time": now - 40 * 86400, "price_median": 500.0, "purchases": 10},  # older than 30 days
            {"time": now - 5 * 86400, "price_median": 40.0, "purchases": 3},
            {"time": now - 4 * 86400, "price_median": 50.0, "purchases": 1},
            {"time": now - 3 * 86400, "price_median": 10.0, "purchases": 50},  # below market minimum
            {"time": now - 2 * 86400, "price_median": 60.0, "purchases": 1},
            {"time": now - 1 * 86400, "price_median": 45.0, "purchases": 0},  # nothing sold
        ]

    def test_volume_weighted_median_of_last_30_days(self):
        self.s._market_query = lambda *a, **k: {"ecurrency": 37, "prices": self.prices}
        h = self.s._get_card_history("x")
        self.assertEqual(h["median_price"], 40.0)
        self.assertEqual(h["volume_30d"], 5)
        self.assertTrue(h["has_history"])
        self.assertNotIn("history", h)

    def test_graph_points_are_daily_and_span_requested_days(self):
        self.s._market_query = lambda *a, **k: {"ecurrency": 37, "prices": self.prices}
        h = self.s._get_card_history("x", include_points=True, history_days=90)
        self.assertEqual(len(h["history"]), 4)
        self.assertEqual(h["history"][0]["price"], 500.0)
        self.assertEqual(h["history"][0]["volume"], 10)
        self.assertEqual([p["date"] for p in h["history"]], sorted(p["date"] for p in h["history"]))

    def test_other_currency_is_ignored(self):
        self.s._market_query = lambda *a, **k: {"ecurrency": 1, "prices": self.prices}
        self.assertIsNone(self.s._get_card_history("x"))

    def test_no_sales_means_zero_median_not_failure(self):
        self.s._market_query = lambda *a, **k: {"ecurrency": 37, "prices": []}
        h = self.s._get_card_history("x")
        self.assertEqual((h["median_price"], h["volume_30d"], h["has_history"]), (0, 0, True))

    def test_rate_limit_envelope_starts_cooldown(self):
        self.s._market_query = lambda *a, **k: {"eResult": 84}
        self.assertIsNone(self.s._get_card_history("x"))
        self.assertTrue(self.s._market_cooling_down())

    def test_http_429_starts_cooldown(self):
        def raise_429(*a, **k):
            raise http_error(429)

        self.s._market_query = raise_429
        self.assertIsNone(self.s._get_card_history("x"))
        self.assertTrue(self.s._market_cooling_down())


class OrderBookTests(unittest.TestCase):
    def setUp(self):
        self.s = SteamScraper()

    def test_kzt_order_book(self):
        self.s._market_query = lambda *a, **k: {"success": True, "data": {
            "amtMaxBuyOrder": 4400, "amtMinSellOrder": 5600, "eCurrency": 37,
            "cBuyOrders": 1234, "cSellOrders": "567",
        }}
        self.assertEqual(self.s._get_card_order_counts("x"), {
            "buy_order_count": 1234,
            "sell_order_count": 567,
            "highest_buy_order": 44.0,
            "lowest_sell_order": 56.0,
        })

    def test_foreign_currency_book_keeps_counts_only(self):
        self.s._market_query = lambda *a, **k: {"success": True, "data": {
            "amtMaxBuyOrder": 9, "amtMinSellOrder": 12, "eCurrency": 1, "cBuyOrders": 5, "cSellOrders": 6,
        }}
        self.assertEqual(self.s._get_card_order_counts("x"), {"buy_order_count": 5, "sell_order_count": 6})

    def test_failed_book_is_empty(self):
        self.s._market_query = lambda *a, **k: {"success": False}
        self.assertEqual(self.s._get_card_order_counts("x"), {})

    def test_rate_limit_answer_pauses_order_books(self):
        for answer in ({"success": 84}, {"eResult": 25}):
            s = SteamScraper()
            s._market_query = lambda *a, answer=answer, **k: answer
            self.assertEqual(s._get_card_order_counts("x"), {}, answer)
            self.assertTrue(s._market_cooling_down(), answer)

    def test_numeric_success_is_not_a_rate_limit(self):
        self.s._market_query = lambda *a, **k: {"success": 1, "data": {
            "amtMaxBuyOrder": 4400, "amtMinSellOrder": 5600, "eCurrency": 37, "cBuyOrders": 2, "cSellOrders": 3,
        }}
        self.assertEqual(self.s._get_card_order_counts("x")["highest_buy_order"], 44.0)
        self.assertFalse(self.s._market_cooling_down())

    def test_bid_stat_requires_market_minimum(self):
        self.assertIsNone(self.s._bid_stat({"highest_buy_order": 14.99}))
        stat = self.s._bid_stat({"highest_buy_order": 44.0})
        self.assertEqual((stat["median_price"], stat["source"], stat["estimated"]), (44.0, "buy order", True))


class CardDataTests(unittest.TestCase):
    def setUp(self):
        self.s = SteamScraper()
        self.s._search_normal_cards = lambda appid: [card("a"), card("b"), card("c"), card("d", listings=0)]

    def test_priced_from_real_sales(self):
        sales = {"a": (40.0, 12), "b": (50.0, 8), "c": (70.0, 6)}
        # Listings above the median change nothing; the bids give the instant price.
        books = {"a": book(30.0, 45.0), "b": book(42.0, 55.0), "c": book(60.0, 500.0)}
        self.s._get_card_history = lambda h, **k: sold(*sales[h])
        self.s._get_card_order_counts = lambda h: books[h]
        summary = self.s._get_card_data(1)
        self.assertEqual(summary["pricing_status"], "priced")
        self.assertEqual(summary["card_count"], 4)
        self.assertTrue(summary["liquid"])
        self.assertEqual(summary["avg_card_price"], 40.0)
        self.assertEqual(summary["instant_card_price"], 30.0)

    def test_cheapest_listing_caps_a_falling_median(self):
        # Seen live on VOI: 30-day median 65.07 ₸, cheapest listing 56 ₸, best bid 44 ₸.
        sales = {"a": (65.07, 520), "b": (80.0, 300), "c": (90.0, 200)}
        books = {"a": book(44.0, 56.0), "b": book(60.0, 85.0), "c": book(70.0, 95.0)}
        self.s._get_card_history = lambda h, **k: sold(*sales[h])
        self.s._get_card_order_counts = lambda h: books[h]
        summary = self.s._get_card_data(1)
        self.assertTrue(summary["liquid"])
        self.assertEqual(summary["avg_card_price"], 56.0)
        self.assertEqual(summary["instant_card_price"], 44.0)

    def test_listing_only_lowers_the_sold_price(self):
        history = sold(40.0, 12)
        self.assertEqual(self.s._realistic_stat(history, book(ask=500.0))["median_price"], 40.0)
        self.assertEqual(self.s._realistic_stat(history, book(ask=10.0))["median_price"], 40.0)
        self.assertEqual(self.s._realistic_stat(history, {})["median_price"], 40.0)
        capped = self.s._realistic_stat(history, book(ask=35.0))
        self.assertEqual((capped["median_price"], capped["volume_30d"]), (35.0, 12))
        self.assertEqual(history["median_price"], 40.0)

    def test_instant_price_needs_a_buyer_for_every_sampled_card(self):
        self.s._get_card_history = lambda h, **k: sold(40.0, 12)
        books = {"a": book(30.0, 45.0), "b": book(0, 45.0), "c": book(35.0, 45.0)}
        self.s._get_card_order_counts = lambda h: books[h]
        summary = self.s._get_card_data(1)
        self.assertEqual(summary["avg_card_price"], 40.0)
        self.assertEqual(summary["instant_card_price"], 0)
        self.assertIsNone(self.s.calc_instant_roi(250, 4, summary["instant_card_price"]))
        self.assertEqual(self.s.calc_instant_roi(250, 5, 44.0), 40.8)  # 3 drops x 34 ₸ net

    def test_order_book_rate_limit_mid_game_is_retried(self):
        self.s._get_card_history = lambda h, **k: sold(40.0, 12)
        self.s._market_query = lambda *a, **k: {"success": 84}
        self.assertEqual(self.s._get_card_data(1)["pricing_status"], "rate_limited")

    def test_falls_back_to_best_bid_when_nothing_sold(self):
        bids = {"a": 30.0, "b": 35.0, "c": 20.0}
        self.s._get_card_history = lambda h, **k: {"median_price": 0, "volume_30d": 0, "has_history": True}
        self.s._get_card_order_counts = lambda h: {"buy_order_count": 3, "sell_order_count": 9, "highest_buy_order": bids[h]}
        summary = self.s._get_card_data(1)
        self.assertEqual(summary["pricing_status"], "priced")
        self.assertFalse(summary["liquid"])
        self.assertEqual(summary["avg_card_price"], 20.0)
        self.assertEqual(summary["instant_card_price"], 20.0)

    def test_listing_price_alone_is_not_a_price(self):
        self.s._search_normal_cards = lambda appid: [dict(card("a"), sell_price_text="99,00₸")]
        self.s._get_card_history = lambda h, **k: {"median_price": 0, "volume_30d": 0, "has_history": True}
        self.s._get_card_order_counts = lambda h: {"buy_order_count": 0, "sell_order_count": 1}
        self.assertEqual(self.s._get_card_data(1)["pricing_status"], "no_price")

    def test_rate_limit_mid_game_is_retried_not_priced(self):
        def history(h, **k):
            self.s._history_disabled_until = time.time() + 600
            return None

        self.s._get_card_history = history
        summary = self.s._get_card_data(1)
        self.assertEqual(summary["pricing_status"], "rate_limited")

    def test_no_answer_at_all_is_an_error(self):
        self.s._get_card_history = lambda h, **k: None
        self.s._get_card_order_counts = lambda h: {}
        self.assertEqual(self.s._get_card_data(1)["pricing_status"], "error")

    def test_no_cards(self):
        self.s._search_normal_cards = lambda appid: []
        self.assertEqual(self.s._get_card_data(1)["pricing_status"], "no_cards")

    def test_search_rate_limit(self):
        def search(appid):
            raise SteamMarketUnavailable("limit", rate_limited=True)

        self.s._search_normal_cards = search
        self.assertEqual(self.s._get_card_data(1)["pricing_status"], "rate_limited")

    def test_details_summary_ignores_listing_prices(self):
        details = {"card_count": 1, "cards": [
            {"median_price": 30.0, "roi_price": 0, "volume_30d": 0, "source": "listing_estimate",
             "estimated": True, "current_price": 25.0},
        ]}
        self.assertEqual(self.s.summarize_card_details(details)["avg_card_price"], 0)
        details["cards"][0].update({"source": "buy order", "roi_price": 20.0, "highest_buy_order": 20.0})
        summary = self.s.summarize_card_details(details)
        self.assertEqual((summary["avg_card_price"], summary["instant_card_price"]), (20.0, 20.0))

    def test_details_use_the_same_capped_price(self):
        self.s._search_normal_cards = lambda appid: [card("a"), card("b")]
        self.s._get_card_history = lambda h, **k: dict(sold(65.07, 520), history=[])
        self.s._get_card_order_counts = lambda h: book(44.0, 56.0)
        details = self.s.get_card_details(1)
        c = details["cards"][0]
        self.assertEqual((c["median_price"], c["roi_price"], c["highest_buy_order"]), (65.07, 56.0, 44.0))
        self.assertEqual(c["source"], "listing < median")
        summary = self.s.summarize_card_details(details)
        self.assertEqual((summary["avg_card_price"], summary["instant_card_price"]), (56.0, 44.0))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.s = SteamScraper()

    def test_batch_prices(self):
        calls = []

        def fake_get(url, params=None, **kwargs):
            calls.append(params)
            return FakeResponse({
                "10": {"success": True, "data": {"price_overview": {"final": 125000, "discount_percent": 50}}},
                "20": {"success": True, "data": []},
                "30": {"success": False},
            })

        self.s._get = fake_get
        self.assertEqual(self.s.get_prices_kzt_batch([10, 20, 30]), {10: (1250.0, 50)})
        self.assertEqual(calls[0]["appids"], "10,20,30")
        self.assertEqual(calls[0]["cc"], "kz")

    def test_batch_is_capped(self):
        calls = []

        def fake_get(url, params=None, **kwargs):
            calls.append(params)
            return FakeResponse({})

        self.s._get = fake_get
        self.s.get_prices_kzt_batch(range(1, 200))
        self.assertEqual(len(calls[0]["appids"].split(",")), 50)

    def test_nsfw_content_descriptor_ids(self):
        self.s._get = lambda *a, **k: FakeResponse({"5": {"success": True, "data": {
            "genres": [], "categories": [], "content_descriptors": {"ids": [1, 5], "notes": None},
        }}})
        status = self.s._get_nsfw_status(5, "Innocent Puzzle")
        self.assertTrue(status["nsfw"])
        self.assertIn("Sexual Content", status["nsfw_reason"])

    def test_violence_descriptor_is_not_nsfw(self):
        self.s._get = lambda *a, **k: FakeResponse({"5": {"success": True, "data": {
            "content_descriptors": {"ids": [2, 5], "notes": "Fantasy violence"},
        }}})
        self.assertFalse(self.s._get_nsfw_status(5, "Knight Game")["nsfw"])


if __name__ == "__main__":
    unittest.main()

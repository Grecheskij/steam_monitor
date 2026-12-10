import requests
import time
import re
import json
import threading
import datetime
from urllib.parse import quote
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
# Steam Community Market fees: 5% Steam fee + 10% publisher fee, both computed
# on the seller's net amount, floored to a minor unit and never below a minimum.
# The KZT minimum was read from a live listing on 2026-12-10: the seller nets
# 46 ₸, fees are 5 + 5 ₸, the buyer pays 56 ₸. Cheap cards therefore lose far
# more than the nominal 13%: a 15 ₸ sale nets 5 ₸.
STEAM_FEE_PERCENT = 5
PUBLISHER_FEE_PERCENT = 10
MARKET_FEE_MINIMUM_KZT = 5.0
# Bump when the card pricing method changes; games priced by an older model are
# re-priced in the background, highest ROI first.
# 2: 2026 Market API, real fees, no listing-based prices.
# 3: sold price capped by today's cheapest listing; instant price from buy orders.
PRICING_MODEL_VERSION = 3
# The Steam Market frontend rebuilt in 2026 serves read-only data through
# "query actions": GET <page>?q=<action>&qp=<json args> with this header. The
# old /market/search/render (404), anonymous /market/pricehistory (400) and
# Market_LoadOrderSpread/itemordershistogram path no longer work.
MARKET_BASE_URL = "https://steamcommunity.com/market"
MARKET_QUERY_HEADERS = {"x-valve-request-type": "queryAction"}
MARKET_SEARCH_SORT_PRICE = 3
MARKET_SORT_ASCENDING = 1
MARKET_RATE_LIMIT_ERESULTS = {25, 84}  # LimitExceeded, RateLimitExceeded
PRICE_BATCH_SIZE = 50
# Steam store content descriptor ids that mean sexual content.
NSFW_CONTENT_DESCRIPTORS = {
    1: "Some Nudity or Sexual Content",
    3: "Adult Only Sexual Content",
    4: "Frequent Nudity or Sexual Content",
}
STEAM_COUNTRY_CODE = "kz"
STEAM_CURRENCY_ID = 37
CURRENCY_SCALE = 100
MIN_MARKET_PRICE_KZT = 15.0
FALLBACK_KZT_PER_USD_CENT = 4.6
MIN_SALES_30D = 5
MIN_LIQUID_SAMPLE_RATIO = 0.5
HISTORY_SAMPLE_LIMIT = 3
HISTORY_RATE_LIMIT_COOLDOWN = 10 * 60
ORDER_RATE_LIMIT_COOLDOWN = 10 * 60
CARD_DETAILS_HISTORY_DAYS = 90
MAX_TRUSTED_LISTING_FALLBACK_KZT = 200.0
NSFW_PATTERNS = [
    (r"\bhentai\b", "Hentai"),
    (r"\badult\s+only\b", "Adult Only"),
    (r"\badult\s+content\b", "Adult Content"),
    (r"\bsexual\s+content\b", "Sexual Content"),
    (r"\bsexual\b", "Sexual Content"),
    (r"\bnudity\b|\bnude\b|\bnaked\b", "Nudity"),
    (r"\berotic\b|\berotica\b", "Erotic"),
    (r"\bporn\w*\b|\bxxx\b", "Pornographic"),
    (r"\bsex\b", "Sexual Content"),
    (r"\becchi\b|\blewd\b", "Ecchi"),
    (r"\bfetish\b|\bbdsm\b", "Fetish"),
    (r"\buncensored\b", "Uncensored"),
    (r"(?<!\d)18\s*\+", "18+"),
    (r"\bgeneral\s+mature\s+content\b", "Mature Content"),
]


class SteamLookupUnavailable(Exception):
    pass


class SteamMarketUnavailable(Exception):
    """The Steam Market answered with an error envelope instead of data."""

    def __init__(self, message: str, rate_limited: bool = False):
        super().__init__(message)
        self.rate_limited = rate_limited


def market_net_proceeds(buyer_price) -> float:
    """
    KZT the seller receives when a buyer pays `buyer_price` KZT.

    Mirrors Steam's fee schedule (see STEAM_FEE_PERCENT): finds the largest net
    amount whose net + fees still fits into the buyer price. Prices below the
    market minimum (net + two minimum fees) yield 0.
    """
    try:
        gross = int(round(float(buyer_price or 0) * CURRENCY_SCALE))
    except (TypeError, ValueError):
        return 0.0
    fee_minimum = int(round(MARKET_FEE_MINIMUM_KZT * CURRENCY_SCALE))

    def buyer_pays(net: int) -> int:
        steam_fee = max(net * STEAM_FEE_PERCENT // 100, fee_minimum)
        publisher_fee = max(net * PUBLISHER_FEE_PERCENT // 100, fee_minimum)
        return net + steam_fee + publisher_fee

    low, high = 0, max(gross, 0)
    while low < high:
        mid = (low + high + 1) // 2
        if buyer_pays(mid) <= gross:
            low = mid
        else:
            high = mid - 1
    return round(low / CURRENCY_SCALE, 2)


class SteamScraper:
    def __init__(self):
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update(HEADERS)
        self._history_disabled_until = 0
        self._overview_disabled_until = 0
        self._orders_disabled_until = 0
        self._kzt_per_usd_cent_samples = []

    def _get(self, url, params=None, retries=3, delay=1.0, rate_limit_wait=True, headers=None):
        for i in range(retries):
            try:
                r = self.session.get(url, params=params, timeout=10, headers=headers)
                r.raise_for_status()
                time.sleep(delay)
                return r
            except requests.exceptions.HTTPError as e:
                status_code = getattr(e.response, "status_code", None)
                if status_code == 429:
                    if not rate_limit_wait or i == retries - 1:
                        raise
                    wait = 30 * (i + 1)
                    print(f"  [rate limit] waiting {wait}s...")
                    time.sleep(wait)
                elif i == retries - 1:
                    raise
                else:
                    time.sleep(delay * (i + 1))
            except Exception as e:
                if i == retries - 1:
                    raise
                time.sleep(delay * (i + 1))

    def _market_query(self, page: str, action: str, *args, delay: float = 1.0):
        """Call a read-only query action of the Steam Market frontend and return its `data`."""
        r = self._get(
            f"{MARKET_BASE_URL}/{page}",
            params={"q": action, "qp": json.dumps(list(args), separators=(",", ":"), ensure_ascii=False)},
            retries=1,
            delay=delay,
            rate_limit_wait=False,
            headers=MARKET_QUERY_HEADERS,
        )
        payload = r.json()
        return payload.get("data") if isinstance(payload, dict) else None

    def _minor_to_amount(self, value) -> float:
        try:
            return round(float(value or 0) / CURRENCY_SCALE, 4)
        except (TypeError, ValueError):
            return 0.0

    def _parse_price_amount(self, value) -> float | None:
        if isinstance(value, (int, float)):
            return float(value)

        text = BeautifulSoup(str(value or ""), "html.parser").get_text(" ")
        text = text.replace("\xa0", " ").strip()
        match = re.search(r"(\d[\d\s.,]*)", text)
        if not match:
            return None

        number = match.group(1).replace(" ", "")
        if "," in number and "." in number:
            number = number.replace(",", "")
        elif "," in number:
            number = number.replace(",", ".")

        try:
            return float(number)
        except ValueError:
            return None

    def _is_kzt_price_text(self, value) -> bool:
        text = BeautifulSoup(str(value or ""), "html.parser").get_text(" ")
        normalized = text.replace("\xa0", " ").casefold()
        return "\u20b8" in normalized or "kzt" in normalized or "тг" in normalized

    def _valid_kzt_market_price(self, price: float | None) -> bool:
        return (
            price is not None
            and MIN_MARKET_PRICE_KZT <= price <= MAX_TRUSTED_LISTING_FALLBACK_KZT
        )

    def _parse_kzt_market_price(self, value) -> float | None:
        if not self._is_kzt_price_text(value):
            return None
        price = self._parse_price_amount(value)
        return price if self._valid_kzt_market_price(price) else None

    def _market_kzt_per_usd_cent(self) -> float:
        if not self._kzt_per_usd_cent_samples:
            return FALLBACK_KZT_PER_USD_CENT
        samples = sorted(self._kzt_per_usd_cent_samples)
        return samples[len(samples) // 2]

    def _remember_market_conversion(self, usd_minor, kzt_price) -> None:
        try:
            cents = float(usd_minor or 0)
            price = float(kzt_price or 0)
        except (TypeError, ValueError):
            return
        if cents <= 0 or not self._valid_kzt_market_price(price):
            return
        ratio = price / cents
        if 2.5 <= ratio <= 8.0:
            self._kzt_per_usd_cent_samples.append(ratio)
            self._kzt_per_usd_cent_samples = self._kzt_per_usd_cent_samples[-30:]

    def _estimate_kzt_from_usd_minor(self, value) -> float | None:
        try:
            cents = float(value or 0)
        except (TypeError, ValueError):
            return None
        if cents <= 0:
            return None
        price = max(MIN_MARKET_PRICE_KZT, cents * self._market_kzt_per_usd_cent())
        return round(price, 4) if price <= MAX_TRUSTED_LISTING_FALLBACK_KZT else None

    def _nsfw_status_from_text(self, values) -> dict:
        text = " ".join(str(v or "") for v in values)
        reasons = []
        for pattern, label in NSFW_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE) and label not in reasons:
                reasons.append(label)
        return {
            "nsfw": bool(reasons),
            "nsfw_reason": ", ".join(reasons[:4]),
        }

    def _get_nsfw_status(self, appid: int, name: str) -> dict:
        """
        Detect NSFW games from Steam metadata plus a name fallback.
        Steam does not expose a single NSFW flag, so this matches common adult
        content descriptors, genres, categories, and names.
        """
        values = [name]
        try:
            url = "https://store.steampowered.com/api/appdetails"
            params = {
                "appids": appid,
                "filters": "basic,categories,genres,content_descriptors",
                "cc": STEAM_COUNTRY_CODE,
                "l": "en",
            }
            r = self._get(url, params=params, retries=1, delay=0.35, rate_limit_wait=False)
            data = r.json().get(str(appid), {}).get("data", {})
            if isinstance(data, dict):
                for item in data.get("genres", []) or []:
                    values.append(item.get("description", ""))
                for item in data.get("categories", []) or []:
                    values.append(item.get("description", ""))
                descriptors = data.get("content_descriptors", {}) or {}
                for descriptor_id in descriptors.get("ids") or []:
                    label = NSFW_CONTENT_DESCRIPTORS.get(int(descriptor_id or 0))
                    if label:
                        values.append(label)
                notes = descriptors.get("notes", "")
                if isinstance(notes, list):
                    values.extend(notes)
                else:
                    values.append(notes)
        except Exception:
            pass
        return self._nsfw_status_from_text(values)

    def _get_price_kzt(self, appid: int):
        try:
            url = "https://store.steampowered.com/api/appdetails"
            params = {"appids": appid, "filters": "price_overview", "cc": STEAM_COUNTRY_CODE, "l": "en"}
            r = self._get(url, params=params, delay=0.6)
            data = r.json()
            app = data.get(str(appid), {})
            if not app.get("success"):
                return 0.0, 0
            app_data = app.get("data", {})
            if not isinstance(app_data, dict):
                return 0.0, 0
            price = app_data.get("price_overview")
            if not price:
                return 0.0, 0
            return round(self._minor_to_amount(price.get("final", 0)), 2), price.get("discount_percent", 0)
        except Exception:
            return 0.0, 0

    def get_prices_kzt_batch(self, appids) -> dict:
        """
        Current KZT price and discount for up to PRICE_BATCH_SIZE apps in one
        appdetails call. Returns {appid: (price, discount_percent)}; apps without a
        price (free, delisted or not sold in the region) are left out.
        """
        chunk = [int(a) for a in appids if int(a or 0)][:PRICE_BATCH_SIZE]
        if not chunk:
            return {}
        r = self._get(
            "https://store.steampowered.com/api/appdetails",
            params={"appids": ",".join(map(str, chunk)), "filters": "price_overview", "cc": STEAM_COUNTRY_CODE},
            delay=1.0,
        )
        data = r.json() or {}
        prices = {}
        for appid in chunk:
            app = data.get(str(appid)) or {}
            app_data = app.get("data") if app.get("success") else None
            overview = app_data.get("price_overview") if isinstance(app_data, dict) else None
            if overview and overview.get("final"):
                prices[appid] = (
                    round(self._minor_to_amount(overview["final"]), 2),
                    int(overview.get("discount_percent") or 0),
                )
        return prices

    def _search_normal_cards(self, appid: int) -> list[dict]:
        """Return normal (non-foil) Steam trading cards for a game, cheapest listing first."""
        query = {
            "appid": 753,
            "filters": {
                "Game": [f"app_{appid}"],
                "item_class": ["item_class_2"],
                "cardborder": ["cardborder_0"],
            },
            "price": {"eCurrency": STEAM_CURRENCY_ID},
            "accessoryFilters": {},
            "start": 0,
            "count": 100,
            "sort": MARKET_SEARCH_SORT_PRICE,
            "direction": MARKET_SORT_ASCENDING,
        }
        data = self._market_query("actions", "Search", query, delay=1.0)
        if not isinstance(data, dict):
            raise SteamMarketUnavailable("Empty Steam Market search response")
        eresult = int(data.get("eResult") or 0)
        if eresult != 1:
            raise SteamMarketUnavailable(
                f"Steam Market search eResult={eresult}",
                rate_limited=eresult in MARKET_RATE_LIMIT_ERESULTS,
            )
        cards = [self._card_from_search_result(item) for item in data.get("results") or []]
        return [card for card in cards if card["hash_name"] and not self._is_foil_card(card)]

    def _card_from_search_result(self, item: dict) -> dict:
        """
        Map a market search row onto the card shape the rest of the scraper uses.
        `strMinSellSubtotal` is the cheapest listing's buyer price in the seller's
        currency (anonymous requests mostly see USD), so it only feeds the legacy
        listing fallback; real prices come from history and the order book.
        """
        desc = item.get("asset_description") or {}
        hash_name = item.get("strHash") or desc.get("market_hash_name") or ""
        currency = int(item.get("eCurrency") or 0)
        buyer_price = self._parse_price_amount(item.get("strMinSellSubtotal")) if item.get("strMinSellSubtotal") else None
        sell_price, sell_price_text = 0, ""
        if buyer_price is not None:
            buyer_minor = int(round(buyer_price * CURRENCY_SCALE))
            if currency == 1:
                sell_price = buyer_minor
            elif currency == STEAM_CURRENCY_ID:
                sell_price_text = f"{buyer_price:.2f}₸"
        return {
            "hash_name": hash_name,
            "name": desc.get("name") or desc.get("market_name") or hash_name,
            "sell_listings": int(item.get("cSellOrders") or 0),
            "sell_price": sell_price,
            "sell_price_text": sell_price_text,
            "sell_price_currency": currency,
            "asset_description": desc,
        }

    def _get_card_data(self, appid: int) -> dict:
        """
        Get normal card count and conservative market price.

        Steam does not expose per-card drop weights. Using the average of a full
        set overstates ROI when foil/rare expensive cards skew the set, so ROI is
        based on the cheapest normal cards that are most likely to define real
        resale value. Price history is sampled only for that cheap subset to
        avoid long scans hitting Steam market rate limits after hundreds of games.

        Prices come from real trades (30-day history), capped by today's cheapest
        listing when the market fell below last month's median, or, for cards
        nobody bought in 30 days, from the best buy order. A listing never raises
        a price: a single overpriced listing is exactly the manipulation this
        filters. The best buy orders also give the instant price (sell at once).
        If the market rate-limits us mid-game the game is retried later instead of
        being priced from partial data.
        """
        try:
            # Step 1: normal (non-foil) cards, sorted by Steam from cheapest listing.
            normal = self._search_normal_cards(appid)
            if not normal:
                return {
                    "card_count": 0,
                    "avg_card_price": 0,
                    "avg_volume": 0,
                    "liquid": False,
                    "pricing_status": "no_cards",
                }

            card_count = len(normal)
            listed = [c for c in normal if c.get("sell_listings", 0) > 0]
            price_sample = (listed or normal)[:HISTORY_SAMPLE_LIMIT]

            # Step 2: real sales, today's order book, or the best bid for the cheap
            # subset only. The order book caps the sold price (a falling market) and
            # gives the instant price: what buy orders pay right now.
            card_stats = []
            bids = []
            answered = 0
            for card in price_sample:
                hash_name = card["hash_name"]
                history = self._get_card_history(hash_name)
                if history is None and self._market_cooling_down():
                    raise SteamMarketUnavailable("Steam Market rate limit", rate_limited=True)

                orders = self._get_card_order_counts(hash_name)
                if not orders and self._market_cooling_down():
                    raise SteamMarketUnavailable("Steam Market rate limit", rate_limited=True)
                if history is not None or orders:
                    answered += 1
                self._remember_market_conversion(card.get("sell_price"), orders.get("lowest_sell_order"))
                bid_stat = self._bid_stat(orders)
                if bid_stat:
                    bids.append(bid_stat["median_price"])

                if history and history.get("median_price"):
                    card_stats.append(self._realistic_stat(history, orders))
                elif bid_stat:
                    card_stats.append(bid_stat)

            if not answered:
                raise SteamMarketUnavailable("Steam Market returned no data for the sampled cards")
            summary = self._summarize_card_stats(card_count, card_stats, len(price_sample))
            summary["instant_card_price"] = self._instant_card_price(bids, len(price_sample))
            return summary
        except SteamMarketUnavailable as e:
            if e.rate_limited:
                return {
                    "card_count": 0,
                    "avg_card_price": 0,
                    "avg_volume": 0,
                    "liquid": False,
                    "pricing_status": "rate_limited",
                    "pricing_error": "Steam Market rate limit",
                }
            print(f"  [cards] appid={appid} market error: {e}")
            return {
                "card_count": 0,
                "avg_card_price": 0,
                "avg_volume": 0,
                "liquid": False,
                "pricing_status": "error",
                "pricing_error": str(e),
            }
        except requests.exceptions.HTTPError as e:
            if getattr(e.response, "status_code", None) == 429:
                return {
                    "card_count": 0,
                    "avg_card_price": 0,
                    "avg_volume": 0,
                    "liquid": False,
                    "pricing_status": "rate_limited",
                    "pricing_error": "Steam Market rate limit",
                }
            print(f"  [cards] appid={appid} http error: {e}")
            return {
                "card_count": 0,
                "avg_card_price": 0,
                "avg_volume": 0,
                "liquid": False,
                "pricing_status": "error",
                "pricing_error": str(e),
            }
        except Exception as e:
            print(f"  [cards] appid={appid} error: {e}")
            return {
                "card_count": 0,
                "avg_card_price": 0,
                "avg_volume": 0,
                "liquid": False,
                "pricing_status": "error",
                "pricing_error": str(e),
            }

    def get_card_details(self, appid: int) -> dict:
        """Fetch per-card prices, order book, and graph points for UI drilldown."""
        cards = []
        normal = self._search_normal_cards(appid)

        for card in normal:
            hash_name = card.get("hash_name", "")
            name = card.get("name") or hash_name or "Unknown card"
            listing_stat = self._listing_stat(card)
            listing_price = listing_stat.get("median_price", 0) if listing_stat else 0
            sell_listings = self._parse_volume(card.get("sell_listings") or card.get("sale_listings"))

            history = None
            orders = {}

            if hash_name:
                history = self._get_card_history(
                    hash_name,
                    include_points=True,
                    history_days=CARD_DETAILS_HISTORY_DAYS,
                )
                orders = self._get_card_order_counts(hash_name)
                self._remember_market_conversion(card.get("sell_price"), orders.get("lowest_sell_order"))

            sold_history = history if history and history.get("median_price") else None
            stats = sold_history or self._bid_stat(orders) or history or listing_stat or {}
            # The price that counts for ROI, by the same rule as _get_card_data.
            roi_stat = self._realistic_stat(sold_history, orders) if sold_history else self._bid_stat(orders)
            median_price = stats.get("median_price", 0)
            current_price = orders.get("lowest_sell_order") or listing_price
            sell_order_count = orders.get("sell_order_count") or sell_listings

            cards.append({
                "name":             name,
                "market_hash_name": hash_name,
                "market_url":       self._market_item_url(hash_name) if hash_name else "",
                "image":            self._card_image_url(card),
                "current_price":    round(float(current_price or 0), 4),
                "median_price":     round(float(median_price or 0), 4),
                "roi_price":        round(float((roi_stat or {}).get("median_price") or 0), 4),
                "highest_buy_order": round(float(orders.get("highest_buy_order") or 0), 4),
                "volume_30d":       (history or {}).get("volume_30d", 0),
                "buy_order_count":  orders.get("buy_order_count", 0),
                "sell_order_count": sell_order_count,
                "has_history":      history is not None,
                "source":           (roi_stat or stats).get("source", ""),
                "estimated":        bool((roi_stat or stats).get("estimated")),
                "history":          (history or {}).get("history", []),
            })

        return {
            "appid": appid,
            "card_count": len(normal),
            "history_days": CARD_DETAILS_HISTORY_DAYS,
            "cards": cards,
        }

    def _is_foil_card(self, item: dict) -> bool:
        """Detect foil cards defensively in case Steam ignores cardborder filter."""
        fields = [
            item.get("name", ""),
            item.get("hash_name", ""),
            item.get("asset_description", {}).get("type", ""),
        ]
        for value in fields:
            if "foil" in str(value).lower():
                return True

        tags = item.get("asset_description", {}).get("tags", [])
        for tag in tags:
            category = str(tag.get("category", "")).lower()
            internal = str(tag.get("internal_name", "")).lower()
            tag_name = f"{tag.get('name', '')} {tag.get('localized_tag_name', '')}".lower()
            if category == "cardborder" and internal.endswith("_1"):
                return True
            if "foil" in tag_name:
                return True
        return False

    def _listing_stat(self, card: dict) -> dict | None:
        price = self._parse_kzt_market_price(card.get("sell_price_text") or card.get("sale_price_text"))
        estimated = False
        if price is None:
            price = self._estimate_kzt_from_usd_minor(card.get("sell_price") or card.get("sale_price"))
            estimated = True
        if price is None:
            return None
        return {
            "median_price": round(price, 4),
            "volume_30d": 0,
            "has_history": False,
            "source": "listing_estimate" if estimated else "listing",
            "estimated": estimated,
            "sell_listings": self._parse_volume(card.get("sell_listings") or card.get("sale_listings")),
        }

    def _card_listing_price(self, card: dict) -> float:
        price = self._parse_kzt_market_price(card.get("sell_price_text") or card.get("sale_price_text"))
        if price is None:
            price = self._estimate_kzt_from_usd_minor(card.get("sell_price") or card.get("sale_price"))
        return round(price, 4) if price is not None else 0.0

    def _card_image_url(self, card: dict) -> str:
        icon = card.get("asset_description", {}).get("icon_url") or card.get("asset_description", {}).get("icon_url_large")
        if not icon:
            return ""
        if str(icon).startswith("http"):
            return str(icon)
        return f"https://community.cloudflare.steamstatic.com/economy/image/{icon}/62fx62f"

    def _market_item_url(self, hash_name: str) -> str:
        return f"https://steamcommunity.com/market/listings/753/{quote(hash_name or '', safe='')}"

    def _market_cooling_down(self) -> bool:
        return time.time() < max(self._history_disabled_until, self._orders_disabled_until)

    def _get_card_order_counts(self, hash_name: str) -> dict:
        """Order book for one card: buy/sell order counts plus best bid and ask in KZT."""
        if not hash_name or time.time() < self._orders_disabled_until:
            return {}

        try:
            data = self._market_query("orderbook", "Load", 753, hash_name, delay=0.5)
        except requests.exceptions.HTTPError as e:
            if getattr(e.response, "status_code", None) == 429:
                self._orders_disabled_until = time.time() + ORDER_RATE_LIMIT_COOLDOWN
                print("  [orders] rate limited; skipping order books for 10m")
            return {}
        except Exception:
            return {}

        # Every priced card now needs its order book, so a rate-limit answer must
        # pause pricing instead of passing for an empty book.
        status = data.get("eResult", data.get("success")) if isinstance(data, dict) else None
        if not isinstance(status, bool) and str(status).isdigit() and int(status) in MARKET_RATE_LIMIT_ERESULTS:
            self._orders_disabled_until = time.time() + ORDER_RATE_LIMIT_COOLDOWN
            print("  [orders] rate limited; skipping order books for 10m")
            return {}
        if not isinstance(data, dict) or not data.get("success") or not isinstance(data.get("data"), dict):
            return {}
        book = data["data"]
        orders = {
            "buy_order_count": self._parse_volume(book.get("cBuyOrders")),
            "sell_order_count": self._parse_volume(book.get("cSellOrders")),
        }
        if int(book.get("eCurrency") or 0) == STEAM_CURRENCY_ID:
            orders["highest_buy_order"] = self._minor_to_amount(book.get("amtMaxBuyOrder"))
            orders["lowest_sell_order"] = self._minor_to_amount(book.get("amtMinSellOrder"))
        return orders

    def _bid_stat(self, orders: dict) -> dict | None:
        """Price stat from the best buy order: what a seller can get instantly."""
        bid = float((orders or {}).get("highest_buy_order") or 0)
        if bid < MIN_MARKET_PRICE_KZT:
            return None
        return {
            "median_price": round(bid, 4),
            "volume_30d": 0,
            "has_history": False,
            "source": "buy order",
            "estimated": True,
        }

    def _realistic_stat(self, history: dict, orders: dict) -> dict:
        """
        30-day sales stat capped by today's cheapest listing. In a falling market
        nobody pays last month's median while cheaper copies are listed; a listing
        can only lower the price here, so an overpriced one changes nothing.
        """
        stat = dict(history)
        ask = float((orders or {}).get("lowest_sell_order") or 0)
        if MIN_MARKET_PRICE_KZT <= ask < float(stat.get("median_price") or 0):
            stat["median_price"] = round(ask, 4)
            stat["source"] = "listing < median"
        return stat

    def _instant_card_price(self, bids, sample_size: int) -> float:
        """
        Conservative price for selling the drops to buy orders right away. Known
        only when every sampled card has a buyer: a card nobody bids on cannot be
        sold at once, and leaving it out would overstate the instant price.
        """
        prices = [float(b or 0) for b in bids]
        if not sample_size or len(prices) < sample_size or min(prices) < MIN_MARKET_PRICE_KZT:
            return 0
        return self._conservative_card_price([{"median_price": p} for p in prices])

    def _conservative_card_price(self, stats: list[dict]) -> float:
        prices = sorted(s["median_price"] for s in stats if s["median_price"] > 0)
        if not prices:
            return 0
        cutoff = max(1, len(prices) // 2)
        cheap_half = prices[:cutoff]
        return round(sum(cheap_half) / len(cheap_half), 4)

    def _summarize_card_stats(self, card_count: int, card_stats: list[dict], sample_size: int) -> dict:
        sold_stats = [
            s for s in card_stats
            if s.get("volume_30d", 0) > 0 and s.get("median_price", 0) >= MIN_MARKET_PRICE_KZT
        ]
        estimated_stats = [
            s for s in card_stats
            if s.get("estimated") and s.get("median_price", 0) >= MIN_MARKET_PRICE_KZT
        ]
        price_stats = sold_stats or estimated_stats
        if not price_stats:
            return {
                "card_count": card_count,
                "avg_card_price": 0,
                "avg_volume": 0,
                "liquid": False,
                "pricing_status": "no_price",
            }

        liquid = [s for s in sold_stats if s["volume_30d"] >= MIN_SALES_30D]
        avg_volume = round(sum(s["volume_30d"] for s in sold_stats) / len(sold_stats), 1) if sold_stats else 0
        is_liquid = len(liquid) >= max(1, sample_size * MIN_LIQUID_SAMPLE_RATIO)

        # Low-volume real sales and listing estimates still produce a cautious
        # ROI; liquidity remains false so the UI can separate it from reliable ROI.
        priced_stats = liquid if is_liquid else price_stats

        return {
            "card_count":     card_count,
            "avg_card_price": self._conservative_card_price(priced_stats),
            "avg_volume":     avg_volume,
            "liquid":         is_liquid,
            "pricing_status": "priced",
        }

    def summarize_card_details(self, details: dict) -> dict:
        cards = details.get("cards", []) or []
        card_count = details.get("card_count") or len(cards)
        if not cards:
            return {"card_count": card_count, "avg_card_price": 0, "avg_volume": 0, "liquid": False}

        def price_key(card):
            return card.get("current_price") or card.get("median_price") or float("inf")

        cheap_cards = sorted(cards, key=price_key)[:HISTORY_SAMPLE_LIMIT]
        # Same rule as _get_card_data: real sales (capped by the cheapest listing)
        # or a buy order, never a listing alone.
        card_stats = [
            {
                "median_price": float(card.get("roi_price") or 0),
                "volume_30d":   int(card.get("volume_30d") or 0),
                "estimated":    card.get("source") == "buy order",
            }
            for card in cheap_cards
        ]
        summary = self._summarize_card_stats(card_count, card_stats, len(cheap_cards))
        summary["instant_card_price"] = self._instant_card_price(
            [card.get("highest_buy_order") or 0 for card in cheap_cards], len(cheap_cards)
        )
        return summary

    def _get_card_history(self, hash_name: str, include_points: bool = False, history_days: int = 30) -> dict | None:
        """
        30-day volume-weighted median price and sales volume for one card, from
        the Steam Market price history (all-time points, hourly lately, in KZT).
        Returns None if rate-limited or unavailable; median 0 means no sales.
        """
        if time.time() < self._history_disabled_until:
            return None

        try:
            data = self._market_query("actions", "QueryPriceHistory", 753, hash_name, delay=1.0)
        except requests.exceptions.HTTPError as e:
            if getattr(e.response, "status_code", None) == 429:
                self._history_disabled_until = time.time() + HISTORY_RATE_LIMIT_COOLDOWN
                print("  [pricehistory] rate limited; pausing market pricing for 10m")
            return None
        except Exception:
            return None

        if isinstance(data, dict) and int(data.get("eResult") or 1) in MARKET_RATE_LIMIT_ERESULTS:
            self._history_disabled_until = time.time() + HISTORY_RATE_LIMIT_COOLDOWN
            print("  [pricehistory] rate limited; pausing market pricing for 10m")
            return None
        if not isinstance(data, dict) or not isinstance(data.get("prices"), list):
            return None
        currency = data.get("ecurrency")
        if currency is not None and int(currency) != STEAM_CURRENCY_ID:
            print(f"  [pricehistory] got currency {currency}, expected {STEAM_CURRENCY_ID}; ignoring")
            return None

        now = time.time()
        sales_cutoff = now - 30 * 86400
        graph_cutoff = now - history_days * 86400
        recent = []
        daily = {}
        for point in data["prices"]:
            try:
                ts = float(point.get("time") or 0)
                price = float(point.get("price_median") or 0)
                volume = int(point.get("purchases") or 0)
            except (AttributeError, TypeError, ValueError):
                continue
            if volume <= 0 or price < MIN_MARKET_PRICE_KZT:
                continue
            if ts >= sales_cutoff:
                recent.append((price, volume))
            if include_points and ts >= graph_cutoff:
                day = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).date().isoformat()
                bucket = daily.setdefault(day, [0.0, 0])
                bucket[0] += price * volume
                bucket[1] += volume

        # No recent sales at all means the card is illiquid: median stays 0.
        result = {"median_price": 0, "volume_30d": 0, "has_history": True, "source": "history 30d"}
        if recent:
            total_volume = sum(vol for _, vol in recent)
            result["median_price"] = round(self._weighted_median(recent, total_volume), 4)
            result["volume_30d"] = total_volume
        if include_points:
            result["history"] = [
                {"date": day, "price": round(total / volume, 4), "volume": volume}
                for day, (total, volume) in sorted(daily.items())
            ]
        return result

    def _get_card_price_overview(self, hash_name: str, require_liquid: bool = True) -> dict | None:
        """Fetch current KZT price; optionally require enough volume for ROI."""
        if time.time() < self._overview_disabled_until:
            return None

        try:
            url = "https://steamcommunity.com/market/priceoverview/"
            params = {"appid": 753, "market_hash_name": hash_name, "currency": STEAM_CURRENCY_ID}
            r = self._get(url, params=params, retries=1, delay=0.35, rate_limit_wait=False)
            data = r.json()

            if not data.get("success"):
                return None

            volume = self._parse_volume(data.get("volume"))
            if require_liquid and volume < MIN_SALES_30D:
                return None

            median_price = self._parse_kzt_market_price(data.get("median_price"))
            lowest_price = self._parse_kzt_market_price(data.get("lowest_price"))
            price = median_price or lowest_price
            if price is None:
                return None

            return {
                "median_price": round(price, 4),
                "lowest_price": round(float(lowest_price or price), 4),
                "volume_30d":   volume,
                "has_history":  False,
                "source":       "overview",
            }
        except requests.exceptions.HTTPError as e:
            if getattr(e.response, "status_code", None) == 429:
                self._overview_disabled_until = time.time() + HISTORY_RATE_LIMIT_COOLDOWN
                print("  [priceoverview] rate limited; skipping market fallback for 10m")
            return None
        except Exception:
            return None

    def _parse_volume(self, value) -> int:
        text = str(value or "").replace(",", "").replace(" ", "")
        try:
            return int(text)
        except ValueError:
            return 0

    def _weighted_median(self, price_volume: list[tuple[float, int]], total_volume: int) -> float:
        midpoint = total_volume / 2
        cumulative = 0
        for price, volume in sorted(price_volume, key=lambda item: item[0]):
            cumulative += volume
            if cumulative >= midpoint:
                return price
        return price_volume[-1][0]

    def calc_roi(self, price, card_count, avg_price):
        if price <= 0 or card_count == 0:
            return {"drops": 0, "card_income": 0, "roi": 0}
        drops = -(-card_count // 2)
        income = round(drops * market_net_proceeds(avg_price), 4)
        return {"drops": drops, "card_income": income, "roi": round(income / price * 100, 1)}

    def calc_instant_roi(self, price, card_count, instant_price):
        """ROI when every drop is sold to buy orders at once; None when that price is unknown."""
        if float(instant_price or 0) <= 0:
            return None
        return self.calc_roi(price, card_count, float(instant_price))["roi"]

    def _extract_appid(self, logo_url):
        m = re.search(r"/apps/(\d+)/", logo_url or "")
        return int(m.group(1)) if m else None

    def _extract_appid_from_text(self, text: str):
        text = (text or "").strip()
        if text.isdigit():
            return int(text)
        m = re.search(r"store\.steampowered\.com/app/(\d+)|/app/(\d+)", text)
        if not m:
            return None
        return int(m.group(1) or m.group(2))

    def _normalize_lookup_text(self, value: str) -> str:
        value = BeautifulSoup(value or "", "html.parser").get_text()
        value = value.replace("_", " ")
        value = re.sub(r"[^\w\s]+", " ", value.casefold(), flags=re.UNICODE)
        return " ".join(value.split())

    def _lookup_query_variants(self, query: str) -> list[str]:
        variants = []
        for value in (
            query,
            re.sub(r"[^\w\s]+", " ", query, flags=re.UNICODE),
            query.replace("_", " "),
        ):
            value = " ".join(value.split())
            if value and value not in variants:
                variants.append(value)
        return variants

    def _pick_best_search_match(self, query: str, items: list[dict]) -> dict | None:
        if not items:
            return None

        normalized_query = self._normalize_lookup_text(query)
        for item in items:
            if self._normalize_lookup_text(item.get("name", "")) == normalized_query:
                return item

        query_words = set(normalized_query.split())
        if not query_words:
            return items[0]

        def score(item):
            words = set(self._normalize_lookup_text(item.get("name", "")).split())
            return len(query_words & words)

        return max(items, key=score)

    def _store_search_api_candidates(self, term: str) -> list[dict]:
        url = "https://store.steampowered.com/api/storesearch/"
        params = {"term": term, "cc": STEAM_COUNTRY_CODE, "l": "en"}
        r = self._get(url, params=params, delay=0.5)
        return [
            item for item in r.json().get("items", [])
            if item.get("type") == "app" and item.get("id")
        ]

    def _store_search_results_candidates(self, term: str) -> list[dict]:
        url = "https://store.steampowered.com/search/results/"
        params = {
            "term": term,
            "json": 1,
            "count": 25,
            "cc": STEAM_COUNTRY_CODE,
            "l": "en",
        }
        r = self._get(url, params=params, delay=0.5)
        candidates = []
        for item in r.json().get("items", []):
            appid = item.get("id") or self._extract_appid(item.get("logo", ""))
            name = BeautifulSoup(item.get("name", ""), "html.parser").get_text().strip()
            if appid and name:
                candidates.append({"id": int(appid), "name": name})
        return candidates

    def find_game_by_query(self, query: str) -> dict | None:
        """
        Resolve a pasted Steam app URL/appid or game title to an appid + name.
        This uses the public Steam store search and does not require the game to
        be present in the local cache.
        """
        query = (query or "").strip()
        if not query:
            return None

        appid = self._extract_appid_from_text(query)
        if appid:
            return {"appid": appid, "name": self._get_app_name(appid)}

        try:
            items = []
            for term in self._lookup_query_variants(query):
                items = self._store_search_api_candidates(term)
                if items:
                    break
            if not items:
                for term in self._lookup_query_variants(query):
                    items = self._store_search_results_candidates(term)
                    if items:
                        break
            if not items:
                return None

            item = self._pick_best_search_match(query, items)
            if not item:
                return None
            name = BeautifulSoup(item.get("name", ""), "html.parser").get_text().strip()
            return {"appid": int(item["id"]), "name": name}
        except requests.exceptions.RequestException as e:
            print(f"  [lookup] Steam unavailable for query={query!r}: {e}")
            raise SteamLookupUnavailable from e
        except Exception as e:
            print(f"  [lookup] query={query!r} error: {e}")
            raise SteamLookupUnavailable from e

    def lookup_game_roi(self, query: str) -> dict:
        try:
            game = self.find_game_by_query(query)
        except SteamLookupUnavailable:
            return {
                "ok": False,
                "code": "steam_unavailable",
                "message": "Steam сейчас не ответил на поиск. Игра может существовать, попробуйте appid или ссылку позже.",
            }
        if not game:
            return {
                "ok": False,
                "code": "not_found",
                "message": "Игра не найдена в Steam.",
            }

        appid = game["appid"]
        name = game["name"]
        price, discount = self._get_price_kzt(appid)
        cd = self._get_card_data(appid)
        nsfw = self._get_nsfw_status(appid, name)
        roi = self.calc_roi(price, cd["card_count"], cd["avg_card_price"])

        item = {
            "appid": appid,
            "name": name,
            "type": "game",
            "price": price,
            "discount": discount,
            "card_count": cd["card_count"],
            "avg_card_price": cd["avg_card_price"],
            "avg_volume": cd.get("avg_volume", 0),
            "liquid": cd.get("liquid", False),
            "drops": roi["drops"],
            "card_income": roi["card_income"],
            "roi": roi["roi"],
            "instant_card_price": cd.get("instant_card_price", 0),
            "instant_roi": self.calc_instant_roi(price, cd["card_count"], cd.get("instant_card_price")),
            "nsfw": nsfw["nsfw"],
            "nsfw_reason": nsfw["nsfw_reason"],
            "url": f"https://store.steampowered.com/app/{appid}/",
            "image": f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/header.jpg",
        }

        if price <= 0:
            message = "Цена недоступна или игра бесплатная, ROI нельзя посчитать корректно."
        elif cd.get("pricing_status") in ("rate_limited", "error"):
            message = "Steam Market сейчас не отдал цены карточек (лимит запросов или сбой), ROI не посчитан. Попробуйте позже."
        elif cd["card_count"] == 0:
            message = "Карточки Steam для этой игры не найдены, ROI = 0%."
        elif cd["avg_card_price"] <= 0:
            message = "Карточки найдены, но продаж слишком мало для безопасного ROI, поэтому доход не засчитан."
        elif not cd.get("liquid", False):
            message = "ROI рассчитан по немногим продажам или запросам на покупку карточек: ликвидность низкая, продать по этой цене может быть трудно."
        else:
            message = "ROI рассчитан по текущей цене игры и последним продажам карточек."

        return {"ok": True, "item": item, "message": message}

    def enrich_game(self, appid: int, name: str) -> dict | None:
        """Full pipeline for one game: price + cards + ROI."""
        price, discount = self._get_price_kzt(appid)
        if price <= 0:
            return None
        cd = self._get_card_data(appid)
        if cd["card_count"] == 0:
            return None
        nsfw = self._get_nsfw_status(appid, name)
        roi = self.calc_roi(price, cd["card_count"], cd["avg_card_price"])
        return {
            "appid": appid, "name": name, "type": "game",
            "price": price, "discount": discount,
            "card_count": cd["card_count"], "avg_card_price": cd["avg_card_price"],
            "avg_volume": cd.get("avg_volume", 0), "liquid": cd.get("liquid", False),
            "drops": roi["drops"], "card_income": roi["card_income"], "roi": roi["roi"],
            "nsfw": nsfw["nsfw"], "nsfw_reason": nsfw["nsfw_reason"],
            "url": f"https://store.steampowered.com/app/{appid}/",
            "image": f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/header.jpg",
        }

    def get_all_game_appids(self, page_start: int, count: int = 100) -> list:
        """
        Fetch a page of appids from Steam search (all games with trading cards,
        sorted by price ascending, includes mature content).
        Returns list of (appid, name) tuples.
        """
        url = "https://store.steampowered.com/search/results/"
        params = {
            "category1": 998,
            "category2": 29,
            "json": 1,
            "count": count,
            "start": page_start,
            "sort_by": "Price_ASC",
            "mature_content": 1,
            "cc": STEAM_COUNTRY_CODE,
            "l": "en",
        }
        try:
            r = self._get(url, params=params, delay=0.5)
            items = r.json().get("items", [])
            result = []
            for item in items:
                appid = self._extract_appid(item.get("logo", ""))
                if appid:
                    name = BeautifulSoup(item.get("name", ""), "html.parser").get_text().strip()
                    result.append((appid, name))
            return result
        except Exception as e:
            print(f"  [search page {page_start}] error: {e}")
            return []

    # ---- Bundle scraping ----

    def get_bundle_ids_from_page(self, page=0) -> list:
        """Get bundle IDs from Steam bundles browse page."""
        try:
            url = "https://store.steampowered.com/bundles/"
            params = {"tab": "TopSellers", "start": page * 20, "count": 20, "cc": STEAM_COUNTRY_CODE, "l": "en"}
            r = self._get(url, params=params, delay=1)
            ids = list(dict.fromkeys(re.findall(r'/bundle/(\d+)/', r.text)))
            return [int(i) for i in ids]
        except Exception as e:
            print(f"  [bundle page {page}] error: {e}")
            return []

    def process_bundle(self, bundle_id: int) -> dict | None:
        url = f"https://store.steampowered.com/bundle/{bundle_id}/"
        try:
            r = self._get(url, params={"cc": STEAM_COUNTRY_CODE, "l": "en"}, delay=1)
            html = r.text
            soup = BeautifulSoup(html, "html.parser")

            name_el = (soup.select_one("h2.pageheader")
                       or soup.select_one(".bundle_name")
                       or soup.select_one(".page_title_area h2"))
            name = name_el.get_text(strip=True) if name_el else f"Bundle {bundle_id}"

            price_kzt = self._extract_bundle_price(html, soup)
            if price_kzt <= 0:
                return None

            appids = [int(a) for a in dict.fromkeys(re.findall(r'data-ds-appid="(\d+)"', html))]
            if not appids:
                appids = [int(m) for m in dict.fromkeys(re.findall(r'/app/(\d+)/', html))]

            discount = self._extract_bundle_discount(html)
            total_cards, total_income, game_count = 0, 0.0, 0
            game_details = []
            bundle_nsfw_reasons = []

            for appid in appids[:15]:
                cd = self._get_card_data(appid)
                g_name = self._get_app_name(appid)
                nsfw = self._nsfw_status_from_text([g_name])
                has = cd["card_count"] > 0
                drops = -(-cd["card_count"] // 2) if has else 0
                income = round(drops * market_net_proceeds(cd["avg_card_price"]), 4) if has else 0
                game_details.append({
                    "appid": appid, "name": g_name,
                    "card_count": cd["card_count"], "avg_card_price": cd["avg_card_price"],
                    "avg_volume": cd.get("avg_volume", 0), "liquid": cd.get("liquid", False),
                    "drops": drops, "card_income": income, "roi": 0,
                    "nsfw": nsfw["nsfw"], "nsfw_reason": nsfw["nsfw_reason"],
                    "url": f"https://store.steampowered.com/app/{appid}/",
                    "image": f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/header.jpg",
                })
                if nsfw["nsfw_reason"]:
                    bundle_nsfw_reasons.extend(nsfw["nsfw_reason"].split(", "))
                if has:
                    total_cards += cd["card_count"]
                    total_income += income
                    game_count += 1

            roi = round(total_income / price_kzt * 100, 1) if total_income > 0 else 0
            return {
                "appid": bundle_id, "name": name, "type": "bundle",
                "price": price_kzt, "discount": discount,
                "card_count": total_cards,
                "avg_card_price": round(total_income / total_cards, 4) if total_cards else 0,
                "drops": total_cards // 2,
                "card_income": round(total_income, 4),
                "roi": roi, "url": url,
                "image": f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appids[0]}/header.jpg" if appids else "",
                "game_count": game_count, "games": game_details,
                "nsfw": bool(bundle_nsfw_reasons),
                "nsfw_reason": ", ".join(dict.fromkeys(bundle_nsfw_reasons)),
            }
        except Exception as e:
            print(f"  [bundle {bundle_id}] error: {e}")
            return None

    def _extract_bundle_price(self, html, soup):
        m = re.search(r'"final_price"\s*:\s*(\d+)', html)
        if m:
            return round(self._minor_to_amount(int(m.group(1))), 2)
        for sel in [".checkout_total_price", ".bundle_final_price",
                    ".discount_final_price", ".game_purchase_price"]:
            el = soup.select_one(sel)
            if el:
                price = self._parse_price_amount(el.get_text())
                if price is not None:
                    return round(price, 2)
        m2 = re.search(r'([\d\s.,]+)\s*(?:&#8376;|\u20b8)', html)
        if m2:
            price = self._parse_price_amount(m2.group(1))
            if price is not None:
                return round(price, 2)
        return 0.0

    def _extract_bundle_discount(self, html):
        m = re.search(r'"discount_percent"\s*:\s*(\d+)', html)
        return int(m.group(1)) if m else 0

    def _get_app_name(self, appid):
        try:
            r = self._get("https://store.steampowered.com/api/appdetails",
                          {"appids": appid, "filters": "basic", "cc": STEAM_COUNTRY_CODE, "l": "en"}, delay=0.4)
            d = r.json().get(str(appid), {}).get("data", {})
            return d.get("name", f"App {appid}") if isinstance(d, dict) else f"App {appid}"
        except Exception:
            return f"App {appid}"

    # kept for compatibility
    def fetch_sale_games(self, max_games=80):
        return self.fetch_cheap_games(max_games)

    def fetch_cheap_games(self, max_games=80):
        results, seen = [], set()
        fetched = 0
        while fetched < max_games:
            batch = self.get_all_game_appids(fetched, 50)
            if not batch:
                break
            for appid, name in batch:
                if appid in seen:
                    continue
                seen.add(appid)
                item = self.enrich_game(appid, name)
                if item:
                    results.append(item)
            fetched += 50
        return results

    def fetch_bundles(self, max_bundles=15):
        bundle_ids = []
        for page in range(3):
            ids = self.get_bundle_ids_from_page(page)
            for bid in ids:
                if bid not in bundle_ids:
                    bundle_ids.append(bid)
            if len(bundle_ids) >= max_bundles:
                break
        bundle_ids = bundle_ids[:max_bundles]
        results = []
        for bid in bundle_ids:
            r = self.process_bundle(bid)
            if r:
                results.append(r)
        return results

import requests
import time
import re
import threading
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
STEAM_MARKET_FEE = 0.87


class SteamScraper:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(HEADERS)

    def _get(self, url, params=None, retries=3, delay=1.0):
        for i in range(retries):
            try:
                r = self.session.get(url, params=params, timeout=10)
                r.raise_for_status()
                time.sleep(delay)
                return r
            except requests.exceptions.HTTPError as e:
                if r.status_code == 429:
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

    def _get_price_usd(self, appid: int):
        try:
            url = "https://store.steampowered.com/api/appdetails"
            params = {"appids": appid, "filters": "price_overview", "cc": "us", "l": "en"}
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
            return round(price.get("final", 0) / 100, 2), price.get("discount_percent", 0)
        except Exception:
            return 0.0, 0

    def _get_card_data(self, appid: int) -> dict:
        """
        Get card count and REAL market prices based on 30-day sales history.
        Uses pricehistory endpoint per card to get median traded price and volume.
        Falls back to sell_price only when history is unavailable.
        Filters out cards with suspiciously low volume (< MIN_SALES_30D).
        """
        MIN_SALES_30D = 5   # ignore cards with fewer than 5 sales in 30 days

        try:
            # Step 1: get list of normal (non-foil) cards for this appid
            url = "https://steamcommunity.com/market/search/render/"
            params = {
                "appid": 753,
                "category_753_Game[]": f"tag_app_{appid}",
                "category_753_item_class[]": "tag_item_class_2",
                "count": 100,
                "search_descriptions": 0,
                "sort_column": "name",
                "sort_dir": "asc",
                "norender": 1,
            }
            r = self._get(url, params=params, delay=1.0)
            results = r.json().get("results", [])
            normal = [i for i in results if "foil" not in i.get("name", "").lower()] or results
            if not normal:
                return {"card_count": 0, "avg_card_price": 0, "avg_volume": 0, "liquid": False}

            card_count = len(normal)

            # Step 2: for each card fetch 30-day price history
            card_stats = []
            for card in normal:
                hash_name = card.get("hash_name", "")
                if not hash_name:
                    continue
                stat = self._get_card_history(hash_name)
                if stat:
                    card_stats.append(stat)
                else:
                    # fallback to listing price if history unavailable
                    lp = card.get("sell_price", 0)
                    if lp > 0:
                        card_stats.append({
                            "median_price": lp / 100,
                            "volume_30d": 0,
                            "has_history": False,
                        })

            if not card_stats:
                return {"card_count": card_count, "avg_card_price": 0, "avg_volume": 0, "liquid": False}

            # Step 3: filter out illiquid cards (manipulated listings)
            liquid = [s for s in card_stats if s["volume_30d"] >= MIN_SALES_30D]
            use_stats = liquid if liquid else card_stats  # fallback if all low-volume

            avg_price  = round(sum(s["median_price"] for s in use_stats) / len(use_stats), 4)
            avg_volume = round(sum(s["volume_30d"] for s in card_stats) / len(card_stats), 1)
            is_liquid  = len(liquid) >= card_count * 0.5  # at least half the set trades regularly

            return {
                "card_count":     card_count,
                "avg_card_price": avg_price,
                "avg_volume":     avg_volume,   # avg sales/30d per card
                "liquid":         is_liquid,    # True = cards actually sell
            }
        except Exception as e:
            print(f"  [cards] appid={appid} error: {e}")
            return {"card_count": 0, "avg_card_price": 0, "avg_volume": 0, "liquid": False}

    def _get_card_history(self, hash_name: str) -> dict | None:
        """
        Fetch 30-day median price and sales volume for one card using
        Steam Market price history endpoint.
        Returns None if rate-limited or unavailable.
        """
        try:
            url = "https://steamcommunity.com/market/pricehistory/"
            params = {"appid": 753, "market_hash_name": hash_name}
            r = self._get(url, params=params, delay=0.6)
            data = r.json()

            if not data.get("success") or not data.get("prices"):
                return None

            prices = data["prices"]  # list of [date_str, price, volume_str]

            # Filter to last 30 days
            import datetime
            cutoff = datetime.datetime.now() - datetime.timedelta(days=30)
            recent = []
            for entry in prices:
                try:
                    # Date format: "Apr 23 2026 01: +0"
                    date_str = entry[0][:11].strip()
                    dt = datetime.datetime.strptime(date_str, "%b %d %Y")
                    if dt >= cutoff:
                        recent.append((float(entry[1]), int(entry[2])))
                except Exception:
                    continue

            if not recent:
                # No recent sales at all — truly illiquid
                return {"median_price": 0, "volume_30d": 0, "has_history": True}

            # Weighted median: repeat price by volume
            all_sales = []
            total_volume = 0
            for price, vol in recent:
                all_sales.extend([price] * vol)
                total_volume += vol

            all_sales.sort()
            n = len(all_sales)
            median = all_sales[n // 2] if n % 2 else (all_sales[n//2-1] + all_sales[n//2]) / 2

            return {
                "median_price": round(median, 4),
                "volume_30d":   total_volume,
                "has_history":  True,
            }
        except Exception:
            return None

    def calc_roi(self, price, card_count, avg_price):
        if price <= 0 or card_count == 0:
            return {"drops": 0, "card_income": 0, "roi": 0}
        drops = -(-card_count // 2)
        income = round(drops * avg_price * STEAM_MARKET_FEE, 4)
        return {"drops": drops, "card_income": income, "roi": round(income / price * 100, 1)}

    def _extract_appid(self, logo_url):
        m = re.search(r"/apps/(\d+)/", logo_url or "")
        return int(m.group(1)) if m else None

    def enrich_game(self, appid: int, name: str) -> dict | None:
        """Full pipeline for one game: price + cards + ROI."""
        price, discount = self._get_price_usd(appid)
        if price <= 0:
            return None
        cd = self._get_card_data(appid)
        if cd["card_count"] == 0:
            return None
        roi = self.calc_roi(price, cd["card_count"], cd["avg_card_price"])
        return {
            "appid": appid, "name": name, "type": "game",
            "price": price, "discount": discount,
            "card_count": cd["card_count"], "avg_card_price": cd["avg_card_price"],
            "drops": roi["drops"], "card_income": roi["card_income"], "roi": roi["roi"],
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
            params = {"tab": "TopSellers", "start": page * 20, "count": 20}
            r = self._get(url, params=params, delay=1)
            ids = list(dict.fromkeys(re.findall(r'/bundle/(\d+)/', r.text)))
            return [int(i) for i in ids]
        except Exception as e:
            print(f"  [bundle page {page}] error: {e}")
            return []

    def process_bundle(self, bundle_id: int) -> dict | None:
        url = f"https://store.steampowered.com/bundle/{bundle_id}/"
        try:
            r = self._get(url, delay=1)
            html = r.text
            soup = BeautifulSoup(html, "html.parser")

            name_el = (soup.select_one("h2.pageheader")
                       or soup.select_one(".bundle_name")
                       or soup.select_one(".page_title_area h2"))
            name = name_el.get_text(strip=True) if name_el else f"Bundle {bundle_id}"

            price_usd = self._extract_bundle_price(html, soup)
            if price_usd <= 0:
                return None

            appids = [int(a) for a in dict.fromkeys(re.findall(r'data-ds-appid="(\d+)"', html))]
            if not appids:
                appids = [int(m) for m in dict.fromkeys(re.findall(r'/app/(\d+)/', html))]

            discount = self._extract_bundle_discount(html)
            total_cards, total_income, game_count = 0, 0.0, 0
            game_details = []

            for appid in appids[:15]:
                cd = self._get_card_data(appid)
                g_name = self._get_app_name(appid)
                has = cd["card_count"] > 0
                drops = -(-cd["card_count"] // 2) if has else 0
                income = round(drops * cd["avg_card_price"] * STEAM_MARKET_FEE, 4) if has else 0
                game_details.append({
                    "appid": appid, "name": g_name,
                    "card_count": cd["card_count"], "avg_card_price": cd["avg_card_price"],
                    "drops": drops, "card_income": income, "roi": 0,
                    "url": f"https://store.steampowered.com/app/{appid}/",
                    "image": f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/header.jpg",
                })
                if has:
                    total_cards += cd["card_count"]
                    total_income += income
                    game_count += 1

            roi = round(total_income / price_usd * 100, 1) if total_income > 0 else 0
            return {
                "appid": bundle_id, "name": name, "type": "bundle",
                "price": price_usd, "discount": discount,
                "card_count": total_cards,
                "avg_card_price": round(total_income / total_cards, 4) if total_cards else 0,
                "drops": total_cards // 2,
                "card_income": round(total_income, 4),
                "roi": roi, "url": url,
                "image": f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appids[0]}/header.jpg" if appids else "",
                "game_count": game_count, "games": game_details,
            }
        except Exception as e:
            print(f"  [bundle {bundle_id}] error: {e}")
            return None

    def _extract_bundle_price(self, html, soup):
        m = re.search(r'"final_price"\s*:\s*(\d+)', html)
        if m:
            return round(int(m.group(1)) / 100, 2)
        for sel in [".checkout_total_price", ".bundle_final_price",
                    ".discount_final_price", ".game_purchase_price"]:
            el = soup.select_one(sel)
            if el:
                nums = re.findall(r"[\d]+[.,][\d]{2}", el.get_text())
                if nums:
                    return float(nums[0].replace(",", "."))
        m2 = re.search(r'\$\s*([\d]+\.[\d]{2})', html)
        return float(m2.group(1)) if m2 else 0.0

    def _extract_bundle_discount(self, html):
        m = re.search(r'"discount_percent"\s*:\s*(\d+)', html)
        return int(m.group(1)) if m else 0

    def _get_app_name(self, appid):
        try:
            r = self._get("https://store.steampowered.com/api/appdetails",
                          {"appids": appid, "filters": "basic", "cc": "us"}, delay=0.4)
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

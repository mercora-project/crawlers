import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from curl_cffi import requests

from common.tools import (
    canonicalize_url,
    clean_title,
    extract_model_and_mpn,
    normalize_brand,
    normalize_specs,
    parse_price,
)

logger = logging.getLogger("NoonClient")


class NoonClient:
    def __init__(
        self,
        user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        impersonate: str = "chrome120",
        timeout: int = 15,
        proxy: Optional[str] = None,
    ):
        self.user_agent = user_agent
        self.impersonate = impersonate
        self.timeout = timeout
        self.proxy = proxy
        self.session = requests.Session()

    def request_get(self, url: str, headers: Optional[Dict[str, str]] = None) -> Optional[requests.Response]:
        req_headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if headers:
            req_headers.update(headers)

        proxies = {"all": self.proxy} if self.proxy else {"all": None}

        for attempt in range(1, 4):
            try:
                response = self.session.get(
                    url,
                    headers=req_headers,
                    impersonate=self.impersonate,
                    proxies=proxies,
                    timeout=self.timeout,
                )
                return response
            except Exception as e:
                logger.warning("Attempt %d failed for %s: %s", attempt, url, e)
                time.sleep(attempt * 1.5)
        return None

    def fetch_category_items(
        self,
        country: Dict[str, Any],
        category: Dict[str, Any],
        category_path: str,
        search_query: str,
        page: int,
        items_per_page: int = 50,
    ) -> List[Dict[str, Any]]:
        c_prefix = country["prefix"]
        c_code = country["code"]
        c_currency = country["currency"]
        store_id = country.get("store_id")

        html_url = f"https://www.noon.com/{c_prefix}/{category_path}/?page={page}"
        resp = self.request_get(html_url)

        items: List[Dict[str, Any]] = []

        if resp and resp.status_code == 200:
            items = self.extract_products_from_html(resp.text, country, category)

        if len(items) < 5 or (resp and resp.status_code == 403):
            api_items = self.fetch_via_catalog_api(country, category, search_query, page, items_per_page)
            if len(api_items) > len(items):
                items = api_items

        return items

    def extract_products_from_html(
        self,
        html: str,
        country: Dict[str, Any],
        category: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        c_prefix = country["prefix"]
        c_code = country["code"]
        c_currency = country["currency"]
        store_id = country.get("store_id")

        products_map: Dict[str, Dict[str, Any]] = {}

        ld_jsons = re.findall(r'<script[^>]*type=[\"\']application/ld\+json[\"\'][^>]*>(.*?)</script>', html, re.DOTALL)
        for s in ld_jsons:
            try:
                data = json.loads(s)
                if isinstance(data, dict) and data.get("@type") == "ItemList":
                    for elem in data.get("itemListElement", []):
                        raw_url = elem.get("url", "")
                        name = elem.get("name")
                        sku_match = re.search(r"/([A-Za-z0-9]+)/p/?", raw_url)
                        if sku_match:
                            sku = sku_match.group(1)
                            clean_url = raw_url.split("?")[0]
                            if not clean_url.endswith("/"):
                                clean_url += "/"
                            products_map[sku] = {
                                "sku": sku,
                                "url": clean_url,
                                "title": name,
                                "is_buyable": elem.get("isBuyable", True),
                                "price": None,
                                "sale_price": None,
                                "brand": None,
                            }
            except Exception:
                pass

        pattern = rf'href=[\"\'](/{c_prefix}/([^\"\'?#/]+)/([A-Za-z0-9]+)/p/?[^\"\' ]*)[\"\']'
        for path, slug, sku in re.findall(pattern, html):
            if sku not in products_map:
                clean_url = f"https://www.noon.com/{c_prefix}/{slug}/{sku}/p/"
                products_map[sku] = {
                    "sku": sku,
                    "url": clean_url,
                    "title": slug.replace("-", " ").title(),
                    "is_buyable": True,
                    "price": None,
                    "sale_price": None,
                    "brand": None,
                }

        results = []
        utc_now = datetime.now(timezone.utc).isoformat()
        for sku, p in products_map.items():
            results.append({
                "sku": sku,
                "url": p["url"],
                "title": p.get("title"),
                "brand": p.get("brand"),
                "price": p.get("price"),
                "sale_price": p.get("sale_price"),
                "is_buyable": p.get("is_buyable", True),
                "category_id": category["id"],
                "category_name": category["name"],
                "country_code": c_code,
                "country_prefix": c_prefix,
                "currency": c_currency,
                "store_id": store_id,
                "discovered_at_utc": utc_now,
            })
        return results

    def fetch_via_catalog_api(
        self,
        country: Dict[str, Any],
        category: Dict[str, Any],
        search_query: str,
        page: int,
        items_per_page: int = 50,
    ) -> List[Dict[str, Any]]:
        c_prefix = country["prefix"]
        c_code = country["code"]
        c_locale = country["locale"]
        c_currency = country["currency"]
        store_id = country.get("store_id")

        headers = {
            "X-Platform": "web",
            "X-Locale": c_locale,
            "Accept": "application/json",
        }

        api_url = f"https://www.noon.com/_svc/catalog/api/v3/u/search?q={search_query}&limit={items_per_page}&page={page}"
        resp = self.request_get(api_url, headers=headers)
        if not resp or resp.status_code != 200:
            return []

        try:
            data = resp.json()
        except Exception:
            return []

        hits = data.get("hits", [])
        results = []
        utc_now = datetime.now(timezone.utc).isoformat()

        for h in hits:
            sku = h.get("sku") or h.get("catalog_sku")
            if not sku:
                continue

            slug = h.get("url") or h.get("pdp_url", "").strip("/").split("/")[0] or "product"
            pdp_clean_url = f"https://www.noon.com/{c_prefix}/{slug}/{sku}/p/"

            results.append({
                "sku": sku,
                "url": pdp_clean_url,
                "title": h.get("name") or h.get("product_title"),
                "brand": h.get("brand"),
                "price": h.get("price"),
                "sale_price": h.get("sale_price"),
                "is_buyable": h.get("is_buyable", True),
                "category_id": category["id"],
                "category_name": category["name"],
                "country_code": c_code,
                "country_prefix": c_prefix,
                "currency": c_currency,
                "store_id": store_id,
                "discovered_at_utc": utc_now,
            })
        return results

    def extract_subcategories(
        self,
        country: Dict[str, Any],
        category_path: str,
        only_leaves: bool = True,
    ) -> List[str]:
        c_prefix = country.get("prefix", "uae-en")
        clean_root = category_path.strip("/")
        url = f"https://www.noon.com/{c_prefix}/{clean_root}/"
        resp = self.request_get(url)
        if not resp or resp.status_code != 200:
            return []

        pattern = rf'href=[\"\'](/{c_prefix}/{re.escape(clean_root)}/([^\"\'?#]+))[\"\']'
        raw_matches = re.findall(pattern, resp.text)
        subpaths = set()
        for full_url, subpath in raw_matches:
            clean_sub = subpath.split("?")[0].split("#")[0].strip("/")
            if not clean_sub:
                continue
            # Exclude product URLs (which contain /p/ or end with SKU /p)
            if "/p" in clean_sub or "/p/" in full_url or re.search(r"/[A-Za-z0-9]{8,}/p", full_url):
                continue
            subpaths.add(f"{clean_root}/{clean_sub}")

        if not subpaths:
            return []

        if only_leaves:
            sorted_paths = sorted(subpaths)
            leaves = [
                p
                for p in sorted_paths
                if not any(other != p and other.startswith(p + "/") for other in sorted_paths)
            ]
            return leaves

        return sorted(list(subpaths))

    def fetch_product_detail(
        self,
        sku: str,
        country: Dict[str, Any],
        url: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        c_prefix = country.get("prefix", "uae-en")
        c_locale = country.get("locale", "en-ae")

        headers = {
            "X-Platform": "web",
            "X-Locale": c_locale,
            "Accept": "application/json",
        }

        api_url = f"https://www.noon.com/_svc/catalog/api/v1/product/{sku}"
        resp = self.request_get(api_url, headers=headers)

        if resp and resp.status_code == 200:
            try:
                data = resp.json()
                return self._parse_api_product(data, country=country, sku=sku, url=url)
            except Exception as e:
                logger.warning("Error parsing product API JSON for %s: %s", sku, e)

        # Fallback to HTML if API is blocked or returns 404/403
        target_url = url or f"https://www.noon.com/{c_prefix}/product/{sku}/p/"
        html_resp = self.request_get(target_url)
        if html_resp and html_resp.status_code == 200:
            return self._parse_html_product(html_resp.text, country=country, sku=sku, url=target_url)

        return None

    def _parse_api_product(
        self,
        data: Dict[str, Any],
        country: Dict[str, Any],
        sku: str,
        url: Optional[str] = None,
    ) -> Dict[str, Any]:
        prod = data.get("product", {})
        c_prefix = country.get("prefix", "uae-en")
        c_code = country.get("code", "ae")
        c_currency = country.get("currency", "AED")
        store_id = country.get("store_id")

        raw_title = prod.get("product_title") or prod.get("name") or ""
        title = clean_title(raw_title)
        brand = normalize_brand(prod.get("brand"))

        raw_specs = {}
        for s in prod.get("specifications", []):
            name = s.get("name")
            val = s.get("value")
            if name and val:
                raw_specs[name] = val
        specs_dict = normalize_specs(raw_specs)

        # 1. Category Breadcrumb Path
        raw_crumbs = prod.get("breadcrumbs") or []
        breadcrumbs = [b.get("name") for b in raw_crumbs if b.get("name") and b.get("name") != "Home"]
        category_path = " > ".join(breadcrumbs) if breadcrumbs else (prod.get("category_code") or "")

        # 2. Model Number & MPN extraction
        model_number = extract_model_and_mpn(title, specs_dict)
        mpn = None
        raw_model = specs_dict.get("Model Number") or specs_dict.get("model_number")
        if raw_model and "," in raw_model:
            parts = [p.strip() for p in raw_model.split(",")]
            if not model_number:
                model_number = parts[0]
            mpn = parts[-1] if len(parts) > 1 else parts[0]
        elif raw_model and not model_number:
            model_number = raw_model.strip()

        # 3. Variant Dimensions
        variant_dims = {
            "color": specs_dict.get("Color") or specs_dict.get("Colour"),
            "storage": specs_dict.get("Internal Memory") or specs_dict.get("Storage Capacity"),
            "ram": specs_dict.get("RAM Size") or specs_dict.get("RAM"),
            "screen_size": specs_dict.get("Screen Size"),
        }
        variant_dimensions = {k: v for k, v in variant_dims.items() if v}

        # 4. Item Condition
        condition = specs_dict.get("Item Condition") or "New"

        # 5. Images, Feature Bullets, Family ID
        images = prod.get("image_urls")
        if not images and prod.get("image_keys"):
            images = [f"https://f.nooncdn.com/p/{k}.jpg" for k in prod.get("image_keys", [])]
        feature_bullets = prod.get("feature_bullets") or []
        family_id = prod.get("family_id") or prod.get("catalog_code")

        raw_attributes_envelope = {
            "category_path": category_path,
            "breadcrumbs": breadcrumbs,
            "model_number": model_number,
            "mpn": mpn,
            "model_name": specs_dict.get("Model Name") or specs_dict.get("model_name"),
            "condition": condition,
            "variant_dimensions": variant_dimensions,
            "images": images or [],
            "feature_bullets": feature_bullets,
            "family_id": family_id,
            "specs": specs_dict,
        }
        raw_attributes_json = json.dumps(raw_attributes_envelope, ensure_ascii=False)

        variants = prod.get("variants", [])
        offers = variants[0].get("offers", []) if variants else []

        current_price = None
        original_price = None
        seller_name = None
        in_stock = False
        express_delivery = False

        if offers:
            best_offer = offers[0]
            p = parse_price(best_offer.get("price"))
            sp = parse_price(best_offer.get("sale_price"))

            if sp is not None and sp > 0:
                current_price = sp
                original_price = p if (p is not None and p > current_price) else current_price
            elif p is not None:
                current_price = p
                original_price = current_price

            seller_name = best_offer.get("store_name")
            flags = best_offer.get("flags", [])
            express_delivery = "fbn" in flags or "express" in flags
            in_stock = best_offer.get("is_buyable", True) and (best_offer.get("stock", 1) > 0)
        else:
            in_stock = False

        p_rating = prod.get("product_rating", {}) or {}
        rating = p_rating.get("value")
        rating_count = p_rating.get("count")

        canonical = data.get("canonical_url", "")
        if url:
            pdp_url = canonicalize_url(url)
        elif canonical:
            pdp_clean = canonical if canonical.startswith("/") else f"/{canonical}"
            pdp_url = canonicalize_url(f"https://www.noon.com/{c_prefix}{pdp_clean}/")
        else:
            pdp_url = canonicalize_url(f"https://www.noon.com/{c_prefix}/p/{sku}/")

        utc_now = datetime.now(timezone.utc).isoformat()

        return {
            "sku": sku,
            "url": pdp_url,
            "title": title,
            "brand": brand,
            "model_number": model_number,
            "mpn": mpn,
            "category_path": category_path,
            "current_price": current_price,
            "original_price": original_price,
            "currency": c_currency,
            "country_code": c_code,
            "in_stock": in_stock,
            "seller_name": seller_name,
            "express_delivery": express_delivery,
            "rating": rating,
            "rating_count": rating_count,
            "images": images or [],
            "specifications": specs_dict,
            "store_id": store_id,
            "raw_attributes_json": raw_attributes_json,
            "scraped_at_utc": utc_now,
        }

    def _parse_html_product(
        self,
        html: str,
        country: Dict[str, Any],
        sku: str,
        url: str,
    ) -> Dict[str, Any]:
        c_code = country.get("code", "ae")
        c_currency = country.get("currency", "AED")
        store_id = country.get("store_id")

        title = ""
        brand = None
        current_price = None
        original_price = None
        in_stock = True
        seller_name = None
        images = []
        specs_dict = {}

        ld_jsons = re.findall(r'<script[^>]*type=[\"\']application/ld\+json[\"\'][^>]*>(.*?)</script>', html, re.DOTALL)
        for s in ld_jsons:
            try:
                d = json.loads(s)
                if isinstance(d, dict) and d.get("@type") == "Product":
                    title = d.get("name") or title
                    brand_info = d.get("brand")
                    if isinstance(brand_info, dict):
                        brand = brand_info.get("name")
                    elif isinstance(brand_info, str):
                        brand = brand_info

                    if "image" in d:
                        img = d["image"]
                        images = img if isinstance(img, list) else [img]

                    offer = d.get("offers")
                    if isinstance(offer, dict):
                        p = offer.get("price")
                        if p is not None:
                            current_price = float(p)
                            original_price = current_price
                        avail = offer.get("availability", "")
                        in_stock = "InStock" in avail
                        seller = offer.get("seller")
                        if isinstance(seller, dict):
                            seller_name = seller.get("name")
                    break
            except Exception:
                pass

        breadcrumbs = []
        category_path = ""
        for s in ld_jsons:
            try:
                d = json.loads(s)
                if isinstance(d, dict) and d.get("@type") == "BreadcrumbList":
                    items = d.get("itemListElement", [])
                    breadcrumbs = [it.get("item", {}).get("name") or it.get("name") for it in items if isinstance(it, dict)]
                    breadcrumbs = [b for b in breadcrumbs if b and b != "Home"]
                    category_path = " > ".join(breadcrumbs)
                    break
            except Exception:
                pass

        model_number = extract_model_and_mpn(title, specs_dict)

        raw_attributes_envelope = {
            "category_path": category_path,
            "breadcrumbs": breadcrumbs,
            "model_number": model_number,
            "mpn": None,
            "model_name": None,
            "condition": "New",
            "variant_dimensions": {},
            "images": images,
            "feature_bullets": [],
            "family_id": None,
            "specs": specs_dict,
        }

        utc_now = datetime.now(timezone.utc).isoformat()

        return {
            "sku": sku,
            "url": url,
            "title": title,
            "brand": brand,
            "model_number": model_number,
            "mpn": None,
            "category_path": category_path,
            "current_price": current_price,
            "original_price": original_price,
            "currency": c_currency,
            "country_code": c_code,
            "in_stock": in_stock,
            "seller_name": seller_name,
            "express_delivery": False,
            "rating": None,
            "rating_count": None,
            "images": images,
            "specifications": specs_dict,
            "store_id": store_id,
            "raw_attributes_json": json.dumps(raw_attributes_envelope, ensure_ascii=False),
            "scraped_at_utc": utc_now,
        }

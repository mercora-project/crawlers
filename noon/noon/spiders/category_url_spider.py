import logging
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode
import scrapy

from noon.items import DiscoveredUrlItem
from noon.parsers import parse_catalog_api_response, parse_subcategory_links

logger = logging.getLogger("CategoryUrlSpider")


def _parse_bool(val: Optional[str]) -> Optional[bool]:
    if val is None:
        return None
    return str(val).lower() in ("true", "1", "yes")


class CategoryUrlSpider(scrapy.Spider):
    name = "category_urls"
    allowed_domains = ["noon.com"]

    def __init__(
        self,
        countries: Optional[str] = None,
        categories: Optional[str] = None,
        max_pages: Optional[str] = None,
        subcategories: Optional[str] = None,
        save_to_redis: Optional[str] = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._countries_arg = countries
        self._categories_arg = categories
        self._max_pages_arg = int(max_pages) if max_pages is not None else None
        self._subcategories_arg = _parse_bool(subcategories)
        self.save_to_redis = _parse_bool(save_to_redis)

        self.max_pages = 100
        self.items_per_page = 50
        self.max_consecutive_empty_pages = 2
        self.crawl_subcategories = True
        self.target_countries: List[Dict[str, Any]] = []
        self.target_categories: List[Dict[str, Any]] = []
        self.discovered_keys = set()
        self.total_discovered = 0

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        spider._init_from_settings(crawler.settings)
        return spider

    def _init_from_settings(self, settings) -> None:
        self.max_pages = (
            self._max_pages_arg
            if self._max_pages_arg is not None
            else settings.getint("MAX_PAGES_PER_CATEGORY", 100)
        )
        self.items_per_page = settings.getint("ITEMS_PER_PAGE", 50)
        self.max_consecutive_empty_pages = settings.getint("MAX_CONSECUTIVE_EMPTY_PAGES", 2)
        self.crawl_subcategories = (
            self._subcategories_arg
            if self._subcategories_arg is not None
            else settings.getbool("CRAWL_SUBCATEGORIES", True)
        )

        countries_map = settings.getdict("COUNTRIES")
        default_codes = settings.getlist("DEFAULT_COUNTRIES") or list(countries_map.keys())
        selected_codes = (
            [c.strip() for c in self._countries_arg.split(",") if c.strip()]
            if self._countries_arg
            else default_codes
        )
        self.target_countries = [
            countries_map[code] for code in selected_codes if code in countries_map
        ]

        categories_map = settings.getdict("CATEGORIES")
        if self._categories_arg:
            selected_cats = [c.strip() for c in self._categories_arg.split(",") if c.strip()]
            self.target_categories = [
                categories_map[cid] for cid in selected_cats if cid in categories_map
            ]
        else:
            self.target_categories = list(categories_map.values())

    def _make_search_request(
        self,
        country: Dict[str, Any],
        category: Dict[str, Any],
        search_query: str,
        page: int,
        consecutive_zero_new: int = 0,
    ) -> scrapy.Request:
        qs = urlencode({"q": search_query, "limit": self.items_per_page, "page": page})
        api_url = f"https://www.noon.com/_svc/catalog/api/v3/u/search?{qs}"
        headers = {
            "X-Platform": "web",
            "X-Locale": country["locale"],
            "Accept": "application/json",
        }

        return scrapy.Request(
            url=api_url,
            headers=headers,
            callback=self.parse_catalog_page,
            dont_filter=True,
            meta={
                "country": country,
                "category": category,
                "search_query": search_query,
                "page": page,
                "consecutive_zero_new": consecutive_zero_new,
            },
        )

    async def start(self):
        self.logger.info(
            "CategoryUrlSpider started | Countries: %s | Categories: %s | MaxPages: %d",
            [c["code"] for c in self.target_countries],
            [c["id"] for c in self.target_categories],
            self.max_pages,
        )

        for country in self.target_countries:
            c_prefix = country["prefix"]

            for cat in self.target_categories:
                cat_path = cat.get("path")
                search_query = cat.get("query", cat["id"])

                if self.crawl_subcategories and cat_path:
                    clean_root = cat_path.strip("/")
                    subcat_url = f"https://www.noon.com/{c_prefix}/{clean_root}/"
                    yield scrapy.Request(
                        url=subcat_url,
                        headers={"Accept": "text/html,application/xhtml+xml"},
                        callback=self.parse_subcategories,
                        dont_filter=True,
                        meta={
                            "country": country,
                            "category": cat,
                            "cat_path": cat_path,
                            "search_query": search_query,
                        },
                    )
                else:
                    yield self._make_search_request(country, cat, search_query, page=1)

    def parse_subcategories(self, response):
        country = response.meta["country"]
        cat = response.meta["category"]
        cat_path = response.meta["cat_path"]
        search_query = response.meta["search_query"]

        targets = [(cat["id"], cat["name"], search_query)]
        leaves = parse_subcategory_links(response.text, country=country, category_path=cat_path, only_leaves=True)
        if leaves:
            self.logger.info("[%s] Found %d leaf subcategories for '%s'.", country["code"].upper(), len(leaves), cat_path)
            for leaf_path in leaves:
                leaf_slug = leaf_path.split("/")[-1]
                targets.append((
                    f"{cat['id']}:{leaf_slug}",
                    f"{cat['name']} > {leaf_slug.replace('-', ' ').title()}",
                    leaf_slug.replace("-", " "),
                ))

        for target_id, target_name, target_query in targets:
            target_cat = {"id": target_id, "name": target_name}
            yield self._make_search_request(country, target_cat, target_query, page=1)

    def parse_catalog_page(self, response):
        country = response.meta["country"]
        category = response.meta["category"]
        search_query = response.meta["search_query"]
        page = response.meta["page"]
        consecutive_zero_new = response.meta["consecutive_zero_new"]
        c_code = country["code"]

        try:
            data = response.json()
        except Exception as exc:
            self.logger.warning("[%s] [%s] Page %d returned invalid JSON: %s", c_code.upper(), category["id"], page, exc)
            return

        raw_items = parse_catalog_api_response(data, country=country, category=category)
        new_items_count = 0

        for raw in raw_items:
            dedup_key = f"{c_code}:{raw['sku']}"
            if dedup_key not in self.discovered_keys:
                self.discovered_keys.add(dedup_key)
                new_items_count += 1
                self.total_discovered += 1
                yield DiscoveredUrlItem(
                    sku=raw["sku"],
                    url=raw["url"],
                    title=raw.get("title"),
                    brand=raw.get("brand"),
                    price=raw.get("price"),
                    sale_price=raw.get("sale_price"),
                    is_buyable=raw.get("is_buyable", True),
                    category_id=raw["category_id"],
                    category_name=raw["category_name"],
                    country_code=raw["country_code"],
                    country_prefix=raw["country_prefix"],
                    currency=raw["currency"],
                    store_id=raw.get("store_id"),
                    discovered_at_utc=raw["discovered_at_utc"],
                )

        self.logger.info(
            "[%s] [%s] Page %d/%d -> %d items (%d new, total: %d)",
            c_code.upper(),
            category["id"],
            page,
            self.max_pages,
            len(raw_items),
            new_items_count,
            self.total_discovered,
        )

        if not raw_items or page >= self.max_pages:
            return

        if new_items_count == 0:
            consecutive_zero_new += 1
            if consecutive_zero_new >= self.max_consecutive_empty_pages:
                self.logger.info(
                    "[%s] [%s] Stopping after %d consecutive pages with 0 new items.",
                    c_code.upper(),
                    category["id"],
                    consecutive_zero_new,
                )
                return
        else:
            consecutive_zero_new = 0

        yield self._make_search_request(
            country,
            category,
            search_query,
            page=page + 1,
            consecutive_zero_new=consecutive_zero_new,
        )

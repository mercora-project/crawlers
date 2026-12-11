import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlencode
import scrapy

from noon.items import DiscoveredUrlItem
from noon.parsers import parse_catalog_api_response, parse_subcategory_links

logger = logging.getLogger("CategoryUrlSpider")


class CategoryUrlSpider(scrapy.Spider):
    name = "category_urls"
    allowed_domains = ["noon.com"]

    def __init__(
        self,
        config: Optional[str] = None,
        countries: Optional[str] = None,
        categories: Optional[str] = None,
        max_pages: Optional[str] = None,
        subcategories: Optional[str] = None,
        save_to_redis: Optional[str] = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.config_data = self._load_config(config)

        if max_pages:
            self.config_data.setdefault("crawler", {})["max_pages_per_category"] = int(max_pages)
        if subcategories is not None:
            self.config_data.setdefault("crawler", {})["crawl_subcategories"] = str(subcategories).lower() in ("true", "1", "yes")
        if countries:
            target_codes = set(countries.split(","))
            for c in self.config_data.get("countries", []):
                c["enabled"] = c.get("code") in target_codes or c.get("prefix") in target_codes
        if categories:
            target_cats = set(categories.split(","))
            for c in self.config_data.get("categories", []):
                c["enabled"] = c.get("id") in target_cats or c.get("slug") in target_cats

        self.crawler_cfg = self.config_data.get("crawler", {})
        self.storage_cfg = self.config_data.get("storage", {})

        self.max_pages = int(self.crawler_cfg.get("max_pages_per_category", 5))
        self.items_per_page = int(self.crawler_cfg.get("items_per_page", 50))
        self.max_consecutive_empty_pages = int(self.crawler_cfg.get("max_consecutive_empty_pages", 2))
        self.crawl_subcategories = bool(self.crawler_cfg.get("crawl_subcategories", True))
        self.user_agent = self.crawler_cfg.get("user_agent")

        self.save_to_redis = (
            str(save_to_redis).lower() in ("true", "1", "yes")
            if save_to_redis is not None
            else bool(self.storage_cfg.get("save_to_redis", False))
        )
        self.redis_host = self.storage_cfg.get("redis_host", "localhost")
        self.redis_port = self.storage_cfg.get("redis_port", 6379)
        self.redis_db = self.storage_cfg.get("redis_db", 0)
        self.redis_key_prefix = self.storage_cfg.get("redis_key_prefix", "mercora:noon")

        self.target_countries = [c for c in self.config_data.get("countries", []) if c.get("enabled", True)]
        self.target_categories = [c for c in self.config_data.get("categories", []) if c.get("enabled", True)]

        self.discovered_keys = set()
        self.total_discovered = 0

    def _load_config(self, config_arg: Optional[str]) -> Dict[str, Any]:
        default_path = Path(__file__).resolve().parents[1] / "settings.json"
        config_path = Path(config_arg) if config_arg else default_path
        if not config_path.exists():
            config_path = Path("settings.json")
        if not config_path.exists():
            raise FileNotFoundError(f"Configuration file not found: {config_path}")

        with open(config_path, "r", encoding="utf-8") as f:
            return json.load(f)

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
        if self.user_agent:
            headers["User-Agent"] = self.user_agent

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
        self.logger.info("CategoryUrlSpider started | Countries: %s | Categories: %s | MaxPages: %d",
                         [c["code"] for c in self.target_countries],
                         [c["id"] for c in self.target_categories],
                         self.max_pages)

        for country in self.target_countries:
            c_code = country["code"]
            c_prefix = country["prefix"]

            for cat in self.target_categories:
                cat_path = cat.get("category_path")
                search_query = cat.get("search_query", cat["id"])

                overrides = cat.get("country_overrides", {}).get(c_code, {})
                if "category_path" in overrides:
                    cat_path = overrides["category_path"]

                if self.crawl_subcategories and cat_path:
                    clean_root = cat_path.strip("/")
                    subcat_url = f"https://www.noon.com/{c_prefix}/{clean_root}/"
                    headers = {"Accept": "text/html,application/xhtml+xml"}
                    if self.user_agent:
                        headers["User-Agent"] = self.user_agent

                    yield scrapy.Request(
                        url=subcat_url,
                        headers=headers,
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

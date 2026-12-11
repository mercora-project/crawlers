import json
import logging
import time
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, Optional
import scrapy

from noon.client import NoonClient
from noon.items import DiscoveredUrlItem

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
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.config_data = self._load_config(config)

        # CLI overrides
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

        self.max_pages = self.crawler_cfg.get("max_pages_per_category", 5)
        self.delay = self.crawler_cfg.get("request_delay_seconds", 1.0)
        self.items_per_page = self.crawler_cfg.get("items_per_page", 50)
        self.max_consecutive_empty_pages = int(self.crawler_cfg.get("max_consecutive_empty_pages", 2))
        self.crawl_subcategories = self.crawler_cfg.get("crawl_subcategories", True)

        # Settings passed to pipelines
        self.output_file = self.storage_cfg.get("output_file", "data/discovered_urls.jsonl")
        self.save_to_redis = self.storage_cfg.get("save_to_redis", False)
        self.redis_host = self.storage_cfg.get("redis_host", "localhost")
        self.redis_port = self.storage_cfg.get("redis_port", 6379)
        self.redis_db = self.storage_cfg.get("redis_db", 0)
        self.redis_key_prefix = self.storage_cfg.get("redis_key_prefix", "mercora:noon")

        self.client = NoonClient(
            user_agent=self.crawler_cfg.get("user_agent", "Mozilla/5.0"),
            impersonate=self.crawler_cfg.get("impersonate", "chrome120"),
            timeout=self.crawler_cfg.get("timeout_seconds", 15),
            proxy=self.crawler_cfg.get("proxy"),
        )

        self.target_countries = [c for c in self.config_data.get("countries", []) if c.get("enabled", True)]
        self.target_categories = [c for c in self.config_data.get("categories", []) if c.get("enabled", True)]

        self.discovered_keys = set()
        self.total_discovered = 0
        self.stats = {}

    def _load_config(self, config_arg: Optional[str]) -> Dict[str, Any]:
        default_path = Path(__file__).resolve().parents[1] / "settings.json"
        config_path = Path(config_arg) if config_arg else default_path
        if not config_path.exists():
            config_path = Path("settings.json")
        if not config_path.exists():
            raise FileNotFoundError(f"Configuration file not found: {config_path}")

        with open(config_path, "r", encoding="utf-8") as f:
            return json.load(f)

    async def start(self) -> AsyncGenerator[DiscoveredUrlItem, None]:
        self.logger.info("CategoryUrlSpider started")
        self.logger.info("Target Countries : %s", [c["name"] for c in self.target_countries])
        self.logger.info("Target Categories: %s", [c["name"] for c in self.target_categories])
        self.logger.info("Max Pages / Cat  : %d", self.max_pages)

        start_time = time.time()

        for country in self.target_countries:
            c_code = country["code"]
            self.stats[c_code] = {}

            for cat in self.target_categories:
                cat_id = cat["id"]
                cat_name = cat["name"]
                cat_path = cat.get("category_path")
                search_query = cat.get("search_query", cat_id)

                overrides = cat.get("country_overrides", {}).get(c_code, {})
                if "category_path" in overrides:
                    cat_path = overrides["category_path"]

                # Target paths for this category (root + discovered leaves)
                targets = [(cat_id, cat_name, cat_path, search_query)]

                if self.crawl_subcategories and cat_path:
                    self.logger.info("[%s] Discovering leaf subcategories under '%s'...", country["name"], cat_path)
                    try:
                        leaves = self.client.extract_subcategories(country=country, category_path=cat_path, only_leaves=True)
                        if leaves:
                            self.logger.info("[%s] Found %d leaf subcategories for '%s'.", country["name"], len(leaves), cat_path)
                            for leaf_path in leaves:
                                leaf_slug = leaf_path.split("/")[-1]
                                leaf_id = f"{cat_id}:{leaf_slug}"
                                leaf_name = f"{cat_name} > {leaf_slug.replace('-', ' ').title()}"
                                leaf_query = leaf_slug.replace("-", " ")
                                targets.append((leaf_id, leaf_name, leaf_path, leaf_query))
                        else:
                            self.logger.info("[%s] No subcategories found for '%s', crawling root only.", country["name"], cat_path)
                    except Exception as e:
                        self.logger.warning("[%s] Failed to extract subcategories for '%s': %s", country["name"], cat_path, e)

                cat_discovered = 0

                for target_id, target_name, target_path, target_query in targets:
                    target_cat_obj = {
                        "id": target_id,
                        "name": target_name,
                        "category_path": target_path,
                        "search_query": target_query,
                    }
                    self.logger.info("[%s] Crawling: '%s' (path: %s)", country["name"], target_name, target_path)
                    consecutive_zero_new = 0

                    for page in range(1, self.max_pages + 1):
                        raw_items = self.client.fetch_category_items(
                            country=country,
                            category=target_cat_obj,
                            category_path=target_path,
                            search_query=target_query,
                            page=page,
                            items_per_page=self.items_per_page,
                        )

                        new_items_count = 0
                        for raw in raw_items:
                            sku = raw["sku"]
                            dedup_key = f"{c_code}:{sku}"
                            if dedup_key not in self.discovered_keys:
                                self.discovered_keys.add(dedup_key)
                                new_items_count += 1
                                item = DiscoveredUrlItem(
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
                                yield item

                        cat_discovered += new_items_count
                        self.total_discovered += new_items_count

                        self.logger.info(
                            "[%s] [%s] Page %d/%d -> Found %d items (%d new, Category Total: %d)",
                            c_code.upper(),
                            target_id,
                            page,
                            self.max_pages,
                            len(raw_items),
                            new_items_count,
                            cat_discovered,
                        )

                        if len(raw_items) == 0:
                            self.logger.info("[%s] [%s] Page %d empty, stopping target.", c_code.upper(), target_id, page)
                            break

                        if new_items_count == 0:
                            consecutive_zero_new += 1
                            if consecutive_zero_new >= self.max_consecutive_empty_pages:
                                self.logger.info(
                                    "[%s] [%s] No new items discovered for %d consecutive pages. Moving to next target.",
                                    c_code.upper(),
                                    target_id,
                                    consecutive_zero_new,
                                )
                                break
                        else:
                            consecutive_zero_new = 0

                        time.sleep(self.delay)

                self.stats[c_code][cat_id] = cat_discovered

        elapsed = time.time() - start_time
        self.logger.info("CategoryUrlSpider completed in %.2f seconds. Discovered: %d", elapsed, self.total_discovered)

import json
import logging
import time
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional
import scrapy

from noon.client import NoonClient
from noon.items import ProductDetailItem

try:
    import redis
except ImportError:
    redis = None

logger = logging.getLogger("ProductDetailSpider")


class ProductDetailSpider(scrapy.Spider):
    name = "products"
    allowed_domains = ["noon.com"]

    def __init__(
        self,
        config: Optional[str] = None,
        sku: Optional[str] = None,
        skus: Optional[str] = None,
        url: Optional[str] = None,
        input_file: Optional[str] = None,
        from_redis: Optional[str] = None,
        limit: Optional[str] = None,
        delay: Optional[str] = None,
        countries: Optional[str] = None,
        output_file: Optional[str] = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.config_data = self._load_config(config)

        self.crawler_cfg = self.config_data.get("crawler", {})
        self.storage_cfg = self.config_data.get("storage", {})

        # CLI overrides
        self.single_sku = sku
        self.sku_list = [s.strip() for s in skus.split(",")] if skus else []
        if self.single_sku and self.single_sku not in self.sku_list:
            self.sku_list.append(self.single_sku)

        self.single_url = url
        self.input_file = input_file
        self.from_redis = str(from_redis).lower() in ("true", "1", "yes") if from_redis is not None else None
        self.limit = int(limit) if limit else None
        self.delay = float(delay) if delay else float(self.crawler_cfg.get("request_delay_seconds", 0.5))
        self.idle_timeout = float(kwargs.get("idle_timeout", self.crawler_cfg.get("queue_idle_timeout_seconds", 30.0)))

        # Storage settings
        self.output_file = output_file or self.storage_cfg.get("products_output_file", "data/products.jsonl")
        self.save_to_redis = self.storage_cfg.get("save_to_redis", False)
        self.push_to_backend_queue = self.storage_cfg.get("push_to_backend_queue", True)
        self.backend_queue_key = self.storage_cfg.get("backend_queue_key", "mercora:scraped_listings_queue")
        self.redis_host = self.storage_cfg.get("redis_host", "localhost")
        self.redis_port = self.storage_cfg.get("redis_port", 6379)
        self.redis_db = self.storage_cfg.get("redis_db", 0)
        self.redis_key_prefix = self.storage_cfg.get("redis_key_prefix", "mercora:noon")

        if countries:
            target_codes = set(countries.split(","))
            for c in self.config_data.get("countries", []):
                c["enabled"] = c.get("code") in target_codes or c.get("prefix") in target_codes

        self.target_countries = {
            c.get("code"): c
            for c in self.config_data.get("countries", [])
            if c.get("enabled", True)
        }
        self.default_country = next(iter(self.target_countries.values())) if self.target_countries else {
            "code": "ae",
            "name": "United Arab Emirates",
            "prefix": "uae-en",
            "locale": "en-ae",
            "currency": "AED",
            "store_id": "22222222-2222-2222-2222-222222222222",
        }

        self.client = NoonClient(
            user_agent=self.crawler_cfg.get("user_agent", "Mozilla/5.0"),
            impersonate=self.crawler_cfg.get("impersonate", "chrome120"),
            timeout=self.crawler_cfg.get("timeout_seconds", 15),
            proxy=self.crawler_cfg.get("proxy"),
        )

        self.total_scraped = 0
        self.total_failed = 0

    def _load_config(self, config_arg: Optional[str]) -> Dict[str, Any]:
        default_path = Path(__file__).resolve().parents[1] / "settings.json"
        config_path = Path(config_arg) if config_arg else default_path
        if not config_path.exists():
            config_path = Path("settings.json")
        if not config_path.exists():
            raise FileNotFoundError(f"Configuration file not found: {config_path}")

        with open(config_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _get_redis_client(self):
        if not redis:
            return None
        try:
            r = redis.Redis(
                host=self.redis_host,
                port=self.redis_port,
                db=self.redis_db,
                decode_responses=True,
            )
            r.ping()
            return r
        except Exception as e:
            self.logger.warning("Redis not available: %s", e)
            return None

    def _load_static_targets(self) -> List[Dict[str, Any]]:
        # Priority 1: Direct CLI SKUs or URL
        if self.sku_list or self.single_url:
            targets = []
            if self.sku_list:
                for sku in self.sku_list:
                    targets.append({
                        "sku": sku,
                        "url": self.single_url,
                        "country_code": self.default_country.get("code", "ae"),
                    })
            elif self.single_url:
                import re
                sku_match = re.search(r"/([A-Za-z0-9]+)/p/?", self.single_url)
                sku = sku_match.group(1) if sku_match else "UNKNOWN"
                targets.append({
                    "sku": sku,
                    "url": self.single_url,
                    "country_code": self.default_country.get("code", "ae"),
                })
            return targets

        # Priority 2: Input JSONL File (if explicitly specified)
        if self.input_file:
            candidate_file = Path(self.input_file)
            if candidate_file.exists():
                self.logger.info("Loading targets from specified JSONL file: %s", candidate_file)
                items = []
                with open(candidate_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            items.append(json.loads(line))
                            if self.limit and len(items) >= self.limit:
                                break
                        except Exception:
                            pass
                return items
        return []

    def _recover_uncrawled_to_queue(self, redis_client, c_code: str) -> int:
        sku_set_key = f"{self.redis_key_prefix}:{c_code}:discovered_skus"
        crawled_set_key = f"{self.redis_key_prefix}:{c_code}:crawled_skus"
        queue_key = f"{self.redis_key_prefix}:{c_code}:urls_to_crawl"

        uncrawled_skus = redis_client.sdiff(sku_set_key, crawled_set_key)
        if not uncrawled_skus:
            return 0

        self.logger.info(
            "Found %d discovered but uncrawled SKUs in Redis set '%s'. Re-queueing into '%s'...",
            len(uncrawled_skus),
            sku_set_key,
            queue_key,
        )
        pipe = redis_client.pipeline()
        count = 0
        for sku in uncrawled_skus:
            pipe.rpush(queue_key, json.dumps({"sku": sku, "country_code": c_code}))
            count += 1
            if count % 1000 == 0:
                pipe.execute()
                pipe = redis_client.pipeline()
        if count % 1000 != 0:
            pipe.execute()

        self.logger.info("Successfully re-queued %d targets into Redis queue '%s'", count, queue_key)
        return count

    async def start(self) -> AsyncGenerator[ProductDetailItem, None]:
        self.logger.info("ProductDetailSpider started")
        static_targets = self._load_static_targets()

        if static_targets:
            total_targets = len(static_targets)
            self.logger.info("Crawling %d static targets with delay %.2fs", total_targets, self.delay)
            start_time = time.time()
            for idx, target in enumerate(static_targets, start=1):
                item = self._process_single_target(target, idx=idx, total=total_targets)
                if item:
                    yield item
                if self.delay > 0:
                    time.sleep(self.delay)

            elapsed = time.time() - start_time
            self.logger.info("ProductDetailSpider finished %d static targets in %.2fs. Scraped: %d, Failed: %d",
                             total_targets, elapsed, self.total_scraped, self.total_failed)
            return

        # Streaming Redis Consumer Mode
        redis_client = self._get_redis_client()
        if not redis_client:
            # Fallback to local discovered_urls.jsonl file if Redis is not configured
            candidate_file = Path("data/discovered_urls.jsonl")
            if not candidate_file.exists():
                candidate_file = Path(__file__).resolve().parents[1] / "data" / "discovered_urls.jsonl"
            if candidate_file.exists():
                self.logger.info("Redis unavailable, falling back to JSONL file: %s", candidate_file)
                self.input_file = str(candidate_file)
                static_targets = self._load_static_targets()
                for idx, target in enumerate(static_targets, start=1):
                    item = self._process_single_target(target, idx=idx, total=len(static_targets))
                    if item:
                        yield item
                    if self.delay > 0:
                        time.sleep(self.delay)
                return
            self.logger.warning("No targets found and Redis is unavailable. Exiting.")
            return

        self.logger.info("Running in Streaming Redis Consumer mode (Idle timeout: %.1fs, Delay: %.2fs)",
                         self.idle_timeout, self.delay)

        # First verify queues or restore uncrawled items
        for c_code in self.target_countries:
            queue_key = f"{self.redis_key_prefix}:{c_code}:urls_to_crawl"
            q_len = redis_client.llen(queue_key)
            if q_len == 0:
                self._recover_uncrawled_to_queue(redis_client, c_code)

        start_time = time.time()
        idle_start = None
        processed_count = 0

        while True:
            item_found = False
            for c_code, country in self.target_countries.items():
                queue_key = f"{self.redis_key_prefix}:{c_code}:urls_to_crawl"
                raw = redis_client.lpop(queue_key)
                if not raw:
                    continue

                item_found = True
                idle_start = None
                processed_count += 1

                try:
                    target = json.loads(raw)
                except Exception:
                    continue

                item = self._process_single_target(target, idx=processed_count)
                if item:
                    yield item

                if self.limit and processed_count >= self.limit:
                    self.logger.info("Reached limit of %d items. Stopping consumer.", self.limit)
                    return

                if self.delay > 0:
                    time.sleep(self.delay)

            if not item_found:
                if idle_start is None:
                    idle_start = time.time()
                    self.logger.info("Redis queue is currently empty. Waiting up to %.1fs for discovery spider items...",
                                     self.idle_timeout)

                idle_duration = time.time() - idle_start
                if idle_duration >= self.idle_timeout:
                    self.logger.info("No new items in Redis queue for %.1fs (idle timeout reached). Stopping consumer.",
                                     self.idle_timeout)
                    break

                time.sleep(2.0)

        elapsed = time.time() - start_time
        self.logger.info("ProductDetailSpider completed streaming session in %.2fs. Total Scraped: %d, Failed: %d",
                         elapsed, self.total_scraped, self.total_failed)

    def _process_single_target(self, target: Dict[str, Any], idx: int = 1, total: Optional[int] = None) -> Optional[ProductDetailItem]:
        sku = target.get("sku")
        url = target.get("url")
        c_code = target.get("country_code", "ae")
        country = self.target_countries.get(c_code, self.default_country)

        if not sku:
            return None

        total_str = f"/{total}" if total else ""
        try:
            detail = self.client.fetch_product_detail(sku=sku, country=country, url=url)
            if detail:
                item = ProductDetailItem(
                    sku=detail["sku"],
                    url=detail["url"],
                    title=detail["title"],
                    brand=detail.get("brand"),
                    model_number=detail.get("model_number"),
                    current_price=detail.get("current_price"),
                    original_price=detail.get("original_price"),
                    currency=detail.get("currency", country.get("currency", "AED")),
                    country_code=detail.get("country_code", c_code),
                    in_stock=detail.get("in_stock", True),
                    seller_name=detail.get("seller_name"),
                    express_delivery=detail.get("express_delivery", False),
                    rating=detail.get("rating"),
                    rating_count=detail.get("rating_count"),
                    images=detail.get("images", []),
                    specifications=detail.get("specifications", {}),
                    store_id=detail.get("store_id") or country.get("store_id"),
                    category_id=target.get("category_id"),
                    category_name=target.get("category_name"),
                    raw_attributes_json=detail.get("raw_attributes_json"),
                    scraped_at_utc=detail.get("scraped_at_utc"),
                )
                self.total_scraped += 1
                price_str = f"{item.current_price} {item.currency}" if item.current_price else "N/A"
                self.logger.info(
                    "[%d%s] Scraped %s | %s | %s | %s",
                    idx,
                    total_str,
                    sku,
                    item.brand or "Unknown",
                    price_str,
                    item.title[:40],
                )
                return item
            else:
                self.total_failed += 1
                self.logger.warning("[%d%s] Failed to fetch product details for SKU: %s", idx, total_str, sku)
                return None
        except Exception as e:
            self.total_failed += 1
            self.logger.error("Exception crawling SKU %s: %s", sku, e)
            return None

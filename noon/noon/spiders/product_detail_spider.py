import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
import scrapy
from scrapy import signals
from scrapy.exceptions import DontCloseSpider

from noon.items import ProductDetailItem
from noon.parsers import parse_product_api_response, parse_product_html_fallback
from noon.services.redis_service import RedisService

logger = logging.getLogger("ProductDetailSpider")

REDIS_BATCH_SIZE = 16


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
        recover: Optional[str] = None,
        limit: Optional[str] = None,
        idle_timeout: Optional[str] = None,
        countries: Optional[str] = None,
        save_to_redis: Optional[str] = None,
        push_to_backend_queue: Optional[str] = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.config_data = self._load_config(config)

        self.crawler_cfg = self.config_data.get("crawler", {})
        self.storage_cfg = self.config_data.get("storage", {})

        self.single_sku = sku
        self.sku_list = [s.strip() for s in skus.split(",") if s.strip()] if skus else []
        if self.single_sku and self.single_sku not in self.sku_list:
            self.sku_list.append(self.single_sku)

        self.single_url = url
        self.input_file = input_file
        self.from_redis = str(from_redis).lower() in ("true", "1", "yes") if from_redis is not None else None
        self.recover = str(recover).lower() in ("true", "1", "yes") if recover is not None else False
        self.limit = int(limit) if limit else None
        self.idle_timeout = (
            float(idle_timeout)
            if idle_timeout is not None
            else float(self.crawler_cfg.get("queue_idle_timeout_seconds", 30.0))
        )
        self.user_agent = self.crawler_cfg.get("user_agent")

        self.save_to_redis = (
            str(save_to_redis).lower() in ("true", "1", "yes")
            if save_to_redis is not None
            else bool(self.storage_cfg.get("save_to_redis", False))
        )
        self.push_to_backend_queue = (
            str(push_to_backend_queue).lower() in ("true", "1", "yes")
            if push_to_backend_queue is not None
            else bool(self.storage_cfg.get("push_to_backend_queue", True))
        )
        self.backend_queue_key = self.storage_cfg.get("backend_queue_key", "mercora:scraped_listings_queue")
        self.redis_host = self.storage_cfg.get("redis_host", "localhost")
        self.redis_port = int(self.storage_cfg.get("redis_port", 6379))
        self.redis_db = int(self.storage_cfg.get("redis_db", 0))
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

        self.redis_service: Optional[RedisService] = None
        self.streaming_redis = False
        self.scheduled_count = 0
        self.idle_since: Optional[float] = None
        self.total_scraped = 0
        self.total_failed = 0

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        crawler.signals.connect(spider.spider_idle, signal=signals.spider_idle)
        return spider

    def _load_config(self, config_arg: Optional[str]) -> Dict[str, Any]:
        default_path = Path(__file__).resolve().parents[1] / "settings.json"
        config_path = Path(config_arg) if config_arg else default_path
        if not config_path.exists():
            config_path = Path("settings.json")
        if not config_path.exists():
            raise FileNotFoundError(f"Configuration file not found: {config_path}")

        with open(config_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _get_redis_service(self) -> Optional[RedisService]:
        if self.redis_service is None:
            key_root = self.redis_key_prefix.split(":")[0] if ":" in self.redis_key_prefix else "mercora"
            svc = RedisService(
                host=self.redis_host,
                port=self.redis_port,
                db=self.redis_db,
                key_prefix=key_root,
            )
            if svc.is_connected():
                self.redis_service = svc
        return self.redis_service

    def _load_static_targets(self) -> List[Dict[str, Any]]:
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
                sku_match = re.search(r"/([A-Za-z0-9]+)/p/?", self.single_url)
                sku = sku_match.group(1) if sku_match else "UNKNOWN"
                targets.append({
                    "sku": sku,
                    "url": self.single_url,
                    "country_code": self.default_country.get("code", "ae"),
                })
            return targets

        if self.input_file:
            candidate_file = Path(self.input_file)
            if candidate_file.exists():
                self.logger.info("Loading targets from JSONL file: %s", candidate_file)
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

    def _recover_uncrawled_to_queue(self, redis_svc: RedisService, c_code: str) -> int:
        if not redis_svc.client:
            return 0
        sku_set_key = redis_svc.get_discovered_set_key("noon", c_code)
        crawled_set_key = redis_svc.get_crawled_set_key("noon", c_code)
        queue_key = redis_svc.get_discovery_queue_key("noon", c_code)

        uncrawled_skus = redis_svc.client.sdiff(sku_set_key, crawled_set_key)
        if not uncrawled_skus:
            return 0

        self.logger.info("Recovering %d uncrawled SKUs into '%s'...", len(uncrawled_skus), queue_key)
        pipe = redis_svc.client.pipeline()
        count = 0
        for sku in uncrawled_skus:
            pipe.rpush(queue_key, json.dumps({"sku": sku, "country_code": c_code}))
            count += 1
            if count % 1000 == 0:
                pipe.execute()
                pipe = redis_svc.client.pipeline()
        if count % 1000 != 0:
            pipe.execute()
        return count

    def _make_api_request(self, target: Dict[str, Any]) -> Optional[scrapy.Request]:
        sku = target.get("sku")
        if not sku:
            return None

        c_code = target.get("country_code", self.default_country.get("code", "ae"))
        country = self.target_countries.get(c_code, self.default_country)
        c_locale = country.get("locale", "en-ae")
        url = target.get("url")

        headers = {
            "X-Platform": "web",
            "X-Locale": c_locale,
            "Accept": "application/json",
        }
        if self.user_agent:
            headers["User-Agent"] = self.user_agent

        return scrapy.Request(
            url=f"https://www.noon.com/_svc/catalog/api/v1/product/{sku}",
            headers=headers,
            callback=self.parse_product_api,
            errback=self.handle_request_error,
            dont_filter=True,
            meta={
                "sku": sku,
                "country": country,
                "url": url,
                "target": target,
                "handle_httpstatus_list": [404],
            },
        )

    def _make_html_fallback_request(self, sku: str, country: Dict[str, Any], url: Optional[str], target: Dict[str, Any]) -> scrapy.Request:
        c_prefix = country.get("prefix", "uae-en")
        target_url = url or f"https://www.noon.com/{c_prefix}/product/{sku}/p/"
        headers = {"Accept": "text/html,application/xhtml+xml"}
        if self.user_agent:
            headers["User-Agent"] = self.user_agent

        return scrapy.Request(
            url=target_url,
            headers=headers,
            callback=self.parse_product_html,
            errback=self.handle_request_error,
            dont_filter=True,
            meta={
                "sku": sku,
                "country": country,
                "url": target_url,
                "target": target,
            },
        )

    def _pop_redis_batch(self) -> List[Dict[str, Any]]:
        redis_svc = self._get_redis_service()
        if not redis_svc:
            return []

        remaining = (self.limit - self.scheduled_count) if self.limit else REDIS_BATCH_SIZE
        if remaining <= 0:
            return []

        batch_limit = min(REDIS_BATCH_SIZE, remaining)
        targets: List[Dict[str, Any]] = []
        for c_code in self.target_countries:
            if len(targets) >= batch_limit:
                break
            popped = redis_svc.pop_crawl_targets("noon", c_code, batch_size=batch_limit - len(targets))
            targets.extend(popped)
        return targets

    async def start(self):
        self.logger.info("ProductDetailSpider started")
        static_targets = self._load_static_targets()

        if static_targets:
            self.logger.info("Scheduling %d static targets", len(static_targets))
            for target in static_targets:
                if self.limit and self.scheduled_count >= self.limit:
                    break
                req = self._make_api_request(target)
                if req:
                    self.scheduled_count += 1
                    yield req
            return

        redis_svc = self._get_redis_service()
        if not redis_svc:
            if not self.from_redis:
                candidate_file = Path("data/discovered_urls.jsonl")
                if not candidate_file.exists():
                    candidate_file = Path(__file__).resolve().parents[1] / "data" / "discovered_urls.jsonl"
                if candidate_file.exists():
                    self.logger.info("Redis unavailable, falling back to JSONL file: %s", candidate_file)
                    self.input_file = str(candidate_file)
                    for target in self._load_static_targets():
                        if self.limit and self.scheduled_count >= self.limit:
                            break
                        req = self._make_api_request(target)
                        if req:
                            self.scheduled_count += 1
                            yield req
                    return
            self.logger.warning("No static targets found and Redis is unavailable. Exiting.")
            return

        self.streaming_redis = True
        if self.recover:
            for c_code in self.target_countries:
                if redis_svc.get_queue_length("noon", c_code) == 0:
                    self._recover_uncrawled_to_queue(redis_svc, c_code)

        initial_batch = self._pop_redis_batch()
        for target in initial_batch:
            req = self._make_api_request(target)
            if req:
                self.scheduled_count += 1
                yield req

    def spider_idle(self, spider):
        if not self.streaming_redis:
            return
        if self.limit and self.scheduled_count >= self.limit:
            return

        batch = self._pop_redis_batch()
        if batch:
            self.idle_since = None
            for target in batch:
                req = self._make_api_request(target)
                if req:
                    self.scheduled_count += 1
                    self.crawler.engine.crawl(req)
            raise DontCloseSpider

        if self.idle_since is None:
            self.idle_since = time.monotonic()
            self.logger.info("Redis queue empty; waiting up to %.1fs for new items...", self.idle_timeout)

        if (time.monotonic() - self.idle_since) < self.idle_timeout:
            time.sleep(1.0)
            raise DontCloseSpider

        self.logger.info("Idle timeout (%.1fs) reached. Closing ProductDetailSpider.", self.idle_timeout)

    def _build_item(self, detail: Dict[str, Any], target: Dict[str, Any]) -> ProductDetailItem:
        self.total_scraped += 1
        item = ProductDetailItem(
            sku=detail["sku"],
            url=detail["url"],
            title=detail["title"],
            brand=detail.get("brand"),
            model_number=detail.get("model_number"),
            current_price=detail.get("current_price"),
            original_price=detail.get("original_price"),
            currency=detail.get("currency", "AED"),
            country_code=detail.get("country_code", "ae"),
            in_stock=detail.get("in_stock", False),
            seller_name=detail.get("seller_name"),
            express_delivery=detail.get("express_delivery", False),
            rating=detail.get("rating"),
            rating_count=detail.get("rating_count"),
            images=detail.get("images", []),
            specifications=detail.get("specifications", {}),
            store_id=detail.get("store_id"),
            category_id=target.get("category_id"),
            category_name=target.get("category_name"),
            raw_attributes_json=detail.get("raw_attributes_json"),
            scraped_at_utc=detail.get("scraped_at_utc", ""),
        )
        price_str = f"{item.current_price} {item.currency}" if item.current_price is not None else "N/A"
        self.logger.info("Scraped %s | %s | %s | %s", item.sku, item.brand or "Unknown", price_str, item.title[:40])
        return item

    def parse_product_api(self, response):
        sku = response.meta["sku"]
        country = response.meta["country"]
        url = response.meta.get("url")
        target = response.meta["target"]

        if response.status == 404:
            self.logger.info("Product API returned 404 for %s; falling back to HTML PDP", sku)
            yield self._make_html_fallback_request(sku, country, url, target)
            return

        try:
            data = response.json()
        except Exception as exc:
            self.logger.warning("Product API invalid JSON for %s (%s); falling back to HTML PDP", sku, exc)
            yield self._make_html_fallback_request(sku, country, url, target)
            return

        detail = parse_product_api_response(data, country=country, sku=sku, url=url)
        if not detail:
            self.total_failed += 1
            self.logger.warning("Product API returned empty/invalid payload for %s", sku)
            return

        yield self._build_item(detail, target)

    def parse_product_html(self, response):
        sku = response.meta["sku"]
        country = response.meta["country"]
        url = response.meta["url"]
        target = response.meta["target"]

        detail = parse_product_html_fallback(response.text, country=country, sku=sku, url=url)
        if not detail:
            self.total_failed += 1
            self.logger.warning("HTML PDP returned empty or blocked content for %s", sku)
            return

        yield self._build_item(detail, target)

    def handle_request_error(self, failure):
        sku = failure.request.meta.get("sku", "UNKNOWN")
        self.total_failed += 1
        self.logger.error("Request failed for SKU %s: %s", sku, failure.value)

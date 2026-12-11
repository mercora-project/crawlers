from dataclasses import asdict, is_dataclass
import json
import logging
from typing import Any
from itemadapter import ItemAdapter

from common.contracts import ScrapedListingRecord
from common.services.redis_service import RedisService

logger = logging.getLogger("BackendQueuePipeline")


class BackendQueuePipeline:
    def open_spider(self, spider):
        self.redis_service = None
        save_to_redis = getattr(spider, "save_to_redis", True)

        if save_to_redis:
            host = getattr(spider, "redis_host", "localhost")
            port = getattr(spider, "redis_port", 6379)
            db = getattr(spider, "redis_db", 0)
            prefix = getattr(spider, "redis_key_prefix", "mercora")

            self.redis_service = RedisService(
                host=host,
                port=port,
                db=db,
                key_prefix=prefix,
            )
            if self.redis_service.is_connected():
                logger.info("BackendQueuePipeline connected to Redis at %s:%d/%d", host, port, db)
            else:
                logger.warning("BackendQueuePipeline could not connect to Redis. Queueing disabled.")
                self.redis_service = None

    def process_item(self, item: Any, spider):
        if not self.redis_service or not self.redis_service.is_connected():
            return item

        data = asdict(item) if is_dataclass(item) else ItemAdapter(item).asdict()
        store_name = getattr(spider, "store_name", getattr(spider, "name", "noon")).split("_")[0]
        country_code = data.get("country_code", "ae")
        sku = data.get("sku", "")

        if not sku:
            return item

        # Distinguish between product details and URL discovery items
        is_product_detail = "specifications" in data or "seller_name" in data or "model_number" in data

        if is_product_detail:
            # 1. Mark as crawled
            self.redis_service.mark_crawled(store=store_name, country_code=country_code, sku=sku)

            # 2. Push to Mercora Ingestion Worker queue
            push_backend = getattr(spider, "push_to_backend_queue", True)
            if push_backend:
                backend_queue_key = getattr(spider, "backend_queue_key", "mercora:scraped_listings_queue")
                default_store_id = getattr(spider, "default_store_id", "22222222-2222-2222-2222-222222222222")

                raw_specs = data.get("raw_attributes_json")
                if not raw_specs:
                    specs = data.get("specifications") or {}
                    raw_specs = json.dumps(specs, ensure_ascii=False)

                record = ScrapedListingRecord(
                    StoreId=data.get("store_id") or default_store_id,
                    StoreSku=sku,
                    Url=data.get("url") or "",
                    RawTitle=data.get("title") or "",
                    RawBrand=data.get("brand"),
                    CurrentPrice=data.get("current_price"),
                    OriginalPrice=data.get("original_price"),
                    InStock=data.get("in_stock", True),
                    SellerName=data.get("seller_name"),
                    IsPrimeOrExpress=data.get("express_delivery", False),
                    RawAttributesJson=raw_specs,
                    CrawledAt=data.get("scraped_at_utc") or data.get("crawled_at") or "",
                    Currency=data.get("currency") or "AED",
                )

                self.redis_service.push_to_ingestion_queue(record.to_backend_dict(), queue_key=backend_queue_key)
        else:
            # Discovery item -> add to discovery set and queue for product spider
            self.redis_service.push_discovered_item(store=store_name, country_code=country_code, item_dict=data)

        return item

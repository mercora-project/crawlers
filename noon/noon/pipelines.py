from dataclasses import asdict, is_dataclass
import json
import logging
from typing import Optional
from itemadapter import ItemAdapter

from noon.services.contracts import ScrapedListingRecord, iso_utc_now
from noon.services.redis_service import RedisService

logger = logging.getLogger("NoonPipelines")


class RedisIngestionPipeline:
    def open_spider(self, spider):
        self.redis_service: Optional[RedisService] = None
        if not getattr(spider, "save_to_redis", False):
            return

        key_prefix = getattr(spider, "redis_key_prefix", "mercora:noon")
        key_root = key_prefix.split(":")[0] if ":" in key_prefix else "mercora"
        svc = RedisService(
            host=getattr(spider, "redis_host", "localhost"),
            port=int(getattr(spider, "redis_port", 6379)),
            db=int(getattr(spider, "redis_db", 0)),
            key_prefix=key_root,
        )
        if svc.is_connected():
            self.redis_service = svc

    def process_item(self, item, spider):
        if not self.redis_service:
            return item

        data = asdict(item) if is_dataclass(item) else ItemAdapter(item).asdict()
        c_code = data.get("country_code", "ae")
        sku = data.get("sku")
        if not sku:
            return item

        is_product_detail = "specifications" in data or "seller_name" in data
        if not is_product_detail:
            self.redis_service.push_discovered_item("noon", c_code, data)
            return item

        self.redis_service.mark_crawled("noon", c_code, sku)

        if getattr(spider, "push_to_backend_queue", True):
            store_id = data.get("store_id")
            if not store_id:
                logger.warning("Skipping backend queue push for %s (%s): missing StoreId", sku, c_code)
                return item

            raw_attrs = data.get("raw_attributes_json")
            if not raw_attrs:
                raw_attrs = json.dumps(data.get("specifications") or {}, ensure_ascii=False)

            record = ScrapedListingRecord(
                StoreId=store_id,
                StoreSku=sku,
                Url=data.get("url") or "",
                RawTitle=data.get("title") or "",
                RawBrand=data.get("brand"),
                CurrentPrice=data.get("current_price"),
                OriginalPrice=data.get("original_price"),
                InStock=bool(data.get("in_stock", False)),
                SellerName=data.get("seller_name"),
                IsPrimeOrExpress=bool(data.get("express_delivery", False)),
                RawAttributesJson=raw_attrs,
                CrawledAt=data.get("scraped_at_utc") or iso_utc_now(),
                Currency=data.get("currency") or "AED",
            )
            backend_queue_key = getattr(spider, "backend_queue_key", "mercora:scraped_listings_queue")
            self.redis_service.push_to_ingestion_queue(record.to_json(), queue_key=backend_queue_key)

        return item

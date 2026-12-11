from dataclasses import asdict, is_dataclass
import json
import logging
from pathlib import Path
from itemadapter import ItemAdapter

try:
    import redis
except ImportError:
    redis = None

logger = logging.getLogger("NoonPipelines")


class JsonLinesPipeline:
    def open_spider(self, spider):
        output_path = getattr(spider, "output_file", None)
        if not output_path:
            if getattr(spider, "name", "") in ("products", "product_details"):
                output_path = Path("data/products.jsonl")
            else:
                output_path = Path("data/discovered_urls.jsonl")
        else:
            output_path = Path(output_path)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        self.file = open(output_path, "a", encoding="utf-8")
        self.discovered_skus = set()

    def close_spider(self, spider):
        if hasattr(self, "file") and self.file:
            self.file.close()

    def process_item(self, item, spider):
        data = asdict(item) if is_dataclass(item) else ItemAdapter(item).asdict()
        sku_key = f"{data.get('country_code')}:{data.get('sku')}"
        if sku_key not in self.discovered_skus:
            self.discovered_skus.add(sku_key)
            line = json.dumps(data, ensure_ascii=False) + "\n"
            self.file.write(line)
            self.file.flush()
        return item


class RedisQueuePipeline:
    def open_spider(self, spider):
        self.redis_client = None
        save_to_redis = getattr(spider, "save_to_redis", False)
        if save_to_redis and redis:
            try:
                host = getattr(spider, "redis_host", "localhost")
                port = getattr(spider, "redis_port", 6379)
                db = getattr(spider, "redis_db", 0)
                self.redis_client = redis.Redis(
                    host=host,
                    port=port,
                    db=db,
                    decode_responses=True,
                )
                self.redis_client.ping()
                logger.info("Connected RedisQueuePipeline to Redis at %s:%s", host, port)
            except Exception as e:
                logger.warning("Failed to connect to Redis in pipeline: %s", e)
                self.redis_client = None

    def process_item(self, item, spider):
        if not self.redis_client:
            return item

        data = asdict(item) if is_dataclass(item) else ItemAdapter(item).asdict()
        try:
            c_code = data.get("country_code", "ae")
            sku = data.get("sku")
            key_prefix = getattr(spider, "redis_key_prefix", "mercora:noon")

            # Check if this is a ProductDetailItem or DiscoveredUrlItem
            is_product_detail = "specifications" in data or "seller_name" in data

            if not is_product_detail:
                # URL discovery item -> add to discovery set and crawl queue
                sku_set_key = f"{key_prefix}:{c_code}:discovered_skus"
                queue_key = f"{key_prefix}:{c_code}:urls_to_crawl"

                is_new = self.redis_client.sadd(sku_set_key, sku)
                if is_new:
                    self.redis_client.rpush(queue_key, json.dumps(data))
            else:
                # Product detail item -> track crawled set
                crawled_set_key = f"{key_prefix}:{c_code}:crawled_skus"
                self.redis_client.sadd(crawled_set_key, sku)

                # Push directly to Mercora .NET ListingIngestionWorker queue
                push_backend = getattr(spider, "push_to_backend_queue", True)
                if push_backend:
                    backend_queue_key = getattr(spider, "backend_queue_key", "mercora:scraped_listings_queue")
                    backend_record = {
                        "StoreId": data.get("store_id") or "22222222-2222-2222-2222-222222222222",
                        "StoreSku": sku,
                        "Url": data.get("url") or "",
                        "RawTitle": data.get("title") or "",
                        "RawBrand": data.get("brand"),
                        "CurrentPrice": data.get("current_price"),
                        "OriginalPrice": data.get("original_price"),
                        "InStock": data.get("in_stock", True),
                        "SellerName": data.get("seller_name"),
                        "IsPrimeOrExpress": data.get("express_delivery", False),
                        "RawAttributesJson": data.get("raw_attributes_json") or json.dumps(data.get("specifications") or {}),
                        "CrawledAt": data.get("scraped_at_utc"),
                        "Currency": data.get("currency") or "AED",
                    }
                    self.redis_client.rpush(backend_queue_key, json.dumps(backend_record))
        except Exception as e:
            logger.warning("Error pushing item to Redis: %s", e)

        return item

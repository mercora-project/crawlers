from dataclasses import asdict, is_dataclass
import json
import logging
from pathlib import Path
from typing import Any
from itemadapter import ItemAdapter

logger = logging.getLogger("JsonLinesPipeline")


class JsonLinesPipeline:
    def open_spider(self, spider):
        output_path = getattr(spider, "output_file", None)
        if not output_path:
            spider_name = getattr(spider, "name", "")
            if spider_name in ("products", "product_details"):
                output_path = Path("data/products.jsonl")
            else:
                output_path = Path("data/discovered_urls.jsonl")
        else:
            output_path = Path(output_path)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        self.file = open(output_path, "a", encoding="utf-8")
        self.seen_keys = set()
        logger.info("JsonLinesPipeline writing to %s", output_path)

    def close_spider(self, spider):
        if hasattr(self, "file") and self.file:
            self.file.close()

    def process_item(self, item: Any, spider):
        data = asdict(item) if is_dataclass(item) else ItemAdapter(item).asdict()
        country = data.get("country_code", "ae")
        sku = data.get("sku", "")
        dedup_key = f"{country}:{sku}"

        if dedup_key not in self.seen_keys:
            self.seen_keys.add(dedup_key)
            line = json.dumps(data, ensure_ascii=False) + "\n"
            self.file.write(line)
            self.file.flush()

        return item

# Noon Crawler Guide & Specification

**Status:** Production  
**Markets Supported:** United Arab Emirates (`ae`), Saudi Arabia (`sa`), Egypt (`eg`)  
**Base Domain:** `https://www.noon.com`  
**Store UUID:** `22222222-2222-2222-2222-222222222222`  

---

## 1. Overview

The Noon crawler extracts e-commerce product listings, real-time pricing, stock availability, and specifications from Noon across the UAE, Saudi Arabia, and Egypt.

It operates using two Scrapy spiders under `crawlers/noon/noon/noon/spiders/`:
1. **`category_urls`** (`category_url_spider.py`): Phase 1 URL & SKU discovery across taxonomy trees and leaf subcategories.
2. **`products`** (`product_detail_spider.py`): Phase 2 rich extraction of model numbers, winning Buy Box offers, prices, and specifications.

---

## 2. Noon Internal Catalog API

Rather than relying purely on heavy HTML rendering, the crawler leverages Noon's internal catalog endpoints with TLS browser fingerprinting (`curl_cffi` impersonating `chrome120`).

### Product Detail Endpoint
```http
GET https://www.noon.com/_svc/catalog/api/v1/product/{sku}
Headers:
  Accept: application/json
  X-Platform: web
  X-Locale: en-ae  (or en-sa for KSA, en-eg for Egypt)
```

**Key Data Extracted:**
* `product.product_title`: Full product name.
* `product.brand`: Brand attribution.
* `product.specifications`: Array of attribute key-value pairs (Model Number, RAM, Internal Memory, Color, Screen Size, etc.).
* `product.variants[0].offers[0]`:
  - `sale_price`: Active selling price.
  - `price`: Original crossed-out list price.
  - `store_name`: Winning 3P seller name.
  - `flags`: Contains `'fbn'` if Fulfilled by Noon (Express).
  - `is_buyable` & `stock`: Stock availability.
* `product.product_rating`: Star rating value and review count.
* `product.image_urls`: High-resolution CDN images (`https://f.nooncdn.com/p/...`).
* `canonical_url`: Canonical product URL slug.

### Search / Category Pagination Endpoint
```http
GET https://www.noon.com/_svc/catalog/api/v3/u/search?q={query}&limit=50&page={page}
Headers:
  Accept: application/json
  X-Platform: web
  X-Locale: en-ae
```

---

## 3. Configuration (`settings.json`)

Located at `crawlers/noon/noon/noon/settings.json`:

```json
{
  "crawler": {
    "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "impersonate": "chrome120",
    "max_pages_per_category": 1000,
    "items_per_page": 55,
    "request_delay_seconds": 1.0,
    "max_consecutive_empty_pages": 2,
    "crawl_subcategories": true,
    "timeout_seconds": 15,
    "proxy": null
  },
  "storage": {
    "output_file": "data/discovered_urls.jsonl",
    "products_output_file": "data/products.jsonl",
    "save_to_redis": true,
    "push_to_backend_queue": true,
    "backend_queue_key": "mercora:scraped_listings_queue",
    "redis_host": "localhost",
    "redis_port": 6379,
    "redis_db": 0,
    "redis_key_prefix": "mercora:noon"
  },
  "countries": [
    { "code": "ae", "name": "United Arab Emirates", "prefix": "uae-en", "locale": "en-ae", "currency": "AED", "store_id": "22222222-2222-2222-2222-222222222222", "enabled": true },
    { "code": "sa", "name": "Saudi Arabia", "prefix": "saudi-en", "locale": "en-sa", "currency": "SAR", "store_id": "22222222-2222-2222-2222-222222222222", "enabled": true },
    { "code": "eg", "name": "Egypt", "prefix": "egypt-en", "locale": "en-eg", "currency": "EGP", "store_id": "22222222-2222-2222-2222-222222222222", "enabled": true }
  ],
  "categories": [
    { "id": "electronics", "name": "Electronics & Mobiles", "category_path": "electronics-and-mobiles", "search_query": "electronics", "enabled": true },
    { "id": "mda_clp", "name": "Major Domestic Appliances (MDA)", "category_path": "home-and-kitchen/home-appliances-31235/large-appliances", "search_query": "large appliances", "enabled": true }
  ]
}
```

---

## 4. Operational Commands (`runner.py`)

Run commands from `/home/kian/my-projects/Mercora/crawlers/noon/noon` (or using `uv run runner.py` inside `crawlers/noon/noon/noon`):

### A. Run Both Spiders Concurrently (Single Command)
```bash
# Spawns Phase 1 (Discovery) and Phase 2 (Products) simultaneously
uv run runner.py --spider all

# Run both with specific country and rate limit
uv run runner.py --spider all --countries ae --delay 0.5 --idle-timeout 60
```
* **Phase 1** continuously navigates catalog categories and streams newly discovered SKUs into Redis `mercora:noon:ae:urls_to_crawl`.
* **Phase 2** continuously pops SKUs from the queue, fetches details from Noon's catalog API, and streams rich payloads to `mercora:scraped_listings_queue`.
* If the queue is temporarily empty, Phase 2 waits up to `--idle-timeout` (default: 30s) before shutting down.
* Pressing `Ctrl+C` sends graceful termination signals to both child processes.

### B. Run in Separate Terminals (Multi-Process / Microservice Pattern)
```bash
# Terminal 1: Producer (Discovery Spider)
uv run runner.py --spider category_urls --countries ae

# Terminal 2: Consumer (Product Detail Spider)
uv run runner.py --spider products --idle-timeout 60
```

### C. Targeted / Ad-Hoc Product Extraction
```bash
# Scrape single SKU for verification
uv run runner.py --spider products --sku N70105592V

# Scrape next 100 targets from Redis queue
uv run runner.py --spider products --limit 100

# Scrape from local discovered_urls.jsonl file
uv run runner.py --spider products --input-file data/discovered_urls.jsonl --limit 500
```

---

## 5. Redis Queue & Data Streams

* **`mercora:noon:{country}:discovered_skus`**: Redis Set preventing duplicate discovery (currently holds ~72,847 SKUs).
* **`mercora:noon:{country}:urls_to_crawl`**: Redis FIFO List holding pending SKUs to scrape.
* **`mercora:noon:{country}:crawled_skus`**: Redis Set tracking scraped products.
* **Auto-Recovery**: If `urls_to_crawl` is ever interrupted or drained, the spider automatically performs an ultra-fast Redis `SDIFF` (`discovered_skus` - `crawled_skus`) and re-queues any pending SKUs instantly.
* **`mercora:scraped_listings_queue`**: FIFO List consumed by .NET [`ListingIngestionWorker`](file:///home/kian/my-projects/Mercora/backend/src/Mercora.Worker/ListingIngestionWorker.cs) for PostgreSQL SCD Type 2 price updates.

---

## 6. The 5 Golden Classification Signals

To ensure **>95% classification precision** during multi-retailer entity resolution (e.g. matching Noon items with Amazon ASINs), `product_detail_spider.py` formats `RawAttributesJson` into the standard 5-signal classification envelope:

```json
{
  "category_path": "Electronics & Mobiles > Tablets & Accessories > Tablets",
  "breadcrumbs": ["Electronics & Mobiles", "Tablets & Accessories", "Tablets"],
  "model_number": "Redmi Pad 2",
  "mpn": "25040RP0AG",
  "model_name": "Redmi Pad 2",
  "condition": "New",
  "variant_dimensions": {
    "color": "Lavender Purple",
    "storage": "256 GB",
    "screen_size": "11 in"
  },
  "images": [
    "https://f.nooncdn.com/p/pzsku/Z4FD7A2A2E2A0BDD2B4D6Z/45/_/1786445992/88313486-6138-4933-9868-af479a94d358.jpg"
  ],
  "feature_bullets": [
    "11\" 2.5K Crystal-clear display",
    "Massive 9000mah battery",
    "Advanced Helio G100-Ultra"
  ],
  "family_id": null,
  "specs": {
    "Battery Size": "9000 mAh",
    "RAM Size": "8 GB",
    "Internal Memory": "256 GB"
  }
}
```

This envelope is ingested directly into PostgreSQL `store_listings.raw_attributes` (`jsonb`) without any database migrations, and consumed by `ListingIngestionWorker` to trigger Tier 2 `SpecFingerprint` matching.

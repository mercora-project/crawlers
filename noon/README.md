# Mercora Noon Crawler

High-performance, category-filtered URL discovery and product update spiders for **Noon** across UAE (`ae`), Saudi Arabia (`sa`), and Egypt (`eg`).

---

## Project Structure

```
crawlers/noon/
├── pyproject.toml
├── uv.lock
├── README.md
└── noon/
    ├── scrapy.cfg
    ├── data/
    │   └── discovered_urls.jsonl           # Output dataset
    └── noon/
        ├── settings.json                   # User configuration (categories, countries, limits)
        ├── settings.py                     # Scrapy settings & pipeline registrations
        ├── items.py                        # Scrapy item models (DiscoveredUrlItem, ProductDetailItem)
        ├── client.py                       # HTTP client with curl-cffi TLS fingerprinting & API fallback
        ├── middlewares.py                  # Downloader middleware
        ├── pipelines.py                    # JsonLinesPipeline & RedisQueuePipeline
        ├── runner.py                       # Standalone CLI entrypoint
        └── spiders/
            ├── __init__.py
            └── category_url_spider.py      # Spider #1: Category URL discovery spider
```

---

## 1. Configuration (`noon/settings.json`)

All target categories, country settings, pagination limits, and storage targets are configured in [`noon/settings.json`](noon/noon/settings.json):

```json
{
  "crawler": {
    "max_pages_per_category": 5,
    "items_per_page": 50,
    "request_delay_seconds": 1.0,
    "timeout_seconds": 15,
    "proxy": null
  },
  "storage": {
    "output_file": "data/discovered_urls.jsonl",
    "save_to_redis": true,
    "redis_host": "localhost",
    "redis_port": 6379,
    "redis_db": 0,
    "redis_key_prefix": "mercora:noon"
  },
  "countries": [
    { "code": "ae", "name": "United Arab Emirates", "prefix": "uae-en", "locale": "en-ae", "currency": "AED", "enabled": true },
    { "code": "sa", "name": "Saudi Arabia", "prefix": "saudi-en", "locale": "en-sa", "currency": "SAR", "enabled": true },
    { "code": "eg", "name": "Egypt", "prefix": "egypt-en", "locale": "en-eg", "currency": "EGP", "enabled": true }
  ],
  "categories": [
    { "id": "electronics", "name": "Electronics & Mobiles", "category_path": "electronics-and-mobiles", "search_query": "electronics", "enabled": true },
    { "id": "kitchen_dining", "name": "Kitchen & Dining", "category_path": "home-and-kitchen/kitchen-and-dining", "search_query": "kitchen and dining", "enabled": true },
    { "id": "home_appliances", "name": "Home Appliances", "category_path": "home-and-kitchen/home-appliances-31235", "search_query": "home appliances", "enabled": true },
    { "id": "mda_clp", "name": "Major Domestic Appliances (MDA)", "category_path": "home-and-kitchen/home-appliances-31235/large-appliances", "search_query": "large appliances", "enabled": true }
  ]
}
```

---

## 2. Running the Crawler

From `crawlers/noon/noon`:

### A. Via Scrapy CLI
```bash
# Run all enabled countries and categories using settings.json
scrapy crawl category_urls

# Run with overrides (e.g. max 2 pages, UAE only, electronics only)
scrapy crawl category_urls -a max_pages=2 -a countries=ae -a categories=electronics
```

### B. Via Runner Script
```bash
# Run directly
python noon/runner.py

# Run with overrides
python noon/runner.py --max-pages 2 --countries ae,sa --categories electronics,mda_clp
```

---

## 3. Storage Outputs

1. **JSONL File**: `crawlers/noon/noon/data/discovered_urls.jsonl`
   Each record contains:
   - `sku`: Product SKU (e.g. `N70437668V`)
   - `url`: Canonical PDP URL without volatile query parameters
   - `title`: Product title
   - `category_id`: Target category identifier
   - `country_code`: `ae`, `sa`, or `eg`
   - `currency`: `AED`, `SAR`, or `EGP`
   - `discovered_at_utc`: UTC ISO 8601 timestamp

2. **Redis Integration**:
   - Set: `mercora:noon:{country}:discovered_skus` (ensures deduplication)
   - Queue: `mercora:noon:{country}:urls_to_crawl` (ready for Spider #2 product updates)

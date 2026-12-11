# Mercora Crawler Architecture & Engineering Guide

**Version:** 1.0  
**Status:** Active Production Blueprint  
**Target Systems:** UAE (`AE`), Saudi Arabia (`SA`), Egypt (`EG`)  
**Stores:** Amazon, Noon, Sharaf DG, Carrefour, Lulu, and future GCC retailers.  

---

## 1. Executive Overview & Philosophy

The Mercora crawler system is an enterprise-grade web scraping and real-time ingestion pipeline designed to feed the Mercora Data-as-a-Service (DaaS) catalog engine.

### The Core Architectural Principle: Decouple Extraction from Processing & Transport
In naive scraping setups, each spider handles its own selectors, its own regexes, its own storage, and its own database connections. This creates massive code duplication and inconsistent data models.

In Mercora, scraping is strictly partitioned into two separate concerns:
1. **Store-Specific Scrapers (The Adapters)**: Know *how* to extract raw data from a specific website (e.g. Amazon's ASINs & CSS selectors, Noon's internal catalog API).
2. **Shared Crawler Core (`crawlers/common`)**: Owns the canonical contracts, data normalization (`tools.py`), infrastructure connections (`services/`), and queue transport into the .NET Ingestion Worker.

```mermaid
flowchart TD
    subgraph Store Adapters
        NoonSpider[Noon Spiders]
        AmazonSpider[Amazon Spiders]
        SharafSpider[Sharaf DG Spiders]
        OtherSpider[Future Retailers...]
    end

    subgraph "crawlers/common (Shared Core)"
        Tools[tools.py: Normalization & Cleaning]
        Contracts[contracts.py: Canonical DTOs]
        Services[services/: Redis & HTTP Sessions]
        Pipelines[pipelines/: JSONL & Queue Pusher]
    end

    subgraph "Mercora Ingestion Backbone"
        RedisQueue[(Redis: mercora:scraped_listings_queue)]
        Worker[.NET 10 ListingIngestionWorker]
        Postgres[(PostgreSQL 17 SCD Type 2)]
        Elastic[(Elasticsearch 9.x Matcher)]
    end

    StoreAdapters --> Tools
    Tools --> Contracts
    Contracts --> Pipelines
    Pipelines --> RedisQueue
    RedisQueue --> Worker
    Worker --> Postgres
    Worker --> Elastic
```

---

## 2. Directory & Package Structure

The `crawlers/` directory is organized as a modular monorepo:

```
crawlers/
├── CRAWLER_GUIDE.md               # This architecture and operations guide
├── common/                        # Reusable core library (mercora-crawlers-common)
│   ├── pyproject.toml             # Package definition
│   ├── contracts.py               # Canonical data classes matching C# records
│   ├── tools.py                   # Pure, unit-tested data processing functions
│   ├── services/                  # Infrastructure adapters
│   │   ├── __init__.py
│   │   ├── redis_service.py       # Queue management, deduplication sets
│   │   ├── http_client.py         # curl_cffi session, TLS spoofing, retries
│   │   └── postgres_service.py    # Direct database lookup utilities
│   ├── pipelines/                 # Universal Scrapy item pipelines
│   │   ├── __init__.py
│   │   ├── jsonl_pipeline.py      # Resilient JSON Lines exporter
│   │   └── backend_queue_pipeline.py # Enqueues to mercora:scraped_listings_queue
│   └── tests/                     # Unit tests for tools, parsers, and services
│       ├── __init__.py
│       └── test_tools.py
├── noon/                          # Noon-specific crawler
│   ├── pyproject.toml
│   └── noon/
│       ├── client.py              # Noon API & HTML extractor
│       ├── settings.json          # Target categories, countries, throttles
│       ├── runner.py              # CLI entry point
│       └── spiders/
│           ├── category_url_spider.py # Phase 1: URL & SKU discovery
│           └── product_detail_spider.py # Phase 2: Rich product details
└── amazon/                        # Amazon-specific crawler
    ├── pyproject.toml
    └── amazon/
        ├── client.py              # Amazon page parser & session
        ├── settings.json
        ├── runner.py
        └── spiders/
            ├── category_url_spider.py # Phase 1: Bestseller & search discovery
            └── product_detail_spider.py # Phase 2: ASIN product extraction
```

---

## 3. The 2-Phase Crawling Pattern

All store crawlers in Mercora follow an identical 2-phase lifecycle. Never combine deep product extraction with wide category crawling in a single spider.

```mermaid
sequenceDiagram
    autonumber
    participant Target as Target Website
    participant P1 as Phase 1: Discovery Spider
    participant Redis as Redis Service
    participant P2 as Phase 2: Products Spider
    participant Backend as .NET Worker & DB

    Note over P1,Target: Phase 1: High-Speed Discovery
    P1->>Target: Paginate Categories / Search Nodes
    Target-->>P1: Category JSON / HTML Items
    P1->>Redis: SADD mercora:{store}:{country}:discovered_skus
    P1->>Redis: RPUSH mercora:{store}:{country}:urls_to_crawl
    P1->>P1: Flush data/discovered_urls.jsonl

    Note over P2,Backend: Phase 2: Deep Extraction & Ingestion
    P2->>Redis: LPOP mercora:{store}:{country}:urls_to_crawl
    P2->>Target: Fetch PDP / Catalog API by SKU
    Target-->>P2: Product Data & Winning Offer
    P2->>P2: tools.py (clean title, parse price, normalize specs, extract MPN)
    P2->>Redis: SADD mercora:{store}:{country}:crawled_skus
    P2->>Redis: RPUSH mercora:scraped_listings_queue (ScrapedListingRecord)
    Backend->>Redis: DequeueBatchAsync (500 items)
    Backend->>Backend: PostgreSQL Binary COPY & SCD Type 2
```

### Phase 1: URL & SKU Discovery (`category_urls`)
* **Goal**: Fast, lightweight sweep of the store's taxonomy tree to identify all valid SKUs/URLs.
* **Extraction**: SKU, canonical URL, Category ID, Category Name, Country Code.
* **Storage Output**:
  - Redis Set: `mercora:{store}:{country}:discovered_skus` (instant deduplication).
  - Redis List: `mercora:{store}:{country}:urls_to_crawl` (FIFO queue for Phase 2).
  - JSONL Backup: `data/discovered_urls.jsonl`.
* **Early Stop Logic**: If 2 consecutive pages return 0 new SKUs, break and proceed to next category/leaf.

### Phase 2: Rich Details & Ingestion (`products`)
* **Goal**: Deep extraction of attributes required for Entity Resolution and SCD Type 2 Price Tracking.
* **Input**: Pops targets from `mercora:{store}:{country}:urls_to_crawl` or reads local JSONL file.
* **Extraction**: Title, Brand, Model Name, Model Number / MPN, Selling Price, List Price, Currency, Winning 3P Seller, Stock status, Fulfilled by Store (FBN / Prime), Rating, Review Count, High-Res Images, and JSON Specifications.
* **Storage Output**:
  - JSONL File: `data/products.jsonl`.
  - Redis Set: `mercora:{store}:{country}:crawled_skus`.
  - Direct Backend Queue: `mercora:scraped_listings_queue` (consumed immediately by `ListingIngestionWorker`).

### The Two Operational Crawling Modes

Mercora operates crawlers in two distinct modes:

```mermaid
flowchart TD
    subgraph Mode A: Initial Ingestion (One-Time / Discovery)
        A1[Phase 1 Category Spider] --> A2[Discover All Store SKUs]
        A2 --> A3[Phase 2 Products Spider]
        A3 --> A4[Extract Full Specs, Brand, Images, Title]
        A4 --> A5[Store in DB & Open Initial Price Period]
    end

    subgraph Mode B: Periodic Price & Stock Refresh (Recurring SCD Type 2)
        B1[Background Scheduler / Worker] --> B2[Select Active SKUs from PostgreSQL]
        B2 --> B3[Enqueue to Redis: urls_to_crawl]
        B3 --> B4[Price Check Crawler]
        B4 --> B5[Extract Only: Price, InStock, Seller, BuyBox]
        B5 --> B6[tools.build_price_update_payload]
        B6 --> B7[PostgreSQL SCD Type 2: Confirm or Close/Open Period]
    end
```

1. **Mode A — Initial Catalog Ingestion (One-Time Full Scrape)**:
   - Scrapes the entire store catalog.
   - Extracts complete product specifications, descriptions, images, brand, and model numbers.
   - Used to populate master products for Entity Resolution and initialize the baseline price.

2. **Mode B — Periodic Price & Stock Refresh (Recurring Price History Updates)**:
   - Workers query existing active listings from PostgreSQL and push SKUs into Redis queue `mercora:{store}:{country}:urls_to_crawl`.
   - The price spider performs a lightweight fetch (often hitting internal APIs directly).
   - Only price, stock, seller, and Buy Box flags are extracted.
   - `tools.build_price_update_payload()` shapes the data.
   - Ingested via binary `COPY` where PostgreSQL compares the incoming price with the active `listing_price_periods`:
     - **Price unchanged**: Executes a fast sliding `last_confirmed_at = NOW()` update. **Zero new rows.**
     - **Price changed**: Closes the current period (`ended_at = NOW(), is_current = false`) and opens a new period, building continuous price history charts.

---

## 4. The Canonical Data Contract

All crawlers must produce records that serialize directly into Mercora's C# [`ScrapedListingRecord`](file:///home/kian/my-projects/Mercora/backend/src/Mercora.Application/Ingestion/ScrapedListingRecord.cs).

### Data Schema Mapping

| Python Field (`contracts.py`) | Backend C# Field (`ScrapedListingRecord`) | Type | Format / Constraints | Example |
| :--- | :--- | :--- | :--- | :--- |
| `store_id` | `StoreId` | `UUID` | 36-char string UUID of store in `stores` table | `"22222222-2222-2222-2222-222222222222"` |
| `store_sku` | `StoreSku` | `string` | External store SKU / ASIN (`COLLATE "C"`) | `"N70105592V"` / `"B0DHMN123X"` |
| `url` | `Url` | `string` | Canonical PDP URL (no tracking params) | `https://www.noon.com/uae-en/.../p/` |
| `raw_title` | `RawTitle` | `string` | Cleaned product title | `"iPhone 16 Pro Max 256GB Desert Titanium"` |
| `raw_brand` | `RawBrand` | `string?` | Brand name or null | `"Apple"` |
| `current_price` | `CurrentPrice` | `decimal?` | Actual price to buy right now | `3999.00` |
| `original_price` | `OriginalPrice` | `decimal?` | Crossed-out list price (was price) | `5099.00` |
| `in_stock` | `InStock` | `bool` | True if purchasable, False if sold out | `true` |
| `seller_name` | `SellerName` | `string?` | Winning Buy Box merchant name | `"Gadget Store"` |
| `is_prime_or_express`| `IsPrimeOrExpress` | `bool` | True if Fulfilled By Noon (FBN) or Amazon Prime | `true` |
| `raw_attributes_json`| `RawAttributesJson` | `string` | JSON string of key-value specifications | `{"RAM Size":"8 GB","Storage":"256 GB"}` |
| `crawled_at` | `CrawledAt` | `DateTimeOffset`| ISO 8601 UTC timestamp | `"2026-10-18T17:30:00.000000Z"` |
| `currency` | `Currency` | `string` | 3-letter ISO currency code | `"AED"`, `"SAR"`, `"EGP"` |

> [!IMPORTANT]
> The backend `JsonSerializer.Deserialize<ScrapedListingRecord>` expects **PascalCase** property names (`StoreId`, `StoreSku`, `CurrentPrice`, etc.) when reading from `mercora:scraped_listings_queue`. `contracts.py` handles this serialization automatically via `.to_backend_dict()`.

---

## 5. Shared Processing Engine (`tools.py`)

`tools.py` contains zero network calls. It is a pure, functional library for cleaning and standardizing messy scraping output before serialization.

### Core Processing Functions:

1. **`parse_price(raw_val, currency=None) -> (Optional[float], Optional[float])`**
   - Strips currency labels (`AED`, `SAR`, `EGP`, `USD`, `EGP`), commas, spaces, and non-numeric artifacts.
   - Converts Eastern Arabic numerals (`١`, `٢`, `٣` $\to$ `1`, `2`, `3`).
   - Handles European format decimals (`3.499,00` $\to$ `3499.00`).
   - Detects price ranges (`350 - 400` $\to$ chooses lowest active selling price).

2. **`clean_title(title: str) -> str`**
   - Unescapes HTML entities (`&amp;` $\to$ `&`, `&#39;` $\to$ `'`).
   - Strips promotional banners (`"HOT DEAL"`, `"[Limited Edition]"`, `"BESTSELLER"`).
   - Collapses multiple whitespace and tabs into a single clean space.

3. **`canonicalize_url(url: str) -> str`**
   - Strips tracking parameters: `utm_*`, `ref`, `tag`, `qid`, `sr`, `spm`, `c`, `pf_rd_*`, `fbclid`, `gclid`.
   - Removes trailing session hashes and standardizes trailing slash.

4. **`normalize_specs(raw_dict: dict) -> dict`**
   - Trims whitespace and strips empty or null keys/values.
   - Normalizes storage and memory units: `"256gb"`, `"256 GB"`, `"256  gigabytes"` $\to$ `"256 GB"`.
   - Normalizes display dimensions and weights (`"6.9 in"`, `"227 g"`).

5. **`extract_model_and_mpn(title: str, specs: dict) -> Optional[str]`**
   - Searches specs for `model_number`, `model_name`, `mpn`, `manufacturer_part_number`.
   - Runs regex extraction against title for standard manufacturer model codes (e.g. `SM-S928B`, `MYWJ3AE/A`, `A3106`).

6. **`validate_gtin(barcode: str) -> bool`**
   - Validates GTIN-8, GTIN-12 (UPC-A), GTIN-13 (EAN-13), and GTIN-14.
   - Verifies mathematical check-digit calculation ($3\times$ alternating sum modulo 10).
   - Rejects dummy placeholder sequences (`000000000000`, `123456789012`).

7. **`calculate_discount_percent(current_price, original_price) -> Optional[float]`**
   - Matches PostgreSQL's exact discount formula: `round(((original - current) / original) * 100, 2)` when `original > current`.

8. **`calculate_price_change_percent(current_price, previous_price) -> Optional[float]`**
   - Calculates historical delta between price updates: `round(((current - previous) / previous) * 100, 2)`.

9. **`detect_price_change(new_price, old_price, new_currency, old_currency) -> (bool, diff, pct)`**
   - Determines if an SCD Type 2 price interval must be closed or if a sliding `last_confirmed_at` timestamp update is sufficient.

10. **`validate_price_sanity(new_price, previous_price, max_drop_percent=85.0, max_jump_multiplier=8.0) -> (bool, error_msg)`**
    - Protects the database from scraper glitches (e.g. accidental accessory scrape crashing a 4,000 AED phone to 40 AED, or 10x price jump).

11. **`build_price_update_payload(...) -> dict`**
    - Standardized builder for **Periodic Price & Stock Updates**: cleans raw prices, validates sanity against previous price, formats UTC timestamps, and shapes the payload for immediate SCD Type 2 ingestion.

12. **`build_full_listing_payload(...) -> dict`**
    - Standardized builder for **Initial Catalog Ingestion**: cleans titles, normalizes brands, formats specs, canonicalizes URLs, and builds the full `ScrapedListingRecord`.

---

## 6. Services & Infrastructure Layer (`services/`)

### 1. `RedisService` (`services/redis_service.py`)
Encapsulates all Redis interactions with resilient retry and fallback handling:
* **Connection Pool**: Reusable pool connecting to `localhost:6379` (configurable via `REDIS_URL` or settings).
* **Discovery Queue**:
  - `push_discovered_urls(country_code, items)`
  - `pop_urls_to_crawl(country_code, batch_size) -> list`
  - `get_crawl_queue_length(country_code) -> int`
* **Deduplication**:
  - `is_discovered(country_code, sku) -> bool`
  - `mark_discovered(country_code, sku)`
  - `mark_crawled(country_code, sku)`
* **Backend Ingestion**:
  - `push_to_backend_queue(record_dict)`: Directly queues items into `mercora:scraped_listings_queue`.

### 2. `HttpClient` (`services/http_client.py`)
Built on `curl_cffi` to defeat cloudflare/waf TLS fingerprinting:
* **Browser Impersonation**: Uses `chrome120` JA3/JA4 TLS handshake spoofing.
* **Header Hygiene**: Sets proper `Accept`, `Accept-Language`, `Sec-Ch-Ua`, `Sec-Fetch-Site`.
* **Automatic Retries**: Exponential backoff (`1.5s`, `3.0s`, `6.0s`) on connection drops.
* **Country Proxy Routing**: Routes requests through country-specific residential/datacenter proxy gateways when configured.

---

## 7. Universal Command-Line Contract (`runner.py`)

Every crawler project must provide a `runner.py` implementing this exact CLI interface:

```bash
# 1. Run Phase 1 Discovery
python -m {store}.runner --spider category_urls --countries ae,sa --max-pages 50

# 2. Run Phase 2 Products from Redis Queue
python -m {store}.runner --spider products --from-redis --limit 1000 --delay 0.5

# 3. Run Phase 2 Products from Local JSONL File
python -m {store}.runner --spider products --input-file data/discovered_urls.jsonl --limit 500

# 4. Scrape Single SKU / ASIN for testing
python -m {store}.runner --spider products --sku N70105592V

# 5. Scrape specific list of SKUs
python -m {store}.runner --spider products --skus N70105592V,N70437668V
```

---

## 8. Step-by-Step Guide to Adding a New Store Crawler

When adding a new store (e.g. Amazon, Sharaf DG, Carrefour):

1. **Create Store Directory**: `crawlers/{store_name}/`
2. **Add `pyproject.toml`**: Reference `../common` as an editable or local dependency.
3. **Register Store in DB**: Verify the store exists in PostgreSQL `stores` table and obtain its `UUID`.
4. **Create `settings.json`**:
   - Configure supported countries (`ae`, `sa`, `eg`), local currencies, and `store_id`.
   - Configure category paths and root landing URLs.
5. **Implement `client.py`**:
   - Subclass or use `HttpClient`.
   - Implement `fetch_category_items(country, category, page)`.
   - Implement `fetch_product_detail(sku, country, url)`.
   - Use `tools.py` to normalize extracted prices, specs, and clean URLs.
6. **Implement Spiders**:
   - `spiders/category_url_spider.py` (inherits from Scrapy Spider, yields `DiscoveredItem`).
   - `spiders/product_detail_spider.py` (inherits from Scrapy Spider, yields `ProductDetailItem`).
7. **Enable Pipelines**:
   - `common.pipelines.JsonLinesPipeline` (order 300)
   - `common.pipelines.BackendQueuePipeline` (order 400)
8. **Write Runner**: Copy standard `runner.py` structure.
9. **Verify Against Ingestion Worker**: Run crawler on 5 items and verify `.NET ListingIngestionWorker` consumes them and creates records in PostgreSQL `store_listings`.

---

## 9. The 5 Golden Classification Signals (For 95%+ Catalog Precision)

To achieve **>95% precision** in product matching and entity resolution across stores (e.g. matching Noon with Amazon), every crawler must enrich `raw_attributes` into a standardized **Classification Envelope**:

```json
{
  "category_path": "Electronics & Mobiles > Tablets & Accessories > Tablets",
  "breadcrumbs": ["Electronics & Mobiles", "Tablets & Accessories", "Tablets"],
  "model_number": "VHU5937EN",
  "model_name": "Redmi Pad 2",
  "mpn": "25040RP0AG",
  "condition": "New",
  "variant_dimensions": {
    "color": "Lavender Purple",
    "storage": "256 GB",
    "ram": "8 GB",
    "screen_size": "11 in"
  },
  "images": [
    "https://f.nooncdn.com/p/v1698745/N70184074V_1.jpg"
  ],
  "feature_bullets": [
    "11-inch 2.5K display",
    "MediaTek Helio G100-Ultra"
  ],
  "family_id": "F-N70184074V",
  "specs": {
    "Battery Size": "9000 mAh",
    "Screen Size": "11 in"
  }
}
```

### Why This Achieves >95% Accuracy Without Database Schema Alterations
1. **Zero Database Breaking Changes**:
   - `store_listings.raw_attributes` is a PostgreSQL `jsonb` column.
   - It stores the entire envelope natively without needing DDL migrations or adding dozens of columns.
2. **Instant Tier 2 Match**:
   - [`ListingIngestionWorker.cs`](file:///home/kian/my-projects/Mercora/backend/src/Mercora.Worker/ListingIngestionWorker.cs) extracts `model_number`, `mpn`, and `category_path` from `raw_attributes`.
   - Passes them directly to `ResolveListingMatchCommand`, immediately unlocking Tier 2 `SpecFingerprint` (98% confidence).
3. **Prevents Accessory False Positives**:
   - `category_path` / `breadcrumbs` ensures phone cases and accessories are never falsely matched to actual phones.
4. **Prevents Variant Collapse**:
   - `variant_dimensions` (`storage`, `color`, `ram`) ensures a 128GB phone and a 512GB phone are never grouped under the same SKU.
5. **Multi-Modal Visual Classification**:
   - `images` allows multi-modal embedding models (e.g. CLIP) to visually match products in non-technical categories (toys, fashion, home decor) where model numbers do not exist.

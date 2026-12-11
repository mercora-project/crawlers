# Mercora Crawler Architecture & Engineering Guide

## 1. Standalone Per-Store Architecture

Every store crawler under `crawlers/` is a **100% standalone Scrapy project** with its own `pyproject.toml`, `uv.lock`, and isolated `.venv`. There are no shared packages or cross-project imports.

All configuration lives in each project's `settings.py` (using native Python dicts and `os.getenv()`).

All HTTP traffic flows through real `scrapy.Request`s handled by:
- `AsyncioSelectorReactor` (`twisted.internet.asyncioreactor.AsyncioSelectorReactor`)
- Async `CurlCffiDownloaderMiddleware` (`curl_cffi.requests.AsyncSession`, default `impersonate="chrome"`, supporting all HTTP methods via `session.request(...)`)
- Scrapy native `RetryMiddleware`, `AutoThrottle`, and `DOWNLOAD_DELAY`

---

## 2. Directory Structure (`crawlers/noon/`)

```text
crawlers/
├── docs/
│   ├── CRAWLER_GUIDE.md
│   ├── NOON_CRAWLER.md
│   └── README.md
├── gcc_local_storefronts.json
└── noon/
    ├── .python-version
    ├── README.md
    ├── pyproject.toml
    ├── uv.lock
    ├── scrapy.cfg
    ├── tests/
    │   ├── test_tools.py
    │   └── test_parsers.py
    └── noon/
        ├── __init__.py
        ├── settings.py
        ├── items.py
        ├── middlewares.py
        ├── pipelines.py
        ├── parsers.py
        ├── services/
        │   ├── __init__.py
        │   ├── contracts.py
        │   ├── redis_service.py
        │   └── tools.py
        └── spiders/
            ├── __init__.py
            ├── category_url_spider.py
            └── product_detail_spider.py
```

---

## 3. The 2-Phase Crawling Pattern

1. **Phase 1 (`category_urls`)**: Queries catalog search APIs (and optional leaf subcategories) to discover SKUs and push deduplicated targets to `mercora:noon:{country}:urls_to_crawl`.
2. **Phase 2 (`products`)**: Pops targets from Redis via `spider_idle` batching (or static `-a` / JSONL inputs), fetches product details via `scrapy.Request`, and pushes `ScrapedListingRecord` JSON payloads to `mercora:scraped_listings_queue` for the .NET `ListingIngestionWorker`.

---

## 4. Canonical Backend Queue Contract (`mercora:scraped_listings_queue`)

`noon/services/contracts.py` (`ScrapedListingRecord`) enforces the exact PascalCase JSON contract expected by the .NET backend:

- `StoreId` (UUID string per store/country)
- `StoreSku`
- `Url`
- `RawTitle`
- `RawBrand`
- `CurrentPrice`
- `OriginalPrice`
- `InStock`
- `SellerName`
- `IsPrimeOrExpress`
- `RawAttributesJson` (includes `category_path`, `breadcrumbs`, `model_number`, `mpn`, `gtin`, `variant_dimensions` with `regional_spec`, `images`, `specs`)
- `CrawledAt` (UTC ISO-8601)
- `Currency`

---

## 5. Proxy & Session Rotation (`CurlCffiDownloaderMiddleware`)

- Reads proxy template from the `MERCORA_PROXY_AE` environment variable (configurable via `PROXY_ENV_VAR` in `settings.py`, with fallback to `request.meta["proxy"]` or `CURL_CFFI_PROXY`). Never hardcode credentials in source files.
- Supports `{session_id}` placeholder substitution (e.g., `http://user-session-{session_id}:pass@host:port`).
- Rotates `AsyncSession` and regenerates `session_id` on `request.meta["rotate_session"]`, every `PROXY_ROTATE_EVERY` requests (default `50`), on `{403, 429, 503}`, or on network/TLS exceptions.
- Strips `content-encoding`, `content-length`, and `transfer-encoding` headers since `curl_cffi` decompresses bodies automatically.

---

## 6. Native Scrapy CLI Usage

Run from inside `crawlers/noon/`:

```bash
# Phase 1: Discover category URLs
uv run scrapy crawl category_urls -a countries=ae -a categories=small_appliances -a max_pages=15 -a subcategories=false

# Phase 2: Consume Redis queue
uv run scrapy crawl products -a countries=ae -a from_redis=true -a limit=100 -a idle_timeout=30

# Phase 2: Re-queue uncrawled discovered SKUs explicitly before consuming
uv run scrapy crawl products -a countries=ae -a from_redis=true -a recover=true

# Phase 2: Local dry run (skip Redis, export to JSONL via Scrapy feed export)
uv run scrapy crawl products -a sku=N70105592V -s SAVE_TO_REDIS=False -O data/products.jsonl

# Override download delay via Scrapy setting
uv run scrapy crawl products -a from_redis=true -s DOWNLOAD_DELAY=1.5

# Concurrent Phase 1 + Phase 2 (run in separate terminals/processes)
# Terminal 1:
uv run scrapy crawl category_urls -a countries=ae -a max_pages=10
# Terminal 2:
uv run scrapy crawl products -a countries=ae -a from_redis=true -a idle_timeout=60
```

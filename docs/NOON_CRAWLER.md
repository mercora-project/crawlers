# Noon.com Standalone Scrapy Crawler

## 1. Overview

`crawlers/noon/` is a standalone Scrapy project targeting **Noon.com UAE (`ae`, `AED`)**. All configuration (countries, categories, Redis connection, concurrency, and proxy settings) lives in `noon/settings.py`.

---

## 2. Spiders

- **`category_urls` (`CategoryUrlSpider`)**:
  - Uses API-first discovery (`https://www.noon.com/_svc/catalog/api/v3/u/search`) with `X-Platform: web` and `X-Locale: en-ae`.
  - Only fetches category HTML when `-a subcategories=true` is enabled to extract leaf category slugs via `parse_subcategory_links()`.
  - Paginates via chained `scrapy.Request`s until empty or `MAX_CONSECUTIVE_EMPTY_PAGES` consecutive pages yield 0 new SKUs.
  - Arguments: `-a countries=ae -a categories=small_appliances -a max_pages=15 -a subcategories=false -a save_to_redis=true`
- **`products` (`ProductDetailSpider`)**:
  - Queries `https://www.noon.com/_svc/catalog/api/v1/product/{sku}` via `scrapy.Request`.
  - Falls back to HTML PDP `scrapy.Request` only on non-block errors (e.g., `404` or invalid JSON). On `403`/`429`, Scrapy's `RetryMiddleware` retries with a rotated `AsyncSession`.
  - Rejects empty or blocked responses (`parse_product_api_response` / `parse_product_html_fallback` return `None`).
  - Streams from Redis (`mercora:noon:ae:urls_to_crawl`) via non-blocking `signals.spider_idle` batching.
  - Redis backfill (`SDIFF(discovered_skus, crawled_skus)`) is gated behind `-a recover=true`.
  - Arguments: `-a sku=... -a skus=... -a url=... -a input_file=... -a from_redis=true -a recover=false -a limit=100 -a idle_timeout=30 -a countries=ae -a save_to_redis=true -a push_to_backend_queue=true`

---

## 3. Configuration & Environment

- **Settings**: Configured in `noon/settings.py` (`COUNTRIES`, `CATEGORIES`, `REDIS_HOST`, `REDIS_PORT`, `REDIS_DB`, `SAVE_TO_REDIS`, `PUSH_TO_BACKEND_QUEUE`).
- **Proxy**: Set `MERCORA_PROXY_AE` in your environment (supports `{session_id}` placeholder).
- **Concurrency & Throttling**: Configured in `noon/settings.py` (`CONCURRENT_REQUESTS = 4`, `DOWNLOAD_DELAY = 0.5`, `AUTOTHROTTLE_ENABLED = True`, `RETRY_TIMES = 3`). Override at runtime with `-s DOWNLOAD_DELAY=1.5`.
- **Pipeline & Exports**:
  - `RedisIngestionPipeline` (`400`): Reads settings via `from_crawler` and pushes discovered items to `mercora:noon:{country}:urls_to_crawl` and `ScrapedListingRecord` payloads to `mercora:scraped_listings_queue`.
  - Use Scrapy's native `-O <path>.jsonl` / `-o <path>.jsonl` for JSONL file exports.

---

## 4. Development & Testing

```bash
cd crawlers/noon
uv sync
uv run pytest
uv run scrapy list
```

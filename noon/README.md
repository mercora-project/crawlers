# Mercora Noon Crawler

Standalone Scrapy crawler for **Noon.com** (`ae` enabled by default).

## Setup

```bash
uv sync
```

## Proxy Configuration

Set `MERCORA_PROXY_AE` in your shell environment (optional `{session_id}` placeholder supported for automatic session rotation):

```bash
export MERCORA_PROXY_AE="http://user-session-{session_id}:pass@proxy-host:port"
```

## Running

```bash
# List spiders
uv run scrapy list

# Phase 1: Discover product URLs/SKUs
uv run scrapy crawl category_urls -a countries=ae -a categories=electronics -a max_pages=15 -a subcategories=false

# Phase 2: Scrape product details from Redis queue
uv run scrapy crawl products -a countries=ae -a from_redis=true -a limit=100 -a idle_timeout=30

# Phase 2: Re-queue uncrawled discovered SKUs before consuming
uv run scrapy crawl products -a countries=ae -a from_redis=true -a recover=true

# Phase 2: Local dry run (skip Redis) exporting JSONL via Scrapy feed export
uv run scrapy crawl products -a sku=N70105592V -a save_to_redis=false -a push_to_backend_queue=false -O data/products.jsonl

# Concurrent Phase 1 + Phase 2 (run in two terminals/processes)
# Terminal 1:
uv run scrapy crawl category_urls -a countries=ae -a max_pages=10
# Terminal 2:
uv run scrapy crawl products -a countries=ae -a from_redis=true -a idle_timeout=60
```

## Tests

```bash
uv run pytest
```

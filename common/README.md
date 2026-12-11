# Mercora Crawlers Common Library

Shared core utilities, data normalizers, canonical contracts, and infrastructure services for all Mercora e-commerce scrapers.

## Modules:
- `common.contracts`: Data contracts matching C# `ScrapedListingRecord`.
- `common.tools`: Price parsing, specs normalization, URL canonicalization, MPN extraction, GTIN check-digit validation.
- `common.services`: Resilient Redis, HTTP, and PostgreSQL adapters.
- `common.pipelines`: Universal Scrapy pipelines for JSONL export and Redis backend streaming.

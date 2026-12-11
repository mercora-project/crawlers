# Mercora Crawler Documentation

Welcome to the documentation for Mercora's e-commerce scraping, normalization, and real-time ingestion pipeline.

---

## Documentation Index

| Document | Description |
| :--- | :--- |
| **[CRAWLER_GUIDE.md](CRAWLER_GUIDE.md)** | **Master Engineering & Architecture Blueprint**.<br>Covers the 2-phase crawling lifecycle, shared `common` module, data contracts, `tools.py` cleaning functions, Redis queues, and SCD Type 2 price-tracking rules. |
| **[NOON_CRAWLER.md](NOON_CRAWLER.md)** | **Noon Crawler Specification**.<br>Details Noon's catalog API endpoints, headers, settings, CLI runner options, and multi-country support (AE, SA, EG). |

---

## Key Directories

* **[`crawlers/common/`](file:///home/kian/my-projects/Mercora/crawlers/common)**: Shared core library (`mercora-crawlers-common`) containing `contracts.py`, `tools.py`, `services/`, and `pipelines/`.
* **[`crawlers/noon/`](file:///home/kian/my-projects/Mercora/crawlers/noon)**: Noon scraper implementation.
* **[`crawlers/amazon/`](file:///home/kian/my-projects/Mercora/crawlers/amazon)**: Amazon scraper implementation.
* **[`backend/docs/`](file:///home/kian/my-projects/Mercora/backend/docs)**: Backend database design, SCD Type 2 price periods, and architectural memory.

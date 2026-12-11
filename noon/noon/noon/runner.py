import argparse
import os
import signal
import subprocess
import sys
from pathlib import Path

# Ensure crawlers/noon/noon is in sys.path so 'noon' package is importable
project_root = Path(__file__).resolve().parents[1]
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

os.environ.setdefault("SCRAPY_SETTINGS_MODULE", "noon.settings")

from scrapy.crawler import CrawlerProcess
from scrapy.utils.project import get_project_settings

from noon.spiders.category_url_spider import CategoryUrlSpider
from noon.spiders.product_detail_spider import ProductDetailSpider


def run_concurrent(args):
    script_path = str(Path(__file__).resolve())
    python_bin = sys.executable

    # Build arguments for category discovery
    disc_args = [python_bin, script_path, "--spider", "category_urls"]
    if args.config:
        disc_args.extend(["--config", args.config])
    if args.countries:
        disc_args.extend(["--countries", args.countries])
    if args.categories:
        disc_args.extend(["--categories", args.categories])
    if args.max_pages:
        disc_args.extend(["--max-pages", str(args.max_pages)])
    if args.subcategories is not None:
        disc_args.append("--subcategories" if args.subcategories else "--no-subcategories")

    # Build arguments for product details
    prod_args = [python_bin, script_path, "--spider", "products"]
    if args.config:
        prod_args.extend(["--config", args.config])
    if args.countries:
        prod_args.extend(["--countries", args.countries])
    if args.limit:
        prod_args.extend(["--limit", str(args.limit)])
    if args.delay is not None:
        prod_args.extend(["--delay", str(args.delay)])
    if args.idle_timeout is not None:
        prod_args.extend(["--idle-timeout", str(args.idle_timeout)])
    if args.output_file:
        prod_args.extend(["--output-file", args.output_file])

    print("[Runner] Starting Discovery (Phase 1) and Products (Phase 2) concurrently...")
    print(f"[Runner] [1] Discovery Spider: {' '.join(disc_args)}")
    print(f"[Runner] [2] Product Detail Spider: {' '.join(prod_args)}")

    p_disc = subprocess.Popen(disc_args)
    p_prod = subprocess.Popen(prod_args)

    def shutdown(sig, frame):
        print("\n[Runner] Gracefully terminating both crawler processes...")
        p_disc.terminate()
        p_prod.terminate()
        try:
            p_disc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p_disc.kill()
        try:
            p_prod.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p_prod.kill()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    p_disc.wait()
    print(f"[Runner] Discovery spider finished with exit code {p_disc.returncode}.")
    print("[Runner] Waiting for product detail spider to drain remaining Redis queue items...")
    p_prod.wait()
    print(f"[Runner] Product detail spider finished with exit code {p_prod.returncode}.")


def run():
    parser = argparse.ArgumentParser(description="Run Noon Crawlers (Category URLs, Product Details, or Both Concurrently)")
    parser.add_argument(
        "--spider",
        choices=["category_urls", "products", "all"],
        default="products",
        help="Spider to run: 'category_urls' for discovery, 'products' for product details, or 'all' to spawn both concurrently (default: products)",
    )
    parser.add_argument("--config", help="Path to settings.json")
    parser.add_argument("--countries", help="Comma-separated country codes (e.g. ae,sa,eg)")

    # Category URL spider arguments
    parser.add_argument("--categories", help="Comma-separated category ids (e.g. electronics,mda_clp)")
    parser.add_argument("--max-pages", type=int, help="Max pages to crawl per category")
    parser.add_argument("--subcategories", dest="subcategories", action="store_true", default=None, help="Discover and crawl leaf subcategories")
    parser.add_argument("--no-subcategories", dest="subcategories", action="store_false", help="Only crawl root categories")

    # Product detail spider arguments
    parser.add_argument("--sku", help="Single product SKU to scrape")
    parser.add_argument("--skus", help="Comma-separated SKUs to scrape")
    parser.add_argument("--url", help="Single product URL to scrape")
    parser.add_argument("--input-file", help="Path to JSONL file containing discovered products")
    parser.add_argument("--from-redis", dest="from_redis", action="store_true", default=None, help="Read targets from Redis crawl queue")
    parser.add_argument("--limit", type=int, help="Maximum number of items to crawl")
    parser.add_argument("--delay", type=float, help="Delay between requests in seconds")
    parser.add_argument("--idle-timeout", type=float, default=30.0, help="Seconds to wait on empty Redis queue before stopping consumer (default: 30.0)")
    parser.add_argument("--output-file", help="Path to output JSONL file")

    args = parser.parse_args()

    if args.spider == "all":
        run_concurrent(args)
        return

    default_config = Path(__file__).resolve().parent / "settings.json"
    config_path = args.config if args.config else str(default_config)

    spider_args = {
        "config": config_path,
    }
    if args.countries:
        spider_args["countries"] = args.countries

    settings = get_project_settings()
    process = CrawlerProcess(settings)

    if args.spider == "category_urls":
        if args.categories:
            spider_args["categories"] = args.categories
        if args.max_pages:
            spider_args["max_pages"] = str(args.max_pages)
        if args.subcategories is not None:
            spider_args["subcategories"] = "true" if args.subcategories else "false"
        process.crawl(CategoryUrlSpider, **spider_args)
    else:
        if args.sku:
            spider_args["sku"] = args.sku
        if args.skus:
            spider_args["skus"] = args.skus
        if args.url:
            spider_args["url"] = args.url
        if args.input_file:
            spider_args["input_file"] = args.input_file
        if args.from_redis is not None:
            spider_args["from_redis"] = "true" if args.from_redis else "false"
        if args.limit:
            spider_args["limit"] = str(args.limit)
        if args.delay is not None:
            spider_args["delay"] = str(args.delay)
        if args.idle_timeout is not None:
            spider_args["idle_timeout"] = str(args.idle_timeout)
        if args.output_file:
            spider_args["output_file"] = args.output_file
        process.crawl(ProductDetailSpider, **spider_args)

    process.start()


if __name__ == "__main__":
    run()

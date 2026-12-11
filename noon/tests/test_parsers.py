import json
from noon.parsers import (
    parse_catalog_api_response,
    parse_product_api_response,
    parse_product_html_fallback,
    parse_subcategory_links,
)
from noon.services.contracts import ProductDetail, ScrapedListingRecord

AE_COUNTRY = {
    "code": "ae",
    "name": "United Arab Emirates",
    "prefix": "uae-en",
    "locale": "en-ae",
    "currency": "AED",
    "store_id": "22222222-2222-2222-2222-222222222222",
}


def test_parse_product_api_response_with_regional_spec_gtin_and_contract():
    api_payload = {
        "canonical_url": "/apple-iphone-16-pro-max-256gb-uae-version/N70105592V/p",
        "product": {
            "product_title": "Apple iPhone 16 Pro Max 256GB Desert Titanium 5G UAE Version (TDRA)",
            "brand": "apple",
            "gtin": "012345678905",
            "breadcrumbs": [
                {"name": "Home"},
                {"name": "Electronics & Mobiles"},
                {"name": "Mobiles"},
            ],
            "specifications": [
                {"name": "Color", "value": "Desert Titanium"},
                {"name": "Internal Memory", "value": "256gb"},
                {"name": "Model Number", "value": "MYWJ3AE/A, A3296"},
                {"name": "Version", "value": "UAE Version (TDRA)"},
            ],
            "variants": [
                {
                    "offers": [
                        {
                            "price": 5099,
                            "sale_price": 4699,
                            "store_name": "noon",
                            "flags": ["fbn", "express"],
                            "is_buyable": True,
                            "stock": 12,
                        }
                    ]
                }
            ],
            "product_rating": {"value": 4.8, "count": 210},
        },
    }

    parsed = parse_product_api_response(api_payload, country=AE_COUNTRY, sku="N70105592V")
    assert parsed is not None
    assert parsed["title"] == "Apple iPhone 16 Pro Max 256GB Desert Titanium 5G UAE Version (TDRA)"
    assert parsed["brand"] == "Apple"
    assert parsed["current_price"] == 4699.0
    assert parsed["original_price"] == 5099.0
    assert parsed["in_stock"] is True
    assert parsed["express_delivery"] is True

    raw_attrs = json.loads(parsed["raw_attributes_json"])
    assert raw_attrs["gtin"] == "012345678905"
    assert raw_attrs["variant_dimensions"]["regional_spec"] == "UAE_TDRA"
    assert raw_attrs["variant_dimensions"]["storage"] == "256 GB"
    assert raw_attrs["mpn"] == "A3296"

    detail = ProductDetail(
        sku=parsed["sku"],
        url=parsed["url"],
        title=parsed["title"],
        brand=parsed["brand"],
        model_number=parsed["model_number"],
        mpn=parsed["mpn"],
        current_price=parsed["current_price"],
        original_price=parsed["original_price"],
        currency=parsed["currency"],
        country_code=parsed["country_code"],
        in_stock=parsed["in_stock"],
        seller_name=parsed["seller_name"],
        express_delivery=parsed["express_delivery"],
        store_id=parsed["store_id"],
        raw_attributes_json=parsed["raw_attributes_json"],
        scraped_at_utc=parsed["scraped_at_utc"],
    )
    record = ScrapedListingRecord.from_product_detail(detail).to_backend_dict()
    assert list(record.keys()) == [
        "StoreId",
        "StoreSku",
        "Url",
        "RawTitle",
        "RawBrand",
        "CurrentPrice",
        "OriginalPrice",
        "InStock",
        "SellerName",
        "IsPrimeOrExpress",
        "RawAttributesJson",
        "CrawledAt",
        "Currency",
    ]
    assert record["StoreId"] == "22222222-2222-2222-2222-222222222222"
    assert record["Currency"] == "AED"


def test_parse_product_api_response_rejects_empty_product():
    assert parse_product_api_response({}, AE_COUNTRY, "N123") is None
    assert parse_product_api_response({"product": {"product_title": ""}}, AE_COUNTRY, "N123") is None


def test_parse_product_html_fallback_rejects_blocked_or_empty_html():
    assert parse_product_html_fallback("", AE_COUNTRY, "N123", "https://www.noon.com/uae-en/p/N123/") is None
    blocked_html = "<html><head><title>Access Denied</title></head><body>Cloudflare / Akamai block</body></html>"
    assert parse_product_html_fallback(blocked_html, AE_COUNTRY, "N123", "https://www.noon.com/uae-en/p/N123/") is None

    empty_title_ld = """
    <html><head>
    <script type="application/ld+json">{"@type": "Product", "name": "", "offers": {"price": 100}}</script>
    </head></html>
    """
    assert parse_product_html_fallback(empty_title_ld, AE_COUNTRY, "N123", "https://www.noon.com/uae-en/p/N123/") is None


def test_parse_product_html_fallback_valid_ld_json():
    html = """
    <html><head>
    <script type="application/ld+json">
    {
      "@type": "Product",
      "name": "Sony WH-1000XM5 Wireless Headphones",
      "brand": {"name": "sony"},
      "gtin13": "012345678905",
      "offers": {
        "price": 1199,
        "availability": "https://schema.org/InStock",
        "seller": {"name": "noon"}
      }
    }
    </script>
    </head></html>
    """
    parsed = parse_product_html_fallback(html, AE_COUNTRY, "N533", "https://www.noon.com/uae-en/p/N533/")
    assert parsed is not None
    assert parsed["title"] == "Sony WH-1000XM5 Wireless Headphones"
    assert parsed["brand"] == "Sony"
    assert parsed["current_price"] == 1199.0
    assert parsed["in_stock"] is True


def test_parse_catalog_api_response_and_subcategories():
    cat = {"id": "electronics", "name": "Electronics"}
    items = parse_catalog_api_response(
        {"hits": [{"sku": "N111", "name": "Phone", "url": "phone", "price": 999}]},
        country=AE_COUNTRY,
        category=cat,
    )
    assert len(items) == 1
    assert items[0]["url"] == "https://www.noon.com/uae-en/phone/N111/p/"

    html = '<a href="/uae-en/electronics-and-mobiles/mobiles/">Mobiles</a><a href="/uae-en/electronics-and-mobiles/mobiles/smartphones/">Smartphones</a>'
    leaves = parse_subcategory_links(html, AE_COUNTRY, "electronics-and-mobiles", only_leaves=True)
    assert leaves == ["electronics-and-mobiles/mobiles/smartphones"]


def test_spiders_initialize_from_project_settings(monkeypatch):
    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "noon.settings")
    from scrapy.crawler import Crawler
    from scrapy.utils.project import get_project_settings
    from noon.spiders.category_url_spider import CategoryUrlSpider
    from noon.spiders.product_detail_spider import ProductDetailSpider

    settings = get_project_settings()

    cat_crawler = Crawler(CategoryUrlSpider, settings)
    cat_spider = CategoryUrlSpider.from_crawler(
        cat_crawler,
        countries="ae",
        categories="small_appliances",
        max_pages="15",
        subcategories="false",
    )
    assert [c["code"] for c in cat_spider.target_countries] == ["ae"]
    assert [c["id"] for c in cat_spider.target_categories] == ["small_appliances"]
    assert cat_spider.max_pages == 15
    assert cat_spider.crawl_subcategories is False

    prod_crawler = Crawler(ProductDetailSpider, settings)
    prod_spider = ProductDetailSpider.from_crawler(
        prod_crawler,
        countries="ae",
        sku="N70105592V",
        from_redis="false",
    )
    assert list(prod_spider.target_countries.keys()) == ["ae"]
    assert prod_spider.sku_list == ["N70105592V"]
    assert prod_spider.idle_timeout == 30.0


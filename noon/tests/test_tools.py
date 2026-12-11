import pytest
from noon.services.contracts import ProductDetail, ScrapedListingRecord
from noon.services.tools import (
    build_price_update_payload,
    calculate_discount_percent,
    calculate_price_change_percent,
    canonicalize_url,
    clean_title,
    detect_price_change,
    extract_model_and_mpn,
    extract_storage_and_ram,
    normalize_brand,
    normalize_specs,
    parse_price,
    validate_gtin,
    validate_price_sanity,
)


def test_parse_price_numbers():
    assert parse_price(3999) == 3999.0
    assert parse_price(199.95) == 199.95
    assert parse_price(0) == 0.0
    assert parse_price(-10) is None
    assert parse_price(None) is None
    assert parse_price("") is None
    assert parse_price("Free") is None


def test_parse_price_strings_and_currencies():
    assert parse_price("AED 3,999.00") == 3999.00
    assert parse_price("3,499 AED") == 3499.00
    assert parse_price("SAR 1,200.50") == 1200.50
    assert parse_price("89,000 EGP") == 89000.0
    assert parse_price("1.250,50 SAR") == 1250.50
    assert parse_price("350 - 450 AED") == 350.0


def test_parse_price_arabic_numerals():
    # ٣٩٩٩.٥٠ -> 3999.50
    assert parse_price("AED ٣,٩٩٩.٥٠") == 3999.50
    assert parse_price("١٢٠٠ ريال") == 1200.0


def test_clean_title():
    assert clean_title("  Apple iPhone 16 Pro Max  ") == "Apple iPhone 16 Pro Max"
    assert clean_title("Apple &amp; Samsung Deals &#39;2026&#39;") == "Apple & Samsung Deals '2026'"
    assert clean_title("[Deal of the Day] Sony WH-1000XM5 (Sponsored)") == "Sony WH-1000XM5"
    assert clean_title("HOT DEAL Apple Watch Ultra 2 Free Delivery") == "Apple Watch Ultra 2"


def test_canonicalize_url():
    raw_url = "https://www.noon.com/uae-en/iphone-16-pro/N70105592V/p?utm_source=google&utm_medium=cpc&ref=deal#reviews"
    clean = canonicalize_url(raw_url)
    assert clean == "https://www.noon.com/uae-en/iphone-16-pro/N70105592V/p/"
    assert "utm_source" not in clean
    assert "ref" not in clean
    assert "#reviews" not in clean


def test_normalize_specs():
    specs = {
        "ram": "8gb",
        "internal_memory": "256GB",
        "battery": "5000mah",
        "primary_camera": "48mp",
        "screen_size": '6.9"',
        "weight": "227g",
        "empty": "",
        None: "ignored",
    }
    normalized = normalize_specs(specs)
    assert normalized["Ram"] == "8 GB"
    assert normalized["Internal Memory"] == "256 GB"
    assert normalized["Battery"] == "5000 mAh"
    assert normalized["Primary Camera"] == "48 MP"
    assert normalized["Screen Size"] == "6.9 in"
    assert normalized["Weight"] == "227 g"
    assert "Empty" not in normalized


def test_extract_model_and_mpn():
    # From specs dictionary
    specs = {"Model Number": "MYWJ3AE/A", "RAM": "8 GB"}
    assert extract_model_and_mpn("iPhone 16 Pro Max", specs) == "MYWJ3AE/A"

    # From title regex
    assert extract_model_and_mpn("Apple iPhone 16 Pro Max MYWJ3AE/A 256GB", {}) == "MYWJ3AE/A"
    assert extract_model_and_mpn("Samsung Galaxy S24 Ultra SM-S928B 512GB", {}) == "SM-S928B"
    assert extract_model_and_mpn("Sony WH-1000XM5 Wireless Noise Canceling Headphones", {}) == "WH-1000XM5"


def test_validate_gtin():
    # Standard 12-digit UPC with valid check digit
    # 012345678905 -> 0*3 + 1*1 + 2*3 + 3*1 + 4*3 + 5*1 + 6*3 + 7*1 + 8*3 + 9*1 + 0*3 = 0+1+6+3+12+5+18+7+24+9+0 = 85 -> (10 - 5) % 10 = 5
    assert validate_gtin("012345678905") is True

    # Bad check digit
    assert validate_gtin("012345678904") is False

    # Repetitive dummies
    assert validate_gtin("000000000000") is False
    assert validate_gtin("111111111111") is False
    assert validate_gtin("123456789012") is False


def test_normalize_brand():
    assert normalize_brand("apple") == "Apple"
    assert normalize_brand("SAMSUNG") == "Samsung"
    assert normalize_brand("sony") == "Sony"
    assert normalize_brand("black and decker") == "Black+Decker"
    assert normalize_brand("unknown brand") == "Unknown Brand"


def test_extract_storage_and_ram():
    specs = {"Internal Memory": "256 GB", "RAM Size": "8 GB"}
    storage, ram = extract_storage_and_ram(specs, "iPhone 16 Pro Max")
    assert storage == "256 GB"
    assert ram == "8 GB"

    storage_title, ram_title = extract_storage_and_ram({}, "Galaxy S24 Ultra 512GB with 12GB RAM")
    assert storage_title == "512 GB"
    assert ram_title == "12 GB"


def test_contracts_scraped_listing_record_serialization():
    detail = ProductDetail(
        sku="TEST-SKU-1",
        url="https://noon.com/uae-en/p/TEST-SKU-1/",
        title="Test Product Title",
        brand="Apple",
        current_price=3999.0,
        original_price=5099.0,
        currency="AED",
        country_code="ae",
        in_stock=True,
        seller_name="Gadget Store",
        express_delivery=True,
        specifications={"Storage": "256 GB"},
        store_id="22222222-2222-2222-2222-222222222222",
    )

    record = ScrapedListingRecord.from_product_detail(detail)
    backend_dict = record.to_backend_dict()

    # Verify exact PascalCase keys expected by .NET backend
    assert backend_dict["StoreId"] == "22222222-2222-2222-2222-222222222222"
    assert backend_dict["StoreSku"] == "TEST-SKU-1"
    assert backend_dict["Url"] == "https://noon.com/uae-en/p/TEST-SKU-1/"
    assert backend_dict["RawTitle"] == "Test Product Title"
    assert backend_dict["RawBrand"] == "Apple"
    assert backend_dict["CurrentPrice"] == 3999.0
    assert backend_dict["OriginalPrice"] == 5099.0
    assert backend_dict["InStock"] is True
    assert backend_dict["SellerName"] == "Gadget Store"
    assert backend_dict["IsPrimeOrExpress"] is True
    assert '"Storage": "256 GB"' in backend_dict["RawAttributesJson"]
    assert backend_dict["Currency"] == "AED"


def test_calculate_discount_and_price_change():
    # 5099 original, 3999 current -> (1100 / 5099) * 100 = 21.57%
    assert calculate_discount_percent(3999.0, 5099.0) == 21.57
    assert calculate_discount_percent(5000.0, 5000.0) is None
    assert calculate_discount_percent(None, 5000.0) is None

    # Price dropped from 5000 to 4000 -> -20.0%
    assert calculate_price_change_percent(4000.0, 5000.0) == -20.0
    # Price increased from 4000 to 5000 -> +25.0%
    assert calculate_price_change_percent(5000.0, 4000.0) == 25.0


def test_detect_price_change():
    # No change
    changed, diff, pct = detect_price_change(3999.0, 3999.0, "AED", "AED")
    assert changed is False
    assert diff == 0.0

    # Price change
    changed, diff, pct = detect_price_change(3500.0, 4000.0, "AED", "AED")
    assert changed is True
    assert diff == -500.0
    assert pct == -12.5

    # Currency change
    changed, diff, pct = detect_price_change(4000.0, 4000.0, "SAR", "AED")
    assert changed is True


def test_validate_price_sanity():
    # Normal price moves are valid
    valid, _ = validate_price_sanity(3800.0, 4000.0)
    assert valid is True

    # 90% sudden price crash -> anomaly flagged
    valid, err = validate_price_sanity(400.0, 4000.0)
    assert valid is False
    assert "Extreme price drop" in err

    # 10x sudden jump -> anomaly flagged
    valid, err = validate_price_sanity(45000.0, 4000.0)
    assert valid is False
    assert "Extreme price jump" in err


def test_build_price_update_payload():
    payload = build_price_update_payload(
        store_id="22222222-2222-2222-2222-222222222222",
        store_sku="N70105592V",
        raw_current_price="AED 3,999.00",
        raw_original_price="AED 5,099.00",
        in_stock=True,
        seller_name="Gadget Store ",
        is_prime_or_express=True,
        currency="AED",
        url="https://noon.com/uae-en/p/N70105592V/?utm_source=test",
        previous_price=4199.0,
    )

    assert payload["StoreId"] == "22222222-2222-2222-2222-222222222222"
    assert payload["StoreSku"] == "N70105592V"
    assert payload["CurrentPrice"] == 3999.0
    assert payload["OriginalPrice"] == 5099.0
    assert payload["InStock"] is True
    assert payload["SellerName"] == "Gadget Store"
    assert payload["IsPrimeOrExpress"] is True
    assert payload["Currency"] == "AED"
    assert "utm_source" not in payload["Url"]


def test_build_price_update_payload_raises_on_anomaly():
    with pytest.raises(ValueError, match="Extreme price drop"):
        build_price_update_payload(
            store_id="22222222-2222-2222-2222-222222222222",
            store_sku="N70105592V",
            raw_current_price="100.00",
            previous_price=4000.0,
        )


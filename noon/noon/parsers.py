from datetime import datetime, timezone
import json
import re
from typing import Any, Dict, List, Optional

from noon.services.tools import (
    canonicalize_url,
    clean_title,
    extract_model_and_mpn,
    normalize_brand,
    normalize_specs,
    parse_price,
    validate_gtin,
)


def _extract_regional_spec(title: str, specs_dict: Dict[str, str]) -> Optional[str]:
    candidates: List[str] = []
    for key in ("Version", "Model Version", "Warranty", "Region", "Edition"):
        val = specs_dict.get(key)
        if val:
            candidates.append(str(val))
    if title:
        candidates.append(title)

    combined = " | ".join(candidates)
    lower = combined.lower()

    if "tdra" in lower or "uae version" in lower or "uae spec" in lower:
        return "UAE_TDRA"
    if "middle east" in lower or "mea version" in lower or "gcc version" in lower:
        return "MIDDLE_EAST"
    if "international version" in lower or "global version" in lower:
        return "INTERNATIONAL"
    if "ksa version" in lower or "saudi version" in lower:
        return "KSA"

    for key in ("Version", "Model Version", "Warranty"):
        val = specs_dict.get(key)
        if val and val.strip():
            return val.strip()
    return None


def _extract_gtin(prod: Dict[str, Any], specs_dict: Dict[str, str]) -> Optional[str]:
    raw_candidates: List[Any] = [
        prod.get("gtin"),
        prod.get("ean"),
        prod.get("upc"),
        prod.get("barcode"),
    ]
    for key in ("Gtin", "GTIN", "Ean", "EAN", "Upc", "UPC", "Barcode"):
        if key in specs_dict:
            raw_candidates.append(specs_dict[key])

    for candidate in raw_candidates:
        if not candidate:
            continue
        cleaned = re.sub(r"[^\d]", "", str(candidate))
        if validate_gtin(cleaned):
            return cleaned
    return None


def parse_catalog_api_response(
    data: Dict[str, Any],
    country: Dict[str, Any],
    category: Dict[str, Any],
) -> List[Dict[str, Any]]:
    if not isinstance(data, dict):
        return []

    c_prefix = country["prefix"]
    c_code = country["code"]
    c_currency = country["currency"]
    store_id = country.get("store_id")

    hits = data.get("hits", [])
    if not isinstance(hits, list):
        return []

    results = []
    utc_now = datetime.now(timezone.utc).isoformat()

    for h in hits:
        if not isinstance(h, dict):
            continue
        sku = h.get("sku") or h.get("catalog_sku")
        if not sku:
            continue

        slug = h.get("url") or h.get("pdp_url", "").strip("/").split("/")[0] or "product"
        pdp_clean_url = f"https://www.noon.com/{c_prefix}/{slug}/{sku}/p/"

        results.append({
            "sku": sku,
            "url": pdp_clean_url,
            "title": h.get("name") or h.get("product_title"),
            "brand": h.get("brand"),
            "price": h.get("price"),
            "sale_price": h.get("sale_price"),
            "is_buyable": h.get("is_buyable", True),
            "category_id": category["id"],
            "category_name": category["name"],
            "country_code": c_code,
            "country_prefix": c_prefix,
            "currency": c_currency,
            "store_id": store_id,
            "discovered_at_utc": utc_now,
        })
    return results


def parse_category_html_fallback(
    html: str,
    country: Dict[str, Any],
    category: Dict[str, Any],
) -> List[Dict[str, Any]]:
    if not html:
        return []

    c_prefix = country["prefix"]
    c_code = country["code"]
    c_currency = country["currency"]
    store_id = country.get("store_id")

    products_map: Dict[str, Dict[str, Any]] = {}

    ld_jsons = re.findall(r'<script[^>]*type=[\"\']application/ld\+json[\"\'][^>]*>(.*?)</script>', html, re.DOTALL)
    for s in ld_jsons:
        try:
            data = json.loads(s)
            if isinstance(data, dict) and data.get("@type") == "ItemList":
                for elem in data.get("itemListElement", []):
                    raw_url = elem.get("url", "")
                    name = elem.get("name")
                    sku_match = re.search(r"/([A-Za-z0-9]+)/p/?", raw_url)
                    if sku_match:
                        sku = sku_match.group(1)
                        clean_url = raw_url.split("?")[0]
                        if not clean_url.endswith("/"):
                            clean_url += "/"
                        products_map[sku] = {
                            "sku": sku,
                            "url": clean_url,
                            "title": name,
                            "is_buyable": elem.get("isBuyable", True),
                            "price": None,
                            "sale_price": None,
                            "brand": None,
                        }
        except Exception:
            pass

    pattern = rf'href=[\"\'](/{c_prefix}/([^\"\'?#/]+)/([A-Za-z0-9]+)/p/?[^\"\' ]*)[\"\']'
    for _, slug, sku in re.findall(pattern, html):
        if sku not in products_map:
            clean_url = f"https://www.noon.com/{c_prefix}/{slug}/{sku}/p/"
            products_map[sku] = {
                "sku": sku,
                "url": clean_url,
                "title": slug.replace("-", " ").title(),
                "is_buyable": True,
                "price": None,
                "sale_price": None,
                "brand": None,
            }

    results = []
    utc_now = datetime.now(timezone.utc).isoformat()
    for sku, p in products_map.items():
        results.append({
            "sku": sku,
            "url": p["url"],
            "title": p.get("title"),
            "brand": p.get("brand"),
            "price": p.get("price"),
            "sale_price": p.get("sale_price"),
            "is_buyable": p.get("is_buyable", True),
            "category_id": category["id"],
            "category_name": category["name"],
            "country_code": c_code,
            "country_prefix": c_prefix,
            "currency": c_currency,
            "store_id": store_id,
            "discovered_at_utc": utc_now,
        })
    return results


def parse_subcategory_links(
    html: str,
    country: Dict[str, Any],
    category_path: str,
    only_leaves: bool = True,
) -> List[str]:
    if not html or not category_path:
        return []

    c_prefix = country.get("prefix", "uae-en")
    clean_root = category_path.strip("/")

    pattern = rf'href=[\"\'](/{c_prefix}/{re.escape(clean_root)}/([^\"\'?#]+))[\"\']'
    raw_matches = re.findall(pattern, html)
    subpaths = set()
    for full_url, subpath in raw_matches:
        clean_sub = subpath.split("?")[0].split("#")[0].strip("/")
        if not clean_sub:
            continue
        if "/p" in clean_sub or "/p/" in full_url or re.search(r"/[A-Za-z0-9]{8,}/p", full_url):
            continue
        subpaths.add(f"{clean_root}/{clean_sub}")

    if not subpaths:
        return []

    if only_leaves:
        sorted_paths = sorted(subpaths)
        return [
            p
            for p in sorted_paths
            if not any(other != p and other.startswith(p + "/") for other in sorted_paths)
        ]

    return sorted(list(subpaths))


def parse_product_api_response(
    data: Dict[str, Any],
    country: Dict[str, Any],
    sku: str,
    url: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    if not isinstance(data, dict):
        return None
    prod = data.get("product")
    if not isinstance(prod, dict) or not prod:
        return None

    c_prefix = country.get("prefix", "uae-en")
    c_code = country.get("code", "ae")
    c_currency = country.get("currency", "AED")
    store_id = country.get("store_id")

    raw_title = prod.get("product_title") or prod.get("name") or ""
    title = clean_title(raw_title)
    if not title:
        return None

    brand = normalize_brand(prod.get("brand"))

    raw_specs = {}
    for s in prod.get("specifications", []):
        if isinstance(s, dict):
            name = s.get("name")
            val = s.get("value")
            if name and val:
                raw_specs[name] = val
    specs_dict = normalize_specs(raw_specs)

    raw_crumbs = prod.get("breadcrumbs") or []
    breadcrumbs = [b.get("name") for b in raw_crumbs if isinstance(b, dict) and b.get("name") and b.get("name") != "Home"]
    category_path = " > ".join(breadcrumbs) if breadcrumbs else (prod.get("category_code") or "")

    model_number = extract_model_and_mpn(title, specs_dict)
    mpn = None
    raw_model = specs_dict.get("Model Number") or specs_dict.get("model_number")
    if raw_model and "," in raw_model:
        parts = [p.strip() for p in raw_model.split(",")]
        if not model_number:
            model_number = parts[0]
        mpn = parts[-1] if len(parts) > 1 else parts[0]
    elif raw_model and not model_number:
        model_number = raw_model.strip()

    regional_spec = _extract_regional_spec(title, specs_dict)
    gtin = _extract_gtin(prod, specs_dict)

    variant_dims = {
        "color": specs_dict.get("Color") or specs_dict.get("Colour"),
        "storage": specs_dict.get("Internal Memory") or specs_dict.get("Storage Capacity"),
        "ram": specs_dict.get("RAM Size") or specs_dict.get("RAM"),
        "screen_size": specs_dict.get("Screen Size"),
        "regional_spec": regional_spec,
    }
    variant_dimensions = {k: v for k, v in variant_dims.items() if v}

    condition = specs_dict.get("Item Condition") or "New"

    images = prod.get("image_urls")
    if not images and prod.get("image_keys"):
        images = [f"https://f.nooncdn.com/p/{k}.jpg" for k in prod.get("image_keys", [])]
    feature_bullets = prod.get("feature_bullets") or []
    family_id = prod.get("family_id") or prod.get("catalog_code")

    raw_attributes_envelope = {
        "category_path": category_path,
        "breadcrumbs": breadcrumbs,
        "model_number": model_number,
        "mpn": mpn,
        "gtin": gtin,
        "model_name": specs_dict.get("Model Name") or specs_dict.get("model_name"),
        "condition": condition,
        "variant_dimensions": variant_dimensions,
        "images": images or [],
        "feature_bullets": feature_bullets,
        "family_id": family_id,
        "specs": specs_dict,
    }
    raw_attributes_json = json.dumps(raw_attributes_envelope, ensure_ascii=False)

    variants = prod.get("variants", [])
    offers = variants[0].get("offers", []) if variants and isinstance(variants[0], dict) else []

    current_price = None
    original_price = None
    seller_name = None
    in_stock = False
    express_delivery = False

    if offers:
        best_offer = offers[0]
        p = parse_price(best_offer.get("price"))
        sp = parse_price(best_offer.get("sale_price"))

        if sp is not None and sp > 0:
            current_price = sp
            original_price = p if (p is not None and p > current_price) else current_price
        elif p is not None:
            current_price = p
            original_price = current_price

        seller_name = best_offer.get("store_name")
        flags = best_offer.get("flags", [])
        express_delivery = "fbn" in flags or "express" in flags
        in_stock = best_offer.get("is_buyable", True) and (best_offer.get("stock", 1) > 0)

    p_rating = prod.get("product_rating", {}) or {}
    rating = p_rating.get("value")
    rating_count = p_rating.get("count")

    canonical = data.get("canonical_url", "")
    if url:
        pdp_url = canonicalize_url(url)
    elif canonical:
        pdp_clean = canonical if canonical.startswith("/") else f"/{canonical}"
        pdp_url = canonicalize_url(f"https://www.noon.com/{c_prefix}{pdp_clean}/")
    else:
        pdp_url = canonicalize_url(f"https://www.noon.com/{c_prefix}/p/{sku}/")

    utc_now = datetime.now(timezone.utc).isoformat()

    return {
        "sku": sku,
        "url": pdp_url,
        "title": title,
        "brand": brand,
        "model_number": model_number,
        "mpn": mpn,
        "category_path": category_path,
        "current_price": current_price,
        "original_price": original_price,
        "currency": c_currency,
        "country_code": c_code,
        "in_stock": in_stock,
        "seller_name": seller_name,
        "express_delivery": express_delivery,
        "rating": rating,
        "rating_count": rating_count,
        "images": images or [],
        "specifications": specs_dict,
        "store_id": store_id,
        "raw_attributes_json": raw_attributes_json,
        "scraped_at_utc": utc_now,
    }


def parse_product_html_fallback(
    html: str,
    country: Dict[str, Any],
    sku: str,
    url: str,
) -> Optional[Dict[str, Any]]:
    if not html:
        return None

    c_code = country.get("code", "ae")
    c_currency = country.get("currency", "AED")
    store_id = country.get("store_id")

    title = ""
    brand = None
    current_price = None
    original_price = None
    in_stock = False
    seller_name = None
    images: List[str] = []
    specs_dict: Dict[str, str] = {}
    gtin: Optional[str] = None
    found_product_ld = False
    has_price_or_availability = False

    ld_jsons = re.findall(r'<script[^>]*type=[\"\']application/ld\+json[\"\'][^>]*>(.*?)</script>', html, re.DOTALL)
    for s in ld_jsons:
        try:
            d = json.loads(s)
            if isinstance(d, dict) and d.get("@type") == "Product":
                found_product_ld = True
                title = clean_title(d.get("name") or "")
                brand_info = d.get("brand")
                if isinstance(brand_info, dict):
                    brand = normalize_brand(brand_info.get("name"))
                elif isinstance(brand_info, str):
                    brand = normalize_brand(brand_info)

                if "image" in d:
                    img = d["image"]
                    images = img if isinstance(img, list) else [img]

                for gtin_key in ("gtin13", "gtin12", "gtin14", "gtin8", "gtin"):
                    if d.get(gtin_key):
                        cleaned = re.sub(r"[^\d]", "", str(d[gtin_key]))
                        if validate_gtin(cleaned):
                            gtin = cleaned
                            break

                offer = d.get("offers")
                if isinstance(offer, dict):
                    p = parse_price(offer.get("price"))
                    if p is not None:
                        current_price = p
                        original_price = current_price
                        has_price_or_availability = True
                    avail = offer.get("availability", "")
                    if avail:
                        has_price_or_availability = True
                        in_stock = "InStock" in avail
                    seller = offer.get("seller")
                    if isinstance(seller, dict):
                        seller_name = seller.get("name")
                break
        except Exception:
            pass

    if not found_product_ld or not title or not has_price_or_availability:
        return None

    breadcrumbs = []
    category_path = ""
    for s in ld_jsons:
        try:
            d = json.loads(s)
            if isinstance(d, dict) and d.get("@type") == "BreadcrumbList":
                items = d.get("itemListElement", [])
                breadcrumbs = [it.get("item", {}).get("name") or it.get("name") for it in items if isinstance(it, dict)]
                breadcrumbs = [b for b in breadcrumbs if b and b != "Home"]
                category_path = " > ".join(breadcrumbs)
                break
        except Exception:
            pass

    model_number = extract_model_and_mpn(title, specs_dict)
    regional_spec = _extract_regional_spec(title, specs_dict)
    variant_dimensions = {"regional_spec": regional_spec} if regional_spec else {}

    raw_attributes_envelope = {
        "category_path": category_path,
        "breadcrumbs": breadcrumbs,
        "model_number": model_number,
        "mpn": None,
        "gtin": gtin,
        "model_name": None,
        "condition": "New",
        "variant_dimensions": variant_dimensions,
        "images": images,
        "feature_bullets": [],
        "family_id": None,
        "specs": specs_dict,
    }

    utc_now = datetime.now(timezone.utc).isoformat()

    return {
        "sku": sku,
        "url": canonicalize_url(url),
        "title": title,
        "brand": brand,
        "model_number": model_number,
        "mpn": None,
        "category_path": category_path,
        "current_price": current_price,
        "original_price": original_price,
        "currency": c_currency,
        "country_code": c_code,
        "in_stock": in_stock,
        "seller_name": seller_name,
        "express_delivery": False,
        "rating": None,
        "rating_count": None,
        "images": images,
        "specifications": specs_dict,
        "store_id": store_id,
        "raw_attributes_json": json.dumps(raw_attributes_envelope, ensure_ascii=False),
        "scraped_at_utc": utc_now,
    }

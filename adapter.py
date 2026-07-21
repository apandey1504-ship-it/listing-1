"""
Marketplace format adapter.

Takes ONE canonical internal product record (the output of classify.py +
generate_listing.py + pipeline.py) and maps it into the column structure
each marketplace actually expects for bulk upload.

Important, and easy to get wrong: platforms don't just differ in column
NAMES, they differ in STRUCTURE.
  - Amazon:   one row per SKU. Variants share a "parent_sku" and a
              "relationship_type"/"variation_theme" column.
  - Shopify:  one row per VARIANT. The parent-level fields (title,
              description, images) repeat identically on every variant row;
              only Option/Variant columns change between them.
  - Etsy:     one row per LISTING. Variants are usually represented as
              inventory/variations attached to a single listing row, not
              separate rows, in Etsy's own bulk-edit CSV.

Getting this structural shape wrong is the #1 reason bulk-upload files get
rejected — a well-mapped column name still fails if it's on the wrong row.

NOTE: exact column names/requirements change over time and vary by category
on every platform (Amazon especially has thousands of category-specific
templates). Treat the field lists below as the common baseline — always
verify against the platform's current official template before a real
upload. This module is structured so adding/adjusting columns per category
is a config change, not a rewrite.
"""

import csv
from dataclasses import dataclass, field


@dataclass
class CanonicalProduct:
    sku: str
    title: str
    description: str
    bullets: list
    price: float
    quantity: int
    main_image: str
    other_images: list
    brand: str
    listing_type: str            # single | variant_child | bundle
    parent_sku: str = None       # required if listing_type == variant_child
    variant_attribute: str = None  # e.g. "size" or "color" — the ONE attribute that varies
    variant_value: str = None     # e.g. "400ml" or "Red"
    category_fields: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# AMAZON — flat-file style, one row per SKU, variants linked via parent_sku
# ---------------------------------------------------------------------------

AMAZON_COLUMNS = [
    "item_sku", "external_product_id", "item_name", "brand_name",
    "bullet_point1", "bullet_point2", "bullet_point3", "bullet_point4", "bullet_point5",
    "standard_price", "quantity", "main_image_url",
    "parent_child", "parent_sku", "relationship_type", "variation_theme",
]


def to_amazon_row(p: CanonicalProduct) -> dict:
    bullets = (p.bullets + [""] * 5)[:5]
    is_child = p.listing_type == "variant_child"
    return {
        "item_sku": p.sku,
        "external_product_id": "",
        "item_name": p.title,
        "brand_name": p.brand,
        "bullet_point1": bullets[0], "bullet_point2": bullets[1], "bullet_point3": bullets[2],
        "bullet_point4": bullets[3], "bullet_point5": bullets[4],
        "standard_price": p.price,
        "quantity": p.quantity,
        "main_image_url": p.main_image,
        "parent_child": "child" if is_child else "parent" if p.listing_type == "single" else "",
        "parent_sku": p.parent_sku or "",
        "relationship_type": "variation" if is_child else "",
        "variation_theme": (p.variant_attribute or "").upper() if is_child else "",
    }


# ---------------------------------------------------------------------------
# SHOPIFY — one row per VARIANT, parent fields repeat on every row
# ---------------------------------------------------------------------------

SHOPIFY_COLUMNS = [
    "Handle", "Title", "Body (HTML)", "Vendor", "Tags",
    "Option1 Name", "Option1 Value", "Variant SKU", "Variant Price",
    "Variant Inventory Qty", "Image Src",
]


def to_shopify_row(p: CanonicalProduct, handle: str) -> dict:
    return {
        "Handle": handle,
        "Title": p.title,
        "Body (HTML)": f"<p>{p.description}</p><ul>" + "".join(f"<li>{b}</li>" for b in p.bullets) + "</ul>",
        "Vendor": p.brand,
        "Tags": ", ".join(p.category_fields.get("tags", [])),
        "Option1 Name": p.variant_attribute or "",
        "Option1 Value": p.variant_value or "",
        "Variant SKU": p.sku,
        "Variant Price": p.price,
        "Variant Inventory Qty": p.quantity,
        "Image Src": p.main_image,
    }


# ---------------------------------------------------------------------------
# ETSY — one row per LISTING (bundles/singles only; variants handled inside
# Etsy's own variations UI/CSV, out of scope for this baseline row)
# ---------------------------------------------------------------------------

ETSY_COLUMNS = [
    "SKU", "TITLE", "DESCRIPTION", "PRICE", "QUANTITY", "TAGS", "MATERIALS", "IMAGE1",
]


def to_etsy_row(p: CanonicalProduct) -> dict:
    return {
        "SKU": p.sku,
        "TITLE": p.title[:140],  # Etsy's title length limit
        "DESCRIPTION": p.description,
        "PRICE": p.price,
        "QUANTITY": p.quantity,
        "TAGS": ", ".join(p.category_fields.get("tags", [])[:13]),  # Etsy allows max 13 tags
        "MATERIALS": ", ".join(p.category_fields.get("materials", [])),
        "IMAGE1": p.main_image,
    }


# ---------------------------------------------------------------------------
# BATCH EXPORT
# ---------------------------------------------------------------------------

ADAPTERS = {
    "amazon": (AMAZON_COLUMNS, lambda p: to_amazon_row(p)),
    "etsy": (ETSY_COLUMNS, lambda p: to_etsy_row(p)),
}


def export_csv(products: list, marketplace: str, output_path: str, shopify_handles: dict = None) -> str:
    """shopify_handles: required only for marketplace='shopify' — a dict
    mapping sku -> shared handle for products that are variants of one listing."""
    if marketplace == "shopify":
        columns = SHOPIFY_COLUMNS
        rows = [to_shopify_row(p, (shopify_handles or {}).get(p.sku, p.sku)) for p in products]
    else:
        columns, fn = ADAPTERS[marketplace]
        rows = [fn(p) for p in products]

    with open(output_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)

    return output_path

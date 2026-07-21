"""
End-to-end orchestration: raw vendor rows + photos -> marketplace-ready CSVs.

This is the glue layer. It does not contain new logic — it calls, in order:
  1. pipeline.py          image quality check, metadata strip, bg removal, formatting
  2. classify.py           single / variant_child / bundle
  3. generate_listing.py   SEO title, bullets, description, compliance check
  4. adapter.py            per-marketplace CSV row mapping

Anything that fails a check along the way is NOT silently dropped or
silently approved — it's collected into `review_queue` with the specific
reason, so a human resolves it before that item goes live. This is the
single most important behavior in the whole system: a bulk tool that
silently publishes bad data is worse than not having a bulk tool at all.
"""

import os
from dataclasses import dataclass, field

from pipeline import check_quality, strip_metadata, remove_background, flag_origin, format_for_channel
from classify import RawProduct, classify_batch
from generate_listing import generate_listing_copy
from adapter import CanonicalProduct, export_csv

ORIGIN_FLAG_REVIEW_THRESHOLD = 40  # suspicion_score >= this -> human review, not auto-reject


@dataclass
class VendorInput:
    row_id: str
    title: str
    price: float
    quantity: int
    brand: str
    image_path: str                       # path to the raw vendor-submitted photo
    category: str = "general"             # "grocery" | "pharmacy" | "general"
    components: list = field(default_factory=list)
    parent_sku: str = None
    variant_attribute: str = None
    variant_value: str = None
    keywords: list = field(default_factory=list)
    category_fields: dict = field(default_factory=dict)


@dataclass
class ProcessedItem:
    row_id: str
    canonical: CanonicalProduct = None
    processed_image_path: str = None


def process_batch(items: list, work_dir: str, channels: list) -> dict:
    """
    Returns:
      { "approved": [ProcessedItem, ...],
        "review_queue": [{"row_id": ..., "reasons": [...]}, ...],
        "exports": {channel: filepath, ...} }
    """
    os.makedirs(work_dir, exist_ok=True)
    review_queue = []
    approved = []

    # --- stage 1: images (independent per item) ---
    image_results = {}
    for item in items:
        reasons = []

        q = check_quality(item.image_path)
        if not q.passed:
            reasons.extend(q.notes)

        origin = flag_origin(item.image_path)
        if origin.suspicion_score >= ORIGIN_FLAG_REVIEW_THRESHOLD:
            reasons.append(f"image origin suspicion score {origin.suspicion_score}/100: {'; '.join(origin.notes)}")

        if reasons:
            review_queue.append({"row_id": item.row_id, "reasons": reasons})
            continue  # do not process further; needs a human look at the photo first

        clean_path = os.path.join(work_dir, f"{item.row_id}_clean.jpg")
        strip_metadata(item.image_path, clean_path)
        nobg_path = os.path.join(work_dir, f"{item.row_id}_nobg.png")
        remove_background(clean_path, nobg_path, white_bg=True)
        image_results[item.row_id] = nobg_path

    passed_items = [i for i in items if i.row_id in image_results]

    # --- stage 2: classification (needs the whole batch at once, for grouping) ---
    raw_products = [
        RawProduct(i.row_id, i.title, i.price, components=i.components, parent_sku=i.parent_sku)
        for i in passed_items
    ]
    classifications = {r.row_id: r for r in classify_batch(raw_products)}

    # sibling titles for variant groups, needed by the description generator
    group_members = {}
    for i in passed_items:
        c = classifications[i.row_id]
        if c.listing_type == "variant_child":
            group_members.setdefault(c.group_key, []).append(i.title)

    # --- stage 3 + 4: description generation + marketplace row mapping ---
    for item in passed_items:
        c = classifications[item.row_id]
        siblings = [t for t in group_members.get(c.group_key, []) if t != item.title]

        copy = generate_listing_copy(
            product=RawProduct(item.row_id, item.title, item.price, components=item.components),
            listing_type=c.listing_type,
            category=item.category,
            keywords=item.keywords,
            category_fields=item.category_fields,
            sibling_titles=siblings,
        )

        if copy.warnings:
            review_queue.append({"row_id": item.row_id, "reasons": copy.warnings})
            continue

        canonical = CanonicalProduct(
            sku=item.row_id,
            title=copy.seo_title,
            description=copy.description,
            bullets=copy.bullets,
            price=item.price,
            quantity=item.quantity,
            main_image=image_results[item.row_id],
            other_images=[],
            brand=item.brand,
            listing_type=c.listing_type,
            parent_sku=item.parent_sku or (c.group_key if c.listing_type == "variant_child" else None),
            variant_attribute=item.variant_attribute,
            variant_value=item.variant_value,
            category_fields=item.category_fields,
        )
        approved.append(ProcessedItem(item.row_id, canonical, image_results[item.row_id]))

    # --- exports ---
    exports = {}
    canonical_list = [p.canonical for p in approved]
    for channel in channels:
        out_path = os.path.join(work_dir, f"export_{channel}.csv")
        if channel == "shopify":
            handles = {p.sku: (p.parent_sku or p.sku) for p in canonical_list}
            export_csv(canonical_list, "shopify", out_path, shopify_handles=handles)
        else:
            export_csv(canonical_list, channel, out_path)
        exports[channel] = out_path

    return {"approved": approved, "review_queue": review_queue, "exports": exports}

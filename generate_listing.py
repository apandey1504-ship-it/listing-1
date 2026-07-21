"""
SEO listing-copy generator for bulk marketplace uploads.

Deliberately template/rule-based rather than free-form LLM generation, for
one important reason: pharmacy and grocery listings carry regulated fields
(composition, dosage, batch/expiry, HSN/GST) where an LLM inventing or
rephrasing facts is a compliance risk, not just a quality one. This module
treats declared structured data as ground truth and only uses generative
language for the parts that are genuinely descriptive (benefits, use-cases,
styling), never for facts the vendor didn't provide.

In production, an LLM call (e.g. Claude) is a good fit for varying the
*phrasing* of the descriptive sections so 500 similar SKUs don't read
identically — but it should be given the structured facts as fixed inputs,
not asked to originate them.
"""

import re
from dataclasses import dataclass, field

SAFE_MEDICAL_PHRASES_BANNED = [
    "cures", "guaranteed to treat", "miracle", "instant relief from all",
    "replaces medication", "no side effects",
]


@dataclass
class ListingCopy:
    seo_title: str
    bullets: list
    description: str
    meta_description: str
    warnings: list = field(default_factory=list)


def _title_case_keywords(base_title: str, keywords: list, max_len: int) -> str:
    """Front-loads the most important keyword(s) into the title without
    duplicating words already present, then truncates to the channel limit."""
    title = base_title.strip()
    for kw in keywords:
        if kw.lower() not in title.lower():
            title = f"{title} - {kw}"
    return title[:max_len].rstrip(" -")


def _check_compliance(text: str) -> list:
    hits = []
    low = text.lower()
    for phrase in SAFE_MEDICAL_PHRASES_BANNED:
        if phrase in low:
            hits.append(f"blocked unverifiable medical claim: '{phrase}'")
    return hits


def generate_listing_copy(
    product,                     # RawProduct from classify.py
    listing_type: str,           # "single" | "variant_child" | "bundle"
    category: str,               # "grocery" | "pharmacy" | "general"
    keywords: list,
    category_fields: dict,       # e.g. {"composition": "...", "expiry": "...", "hsn_code": "..."}
    sibling_titles: list = None, # for variant_child: other options in the group
    max_title_len: int = 200,
) -> ListingCopy:

    sibling_titles = sibling_titles or []
    warnings = []

    seo_title = _title_case_keywords(product.title, keywords, max_title_len)

    bullets = []

    # --- structure-specific opening bullet ---
    if listing_type == "bundle":
        items = ", ".join(product.components) if product.components else "multiple items"
        bullets.append(f"Combo pack includes: {items}")
    elif listing_type == "variant_child" and sibling_titles:
        options = ", ".join(sibling_titles[:4])
        bullets.append(f"Also available in: {options}")

    # --- category-specific compliance bullets ---
    if category == "pharmacy":
        if "composition" in category_fields:
            bullets.append(f"Composition: {category_fields['composition']}")
        if "dosage" in category_fields:
            bullets.append(f"Usage: {category_fields['dosage']} — always follow physician's advice")
        else:
            warnings.append("no dosage field supplied — listing should not proceed without this for pharmacy items")
        if "storage" in category_fields:
            bullets.append(f"Storage: {category_fields['storage']}")
        bullets.append("Consult a doctor or pharmacist before use if you have existing conditions")

    elif category == "grocery":
        if "net_quantity" in category_fields:
            bullets.append(f"Net quantity: {category_fields['net_quantity']}")
        if "shelf_life" in category_fields:
            bullets.append(f"Shelf life: {category_fields['shelf_life']}")
        if "ingredients" in category_fields:
            bullets.append(f"Key ingredients: {category_fields['ingredients']}")

    # generic remaining bullets from keywords (kept short, factual)
    for kw in keywords[:2]:
        bullets.append(f"{kw.capitalize()} — {product.title.split(kw)[0].strip() or product.title}")

    bullets = bullets[:5]

    # --- full description ---
    desc_parts = [f"{product.title} is designed for everyday reliability and ease of use."]
    if listing_type == "bundle" and product.components:
        desc_parts.append(
            "This combo brings together " + ", ".join(product.components) +
            " in one pack, so you get everything you need in a single order."
        )
    if listing_type == "variant_child" and sibling_titles:
        desc_parts.append(
            f"This listing is one option in a range — choose the size or variant that fits you best "
            f"from: {', '.join(sibling_titles[:5])}."
        )
    if category == "pharmacy":
        desc_parts.append(
            "Please read the label carefully before use and consult a healthcare professional for "
            "advice specific to your condition."
        )
    if category_fields.get("hsn_code"):
        desc_parts.append(f"HSN code: {category_fields['hsn_code']}.")

    description = " ".join(desc_parts)
    compliance_hits = _check_compliance(description)
    warnings.extend(compliance_hits)

    meta_description = (seo_title[:100] + " — " + (keywords[0] if keywords else "shop now"))[:160]

    return ListingCopy(
        seo_title=seo_title,
        bullets=bullets,
        description=description,
        meta_description=meta_description,
        warnings=warnings,
    )

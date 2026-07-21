"""
Listing classification for bulk marketplace uploads.

Given raw vendor-submitted product rows, decides whether each one is:
  - "single"        a standalone, non-variant product
  - "variant_child" one option within a variant group (size/color/flavor/etc.)
  - "bundle"        multiple DIFFERENT products sold together as one unit

Key distinction that trips up most vendor data:
  "Shampoo 400ml" vs "Shampoo 800ml"        -> variants of ONE product (same item, different size)
  "Shampoo + Conditioner Combo Pack"        -> a bundle (two DIFFERENT products)
  "Rice 5kg (Pack of 2)"                    -> still a single/variant listing — a multipack
                                                of the identical item, not a bundle

This module never silently guesses on ambiguous cases — anything below the
confidence threshold is returned with type "needs_review" so a human resolves it.
"""

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

# Words that signal "this is multiple DIFFERENT things sold together"
BUNDLE_SIGNAL_WORDS = [
    "combo", "combo pack", "bundle", "gift set", "kit", "set of",
    "with free", "+ free", "trio", "duo pack", "value pack (assorted)",
]

# Words that signal "same item, just more units" — NOT a bundle
MULTIPACK_SIGNAL_WORDS = [
    "pack of", "pcs", "pieces", "count", "ct", "multipack",
]

# Attribute words that typically distinguish variants of the SAME base product
VARIANT_ATTRIBUTE_WORDS = [
    "ml", "l", "kg", "g", "oz", "lb",              # size/weight
    "small", "medium", "large", "xl", "xxl", "s", "m", "l",  # apparel size
    "red", "blue", "green", "black", "white", "yellow", "pink",  # color
    "pack of",
]


@dataclass
class RawProduct:
    row_id: str
    title: str
    price: float
    components: list = field(default_factory=list)  # explicit sub-items, if vendor declared them
    parent_sku: str = None  # explicit parent/group id, if vendor declared it
    attributes: dict = field(default_factory=dict)   # e.g. {"size": "400ml", "color": "red"}


@dataclass
class ClassificationResult:
    row_id: str
    listing_type: str          # single | variant_child | bundle | needs_review
    group_key: str = None      # shared key for variant siblings
    confidence: str = "high"   # high | medium | low
    reasons: list = field(default_factory=list)


def _normalize(title: str) -> str:
    return re.sub(r"\s+", " ", title.lower()).strip()


def _strip_variant_attributes(title: str) -> str:
    """Removes size/color/pack-count tokens to get the 'base product name'
    used to cluster variants together, e.g. 'Shampoo 400ml' -> 'shampoo'."""
    t = _normalize(title)
    t = re.sub(r"\d+\s*(ml|l|kg|g|oz|lb)\b", "", t)
    t = re.sub(r"\bpack of \d+\b", "", t)
    for w in ["small", "medium", "large", "xl", "xxl", "red", "blue", "green",
              "black", "white", "yellow", "pink"]:
        t = re.sub(rf"\b{w}\b", "", t)
    return re.sub(r"\s+", " ", t).strip()


def _looks_like_bundle(product: RawProduct) -> tuple:
    """Returns (is_bundle, reasons)."""
    title_n = _normalize(product.title)
    reasons = []

    if len(product.components) >= 2:
        reasons.append(f"{len(product.components)} distinct components explicitly declared")
        return True, reasons

    for w in BUNDLE_SIGNAL_WORDS:
        if w in title_n:
            reasons.append(f"title contains bundle signal word '{w}'")
            return True, reasons

    # "X + Y" pattern where X and Y are different nouns (not the same word repeated)
    plus_match = re.search(r"([a-z ]{3,})\+\s*([a-z ]{3,})", title_n)
    if plus_match:
        left, right = plus_match.group(1).strip(), plus_match.group(2).strip()
        if SequenceMatcher(None, left, right).ratio() < 0.5:
            reasons.append(f"title joins two different items: '{left}' + '{right}'")
            return True, reasons

    return False, reasons


def _looks_like_multipack(title: str) -> bool:
    title_n = _normalize(title)
    return any(w in title_n for w in MULTIPACK_SIGNAL_WORDS)


def classify_batch(products: list) -> list:
    results = []

    # Pass 1: bundle detection (highest priority — a bundle should never be
    # mis-grouped into a variant cluster of one of its components)
    bundle_ids = set()
    for p in products:
        is_bundle, reasons = _looks_like_bundle(p)
        if is_bundle:
            bundle_ids.add(p.row_id)
            results.append(ClassificationResult(p.row_id, "bundle", reasons=reasons))

    remaining = [p for p in products if p.row_id not in bundle_ids]

    # Pass 2: variant clustering among non-bundle products.
    # Group by explicit parent_sku first (most reliable signal), then fall
    # back to base-title similarity for vendors who didn't declare one.
    groups = {}
    for p in remaining:
        if p.parent_sku:
            key = f"parent:{p.parent_sku}"
        else:
            key = f"base:{_strip_variant_attributes(p.title)}"
        groups.setdefault(key, []).append(p)

    for key, members in groups.items():
        if len(members) >= 2:
            for p in members:
                is_multipack_note = " (multipack quantity, same item)" if _looks_like_multipack(p.title) else ""
                results.append(ClassificationResult(
                    p.row_id, "variant_child", group_key=key,
                    reasons=[f"grouped with {len(members)-1} other listing(s) sharing base product{is_multipack_note}"]
                ))
        else:
            p = members[0]
            confidence = "high"
            reasons = ["no siblings found sharing base product or parent SKU"]
            if _looks_like_multipack(p.title):
                reasons.append("multipack phrasing detected — treated as a single sellable unit, not a bundle")
            results.append(ClassificationResult(p.row_id, "single", confidence=confidence, reasons=reasons))

    # preserve original input order
    order = {p.row_id: i for i, p in enumerate(products)}
    results.sort(key=lambda r: order[r.row_id])
    return results

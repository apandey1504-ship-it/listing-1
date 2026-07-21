"""
Product image processing pipeline for bulk marketplace listing.

Stages:
  1. check_quality()      - blur + resolution scoring
  2. strip_metadata()     - remove EXIF/GPS/device data
  3. remove_background()  - AI background removal (rembg / U2Net)
  4. flag_origin()        - heuristic checks for AI-generated / scraped images
  5. format_for_channel() - resize/pad to each marketplace's spec

Each stage returns a result dict with a `passed` bool and `notes` list,
so a caller can log exactly why an image was flagged for human review.
"""

import io
import os
from dataclasses import dataclass, field

import cv2
import numpy as np
from PIL import Image
from rembg import remove as rembg_remove

# ---------------------------------------------------------------------------
# 1. QUALITY CHECK
# ---------------------------------------------------------------------------

# Marketplaces generally want >= 1000x1000 for zoom support, and a sharp,
# in-focus product. Blur is measured via variance of the Laplacian: a sharp
# image has lots of high-frequency edge detail (high variance); a blurry
# image is smoothed out (low variance).
MIN_RESOLUTION_PX = 1000
BLUR_VARIANCE_THRESHOLD = 100.0


@dataclass
class QualityResult:
    width: int
    height: int
    blur_score: float
    passed: bool
    notes: list = field(default_factory=list)


def check_quality(image_path: str) -> QualityResult:
    img = cv2.imread(image_path)
    if img is None:
        return QualityResult(0, 0, 0.0, False, ["could not read image"])

    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    blur_score = cv2.Laplacian(gray, cv2.CV_64F).var()

    notes = []
    passed = True

    if w < MIN_RESOLUTION_PX or h < MIN_RESOLUTION_PX:
        passed = False
        notes.append(f"resolution {w}x{h} below {MIN_RESOLUTION_PX}px minimum")

    if blur_score < BLUR_VARIANCE_THRESHOLD:
        passed = False
        notes.append(f"blur score {blur_score:.1f} below {BLUR_VARIANCE_THRESHOLD} threshold — image looks soft/out of focus")

    if not notes:
        notes.append("passed resolution and sharpness checks")

    return QualityResult(w, h, round(blur_score, 1), passed, notes)


# ---------------------------------------------------------------------------
# 2. METADATA STRIP
# ---------------------------------------------------------------------------

def strip_metadata(image_path: str, output_path: str) -> list:
    """Re-saves the image with all EXIF/IPTC/XMP metadata removed.
    Returns a list of tag categories that were found and stripped."""
    img = Image.open(image_path)
    found = []
    exif = img.getexif()
    if exif:
        if any(k in exif for k in (0x8825, 0x0002, 0x0001)):  # GPS IFD pointer / GPS tags
            found.append("GPS location")
        if 0x0110 in exif or 0x010F in exif:  # Model / Make
            found.append("camera device info")
        if 0x0132 in exif:  # DateTime
            found.append("capture timestamp")
        if exif:
            found.append("other EXIF tags")

    # Rebuild the image with a fresh pixel buffer and no exif payload at all.
    clean = Image.new(img.mode, img.size)
    clean.putdata(list(img.getdata()))
    clean.save(output_path, exif=b"")

    return found or ["no metadata present"]


# ---------------------------------------------------------------------------
# 3. BACKGROUND REMOVAL
# ---------------------------------------------------------------------------

def remove_background(image_path: str, output_path: str, white_bg: bool = True) -> None:
    """Removes background using rembg (U2Net). If white_bg, composites the
    cut-out subject onto pure white (#FFFFFF) — the standard main-image
    requirement on Amazon, Walmart, and most marketplaces. If white_bg is
    False, keeps a transparent PNG for use on channels that allow it."""
    with open(image_path, "rb") as f:
        input_bytes = f.read()

    output_bytes = rembg_remove(input_bytes)
    cutout = Image.open(io.BytesIO(output_bytes)).convert("RGBA")

    if white_bg:
        bg = Image.new("RGBA", cutout.size, (255, 255, 255, 255))
        composited = Image.alpha_composite(bg, cutout).convert("RGB")
        composited.save(output_path)
    else:
        cutout.save(output_path)


# ---------------------------------------------------------------------------
# 4. ORIGIN / AI-GENERATION HEURISTIC FLAG
# ---------------------------------------------------------------------------
# IMPORTANT: there is no reliable way to prove an image is or isn't
# AI-generated. This produces a confidence-scored FLAG for human review,
# never an automatic accept/reject. Signals used are heuristic, not proof.

@dataclass
class OriginFlagResult:
    suspicion_score: int  # 0-100, higher = more worth a human look
    notes: list = field(default_factory=list)


def flag_origin(image_path: str) -> OriginFlagResult:
    img = cv2.imread(image_path)
    notes = []
    score = 0

    if img is None:
        return OriginFlagResult(0, ["could not read image"])

    h, w = img.shape[:2]

    # Heuristic 1: perfectly "round" AI-generation-friendly dimensions
    # (512x512, 1024x1024, 768x1344 etc.) are common defaults for
    # diffusion-model output and uncommon for camera photos.
    common_ai_dims = {512, 768, 1024, 1536, 2048}
    if w in common_ai_dims and h in common_ai_dims:
        score += 30
        notes.append(f"dimensions {w}x{h} match common AI-image generator defaults")

    # Heuristic 2: camera photos almost always carry EXIF camera-make data;
    # its total absence combined with generator-style dimensions is a signal
    # (though plenty of legitimate images are also stripped of EXIF by CMS/CDN
    # tools, so this alone is weak evidence).
    exif = Image.open(image_path).getexif()
    if not exif:
        score += 15
        notes.append("no camera EXIF data present")

    # Heuristic 3: unnaturally smooth color gradients / low sensor noise
    # across large flat regions is common in synthetic images.
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    noise_estimate = cv2.Laplacian(gray, cv2.CV_64F).std()
    if noise_estimate < 2.0:
        score += 15
        notes.append("unusually low sensor noise across the image")

    if not notes:
        notes.append("no AI-origin signals detected (not a guarantee of authenticity)")

    return OriginFlagResult(min(score, 100), notes)


# ---------------------------------------------------------------------------
# 5. CHANNEL FORMATTING
# ---------------------------------------------------------------------------

CHANNEL_SPECS = {
    "amazon":  {"size": (2000, 2000), "bg": "white",  "min_fill": 0.85},
    "walmart": {"size": (2000, 2000), "bg": "white",  "min_fill": 0.80},
    "etsy":    {"size": (2000, 2000), "bg": "keep",   "min_fill": None},
    "shopify": {"size": (2048, 2048), "bg": "keep",   "min_fill": None},
}


def format_for_channel(image_path: str, channel: str, output_path: str) -> dict:
    spec = CHANNEL_SPECS[channel]
    img = Image.open(image_path).convert("RGB")

    target_w, target_h = spec["size"]
    # Pad to square on a white (or transparent, if channel allows) canvas
    # without distorting the product's aspect ratio.
    img.thumbnail((target_w, target_h), Image.LANCZOS)
    canvas = Image.new("RGB", (target_w, target_h), (255, 255, 255))
    offset = ((target_w - img.width) // 2, (target_h - img.height) // 2)
    canvas.paste(img, offset)
    canvas.save(output_path, quality=92)

    return {"channel": channel, "output_size": spec["size"], "path": output_path}

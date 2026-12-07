"""Locate source-bound numeric regions for a reviewed J8 request."""

from datetime import date
from math import ceil, floor, isfinite
import re

MONEY_FIELDS = ("paid_amount", "actual_paid_amount", "education_burden_amount", "gross_education_amount")
DATE_FIELDS = ("payment_date", "payment_month")
MONEY = re.compile(r"(?:(?:실(?:제)?납(?:부|입)(?:금)?액|납부액)[:：])?[₩￦]?(\d{1,3}(?:[,.]\d{3})+|\d{3,})(?:원)?")
DATE = re.compile(r"(\d{4})[./-](\d{1,2})(?:[./-](\d{1,2})[.]?)?")


def _value(text, field):
    text = re.sub(r"\s+", "", text)
    if field in MONEY_FIELDS:
        match = MONEY.fullmatch(text)
        return int(re.sub(r"[,.]", "", match[1])) if match else None
    match = DATE.fullmatch(text)
    if not match or (field == "payment_date" and match[3] is None):
        return None
    try:
        value = date(int(match[1]), int(match[2]), int(match[3] or 1)).isoformat()
    except ValueError:
        return None
    return value[:7] if field == "payment_month" else value


def _box(entry, size, page=1):
    raw = entry.get("bbox")
    width, height = entry.get("image_width"), entry.get("image_height")
    if (entry.get("page") != page or entry.get("coordinate_space") != "rendered_image_px"
            or type(width) is not int or type(height) is not int or width <= 0 or height <= 0
            or not isinstance(raw, list) or len(raw) != 4
            or any(type(part) not in (int, float) or not isfinite(part) for part in raw)):
        return None
    left, top, right, bottom = raw
    if not 0 <= left < right <= width or not 0 <= top < bottom <= height:
        return None
    # Image OCR rasterizes at a bounded size while retaining source proportions.
    if abs(width * size[1] / size[0] - height) > 2:
        return None
    return [floor(left * size[0] / width), floor(top * size[1] / height),
            ceil(right * size[0] / width), ceil(bottom * size[1] / height)]


def _overlaps(a, b):
    return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])


def private_boxes_for_page(evidence, size, private, page):
    """Return source-space masks, or hold if a sensitive reference cannot be located."""
    boxes = []
    for key in sorted(private):
        entry = evidence.get(key)
        if entry is None or type(entry.get("page")) is not int or entry["page"] < 1:
            return None
        if entry["page"] != page:
            continue
        box = _box(entry, size, page)
        if box is None:
            return None
        boxes.append(box)
    return boxes


def select_readability_region(bundle, size, private):
    """Propose one visible field rectangle. Approval is supplied by the caller."""
    if any(not 1 <= dimension <= 16000 for dimension in size):
        return None
    extraction, review = bundle["extraction"], bundle["review"]
    ownership = extraction["document_id"]
    evidence = {entry["id"]: entry for entry in extraction["evidence"]
                if entry.get("document_id") == ownership}
    private_boxes = private_boxes_for_page(evidence, size, private, page=1)
    if private_boxes is None:
        return None
    candidate = None
    for name in (*MONEY_FIELDS, *DATE_FIELDS):
        field = review["fields"].get(name) or {}
        if field.get("status") not in {"extracted", "needs_review"}:
            continue
        refs = field.get("evidence_refs") or []
        target = field.get("normalized_value")
        if target is None:
            candidates = {_value(evidence[key].get("text", ""), name) for key in refs if key in evidence} - {None}
            if len(candidates) != 1:
                continue
            target = next(iter(candidates))
        for key in refs:
            entry = evidence.get(key)
            if key in private or not entry:
                continue
            if not key.startswith("p1-initial-"):
                continue  # Accurate OCR alternatives may use a different raster.
            value = _value(entry.get("text", ""), name)
            if value is None:
                continue
            region = _box(entry, size)
            if region and not any(_overlaps(region, box) for box in private_boxes):
                region_spec = {"field": name, "field_status": field["status"], "page": 1,
                               "render_size": list(size), "region": region,
                               "evidence_ids": [key], "redactions": []}
                if value == target:
                    return region_spec
                if candidate is None and name == "paid_amount" and field["status"] == "needs_review":
                    candidate = region_spec | {"field": "paid_amount_candidate"}
    return candidate

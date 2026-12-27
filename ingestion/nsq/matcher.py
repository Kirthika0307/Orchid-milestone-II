"""Fuzzy matching of NSQ alerts to approval records (task P4.7)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rapidfuzz import fuzz

PRODUCT_MIN = 90.0
MANUFACTURER_MIN = 90.0
WRITE_THRESHOLD = 90.0
REVIEW_THRESHOLD = 80.0


@dataclass(frozen=True)
class NsqMatch:
    confidence: float
    needs_review: bool
    reason: str


def _strength_or_form_matches(alert_text: str, record: Any) -> bool:
    haystack = " ".join(
        str(value or "")
        for value in (record.strength_raw, record.dosage_form, record.product_name)
    )
    return bool(haystack) and fuzz.partial_ratio(alert_text.lower(), haystack.lower()) >= 80.0


def match_alert(
    alert: dict[str, Any],
    record: Any,
    *,
    inn: str | None = None,
    manufacturer: str | None = None,
) -> NsqMatch | None:
    product = str(alert.get("product_name_raw") or "")
    candidates = [
        value
        for value in (
            record.product_name,
            record.brand_name,
            record.active_ingredient_raw,
            inn,
        )
        if value
    ]
    product_score = max(
        (fuzz.WRatio(product, str(candidate)) for candidate in candidates),
        default=0.0,
    )
    if product_score < PRODUCT_MIN:
        return None

    alert_firm = str(alert.get("manufacturer_raw") or "")
    record_firm = str(manufacturer or record.firm_name_raw or "")
    firm_score = fuzz.WRatio(alert_firm, record_firm) if alert_firm and record_firm else 100.0
    if firm_score < MANUFACTURER_MIN:
        return None

    details_score = 100.0
    alert_text = " ".join(
        str(alert.get(key) or "")
        for key in ("batch_number", "reason")
    )
    if alert_text:
        details_score = 100.0 if _strength_or_form_matches(alert_text, record) else 85.0

    confidence = round(min(product_score, firm_score, details_score) / 100.0, 4)
    if confidence * 100 < REVIEW_THRESHOLD:
        return None
    return NsqMatch(
        confidence=confidence,
        needs_review=confidence * 100 < WRITE_THRESHOLD,
        reason=(
            f"ingredient/product {product_score:.0f}, manufacturer {firm_score:.0f}, "
            f"strength/form/details {details_score:.0f}"
        ),
    )

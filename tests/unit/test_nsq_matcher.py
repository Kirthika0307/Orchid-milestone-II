"""NSQ matcher tests (task P4.7)."""

from __future__ import annotations

from app.core.models import ApprovalRecord
from ingestion.nsq.matcher import match_alert


def record() -> ApprovalRecord:
    return ApprovalRecord(
        id=1,
        record_key="a" * 40,
        source_document_id=1,
        raw_text={},
        product_name="Trastuzumab Injection",
        brand_name="Herceptin",
        active_ingredient_raw="Trastuzumab",
        dosage_form="injection",
        strength_raw="440 mg",
        firm_name_raw="Roche Products India Pvt Ltd",
        search_text="trastuzumab injection",
    )


def test_matching_alert_reaches_record_alert_threshold() -> None:
    match = match_alert(
        {
            "product_name_raw": "Herceptin",
            "manufacturer_raw": "Roche Products India",
            "batch_number": "440 mg",
        },
        record(),
        inn="trastuzumab",
        manufacturer="Roche Products India Pvt Ltd",
    )
    assert match is not None
    assert match.confidence >= 0.90


def test_wrong_firm_does_not_match() -> None:
    assert (
        match_alert(
            {
                "product_name_raw": "Trastuzumab",
                "manufacturer_raw": "Unrelated Pharma",
            },
            record(),
            inn="trastuzumab",
            manufacturer="Roche Products India Pvt Ltd",
        )
        is None
    )

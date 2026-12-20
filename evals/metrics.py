"""Metric functions for the extraction (E1) and tagging (E2) suites (docs/eval.md §4).

Predictions are the JSONL lines written by `python -m ingestion.pipeline --dry-run`.
Gold items are hand-labelled from the CDSCO PDFs (docs/eval.md §3).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from ingestion.text import clean_text

# Gold field -> prediction field, for the four key fields.
KEY_FIELDS = {
    "product_name": "product_name",
    "firm_name_raw": "firm_name_raw",
    "approval_date": "approval_date",
    "permission_number": "permission_number",
}


def _norm(value: Any) -> str:
    return clean_text(str(value)) if value is not None else ""


def _agreement(gold: dict[str, Any], pred: dict[str, Any]) -> int:
    return sum(
        1
        for g, p in KEY_FIELDS.items()
        if _norm(gold["expected"].get(g)) and _norm(gold["expected"].get(g)) == _norm(pred.get(p))
    )


def extraction_metrics(
    gold: Iterable[dict[str, Any]], predictions: Iterable[dict[str, Any]]
) -> dict[str, float]:
    """Row recall and precision on gold pages, and key-field exact match on matched rows."""
    gold_items = list(gold)
    preds = [p for p in predictions if p.get("type") == "record"]
    by_page: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for pred in preds:
        by_page[(pred["document_sha256"], int(pred["page_number"]))].append(pred)

    gold_pages = {(g["document_sha256"], int(g["page_number"])) for g in gold_items}
    used: set[int] = set()
    matched = 0
    field_hits = 0
    field_total = 0
    for item in gold_items:
        candidates = [
            p
            for p in by_page.get((item["document_sha256"], int(item["page_number"])), [])
            if id(p) not in used
        ]
        best = max(candidates, key=lambda p: _agreement(item, p), default=None)
        if best is None or _agreement(item, best) == 0:
            continue
        used.add(id(best))
        matched += 1
        for g, p in KEY_FIELDS.items():
            if item["expected"].get(g) is None:
                continue
            field_total += 1
            field_hits += _norm(item["expected"][g]) == _norm(best.get(p))

    preds_on_gold_pages = sum(len(by_page[page]) for page in gold_pages)
    return {
        "row_recall": matched / len(gold_items) if gold_items else 0.0,
        "row_precision": matched / preds_on_gold_pages if preds_on_gold_pages else 0.0,
        "key_field_exact": field_hits / field_total if field_total else 0.0,
        "gold_rows": float(len(gold_items)),
    }


def tagging_metrics(
    gold: Iterable[dict[str, Any]], predictions: Iterable[dict[str, Any]]
) -> dict[str, float]:
    """is_oncology precision/recall, role accuracy, cancer-type micro-F1, biosimilar accuracy."""
    preds = {p["record_key"]: p for p in predictions if p.get("type") == "record"}
    tp = fp = fn = 0
    role_hits = role_total = 0
    type_tp = type_fp = type_fn = 0
    bio_hits = bio_total = 0
    missing = 0
    for item in gold:
        pred = preds.get(item["record_key"])
        if pred is None:
            missing += 1
            continue
        exp = item["expected"]
        gold_onc, pred_onc = bool(exp["is_oncology"]), bool(pred["is_oncology"])
        tp += gold_onc and pred_onc
        fp += pred_onc and not gold_onc
        fn += gold_onc and not pred_onc
        if gold_onc and "oncology_role" in exp:
            role_total += 1
            role_hits += exp["oncology_role"] == pred.get("oncology_role")
        if "cancer_types" in exp:
            g, p = set(exp["cancer_types"]), set(pred.get("cancer_types") or [])
            type_tp += len(g & p)
            type_fp += len(p - g)
            type_fn += len(g - p)
        if "is_biosimilar" in exp:
            bio_total += 1
            bio_hits += bool(exp["is_biosimilar"]) == bool(pred.get("is_biosimilar"))

    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    type_p = type_tp / (type_tp + type_fp) if type_tp + type_fp else 0.0
    type_r = type_tp / (type_tp + type_fn) if type_tp + type_fn else 0.0
    return {
        "oncology_precision": precision,
        "oncology_recall": recall,
        "role_accuracy": role_hits / role_total if role_total else 0.0,
        "cancer_type_micro_f1": 2 * type_p * type_r / (type_p + type_r) if type_p + type_r else 0.0,
        "biosimilar_accuracy": bio_hits / bio_total if bio_total else 0.0,
        "gold_missing_from_predictions": float(missing),
    }

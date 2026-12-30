"""Build one normalised, tagged record from one logical table row (tasks P1.11 – P1.15)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from ingestion.extract.stitching import LogicalRow
from ingestion.identity import record_key
from ingestion.normalise.fields import (
    Vocabulary,
    map_dosage_form,
    map_route,
    parse_date,
    parse_strengths,
)
from ingestion.normalise.ingredients import IngredientIndex
from ingestion.normalise.manufacturers import ManufacturerIndex, split_firm
from ingestion.sources import SourceConfig
from ingestion.tagging.rules import OncologyTagger, TagInput
from ingestion.text import clean_name, clean_text


@dataclass
class NormaliseContext:
    ingredients: IngredientIndex
    manufacturers: ManufacturerIndex
    vocabulary: Vocabulary
    tagger: OncologyTagger
    today: date

    @classmethod
    def load(cls, config_dir: Path, today: date) -> NormaliseContext:
        ingredients = IngredientIndex.load(config_dir)
        return cls(
            ingredients=ingredients,
            manufacturers=ManufacturerIndex.load(config_dir),
            vocabulary=Vocabulary.load(config_dir),
            tagger=OncologyTagger.load(config_dir, ingredients),
            today=today,
        )


@dataclass
class NormalisedRecord:
    record_key: str
    source_id: str
    page_number: int
    row_index: int
    raw_text: dict[str, Any]
    product_name: str
    brand_name: str | None
    inns: list[str]
    active_ingredient_raw: str | None
    indication: str | None
    dosage_form: str | None
    strength_raw: str | None
    strength: list[dict[str, Any]]
    route: str | None
    firm_name_raw: str | None
    manufacturer: str | None
    origin: str
    approval_date: date | None
    permission_number: str | None
    product_category: str | None
    is_biosimilar: bool
    is_originator: bool
    is_oncology: bool
    oncology_role: str | None
    tag_method: str
    tag_confidence: float
    tag_rationale: str
    cancer_types: list[str]
    extraction_method: str
    extraction_confidence: float
    search_text: str
    # Problems that keep the row out of approval_records until a person checks it.
    blocking_reasons: list[str] = field(default_factory=list)
    # Points a person should check, on a record that is still loaded.
    review_notes: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["approval_date"] = self.approval_date.isoformat() if self.approval_date else None
        return data


def _search_text(r: NormalisedRecord) -> str:
    parts = [
        r.product_name,
        f"({', '.join(r.inns)})" if r.inns else (r.active_ingredient_raw or ""),
        r.product_category or "",
        f"Indication: {r.indication}" if r.indication else "",
        " ".join(p for p in (r.dosage_form, r.strength_raw) if p),
        r.manufacturer or r.firm_name_raw or "",
        r.origin if r.origin != "unknown" else "",
        f"Approved {r.approval_date.isoformat()}" if r.approval_date else "",
    ]
    return ". ".join(p for p in parts if p)


def build_record(
    row: LogicalRow,
    source: SourceConfig,
    ctx: NormaliseContext,
    period: tuple[date, date] | None = None,
) -> NormalisedRecord:
    v = row.values
    reasons: list[str] = []  # blocking
    notes: list[str] = []  # non-blocking
    flags: list[str] = []

    product_name = clean_name(v.get("product_name"))
    if not product_name:
        reasons.append("missing product name")

    # Ingredient: the ingredient column if there is one, else the product name.
    ingredient_text = clean_name(v.get("active_ingredient")) or None
    resolution = ctx.ingredients.resolve(ingredient_text or product_name)
    if resolution.ambiguous:
        flags.append("ambiguous_ingredient:" + "|".join(resolution.ambiguous))
    if resolution.unknown_conjugate:
        flags.append(f"unknown_conjugate:{resolution.unknown_conjugate}")
    if resolution.method == "fuzzy":
        flags.append(f"fuzzy_ingredient:{resolution.score:.0f}")

    form_text = v.get("dosage_form") or v.get("dosage_form_and_strength") or product_name
    strength_text = v.get("strength") or v.get("dosage_form_and_strength") or product_name
    strengths = parse_strengths(strength_text)
    strength_raw = clean_text(v.get("strength") or v.get("dosage_form_and_strength")) or (
        ", ".join(s["text"] for s in strengths) or None
    )
    dosage = map_dosage_form(form_text, ctx.vocabulary)
    route = map_route(v.get("route") or form_text, ctx.vocabulary)

    firm = split_firm(v.get("firm_name") or v.get("importer") or v.get("manufacturer"))
    company = ctx.manufacturers.resolve(firm.firm)
    if company and company.similar_to:
        flags.append(f"similar_company:{company.similar_to}")

    parsed_date = parse_date(v.get("approval_date"), period=period, today=ctx.today)
    for issue in parsed_date.issues:
        if issue == "missing" and not source.expects_approval_date:
            continue
        if issue == "outside_period":
            flags.append("date_outside_period")
            notes.append("approval date is outside the document's period")
        elif issue in ("missing", "no_date"):
            reasons.append("missing or unreadable approval date")
        else:
            reasons.append(issue.replace("_", " "))
    if parsed_date.ambiguous:
        flags.append("ambiguous_day_month")

    permission = clean_text(v.get("permission_number")) or None
    if source.expects_permission_number and not permission:
        reasons.append("missing permission number")

    indication = clean_text(v.get("indication")) or None
    tag = ctx.tagger.tag(
        TagInput(
            product_name=product_name,
            indication=indication,
            inns=tuple(resolution.inns),
            route=route,
            extra_text=" ".join(filter(None, [row.section, *row.raw_cells.values()])),
            dosage_form=dosage.form,
        )
    )
    if tag.needs_review:
        notes.append("tagging: " + tag.rationale)
    flags.extend(tag.flags)

    key = record_key(
        source_id=source.source_id,
        permission_number=permission,
        inns=resolution.inns,
        product_name=product_name,
        firm=company.canonical if company else firm.firm,
        approval_date=parsed_date.value,
        strength=strength_raw,
    )

    raw_text: dict[str, Any] = {
        "cells": row.raw_cells,
        "page": row.page_number,
        "row_index": row.row_index,
        "section": row.section,
        "inherited": row.inherited,
        "continuation_rows": row.continuation_rows,
        "normalised": {
            "inns": resolution.inns,
            "ingredient_method": resolution.method,
            "formulation": resolution.formulation,
            "container": dosage.container,
            "is_kit": dosage.is_kit,
            "date_precision": parsed_date.precision,
            "importer": firm.importer,
            "manufacturer": firm.manufacturer,
        },
    }

    record = NormalisedRecord(
        record_key=key,
        source_id=source.source_id,
        page_number=row.page_number,
        row_index=row.row_index,
        raw_text=raw_text,
        product_name=product_name,
        brand_name=clean_name(v.get("brand_name")) or None,
        inns=resolution.inns,
        active_ingredient_raw=ingredient_text,
        indication=indication,
        dosage_form=dosage.form,
        strength_raw=strength_raw,
        strength=strengths,
        route=route,
        firm_name_raw=clean_text(v.get("firm_name") or v.get("importer") or v.get("manufacturer"))
        or None,
        manufacturer=company.canonical if company else None,
        origin=source.default_origin,
        approval_date=parsed_date.value,
        permission_number=permission,
        product_category=tag.product_category,
        is_biosimilar=tag.is_biosimilar,
        is_originator=False,
        is_oncology=tag.is_oncology,
        oncology_role=tag.oncology_role,
        tag_method=tag.method,
        tag_confidence=tag.confidence,
        tag_rationale=tag.rationale,
        cancer_types=tag.cancer_types,
        extraction_method=row.extraction_method,
        extraction_confidence=row.table_quality,
        search_text="",
        blocking_reasons=reasons,
        review_notes=notes,
        flags=flags,
    )
    record.search_text = _search_text(record)
    return record


def assign_originators(records: list[NormalisedRecord], ingredients: IngredientIndex) -> None:
    """Mark originator records by firm, from the dictionary's originator_firm (EC-P1D-17).

    Nothing is inferred when the dictionary has no originator for an INN (EC-P1D-16).
    """
    from ingestion.normalise.manufacturers import company_key

    for record in records:
        for inn in record.inns[:1]:
            entry = ingredients.entry(inn)
            if entry and entry.originator_firm and record.manufacturer:
                record.is_originator = company_key(entry.originator_firm) == company_key(
                    record.manufacturer
                )
                if record.is_originator:
                    record.is_biosimilar = False

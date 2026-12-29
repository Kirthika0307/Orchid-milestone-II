"""The config stubs (task P0.11) parse and have the expected shape."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.core.models import ONCOLOGY_ROLES

CONFIG = Path(__file__).resolve().parents[2] / "config"


def _load(name: str) -> Any:
    return yaml.safe_load((CONFIG / name).read_text(encoding="utf-8"))


def test_sources_have_required_fields_and_unique_ids() -> None:
    sources = _load("sources.yaml")["sources"]
    required = {"source_id", "listing_url", "known_documents", "format", "enabled", "phase"}
    for source in sources:
        assert required <= source.keys(), source.get("source_id")
    ids = [s["source_id"] for s in sources]
    assert len(ids) == len(set(ids))
    expected = {"new_drugs_yearly", "ct18_rdna", "vaccines_import", "vaccines_mfg", "nsq_alerts"}
    assert expected <= set(ids)


def test_only_phase_1_sources_are_enabled() -> None:
    for source in _load("sources.yaml")["sources"]:
        assert source["enabled"] == (source["phase"] == "P1"), source["source_id"]


@pytest.mark.parametrize(
    "name",
    ["ct18_rdna.yaml", "new_drugs_yearly.yaml", "vaccines.yaml"],
)
def test_header_maps_have_no_duplicate_variants(name: str) -> None:
    header_map = _load(f"header_maps/{name}")
    for field in ("product_name", "firm_name", "approval_date", "permission_number"):
        assert header_map.get(field), f"{name}: {field} has no header variants"
    seen: dict[str, str] = {}
    for field, variants in header_map.items():
        for variant in variants:
            # One header text must never map to two fields (EC-P1B-08).
            assert variant not in seen, f"{variant!r} maps to {seen.get(variant)} and {field}"
            seen[variant] = field


def test_oncology_ingredients_are_valid() -> None:
    entries = _load("oncology_ingredients.yaml")["ingredients"]
    inns = [e["inn"] for e in entries]
    assert len(inns) == len(set(inns))
    for entry in entries:
        assert entry["oncology_role"] in ONCOLOGY_ROLES
        assert entry["inn"] == entry["inn"].lower()
    # Look-alike INNs stay separate entries (EC-P1C-18).
    assert {"trastuzumab", "trastuzumab emtansine"} <= set(inns)


def test_cancer_type_patterns_compile() -> None:
    rules = _load("cancer_type_keywords.yaml")
    patterns = rules["general"] + rules["exclusions"]
    for spec in rules["cancer_types"].values():
        patterns += spec.get("patterns", []) + spec.get("case_sensitive_patterns", [])
    for pattern in patterns:
        re.compile(pattern)


def test_dosage_form_synonyms_are_unique() -> None:
    forms = _load("dosage_forms.yaml")["dosage_forms"]
    seen: set[str] = set()
    for synonyms in forms.values():
        for synonym in synonyms:
            assert synonym not in seen, synonym
            seen.add(synonym)


def test_other_ingredients_are_valid_and_not_oncology() -> None:
    oncology = {e["inn"] for e in _load("oncology_ingredients.yaml")["ingredients"]}
    entries = _load("other_ingredients.yaml")["ingredients"]
    inns = [e["inn"] for e in entries]
    assert len(inns) == len(set(inns))
    assert not oncology & set(inns), "an INN belongs in one file only"
    for entry in entries:
        assert entry["inn"] == entry["inn"].lower()
        # Names only: no oncology fields, and nothing that is not CDSCO data.
        assert set(entry) <= {"inn", "synonyms", "brands", "category", "reviewed"}

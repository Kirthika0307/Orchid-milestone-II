"""Controlled vocabularies for search filters, read from config/ (task P2.1).

The same files drive ingestion, so a filter value always means what the pipeline
wrote into the database.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from ingestion.text import match_key

PRODUCT_CATEGORIES = (
    "chemotherapy_injectable",
    "monoclonal_antibody",
    "biosimilar",
    "immunotherapy",
    "targeted_therapy",
    "vaccine",
    "other",
)

# Dosage forms that are really containers: a lyophilised powder in a vial is both
# (EC-P2-12), so these also match the words in the record's own text.
CONTAINER_FORMS: dict[str, tuple[str, ...]] = {
    "vial": ("vial",),
    "prefilled_syringe": ("prefilled syringe", "pre-filled syringe", "pfs"),
}


@dataclass(frozen=True)
class Vocabulary:
    cancer_types: tuple[str, ...]
    cancer_type_synonyms: dict[str, str]  # match_key(synonym) -> cancer type
    dosage_forms: tuple[str, ...]
    dosage_form_synonyms: dict[str, str]  # match_key(source wording) -> dosage form
    categories: tuple[str, ...] = PRODUCT_CATEGORIES

    def cancer_type(self, value: str) -> str | None:
        key = match_key(value)
        snake = key.replace(" ", "_")
        if snake in self.cancer_types:
            return snake
        return self.cancer_type_synonyms.get(key)

    def dosage_form(self, value: str) -> str | None:
        key = match_key(value)
        snake = key.replace(" ", "_")
        if snake in self.dosage_forms:
            return snake
        return self.dosage_form_synonyms.get(key)

    def category(self, value: str) -> str | None:
        key = match_key(value).replace(" ", "_")
        aliases = {
            "biosimilars": "biosimilar",
            "similar_biologic": "biosimilar",
            "mab": "monoclonal_antibody",
            "monoclonal_antibodies": "monoclonal_antibody",
            "chemotherapy": "chemotherapy_injectable",
            "vaccines": "vaccine",
            "targeted": "targeted_therapy",
        }
        key = aliases.get(key, key)
        return key if key in self.categories else None


def _read(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


@lru_cache(maxsize=4)
def load_vocabulary(config_dir: Path) -> Vocabulary:
    keywords = _read(config_dir / "cancer_type_keywords.yaml")
    forms = _read(config_dir / "dosage_forms.yaml")
    cancer_types = tuple(keywords.get("cancer_types") or {})
    synonyms = {
        match_key(k): v
        for k, v in (keywords.get("filter_synonyms") or {}).items()
        if v in cancer_types
    }
    dosage_forms = tuple(forms.get("dosage_forms") or {})
    form_synonyms = {
        match_key(wording): form
        for form, wordings in (forms.get("dosage_forms") or {}).items()
        for wording in wordings or []
    }
    return Vocabulary(cancer_types, synonyms, dosage_forms, form_synonyms)


def config_dir() -> Path:
    """The config folder, without needing the full settings (filters validate offline)."""
    return Path(os.environ.get("CONFIG_DIR", "config"))


def vocabulary() -> Vocabulary:
    return load_vocabulary(config_dir().resolve())

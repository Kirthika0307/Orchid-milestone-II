"""Search filter and request models (task P2.1, architecture.md §7.2).

Rules, each tested in tests/unit/test_search_filters.py:
- Several values within one filter are OR'ed; different filters are AND'ed (EC-P2-06).
- Cancer types, categories and dosage forms are controlled values. A known synonym
  maps to its value; anything else is a 422 that lists the valid values. Nothing is
  silently ignored (EC-P2-07).
- A reversed year range is a 422, not swapped silently (EC-P2-03). Either end may be
  left open (EC-P2-05).
- Ingredient, brand and manufacturer values are free text, resolved later against
  the database by app.search.resolve (P2.4).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.search.vocab import vocabulary
from ingestion.text import clean_name

MAX_VALUES_PER_FILTER = 20
MAX_QUERY_CHARS = 500
YEAR_MIN, YEAR_MAX = 1900, 2100


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(v for v in values if v))


def _free_text(values: list[str]) -> list[str]:
    return _dedupe([clean_name(v)[:120] for v in values])


def _controlled(values: list[str], kind: str) -> list[str]:
    vocab = vocabulary()
    lookup = {
        "cancer type": (vocab.cancer_type, vocab.cancer_types),
        "product category": (vocab.category, vocab.categories),
        "dosage form": (vocab.dosage_form, vocab.dosage_forms),
    }[kind]
    mapped: list[str] = []
    unknown: list[str] = []
    for value in values:
        canonical = lookup[0](value)
        (mapped if canonical else unknown).append(canonical or value)
    if unknown:
        raise ValueError(
            f"unknown {kind} {', '.join(repr(u) for u in unknown)}; "
            f"valid values: {', '.join(lookup[1])}"
        )
    return _dedupe(mapped)


class SearchFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cancer_types: list[str] = Field(default_factory=list, max_length=MAX_VALUES_PER_FILTER)
    product_categories: list[str] = Field(default_factory=list, max_length=MAX_VALUES_PER_FILTER)
    active_ingredients: list[str] = Field(default_factory=list, max_length=MAX_VALUES_PER_FILTER)
    brand_names: list[str] = Field(default_factory=list, max_length=MAX_VALUES_PER_FILTER)
    dosage_forms: list[str] = Field(default_factory=list, max_length=MAX_VALUES_PER_FILTER)
    manufacturers: list[str] = Field(default_factory=list, max_length=MAX_VALUES_PER_FILTER)
    strength: str | None = Field(default=None, max_length=60)
    approval_year_min: int | None = Field(default=None, ge=YEAR_MIN, le=YEAR_MAX)
    approval_year_max: int | None = Field(default=None, ge=YEAR_MIN, le=YEAR_MAX)
    origin: Literal["imported", "domestic"] | None = None
    is_biosimilar: bool | None = None
    include_supportive: bool = False
    # Oncology only by default (architecture.md §7.3). Kept for reviewers and tests.
    include_non_oncology: bool = False

    @field_validator("cancer_types")
    @classmethod
    def _cancer_types(cls, values: list[str]) -> list[str]:
        return _controlled(values, "cancer type")

    @field_validator("product_categories")
    @classmethod
    def _categories(cls, values: list[str]) -> list[str]:
        return _controlled(values, "product category")

    @field_validator("dosage_forms")
    @classmethod
    def _dosage_forms(cls, values: list[str]) -> list[str]:
        return _controlled(values, "dosage form")

    @field_validator("active_ingredients", "brand_names", "manufacturers")
    @classmethod
    def _names(cls, values: list[str]) -> list[str]:
        return _free_text(values)

    @field_validator("strength")
    @classmethod
    def _strength(cls, value: str | None) -> str | None:
        return clean_name(value) or None

    @model_validator(mode="after")
    def _year_range(self) -> SearchFilters:
        low, high = self.approval_year_min, self.approval_year_max
        if low is not None and high is not None and low > high:
            raise ValueError(
                f"approval_year_min ({low}) is after approval_year_max ({high}); "
                "swap them to search that range"
            )
        return self


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Longer queries are cut to MAX_QUERY_CHARS with a notice (EC-P2-18); the hard
    # limit stops very large bodies before any processing.
    query: str = Field(default="", max_length=5000)
    filters: SearchFilters = Field(default_factory=SearchFilters)
    page: int = Field(default=1, ge=1, le=1000)
    page_size: int = Field(default=20, ge=1, le=50)
    # Phase 3: parse the question and write a grounded answer. False returns the
    # structured results only, so a UI can show them before the answer is ready.
    include_answer: bool = True

"""Filter model and query clean-up (tasks P2.1, P2.5)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.search.filters import MAX_QUERY_CHARS, SearchFilters, SearchRequest
from app.search.query_text import clean_query


def test_cancer_type_synonyms_map_to_controlled_values() -> None:
    filters = SearchFilters(cancer_types=["Breast Cancer", "NSCLC", "leukemia", "lung"])
    assert filters.cancer_types == ["breast", "lung", "leukaemia"]  # deduplicated


def test_unknown_cancer_type_is_rejected_with_valid_values() -> None:
    # EC-P2-07: never silently ignored.
    with pytest.raises(ValidationError) as exc:
        SearchFilters(cancer_types=["brian"])
    message = str(exc.value)
    assert "unknown cancer type 'brian'" in message
    assert "breast" in message and "multiple_myeloma" in message


def test_categories_and_dosage_forms_accept_aliases_and_source_wordings() -> None:
    filters = SearchFilters(
        product_categories=["Biosimilars", "mAb"],
        dosage_forms=["Lyophilized powder", "pre-filled syringe", "vial"],
    )
    assert filters.product_categories == ["biosimilar", "monoclonal_antibody"]
    assert filters.dosage_forms == ["lyophilised_powder", "prefilled_syringe", "vial"]
    with pytest.raises(ValidationError, match="unknown dosage form"):
        SearchFilters(dosage_forms=["chewing gum"])


def test_reversed_year_range_is_a_clear_error() -> None:
    # EC-P2-03: rejected, not swapped silently.
    with pytest.raises(ValidationError, match="after approval_year_max"):
        SearchFilters(approval_year_min=2025, approval_year_max=2021)


def test_open_ended_year_range_is_allowed() -> None:
    # EC-P2-05
    assert SearchFilters(approval_year_min=2022).approval_year_max is None
    assert SearchFilters(approval_year_max=2022).approval_year_min is None


def test_unknown_fields_and_bad_origin_are_rejected() -> None:
    with pytest.raises(ValidationError):
        SearchFilters.model_validate({"cancer_type": ["breast"]})
    with pytest.raises(ValidationError):
        SearchFilters.model_validate({"origin": "unknown"})


def test_free_text_names_are_cleaned_and_deduplicated() -> None:
    filters = SearchFilters(active_ingredients=["  Trastuzumab*", "Trastuzumab", ""])
    assert filters.active_ingredients == ["Trastuzumab"]


def test_page_size_is_bounded() -> None:
    with pytest.raises(ValidationError):
        SearchRequest(page_size=500)


def test_long_query_is_shortened_with_a_notice() -> None:
    # EC-P2-18
    cleaned = clean_query("trastuzumab " * 200)
    assert len(cleaned.text) <= MAX_QUERY_CHARS
    assert any("shortened" in n for n in cleaned.notices)


def test_emoji_and_punctuation_only_is_an_empty_query() -> None:
    # EC-P2-21
    for raw in ("🙂🙂", "?!...", "   "):
        cleaned = clean_query(raw)
        assert cleaned.text == "" and cleaned.terms == []


def test_non_english_query_gets_a_notice() -> None:
    # EC-P2-20: no LLM in Phase 2, so say only English is supported.
    cleaned = clean_query("स्तन कैंसर की दवा")
    assert any("Only English" in n for n in cleaned.notices)
    assert clean_query("trastuzumab breast").notices == []


def test_stop_words_are_dropped_from_terms() -> None:
    cleaned = clean_query("Which trastuzumab biosimilars are approved in India?")
    assert cleaned.terms == ["trastuzumab", "biosimilars"]


def test_sql_characters_survive_as_plain_text() -> None:
    # EC-P2-19: kept as data; the retriever binds it as a parameter.
    cleaned = clean_query("'; DROP TABLE approval_records; -- 50%_\\")
    assert "DROP" in cleaned.text

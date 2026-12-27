"""SQL built by the retriever, and result explanations (tasks P2.2, P2.3, P2.5).

Statements are compiled for PostgreSQL without a database; tests/integration runs them.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy.dialects import postgresql

from app.core.models import ApprovalRecord
from app.search.filters import SearchFilters
from app.search.retriever import (
    RetrievedRecord,
    SearchPlan,
    count_statement,
    escape_like,
    results_statement,
    strength_pattern,
)
from app.search.service import match_reason, serialise


def compiled(plan: SearchPlan) -> tuple[str, dict[str, Any]]:
    result = results_statement(plan, limit=20, offset=0).compile(dialect=postgresql.dialect())
    return str(result), dict(result.params)


def test_oncology_only_and_supportive_excluded_by_default() -> None:
    sql, _ = compiled(SearchPlan(filters=SearchFilters()))
    assert "approval_records.is_oncology IS true" in sql
    assert "oncology_role IS DISTINCT FROM" in sql
    # Newest first, then id: a stable order for paging (EC-P2-01, EC-P2-23).
    assert "ORDER BY ranked.score DESC, approval_records.approval_date DESC NULLS LAST" in sql
    assert "LIMIT" in sql and "OFFSET" in sql


def test_naming_an_ingredient_overrides_the_supportive_exclusion() -> None:
    # EC-P2-09
    sql, _ = compiled(SearchPlan(filters=SearchFilters(), ingredient_ids=[7]))
    assert "IS DISTINCT FROM" not in sql
    sql, _ = compiled(SearchPlan(filters=SearchFilters(include_supportive=True)))
    assert "IS DISTINCT FROM" not in sql


def test_include_non_oncology_drops_the_default_scope() -> None:
    sql, _ = compiled(SearchPlan(filters=SearchFilters(include_non_oncology=True)))
    assert "is_oncology IS true" not in sql


def test_values_are_bound_and_like_wildcards_escaped() -> None:
    # EC-P2-19
    hostile = "'; DROP TABLE x; -- 50%_\\"
    plan = SearchPlan(
        filters=SearchFilters(),
        manufacturer_text=[hostile],
        query_text=hostile,
        query_terms=["drop", "table"],
    )
    sql, params = compiled(plan)
    assert "DROP TABLE" not in sql
    assert params["firm_name_raw_1"] == "%" + escape_like(hostile) + "%"
    assert escape_like("50%_\\") == "50\\%\\_\\\\"


def test_categories_overlap_biosimilar_and_antibody() -> None:
    # EC-P2-11: own category, the INN's class or the biosimilar flag.
    sql, _ = compiled(
        SearchPlan(filters=SearchFilters(product_categories=["biosimilar", "monoclonal_antibody"]))
    )
    assert "approval_records.product_category IN" in sql
    assert "active_ingredients_1.drug_class IN" in sql
    assert "approval_records.is_biosimilar IS true" in sql


def test_container_dosage_forms_also_match_record_text() -> None:
    # EC-P2-12
    _, params = compiled(SearchPlan(filters=SearchFilters(dosage_forms=["vial"])))
    assert "%vial%" in params.values()


def test_strength_pattern() -> None:
    # EC-P2-13
    import re

    pattern = strength_pattern("440 mg")
    assert pattern is not None
    regex = re.compile(pattern, re.IGNORECASE)
    assert regex.search("440mg lyophilised powder")
    assert regex.search("Each vial: 440 MG")
    assert not regex.search("1440 mg")
    assert strength_pattern("  ") is None


def test_filters_and_within_or() -> None:
    # EC-P2-06: two cancer types are one IN (...), different filters are ANDed.
    plan = SearchPlan(
        filters=SearchFilters(
            cancer_types=["breast", "lung"], approval_year_min=2021, origin="imported"
        )
    )
    sql, params = compiled(plan)
    assert params["cancer_type_1"] == ["breast", "lung"]
    assert "approval_year >=" in sql and "origin =" in sql


def test_query_terms_add_text_match_and_rank() -> None:
    plan = SearchPlan(
        filters=SearchFilters(),
        query_text="pembrolizumab melanoma",
        query_terms=["pembrolizumab", "melanoma"],
        query_ingredient_ids=[2],
        query_cancer_types=["melanoma_skin"],
    )
    sql, _ = compiled(plan)
    assert "search_tsv @@ plainto_tsquery" in sql
    assert "<%%" in sql  # trigram word similarity on product names
    assert "ts_rank" in sql
    count_sql = str(count_statement(plan).compile(dialect=postgresql.dialect()))
    assert "count(*)" in count_sql and "AS candidates" in count_sql


def _record(**kwargs: Any) -> RetrievedRecord:
    record = ApprovalRecord(
        id=5,
        product_name="Trastuzumab for Injection",
        active_ingredient_id=1,
        source_document_id=9,
        page_number=14,
        origin="domestic",
        approval_date=date(2023, 5, 12),
        product_category="monoclonal_antibody",
        is_biosimilar=True,
        is_originator=False,
        oncology_role="treatment",
        **kwargs,
    )
    record.approval_year = 2023
    return RetrievedRecord(
        record=record,
        inn="trastuzumab",
        drug_class="monoclonal_antibody",
        manufacturer="Biocon Biologics Ltd.",
        source_title="CT-18 list",
        source_url="https://cdsco.gov.in/x.pdf",
        score=1.0,
        cancer_types=["breast"],
    )


def test_match_reason_explains_each_matching_filter() -> None:
    plan = SearchPlan(
        filters=SearchFilters(cancer_types=["breast"], product_categories=["biosimilar"]),
        ingredient_ids=[1],
    )
    reason = match_reason(_record(), plan)
    assert reason.startswith("Active ingredient trastuzumab")
    assert "Cancer type breast" in reason and "Category biosimilar" in reason
    assert "similar biologic" in reason


def test_match_reason_labels_supportive_care() -> None:
    item = _record()
    item.record.oncology_role = "supportive"
    assert "Supportive care" in match_reason(item, SearchPlan(filters=SearchFilters()))


def test_serialised_card_has_every_required_field_and_page_link() -> None:
    card = serialise(_record(), SearchPlan(filters=SearchFilters()))
    required = {
        "product_name",
        "active_ingredient",
        "category",
        "indication",
        "dosage_form",
        "strength",
        "manufacturer",
        "approval_date",
        "permission_number",
        "source",
    }
    assert required <= card.keys()
    assert card["source"]["link"] == "https://cdsco.gov.in/x.pdf#page=14"
    assert card["approval_date"] == "2023-05-12"


VECTOR = [0.0] * 383 + [1.0]


def _hybrid(mode: str = "hybrid") -> SearchPlan:
    return SearchPlan(
        filters=SearchFilters(),
        query_text="breast cancer antibody",
        query_terms=["breast", "cancer", "antibody"],
        query_vector=VECTOR,
        embedding_model="hashing-v1",
        vector_min_similarity=0.6,
        mode=mode,  # type: ignore[arg-type]
    )


def test_hybrid_fuses_text_and_vector_ranks() -> None:
    # P3.2: RRF with k = 60, then boosts.
    sql, params = compiled(_hybrid())
    assert "row_number() OVER (PARTITION BY candidates.text_hit" in sql
    assert "row_number() OVER (PARTITION BY candidates.vector_hit" in sql
    assert "<=>" in sql  # cosine distance
    assert 60 in params.values()
    # Only vectors from the configured model, and only above the similarity floor.
    assert "hashing-v1" in params.values()
    assert any(abs(v - 0.4) < 1e-9 for v in params.values() if isinstance(v, float))


def test_keyword_and_vector_modes_use_one_half_only() -> None:
    keyword, _ = compiled(_hybrid("keyword"))
    assert "<=>" not in keyword and "search_tsv @@" in keyword
    vector, _ = compiled(_hybrid("vector"))
    assert "<=>" in vector and "search_tsv @@" not in vector


def test_no_vector_without_query_vector() -> None:
    plan = _hybrid()
    plan.query_vector = None
    sql, _ = compiled(plan)
    assert "<=>" not in sql  # EC-P3A-12: keyword search still works

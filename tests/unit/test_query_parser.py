"""Query parser (task P3.5): grounding, merging with UI filters, fallback."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from app.llm.client import LLMError
from app.search.filters import SearchFilters
from app.search.query_parser import ParsedQuery, parse_query, system_prompt
from app.search.resolve import NameCatalog
from app.search.vocab import load_vocabulary
from tests.llm_fakes import FakeLLM
from tests.unit.test_search_resolve import catalog as catalog  # noqa: F401  (fixture)

CONFIG = Path(__file__).resolve().parents[2] / "config"
VOCAB = load_vocabulary(CONFIG)
TODAY = date(2026, 12, 20)


def run(
    question: str,
    parsed: ParsedQuery | LLMError,
    catalog: NameCatalog,
    ui: SearchFilters | None = None,
):  # type: ignore[no-untyped-def]
    llm = FakeLLM({"parse": [parsed]})
    return (
        parse_query(
            question,
            ui or SearchFilters(),
            client=llm,
            model="openai/gpt-oss-120b",
            timeout_s=4,
            catalog=catalog,
            vocab=VOCAB,
            today=TODAY,
        ),
        llm,
    )


def test_prompt_lists_the_controlled_values() -> None:
    prompt = system_prompt(VOCAB)
    assert "breast" in prompt and "monoclonal_antibody" in prompt and "{" not in prompt


def test_grounded_values_become_filters(catalog: NameCatalog) -> None:
    outcome, llm = run(
        "Which Herceptin biosimilars are approved for breast cancer?",
        ParsedQuery(
            intent="lookup",
            brand_names=["Herceptin"],
            cancer_types=["breast"],
            is_biosimilar=True,
            semantic_query="trastuzumab biosimilar breast cancer",
        ),
        catalog,
    )
    assert outcome.parser == "llm" and outcome.intent == "lookup"
    assert outcome.filters.brand_names == ["Herceptin"]
    assert outcome.filters.cancer_types == ["breast"] and outcome.filters.is_biosimilar is True
    assert outcome.semantic_query == "trastuzumab biosimilar breast cancer"
    assert llm.calls[0]["effort"] == "low" and llm.calls[0]["model"] == "openai/gpt-oss-120b"
    assert llm.calls[0]["tool_name"] == "set_search_filters"


def test_invented_ingredient_is_dropped(catalog: NameCatalog) -> None:
    # EC-P3A-03: "breast cancer injectables" must not become a trastuzumab filter.
    outcome, _ = run(
        "breast cancer injectables",
        ParsedQuery(intent="lookup", active_ingredients=["trastuzumab"], cancer_types=["breast"]),
        catalog,
    )
    assert outcome.filters.active_ingredients == []
    assert "active_ingredients=trastuzumab" in outcome.dropped


def test_values_outside_the_controlled_lists_are_dropped(catalog: NameCatalog) -> None:
    # EC-P3A-02
    outcome, _ = run(
        "space cancer drugs",
        ParsedQuery(intent="lookup", cancer_types=["space_cancer"], dosage_forms=["gummy"]),
        catalog,
    )
    assert outcome.filters.cancer_types == [] and outcome.filters.dosage_forms == []
    assert set(outcome.dropped) == {"cancer_type=space_cancer", "dosage_form=gummy"}


def test_relative_time_uses_the_server_date(catalog: NameCatalog) -> None:
    # EC-P3A-05
    outcome, _ = run(
        "trastuzumab approved in the last 2 years",
        ParsedQuery(
            intent="lookup",
            active_ingredients=["trastuzumab"],
            relative_time="last_n_years",
            relative_years=2,
        ),
        catalog,
    )
    assert (outcome.filters.approval_year_min, outcome.filters.approval_year_max) == (2024, 2026)
    assert "Searched approvals from 2024 to 2026." in outcome.notices


def test_ui_filters_win_and_the_conflict_is_reported(catalog: NameCatalog) -> None:
    # EC-P3A-04
    outcome, _ = run(
        "trastuzumab approved in 2023",
        ParsedQuery(
            intent="lookup",
            active_ingredients=["trastuzumab"],
            approval_year_min=2023,
            approval_year_max=2023,
        ),
        catalog,
        SearchFilters(approval_year_min=2020, approval_year_max=2021),
    )
    assert (outcome.filters.approval_year_min, outcome.filters.approval_year_max) == (2020, 2021)
    assert outcome.filters.active_ingredients == ["trastuzumab"]
    assert "Your filters limit results to 2020–2021." in outcome.notices


def test_advice_rules_override_the_model(catalog: NameCatalog) -> None:
    outcome, _ = run(
        "what dose of trastuzumab should I take",
        ParsedQuery(intent="lookup", active_ingredients=["trastuzumab"]),
        catalog,
    )
    assert outcome.intent == "medical_advice"


def test_parser_failure_falls_back_to_keywords(catalog: NameCatalog) -> None:
    # EC-P3A-01
    ui = SearchFilters(cancer_types=["breast"])
    outcome, _ = run("trastuzumab", LLMError("timeout"), catalog, ui)
    # The user's filters stay; a drug the question names is recognised as well.
    assert outcome.parser == "fallback" and outcome.filters.cancer_types == ["breast"]
    assert outcome.filters.active_ingredients == ["trastuzumab"]
    assert outcome.semantic_query == "trastuzumab"
    assert any("parser was unavailable" in n for n in outcome.notices)


def test_no_client_means_parser_off(catalog: NameCatalog) -> None:
    outcome = parse_query(
        "is rituximab better",
        SearchFilters(),
        client=None,
        model="m",
        timeout_s=1,
        catalog=catalog,
        vocab=VOCAB,
        today=TODAY,
    )
    assert outcome.parser == "off" and outcome.intent == "medical_advice"


def test_guessed_category_is_dropped_when_a_drug_is_named(catalog: NameCatalog) -> None:
    # A model-added category on top of a named drug hid every record with no category.
    outcome, _ = run(
        "trastuzumab",
        ParsedQuery(
            intent="lookup",
            active_ingredients=["trastuzumab"],
            product_categories=["monoclonal_antibody"],
        ),
        catalog,
    )
    assert outcome.filters.active_ingredients == ["trastuzumab"]
    assert outcome.filters.product_categories == []
    assert "product_category=monoclonal_antibody" in outcome.dropped


def test_category_the_question_asks_for_is_kept(catalog: NameCatalog) -> None:
    outcome, _ = run(
        "Which trastuzumab biosimilars are approved?",
        ParsedQuery(
            intent="lookup",
            active_ingredients=["trastuzumab"],
            product_categories=["biosimilar", "monoclonal_antibody"],
        ),
        catalog,
    )
    assert outcome.filters.product_categories == ["biosimilar"]


def test_category_without_a_named_drug_is_kept(catalog: NameCatalog) -> None:
    outcome, _ = run(
        "chemo injectables for breast cancer",
        ParsedQuery(intent="lookup", product_categories=["chemotherapy_injectable"]),
        catalog,
    )
    assert outcome.filters.product_categories == ["chemotherapy_injectable"]


def test_parser_failure_still_recognises_named_drugs(catalog: NameCatalog) -> None:
    # With the LLM down, "Herceptin" must still become a trastuzumab search, not a
    # search for the word "herceptin" in record text.
    outcome, _ = run("Is Herceptin approved in India?", LLMError("timeout"), catalog)
    assert outcome.parser == "fallback"
    assert outcome.filters.active_ingredients == ["trastuzumab"]
    assert outcome.names_from_question
    assert any("trastuzumab" in n for n in outcome.notices)


def test_parser_off_recognises_inn_and_brand_but_never_guesses(catalog: NameCatalog) -> None:
    def off(question: str) -> list[str]:
        outcome = parse_query(
            question,
            SearchFilters(),
            client=None,
            model="m",
            timeout_s=1,
            catalog=catalog,
            vocab=VOCAB,
            today=TODAY,
        )
        return outcome.filters.active_ingredients

    assert off("pembrolizumab approvals") == ["pembrolizumab"]
    assert off("Mounjaro") == ["tirzepatide"]
    assert off("trastuzumab emtansine") == ["trastuzumab emtansine"]
    assert off("pembrolizumabb") == []  # a typo is not guessed here
    assert off("breast cancer injectables") == []


def test_fallback_keeps_drugs_the_user_chose(catalog: NameCatalog) -> None:
    outcome, _ = run(
        "Herceptin",
        LLMError("timeout"),
        catalog,
        ui=SearchFilters(active_ingredients=["pembrolizumab"]),
    )
    assert outcome.filters.active_ingredients == ["pembrolizumab"]
    assert not outcome.names_from_question

"""Name resolution (task P2.4) on an in-memory catalog: no database needed."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.search.resolve import NameCatalog
from app.search.vocab import load_vocabulary
from ingestion.normalise.ingredients import IngredientIndex
from ingestion.normalise.manufacturers import ManufacturerIndex, company_key
from ingestion.tagging.rules import KeywordRules
from ingestion.text import match_key

CONFIG = Path(__file__).resolve().parents[2] / "config"


@pytest.fixture()
def catalog() -> NameCatalog:
    dictionary = IngredientIndex.load(CONFIG)
    dictionary.fuzzy_min = 85.0
    inn_ids = {"trastuzumab": 1, "pembrolizumab": 2, "rituximab": 3, "cetuximab": 4}
    names = dictionary.names
    names.update({"cetuximab": "cetuximab"})  # in the database, not in the dictionary
    manufacturers = {
        10: "Biocon Ltd.",
        11: "Biocon Biologics Ltd.",
        12: "Bristol-Myers Squibb India Pvt. Ltd.",
        13: "Intas Pharmaceuticals Ltd.",
    }
    keys: dict[str, set[int]] = {}
    for id_, name in manufacturers.items():
        keys.setdefault(company_key(name), set()).add(id_)
    aliases = ManufacturerIndex(
        {
            company_key("BMS India"): "Bristol-Myers Squibb India Pvt. Ltd.",
            company_key("Bristol-Myers Squibb India Pvt. Ltd."): (
                "Bristol-Myers Squibb India Pvt. Ltd."
            ),
        }
    )
    return NameCatalog(
        inn_ids=inn_ids,
        ingredient_names=names,
        manufacturers=manufacturers,
        manufacturer_keys=keys,
        record_brands={match_key("Hertraz"): {1}},
        dictionary=dictionary,
        aliases=aliases,
        keyword_rules=KeywordRules.load(CONFIG),
    )


def test_exact_inn(catalog: NameCatalog) -> None:
    hit = catalog.resolve_ingredient("Trastuzumab")
    assert (hit.status, hit.ids, hit.method) == ("resolved", [1], "exact")


def test_brand_from_dictionary_resolves_to_inn_with_notes(catalog: NameCatalog) -> None:
    # EC-P2-16 and EC-P2-17: Herceptin is in the dictionary but not in the records.
    hit = catalog.resolve_ingredient("Herceptin")
    assert hit.status == "resolved" and hit.ids == [1] and hit.method == "brand"
    assert hit.note is not None
    assert "searched by ingredient" in hit.note
    assert "not in the CDSCO records" in hit.note


def test_brand_from_records(catalog: NameCatalog) -> None:
    hit = catalog.resolve_ingredient("hertraz")
    assert hit.status == "resolved" and hit.ids == [1] and hit.method == "brand"


@pytest.mark.parametrize(
    ("typo", "inn", "id_"),
    [("trastuzamab", "trastuzumab", 1), ("pembrolizumub", "pembrolizumab", 2)],
)
def test_misspelling_resolves_and_says_so(
    catalog: NameCatalog, typo: str, inn: str, id_: int
) -> None:
    # EC-P2-14
    hit = catalog.resolve_ingredient(typo)
    assert hit.status == "resolved" and hit.ids == [id_] and hit.method == "fuzzy"
    assert hit.note == f"Showing results for {inn}."


def test_misspelling_close_to_two_inns_is_not_resolved(catalog: NameCatalog) -> None:
    # EC-P2-15: offer both; cetuximab is only in the database, rituximab in both.
    hit = catalog.resolve_ingredient("cituximab")
    assert hit.status == "ambiguous" and hit.ids == []
    assert set(hit.suggestions) == {"cetuximab", "rituximab"}
    assert hit.note is not None and hit.note.startswith("Did you mean")


def test_known_inn_without_records_says_so(catalog: NameCatalog) -> None:
    hit = catalog.resolve_ingredient("bortezomib")
    assert hit.status == "resolved" and hit.ids == [] and hit.names == ["bortezomib"]
    assert hit.note is not None and "No CDSCO record lists bortezomib" in hit.note


def test_unknown_name_is_unresolved_with_a_note(catalog: NameCatalog) -> None:
    hit = catalog.resolve_ingredient("zzqx")
    assert hit.status == "unresolved" and hit.note is not None


def test_manufacturer_alias_exact_partial_and_unknown(catalog: NameCatalog) -> None:
    assert catalog.resolve_manufacturer("BMS India").ids == [12]
    assert catalog.resolve_manufacturer("Biocon Biologics Limited").ids == [11]
    # An exact company wins; similar companies are never merged (EC-P1C-23).
    assert catalog.resolve_manufacturer("Biocon").ids == [10]
    partial = catalog.resolve_manufacturer("Squibb")
    assert (partial.ids, partial.method) == ([12], "partial")
    assert catalog.resolve_manufacturer("Biologics").ids == [11]
    assert catalog.resolve_manufacturer("Totally Unknown Pharma").status == "unresolved"


def test_entities_in_free_text(catalog: NameCatalog) -> None:
    synonyms = load_vocabulary(CONFIG).cancer_type_synonyms
    assert catalog.ingredients_in_text("Which Herceptin products for breast cancer") == [1]
    assert catalog.cancer_types_in_text("drugs for breast cancer", synonyms) == ["breast"]
    assert "multiple_myeloma" in catalog.cancer_types_in_text("myeloma", synonyms)


def test_longest_ingredient_name_wins(catalog: NameCatalog) -> None:
    catalog.inn_ids["trastuzumab emtansine"] = 5
    catalog.ingredient_names["trastuzumab emtansine"] = "trastuzumab emtansine"
    assert catalog.ingredients_in_text("trastuzumab emtansine approvals") == [5]
    assert catalog.ingredients_in_text("trastuzumab approvals") == [1]

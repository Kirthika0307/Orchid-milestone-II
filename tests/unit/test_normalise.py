"""Field, ingredient, manufacturer and identity normalisation (tasks P1.11 – P1.16)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from ingestion.identity import normalise_permission_number, record_key
from ingestion.normalise.fields import (
    Vocabulary,
    map_dosage_form,
    map_route,
    parse_date,
    parse_strengths,
)
from ingestion.normalise.ingredients import IngredientIndex
from ingestion.normalise.manufacturers import ManufacturerIndex, company_key, split_firm

CONFIG = Path("config")


@pytest.fixture(scope="module")
def vocabulary() -> Vocabulary:
    return Vocabulary.load(CONFIG)


@pytest.fixture(scope="module")
def ingredients() -> IngredientIndex:
    return IngredientIndex.load(CONFIG)


# --- dates ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected", "precision"),
    [
        ("12.03.2021", date(2021, 3, 12), "day"),
        ("12/03/21", date(2021, 3, 12), "day"),
        ("2023-02-01", date(2023, 2, 1), "day"),
        ("1-Feb-2023", date(2023, 2, 1), "day"),
        ("1st February, 2023", date(2023, 2, 1), "day"),
        ("February 1, 2023", date(2023, 2, 1), "day"),
        ("Sept. 2024", date(2024, 9, 1), "month"),
        ("05.06.2022 (amended 10.10.2023)", date(2022, 6, 5), "day"),
    ],
)
def test_parse_date(text: str, expected: date, precision: str) -> None:
    parsed = parse_date(text)
    assert (parsed.value, parsed.precision) == (expected, precision)


def test_parse_date_problems() -> None:
    assert parse_date("31.02.2023").issues == ("invalid_date",)
    assert parse_date("").issues == ("missing",)
    assert parse_date("awaited").issues == ("no_date",)
    assert parse_date("01.01.2030", today=date(2026, 12, 20)).issues == ("future_date",)
    period = (date(2020, 1, 1), date(2026, 6, 30))
    assert parse_date("01.08.2026", period=period).issues == ("outside_period",)
    assert parse_date("05.06.2022").ambiguous and not parse_date("25.06.2022").ambiguous


# --- strengths, forms, routes ------------------------------------------------------------


def test_parse_strengths() -> None:
    [one] = parse_strengths("50 mg/10 mL single-use vial")
    assert (one["value"], one["unit"], one["per_value"], one["per_unit"]) == (
        50.0,
        "mg",
        10.0,
        "mL",
    )
    two = parse_strengths("100 mg/10 mL & 500 mg/50 mL")
    assert [(s["value"], s["per_value"]) for s in two] == [(100.0, 10.0), (500.0, 50.0)]
    assert parse_strengths("1,000 IU")[0]["value"] == 1000.0
    assert parse_strengths("2,5 mg/mL")[0]["value"] == 2.5
    assert parse_strengths("40 mcg per dose")[0]["per_unit"] == "dose"
    assert parse_strengths("2-8 x 10^8 CFU")[0]["unit"] == "CFU"
    assert parse_strengths("Injection") == []


def test_dosage_forms(vocabulary: Vocabulary) -> None:
    lyo = map_dosage_form("Lyophilized powder for solution for infusion in a vial", vocabulary)
    assert (lyo.form, lyo.container) == ("lyophilised_powder", "vial")
    assert (
        map_dosage_form("Solution for injection in pre-filled syringe", vocabulary).form
        == "prefilled_syringe"
    )
    assert map_dosage_form("Tablets", vocabulary).form == "oral_solid"
    kit = map_dosage_form("Powder vial + diluent ampoule", vocabulary)
    assert kit.is_kit and kit.form == "other"
    assert map_dosage_form(None, vocabulary).form is None


def test_routes_match_whole_words(vocabulary: Vocabulary) -> None:
    assert map_route("For intravenous infusion", vocabulary) == "iv"
    assert map_route("S.C. injection", vocabulary) == "sc"
    assert map_route("Intravesical instillation", vocabulary) == "intravesical"
    assert map_route("Lyophilised powder", vocabulary) is None  # "im" inside a word is not a route


# --- ingredients ----------------------------------------------------------------------


def test_longest_ingredient_wins(ingredients: IngredientIndex) -> None:
    assert ingredients.resolve("Trastuzumab Emtansine for Injection").inns == [
        "trastuzumab emtansine"
    ]
    assert ingredients.resolve("Trastuzumab (rDNA origin) for injection").inns == ["trastuzumab"]


def test_unknown_conjugate_is_not_read_as_parent(ingredients: IngredientIndex) -> None:
    # Made-up conjugate: an INN followed by a conjugate word not in the dictionary.
    result = ingredients.resolve("Pembrolizumab Govitecan for Injection")
    assert result.inns == [] and result.unknown_conjugate == "pembrolizumab govitecan"


def test_known_conjugate_resolves_to_its_own_entry(ingredients: IngredientIndex) -> None:
    result = ingredients.resolve("Trastuzumab Deruxtecan for Injection")
    assert result.inns == ["trastuzumab deruxtecan"]


def test_fuzzy_ingredient_match(ingredients: IngredientIndex) -> None:
    result = ingredients.resolve("Pembrolizumabb Injection 100 mg")
    assert result.inns == ["pembrolizumab"] and result.method == "fuzzy"
    assert ingredients.resolve("Insulin glargine").inns == []


# --- manufacturers ---------------------------------------------------------------------


def test_company_key_strips_legal_suffixes() -> None:
    assert company_key("Biocon Biologics Pvt. Ltd.") == company_key(
        "Biocon Biologics Private Limited"
    )
    assert company_key("Intas Pharmaceuticals Ltd") != company_key("Intas Biopharma Ltd")


def test_split_importer_and_manufacturer() -> None:
    names = split_firm(
        "Imported by: Roche Products (India) Pvt. Ltd.; Manufactured by: F. Hoffmann-La Roche Ltd"
    )
    assert names.importer == "Roche Products (India) Pvt. Ltd."
    assert names.manufacturer == "F. Hoffmann-La Roche Ltd"
    assert split_firm("Biocon Ltd").firm == "Biocon Ltd"


def test_similar_companies_are_never_merged() -> None:
    index = ManufacturerIndex({})
    first = index.resolve("Intas Pharmaceuticals Ltd")
    again = index.resolve("Intas Pharmaceuticals Limited")
    other = index.resolve("Intas Pharmaceutical Ltd")
    assert first is not None and again is not None and other is not None
    assert again.canonical == first.canonical and again.method == "key"
    assert other.canonical != first.canonical and other.similar_to == first.canonical


# --- identity --------------------------------------------------------------------------


def test_permission_number_normalisation() -> None:
    assert normalise_permission_number("BIO/CT-18/2023/0123") == normalise_permission_number(
        "bio/ct18/2023/123"
    )
    assert normalise_permission_number("  ") is None


def test_record_key_is_stable_and_specific() -> None:
    common = {
        "source_id": "ct18_rdna",
        "firm": "X",
        "approval_date": date(2023, 1, 1),
        "strength": "1 mg",
    }
    a = record_key(
        permission_number="BIO/CT-18/0012", inns=["trastuzumab"], product_name="A", **common
    )
    b = record_key(
        permission_number="BIO/CT18/12", inns=["trastuzumab"], product_name="B", **common
    )
    c = record_key(permission_number="BIO/CT18/12", inns=["pertuzumab"], product_name="B", **common)
    assert a == b and a != c and len(a) == 40
    no_perm = record_key(permission_number=None, inns=[], product_name="Foo Inj", **common)
    assert no_perm != record_key(
        permission_number=None, inns=[], product_name="Foo Inj", **{**common, "strength": "2 mg"}
    )


def test_chemotherapy_names_from_cdsco_lists_resolve() -> None:
    index = IngredientIndex.load(Path("config"))
    assert index.resolve("Docetaxel Trihydrate Injection 20mg").inns == ["docetaxel"]
    assert index.resolve("Temozolamide 5mg/20mg/100mg Capsules").inns == ["temozolomide"]
    assert index.resolve("Sarcolysin I.P. 2mg Tablet").inns == ["melphalan"]
    assert index.resolve("Liposomal Doxorubicin Injection").inns == ["doxorubicin"]

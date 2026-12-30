"""Rule-based oncology tagging (tasks P1.18 – P1.20)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ingestion.normalise.ingredients import IngredientIndex
from ingestion.tagging.rules import OncologyTagger, TagInput, TagResult

CONFIG = Path("config")


@pytest.fixture(scope="module")
def tagger() -> OncologyTagger:
    return OncologyTagger.load(CONFIG, IngredientIndex.load(CONFIG))


def tag(
    tagger: OncologyTagger,
    name: str,
    indication: str | None,
    inns: tuple[str, ...] = (),
    **kw: str,
) -> TagResult:
    return tagger.tag(TagInput(product_name=name, indication=indication, inns=inns, **kw))


def test_cancer_indication_with_dictionary_entry(tagger: OncologyTagger) -> None:
    result = tag(
        tagger,
        "Trastuzumab",
        "HER2-positive metastatic breast cancer and gastric cancer",
        ("trastuzumab",),
    )
    assert result.is_oncology and result.oncology_role == "treatment"
    assert set(result.cancer_types) == {"breast", "gastric"}
    assert result.confidence >= 0.9 and not result.needs_review


def test_cancer_indication_without_dictionary_entry(tagger: OncologyTagger) -> None:
    result = tag(tagger, "Newmab", "Relapsed or refractory multiple myeloma")
    assert result.is_oncology and result.confidence < 0.9


def test_non_cancer_indication(tagger: OncologyTagger) -> None:
    result = tag(tagger, "Insulin glargine", "Diabetes mellitus in adults")
    assert not result.is_oncology and not result.needs_review


def test_indication_beats_dictionary_and_flags_review(tagger: OncologyTagger) -> None:
    result = tag(tagger, "Rituximab", "Severe active rheumatoid arthritis", ("rituximab",))
    assert not result.is_oncology and result.needs_review


@pytest.mark.parametrize(
    "indication",
    [
        "Moderate to severe psoriasis; a tumour necrosis factor blocker",
        "Benign prostatic hyperplasia",
        "Hypertension. Not indicated for the treatment of breast cancer.",
    ],
)
def test_exclusions_and_negations(tagger: OncologyTagger, indication: str) -> None:
    assert not tag(tagger, "X", indication).is_oncology


def test_supportive_care(tagger: OncologyTagger) -> None:
    result = tag(
        tagger,
        "Pegfilgrastim",
        "To reduce febrile neutropenia in patients receiving myelosuppressive chemotherapy",
    )
    assert result.is_oncology and result.oncology_role == "supportive" and result.cancer_types == []


def test_prevention_vaccine(tagger: OncologyTagger) -> None:
    result = tag(
        tagger,
        "HPV vaccine",
        "Prevention of cervical cancer caused by HPV types 16 and 18",
        ("hpv vaccine",),
    )
    assert result.is_oncology and result.oncology_role == "prevention"
    assert "cervical" in result.cancer_types and result.product_category == "vaccine"


def test_tumour_agnostic_flag(tagger: OncologyTagger) -> None:
    result = tag(
        tagger,
        "Pembrolizumab",
        "Unresectable or metastatic MSI-H solid tumours",
        ("pembrolizumab",),
    )
    assert result.is_oncology and "tumour_agnostic" in result.flags


def test_no_indication_falls_back_to_dictionary(tagger: OncologyTagger) -> None:
    result = tag(tagger, "Bortezomib for Injection", "As per approved label", ("bortezomib",))
    assert result.is_oncology and result.confidence == 0.6
    assert "indication_not_stated" in result.flags


def test_bcg_needs_an_indication_or_intravesical_route(tagger: OncologyTagger) -> None:
    unclear = tag(tagger, "BCG vaccine", None, ("bcg",))
    assert not unclear.is_oncology and unclear.needs_review
    bladder = tag(tagger, "BCG for intravesical use", None, ("bcg",), route="intravesical")
    assert bladder.is_oncology and bladder.cancer_types == ["bladder"]
    tb = tag(tagger, "BCG vaccine", "Active immunisation against tuberculosis", ("bcg",))
    assert not tb.is_oncology and tb.needs_review


def test_biosimilar_detected_from_text(tagger: OncologyTagger) -> None:
    result = tag(
        tagger, "Trastuzumab", "Breast cancer", ("trastuzumab",), extra_text="Similar Biologics"
    )
    assert result.is_biosimilar
    assert not tag(tagger, "Trastuzumab", "Breast cancer", ("trastuzumab",)).is_biosimilar


def test_supportive_terms_need_a_cancer_context(tagger: OncologyTagger) -> None:
    result = tag(tagger, "Doxylamine", "Nausea and vomiting of pregnancy")
    assert not result.is_oncology


@pytest.mark.parametrize(
    ("indication", "cancer_type"),
    [
        # Wording taken from the real CT-18 list, where the first rules missed them.
        ("Treatment of adult patients with advanced NSCLC", "lung"),
        ("Resectable gastric or gastroesophageal junction adenocarcinoma (GC/GEJC)", "gastric"),
        ("Previously untreated CD30+ Stage III or Stage IV HL", "lymphoma"),
        ("Recurrent or metastatic nasopharyngeal carcinoma", "head_and_neck"),
        ("Locally advanced or metastatic biliary tract cancer (BTC)", "other_solid"),
    ],
)
def test_real_indication_wording(tagger: OncologyTagger, indication: str, cancer_type: str) -> None:
    result = tag(tagger, "X", indication)
    assert result.is_oncology and cancer_type in result.cancer_types


def test_paediatric_needs_a_childhood_cancer(tagger: OncologyTagger) -> None:
    adult = tag(
        tagger, "X", "Metastatic melanoma in adults and pediatric patients 12 years and older"
    )
    assert "paediatric" not in adult.cancer_types
    assert "paediatric" in tag(tagger, "X", "High-risk neuroblastoma").cancer_types


def test_anaemia_in_mds_is_supportive(tagger: OncologyTagger) -> None:
    result = tag(
        tagger, "Luspatercept", "Transfusion-dependent anaemia due to myelodysplastic syndromes"
    )
    assert result.is_oncology and result.oncology_role == "supportive"


def test_non_oncology_ingredient_is_recognised_but_not_oncology(tagger: OncologyTagger) -> None:
    index = IngredientIndex.load(CONFIG)
    assert index.resolve("Tirzepatide Injection 5 mg").inns == ["tirzepatide"]
    assert index.resolve("Mounjaro").inns == ["tirzepatide"]
    entry = index.entry("tirzepatide")
    assert entry is not None and entry.oncology is False

    # No indication: an oncology-dictionary INN falls back to oncology; this one must not.
    result = tag(tagger, "Tirzepatide Injection", "As per approved label", ("tirzepatide",))
    assert not result.is_oncology
    result = tag(tagger, "Tirzepatide Injection", "Type 2 diabetes mellitus", ("tirzepatide",))
    assert not result.is_oncology and not result.needs_review
    assert result.product_category == "other"


def test_degarelix_is_in_the_oncology_dictionary(tagger: OncologyTagger) -> None:
    result = tag(tagger, "Degarelix for Injection", "As per approved label", ("degarelix",))
    assert result.is_oncology and result.cancer_types == ["prostate"]


def test_prevention_means_preventing_the_cancer_itself(tagger: OncologyTagger) -> None:
    # Infection prophylaxis in cancer patients is supportive care.
    result = tag(
        tagger,
        "Fluconazole Capsule",
        "For systemic candidiasis, prevention of fungal infections in patients with malignancy.",
    )
    assert result.is_oncology and result.oncology_role == "supportive"
    result = tag(
        tagger,
        "Mesna Injection",
        "Urotoxic agent- for prevention of urotoxic side effects associated with the "
        "treatment of malignant tumours by oxazaphosphorines.",
    )
    assert result.oncology_role == "supportive"
    # A treatment that also mentions prophylaxis of a cancer complication stays treatment.
    result = tag(
        tagger,
        "Cytarabine Injection",
        "Remission induction in acute non-lymphocytic leukemia. Intrathecal cytarabine is "
        "indicated in the prophylaxis and treatment of meningeal leukemia.",
    )
    assert result.oncology_role == "treatment"


def test_chemotherapy_category_follows_the_dosage_form(tagger: OncologyTagger) -> None:
    from ingestion.tagging.rules import TagInput

    def category(name: str, form: str | None) -> str | None:
        item = TagInput(
            product_name=name,
            indication="Metastatic colorectal cancer",
            inns=("capecitabine",),
            dosage_form=form,
        )
        return tagger.tag(item).product_category

    assert category("Capecitabine Injection", "solution_for_injection") == "chemotherapy_injectable"
    assert category("Capecitabine Tablets 500 mg", "oral_solid") == "other"


def test_dual_use_chemotherapy_needs_a_cancer_indication(tagger: OncologyTagger) -> None:
    result = tag(
        tagger, "Methotrexate Tablets", "Severe active rheumatoid arthritis", ("methotrexate",)
    )
    assert not result.is_oncology
    result = tag(
        tagger, "Methotrexate Injection", "Acute lymphoblastic leukaemia", ("methotrexate",)
    )
    assert result.is_oncology and "leukaemia" in result.cancer_types


def test_short_pharmacological_actions_and_same_as_approved(tagger: OncologyTagger) -> None:
    # Older lists: "Anticancer." / "Cytotoxic." as the only statement of use.
    assert tag(tagger, "Lomustine Capsule", "Anticancer.", ("lomustine",)).is_oncology
    assert tag(tagger, "Fluorouracil", "Cytotoxic.", ("fluorouracil",)).is_oncology
    # "Same as Approved" says nothing: fall back to the dictionary, as for "As per label".
    result = tag(tagger, "Gemcitabine HCl injection 2gm/vial", "Same as Approved", ("gemcitabine",))
    assert result.is_oncology

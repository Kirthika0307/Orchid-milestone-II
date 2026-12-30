"""Rule-based oncology tagging (tasks P1.18 – P1.20).

The record's own indication text decides; the ingredient dictionary is a fallback
for records with no usable indication. When the two disagree, the indication wins
and the record goes to review (EC-P1D-02, EC-P1D-19).

Decision table:

| Indication            | Dictionary entry          | Result                                   |
|-----------------------|---------------------------|------------------------------------------|
| has cancer terms      | any                       | oncology; types from the text            |
| supportive-care terms | any                       | oncology, role supportive                |
| no cancer terms       | yes                       | not oncology, to review                  |
| no cancer terms       | no                        | not oncology                             |
| missing / boilerplate | yes, no indication needed | oncology from the dictionary (lower conf)|
| missing / boilerplate | yes, indication needed    | not oncology, to review (BCG, rituximab) |
| missing / boilerplate | no                        | not oncology                             |

Every result records which rule fired in `rationale`, so tagging can be audited.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ingestion.normalise.ingredients import IngredientEntry, IngredientIndex
from ingestion.text import clean_text

_BOILERPLATE = re.compile(
    r"^(as per (the )?(approved )?(label|package insert|pi)|refer (to )?(the )?(label|pi)"
    r"|same as (already )?approved|na|n/a|nil|-+|not available)\.?$",
    re.IGNORECASE,
)
_CLAUSE_END = r"[^.;]*"
# Prevention of a cancer itself (HPV vaccines, CIN), not of infections or side effects
# in cancer patients, which the supportive patterns cover. The prevented thing must be
# named in the same clause, so "prophylaxis and treatment of meningeal leukaemia" in
# an otherwise treatment indication still reads as prevention only of that clause.
_PREVENTION = re.compile(
    r"\b(vaccin\w*|immuni[sz]ation)\b"
    r"|\b(prevent\w*|prophyla\w*)\b[^.;]{0,60}?\b(cancers?|carcinomas?|neoplasias?|"
    r"precancerous|pre-cancerous|CIN\d?|lesions?)\b",
    re.I,
)
_BIOSIMILAR = re.compile(r"\b(biosimilar|similar biologics?|SBP)\b", re.IGNORECASE)
_INTRAVESICAL = re.compile(r"\bintravesical\b", re.IGNORECASE)
_CANCER_THERAPY = re.compile(
    r"\b(chemotherap|anti-?cancer|myelosuppressive|radiotherap|antineoplastic)", re.IGNORECASE
)


@dataclass(frozen=True)
class CancerTypeRule:
    name: str
    patterns: tuple[re.Pattern[str], ...]


@dataclass(frozen=True)
class KeywordRules:
    general: tuple[re.Pattern[str], ...]
    exclusions: tuple[re.Pattern[str], ...]
    negations: tuple[re.Pattern[str], ...]
    supportive: tuple[re.Pattern[str], ...]
    tumour_agnostic: tuple[re.Pattern[str], ...]
    cancer_types: tuple[CancerTypeRule, ...]

    @classmethod
    def load(cls, config_dir: Path) -> KeywordRules:
        data: dict[str, Any] = yaml.safe_load(
            (config_dir / "cancer_type_keywords.yaml").read_text(encoding="utf-8")
        )

        def compile_all(
            items: list[str] | None, flags: int = re.IGNORECASE
        ) -> tuple[re.Pattern[str], ...]:
            return tuple(re.compile(p, flags) for p in items or [])

        types = tuple(
            CancerTypeRule(
                name,
                compile_all(spec.get("patterns"))
                + compile_all(spec.get("case_sensitive_patterns"), 0),
            )
            for name, spec in data["cancer_types"].items()
        )
        return cls(
            general=compile_all(data.get("general"))
            + compile_all(data.get("general_case_sensitive"), 0),
            exclusions=compile_all(data.get("exclusions")),
            negations=tuple(
                re.compile(p + _CLAUSE_END, re.IGNORECASE) for p in data.get("negations") or []
            ),
            supportive=compile_all(data.get("supportive")),
            tumour_agnostic=compile_all(data.get("tumour_agnostic"), 0),
            cancer_types=types,
        )


@dataclass
class TagResult:
    is_oncology: bool
    oncology_role: str | None
    cancer_types: list[str]
    product_category: str | None
    is_biosimilar: bool
    confidence: float
    rationale: str
    needs_review: bool = False
    flags: list[str] = field(default_factory=list)
    method: str = "rule"


@dataclass(frozen=True)
class TagInput:
    product_name: str
    indication: str | None
    inns: tuple[str, ...]
    route: str | None = None
    extra_text: str = ""  # section title and other cells that may say "biosimilar"
    dosage_form: str | None = None  # controlled value from dosage_forms.yaml


class OncologyTagger:
    def __init__(self, rules: KeywordRules, ingredients: IngredientIndex):
        self.rules = rules
        self.ingredients = ingredients

    @classmethod
    def load(cls, config_dir: Path, ingredients: IngredientIndex) -> OncologyTagger:
        return cls(KeywordRules.load(config_dir), ingredients)

    def _scrub(self, text: str) -> str:
        for pattern in self.rules.negations:
            text = pattern.sub(" ", text)
        for pattern in self.rules.exclusions:
            text = pattern.sub(" ", text)
        return text

    def cancer_types(self, text: str) -> list[str]:
        return [
            rule.name
            for rule in self.rules.cancer_types
            if any(p.search(text) for p in rule.patterns)
        ]

    def tag(self, item: TagInput) -> TagResult:
        indication = clean_text(item.indication)
        usable = len(indication) >= 10 and not _BOILERPLATE.match(indication)
        entries = [e for e in (self.ingredients.entry(inn) for inn in item.inns) if e]
        # Only oncology-dictionary entries count as evidence; names from
        # other_ingredients.yaml still give the record its category.
        entry: IngredientEntry | None = next((e for e in entries if e.oncology), None)
        category = entry.category if entry else (entries[0].category if entries else None)
        if category == "chemotherapy_injectable" and item.dosage_form == "oral_solid":
            category = "other"  # a capecitabine tablet is chemotherapy, but not injectable
        all_text = " ".join((item.product_name, indication, item.extra_text))
        if category is None and re.search(r"\bvaccines?\b", all_text, re.IGNORECASE):
            category = "vaccine"
        is_biosimilar = bool(_BIOSIMILAR.search(all_text))  # EC-P1D-15
        flags: list[str] = []

        if usable:
            scrubbed = self._scrub(indication)
            cancer_hit = any(p.search(scrubbed) for p in self.rules.general)
            # Supportive care counts only in a cancer or chemotherapy context, so that
            # "nausea and vomiting of pregnancy" is not tagged (EC-P1D-13).
            supportive_hit = any(p.search(scrubbed) for p in self.rules.supportive) and (
                cancer_hit or bool(_CANCER_THERAPY.search(scrubbed))
            )
            types = self.cancer_types(scrubbed)
            if any(p.search(scrubbed) for p in self.rules.tumour_agnostic):
                flags.append("tumour_agnostic")
                if "other_solid" not in types:
                    types.append("other_solid")
            if supportive_hit:
                return TagResult(
                    True,
                    "supportive",
                    [],
                    category,
                    is_biosimilar,
                    0.85,
                    "indication describes supportive care in cancer patients",
                    flags=flags,
                )
            if cancer_hit:
                role = (
                    "prevention"
                    if _PREVENTION.search(scrubbed)
                    else (entry.oncology_role if entry and entry.oncology_role else "treatment")
                )
                confidence = 0.95 if entry else 0.85
                why = "indication names a cancer" + (
                    " and the ingredient is in the dictionary" if entry else ""
                )
                if not types:
                    flags.append("no_cancer_type_found")
                return TagResult(
                    True, role, types, category, is_biosimilar, confidence, why, flags=flags
                )
            if entry is not None:
                return TagResult(
                    False,
                    "none",
                    [],
                    category,
                    is_biosimilar,
                    0.5,
                    f"dictionary lists {entry.inn} as oncology, but the indication names no cancer",
                    needs_review=True,
                    flags=flags,
                )
            return TagResult(
                False, "none", [], category, is_biosimilar, 0.9, "indication names no cancer"
            )

        # No usable indication: fall back to the dictionary (EC-P1D-05).
        flags.append("indication_not_stated")
        if entry is None:
            return TagResult(
                False,
                None,
                [],
                category,
                is_biosimilar,
                0.6,
                "no indication; ingredient not in dictionary",
                flags=flags,
            )
        if entry.requires_indication_match:
            if entry.inn == "bcg" and (
                item.route == "intravesical" or _INTRAVESICAL.search(all_text)
            ):
                return TagResult(
                    True,
                    "treatment",
                    ["bladder"],
                    category,
                    is_biosimilar,
                    0.8,
                    "intravesical BCG",
                    flags=flags,
                )
            return TagResult(
                False,
                None,
                [],
                category,
                is_biosimilar,
                0.4,
                f"no indication, and {entry.inn} needs one to decide",
                needs_review=True,
                flags=flags,
            )
        return TagResult(
            True,
            entry.oncology_role or "treatment",
            list(entry.cancer_types),
            category,
            is_biosimilar,
            0.6,
            f"no indication; {entry.inn} is in the oncology dictionary",
            flags=flags,
        )

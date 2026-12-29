"""Active-ingredient resolution (task P1.12).

Exact phrase matches against the dictionary come first, longest name first, so
"trastuzumab emtansine" is never read as "trastuzumab" (EC-P1C-18). A known INN
followed by a conjugate word that is not in the dictionary (for example "trastuzumab
deruxtecan") is left unresolved rather than matched to the shorter INN. Fuzzy
matching is used only when there is no exact match, needs a score of at least
`fuzzy_min`, and gives up when two different INNs score alike (EC-P2-15).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from rapidfuzz import fuzz

from ingestion.text import match_key

# Words that turn an antibody INN into a different drug (an antibody-drug conjugate).
CONJUGATE_WORDS = frozenset(
    {
        "emtansine",
        "deruxtecan",
        "govitecan",
        "vedotin",
        "mafodotin",
        "ozogamicin",
        "tiuxetan",
        "soravtansine",
        "tesirine",
        "pegol",
    }
)
FORMULATION_WORDS = {
    "pegylated": "pegylated",
    "liposomal": "liposomal",
    "liposome": "liposomal",
    "nanoparticle": "nanoparticle",
    "albumin bound": "albumin_bound",
}
NOISE_WORDS = frozenset(
    {
        "injection",
        "injections",
        "for",
        "infusion",
        "concentrate",
        "solution",
        "powder",
        "lyophilized",
        "lyophilised",
        "rdna",
        "r",
        "dna",
        "origin",
        "biosimilar",
        "similar",
        "biologic",
        "usp",
        "ip",
        "bp",
        "vial",
        "vials",
        "single",
        "use",
        "dose",
        "and",
        "of",
        "in",
        "mg",
        "ml",
        "mcg",
        "iu",
    }
)


@dataclass(frozen=True)
class IngredientEntry:
    inn: str
    category: str | None
    oncology_role: str | None
    cancer_types: tuple[str, ...]
    originator_firm: str | None
    requires_indication_match: bool
    # False for config/other_ingredients.yaml: recognised by name, never oncology evidence.
    oncology: bool = True


@dataclass
class Resolution:
    inns: list[str] = field(default_factory=list)
    method: str = "none"  # exact | brand | fuzzy | none
    score: float = 0.0
    formulation: list[str] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)
    unknown_conjugate: str | None = None


class IngredientIndex:
    fuzzy_min: float = 92.0

    def __init__(
        self, entries: list[IngredientEntry], names: dict[str, str], brands: dict[str, str]
    ):
        self.entries = {e.inn: e for e in entries}
        self._names = names  # match_key(name or synonym) -> inn
        self._brands = brands  # match_key(brand) -> inn
        self._ordered = sorted(names, key=len, reverse=True)

    @classmethod
    def load(cls, config_dir: Path) -> IngredientIndex:
        """Oncology dictionary first, then the optional non-oncology names list.

        An INN listed in both files keeps its oncology entry.
        """
        entries: list[IngredientEntry] = []
        names: dict[str, str] = {}
        brands: dict[str, str] = {}
        seen: set[str] = set()
        for filename, oncology in (
            ("oncology_ingredients.yaml", True),
            ("other_ingredients.yaml", False),
        ):
            path = config_dir / filename
            if not path.exists():
                if oncology:
                    raise FileNotFoundError(path)
                continue
            data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            for item in data.get("ingredients") or []:
                if item["inn"] in seen:
                    continue
                seen.add(item["inn"])
                entry = IngredientEntry(
                    inn=item["inn"],
                    category=item.get("category"),
                    oncology_role=item.get("oncology_role") if oncology else None,
                    cancer_types=tuple(item.get("cancer_types") or ()) if oncology else (),
                    originator_firm=item.get("originator_firm"),
                    requires_indication_match=bool(item.get("requires_indication_match")),
                    oncology=oncology,
                )
                entries.append(entry)
                for name in [item["inn"], *(item.get("synonyms") or [])]:
                    names.setdefault(match_key(name), entry.inn)
                for brand in item.get("brands") or []:
                    brands.setdefault(match_key(brand), entry.inn)
        return cls(entries, names, brands)

    @property
    def names(self) -> dict[str, str]:
        """match_key(INN or synonym) -> INN, for callers that match names themselves."""
        return dict(self._names)

    @property
    def brands(self) -> dict[str, str]:
        """match_key(brand) -> INN."""
        return dict(self._brands)

    def entry(self, inn: str) -> IngredientEntry | None:
        return self.entries.get(inn)

    def resolve(self, text: str | None) -> Resolution:
        key = match_key(text)
        result = Resolution()
        if not key:
            return result
        result.formulation = sorted(
            {v for w, v in FORMULATION_WORDS.items() if re.search(rf"\b{w}\b", key)}
        )

        # 1. Exact phrases, longest first, without overlaps.
        taken: list[tuple[int, int]] = []
        hits: list[tuple[int, str]] = []
        for name in self._ordered:
            for match in re.finditer(rf"\b{re.escape(name)}\b", key):
                span = (match.start(), match.end())
                if any(s < span[1] and span[0] < e for s, e in taken):
                    continue
                following = key[span[1] :].split()
                if following and following[0] in CONJUGATE_WORDS:
                    result.unknown_conjugate = f"{name} {following[0]}"
                    continue
                taken.append(span)
                hits.append((span[0], self._names[name]))
        if hits:
            result.inns = list(dict.fromkeys(inn for _, inn in sorted(hits)))
            result.method, result.score = "exact", 100.0
            return result
        if result.unknown_conjugate:
            return result

        # 2. Brand names, whole phrase.
        for brand, inn in self._brands.items():
            if re.search(rf"\b{re.escape(brand)}\b", key):
                result.inns, result.method, result.score = [inn], "brand", 100.0
                return result

        # 3. Fuzzy, on the words left after removing noise.
        words = [w for w in key.split() if w not in NOISE_WORDS and not w.isdigit()]
        candidates = [
            " ".join(words[i : i + n]) for n in (3, 2, 1) for i in range(len(words) - n + 1)
        ]
        scored: dict[str, float] = {}
        for candidate in candidates:
            if len(candidate) < 5:
                continue
            for name, inn in self._names.items():
                score = fuzz.ratio(candidate, name)
                if score >= self.fuzzy_min and score > scored.get(inn, 0.0):
                    scored[inn] = score
        if not scored:
            return result
        ranked = sorted(scored.items(), key=lambda item: item[1], reverse=True)
        if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < 3:
            result.ambiguous = [inn for inn, _ in ranked[:2]]
            return result
        result.inns, result.method, result.score = [ranked[0][0]], "fuzzy", ranked[0][1]
        return result

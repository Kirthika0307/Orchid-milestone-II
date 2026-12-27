"""Resolve ingredient, brand and manufacturer input to database ids (task P2.4).

Order for an ingredient or brand value:
1. The curated dictionary (config/oncology_ingredients.yaml): INN, synonyms, brands,
   then fuzzy match on INNs (score >= 92) with an ambiguity check.
2. INNs and synonyms in the database that the dictionary does not list.
3. Brand names that appear in CDSCO records.

"Herceptin" resolves to trastuzumab and the UI says it searched by ingredient
(EC-P2-16); a brand known only from the dictionary gets a note that the brand name
itself is not in the CDSCO records (EC-P2-17). A misspelling close to two INNs is
never resolved automatically: it returns both as suggestions (EC-P2-15).

Anything unresolved falls back to a text match in the records, with a note, so a
filter value is never silently dropped.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from rapidfuzz import fuzz, process
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.models import ActiveIngredient, ApprovalRecord, Manufacturer
from ingestion.normalise.ingredients import IngredientIndex
from ingestion.normalise.manufacturers import ManufacturerIndex, company_key
from ingestion.tagging.rules import KeywordRules
from ingestion.text import match_key

# Lower than ingestion's 92: a user's typo ("trastuzamab") is worth resolving when the
# UI then says "Showing results for trastuzumab", while ingestion must not mis-file a row.
FUZZY_MIN = 85.0
BRAND_FUZZY_MIN = 90.0
MANUFACTURER_FUZZY_MIN = 90.0
AMBIGUITY_GAP = 3.0

Status = Literal["resolved", "ambiguous", "unresolved"]


@dataclass
class ResolvedName:
    input: str
    kind: Literal["ingredient", "manufacturer"]
    status: Status
    ids: list[int] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    method: str = "none"  # exact | synonym | brand | fuzzy | alias | partial | none
    note: str | None = None
    suggestions: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "input": self.input,
            "kind": self.kind,
            "status": self.status,
            "resolved_to": self.names,
            "method": self.method,
            "note": self.note,
            "suggestions": self.suggestions,
        }


@dataclass
class NameCatalog:
    """Names known to the database, plus the curated config dictionaries."""

    inn_ids: dict[str, int]  # inn -> id
    ingredient_names: dict[str, str]  # match_key(inn or synonym) -> inn
    manufacturers: dict[int, str]  # id -> canonical name
    manufacturer_keys: dict[str, set[int]]  # company_key(name or alias) -> ids
    record_brands: dict[str, set[int]]  # match_key(brand in records) -> ingredient ids
    dictionary: IngredientIndex
    aliases: ManufacturerIndex
    keyword_rules: KeywordRules

    # ---- ingredients and brands -------------------------------------------------

    def _ids(self, inns: Iterable[str]) -> tuple[list[int], list[str]]:
        found = [(self.inn_ids[i], i) for i in inns if i in self.inn_ids]
        return [i for i, _ in found], [n for _, n in found]

    def resolve_ingredient(self, text: str) -> ResolvedName:
        key = match_key(text)
        result = ResolvedName(input=text, kind="ingredient", status="unresolved")
        if not key:
            return result

        hit = self.dictionary.resolve(text)
        if hit.method == "fuzzy":
            # Decided below over the dictionary and the database together, so a typo
            # close to an INN known only to the database is still flagged (EC-P2-15).
            hit.inns = []
        if hit.ambiguous:
            result.status, result.suggestions = "ambiguous", hit.ambiguous
            result.note = f"Did you mean {' or '.join(hit.ambiguous)}?"
            return result
        if hit.inns:
            note = None
            if hit.method == "brand":
                note = f"{text} is a brand of {', '.join(hit.inns)}; searched by ingredient."
                if key not in self.record_brands:
                    note += f" The brand name {text} itself is not in the CDSCO records."
            return self._resolved(result, hit.inns, hit.method, note)

        if key in self.ingredient_names:
            inn = self.ingredient_names[key]
            return self._resolved(result, [inn], "exact" if key == inn else "synonym")

        if key in self.record_brands:
            ids = sorted(self.record_brands[key])
            names = sorted(n for n, i in self.inn_ids.items() if i in ids)
            result.status, result.method, result.ids, result.names = "resolved", "brand", ids, names
            if names:
                result.note = f"{text} is a brand of {', '.join(names)}; searched by ingredient."
            return result

        best = _best_per_target(
            _ranked(key, self.ingredient_names, FUZZY_MIN), self.ingredient_names
        )
        if best:
            inns = [inn for inn, _ in best]
            if len(best) > 1 and best[0][1] - best[1][1] < AMBIGUITY_GAP:
                result.status, result.suggestions = "ambiguous", inns[:2]
                result.note = f"Did you mean {' or '.join(inns[:2])}?"
                return result
            return self._resolved(result, inns[:1], "fuzzy", f"Showing results for {inns[0]}.")

        brand = process.extractOne(key, list(self.record_brands), scorer=fuzz.ratio)
        if brand and brand[1] >= BRAND_FUZZY_MIN:
            ids = sorted(self.record_brands[brand[0]])
            names = sorted(n for n, i in self.inn_ids.items() if i in ids)
            if names:
                result.status, result.method, result.ids, result.names = (
                    "resolved",
                    "fuzzy",
                    ids,
                    names,
                )
                result.note = f"Showing results for {', '.join(names)}."
                return result

        result.note = (
            f"{text!r} is not a known ingredient or brand; searched for it in record text."
        )
        return result

    def _resolved(
        self, result: ResolvedName, inns: list[str], method: str, note: str | None = None
    ) -> ResolvedName:
        result.status, result.method, result.names = "resolved", method, list(inns)
        result.ids = self._ids(inns)[0]
        if not result.ids:
            note = f"{note or ''} No CDSCO record lists {', '.join(inns)} yet.".strip()
        result.note = note
        return result

    def ingredients_in_text(self, text: str) -> list[int]:
        """INNs named in a free-text query (exact, synonym or brand) for ranking boosts."""
        hit = self.dictionary.resolve(text)
        inns = list(hit.inns) if hit.method in ("exact", "brand", "fuzzy") else []
        words = match_key(text).split()
        brands = self.dictionary.brands
        used: set[int] = set()  # the longest name wins: "trastuzumab emtansine" is not
        for n in (3, 2, 1):  # also "trastuzumab"
            for i in range(len(words) - n + 1):
                span = set(range(i, i + n))
                if span & used:
                    continue
                phrase = " ".join(words[i : i + n])
                if phrase in self.ingredient_names:
                    inns.append(self.ingredient_names[phrase])
                    used |= span
                elif phrase in brands and len(phrase) >= 4:
                    inns.append(brands[phrase])  # "Can I switch from Herceptin ..."
                    used |= span
                elif phrase in self.record_brands and len(phrase) >= 4:
                    brand_ids = self.record_brands[phrase]
                    inns.extend(inn for inn, id_ in self.inn_ids.items() if id_ in brand_ids)
                    used |= span
        if hit.method == "exact" and len(hit.inns) == 1 and " " in hit.inns[0]:
            # A multi-word INN matched as a whole: drop INNs that are only part of it.
            inns = [i for i in inns if i == hit.inns[0] or i not in hit.inns[0]]
        return self._ids(dict.fromkeys(inns))[0]

    def cancer_types_in_text(self, text: str, synonyms: dict[str, str]) -> list[str]:
        found = [
            r.name
            for r in self.keyword_rules.cancer_types
            if any(p.search(text) for p in r.patterns)
        ]
        key = f" {match_key(text)} "
        found += [v for k, v in synonyms.items() if f" {k} " in key]
        return list(dict.fromkeys(found))

    # ---- manufacturers ----------------------------------------------------------

    def resolve_manufacturer(self, text: str) -> ResolvedName:
        key = company_key(text)
        result = ResolvedName(input=text, kind="manufacturer", status="unresolved")
        if not key:
            return result
        alias = self.aliases.resolve(text)
        if alias and alias.method == "alias":
            alias_key = company_key(alias.canonical)
            if alias_key in self.manufacturer_keys:
                return self._manufacturers(result, self.manufacturer_keys[alias_key], "alias")
        if key in self.manufacturer_keys:
            return self._manufacturers(result, self.manufacturer_keys[key], "exact")

        # Otherwise every company whose name contains all the words typed ("Squibb").
        # Each stays a separate company; none is merged into another (EC-P1C-23).
        words = set(key.split())
        partial = {
            i for k, ids in self.manufacturer_keys.items() if words <= set(k.split()) for i in ids
        }
        if partial:
            return self._manufacturers(result, partial, "partial")

        ranked = _ranked(key, self.manufacturer_keys, MANUFACTURER_FUZZY_MIN, token_set=True)
        if ranked:
            ids = {
                i
                for k, score in ranked
                if ranked[0][1] - score < AMBIGUITY_GAP
                for i in self.manufacturer_keys[k]
            }
            resolved = self._manufacturers(result, ids, "fuzzy")
            resolved.note = f"Showing results for {', '.join(resolved.names)}."
            return resolved

        result.note = f"{text!r} is not a known manufacturer; searched for it in firm names."
        return result

    def _manufacturers(self, result: ResolvedName, ids: Iterable[int], method: str) -> ResolvedName:
        ordered = sorted(set(ids))
        result.status, result.method, result.ids = "resolved", method, ordered
        result.names = [self.manufacturers[i] for i in ordered]
        return result


def _ranked(
    key: str, choices: Iterable[str], minimum: float, *, token_set: bool = False
) -> list[tuple[str, float]]:
    if len(key) < 4:
        return []
    scorer = fuzz.token_set_ratio if token_set else fuzz.ratio
    found = process.extract(key, list(choices), scorer=scorer, score_cutoff=minimum, limit=10)
    return [(str(choice), float(score)) for choice, score, _ in found]


def _best_per_target(
    ranked: list[tuple[str, float]], targets: dict[str, str]
) -> list[tuple[str, float]]:
    """Best score per target (several synonyms can point at one INN), highest first."""
    best: dict[str, float] = {}
    for choice, score in ranked:
        target = targets[choice]
        best[target] = max(score, best.get(target, 0.0))
    return sorted(best.items(), key=lambda item: item[1], reverse=True)


# ---- loading and caching ---------------------------------------------------------

_cache_lock = threading.Lock()
_cache: dict[tuple[Path, tuple[object, ...]], NameCatalog] = {}


def _catalog_version(session: Session) -> tuple[object, ...]:
    """Changes whenever the names in the database may have changed."""
    row = session.execute(
        text(
            "SELECT (SELECT max(id) FROM dataset_versions),"
            " (SELECT count(*) FROM active_ingredients),"
            " (SELECT count(*) FROM manufacturers),"
            " (SELECT max(updated_at) FROM approval_records)"
        )
    ).one()
    return tuple(row)


def _search_dictionary(config_dir: Path) -> IngredientIndex:
    index = IngredientIndex.load(config_dir)
    index.fuzzy_min = FUZZY_MIN
    return index


def load_catalog(session: Session, config_dir: Path) -> NameCatalog:
    version = _catalog_version(session)
    cache_key = (config_dir, version)
    with _cache_lock:
        cached = _cache.get(cache_key)
    if cached is not None:
        return cached

    inn_ids: dict[str, int] = {}
    names: dict[str, str] = {}
    dictionary = _search_dictionary(config_dir)
    names.update(dictionary.names)
    for id_, inn, synonyms in session.execute(
        select(ActiveIngredient.id, ActiveIngredient.inn, ActiveIngredient.synonyms)
    ):
        inn_ids[inn] = id_
        for name in [inn, *(synonyms or [])]:
            names.setdefault(match_key(name), inn)

    manufacturers: dict[int, str] = {}
    manufacturer_keys: dict[str, set[int]] = {}
    for id_, canonical, aliases in session.execute(
        select(Manufacturer.id, Manufacturer.canonical_name, Manufacturer.aliases)
    ):
        manufacturers[id_] = canonical
        for name in [canonical, *(aliases or [])]:
            manufacturer_keys.setdefault(company_key(name), set()).add(id_)

    brands: dict[str, set[int]] = {}
    for brand, ingredient_id in session.execute(
        select(ApprovalRecord.brand_name, ApprovalRecord.active_ingredient_id)
        .where(ApprovalRecord.brand_name.is_not(None))
        .distinct()
    ):
        key = match_key(brand)
        if key and not re.fullmatch(r"[\d ]+", key):
            ids = brands.setdefault(key, set())
            if ingredient_id is not None:
                ids.add(ingredient_id)

    catalog = NameCatalog(
        inn_ids=inn_ids,
        ingredient_names=names,
        manufacturers=manufacturers,
        manufacturer_keys=manufacturer_keys,
        record_brands=brands,
        dictionary=dictionary,
        aliases=ManufacturerIndex.load(config_dir),
        keyword_rules=KeywordRules.load(config_dir),
    )
    with _cache_lock:
        _cache.clear()  # keep only the current version
        _cache[cache_key] = catalog
    return catalog

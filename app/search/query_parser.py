"""Free-text question -> search filters (task P3.5, architecture.md §7.2).

The configured Groq model must call the required `set_search_filters` tool.

What the model returns is never trusted as is:
- Values outside the controlled lists are dropped and logged (EC-P3A-02).
- An ingredient, brand or firm is kept only if the question names it (EC-P3A-03).
- Relative time becomes a year range from the server date (EC-P3A-05).
- UI filters win over parsed ones; a conflict is reported (EC-P3A-04).
- Advice-seeking questions are caught by rules too, not only by the model.
If the model is not configured, times out or fails, search runs on keywords alone and
the response says `parser: "fallback"` (EC-P3A-01).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from app.guardrails.intent import escape_prompt_text, is_advice_question
from app.llm.client import LLMClient, LLMError
from app.search.filters import SearchFilters
from app.search.resolve import NameCatalog
from app.search.vocab import Vocabulary
from ingestion.text import match_key

logger = logging.getLogger(__name__)

PROMPT_VERSION = "parser_v1"
PROMPT_PATH = Path(__file__).resolve().parents[1] / "llm" / "prompts" / f"{PROMPT_VERSION}.txt"
GROUNDING_MIN = 85

Intent = Literal["lookup", "compare", "count", "trend", "medical_advice", "out_of_scope"]


class ParsedQuery(BaseModel):
    """The parser model's output schema."""

    intent: Intent
    active_ingredients: list[str] = Field(default_factory=list)
    brand_names: list[str] = Field(default_factory=list)
    manufacturers: list[str] = Field(default_factory=list)
    cancer_types: list[str] = Field(default_factory=list)
    product_categories: list[str] = Field(default_factory=list)
    dosage_forms: list[str] = Field(default_factory=list)
    strength: str | None = None
    is_biosimilar: bool | None = None
    origin: Literal["imported", "domestic"] | None = None
    approval_year_min: int | None = None
    approval_year_max: int | None = None
    relative_time: Literal["none", "this_year", "last_year", "recently", "last_n_years"] = "none"
    relative_years: int | None = None
    semantic_query: str = ""


@dataclass
class ParseOutcome:
    filters: SearchFilters  # merged: UI filters plus grounded parsed values
    intent: Intent | None
    parser: Literal["llm", "fallback", "off"]
    semantic_query: str
    notices: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)  # parsed values that were not used
    model: str | None = None
    # Fallback only: drug or brand names found in the question became the filter, so
    # the question's words need not appear in record text.
    names_from_question: bool = False


@lru_cache(maxsize=1)
def _template() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def system_prompt(vocab: Vocabulary) -> str:
    return _template().format(
        cancer_types=", ".join(vocab.cancer_types),
        categories=", ".join(vocab.categories),
        dosage_forms=", ".join(vocab.dosage_forms),
    )


def _phrases(text: str, max_words: int = 4) -> list[str]:
    words = match_key(text).split()
    return [
        " ".join(words[i : i + n])
        for n in range(1, max_words + 1)
        for i in range(len(words) - n + 1)
    ]


def ingredient_grounded(value: str, question: str, catalog: NameCatalog) -> bool:
    """The question names this ingredient or brand, or something that resolves to it."""
    key = match_key(value)
    if not key:
        return False
    phrases = _phrases(question)
    if any(p == key or fuzz.ratio(p, key) >= GROUNDING_MIN for p in phrases):
        return True
    targets = set(catalog.resolve_ingredient(value).names)
    if not targets:
        return False
    for phrase in phrases:
        if len(phrase) < 4:
            continue
        hit = catalog.dictionary.resolve(phrase)
        if hit.method in ("exact", "synonym", "brand") and targets & set(hit.inns):
            return True
        if catalog.ingredient_names.get(phrase) in targets:
            return True
    return False


def names_in_question(question: str, catalog: NameCatalog) -> list[str]:
    """INNs the question names exactly, by INN, synonym or brand. No fuzzy guesses.

    Used when the LLM parser is unavailable, so "Firmagon" still finds degarelix.
    """
    hit = catalog.dictionary.resolve(question)
    if hit.method in ("exact", "brand"):
        return list(hit.inns)
    if hit.unknown_conjugate:
        return []  # "trastuzumab govitecan" is not trastuzumab (EC-P1C-18)
    # INNs known only to the database: longest phrase first, words used once.
    words = match_key(question).split()
    used: set[int] = set()
    found: list[str] = []
    for n in range(min(4, len(words)), 0, -1):
        for i in range(len(words) - n + 1):
            span = set(range(i, i + n))
            inn = catalog.ingredient_names.get(" ".join(words[i : i + n]))
            if inn and not span & used:
                used |= span
                if inn not in found:
                    found.append(inn)
    return found


def _with_names(outcome: ParseOutcome, question: str, catalog: NameCatalog) -> ParseOutcome:
    if outcome.filters.active_ingredients or outcome.filters.brand_names:
        return outcome  # the user already chose drugs in the filters
    inns = names_in_question(question, catalog)
    if not inns:
        return outcome
    try:
        outcome.filters = outcome.filters.model_copy(update={"active_ingredients": inns})
    except ValueError:
        return outcome
    outcome.names_from_question = True
    outcome.notices.append(f"Searched for {', '.join(inns)}, named in your question.")
    return outcome


def manufacturer_grounded(value: str, question: str) -> bool:
    words = [w for w in match_key(value).split() if len(w) >= 3]
    text = f" {match_key(question)} "
    return (
        any(f" {w} " in text for w in words)
        or fuzz.partial_ratio(match_key(value), match_key(question)) >= GROUNDING_MIN
    )


def relative_years(parsed: ParsedQuery, today: date) -> tuple[int, int] | None:
    year = today.year
    match parsed.relative_time:
        case "this_year":
            return year, year
        case "last_year":
            return year - 1, year - 1
        case "recently":  # the last 12 months, at year granularity
            return year - 1, year
        case "last_n_years" if parsed.relative_years and 0 < parsed.relative_years <= 50:
            return year - parsed.relative_years, year
    return None


_CATEGORY_CUES: dict[str, tuple[str, ...]] = {
    "chemotherapy_injectable": ("chemo", "cytotoxic"),
    "monoclonal_antibody": ("antibod", "monoclonal"),
    "biosimilar": ("biosimilar", "similar biologic"),
    "immunotherapy": ("immunotherap", "immune checkpoint", "checkpoint inhibitor"),
    "targeted_therapy": ("targeted", "antibody-drug conjugate", " adc ", " adcs "),
    "vaccine": ("vaccin",),
}


def category_stated(category: str, question: str) -> bool:
    """True when the question's own words ask for this product category."""
    text = f" {question.lower()} "
    return any(cue in text for cue in _CATEGORY_CUES.get(category, (category.replace("_", " "),)))


def ground(
    parsed: ParsedQuery, question: str, catalog: NameCatalog, vocab: Vocabulary, today: date
) -> tuple[dict[str, object], list[str], list[str]]:
    """Parsed values that survive validation, plus notices and the dropped values."""
    out: dict[str, object] = {}
    dropped: list[str] = []
    notices: list[str] = []

    def controlled(values: list[str], mapper: object, name: str) -> list[str]:
        kept = []
        for value in values:
            mapped = mapper(value)  # type: ignore[operator]
            if mapped:
                kept.append(mapped)
            else:
                dropped.append(f"{name}={value}")
        return list(dict.fromkeys(kept))

    out["cancer_types"] = controlled(parsed.cancer_types, vocab.cancer_type, "cancer_type")
    categories = controlled(parsed.product_categories, vocab.category, "product_category")
    out["product_categories"] = categories
    out["dosage_forms"] = controlled(parsed.dosage_forms, vocab.dosage_form, "dosage_form")

    for name in ("active_ingredients", "brand_names"):
        kept = []
        for value in getattr(parsed, name):
            if ingredient_grounded(value, question, catalog):
                kept.append(value)
            else:
                dropped.append(f"{name}={value}")
        out[name] = list(dict.fromkeys(kept))
    if out["active_ingredients"] or out["brand_names"]:
        # A named drug already narrows the search. A category the model guessed on top
        # of it (nivolumab -> monoclonal_antibody) only hides records whose category is
        # not set, so keep a category only when the question itself asks for it.
        kept_categories = [c for c in categories if category_stated(c, question)]
        dropped += [f"product_category={c}" for c in categories if c not in kept_categories]
        out["product_categories"] = kept_categories
    firms = [v for v in parsed.manufacturers if manufacturer_grounded(v, question)]
    out["manufacturers"] = firms
    dropped += [f"manufacturers={v}" for v in parsed.manufacturers if v not in firms]

    if parsed.strength and match_key(parsed.strength) in match_key(question):
        out["strength"] = parsed.strength
    elif parsed.strength:
        dropped.append(f"strength={parsed.strength}")
    if parsed.is_biosimilar is not None:
        out["is_biosimilar"] = parsed.is_biosimilar
    if parsed.origin:
        out["origin"] = parsed.origin

    years = relative_years(parsed, today)
    if years:
        out["approval_year_min"], out["approval_year_max"] = years
        notices.append(f"Searched approvals from {years[0]} to {years[1]}.")
    else:
        for name in ("approval_year_min", "approval_year_max"):
            value = getattr(parsed, name)
            if value is not None and str(value) in question:
                out[name] = value
            elif value is not None:
                dropped.append(f"{name}={value}")
    low, high = out.get("approval_year_min"), out.get("approval_year_max")
    if isinstance(low, int) and isinstance(high, int) and low > high:
        out["approval_year_min"], out["approval_year_max"] = high, low
    if dropped:
        logger.info("parser values dropped: %s", ", ".join(dropped))
    return out, notices, dropped


def _describe(name: str, value: object) -> str:
    if isinstance(value, list):
        value = ", ".join(str(v).replace("_", " ") for v in value)
    return f"{name.replace('_', ' ')} {value}"


def merge(ui: SearchFilters, parsed: dict[str, object]) -> tuple[SearchFilters, list[str]]:
    """UI filters win (EC-P3A-04). Parsed values fill only the fields the UI left empty."""
    ui_set = ui.model_dump(exclude_defaults=True)
    merged = ui.model_dump()
    notices: list[str] = []
    year_conflict = False
    for name, value in parsed.items():
        if value in (None, [], ""):
            continue
        if name in ui_set:
            if ui_set[name] != value:
                if name.startswith("approval_year"):
                    year_conflict = True
                else:
                    notices.append(
                        f"Your {_describe(name, ui_set[name])} filter was used instead of "
                        f"{_describe(name, value)} from your question."
                    )
            continue
        if name.startswith("approval_year") and (
            "approval_year_min" in ui_set or "approval_year_max" in ui_set
        ):
            year_conflict = True
            continue
        merged[name] = value
    if year_conflict:
        low, high = ui_set.get("approval_year_min"), ui_set.get("approval_year_max")
        span = f"{low}–{high}" if low and high else f"{low} onwards" if low else f"up to {high}"
        notices.append(f"Your filters limit results to {span}.")
    try:
        return SearchFilters.model_validate(merged), notices
    except ValueError:
        logger.warning("merged filters failed validation; using the UI filters only")
        return ui, notices


def parse_query(
    question: str,
    ui_filters: SearchFilters,
    *,
    client: LLMClient | None,
    model: str,
    timeout_s: float,
    catalog: NameCatalog,
    vocab: Vocabulary,
    today: date,
) -> ParseOutcome:
    rule_advice = is_advice_question(question)
    fallback = ParseOutcome(
        filters=ui_filters,
        intent="medical_advice" if rule_advice else None,
        parser="off" if client is None else "fallback",
        semantic_query=question,
    )
    if not question.strip():
        return fallback
    if client is None:
        return _with_names(fallback, question, catalog)
    try:
        result = client.generate_structured(
            model=model,
            system=system_prompt(vocab),
            user=(
                f"<question>{escape_prompt_text(question)}</question>\n"
                f"<today>{today.isoformat()}</today>"
            ),
            output=ParsedQuery,
            max_tokens=2000,
            effort="low",
            timeout_s=timeout_s,
            purpose="parse",
            tool_name="set_search_filters",
        )
    except LLMError as exc:
        logger.warning("Query parser failed (%s); using keyword search", exc.kind)
        fallback.notices.append(
            "Search used your words directly; the question parser was unavailable."
        )
        return _with_names(fallback, question, catalog)
    except Exception:
        logger.exception("Query parser crashed; using keyword search")
        return _with_names(fallback, question, catalog)

    parsed = result.parsed
    values, notices, dropped = ground(parsed, question, catalog, vocab, today)
    filters, merge_notices = merge(ui_filters, values)
    intent: Intent = "medical_advice" if rule_advice else parsed.intent
    return ParseOutcome(
        filters=filters,
        intent=intent,
        parser="llm",
        semantic_query=parsed.semantic_query.strip() or question,
        notices=notices + merge_notices,
        dropped=dropped,
        model=result.model,
    )

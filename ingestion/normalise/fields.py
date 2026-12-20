"""Field parsers (task P1.11): dates, strengths, dosage forms and routes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml

from ingestion.text import MONTH_PATTERN, MONTHS, clean_text, match_key

# --- dates ---------------------------------------------------------------------------

_ISO = re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b")
_DMY = re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4}|\d{2})\b")
_D_MON_Y = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?[\s./-]*({MONTH_PATTERN})\b\.?[\s.,/-]*(\d{{4}}|\d{{2}})\b",
    re.IGNORECASE,
)
_MON_D_Y = re.compile(
    rf"\b({MONTH_PATTERN})\b\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.IGNORECASE
)
_MON_Y = re.compile(rf"\b({MONTH_PATTERN})\b\.?[\s,'-]*(\d{{4}})\b", re.IGNORECASE)


@dataclass(frozen=True)
class ParsedDate:
    value: date | None
    precision: Literal["day", "month"] | None = None
    issues: tuple[str, ...] = ()
    ambiguous: bool = False


def _year(text: str) -> int:
    year = int(text)
    # Two-digit years are always 20xx: CDSCO lists start in the 2000s (EC-P1C-03).
    return 2000 + year if year < 100 else year


def parse_date(
    text: str | None,
    *,
    period: tuple[date, date] | None = None,
    today: date | None = None,
) -> ParsedDate:
    """Parse the first date in a cell. Day-first, as Indian documents write dates.

    Issues: "missing", "no_date", "invalid_date", "future_date", "outside_period".
    """
    cleaned = clean_text(text)
    if not cleaned:
        return ParsedDate(None, issues=("missing",))

    found: list[tuple[int, int, str, re.Match[str]]] = []
    for kind, pattern in (
        ("iso", _ISO),
        ("dmy", _DMY),
        ("d_mon_y", _D_MON_Y),
        ("mon_d_y", _MON_D_Y),
        ("mon_y", _MON_Y),
    ):
        match = pattern.search(cleaned)
        if match:
            found.append((match.start(), -len(match.group(0)), kind, match))
    if not found:
        return ParsedDate(None, issues=("no_date",))
    # The earliest date in the cell wins (EC-P1C-06); at the same position, the longest.
    _, _, kind, match = min(found, key=lambda item: (item[0], item[1]))
    g = match.groups()

    precision: Literal["day", "month"] = "day"
    ambiguous = False
    try:
        if kind == "iso":
            value = date(int(g[0]), int(g[1]), int(g[2]))
        elif kind == "dmy":
            day, month = int(g[0]), int(g[1])
            ambiguous = day <= 12 and month <= 12 and day != month
            value = date(_year(g[2]), month, day)
        elif kind == "d_mon_y":
            value = date(_year(g[2]), MONTHS[g[1].lower()], int(g[0]))
        elif kind == "mon_d_y":
            value = date(int(g[2]), MONTHS[g[0].lower()], int(g[1]))
        else:
            value = date(int(g[1]), MONTHS[g[0].lower()], 1)
            precision = "month"  # EC-P1C-07
    except ValueError:
        return ParsedDate(None, issues=("invalid_date",))  # EC-P1C-04

    issues: list[str] = []
    if today is not None and value > today:
        issues.append("future_date")
    if period is not None and not (period[0] <= value <= period[1]):
        issues.append("outside_period")  # EC-P1C-05
    return ParsedDate(value, precision, tuple(issues), ambiguous)


# --- strengths -----------------------------------------------------------------------

_NUMBER = r"(\d+(?:[.,]\d+)?|[.,]\d+)"
_UNIT = r"(mcg|µg|μg|ug|mg|miu|mu|ml|iu|units?|cfu|g|l|u|%\s*w/v|%\s*v/v|%)"
_PER_UNIT = r"(ml|l|vial|dose|kit|ampoule|syringe|pfs|g|mg)"
_STRENGTH = re.compile(
    rf"{_NUMBER}\s*{_UNIT}(?![a-z])(?:\s*(?:/|per|in)\s*{_NUMBER}?\s*{_PER_UNIT}(?![a-z]))?",
    re.IGNORECASE,
)
_UNIT_NAMES = {
    "mcg": "mcg",
    "µg": "mcg",
    "μg": "mcg",
    "ug": "mcg",
    "mg": "mg",
    "g": "g",
    "ml": "mL",
    "l": "L",
    "iu": "IU",
    "miu": "MIU",
    "mu": "MU",
    "u": "units",
    "unit": "units",
    "units": "units",
    "cfu": "CFU",
    "vial": "vial",
    "dose": "dose",
    "kit": "kit",
    "ampoule": "ampoule",
    "syringe": "syringe",
    "pfs": "syringe",
}


def _number(text: str) -> float:
    if re.fullmatch(r"\d{1,3}(,\d{3})+", text):
        return float(text.replace(",", ""))  # thousands separator
    text = text.replace(",", ".")  # decimal comma (EC-P1C-12)
    return float("0" + text if text.startswith(".") else text)


def _unit(text: str) -> str:
    key = re.sub(r"\s+", "", text.lower())
    return _UNIT_NAMES.get(key, key)


def parse_strengths(text: str | None) -> list[dict[str, Any]]:
    """Every strength in a cell, e.g. "100 mg/10 mL & 500 mg/50 mL" → two (EC-P1C-10)."""
    cleaned = clean_text(text)
    strengths = []
    for match in _STRENGTH.finditer(cleaned):
        value, unit, per_value, per_unit = match.groups()
        strengths.append(
            {
                "value": _number(value),
                "unit": _unit(unit),
                "per_value": _number(per_value) if per_value else (1.0 if per_unit else None),
                "per_unit": _unit(per_unit) if per_unit else None,
                "text": match.group(0),
            }
        )
    return strengths


# --- dosage forms and routes -----------------------------------------------------------

# Most specific first: a "lyophilised powder in a vial" is a lyophilised powder.
FORM_PRIORITY = (
    "lyophilised_powder",
    "concentrate_for_infusion",
    "suspension",
    "prefilled_syringe",
    "oral_solid",
    "solution_for_injection",
    "vial",
)
CONTAINERS = ("vial", "prefilled_syringe")


@dataclass(frozen=True)
class DosageForm:
    form: str | None
    container: str | None = None
    is_kit: bool = False


@dataclass(frozen=True)
class Vocabulary:
    forms: dict[str, list[str]]
    routes: dict[str, list[str]]

    @classmethod
    def load(cls, config_dir: Path) -> Vocabulary:
        data = yaml.safe_load((config_dir / "dosage_forms.yaml").read_text(encoding="utf-8"))
        return cls(forms=data["dosage_forms"], routes=data["routes"])


def _present(text_key: str, synonyms: list[str]) -> bool:
    return any(re.search(rf"\b{re.escape(match_key(s))}\b", text_key) for s in synonyms if s)


def map_dosage_form(text: str | None, vocabulary: Vocabulary) -> DosageForm:
    key = match_key(text)
    if not key:
        return DosageForm(None)
    found = {name for name, synonyms in vocabulary.forms.items() if _present(key, synonyms)}
    container = next((c for c in CONTAINERS if c in found), None)
    if "+" in (text or "") or re.search(r"\bkit\b", key):
        return DosageForm("other", container, is_kit=True)  # EC-P1C-15
    form = next((f for f in FORM_PRIORITY if f in found), None)
    return DosageForm(form, container)


def map_route(text: str | None, vocabulary: Vocabulary) -> str | None:
    key = match_key(text)
    for name, synonyms in vocabulary.routes.items():
        if synonyms and _present(key, synonyms):
            return name
    return None

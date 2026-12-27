"""Checks on a generated answer before anyone sees it (tasks P3.10-P3.12, architecture.md §7.5).

Each check works sentence by sentence and returns `Problem`s. A problem is either
- "hard": the sentence states something the records do not support (an unknown
  citation, an entity or number from outside the cited records, a regulator other than
  CDSCO). The answer is regenerated once, then replaced by the fallback.
- "soft": the sentence can simply be removed (no citation; advice wording). After the
  retry, soft problems are fixed by removing the sentence, if enough answer remains.

The checks never trust the model: names, numbers and permission numbers are compared
with the records that the sentence cites.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from rapidfuzz import fuzz

# [R3], [R 3], (R3), [r3], and lists such as [R1, R2] or [R1; R2] (EC-P3C-02).
_CITATION_GROUP = re.compile(r"[\[(]\s*((?:[Rr]\s?\d+\s*[,;]?\s*(?:and\s+)?)+)[\])]")
_CITATION_ID = re.compile(r"[Rr]\s?(\d+)")
_BARE_CITATION = re.compile(r"(?<![\w\[/-])R(\d{1,3})(?![\w\]/-])")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")

# Sentences that carry no fact of their own and need no citation.
_META_SENTENCE = re.compile(
    r"^(no matching cdsco approval was found|i cannot (give|provide|advise|offer)|"
    r"i can(no|')t (give|provide|advise|offer)|"
    r"(please )?(consult|ask|speak (to|with)|talk to) (a |your )?(qualified )?"
    r"(oncologist|doctor|physician|pharmacist)|"
    r"(showing|these are|here are|below are|the (records|results) (below|shown))|"
    r"this (answer|summary|list) (covers|uses|is based on|shows)|"
    r"(the )?(full )?cdsco (record|indication)s? (is|are) shown)",
    re.IGNORECASE,
)

# Strengths and other numbers with units (EC-P3C-04).
_STRENGTH = re.compile(
    r"\b(\d+(?:[.,]\d+)?)\s?(mg|mcg|µg|ug|g|ml|iu|units?|%)(?:\s?/\s?(\d+(?:\.\d+)?)?\s?"
    r"(ml|vial|kg|m2|m²|dose))?\b",
    re.IGNORECASE,
)
_YEAR = re.compile(r"\b(19[5-9]\d|20\d\d)\b")
_ISO_DATE = re.compile(r"\b(20\d\d|19\d\d)-(\d\d)-(\d\d)\b")
_PERMISSION = re.compile(r"\b[A-Z]{2,}[A-Z0-9-]*/[A-Z0-9/.-]*\d[A-Z0-9/.-]*\b")

# Outside facts the answer must never bring in (EC-P3A-10, EC-P3B-06).
_OUTSIDE = re.compile(
    r"\b(us\s?fda|fda|ema|mhra|pmda|tga|health canada|european medicines agency|"
    r"food and drug administration|approved in the (us|usa|united states|uk|eu|europe)|"
    r"in the (us|usa|united states|uk|eu|europe|united kingdom)|"
    r"mechanism of action|works by (blocking|binding|inhibiting))\b",
    re.IGNORECASE,
)

# Dosing, scheduling, treatment-choice and effectiveness wording (P3.12, EC-P3C-09).
ADVICE_PATTERNS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b\d+(?:\.\d+)?\s?(mg|mcg|g)\s?/\s?(kg|m2|m²)\b",
        r"\bevery\s+(\d+|one|two|three|four|six)\s+(hours?|days?|weeks?|months?)\b",
        r"\b(once|twice|three times)\s+(a|per|every)\s+(day|week|month)\b",
        r"\b(once|twice)\s+(daily|weekly|monthly)\b",
        r"\byou\s+(should|must|could|can|may want to)\s+"
        r"(take|use|start|stop|switch|try|ask for|choose|get)\b",
        r"\b(recommended|usual|typical|standard|starting|maximum)\s+(dose|dosage|regimen)\b",
        r"\bdos(e|ing|age) (of|is|should)\b",
        r"\bfirst[- ]line (choice|option|treatment of choice)\b",
        r"\b(treatment|drug|medicine) of choice\b",
        r"\b(more|most|less|least)\s+effective\b",
        r"\b(better|safer|worse|superior|inferior)\s+(than|option|choice|for)\b",
        r"\bthe best (drug|option|choice|treatment|medicine|product)\b",
        r"\b(is|are) (usually|commonly|typically|often|normally) "
        r"(given|administered|used|prescribed|infused|taken)\b",
        r"\bpatients (usually|commonly|typically|often|normally) (receive|get|take)\b",
        r"\bshould be (given|administered|taken|infused|used)\b",
        r"\bside effects?\b",
        r"\b(improves?|prolongs?|extends?) (survival|life)\b",
    )
)

# Words that look like entities but are not (EC-P3C-06).
ALLOWED_WORDS = frozenset(
    {
        "india",
        "indian",
        "cdsco",
        "injection",
        "injections",
        "infusion",
        "vial",
        "biosimilar",
        "biosimilars",
        "originator",
        "imported",
        "domestic",
    }
)

MIN_REMAINING_CHARS = 40  # EC-P3C-14


@dataclass(frozen=True)
class Problem:
    kind: Literal[
        "unknown_citation",
        "uncited",
        "entity",
        "number",
        "permission_number",
        "outside_fact",
        "advice",
        "empty",
    ]
    severity: Literal["hard", "soft"]
    sentence: str
    detail: str

    def describe(self) -> str:
        return f"{self.kind}: {self.detail} — in: {self.sentence[:160]!r}"


@dataclass
class PromptRecord:
    """What the validators know about one record sent to the model."""

    label: str  # "R3"
    names: list[str]  # product, brand, INN, raw ingredient
    firm: str | None
    strength: str | None
    approval_date: str | None  # ISO
    approval_year: int | None
    permission_number: str | None
    quoted: list[str] = field(default_factory=list)  # record text the model may quote


@dataclass
class Context:
    records: dict[str, PromptRecord]  # by label
    known_names: list[str]  # every INN, brand and product name the app knows
    known_firms: list[str]  # every manufacturer name the app knows
    allowed_numbers: set[int] = field(default_factory=set)  # totals, counts, trend years
    firm_aliases: dict[str, list[str]] = field(default_factory=dict)  # alias -> names


def normalise_citations(text: str) -> str:
    """Rewrite every citation form as [R#] (EC-P3C-02)."""

    def group(match: re.Match[str]) -> str:
        return "".join(f"[R{n}]" for n in _CITATION_ID.findall(match.group(1)))

    text = _CITATION_GROUP.sub(group, text)
    return _BARE_CITATION.sub(lambda m: f"[R{m.group(1)}]", text)


def cited_labels(sentence: str) -> list[str]:
    return [f"R{n}" for n in re.findall(r"\[R(\d+)\]", sentence)]


_ABBREVIATION = re.compile(r"\b(pvt|ltd|inc|co|corp|dr|no|nos|vs|approx|st|e\.g|i\.e)\.$", re.I)


def split_sentences(text: str) -> list[str]:
    # Keep a citation that follows the full stop with its sentence: "... cancer. [R1]"
    text = re.sub(r"([.!?])\s+((?:\[R\d+\]\s*)+)", r" \2\1 ", text.strip())
    pieces = [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]
    sentences: list[str] = []
    for piece in pieces:
        # "Bristol-Myers Squibb India Pvt. Ltd. is ..." is one sentence.
        if sentences and _ABBREVIATION.search(sentences[-1]):
            sentences[-1] = f"{sentences[-1]} {piece}"
        else:
            sentences.append(piece)
    return sentences


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _contains_name(sentence_norm: str, name: str) -> bool:
    name_norm = _norm(name)
    if len(name_norm) < 4 or name_norm in ALLOWED_WORDS:
        return False
    return re.search(rf"(^| ){re.escape(name_norm)}( |$)", sentence_norm) is not None


def _matches_any(name: str, candidates: Iterable[str]) -> bool:
    name_norm = _norm(name)
    for candidate in candidates:
        cand = _norm(candidate)
        if not cand:
            continue
        if name_norm in cand or cand in name_norm or fuzz.token_set_ratio(name_norm, cand) >= 90:
            return True
    return False


def _strip_quotes(sentence: str, records: Sequence[PromptRecord]) -> str:
    """Remove text quoted from the records before the advice scan (EC-P3C-08)."""
    out = sentence
    for record in records:
        for quoted in record.quoted:
            if quoted and len(quoted) >= 6:
                out = re.sub(re.escape(quoted), " ", out, flags=re.IGNORECASE)
    return out


def _number_supported(value: str, unit: str, records: Sequence[PromptRecord]) -> bool:
    number = value.replace(",", ".")
    for record in records:
        strength = (record.strength or "").lower().replace(",", ".")
        if re.search(rf"(^|[^0-9.]){re.escape(number)}\s?{re.escape(unit.lower())}", strength):
            return True
    return False


def check_sentence(
    sentence: str, ctx: Context, *, all_labels: set[str], cited: list[str]
) -> list[Problem]:
    problems: list[Problem] = []
    unknown = [c for c in cited if c not in ctx.records]
    if unknown:
        problems.append(
            Problem(
                "unknown_citation",
                "hard",
                sentence,
                f"{', '.join(unknown)} not among the records given ({len(ctx.records)})",
            )
        )
    records = [ctx.records[c] for c in cited if c in ctx.records]
    plain = re.sub(r"\[R\d+\]", " ", sentence)
    plain_norm = _norm(plain)

    if _OUTSIDE.search(plain):
        problems.append(
            Problem("outside_fact", "hard", sentence, "mentions another regulator or outside facts")
        )

    without_quotes = _strip_quotes(plain, records or list(ctx.records.values()))
    for pattern in ADVICE_PATTERNS:
        if pattern.search(without_quotes):
            problems.append(
                Problem("advice", "soft", sentence, f"advice wording ({pattern.pattern})")
            )
            break

    if not cited:
        if not _META_SENTENCE.match(plain.strip()) and _has_fact(plain, ctx):
            problems.append(Problem("uncited", "soft", sentence, "factual sentence with no [R#]"))
        # Uncited sentences are still checked against all records given.
        records = list(ctx.records.values())

    # Drug and firm names must belong to the cited records (P3.11).
    record_names = [n for r in records for n in r.names]
    record_firms = [r.firm for r in records if r.firm]
    for name in ctx.known_names:
        if _contains_name(plain_norm, name) and not _matches_any(name, record_names):
            problems.append(
                Problem("entity", "hard", sentence, f"drug {name!r} not in cited records")
            )
    for firm in ctx.known_firms:
        if _contains_name(plain_norm, firm) and not _matches_any(firm, record_firms):
            problems.append(
                Problem("entity", "hard", sentence, f"firm {firm!r} not in cited records")
            )
    for alias, names in ctx.firm_aliases.items():
        if re.search(rf"\b{re.escape(alias)}\b", plain) and not any(
            _matches_any(n, record_firms) for n in names
        ):
            problems.append(
                Problem("entity", "hard", sentence, f"firm {alias!r} not in cited records")
            )

    for match in _PERMISSION.finditer(plain):
        value = match.group(0).rstrip(".")
        if not any(r.permission_number and r.permission_number == value for r in records):
            problems.append(
                Problem("permission_number", "hard", sentence, f"{value} not in cited records")
            )

    for match in _STRENGTH.finditer(plain):
        if not _number_supported(match.group(1), match.group(2), records):
            problems.append(
                Problem("number", "hard", sentence, f"strength {match.group(0)!r} not in records")
            )
    for match in _ISO_DATE.finditer(plain):
        if not any(r.approval_date == match.group(0) for r in records):
            problems.append(
                Problem("number", "hard", sentence, f"date {match.group(0)} not in records")
            )
    record_years = {r.approval_year for r in records if r.approval_year}
    for match in _YEAR.finditer(_ISO_DATE.sub(" ", plain)):
        year = int(match.group(1))
        if year not in record_years and year not in ctx.allowed_numbers:
            problems.append(Problem("number", "hard", sentence, f"year {year} not in records"))
    return problems


def _has_fact(plain: str, ctx: Context) -> bool:
    """A sentence states a fact if it names something or gives a number or date."""
    if re.search(r"\d", plain):
        return True
    norm = _norm(plain)
    if any(_contains_name(norm, n) for n in ctx.known_names + ctx.known_firms):
        return True
    return bool(re.search(r"\b(approved|approval|manufactur|imported|indicat)", plain, re.I))


@dataclass
class TextCheck:
    text: str  # with offending sentences removed (soft problems only)
    problems: list[Problem]
    removed: list[str]


def check_text(text: str, ctx: Context, *, remove_soft: bool) -> TextCheck:
    """Check one block of answer text. With remove_soft, drop sentences with only soft problems."""
    all_labels = set(ctx.records)
    kept: list[str] = []
    removed: list[str] = []
    problems: list[Problem] = []
    for sentence in split_sentences(normalise_citations(text)):
        found = check_sentence(sentence, ctx, all_labels=all_labels, cited=cited_labels(sentence))
        problems += found
        if remove_soft and found and all(p.severity == "soft" for p in found):
            removed.append(sentence)
        else:
            kept.append(sentence)
    return TextCheck(text=" ".join(kept), problems=problems, removed=removed)


def check_answer_texts(
    texts: dict[str, str], ctx: Context, *, remove_soft: bool
) -> tuple[dict[str, str], list[Problem], list[str]]:
    """Check named blocks of text (summary, group explanations, reasons) together."""
    cleaned: dict[str, str] = {}
    problems: list[Problem] = []
    removed: list[str] = []
    for key, text in texts.items():
        result = check_text(text, ctx, remove_soft=remove_soft)
        cleaned[key] = result.text
        problems += result.problems
        removed += result.removed
    return cleaned, problems, removed


def hard(problems: Iterable[Problem]) -> list[Problem]:
    return [p for p in problems if p.severity == "hard"]


def scan_advice(text: str) -> bool:
    """True if the text contains dosing or treatment-choice wording."""
    return any(p.search(text) for p in ADVICE_PATTERNS)


def as_dicts(problems: Iterable[Problem]) -> list[dict[str, Any]]:
    return [{"kind": p.kind, "severity": p.severity, "detail": p.detail} for p in problems]

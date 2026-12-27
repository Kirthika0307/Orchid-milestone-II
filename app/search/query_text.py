"""Clean free-text queries before search (EC-P2-18, EC-P2-20, EC-P2-21)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from app.search.filters import MAX_QUERY_CHARS
from ingestion.text import clean_text

# Words that carry no meaning for this dataset: every record is a CDSCO approval
# in India. Removing them keeps "which X are approved in India" focused on X.
_STOP_WORDS_TEXT = """
    a an and any are all available be by can cdsco do does drug drugs for from give has
    have how i in india indian is it list me medicine medicines of on or please product
    products show tell the there what which with approved approval approvals find get
    injectable injectables much many often given should take taking dose dosage doses
    best better recommend suggest side effect effects work works compare vs versus trend
    per year years change changed number count
    """
STOP_WORDS = frozenset(_STOP_WORDS_TEXT.split())


@dataclass
class CleanQuery:
    text: str  # cleaned text for full-text and trigram search; "" when empty
    terms: list[str] = field(default_factory=list)  # meaningful words, lower case
    notices: list[str] = field(default_factory=list)


def _is_symbol(char: str) -> bool:
    # So (emoji and other symbols), Cs (surrogates), Co (private use), Cn (unassigned).
    return unicodedata.category(char) in {"So", "Sk", "Cs", "Co", "Cn"}


def _is_non_latin_letter(char: str) -> bool:
    return char.isalpha() and not ("LATIN" in unicodedata.name(char, "") or char.isascii())


def clean_query(raw: str) -> CleanQuery:
    notices: list[str] = []
    text = clean_text(raw)
    if len(text) > MAX_QUERY_CHARS:
        text = text[:MAX_QUERY_CHARS].rsplit(" ", 1)[0]
        notices.append(f"Your query was shortened to its first {MAX_QUERY_CHARS} characters.")
    text = "".join(" " if _is_symbol(c) else c for c in text)
    letters = [c for c in text if c.isalpha()]
    if letters and sum(_is_non_latin_letter(c) for c in letters) / len(letters) > 0.3:
        notices.append(
            "Only English search is supported for now. Try the drug, brand or cancer name in "
            "English, or use the filters."
        )
    text = re.sub(r"\s+", " ", text).strip()
    words = re.findall(r"[0-9a-z]+(?:[-/][0-9a-z]+)*", text.lower())
    terms = [w for w in words if w not in STOP_WORDS]
    if not any(ch.isalnum() for ch in text):
        text = ""  # only punctuation or emoji: treat as an empty query
    return CleanQuery(text=text, terms=terms, notices=notices)

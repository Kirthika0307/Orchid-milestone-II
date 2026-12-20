"""Text clean-up shared by extraction and normalisation."""

from __future__ import annotations

import re
import unicodedata

# Zero-width characters, the byte-order mark and soft hyphens (EC-P1B-14).
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None)
# Hyphen and dash variants that NFKC leaves alone.
_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"), "-")
# Footnote markers (EC-P1B-12). Superscript digits must go before NFKC turns them into digits.
_SUPERSCRIPTS = re.compile(r"[\u00b9\u00b2\u00b3\u2070-\u2079]+")
_TRAILING_MARKERS = re.compile(r"[*\u2020\u2021#]+$")
_WHITESPACE = re.compile(r"\s+")
_NON_ALNUM = re.compile(r"[^0-9a-z]+")

_MONTH_NAMES = (
    ("jan", "january"),
    ("feb", "february"),
    ("mar", "march"),
    ("apr", "april"),
    ("may",),
    ("jun", "june"),
    ("jul", "july"),
    ("aug", "august"),
    ("sep", "sept", "september"),
    ("oct", "october"),
    ("nov", "november"),
    ("dec", "december"),
)
MONTHS: dict[str, int] = {
    name: number for number, names in enumerate(_MONTH_NAMES, start=1) for name in names
}
# Longest names first, so "march" wins over "mar".
MONTH_PATTERN = "|".join(sorted(MONTHS, key=len, reverse=True))


def clean_text(value: str | None) -> str:
    """Unicode-normalise, remove invisible characters and collapse whitespace."""
    if not value:
        return ""
    text = value.translate(_INVISIBLE)
    text = unicodedata.normalize("NFKC", text).translate(_DASHES)
    return _WHITESPACE.sub(" ", text).strip()


def clean_name(value: str | None) -> str:
    """clean_text, plus removal of footnote markers. For product, ingredient and firm names."""
    if not value:
        return ""
    text = _SUPERSCRIPTS.sub("", value)
    text = clean_text(text)
    return _TRAILING_MARKERS.sub("", text).strip()


def match_key(value: str | None) -> str:
    """Lower-case letters and digits separated by single spaces, for comparing labels."""
    return _NON_ALNUM.sub(" ", clean_text(value).lower()).strip()

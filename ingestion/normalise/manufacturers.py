"""Manufacturer and importer names (task P1.13).

Names are matched on a key with legal suffixes removed ("Pvt. Ltd.", "Limited", ...)
and on explicit aliases from config/manufacturer_aliases.yaml. Fuzzy similarity is
only reported, never used to merge two companies: "Intas Pharmaceuticals" and
"Intas Biopharma" stay separate (EC-P1C-23).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml
from rapidfuzz import fuzz

from ingestion.text import clean_name, match_key

_LEGAL_SUFFIXES = (
    "private limited",
    "pvt ltd",
    "pvt",
    "limited",
    "ltd",
    "incorporated",
    "inc",
    "llc",
    "gmbh",
    "corporation",
    "corp",
    "company",
    "co",
    "plc",
    "s a",
    "sa",
    "ag",
    "b v",
    "bv",
)
_SUFFIX_RE = re.compile(rf"(?:\s+(?:{'|'.join(_LEGAL_SUFFIXES)}))+$")
_IMPORTER_MANUFACTURER = re.compile(
    r"imported\s+by\s*:?\s*(?P<importer>.+?)\s*[;,]?\s*manufactured\s+by\s*:?\s*(?P<maker>.+)$",
    re.IGNORECASE,
)
_MANUFACTURER_IMPORTER = re.compile(
    r"manufactured\s+by\s*:?\s*(?P<maker>.+?)\s*[;,]?\s*imported\s+by\s*:?\s*(?P<importer>.+)$",
    re.IGNORECASE,
)


def company_key(name: str | None) -> str:
    return _SUFFIX_RE.sub("", match_key(name)).strip()


@dataclass(frozen=True)
class FirmNames:
    firm: str | None  # the name to show as "manufacturer or importer"
    importer: str | None
    manufacturer: str | None


def split_firm(text: str | None) -> FirmNames:
    """Separate "Imported by X; Manufactured by Y" into both names (EC-P1C-24)."""
    cleaned = clean_name(text)
    if not cleaned:
        return FirmNames(None, None, None)
    for pattern in (_IMPORTER_MANUFACTURER, _MANUFACTURER_IMPORTER):
        match = pattern.search(cleaned)
        if match:
            importer = match.group("importer").strip(" ;,")
            maker = match.group("maker").strip(" ;,")
            return FirmNames(importer, importer, maker)
    return FirmNames(cleaned, None, None)


@dataclass(frozen=True)
class CompanyMatch:
    canonical: str
    method: str  # alias | key | new
    similar_to: str | None = None


class ManufacturerIndex:
    def __init__(self, aliases: dict[str, str]):
        self._aliases = aliases  # company_key(alias) -> canonical name
        self._known: dict[str, str] = {company_key(c): c for c in aliases.values()}

    @classmethod
    def load(cls, config_dir: Path) -> ManufacturerIndex:
        path = config_dir / "manufacturer_aliases.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        aliases: dict[str, str] = {}
        for item in data.get("manufacturers") or []:
            for alias in [item["canonical"], *(item.get("aliases") or [])]:
                aliases[company_key(alias)] = item["canonical"]
        return cls(aliases)

    def resolve(self, name: str | None) -> CompanyMatch | None:
        cleaned = clean_name(name)
        key = company_key(cleaned)
        if not key:
            return None
        if key in self._aliases:
            return CompanyMatch(self._aliases[key], "alias")
        if key in self._known:
            return CompanyMatch(self._known[key], "key")
        similar = max(
            ((fuzz.token_sort_ratio(key, k), c) for k, c in self._known.items()),
            default=(0.0, None),
        )
        self._known[key] = cleaned
        return CompanyMatch(cleaned, "new", similar[1] if similar[0] >= 90 else None)

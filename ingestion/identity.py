"""Record identity (task P1.16).

The record key stays the same across versions of a document, so re-ingesting a
newer CT-18 list updates rows instead of duplicating them.

- With a permission number: source + normalised permission number + product key.
  The product key separates two products that share a permission number
  (EC-P1C-27). Permission numbers are normalised so that "BIO/CT-18/2023/0123" and
  "BIO/CT18/2023/123" give the same key (EC-P1C-26).
- Without one: source + product key + manufacturer key + approval date + strength.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import date

from ingestion.normalise.manufacturers import company_key
from ingestion.text import clean_text, match_key

_TOKEN = re.compile(r"[A-Z]+|\d+")


def normalise_permission_number(text: str | None) -> str | None:
    cleaned = clean_text(text).upper()
    tokens = _TOKEN.findall(cleaned)
    if not tokens:
        return None
    return "/".join(str(int(t)) if t.isdigit() else t for t in tokens)


def product_key(inns: Sequence[str], product_name: str | None) -> str:
    if inns:
        return "+".join(sorted(inns))
    return match_key(product_name).replace(" ", "")


def _sha1(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()


def record_key(
    *,
    source_id: str,
    permission_number: str | None,
    inns: Sequence[str],
    product_name: str | None,
    firm: str | None,
    approval_date: date | None,
    strength: str | None,
) -> str:
    product = product_key(inns, product_name)
    permission = normalise_permission_number(permission_number)
    if permission:
        return _sha1(source_id, "perm", permission, product)
    return _sha1(
        source_id,
        "row",
        product,
        company_key(firm),
        approval_date.isoformat() if approval_date else "",
        match_key(strength).replace(" ", ""),
    )


def disambiguate(key: str, extra: str) -> str:
    """A different key for a second row that produced the same key in one document."""
    return _sha1(key, extra)

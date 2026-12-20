from __future__ import annotations

from datetime import date

import pytest

from ingestion.registry import logical_key, parse_period
from ingestion.text import clean_name, clean_text, match_key


def test_clean_text_normalises_unicode_and_space() -> None:
    assert (
        clean_text("  Trastuzumab\u00a0\u200b Injection\n 440\u2009mg ")
        == "Trastuzumab Injection 440 mg"
    )
    assert clean_text("BIO\u2013CT\u221218") == "BIO-CT-18"
    assert clean_text(None) == ""


def test_clean_name_strips_footnote_markers() -> None:
    assert clean_name("Pembrolizumab\u00b9") == "Pembrolizumab"
    assert clean_name("Rituximab*") == "Rituximab"


def test_match_key() -> None:
    assert match_key("Name of the Drug:") == "name of the drug"
    assert match_key("S. No.") == "s no"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("CT-18 Approvals Jan, 2020 - June 2026", (date(2020, 1, 1), date(2026, 6, 30))),
        ("CT-18 Approvals Jan, 2020 - march 2026", (date(2020, 1, 1), date(2026, 3, 31))),
        ("List Feb 2024 to Feb 2024", (date(2024, 2, 1), date(2024, 2, 29))),
        ("List June 2026 - Jan 2020", None),
        ("Approved new drugs 2025", None),
    ],
)
def test_parse_period(text: str, expected: tuple[date, date] | None) -> None:
    assert parse_period(text) == expected


def test_logical_key_ignores_period() -> None:
    a = logical_key("ct18_rdna", "CT-18 Approvals Jan, 2020 - June 2026")
    b = logical_key("ct18_rdna", "CT-18 Approvals Jan, 2020 - march 2026")
    assert a == b
    assert a != logical_key("ct18_rdna", "Other list Jan 2020 - June 2026")
    assert a != logical_key("new_drugs_yearly", "CT-18 Approvals Jan, 2020 - June 2026")

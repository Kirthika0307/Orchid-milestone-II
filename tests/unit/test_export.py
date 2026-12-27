import pytest

from app.api.export import _cell


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("=HYPERLINK(\"https://example.test\")", "'=HYPERLINK(\"https://example.test\")"),
        ("  +SUM(A1:A2)", "'  +SUM(A1:A2)"),
        ("Approved product", "Approved product"),
        (None, ""),
    ],
)
def test_csv_cells_cannot_be_interpreted_as_formulas(value: object, expected: str) -> None:
    assert _cell(value) == expected

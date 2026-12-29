import pytest

from app.api.export import _cell


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ('=HYPERLINK("https://example.test")', '\'=HYPERLINK("https://example.test")'),
        ("  +SUM(A1:A2)", "'  +SUM(A1:A2)"),
        ("Approved product", "Approved product"),
        (None, ""),
    ],
)
def test_csv_cells_cannot_be_interpreted_as_formulas(value: object, expected: str) -> None:
    assert _cell(value) == expected


def _export_client(captured: dict[str, object]):  # type: ignore[no-untyped-def]
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import export
    from app.core.db import get_session

    def fake_search(session, request, settings):  # type: ignore[no-untyped-def]
        captured["filters"] = request.filters
        captured["query"] = request.query
        return {"results": [], "total": 0, "data_as_of": None}

    app = FastAPI()
    app.include_router(export.router)
    app.dependency_overrides[get_session] = lambda: None
    original = export.service.search
    export.service.search = fake_search  # type: ignore[assignment]
    return TestClient(app), lambda: setattr(export.service, "search", original)


def test_export_reads_repeated_list_filters_from_the_query_string() -> None:
    captured: dict[str, object] = {}
    client, restore = _export_client(captured)
    try:
        response = client.get(
            "/api/export.csv",
            params=[
                ("query", "breast"),
                ("active_ingredients", "trastuzumab"),
                ("cancer_types", "breast"),
                ("cancer_types", "gastric"),
                ("approval_year_min", "2020"),
            ],
        )
    finally:
        restore()
    assert response.status_code == 200, response.text
    filters = captured["filters"]
    assert filters.active_ingredients == ["trastuzumab"]  # type: ignore[attr-defined]
    assert filters.cancer_types == ["breast", "gastric"]  # type: ignore[attr-defined]
    assert filters.approval_year_min == 2020  # type: ignore[attr-defined]
    assert captured["query"] == "breast"


def test_export_with_no_filters_and_invalid_values() -> None:
    captured: dict[str, object] = {}
    client, restore = _export_client(captured)
    try:
        assert client.get("/api/export.csv").status_code == 200
        bad = client.get("/api/export.csv", params={"cancer_types": "space_cancer"})
    finally:
        restore()
    assert bad.status_code == 422

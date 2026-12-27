"""Streamlit prototype UI (task P2.10). Talks to the API only; it never reads the database.

Run with:
    streamlit run app/ui/streamlit_app.py
Set API_BASE_URL if the API is not on http://localhost:8000.
"""

from __future__ import annotations

import os
import re
from typing import Any

import httpx
import streamlit as st

API_BASE_URL = os.environ.get("API_BASE_URL", "http://localhost:8000").rstrip("/")
PAGE_SIZE = 20
EXAMPLES = (
    "trastuzumab biosimilar",
    "Herceptin",
    "pembrolizumab melanoma",
    "multiple myeloma",
)


def api(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    response = httpx.request(method, f"{API_BASE_URL}{path}", timeout=15, **kwargs)
    body: dict[str, Any] = response.json()
    if response.status_code >= 400:
        detail = body.get("detail", body.get("error", response.text))
        raise RuntimeError(detail if isinstance(detail, str) else _validation_message(detail))
    return body


def _validation_message(detail: list[dict[str, Any]]) -> str:
    return "; ".join(str(item.get("msg", item)) for item in detail)


@st.cache_data(ttl=300)
def load_facets() -> dict[str, Any]:
    return api("GET", "/api/facets")


def _values(facets: dict[str, Any], key: str) -> list[str]:
    return [str(item["value"]) for item in facets.get(key, [])]


def _label(value: str) -> str:
    return value.replace("_", " ").capitalize()


def sidebar(facets: dict[str, Any]) -> dict[str, Any]:
    valid = facets.get("valid_values", {})
    coverage = facets.get("coverage", {})
    st.sidebar.header("Filters")
    filters: dict[str, Any] = {
        "cancer_types": st.sidebar.multiselect(
            "Cancer type", valid.get("cancer_types", []), format_func=_label
        ),
        "product_categories": st.sidebar.multiselect(
            "Product category", valid.get("product_categories", []), format_func=_label
        ),
        "active_ingredients": st.sidebar.multiselect(
            "Active ingredient", _values(facets, "active_ingredients")
        ),
        "brand_names": [
            b.strip()
            for b in st.sidebar.text_input("Brand names (comma-separated)").split(",")
            if b.strip()
        ],
        "dosage_forms": st.sidebar.multiselect(
            "Dosage form", valid.get("dosage_forms", []), format_func=_label
        ),
        "manufacturers": st.sidebar.multiselect(
            "Manufacturer or importer", _values(facets, "manufacturers")
        ),
    }
    low, high = coverage.get("year_min"), coverage.get("year_max")
    if low and high and low < high:
        chosen = st.sidebar.slider("Approval year", low, high, (low, high))
        if chosen != (low, high):
            filters["approval_year_min"], filters["approval_year_max"] = chosen
    origin = st.sidebar.radio("Origin", ["Any", "Imported", "Domestic"], horizontal=True)
    if origin != "Any":
        filters["origin"] = origin.lower()
    filters["include_supportive"] = st.sidebar.toggle("Include supportive-care products")
    return {k: v for k, v in filters.items() if v not in ([], None)}


def result_card(index: int, result: dict[str, Any]) -> None:
    with st.container(border=True):
        title = result["product_name"]
        if result.get("brand_name"):
            title += f" ({result['brand_name']})"
        st.markdown(f"**R{index}. {title}**")
        for alert in result.get("alerts", []):
            st.warning(f"⚠️ {alert['message']} [Alert]({alert['source_url']})")
        left, right = st.columns(2)
        category = _label(result.get("category") or "not stated")
        if result.get("is_biosimilar"):
            category += " · biosimilar"
        if result.get("oncology_role") == "supportive":
            category += " · supportive care"
        left.markdown(
            f"**Active ingredient:** {result.get('active_ingredient') or 'not stated'}  \n"
            f"**Category:** {category}  \n"
            f"**Dosage form:** {_label(result.get('dosage_form') or 'not stated')}  \n"
            f"**Strength:** {result.get('strength') or 'not stated'}"
        )
        right.markdown(
            f"**Manufacturer or importer:** {result.get('manufacturer') or 'not stated'}  \n"
            f"**Origin:** {_label(result.get('origin') or 'unknown')}  \n"
            f"**Approval date:** {result.get('approval_date') or 'not stated'}  \n"
            f"**Permission number:** {result.get('permission_number') or 'not stated'}"
        )
        st.markdown(f"**Indication (as in the CDSCO record):** {result.get('indication') or '—'}")
        if result.get("cancer_types"):
            st.caption("Cancer types: " + ", ".join(_label(t) for t in result["cancer_types"]))
        source = result["source"]
        st.markdown(
            f"*Why this matches:* {result.get('match_reason') or '—'}  \n"
            f"[View source: {source.get('title') or 'CDSCO PDF'}, page {source.get('page') or '?'}]"
            f"({source['link']})"
        )


def _linked(text: str, citations: dict[str, Any], links: dict[int, str]) -> str:
    """Turn [R3] into a link to the record's source page."""

    def link(match: re.Match[str]) -> str:
        label = match.group(1)
        record = citations.get(label) or {}
        url = links.get(record.get("record_id", -1))
        return f"[[{label}]]({url})" if url else f"[{label}]"

    return re.sub(r"\[(R\d+)\]", link, text)


def answer_box(answer: dict[str, Any], results: list[dict[str, Any]]) -> None:
    links = {r["id"]: r["source"]["link"] for r in results}
    citations = answer.get("citations") or {}
    with st.container(border=True):
        if answer.get("generated_by") == "fallback":
            st.caption("Summary generated from records")
        st.markdown(_linked(answer["summary"], citations, links))
        for group in answer.get("groups") or []:
            st.markdown(f"**{group['title']}** — {_linked(group['explanation'], citations, links)}")
        shown, total = answer.get("shown"), answer.get("total_matches")
        if shown and total and shown < total:
            st.caption(f"The summary covers {shown} of {total} matching records.")


def main() -> None:
    st.set_page_config(page_title="CDSCO Oncology Approvals (prototype)", layout="wide")
    st.title("CDSCO oncology approvals")
    disclaimer = st.empty()
    disclaimer.info(
        "For information only; consult a qualified oncologist. "
        "Not a medical advisor. Not affiliated with CDSCO."
    )

    try:
        facets = load_facets()
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        st.error(f"The search service is not reachable at {API_BASE_URL}: {exc}")
        return

    filters = sidebar(facets)
    query = st.text_input(
        "Search by drug, brand, cancer or manufacturer",
        placeholder="e.g. " + "; ".join(EXAMPLES),
        max_chars=500,
    )
    page = int(st.session_state.get("page", 1))
    key = (query, repr(sorted(filters.items())))
    if st.session_state.get("last_key") != key:
        st.session_state["last_key"] = key
        st.session_state["page"] = page = 1

    try:
        body = api(
            "POST",
            "/api/search",
            json={"query": query, "filters": filters, "page": page, "page_size": PAGE_SIZE},
        )
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        st.error(str(exc))
        return

    disclaimer.info(f"{body['disclaimer']} {body.get('notice', '')}")
    for notice in body.get("notices", []):
        st.caption(f"ℹ️ {notice}")
    if body.get("answer") and not body.get("no_match"):
        answer_box(body["answer"], body["results"])
    if body.get("no_match"):
        st.warning(body["no_match"]["message"])
        for hint in body["no_match"].get("suggestions", []):
            st.caption(hint)
        return

    total = body["total"]
    first = (page - 1) * PAGE_SIZE + 1
    st.subheader(f"{total} matching record(s)")
    st.caption(f"Data as of {body.get('data_as_of') or 'unknown'}")
    for offset, result in enumerate(body["results"]):
        result_card(first + offset, result)

    pages = max(1, -(-total // PAGE_SIZE))
    if pages > 1:
        back, info, forward = st.columns([1, 2, 1])
        if back.button("◀ Previous", disabled=page <= 1):
            st.session_state["page"] = page - 1
            st.rerun()
        info.markdown(f"Page {page} of {pages}")
        if forward.button("Next ▶", disabled=page >= pages):
            st.session_state["page"] = page + 1
            st.rerun()


main()

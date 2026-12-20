"""Crawler tests (tasks P1.2 – P1.4). No network: every response comes from MockTransport."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from ingestion.crawler import (
    Crawler,
    CrawlError,
    DocumentLink,
    ListingError,
    RateLimiter,
    parse_listing,
    title_from_url,
)
from ingestion.sources import SourceConfig

HOST = "https://cdsco.example"
PDF = b"%PDF-1.4\n" + b"x" * 100 + b"\n%%EOF\n"


def source(**overrides: object) -> SourceConfig:
    base: dict[str, object] = {
        "source_id": "ct18_rdna",
        "phase": "P1",
        "enabled": True,
        "listing_url": f"{HOST}/list",
        "link_selector": "a[href$='.pdf']",
        "link_pattern": "CT-18",
    }
    base.update(overrides)
    return SourceConfig.model_validate(base)


async def no_sleep(_: float) -> None:
    return None


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def make_crawler(
    tmp_path: Path, handler: Callable[[httpx.Request], httpx.Response], **kwargs: object
) -> tuple[Crawler, httpx.AsyncClient]:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), headers={"User-Agent": "test-bot"}
    )
    crawler = Crawler(client, tmp_path, rate_limit_per_sec=1.0, sleep=no_sleep, **kwargs)  # type: ignore[arg-type]
    return crawler, client


def robots_ok(request: httpx.Request) -> httpx.Response | None:
    if request.url.path == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nAllow: /\n")
    return None


# --- listing --------------------------------------------------------------------


def test_parse_listing_filters_resolves_and_dedupes() -> None:
    html = """
      <a href="/docs/CT-18%20Approvals%20Jan%202020.pdf">CT-18 list</a>
      <a href="/docs/CT-18%20Approvals%20Jan%202020.pdf">again</a>
      <a href="/docs/other.pdf">Other</a>
      <a href="/docs/CT-18.html">Not a PDF</a>
    """
    links = parse_listing(source(), html, f"{HOST}/en/list/")
    assert [link.url for link in links] == [f"{HOST}/docs/CT-18%20Approvals%20Jan%202020.pdf"]
    assert links[0].title == "CT-18 list"


def test_title_from_url_decodes_name() -> None:
    assert title_from_url(f"{HOST}/a/CT-18%20Approvals.pdf") == "CT-18 Approvals"


def test_discover_raises_when_listing_has_no_links(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return robots_ok(request) or httpx.Response(200, text="<html>Site under maintenance</html>")

    crawler, client = make_crawler(tmp_path, handler)

    async def go() -> None:
        async with client:
            await crawler.discover(source())

    with pytest.raises(ListingError, match="No document links"):
        run(go())


def test_discover_includes_known_documents_once(tmp_path: Path) -> None:
    known = f"{HOST}/docs/CT-18%20A.pdf"

    def handler(request: httpx.Request) -> httpx.Response:
        return robots_ok(request) or httpx.Response(
            200, text='<a href="/docs/CT-18%20A.pdf">A</a><a href="/docs/CT-18%20B.pdf">B</a>'
        )

    crawler, client = make_crawler(tmp_path, handler)

    async def go() -> list[DocumentLink]:
        async with client:
            return await crawler.discover(source(known_documents=[known]))

    links = run(go())
    assert [link.url for link in links] == [known, f"{HOST}/docs/CT-18%20B.pdf"]


# --- robots.txt -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, "User-agent: *\nDisallow: /docs/\n", False),
        (200, "User-agent: *\nAllow: /\n", True),
        (404, "", True),
        (500, "", False),
    ],
)
def test_robots_rules(tmp_path: Path, status: int, body: str, expected: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=body)

    crawler, client = make_crawler(tmp_path, handler, retries=0)

    async def go() -> bool:
        async with client:
            return await crawler.allowed(f"{HOST}/docs/x.pdf")

    assert run(go()) is expected


# --- download -------------------------------------------------------------------


def test_download_saves_by_hash(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return robots_ok(request) or httpx.Response(200, content=PDF)

    crawler, client = make_crawler(tmp_path, handler)

    async def go():  # type: ignore[no-untyped-def]
        async with client:
            return await crawler.download(DocumentLink("ct18_rdna", f"{HOST}/a.pdf", "a"))

    result = run(go())
    assert result.path == tmp_path / "ct18_rdna" / f"{result.sha256}.pdf"
    assert result.path.read_bytes() == PDF
    assert result.byte_size == len(PDF)
    assert not list((tmp_path / "ct18_rdna").glob(".partial-*"))


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(200, content=b"<html>error page</html>"), "Not a PDF"),
        (httpx.Response(200, content=b"%PDF-1.4\nno end marker"), "no %%EOF"),
        (httpx.Response(200, content=b""), "Empty"),
        (httpx.Response(404), "HTTP 404"),
    ],
)
def test_download_rejects_bad_files(tmp_path: Path, response: httpx.Response, message: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return robots_ok(request) or response

    crawler, client = make_crawler(tmp_path, handler)

    async def go() -> None:
        async with client:
            await crawler.download(DocumentLink("ct18_rdna", f"{HOST}/a.pdf", "a"))

    with pytest.raises(CrawlError, match=message):
        run(go())
    assert not list((tmp_path / "ct18_rdna").glob("*"))


def test_download_rejects_oversized_file(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return robots_ok(request) or httpx.Response(200, content=PDF)

    crawler, client = make_crawler(tmp_path, handler, max_bytes=10)

    async def go() -> None:
        async with client:
            await crawler.download(DocumentLink("ct18_rdna", f"{HOST}/a.pdf", "a"))

    with pytest.raises(CrawlError, match="larger than"):
        run(go())


def test_retries_on_server_error_then_succeeds(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if (ok := robots_ok(request)) is not None:
            return ok
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] < 3 else httpx.Response(200, content=PDF)

    crawler, client = make_crawler(tmp_path, handler, retries=3)

    async def go():  # type: ignore[no-untyped-def]
        async with client:
            return await crawler.download(DocumentLink("ct18_rdna", f"{HOST}/a.pdf", "a"))

    assert run(go()).byte_size == len(PDF)
    assert calls["n"] == 3


def test_gives_up_after_retries(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return robots_ok(request) or httpx.Response(503)

    crawler, client = make_crawler(tmp_path, handler, retries=2)

    async def go() -> None:
        async with client:
            await crawler.download(DocumentLink("ct18_rdna", f"{HOST}/a.pdf", "a"))

    with pytest.raises(CrawlError, match="Giving up"):
        run(go())


# --- rate limiting ----------------------------------------------------------------


def test_rate_limiter_spaces_requests() -> None:
    now = {"t": 0.0}
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        now["t"] += seconds

    limiter = RateLimiter(0.5, clock=lambda: now["t"], sleep=fake_sleep)

    async def go() -> None:
        await limiter.wait()
        now["t"] += 0.5
        await limiter.wait()

    run(go())
    assert slept == [pytest.approx(1.5)]

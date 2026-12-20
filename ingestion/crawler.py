"""Discover and download CDSCO documents (task P1.2).

Behaviour the edge cases require:
- One request at a time, at most `rate_limit_per_sec` (≤ 1) per second, with a generic
  user agent and retries with backoff on network errors, 429 and 5xx.
- robots.txt is respected. If it cannot be fetched (other than a 404), the crawler
  assumes it may not crawl that host (EC-P1A-12).
- A listing page with no matching links is an error, never "no documents" (EC-P1A-02,
  EC-P1A-03), so a CDSCO outage or redesign can never look like every record removed.
- Downloads stream to disk (EC-P1A-14), must start with %PDF- (EC-P1A-04), must match
  Content-Length and end with %%EOF (EC-P1A-05). A bad file is deleted, never stored.
- SSL certificate checks stay on (EC-P1A-13).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
import urllib.robotparser
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from selectolax.lexbor import LexborHTMLParser

from ingestion.sources import SourceConfig

logger = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_BYTES_DEFAULT = 200 * 1024 * 1024


class CrawlError(Exception):
    """A document or listing could not be fetched or failed validation."""


class ListingError(CrawlError):
    """A listing page did not look like a listing (no links found, wrong content)."""


@dataclass(frozen=True)
class DocumentLink:
    source_id: str
    url: str
    title: str


@dataclass(frozen=True)
class DownloadedFile:
    link: DocumentLink
    path: Path
    sha256: str
    byte_size: int


class RateLimiter:
    def __init__(
        self,
        per_second: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._interval = 1.0 / per_second
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = self._clock()
            if self._last is not None:
                delay = self._interval - (now - self._last)
                if delay > 0:
                    await self._sleep(delay)
            self._last = self._clock()


def title_from_url(url: str) -> str:
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    return name.rsplit(".", 1)[0] if "." in name else name


def parse_listing(source: SourceConfig, html: str, base_url: str) -> list[DocumentLink]:
    """Document links on a listing page, in page order, without duplicates."""
    tree = LexborHTMLParser(html)
    selector = source.link_selector or "a[href]"
    pattern = re.compile(source.link_pattern, re.IGNORECASE) if source.link_pattern else None
    links: list[DocumentLink] = []
    seen: set[str] = set()
    for node in tree.css(selector):
        href = (node.attributes.get("href") or "").strip()
        if not href:
            continue
        # urljoin keeps percent-encoding exactly as published (EC-P1A-07).
        url = urljoin(base_url, href)
        if pattern and not pattern.search(unquote(url)):
            continue
        if url in seen:
            continue
        seen.add(url)
        text = " ".join(node.text(separator=" ").split())
        links.append(DocumentLink(source.source_id, url, text or title_from_url(url)))
    return links


class Crawler:
    def __init__(
        self,
        client: httpx.AsyncClient,
        storage_dir: Path,
        rate_limit_per_sec: float = 1.0,
        max_bytes: int = MAX_BYTES_DEFAULT,
        retries: int = 3,
        backoff_seconds: float = 2.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self._storage_dir = storage_dir
        self._limiter = RateLimiter(min(rate_limit_per_sec, 1.0), sleep=sleep)
        self._max_bytes = max_bytes
        self._retries = retries
        self._backoff = backoff_seconds
        self._sleep = sleep
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    # --- HTTP with rate limiting and retries -------------------------------------

    async def _send(self, url: str) -> httpx.Response:
        """GET with streaming. The caller must close the response."""
        last_error: Exception | None = None
        for attempt in range(self._retries + 1):
            if attempt:
                await self._sleep(self._backoff * 2 ** (attempt - 1))
            await self._limiter.wait()
            try:
                request = self._client.build_request("GET", url)
                response = await self._client.send(request, stream=True)
            except httpx.TransportError as exc:
                last_error = exc
                logger.warning(
                    "Fetch failed (%s), attempt %d: %s", type(exc).__name__, attempt, url
                )
                continue
            if response.status_code in RETRY_STATUS:
                await response.aclose()
                last_error = CrawlError(f"HTTP {response.status_code}")
                logger.warning("HTTP %d, attempt %d: %s", response.status_code, attempt, url)
                continue
            return response
        raise CrawlError(f"Giving up on {url}: {last_error}") from last_error

    async def _get_text(self, url: str) -> tuple[int, str]:
        response = await self._send(url)
        try:
            await response.aread()
            return response.status_code, response.text
        finally:
            await response.aclose()

    # --- robots.txt ----------------------------------------------------------------

    async def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        host = f"{parts.scheme}://{parts.netloc}"
        if host not in self._robots:
            try:
                status, body = await self._get_text(f"{host}/robots.txt")
            except CrawlError:
                status, body = -1, ""
            parser: urllib.robotparser.RobotFileParser | None = None
            if status in (200, 404):
                parser = urllib.robotparser.RobotFileParser()
                parser.parse(body.splitlines() if status == 200 else [])
                parser.modified()  # can_fetch() refuses everything until this is set
            else:
                logger.warning(
                    "robots.txt unavailable for %s (status %s): not crawling", host, status
                )
            self._robots[host] = parser
        rules = self._robots[host]
        user_agent = str(self._client.headers.get("user-agent", "*"))
        return rules is not None and rules.can_fetch(user_agent, url)

    # --- discovery -----------------------------------------------------------------

    async def discover(self, source: SourceConfig) -> list[DocumentLink]:
        links = [
            DocumentLink(source.source_id, u, title_from_url(u)) for u in source.known_documents
        ]
        if source.listing_url:
            if not await self.allowed(source.listing_url):
                raise ListingError(f"robots.txt does not allow {source.listing_url}")
            status, html = await self._get_text(source.listing_url)
            if status != 200:
                raise ListingError(f"Listing returned HTTP {status}: {source.listing_url}")
            found = parse_listing(source, html, source.listing_url)
            if not found:
                raise ListingError(
                    f"No document links found on {source.listing_url}. The page may be down "
                    "or its layout may have changed; existing data is left as it is."
                )
            links.extend(found)
        unique: dict[str, DocumentLink] = {}
        for link in links:
            unique.setdefault(link.url, link)
        return list(unique.values())

    # --- download ------------------------------------------------------------------

    async def download(self, link: DocumentLink) -> DownloadedFile:
        if not await self.allowed(link.url):
            raise CrawlError(f"robots.txt does not allow {link.url}")
        target_dir = self._storage_dir / link.source_id
        target_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = target_dir / f".partial-{hashlib.sha1(link.url.encode()).hexdigest()}"
        digest = hashlib.sha256()
        size = 0
        tail = b""
        response = await self._send(link.url)
        try:
            if response.status_code != 200:
                raise CrawlError(f"HTTP {response.status_code} for {link.url}")
            expected = response.headers.get("content-length")
            with tmp_path.open("wb") as handle:
                async for chunk in response.aiter_bytes():
                    if size == 0 and not chunk.startswith(b"%PDF-"):
                        raise CrawlError(f"Not a PDF (got {response.headers.get('content-type')})")
                    size += len(chunk)
                    if size > self._max_bytes:
                        raise CrawlError(f"File is larger than {self._max_bytes} bytes")
                    digest.update(chunk)
                    handle.write(chunk)
                    tail = (tail + chunk)[-2048:]
            if size == 0:
                raise CrawlError("Empty response")
            if expected is not None and int(expected) != size:
                raise CrawlError(f"Truncated download: {size} of {expected} bytes")
            if b"%%EOF" not in tail:
                raise CrawlError("Truncated PDF: no %%EOF marker at the end")
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        finally:
            await response.aclose()

        sha = digest.hexdigest()
        final_path = target_dir / f"{sha}.pdf"
        if final_path.exists():
            tmp_path.unlink()
        else:
            tmp_path.replace(final_path)
        return DownloadedFile(link=link, path=final_path, sha256=sha, byte_size=size)

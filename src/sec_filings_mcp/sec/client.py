"""The only door to the SEC: every request of this server goes through `SecClient`."""

import asyncio
import json
import logging
import os
import random
import re
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from urllib.parse import urlencode, urljoin, urlsplit
from weakref import WeakValueDictionary
from zipfile import is_zipfile

import httpx2

from sec_filings_mcp.config import Settings
from sec_filings_mcp.errors import NotFoundError, UpstreamError
from sec_filings_mcp.sec.cache import ResponseCache
from sec_filings_mcp.sec.limiter import RateLimiter

logger = logging.getLogger(__name__)

ALLOWED_HOSTS = frozenset({"www.sec.gov", "data.sec.gov", "efts.sec.gov"})

FOREVER = None
"""TTL of a filed document: it never changes."""
MINUTES_10 = 600.0
HOURS_6 = 21_600.0
DAYS_1 = 86_400.0
DAYS_7 = 7 * DAYS_1

_CONNECTIONS = 10
_MAX_BODY_BYTES = 80_000_000
_MAX_REDIRECTS = 3
_DOWNLOAD_ATTEMPTS = 3
_THROTTLED = re.compile(rb"Request Rate Threshold Exceeded|Undeclared Automated Tool", re.I)
_THROTTLE_PAUSE_SECONDS = 30.0
_IN_USE_SECONDS = 900.0


@dataclass(frozen=True, slots=True)
class _Patience:
    """How often to try again, and how long to wait in between."""

    attempts: int
    first_pause: float
    growth: float

    def pause(self, attempt: int) -> float:
        jitter = random.uniform(0.7, 1.3)  # noqa: S311
        return self.first_pause * self.growth ** (attempt - 1) * jitter


_USUAL = _Patience(attempts=5, first_pause=0.8, growth=2.0)
# Full-text search fails at random in about four requests of ten, and at once when it does.
_FOR_SEARCH = _Patience(attempts=12, first_pause=0.2, growth=1.25)


class SecClient:
    """Fetches from the SEC within its rules, caching what it can."""

    def __init__(
        self, settings: Settings, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self._max_bytes = settings.cache_max_bytes
        self.bulk_dir = settings.cache_dir / "bulk"
        self.cache = ResponseCache(settings.cache_dir / "cache.sqlite3", settings.cache_max_bytes)
        self._limiter = RateLimiter(
            settings.cache_dir / "limiter.sqlite3", settings.requests_per_second
        )
        self._http = httpx2.AsyncClient(
            headers={"User-Agent": settings.user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=httpx2.Timeout(30.0, read=60.0),
            limits=httpx2.Limits(max_connections=_CONNECTIONS),
            follow_redirects=False,
            transport=transport,
        )
        # Taken before a turn is: requests that waited for a connection would leave all at once.
        self._connections = asyncio.Semaphore(_CONNECTIONS)
        self._in_flight: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    async def __aenter__(self) -> Self:
        """Nothing to open: connections are made on first use."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the connections and the database files."""
        await self._http.aclose()
        self.cache.close()
        self._limiter.close()

    async def get(
        self, url: str, params: Mapping[str, str] | None = None, *, ttl: float | None
    ) -> bytes:
        """Return a body, from the cache if it is there and still fresh.

        Concurrent calls for one URL share a single request.
        """
        if params:
            url = f"{url}?{urlencode(params)}"
        async with self._only_once(url):
            if (cached := await asyncio.to_thread(self.cache.get, url)) is not None:
                return cached
            body = await self._fetch(url)
            await asyncio.to_thread(self.cache.put, url, body, ttl)
            return body

    async def get_json(
        self, url: str, params: Mapping[str, str] | None = None, *, ttl: float | None
    ) -> Any:
        """Return a parsed JSON body."""
        return await asyncio.to_thread(json.loads, await self.get(url, params, ttl=ttl))

    async def get_uncached(self, url: str, params: Mapping[str, str]) -> bytes:
        """Fetch without reading or writing the cache, for answers that need checking first."""
        return await self._fetch(f"{url}?{urlencode(params)}")

    async def download(self, url: str) -> Path:
        """Fetch a bulk file to disk once and return where it is."""
        target = self.bulk_dir / name_on_disk(url)
        async with self._only_once(url):
            try:
                os.utime(target)
            except FileNotFoundError:
                self.bulk_dir.mkdir(parents=True, exist_ok=True)
                partial = target.with_suffix(f".{random.getrandbits(48):x}.part")
                try:
                    await self._download_to(url, partial)
                    partial.replace(target)
                    await asyncio.to_thread(_make_room, self.bulk_dir, self._max_bytes)
                finally:
                    partial.unlink(missing_ok=True)
        return target

    @asynccontextmanager
    async def _only_once(self, url: str) -> AsyncIterator[None]:
        lock = self._in_flight.setdefault(url, asyncio.Lock())
        async with lock:
            yield

    async def _fetch(self, url: str) -> bytes:
        failure = ""
        patience = _FOR_SEARCH if urlsplit(url).netloc == "efts.sec.gov" else _USUAL
        for attempt in range(patience.attempts):
            if attempt:
                await asyncio.sleep(patience.pause(attempt))
            try:
                status, body, headers = await self._request(url)
            except (httpx2.TransportError, httpx2.DecodingError) as error:
                failure = type(error).__name__
                continue
            if status == httpx2.codes.OK:
                if _is_feed(url, headers):
                    url = url.removesuffix("l") if url.endswith(".html") else f"{url}l"
                    failure = "it sent a feed in place of the page"
                elif _is_whole(url, body):
                    return body
                else:
                    failure = "it sent something else in place of the data"
                continue
            if _is_throttled(status, body):
                await self._limiter.back_off(_retry_after(headers))
                logger.warning("The SEC throttled %s", urlsplit(url).path)
                failure = "throttled"
                continue
            if status in {httpx2.codes.NOT_FOUND, httpx2.codes.FORBIDDEN}:
                # Archives answer 403, not 404, for some paths that do not exist.
                raise NotFoundError(f"The SEC has nothing at {url}")
            failure = f"HTTP {status}"
            if status < httpx2.codes.INTERNAL_SERVER_ERROR:
                break
        raise UpstreamError(
            f"The SEC did not answer {urlsplit(url).netloc}{urlsplit(url).path} ({failure}). "
            "This is usually temporary: try the same call again shortly."
        )

    async def _request(self, url: str) -> tuple[int, bytes, httpx2.Headers]:
        for _ in range(_MAX_REDIRECTS):
            _require_sec_host(url)
            async with self._turn(), self._http.stream("GET", url) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers.get("location", ""))
                    continue
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > _MAX_BODY_BYTES:
                        raise UpstreamError(
                            f"{url} is over {_MAX_BODY_BYTES // 1_000_000} MB, too large to read "
                            "here. Read one of the filing's smaller documents instead."
                        )
                return response.status_code, bytes(body), response.headers
        raise UpstreamError(f"{url} redirected too many times.")

    @asynccontextmanager
    async def _turn(self) -> AsyncIterator[None]:
        async with self._connections:
            await self._limiter.acquire()
            yield

    async def _download_to(self, url: str, path: Path) -> None:
        for attempt in range(1, _DOWNLOAD_ATTEMPTS + 1):
            try:
                return await self._stream_to(url, path)
            except UpstreamError:
                if attempt == _DOWNLOAD_ATTEMPTS:
                    raise
                await asyncio.sleep(_USUAL.pause(attempt))

    async def _stream_to(self, url: str, path: Path) -> None:
        _require_sec_host(url)
        try:
            async with self._turn(), self._http.stream("GET", url) as response:
                status = response.status_code
                if status != httpx2.codes.OK:
                    if _is_throttled(status, await response.aread()):
                        await self._limiter.back_off(_retry_after(response.headers))
                    elif status in {httpx2.codes.NOT_FOUND, httpx2.codes.FORBIDDEN}:
                        raise NotFoundError(f"The SEC has nothing at {url}")
                    raise UpstreamError(f"The SEC answered HTTP {status} for {url}.")
                with path.open("wb") as file:
                    async for chunk in response.aiter_bytes(1 << 20):
                        await asyncio.to_thread(file.write, chunk)
        except (httpx2.TransportError, httpx2.DecodingError) as error:
            raise UpstreamError(f"Downloading {url} failed: {type(error).__name__}.") from error
        if url.endswith(".zip") and not await asyncio.to_thread(is_zipfile, path):
            raise UpstreamError(f"The SEC sent something else in place of {url}.")


def name_on_disk(url: str) -> str:
    """Name a bulk file by its whole address: files of two folders may share a name."""
    return urlsplit(url).path.strip("/").replace("/", "_")


def _require_sec_host(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in ALLOWED_HOSTS:
        raise UpstreamError(f"Refusing to fetch {url}: this server only reads sec.gov.")


def _is_throttled(status: int, body: bytes) -> bool:
    return status == httpx2.codes.TOO_MANY_REQUESTS or (
        status == httpx2.codes.FORBIDDEN and _THROTTLED.search(body) is not None
    )


def _is_whole(url: str, body: bytes) -> bool:
    """Notice a maintenance or error page sent as if it were the data, before it is kept."""
    path = urlsplit(url).path
    if path.endswith(".json"):
        return body.lstrip().startswith((b"{", b"["))
    if path.endswith(("-index.htm", "-index.html")):
        return b"infoHead" in body
    return bool(body)


def _is_feed(url: str, headers: httpx2.Headers) -> bool:
    """Notice when a filing's landing page comes as its Atom feed.

    Some of the SEC's cache servers hold the feed under the page's own address. The same page is
    also at `.html`, cached apart.
    """
    is_page = url.endswith(("-index.htm", "-index.html"))
    return is_page and "atom" in headers.get("content-type", "")


def _retry_after(headers: httpx2.Headers) -> float:
    try:
        return min(float(headers.get("retry-after", "")), 600.0)
    except ValueError:
        return _THROTTLE_PAUSE_SECONDS


def _make_room(folder: Path, max_bytes: int) -> None:
    """Delete the bulk files unused for longest, down to a size, sparing those in use."""
    with suppress(FileNotFoundError):  # Another server on this machine may be deleting too.
        files = sorted(((f.stat(), f) for f in folder.iterdir()), key=lambda item: item[0].st_mtime)
        total = sum(stat.st_size for stat, _ in files)
        for stat, file in files:
            if total <= max_bytes or time.time() - stat.st_mtime < _IN_USE_SECONDS:
                return
            with suppress(PermissionError):  # Windows does not delete a file that is open.
                file.unlink()
                total -= stat.st_size

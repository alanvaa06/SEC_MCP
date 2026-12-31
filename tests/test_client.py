"""The SEC client: retries, limits, caching and the hosts it may talk to."""

import asyncio
import io
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import httpx2
import pytest
import time_machine

from sec_filings_mcp.config import Settings
from sec_filings_mcp.errors import NotFoundError, UpstreamError
from sec_filings_mcp.sec.cache import ResponseCache
from sec_filings_mcp.sec.client import FOREVER, SecClient
from sec_filings_mcp.sec.limiter import RateLimiter

PAGE = "https://www.sec.gov/Archives/edgar/data/1/a.htm"
SEARCH = "https://efts.sec.gov/LATEST/search-index"
Answer = httpx2.Response | Exception


class Script(httpx2.AsyncBaseTransport):
    """Gives the answers it was told to, one per request, repeating the last."""

    def __init__(self, *answers: Answer) -> None:
        self.answers = list(answers)
        self.requests: list[httpx2.Request] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        await asyncio.sleep(0)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return httpx2.Response(answer.status_code, headers=answer.headers, content=answer.content)


@pytest.fixture
def pauses(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """Record the waits instead of waiting."""
    waited: list[float] = []
    really_sleep = asyncio.sleep

    async def sleep(seconds: float, *_: Any) -> None:
        if seconds:
            waited.append(seconds)
        await really_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    with time_machine.travel("2026-01-05", tick=False):
        yield waited


@pytest.fixture
def make(settings: Settings) -> Callable[..., SecClient]:
    """Build a client over scripted answers."""
    return lambda *answers: SecClient(settings, transport=Script(*answers))


def script(client: SecClient) -> Script:
    transport = client._http._transport
    assert isinstance(transport, Script)
    return transport


Make = Callable[..., SecClient]


async def test_every_request_declares_who_is_asking(make: Make) -> None:
    async with make(httpx2.Response(200, content=b"x")) as client:
        await client.get(PAGE, ttl=FOREVER)
        assert script(client).requests[0].headers["user-agent"] == "Test Suite test@example.com"


async def test_a_filed_document_is_fetched_once(make: Make, pauses: list[float]) -> None:
    async with make(httpx2.Response(200, content=b"first"), httpx2.Response(500)) as client:
        assert await client.get(PAGE, ttl=FOREVER) == b"first"
        assert await client.get(PAGE, ttl=FOREVER) == b"first"
        assert len(script(client).requests) == 1


async def test_what_changes_expires(make: Make) -> None:
    answers = (httpx2.Response(200, content=b"old"), httpx2.Response(200, content=b"new"))
    with time_machine.travel("2026-01-05 10:00", tick=False) as clock:
        async with make(*answers) as client:
            assert await client.get(PAGE, ttl=60) == b"old"
            clock.shift(59)
            assert await client.get(PAGE, ttl=60) == b"old"
            clock.shift(2)
            assert await client.get(PAGE, ttl=60) == b"new"


async def test_simultaneous_calls_share_a_request(make: Make) -> None:
    async with make(httpx2.Response(200, content=b"x")) as client:
        bodies = await asyncio.gather(*(client.get(PAGE, ttl=FOREVER) for _ in range(5)))
        assert bodies == [b"x"] * 5
        assert len(script(client).requests) == 1


async def test_retries_what_is_temporary(make: Make, pauses: list[float]) -> None:
    answers = (httpx2.Response(503), httpx2.ConnectError("no"), httpx2.Response(200, content=b"x"))
    async with make(*answers) as client:
        assert await client.get(PAGE, ttl=FOREVER) == b"x"
        assert len(script(client).requests) == 3
        assert sum(pauses) > 1


@pytest.mark.parametrize(
    ("url", "right"),
    [
        ("https://data.sec.gov/submissions/CIK0000000001.json", b'{"name": "x"}'),
        ("https://www.sec.gov/Archives/edgar/data/1/1/1-index.htm", b"<div class=infoHead>"),
    ],
)
async def test_an_error_page_is_not_kept_as_data(
    make: Make, pauses: list[float], url: str, right: bytes
) -> None:
    answers = (httpx2.Response(200, content=b"<h1>We are down</h1>"),) * 2
    async with make(*answers, httpx2.Response(200, content=right)) as client:
        assert await client.get(url, ttl=FOREVER) == right


async def test_a_damaged_answer_is_asked_for_again(make: Make, pauses: list[float]) -> None:
    broken = httpx2.DecodingError("bad gzip")
    async with make(broken, httpx2.Response(200, content=b"x")) as client:
        assert await client.get(PAGE, ttl=FOREVER) == b"x"


async def test_turns_are_taken_with_a_connection_in_hand(settings: Settings) -> None:
    """Requests that waited for a connection must not leave all at once."""
    left: list[float] = []

    class Slow(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            left.append(time.monotonic())
            await asyncio.sleep(0.4)
            return httpx2.Response(200, content=b"x")

    fast = Settings(settings.user_agent, settings.cache_dir, 50)
    async with SecClient(fast, transport=Slow()) as client:
        await asyncio.gather(*(client.get(f"{PAGE}{n}", ttl=FOREVER) for n in range(25)))
    in_a_moment = max(sum(start <= t < start + 0.1 for t in left) for start in left)
    assert in_a_moment <= 7


async def test_search_gets_more_attempts(make: Make, pauses: list[float]) -> None:
    """Full-text search fails at random in four requests of ten."""
    answers = [httpx2.Response(500)] * 9 + [httpx2.Response(200, content=b"{}")]
    async with make(*answers) as client:
        assert await client.get_uncached(SEARCH, {"q": "x"}) == b"{}"


async def test_gives_up_with_advice(make: Make, pauses: list[float]) -> None:
    async with make(httpx2.Response(500)) as client:
        with pytest.raises(UpstreamError, match="try the same call again"):
            await client.get(PAGE, ttl=FOREVER)
        assert len(script(client).requests) == 5


@pytest.mark.parametrize(
    "throttled",
    [
        httpx2.Response(429, headers={"retry-after": "7"}),
        httpx2.Response(
            403,
            headers={"retry-after": "7"},
            content=b"<h1>Request Rate Threshold Exceeded</h1>",
        ),
    ],
)
async def test_throttling_holds_back_every_request(
    make: Make, pauses: list[float], throttled: httpx2.Response
) -> None:
    async with make(throttled, httpx2.Response(200, content=b"x")) as client:
        assert await client.get(PAGE, ttl=FOREVER) == b"x"
        await client.get(f"{PAGE}l", ttl=FOREVER)
        # The clock is stopped, so both the retry and the next request see the whole wait.
        assert [pause for pause in pauses if pause >= 7] != []
        assert max(pauses) >= 7


@pytest.mark.parametrize("status", [403, 404])
async def test_a_missing_page_is_not_retried(make: Make, status: int) -> None:
    """Archives answer 403 for some paths that do not exist."""
    async with make(httpx2.Response(status, content=b"AccessDenied")) as client:
        with pytest.raises(NotFoundError):
            await client.get(PAGE, ttl=FOREVER)
        assert len(script(client).requests) == 1


async def test_reads_the_twin_when_a_page_comes_as_a_feed(make: Make, pauses: list[float]) -> None:
    index = "https://www.sec.gov/Archives/edgar/data/1/1/0000000001-26-000001-index.htm"
    feed = httpx2.Response(200, headers={"content-type": "application/atom+xml"}, content=b"<feed>")
    page = httpx2.Response(
        200, headers={"content-type": "text/html"}, content=b"<div class=infoHead>"
    )
    async with make(feed, page) as client:
        assert await client.get(index, ttl=FOREVER) == b"<div class=infoHead>"
        assert str(script(client).requests[1].url) == f"{index}l"


@pytest.mark.parametrize(
    "url",
    ["https://example.com/x", "http://www.sec.gov/x", "https://www.sec.gov.example.com/x"],
)
async def test_only_reads_the_sec(make: Make, url: str) -> None:
    async with make(httpx2.Response(200)) as client:
        with pytest.raises(UpstreamError, match=r"only reads sec\.gov"):
            await client.get(url, ttl=FOREVER)
        assert script(client).requests == []


async def test_does_not_follow_a_redirect_elsewhere(make: Make) -> None:
    away = httpx2.Response(302, headers={"location": "https://example.com/"})
    async with make(away) as client:
        with pytest.raises(UpstreamError, match=r"only reads sec\.gov"):
            await client.get(PAGE, ttl=FOREVER)


async def test_downloads_are_kept_and_the_oldest_deleted(settings: Settings) -> None:
    small = Settings(settings.user_agent, settings.cache_dir, 100_000, cache_max_bytes=250)
    archive = io.BytesIO()
    with ZipFile(archive, "w") as file:
        file.writestr("x", "")
    answer = httpx2.Response(200, content=archive.getvalue())
    async with SecClient(small, transport=Script(answer)) as client:
        first, second = [
            await client.download(f"https://www.sec.gov/files/{name}/same.zip") for name in "ab"
        ]
        assert await client.download("https://www.sec.gov/files/a/same.zip") == first
        assert len(script(client).requests) == 2
        an_hour_ago = time.time() - 3600
        os.utime(first, (an_hour_ago, an_hour_ago))
        third = await client.download("https://www.sec.gov/files/c.zip")
        assert (first.exists(), second.exists(), third.exists()) == (False, True, True)


async def test_a_page_in_place_of_an_archive_is_refused(make: Make, pauses: list[float]) -> None:
    async with make(httpx2.Response(200, content=b"<h1>We are down</h1>")) as client:
        with pytest.raises(UpstreamError, match="something else"):
            await client.download("https://www.sec.gov/files/a.zip")
        assert list(client.bulk_dir.iterdir()) == []


async def test_a_missing_archive_holds_nothing_back(make: Make, pauses: list[float]) -> None:
    """The SEC answers 403 for files it has not published yet."""
    answers = (httpx2.Response(403, content=b"AccessDenied"), httpx2.Response(200, content=b"x"))
    async with make(*answers) as client:
        with pytest.raises(NotFoundError):
            await client.download("https://www.sec.gov/files/a.zip")
        assert await client.get(PAGE, ttl=FOREVER) == b"x"
        assert sum(pauses) < 1


async def test_a_failed_download_leaves_nothing_behind(make: Make, pauses: list[float]) -> None:
    async with make(httpx2.Response(500)) as client:
        with pytest.raises(UpstreamError):
            await client.download("https://www.sec.gov/files/a.zip")
        assert list(client.bulk_dir.iterdir()) == []


async def test_processes_share_one_limit(tmp_path: Path, pauses: list[float]) -> None:
    """Each window of a desktop client starts a server of its own."""
    limiters = [RateLimiter(tmp_path / "slots", 10) for _ in range(2)]
    for _ in range(3):
        for limiter in limiters:
            await limiter.acquire()
    assert pauses == pytest.approx([0.1, 0.2, 0.3, 0.4, 0.5], abs=1e-3)


async def test_a_long_wait_is_refused_instead_of_held(tmp_path: Path, pauses: list[float]) -> None:
    limiter = RateLimiter(tmp_path / "slots", 10)
    await limiter.back_off(300)
    with pytest.raises(UpstreamError, match="Try again in 300 seconds"):
        await limiter.acquire()


async def test_the_limit_survives_a_clock_set_back(tmp_path: Path, pauses: list[float]) -> None:
    with time_machine.travel("2026-01-05 10:00", tick=False) as clock:
        limiter = RateLimiter(tmp_path / "slots", 10)
        await limiter.acquire()
        clock.shift(-300)
        await limiter.acquire()
    assert pauses == []


def test_a_full_cache_forgets_what_was_used_least(tmp_path: Path) -> None:
    """Room for a little under four answers: the expired one goes first, then the unused one."""
    cache = ResponseCache(tmp_path / "cache.sqlite3", 12_000)
    with time_machine.travel("2026-01-05", tick=False) as clock:
        for name, ttl in (("expired", 1), ("used", FOREVER), ("unused", FOREVER)):
            cache.put(name, os.urandom(3_000), ttl)
            clock.shift(10)
        assert cache.get("used")
        for name in ("third", "fourth"):
            clock.shift(10)
            cache.put(name, os.urandom(3_000), FOREVER)
        names = ("expired", "used", "unused", "third", "fourth")
        kept = [name for name in names if cache.get(name)]
    cache.close()
    assert kept == ["used", "third", "fourth"]


def test_a_damaged_cache_is_replaced(tmp_path: Path) -> None:
    file = tmp_path / "cache.sqlite3"
    file.write_bytes(b"not a database, " * 100)
    cache = ResponseCache(file, 1_000_000)
    cache.put(PAGE, b"x", None)
    assert cache.get(PAGE) == b"x"


def test_a_cache_that_fails_is_a_cache_that_misses(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path / "cache.sqlite3", 1_000_000)
    cache.close()
    cache.put(PAGE, b"x", None)
    assert cache.get(PAGE) is None
    assert cache.filer_of("0000000001-26-000001") is None

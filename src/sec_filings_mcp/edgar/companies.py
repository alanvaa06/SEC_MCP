"""Who files with the SEC: finding filers and reading their filing history."""

import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sec_filings_mcp.errors import InvalidInputError, NotFoundError
from sec_filings_mcp.parse.identifiers import normalize_cik
from sec_filings_mcp.parse.submissions import (
    FilerHistory,
    Filing,
    OlderPage,
    parse_history,
    parse_page,
)
from sec_filings_mcp.sec.client import DAYS_1, MINUTES_10, SecClient
from sec_filings_mcp.sec.search import suggest_entities

_LISTINGS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
_FUNDS_URL = "https://www.sec.gov/files/company_tickers_mf.json"
_SUBMISSIONS = "https://data.sec.gov/submissions"

_CIK = re.compile(r"(?:CIK\s*)?(\d{1,10})", re.I)
_NOT_ALPHANUMERIC = re.compile(r"[^A-Z0-9]+")
_LEGAL_FORM = re.compile(
    r"(?:\s(?:INC|CORP|CORPORATION|CO|COMPANY|LTD|LIMITED|PLC|LLC|LP|L P|SA|S A|NV|N V|AG|SE|"
    r"THE|DE|NEW|TRUST|GROUP|HOLDINGS|HOLDING))+$"
)
_TICKER_NOTE = re.compile(r"\s*\((?P<tickers>[A-Z0-9][A-Z0-9., -]*)\)$")

_NEW_REGISTRANT = timedelta(days=550)


@dataclass(frozen=True, slots=True)
class Company:
    """A filer: usually a company, but also a fund, an investment manager or a person."""

    cik: str
    name: str
    tickers: tuple[str, ...] = ()
    exchange: str | None = None


@dataclass(frozen=True, slots=True)
class FundShareClass:
    """A mutual fund or ETF share class."""

    cik: str
    series_id: str
    class_id: str
    symbol: str


@dataclass(frozen=True, slots=True)
class _Listings:
    by_ticker: dict[str, Company]
    by_name: dict[str, list[Company]]
    by_cik: dict[str, Company]


class Companies:
    """Looks filers up by ticker, CIK or name."""

    def __init__(self, client: SecClient) -> None:
        self._client = client
        self._listings: tuple[float, _Listings] | None = None

    async def resolve(self, query: str) -> Company:
        """Return the one filer a ticker, CIK or full name stands for, or say who it might be."""
        query = query.strip()
        if not query:
            raise InvalidInputError("Give a ticker, a CIK or a company name.")
        listings = await self._load_listings()
        if match := _CIK.fullmatch(query):
            cik = normalize_cik(match.group(1))
            if cik in listings.by_cik:
                return listings.by_cik[cik]
            return Company(cik, str((await self.history(cik)).profile["name"]))
        listed = listings.by_ticker.get(_ticker(query))
        named = listings.by_name.get(_plain_name(query), [])
        if listed and (query.isupper() or not _other_starts_with(listings, query, listed)):
            return listed
        if len(named) == 1 and listed is None:
            return named[0]
        if listed is None and (fund := await self.fund_share_class(query)):
            return Company(fund.cik, str((await self.history(fund.cik)).profile["name"]))
        candidates = await self.find(query, limit=6)
        exact = [c for c in candidates if _plain_name(c.name) == _plain_name(query)]
        if len(exact) == 1 and listed is None:
            return exact[0]
        raise NotFoundError(_ambiguous(query, candidates))

    async def find(self, query: str, limit: int) -> list[Company]:
        """Return filers whose ticker or name looks like the query, best first."""
        listings = await self._load_listings()
        found: dict[str, Company] = {}
        if listed := listings.by_ticker.get(_ticker(query)):
            found[listed.cik] = listed
        suggested = await suggest_entities(self._client, query)
        if not suggested and (plain := _plain_name(query)) != query.upper():
            suggested = await suggest_entities(self._client, plain)
        for cik, label in suggested:
            name = _TICKER_NOTE.sub("", label)
            found.setdefault(cik, listings.by_cik.get(cik) or Company(cik, name))
        if not found:
            words = set(_plain_name(query).split())
            for name, companies in listings.by_name.items():
                if words <= set(name.split()):
                    found |= {company.cik: company for company in companies}
        return list(found.values())[:limit]

    async def history(self, cik: str) -> FilerHistory:
        """Return a filer's profile and its most recent filings, about 1,000 of them."""
        try:
            data = await self._client.get_json(f"{_SUBMISSIONS}/CIK{cik}.json", ttl=MINUTES_10)
        except NotFoundError as error:
            raise NotFoundError(
                f"No filer has CIK {int(cik)}. Look it up by name with find_company."
            ) from error
        history = parse_history(data)
        self._remember(cik, history.filings)
        return history

    async def matching(
        self,
        cik: str,
        wanted: Callable[[Filing], bool],
        *,
        enough: int,
        since: date | None = None,
    ) -> tuple[list[Filing], bool]:
        """Return the newest filings that match, and whether that is all of them.

        Large filers have dozens of older pages: this stops once it has more than `enough`.
        """
        history = await self.history(cik)
        found = _newest_first(filing for filing in history.filings if wanted(filing))
        for page in sorted(history.older_pages, key=lambda page: page.last, reverse=True):
            if since and page.last < since:
                break
            if len(found) > enough:
                return found, False
            older = await self._older(cik, page)
            found += _newest_first(filing for filing in older if wanted(filing))
        return found, True

    async def _older(self, cik: str, page: OlderPage) -> list[Filing]:
        columns = await self._client.get_json(f"{_SUBMISSIONS}/{page.name}", ttl=DAYS_1)
        filings = list(parse_page(columns))
        self._remember(cik, filings)
        return filings

    async def succession(self, cik: str) -> Filing | None:
        """Return the 8-K12B that made this filer the successor of another, if there is one.

        After a holding-company reorganization a ticker moves to a new CIK, and the filings
        from before it stay under the old one.
        """
        history = await self.history(cik)
        first = min(
            [filing.filed for filing in history.filings]
            + [page.first for page in history.older_pages],
            default=date.max,
        )
        filings = list(history.filings)
        for page in history.older_pages:
            if page.first - first < _NEW_REGISTRANT:
                filings += await self._older(cik, page)
        notices = [
            filing
            for filing in filings
            if filing.form.startswith("8-K12") and filing.filed - first < _NEW_REGISTRANT
        ]
        return min(notices, key=lambda filing: filing.filed, default=None)

    async def succession_note(self, cik: str) -> str:
        """Say where a successor's older filings are, or nothing if it is not one."""
        notice = await self.succession(cik)
        if notice is None:
            return ""
        return (
            f"This filer replaced an earlier registrant on {notice.filed}. Filings from before are "
            f"under that company's own CIK: {notice.form} {notice.accession} names it, and "
            "find_company finds it."
        )

    async def listed(self, ticker: str) -> Company | None:
        """Return the company a ticker stands for, without trying anything else."""
        return (await self._load_listings()).by_ticker.get(_ticker(ticker))

    async def listed_ciks(self) -> Mapping[str, Company]:
        """Return every listed company by CIK."""
        return (await self._load_listings()).by_cik

    async def fund_share_class(self, symbol: str) -> FundShareClass | None:
        """Return the fund share class a symbol stands for."""
        data = await self._client.get_json(_FUNDS_URL, ttl=DAYS_1)
        wanted = _ticker(symbol)
        for cik, series_id, class_id, ticker in data["data"]:
            if ticker == wanted:
                return FundShareClass(normalize_cik(cik), series_id, class_id, ticker)
        return None

    def _remember(self, cik: str, filings: Iterable[Filing]) -> None:
        self._client.cache.remember_filers({filing.accession: cik for filing in filings})

    async def _load_listings(self) -> _Listings:
        now = time.monotonic()
        if self._listings is None or now - self._listings[0] > DAYS_1:
            data = await self._client.get_json(_LISTINGS_URL, ttl=DAYS_1)
            self._listings = (now, _index(data["data"]))
        return self._listings[1]


def _index(rows: Iterable[list[Any]]) -> _Listings:
    by_cik: dict[str, Company] = {}
    for number, name, ticker, exchange in rows:
        cik = normalize_cik(number)
        known = by_cik.get(cik)
        tickers = (*known.tickers, ticker) if known else (ticker,)
        by_cik[cik] = Company(cik, name, tickers, known.exchange if known else exchange)
    by_name: dict[str, list[Company]] = {}
    for company in by_cik.values():
        by_name.setdefault(_plain_name(company.name), []).append(company)
    by_ticker = {ticker: company for company in by_cik.values() for ticker in company.tickers}
    return _Listings(by_ticker, by_name, by_cik)


def _newest_first(filings: Iterable[Filing]) -> list[Filing]:
    return sorted(filings, key=lambda filing: (filing.filed, filing.accepted), reverse=True)


def _ticker(value: str) -> str:
    """EDGAR writes share classes with a dash: BRK.B and BRK/B are BRK-B."""
    return re.sub(r"[./ ]", "-", value.strip().upper())


def _plain_name(value: str) -> str:
    name = _NOT_ALPHANUMERIC.sub(" ", value.upper().replace("'", "")).strip()
    return _LEGAL_FORM.sub("", name) or name


def _other_starts_with(listings: _Listings, query: str, listed: Company) -> bool:
    """Tell `Ford`, meant as a name, from the ticker FORD of another company."""
    word = _plain_name(query)
    if _plain_name(listed.name).split()[0] == word:
        return False
    return any(name.split()[:1] == [word] for name in listings.by_name)


def _ambiguous(query: str, candidates: list[Company]) -> str:
    if not candidates:
        return (
            f"No filer matches {query!r}. Try find_company with fewer words, a former name, or "
            "search_filings if it may only be mentioned in filings."
        )
    options = "; ".join(
        f"{company.name} ({', '.join([*company.tickers[:2], f'CIK {int(company.cik)}'])})"
        for company in candidates
    )
    return f"{query!r} does not identify one filer. Pass a ticker or CIK. Close matches: {options}."

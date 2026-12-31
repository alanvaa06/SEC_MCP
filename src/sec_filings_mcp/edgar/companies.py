"""Who files with the SEC: finding filers and reading their filing history."""

import asyncio
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from difflib import get_close_matches
from typing import Any

from sec_filings_mcp.edgar.accounts import filers_with_same_assets
from sec_filings_mcp.edgar.old_tickers import former_holder
from sec_filings_mcp.errors import InvalidInputError, NotFoundError
from sec_filings_mcp.parse.identifiers import normalize_cik
from sec_filings_mcp.parse.names import (
    filers_named_like,
    filers_of,
    is_named_like,
    plain_name,
)
from sec_filings_mcp.parse.submissions import (
    FilerHistory,
    Filing,
    OlderPage,
    parse_history,
    parse_page,
)
from sec_filings_mcp.sec.client import DAYS_1, DAYS_7, MINUTES_10, SecClient
from sec_filings_mcp.sec.search import suggest_entities

_LISTINGS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
_FUNDS_URL = "https://www.sec.gov/files/company_tickers_mf.json"
_NAMES_URL = "https://www.sec.gov/Archives/edgar/cik-lookup-data.txt"
_FORM_INDEXES = "https://www.sec.gov/Archives/edgar/full-index"
_SUBMISSIONS = "https://data.sec.gov/submissions"

_CIK = re.compile(r"(?:CIK\s*)?(\d{1,10})", re.I)
_TICKER = re.compile(r"[A-Z]{1,5}(?:[./-][A-Z]{1,2})?")
_TICKER_NOTE = re.compile(r"\s*\((?P<tickers>[A-Z0-9][A-Z0-9., -]*)\)$")

_VEHICLE = re.compile(r"\b(?:DEPOSITOR|ABS|SERIES|CERTIFICATES?|STRATS|SATURNS)\b")
"""Merrill Lynch Depositor Inc Indexplus Trust Series 2003-1 is listed, Merrill Lynch is not."""
_NOT_WORDS = re.compile(r"[^A-Z0-9]+")
_UNLISTED = "{} is not a ticker of a company listed today"
_REPORTS = frozenset({"10-K", "10-K405", "10-KSB", "10-Q", "20-F", "40-F"})
_MOST_NAMESAKES = 8
_NEW_REGISTRANT = timedelta(days=550)
_LAST_REPORT = timedelta(days=500)
_TAGGED_SINCE = date(2009, 1, 1)
"""Few reports from before have XBRL, and none has total assets to compare."""


@dataclass(frozen=True, slots=True)
class Company:
    """A filer: usually a company, but also a fund, an investment manager or a person."""

    cik: str
    name: str
    tickers: tuple[str, ...] = ()
    exchange: str | None = None


@dataclass(frozen=True, slots=True)
class Predecessor:
    """The filer that another took over from, as when a holding company is put on top."""

    company: Company
    until: date
    """The day the change was reported: what was filed before is the predecessor's."""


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


@dataclass(frozen=True, slots=True)
class _Namesakes:
    """Filers that go by a name, or once did."""

    listed: list[Company] = field(default_factory=list)
    """Listed companies whose name starts with the words asked for."""
    once: list[Company] = field(default_factory=list)
    """Listed companies that have, or had, exactly this name."""
    unlisted: list[Company] = field(default_factory=list)
    """Other filers that have, or had, exactly this name."""
    related: list[Company] = field(default_factory=list)
    """Listed companies with a present or former name that starts in a similar way."""


class ReplacedError(NotFoundError):
    """A name is that of a company that another has replaced."""

    def __init__(self, message: str, company: Company) -> None:
        super().__init__(message)
        self.company = company


class Companies:
    """Looks filers up by ticker, CIK or name."""

    def __init__(self, client: SecClient) -> None:
        self._client = client
        self._listings: tuple[float, _Listings] | None = None

    async def resolve(self, query: str) -> Company:
        """Return the one filer a ticker, CIK or name stands for, or say who it might be."""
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
        if listed and (query.isupper() or not _other_starts_with(listings, query, listed)):
            return listed
        if listed is None:
            if len(named := listings.by_name.get(plain_name(query), [])) == 1:
                return named[0]
            if fund := await self.fund_share_class(query):
                return Company(fund.cik, str((await self.history(fund.cik)).profile["name"]))
        namesakes = await self._namesakes(query)
        # A listed company wins over an obscure filer with the exact name: Costco is not
        # Costco Co Inc. What looks like a ticker is one, so WBD is not WBD Holdings LLC.
        fitting = {company.cik: company for company in [*namesakes.listed, *namesakes.once]}
        if not (namesakes.listed or namesakes.related or is_like_a_ticker(query)):
            fitting |= {company.cik: company for company in namesakes.unlisted}
        if len(fitting) != 1 and not is_like_a_ticker(query):
            fitting = {
                company.cik: company
                for company in namesakes.unlisted
                if _words(company.name) == _words(query)
            } or fitting
        if listed is None and len(fitting) > 1 and not (namesakes.listed or namesakes.once):
            fitting = await self._with_reports(fitting)
        if listed is None and len(fitting) == 1:
            (company,) = fitting.values()
            # CIT was CIT Group, not CI&T; VAR was Varian, not Var Energi.
            if holder := await self.former_holder(query):
                raise NotFoundError(
                    f"{holder[1]} Pass that CIK, or {int(company.cik)} for {company.name}."
                )
            return await self._unless_replaced(company)
        raise NotFoundError(await self._ambiguous(query))

    async def _unless_replaced(self, company: Company) -> Company:
        """Tell who asks for Google Inc. that Alphabet sent in its last reports, years ago."""
        if company.tickers:
            return company
        filings = (await self.history(company.cik)).filings
        reports = (filing for filing in filings if filing.form in _REPORTS)
        last = max(reports, key=lambda filing: filing.filed, default=None)
        sender = (await self.listed_ciks()).get(last.accession[:10]) if last else None
        if last and sender and date.today() - last.filed > _LAST_REPORT:
            raise ReplacedError(
                f"{company.name} last reported on {last.filed}, in a {last.form} sent by "
                f"{sender.name} ({sender.tickers[0]}), which seems to have replaced it. Pass "
                f"{sender.tickers[0]}, or {int(company.cik)} for the earlier company.",
                company,
            )
        return company

    async def find(self, query: str, limit: int) -> list[Company]:
        """Return filers whose ticker or name looks like the query, best first."""
        listings = await self._load_listings()
        namesakes, suggested = await asyncio.gather(
            self._namesakes(query), suggest_entities(self._client, query)
        )
        by_ticker = listings.by_ticker.get(_ticker(query))
        words = plain_name(query).split()
        ranked = [
            *([by_ticker] if by_ticker else []),
            *namesakes.listed,
            *namesakes.once,
            *namesakes.unlisted,
            *namesakes.related,
            *(company for word in words for company in listings.by_name.get(word, [])),
            *(
                listings.by_cik.get(cik) or Company(cik, _TICKER_NOTE.sub("", label))
                for cik, label in suggested
            ),
        ]
        found: dict[str, Company] = {}
        for company in ranked:
            found.setdefault(company.cik, company)
        if not found:
            close = await asyncio.to_thread(get_close_matches, " ".join(words), listings.by_name)
            found = {company.cik: company for name in close for company in listings.by_name[name]}
        return list(found.values())[:limit]

    async def former_holder(self, query: str) -> tuple[Company, str] | None:
        """Return the company that had a ticker nobody has today, and a sentence about it."""
        symbol = query.strip()
        if not is_like_a_ticker(symbol) or await self.listed(symbol):
            return None
        holder = await former_holder(self._client, _ticker(symbol))
        if holder is None:
            return None
        company = (await self.listed_ciks()).get(holder.cik)
        now = f", now {company.name} ({company.tickers[0]})" if company else ""
        if company and company.name == holder.name:
            now = f" (now {company.tickers[0]})"
        role = "was the ticker" if holder.is_certain else "seems to have been the ticker"
        if symbol in plain_name(holder.name).split():
            role = "is in the name"  # KODAK is no ticker, but it is clear who is meant.
        note = (
            f"{_UNLISTED.format(symbol)}. It {role} of {holder.name}{now}, CIK {int(holder.cik)}."
        )
        if holder.before:
            before = holder.before
            note += f" Earlier it seems to have been that of {before.name}, CIK {int(before.cik)}."
        return company or Company(holder.cik, holder.name), note

    async def _with_reports(self, companies: Mapping[str, Company]) -> dict[str, Company]:
        """Leave the filers that report as companies do, out of several with the same name."""
        ciks = list(companies)[:_MOST_NAMESAKES]
        histories = await asyncio.gather(*(self.history(cik) for cik in ciks))
        return {
            cik: companies[cik]
            for cik, history in zip(ciks, histories, strict=True)
            if any(filing.form in _REPORTS for filing in history.filings)
        }

    async def _namesakes(self, query: str) -> _Namesakes:
        """Find who goes by a name, or went by it once."""
        listings, lookup = await asyncio.gather(
            self._load_listings(), self._client.get(_NAMES_URL, ttl=DAYS_7)
        )
        plain = plain_name(query)
        found = _Namesakes()
        for name, companies in listings.by_name.items():
            if is_named_like(name, plain) and not _VEHICLE.search(name):
                found.listed.extend(companies)
            elif _letters(name).startswith(_letters(plain)):
                found.related.extend(companies)
        for cik, name in await asyncio.to_thread(filers_named_like, lookup, plain):
            is_exact = _letters(plain_name(name)) == _letters(plain)
            if company := listings.by_cik.get(cik):
                (found.once if is_exact else found.related).append(company)
            elif is_exact:
                found.unlisted.append(Company(cik, name))
        return found

    async def institutions(self) -> dict[str, str]:
        """Return the CIK and name of every manager with a Form 13F in the latest round."""
        # Filings are due 45 days after a quarter ends, so this quarter's may not be in yet.
        day = date.today() - timedelta(days=45)
        url = f"{_FORM_INDEXES}/{day.year}/QTR{(day.month + 2) // 3}/form.gz"
        index = await self._client.get(url, ttl=DAYS_1)
        return await asyncio.to_thread(filers_of, index, "13F-HR")

    async def _ambiguous(self, query: str) -> str:
        if holder := await self.former_holder(query):
            return f"{holder[1]} Pass that CIK if it is the one you mean."
        candidates = await self.find(query, limit=8)
        if is_like_a_ticker(query):
            start = no_such_ticker(query)
        elif candidates:
            start = f"{query!r} does not identify one filer."
        else:
            start = (
                f"No filer matches {query!r}. Try find_company with fewer words, or "
                "search_filings if it may only be mentioned in filings."
            )
        if not candidates:
            return start
        last = await self.last_filed(candidates)
        options = "; ".join(
            f"{company.name} ("
            + ", ".join(
                [
                    *company.tickers[:2],
                    f"CIK {int(company.cik)}",
                    *([f"last filed {last[company.cik]}"] if company.cik in last else []),
                ]
            )
            + ")"
            for company in candidates
        )
        return f"{start} Pass a ticker or CIK. Close matches: {options}."

    async def last_filed(self, companies: Iterable[Company]) -> dict[str, date]:
        """Return when each company without a ticker last filed, which tells namesakes apart."""

        async def newest(company: Company) -> tuple[str, date] | None:
            try:
                filings = (await self.history(company.cik)).filings
            except NotFoundError:
                return None
            return (company.cik, filings[0].filed) if filings else None

        answers = await asyncio.gather(*(newest(c) for c in companies if not c.tickers))
        return dict(answer for answer in answers if answer)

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
        first = _first_filed(history)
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

    async def succession_note(self, cik: str, since: date | None = None) -> str:
        """Say where a successor's older filings are, or nothing if it is not one.

        Nor if it was one already on the first day that one asks about.
        """
        notice = await self.succession(cik)
        if notice is None or (since and since >= notice.filed):
            return ""
        note = (
            f"This filer replaced an earlier registrant on {notice.filed}. Filings from before "
            "are under that company's own CIK"
        )
        if earlier := await self.predecessor(cik):
            return f"{note}: {int(earlier.company.cik)} ({earlier.company.name})."
        return f"{note}: {notice.form} {notice.accession} names it, and find_company finds it."

    async def predecessor(self, cik: str) -> Predecessor | None:
        """Return the filer that this one replaced, whose filings are the older ones.

        One of a like name, or else the one whose accounts it carries on.
        """
        notice = await self.succession(cik)
        if notice is None:
            return None
        profile = (await self.history(cik)).profile
        for company in await self.find(str(profile["name"]), limit=6):
            if company.cik == cik:
                continue
            if (await self.history(company.cik)).profile.get("sic") != profile.get("sic"):
                continue  # Alphabet Holding Company sold vitamins.
            if await self._reported_until(company.cik, notice.filed):
                return Predecessor(company, notice.filed)
        return await self.continued(cik)

    async def continued(self, cik: str) -> Predecessor | None:
        """Return the filer whose tagged accounts this one carries on.

        In a merger that is the acquirer in accounting terms, whatever the new company is called.
        """
        if _first_filed(await self.history(cik)) < _TAGGED_SINCE - _NEW_REGISTRANT:
            return None
        notice = await self.succession(cik)
        if notice is None:
            return None
        for other in await filers_with_same_assets(self._client, cik, notice.filed):
            if await self._reported_until(other, notice.filed):
                return Predecessor(await self.resolve(other), notice.filed)
        return None

    async def _reported_until(self, cik: str, day: date) -> bool:
        reported, _ = await self.matching(
            cik, lambda filing: filing.form in _REPORTS and filing.filed < day, enough=0
        )
        return bool(reported) and day - reported[0].filed < _LAST_REPORT

    async def listed(self, ticker: str) -> Company | None:
        """Return the company a ticker stands for, without trying anything else."""
        return (await self._load_listings()).by_ticker.get(_ticker(ticker))

    async def listed_as(self, name: str) -> Company | None:
        """Return the listed company with this name, unless several have it."""
        found = (await self._load_listings()).by_name.get(plain_name(name), [])
        return found[0] if len(found) == 1 else None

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


def is_like_a_ticker(query: str) -> bool:
    """Tell whether a query is written as a ticker is: in capitals, five letters at most."""
    return _TICKER.fullmatch(query.strip()) is not None


def no_such_ticker(symbol: str) -> str:
    """Say what to do about a ticker that nobody has, nor is known to have had."""
    return (
        f"{_UNLISTED.format(symbol)}; one that was acquired, delisted or renamed is found by its "
        "name. A few banks report to their regulator, not to the SEC."
    )


def _index(rows: Iterable[list[Any]]) -> _Listings:
    by_cik: dict[str, Company] = {}
    for number, name, ticker, exchange in rows:
        cik = normalize_cik(number)
        known = by_cik.get(cik)
        tickers = (*known.tickers, ticker) if known else (ticker,)
        by_cik[cik] = Company(cik, name, tickers, known.exchange if known else exchange)
    by_name: dict[str, list[Company]] = {}
    for company in by_cik.values():
        by_name.setdefault(plain_name(company.name), []).append(company)
    by_ticker = {ticker: company for company in by_cik.values() for ticker in company.tickers}
    return _Listings(by_ticker, by_name, by_cik)


def _first_filed(history: FilerHistory) -> date:
    days = [filing.filed for filing in history.filings]
    return min(days + [page.first for page in history.older_pages], default=date.max)


def _newest_first(filings: Iterable[Filing]) -> list[Filing]:
    return sorted(filings, key=lambda filing: (filing.filed, filing.accepted), reverse=True)


def _ticker(value: str) -> str:
    """EDGAR writes share classes with a dash: BRK.B and BRK/B are BRK-B."""
    return re.sub(r"[./ ]", "-", value.strip().upper())


def _other_starts_with(listings: _Listings, query: str, listed: Company) -> bool:
    """Tell `Ford`, meant as a name, from the ticker FORD of another company."""
    word = plain_name(query)
    if plain_name(listed.name).split()[0] == word:
        return False
    return any(name.split()[:1] == [word] for name in listings.by_name)


def _words(name: str) -> str:
    return _NOT_WORDS.sub(" ", name.upper()).strip()


def _letters(plain: str) -> str:
    """EXXON MOBIL and EXXONMOBIL are one name."""
    return plain.replace(" ", "")

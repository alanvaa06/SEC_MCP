"""EDGAR full-text search, with its answers checked.

The service caches results under a key that leaves out the 8-K item and SIC filters, so it can
answer one query with another query's results, and nothing in the hits gives that away. Two
defences: a location type that carries those filters into the key, and a comparison of the query
the service says it ran with the one we sent.
"""

import asyncio
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from sec_filings_mcp.errors import InvalidInputError, UpstreamError
from sec_filings_mcp.sec.client import MINUTES_10, SecClient

SEARCH_URL = "https://efts.sec.gov/LATEST/search-index"
EARLIEST = date(2001, 1, 1)
PAGE_SIZE = 100
MAX_RESULTS = 10_000
_ATTEMPTS = 6
_WORDS = re.compile(r"\w+")
_TERMS = re.compile(r'-?"[^"]*"|\S+')
_PLAIN_QUOTES = str.maketrans("\u201c\u201d\u2018\u2019", "\"\"''")


@dataclass(frozen=True, slots=True)
class SearchQuery:
    """What to look for. Every field narrows the results."""

    text: str = ""
    forms: tuple[str, ...] = ()
    ciks: tuple[str, ...] = ()
    filed_from: date = EARLIEST
    filed_to: date = date.max
    items: tuple[str, ...] = ()
    sics: tuple[str, ...] = ()
    order: Literal["relevance", "newest", "oldest"] = "relevance"
    page: int = 0


@dataclass(frozen=True, slots=True)
class SearchHit:
    """One matching document."""

    accession: str
    document: str
    document_type: str
    form: str
    filed: date
    period: str | None
    ciks: tuple[str, ...]
    names: tuple[str, ...]
    items: tuple[str, ...]
    sics: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SearchPage:
    """One page of hits and how many there are in all."""

    total: int
    total_is_exact: bool
    hits: list[SearchHit]
    filers: dict[str, int] = field(default_factory=dict)
    """How many of the matches each of the main filers has, as `NAME  (TICKERS)  (CIK n)`."""


async def search(client: SecClient, query: SearchQuery) -> SearchPage:
    """Run a full-text search and return only an answer to that same search."""
    params = _params(query)
    cache_key = f"{SEARCH_URL}?verified&{json.dumps(params, sort_keys=True)}"
    if (cached := await asyncio.to_thread(client.cache.get, cache_key)) is not None:
        return _parse(json.loads(cached))
    for _ in range(_ATTEMPTS):
        body = await client.get_uncached(SEARCH_URL, params)
        answer = json.loads(body)
        if "query" not in answer:
            raise InvalidInputError(
                'EDGAR rejected the search. Simplify the text: words, "exact phrases", OR, '
                "-exclusions and a trailing * are supported."
            )
        if _is_answer_to(answer["query"], params):
            await asyncio.to_thread(client.cache.put, cache_key, body, MINUTES_10)
            return _parse(answer)
    raise UpstreamError(
        "EDGAR full-text search kept answering a different query, so its results were discarded. "
        "Try again shortly, or use list_filings for a single company."
    )


async def find_filer(client: SecClient, accession: str) -> str | None:
    """Return the CIK of whoever an accession number belongs to (filings since 2001)."""
    answer = json.loads(await client.get_uncached(SEARCH_URL, {"q": accession}))
    for hit in answer.get("hits", {}).get("hits", []):
        if hit["_source"].get("adsh") == accession:
            return str(hit["_source"]["ciks"][0])
    return None


async def suggest_entities(client: SecClient, typed: str) -> list[tuple[str, str]]:
    """Return (CIK, name) pairs for names that start like what was typed."""
    answer = await client.get_json(SEARCH_URL, {"keysTyped": typed}, ttl=MINUTES_10)
    return [
        (str(hit["_id"]).zfill(10), hit["_source"]["entity"])
        for hit in answer.get("hits", {}).get("hits", [])
    ]


def _text(query: str) -> str:
    """Write a query the way the service reads it.

    It looks for a literal "AND", though words are already combined that way, and it takes a
    straight and a curly apostrophe for different characters while filings use both.
    """
    terms = [term for term in _TERMS.findall(query.translate(_PLAIN_QUOTES)) if term != "AND"]
    possessive = [term for term in terms if "'" in term and not term.startswith("-")]
    if len(possessive) == 1 and not {"OR", "NOT"} & set(terms):
        position = terms.index(possessive[0])
        terms[position : position + 1] = [
            possessive[0],
            "OR",
            possessive[0].replace("'", "\u2019"),
        ]
    return " ".join(terms)


def _forms(forms: tuple[str, ...]) -> tuple[str, ...]:
    """Drop the amendments of a form that is asked for too: a form brings its amendments."""
    needed = tuple(f for f in forms if f.removesuffix("/A") == f or f[:-2] not in forms)
    if len({form.endswith("/A") for form in needed}) > 1:
        raise InvalidInputError(
            "EDGAR cannot search for the amendments (/A) of one form and all filings of another at "
            "once. Make two searches."
        )
    return needed


def _params(query: SearchQuery) -> dict[str, str]:
    params = {
        "dateRange": "custom",
        "startdt": max(query.filed_from, EARLIEST).isoformat(),
        "enddt": min(query.filed_to, date.today()).isoformat(),
    }
    if text := _text(query.text):
        params["q"] = text
    for name, values in (
        ("forms", _forms(query.forms)),
        ("ciks", query.ciks),
        ("items", query.items),
        ("sics", query.sics),
    ):
        if values:
            params[name] = ",".join(values)
    # Without a location this selects nothing, but it is part of the service's cache key.
    params["locationType"] = "-".join(["any", *query.items, *query.sics])
    if query.page:
        params["page"] = str(query.page + 1)
        params["from"] = str(query.page * PAGE_SIZE)
    if query.order != "relevance":
        params["sort"] = "desc" if query.order == "newest" else "asc"
    return params


def _is_answer_to(echo: Mapping[str, Any], params: Mapping[str, str]) -> bool:
    """Compare the query the service reports having run with the one we sent."""
    clauses = echo["query"]["bool"]
    applied: dict[str, Any] = {}
    for clause in clauses["filter"]:
        for condition in clause.values():
            applied |= condition
    applied.pop("sequence", None)
    dates = applied.pop("file_date", {})
    expected = {
        field: set(params[name].split(","))
        for field, name in (
            ("ciks", "ciks"),
            ("items", "items"),
            ("sics", "sics"),
        )
        if name in params
    }
    if forms := params.get("forms"):
        expected["form" if forms.endswith("/A") else "root_forms"] = set(forms.split(","))
    said = [clauses["must"], clauses["should"], clauses["must_not"]]
    text = json.dumps(said, ensure_ascii=False).lower()
    words = _WORDS.findall(params.get("q", "").lower())
    return (
        {field: set(values) for field, values in applied.items()} == expected
        and dates == {"gte": params["startdt"], "lte": params["enddt"]}
        and echo["from"] == int(params.get("from", 0))
        and all(word in text for word in words if word not in {"or", "not"})
        and bool(words) == ("doc_text" in text)
    )


def _parse(answer: Mapping[str, Any]) -> SearchPage:
    hits = answer["hits"]
    return SearchPage(
        total=hits["total"]["value"],
        total_is_exact=hits["total"]["relation"] == "eq",
        hits=[_hit(hit) for hit in hits["hits"]],
        filers={
            bucket["key"]: bucket["doc_count"]
            for bucket in answer.get("aggregations", {}).get("entity_filter", {}).get("buckets", [])
        },
    )


def _hit(hit: Mapping[str, Any]) -> SearchHit:
    source = hit["_source"]
    return SearchHit(
        accession=source["adsh"],
        document=hit["_id"].partition(":")[2],
        document_type=source.get("file_type") or "",
        form=source["form"],
        filed=date.fromisoformat(source["file_date"]),
        period=source.get("period_ending"),
        ciks=tuple(source["ciks"]),
        names=tuple(name.partition("  (")[0] for name in source["display_names"]),
        items=tuple(source.get("items") or ()),
        sics=tuple(source.get("sics") or ()),
    )

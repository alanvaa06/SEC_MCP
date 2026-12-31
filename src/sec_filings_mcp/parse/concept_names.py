"""Finds XBRL concepts by the words people use for them.

Taxonomies have their own words, and US and international ones differ: capital expenditures are
PaymentsToAcquirePropertyPlantAndEquipment in one and
PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities in the other. For the common
figures, the metrics already list the concepts that companies use.
"""

import re
from collections.abc import Iterable
from functools import cache

from sec_filings_mcp.parse.metrics import BY_NAME

_IN_A_NAME = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z]+|[a-z]+|\d+")
_IN_A_TEXT = re.compile(r"[a-z]+(?:&[a-z]+)*|\d+")
_FILLERS = frozenset(
    ["a", "and", "as", "at", "by", "for", "from", "in", "of", "on", "or", "per", "s", "the", "to"]
)
_SAME_WORD = {
    "stockholder": "shareholder",
    "stock": "share",
    "amortisation": "amortization",
    "recognised": "recognized",
    "unrecognised": "unrecognized",
}
_WHOLE_WORD = 3
"""Letters up to which a word is not taken for the start of a longer one."""
_ENDINGS = (("sses", "ss"), ("ies", "y"), ("ss", "ss"), ("s", ""))
_ALSO_CALLED = {
    "revenue": "sales, net sales, turnover, net revenue, total revenue",
    "cost_of_revenue": "cost of sales, cost of goods sold, cogs",
    "gross_profit": "gross margin",
    "research_and_development": "r&d",
    "selling_general_admin": "sg&a, g&a, selling general and administrative",
    "operating_income": "operating profit, operating earnings, operating margin, ebit",
    "pretax_income": "income before taxes, profit before tax, pretax profit",
    "income_tax": "income taxes, income tax expense, tax expense, taxes",
    "net_income": "net earnings, net profit, net loss, profit, earnings",
    "eps_basic": "basic eps, basic earnings per share",
    "eps_diluted": "eps, diluted eps, earnings per share, diluted earnings per share",
    "shares_diluted": "diluted share count",
    "dividends_per_share": "dps",
    "cash": "cash and cash equivalents",
    "receivables": "accounts receivable, trade receivables",
    "property_plant_equipment": "pp&e, ppe, fixed assets",
    "intangible_assets": "intangibles",
    "accounts_payable": "trade payables, payables",
    "current_debt": "short-term debt, short-term borrowings",
    "long_term_debt": "debt, total debt, long-term borrowings",
    "retained_earnings": "accumulated deficit",
    "shareholders_equity": "equity, total equity, book value",
    "operating_cash_flow": "cash from operations, cash flow from operations, cfo",
    "depreciation_amortization": "d&a, depreciation, amortization",
    "stock_compensation": "stock-based compensation, sbc",
    "capital_expenditure": "capex, capital spending",
    "free_cash_flow": "fcf",
    "investing_cash_flow": "cash from investing",
    "financing_cash_flow": "cash from financing",
    "share_buybacks": "buybacks, share repurchases, repurchases of common stock",
    "dividends_paid": "dividends",
    "credit_loss_provision": "provision for credit losses, loan loss provision, "
    "provision for loan losses",
    "ContractWithCustomerLiability": "deferred revenue, unearned revenue, contract liabilities",
    "RevenueRemainingPerformanceObligation": "backlog, rpo, remaining performance obligations",
    "EffectiveIncomeTaxRateContinuingOperations": "effective tax rate, tax rate",
    "OperatingLeaseRightOfUseAsset": "right of use assets",
    "OperatingLeaseLiability": "lease liabilities, lease obligations",
}
"""Other names of the metrics, and of concepts that are no metric."""


def words_of(text: str) -> list[str]:
    """Split a phrase or label into words that compare, leaving out those that say nothing."""
    return _comparable(_IN_A_TEXT.findall(text.lower()))


def words_of_name(concept: str) -> list[str]:
    """Split the name of a concept: `InventoryNet` into inventory and net."""
    return _comparable(word.lower() for word in _IN_A_NAME.findall(concept))


def count_matches(wanted: list[str], words: set[str]) -> int:
    """Count the words wanted that are among these, or that one of these begins with."""
    return sum(
        word in words
        or (len(word) > _WHOLE_WORD and any(other.startswith(word) for other in words))
        for word in wanted
    )


def called(phrase: str) -> tuple[str, ...]:
    """Return the concepts that a common name stands for, those to be trusted most first."""
    return _by_common_name().get(frozenset(words_of(phrase)), ())


@cache
def _by_common_name() -> dict[frozenset[str], tuple[str, ...]]:
    names = {name: [name.replace("_", " ")] for name in BY_NAME}
    for name, others in _ALSO_CALLED.items():
        names.setdefault(name, []).extend(others.split(","))
    return {
        frozenset(words_of(text)): tuple(dict.fromkeys(_concepts_of(name)))
        for name, texts in names.items()
        for text in texts
    }


def _concepts_of(name: str) -> list[str]:
    metric = BY_NAME.get(name)
    if metric is None:
        return [name]
    parts = metric.concepts or metric.mentions
    return [concept for part in parts for concept in _concepts_of(part)]


def _comparable(words: Iterable[str]) -> list[str]:
    found = (_singular(word) for word in words if word not in _FILLERS)
    return [_SAME_WORD.get(word, word) for word in found]


def _singular(word: str) -> str:
    for ending, instead in _ENDINGS:
        if len(word) > _WHOLE_WORD and word.endswith(ending):
            return word[: -len(ending)] + instead
    return word

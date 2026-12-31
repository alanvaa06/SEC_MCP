"""Finds metrics and XBRL concepts by the words people use for them.

Taxonomies have their own words, and US and international ones differ: capital expenditures are
PaymentsToAcquirePropertyPlantAndEquipment in one and
PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities in the other. For the common
figures, the metrics already list the concepts that companies use.
"""

import re
from collections.abc import Iterable
from functools import cache

from sec_filings_mcp.parse.metrics import BY_NAME, RATIOS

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
    "revenue": "sales, net sales, total net sales, turnover, net revenue, total revenue, "
    "total net revenue",
    "cost_of_revenue": "cost of sales, cost of goods sold, cogs",
    "research_and_development": "r&d, rnd",
    "selling_general_admin": "sg&a, sga, g&a, selling general and administrative",
    "operating_expenses": "opex",
    "operating_income": "operating profit, operating earnings, ebit",
    "interest_expense": "interest",
    "pretax_income": "income before taxes, profit before tax, pretax profit",
    "income_tax": "income taxes, income tax expense, tax expense, taxes, tax",
    "net_income": "net earnings, net profit, net loss, profit, earnings",
    "eps_basic": "basic earnings per share",
    "eps_diluted": "diluted earnings per share",
    "eps_diluted eps_basic": "eps, earnings per share",
    "shares_diluted": "diluted shares outstanding, diluted share count",
    "shares_basic": "basic shares outstanding",
    "shares_diluted shares_outstanding": "shares, share count, number of shares",
    "dividends_per_share": "dps",
    "cash": "cash and cash equivalents",
    "receivables": "accounts receivable, trade receivables",
    "property_plant_equipment": "pp&e, ppe, fixed assets",
    "intangible_assets": "intangibles",
    "total_assets": "assets",
    "total_liabilities": "liabilities",
    "current_assets current_liabilities": "working capital",
    "accounts_payable": "trade payables, payables",
    "current_debt": "short-term debt, short-term borrowings",
    "long_term_debt": "long-term borrowings, long-term debt excluding current portion, "
    "long-term debt less current portion, long-term debt net of current portion",
    "long_term_debt current_debt": "debt, total debt, borrowings",
    "long_term_debt current_debt cash": "net debt",
    "operating_income depreciation_amortization": "ebitda",
    "retained_earnings": "accumulated deficit",
    "shareholders_equity": "equity, total equity, total shareholders equity, book value",
    "operating_cash_flow": "cash from operations, cash flow from operations, cfo, ocf",
    "depreciation_amortization": "d&a, depreciation, amortization",
    "stock_compensation": "stock-based compensation, stock comp, sbc",
    "capital_expenditure": "capex, capital spending",
    "free_cash_flow": "fcf",
    "return_on_equity": "roe",
    "return_on_assets": "roa",
    "gross_margin operating_margin net_margin": "margins, profitability",
    "gross_margin": "gross profit margin, gross margin percentage",
    "operating_margin": "op margin, operating profit margin, ebit margin",
    "net_margin": "profit margin, net profit margin",
    "debt_to_equity": "leverage, debt equity ratio",
    "investing_cash_flow": "cash from investing",
    "financing_cash_flow": "cash from financing",
    "share_buybacks": "buybacks, repurchases, share repurchases, repurchases of common stock",
    "dividends_paid": "dividends",
    "net_interest_income": "nii",
    "premiums_earned": "premiums, net premiums earned",
    "claims_incurred": "claims, losses incurred, losses and loss adjustment expenses",
    "credit_loss_provision": "provision, provisions, provision for credit losses, "
    "loan loss provision, provision for loan losses",
    "ContractWithCustomerLiability": "deferred revenue, unearned revenue, contract liabilities",
    "RevenueRemainingPerformanceObligation": "backlog, rpo, remaining performance obligations",
    "EffectiveIncomeTaxRateContinuingOperations": "effective tax rate, tax rate",
    "OperatingLeaseRightOfUseAsset": "right of use assets",
    "OperatingLeaseLiability": "lease liabilities, lease obligations",
}
"""What people call each metric or ratio, the parts of one there is not, or other concepts."""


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


def metrics_called(name: str) -> tuple[str, ...]:
    """Return the metric or ratio of this name, or those that together are what it says."""
    plain = name.strip().lower().replace(" ", "_")
    if plain in BY_NAME or plain in RATIOS:
        return (plain,)
    return tuple(one for one in _called(name) if one in BY_NAME or one in RATIOS)


def concepts_called(name: str) -> tuple[str, ...]:
    """Return the concepts that a common name stands for, those to be trusted most first."""
    return tuple(dict.fromkeys(concept for one in _called(name) for concept in _concepts_of(one)))


def _called(name: str) -> tuple[str, ...]:
    return _by_common_name().get(frozenset(words_of(name)), ())


@cache
def _by_common_name() -> dict[frozenset[str], tuple[str, ...]]:
    names: dict[frozenset[str], tuple[str, ...]] = {
        frozenset(words_of(name)): (name,) for name in (*BY_NAME, *RATIOS)
    }
    for meant, others in _ALSO_CALLED.items():
        for other in others.split(", "):
            names.setdefault(frozenset(words_of(other)), tuple(meant.split()))
    return names


def _concepts_of(name: str) -> list[str]:
    if name in RATIOS:
        parts = [word for word in re.findall(r"\w+", RATIOS[name][0]) if word in BY_NAME]
    elif metric := BY_NAME.get(name):
        parts = list(metric.concepts or metric.mentions)
    else:
        return [name]
    return [concept for part in parts for concept in _concepts_of(part)]


def _comparable(words: Iterable[str]) -> list[str]:
    found = (_singular(word) for word in words if word not in _FILLERS)
    return [_SAME_WORD.get(word, word) for word in found]


def _singular(word: str) -> str:
    for ending, instead in _ENDINGS:
        if len(word) > _WHOLE_WORD and word.endswith(ending):
            return word[: -len(ending)] + instead
    return word

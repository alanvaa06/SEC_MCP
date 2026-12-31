"""How a metric is found among the concepts a company reported."""

import re
from dataclasses import dataclass

import pytest

from sec_filings_mcp.parse.metrics import (
    BY_NAME,
    METRICS,
    RATIOS,
    Metric,
    Source,
    UnknownAmountError,
    add_up,
    costs_left_out,
    describe,
)

RENT = "DirectCostsOfLeasedAndRentedPropertyOrEquipment"
CONTRACTS = "RevenueFromContractWithCustomerExcludingAssessedTax"
ALL_CASH = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
WITH_OTHERS = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"


@dataclass(frozen=True)
class Reported:
    """An amount under the name of its concept."""

    name: str
    value: float


def _find(metric: Metric, **amounts: float | None) -> tuple[float, str] | None:
    def amount(name: str) -> Reported | None:
        if name in BY_NAME:
            terms = BY_NAME[name].find(amount)
            return Reported(name, add_up(terms)) if terms else None
        if name not in amounts:
            return None
        value = amounts[name]
        if value is None:
            raise UnknownAmountError("restated")
        return Reported(name, value)

    terms = metric.find(amount)
    return (add_up(terms), describe((s, a.name) for s, a in terms)) if terms else None


def _metric(*lines: str) -> Metric:
    return Metric("test", ("income",), tuple(map(Source.parse, lines)))


@pytest.mark.parametrize(
    ("lines", "amounts", "expected"),
    [
        (["A", "B"], {"B": 2}, (2, "B")),
        (["A B"], {"A": 1}, None),
        (["A -B?"], {"A": 5, "B": 2}, (3, "A - B")),
        (["A -B?"], {"A": 5}, (5, "A")),
        (["A|B C"], {"B": 2, "C": 3}, (5, "B + C")),
        (["A,B"], {"A": 2, "B": 3}, (3, "B")),
        # A total that is smaller than one of its parts is the total of something else.
        (["A >B", "B"], {"A": 1, "B": 10}, (10, "B")),
        (["A >B", "B"], {"A": 9.9, "B": 10}, (9.9, "A")),
        (["A >B/5", "B"], {"A": 3, "B": 10}, (3, "A")),
        (["A >B/5", "B"], {"A": 1, "B": 10}, (10, "B")),
        # An equity that is tagged with the amount of one of its parts.
        (["A~B", "C"], {"A": -2, "B": -2, "C": 50}, (50, "C")),
        (["A~B", "C"], {"A": 40, "B": -2, "C": 50}, (40, "A")),
        (["A !B", "C"], {"A": 1, "B": 1, "C": 3}, (3, "C")),
        (["A !B"], {"A": 1, "B": 0}, (1, "A")),
        # The same amount under two concepts is one amount.
        (["A B?"], {"A": 7, "B": 7}, (7, "A")),
        # A sum is only cited as such if no concept reports it.
        (["A B", "C"], {"A": 1, "B": 2, "C": 3}, (3, "C")),
        (["=A B", "C", "D"], {"A": 1, "B": 2, "C": 9, "D": 3}, (3, "D")),
        (["=A B", "C", "D"], {"A": 1, "B": 2, "C": 9}, (9, "C")),
        # What cannot be told does not count against a figure that can.
        (["A !B >B"], {"A": 1, "B": None}, (1, "A")),
        (["=A B", "C"], {"A": 1, "B": None, "C": 9}, (9, "C")),
    ],
)
def test_sources_are_tried_in_order(
    lines: list[str], amounts: dict[str, float | None], expected: tuple[float, str] | None
) -> None:
    assert _find(_metric(*lines), **amounts) == expected


def test_interest_expense_with_its_sign_changed_is_not_net_interest() -> None:
    amounts = {"InterestIncomeExpenseNet": -764, "InterestExpense": 764}
    assert _find(BY_NAME["net_interest_income"], **amounts) is None
    assert _find(BY_NAME["long_term_debt"], NotesPayable=10_811, SecuredDebt=360) is None


def test_an_amount_that_cannot_be_told_is_not_replaced_by_another() -> None:
    with pytest.raises(UnknownAmountError):
        _find(_metric("A", "B"), A=None, B=1)


@pytest.mark.parametrize(
    ("name", "amounts", "expected"),
    [
        # A bank: its fees are contracts with customers, its interest is not.
        (
            "revenue",
            {CONTRACTS: 1_562, "InterestIncomeExpenseNet": 5_000, "NoninterestIncome": 2_100},
            (7_100, "InterestIncomeExpenseNet + NoninterestIncome"),
        ),
        # A utility that tags only a region's sales as revenue.
        ("revenue", {"Revenues": 11, CONTRACTS: 18}, (18, CONTRACTS)),
        # Two totals on the same statement: costs and profit tell which one is meant.
        (
            "revenue",
            {"Revenues": 90, CONTRACTS: 120, "CostsAndExpenses": 70, "OperatingIncomeLoss": 20},
            (90, "Revenues"),
        ),
        # The same with rebates, which only the first of the two takes off.
        (
            "revenue",
            {"Revenues": 90, CONTRACTS: 120, "OperatingExpenses": 70, "OperatingIncomeLoss": 20},
            (90, "Revenues"),
        ),
        # A maker of goods that calls its royalties revenue.
        ("revenue", {"Revenues": 2, "SalesRevenueGoodsNet": 80}, (80, "SalesRevenueGoodsNet")),
        ("revenue", {"GrossProfit": 30, "CostOfRevenue": 60}, (90, "GrossProfit + CostOfRevenue")),
        # Crown Castle: the cost of its towers is not in that of its services. At Camden it is.
        (
            "cost_of_revenue",
            {"CostOfGoodsAndServicesSold": 113, RENT: 992},
            (1_105, f"CostOfGoodsAndServicesSold + {RENT}"),
        ),
        (
            "cost_of_revenue",
            {"CostOfGoodsAndServicesSold": 567, RENT: 370},
            (567, "CostOfGoodsAndServicesSold"),
        ),
        # The cost of products and that of services, with no total.
        (
            "cost_of_revenue",
            {"CostOfGoodsSold": 40, "CostOfServices": 25},
            (65, "CostOfGoodsSold + CostOfServices"),
        ),
        # A large bank: what is due from banks is the first line of its cash.
        (
            "cash",
            {"CashAndDueFromBanks": 22, ALL_CASH: 343},
            (343, ALL_CASH),
        ),
        ("cash", {"CashAndDueFromBanks": 22}, (22, "CashAndDueFromBanks")),
        # An oil company that tags its offices apart from its wells.
        (
            "capital_expenditure",
            {
                "PaymentsToAcquirePropertyPlantAndEquipment": 31,
                "PaymentsToAcquireProductiveAssets": 1_910,
            },
            (1_910, "PaymentsToAcquireProductiveAssets"),
        ),
        (
            "long_term_debt",
            {"LongTermDebtNoncurrent": 460, "LongTermDebtAndCapitalLeaseObligations": 74_700},
            (74_700, "LongTermDebtAndCapitalLeaseObligations"),
        ),
        # Tagged with the other comprehensive income that is one of its columns.
        (
            "shareholders_equity",
            {
                "StockholdersEquity": -258,
                "AccumulatedOtherComprehensiveIncomeLossNetOfTax": -258,
                WITH_OTHERS: 20_572,
            },
            (20_572, WITH_OTHERS),
        ),
        (
            "total_liabilities",
            {
                "LiabilitiesAndStockholdersEquity": 100,
                WITH_OTHERS: 40,
                "RedeemableNoncontrollingInterestEquityCarryingAmount": 5,
            },
            (
                55,
                f"LiabilitiesAndStockholdersEquity - {WITH_OTHERS} - "
                "RedeemableNoncontrollingInterestEquityCarryingAmount",
            ),
        ),
        (
            "long_term_debt",
            {"LongTermDebt": 50, "LongTermDebtCurrent": 8},
            (42, "LongTermDebt - LongTermDebtCurrent"),
        ),
        # Shares paid in preferred dividends come off before what is left for the parent.
        (
            "net_income",
            {"ProfitLoss": 10, "NetIncomeLossAvailableToCommonStockholdersBasic": 8},
            (8, "NetIncomeLossAvailableToCommonStockholdersBasic"),
        ),
        (
            "free_cash_flow",
            {
                "NetCashProvidedByUsedInOperatingActivities": 9,
                "PaymentsToAcquirePropertyPlantAndEquipment": 4,
            },
            (5, "operating_cash_flow - capital_expenditure"),
        ),
        # J&J tags the research in its software apart, next to the total.
        (
            "research_and_development",
            {
                "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost": 14_665,
                "ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost": 109,
            },
            (14_665, "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost"),
        ),
        # The property of a utility that is not used for its service is the smaller one.
        (
            "property_plant_equipment",
            {
                "PropertyPlantAndEquipmentNet": 736,
                "PublicUtilitiesPropertyPlantAndEquipmentNet": 91_638,
            },
            (91_638, "PublicUtilitiesPropertyPlantAndEquipmentNet"),
        ),
        (
            "capital_expenditure",
            {
                "PaymentsToAcquireProductiveAssets": 3_453,
                "PaymentsForConstructionInProcess": 8_453,
            },
            (8_453, "PaymentsForConstructionInProcess"),
        ),
        # Notes are all of the debt only where there is no other kind of it.
        ("long_term_debt", {"NotesPayable": 6_054}, (6_054, "NotesPayable")),
        (
            "net_interest_income",
            {"InterestIncomeExpenseNonoperatingNet": -3_774},
            (-3_774, "InterestIncomeExpenseNonoperatingNet"),
        ),
    ],
)
def test_metrics(name: str, amounts: dict[str, float], expected: tuple[float, str]) -> None:
    assert _find(BY_NAME[name], **amounts) == expected


def test_a_chain_of_restaurants_has_no_gross_profit() -> None:
    """Its cost of revenue is the food: staff and rent are on lines of their own."""
    values = {"revenue": 100, "operating_income": 2, "selling_general_admin": 6}
    assert costs_left_out(70, values.get) == pytest.approx(0.62)
    assert costs_left_out(30, values.get) is None
    assert costs_left_out(70, {"revenue": 100}.get) is None


def test_every_name_in_a_definition_is_a_concept_or_a_metric() -> None:
    for metric in METRICS:
        for name in metric.mentions:
            assert name in BY_NAME or name.removeprefix("ifrs-full:")[0].isupper(), name
    for formula, compute in RATIOS.values():
        words = set(re.split(r"\W+", formula))
        compute(dict.fromkeys(words & set(BY_NAME), 1.0))

"""Financial metrics that compare across companies, each traced to the concepts behind it.

Companies tag the same line of a statement with different concepts, and change them over the
years. Each metric lists the concepts that carry it, most specific first; every period uses the
first one the company reported, and the result says which.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import StrEnum
from functools import cached_property
from typing import Literal

from sec_filings_mcp.parse.facts import (
    CompanyFacts,
    Concept,
    Fact,
    FiscalLabel,
    Period,
    Source,
    Span,
)

Group = Literal["income", "balance", "cash_flow", "industry"]
Unit = Literal["currency", "currency/shares", "shares"]


class Kind(StrEnum):
    """Whether a metric can be added up over time."""

    FLOW = "flow"
    STOCK = "stock"
    AVERAGE = "average"


@dataclass(frozen=True, slots=True)
class Metric:
    """A line of the financial statements and the concepts that report it."""

    name: str
    group: Group
    concepts: tuple[str, ...]
    kind: Kind = Kind.FLOW
    unit: Unit = "currency"
    formulas: tuple[tuple[str, ...], ...] = ()
    """Ways to compute it when it is not reported: signed names of metrics or concepts."""
    key: bool = False
    rivals: int = 0
    """How many of the first concepts may hold only part of the total: the largest one counts."""


def _metric(
    name: str, group: Group, concepts: str, kind: Kind = Kind.FLOW, unit: Unit = "currency",
    formulas: tuple[str, ...] = (), *, key: bool = False, rivals: int = 0,
) -> Metric:  # fmt: skip
    return Metric(
        name, group, tuple(concepts.split()), kind, unit,
        tuple(tuple(formula.split()) for formula in formulas), key, rivals,
    )  # fmt: skip


_STOCK, _AVERAGE = Kind.STOCK, Kind.AVERAGE

METRICS: tuple[Metric, ...] = (
    _metric(
        "revenue",
        "income",
        "Revenues RevenueFromContractWithCustomerExcludingAssessedTax SalesRevenueNet "
        "RegulatedAndUnregulatedOperatingRevenue ElectricUtilityRevenue RealEstateRevenueNet "
        "HealthCareOrganizationRevenue OilAndGasRevenue SalesRevenueGoodsNet "
        "SalesRevenueServicesNet ifrs-full:Revenue ifrs-full:RevenueFromContractsWithCustomers "
        "RevenueFromContractWithCustomerIncludingAssessedTax RevenuesNetOfInterestExpense "
        "GrossInvestmentIncomeOperating",
        formulas=("InterestIncomeExpenseNet NoninterestIncome",),
        key=True,
        rivals=12,
    ),
    _metric(
        "cost_of_revenue",
        "income",
        "CostOfRevenue CostOfGoodsAndServicesSold CostOfGoodsSold CostOfServices "
        "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization "
        "ifrs-full:CostOfSales",
    ),
    _metric(
        "gross_profit",
        "income",
        "GrossProfit ifrs-full:GrossProfit",
        formulas=("revenue -cost_of_revenue",),
        key=True,
    ),
    _metric(
        "research_and_development",
        "income",
        "ResearchAndDevelopmentExpense "
        "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost "
        "ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost "
        "ifrs-full:ResearchAndDevelopmentExpense",
    ),
    _metric(
        "selling_general_admin",
        "income",
        "SellingGeneralAndAdministrativeExpense ifrs-full:SellingGeneralAndAdministrativeExpense",
        formulas=(
            "SellingAndMarketingExpense GeneralAndAdministrativeExpense",
            "ifrs-full:SalesAndMarketingExpense ifrs-full:GeneralAndAdministrativeExpense",
            "ifrs-full:DistributionCosts ifrs-full:AdministrativeExpense",
        ),
    ),
    _metric("operating_expenses", "income", "OperatingExpenses"),
    _metric(
        "operating_income",
        "income",
        "OperatingIncomeLoss ifrs-full:ProfitLossFromOperatingActivities",
        key=True,
    ),
    _metric(
        "interest_expense",
        "income",
        "InterestExpense InterestExpenseNonoperating InterestExpenseDebt InterestAndDebtExpense "
        "InterestExpenseOperating ifrs-full:FinanceCosts ifrs-full:InterestExpense",
    ),
    _metric(
        "pretax_income",
        "income",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItems"
        "NoncontrollingInterest "
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLoss"
        "FromEquityMethodInvestments ifrs-full:ProfitLossBeforeTax",
    ),
    _metric(
        "income_tax",
        "income",
        "IncomeTaxExpenseBenefit ifrs-full:IncomeTaxExpenseContinuingOperations",
    ),
    _metric(
        "discontinued_operations",
        "income",
        "IncomeLossFromDiscontinuedOperationsNetOfTax "
        "IncomeLossFromDiscontinuedOperationsNetOfTaxAttributableToReportingEntity "
        "ifrs-full:ProfitLossFromDiscontinuedOperations",
    ),
    _metric(
        "noncontrolling_interest",
        "income",
        "NetIncomeLossAttributableToNoncontrollingInterest "
        "ifrs-full:ProfitLossAttributableToNoncontrollingInterests",
    ),
    _metric(
        "net_income",
        "income",
        "NetIncomeLoss ProfitLoss NetIncomeLossAvailableToCommonStockholdersBasic "
        "ifrs-full:ProfitLossAttributableToOwnersOfParent ifrs-full:ProfitLoss",
        key=True,
    ),
    _metric(
        "net_income_to_common",
        "income",
        "NetIncomeLossAvailableToCommonStockholdersBasic "
        "ifrs-full:ProfitLossAttributableToOrdinaryEquityHoldersOfParentEntity",
    ),
    _metric(
        "eps_basic",
        "income",
        "EarningsPerShareBasic EarningsPerShareBasicAndDiluted "
        "IncomeLossFromContinuingOperationsPerBasicShare ifrs-full:BasicEarningsLossPerShare",
        _AVERAGE,
        "currency/shares",
    ),
    _metric(
        "eps_diluted",
        "income",
        "EarningsPerShareDiluted EarningsPerShareBasicAndDiluted "
        "IncomeLossFromContinuingOperationsPerDilutedShare ifrs-full:DilutedEarningsLossPerShare",
        _AVERAGE,
        "currency/shares",
        key=True,
    ),
    _metric(
        "shares_basic",
        "income",
        "WeightedAverageNumberOfSharesOutstandingBasic "
        "WeightedAverageNumberOfShareOutstandingBasicAndDiluted ifrs-full:WeightedAverageShares",
        _AVERAGE,
        "shares",
    ),
    _metric(
        "shares_diluted",
        "income",
        "WeightedAverageNumberOfDilutedSharesOutstanding "
        "WeightedAverageNumberOfShareOutstandingBasicAndDiluted "
        "ifrs-full:AdjustedWeightedAverageShares",
        _AVERAGE,
        "shares",
        key=True,
    ),
    _metric(
        "dividends_per_share",
        "income",
        "CommonStockDividendsPerShareDeclared CommonStockDividendsPerShareCashPaid "
        "ifrs-full:DividendsPaidOrdinarySharesPerShare",
        unit="currency/shares",
    ),
    _metric(
        "cash",
        "balance",
        "CashAndCashEquivalentsAtCarryingValue CashAndDueFromBanks Cash "
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents "
        "ifrs-full:CashAndCashEquivalents",
        _STOCK,
        key=True,
    ),
    _metric(
        "short_term_investments",
        "balance",
        "ShortTermInvestments MarketableSecuritiesCurrent "
        "AvailableForSaleSecuritiesDebtSecuritiesCurrent AvailableForSaleSecuritiesCurrent "
        "DebtSecuritiesCurrent",
        _STOCK,
    ),
    _metric(
        "receivables",
        "balance",
        "AccountsReceivableNetCurrent ReceivablesNetCurrent "
        "AccountsNotesAndLoansReceivableNetCurrent ifrs-full:TradeAndOtherCurrentReceivables "
        "ifrs-full:CurrentTradeReceivables",
        _STOCK,
    ),
    _metric(
        "inventory",
        "balance",
        "InventoryNet InventoryNetOfAllowancesCustomerAdvancesAndProgressBillings "
        "ifrs-full:Inventories",
        _STOCK,
    ),
    _metric("current_assets", "balance", "AssetsCurrent ifrs-full:CurrentAssets", _STOCK),
    _metric(
        "property_plant_equipment",
        "balance",
        "PropertyPlantAndEquipmentNet "
        "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciation"
        "AndAmortization ifrs-full:PropertyPlantAndEquipment",
        _STOCK,
    ),
    _metric("goodwill", "balance", "Goodwill ifrs-full:Goodwill", _STOCK),
    _metric(
        "intangible_assets",
        "balance",
        "IntangibleAssetsNetExcludingGoodwill FiniteLivedIntangibleAssetsNet "
        "ifrs-full:IntangibleAssetsOtherThanGoodwill",
        _STOCK,
    ),
    _metric("total_assets", "balance", "Assets ifrs-full:Assets", _STOCK, key=True),
    _metric(
        "accounts_payable",
        "balance",
        "AccountsPayableCurrent AccountsPayableTradeCurrent "
        "AccountsPayableAndAccruedLiabilitiesCurrent ifrs-full:TradeAndOtherCurrentPayables",
        _STOCK,
    ),
    _metric(
        "current_liabilities",
        "balance",
        "LiabilitiesCurrent ifrs-full:CurrentLiabilities",
        _STOCK,
    ),
    _metric(
        "current_debt",
        "balance",
        "DebtCurrent",
        _STOCK,
        formulas=(
            "ShortTermBorrowings LongTermDebtCurrent",
            "CommercialPaper LongTermDebtCurrent",
            "ShortTermBorrowings LongTermDebtAndCapitalLeaseObligationsCurrent",
            "NotesPayableCurrent",
            "LongTermDebtCurrent",
            "LongTermDebtAndCapitalLeaseObligationsCurrent",
            "ShortTermBorrowings",
            "ifrs-full:CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings",
        ),
        key=True,
    ),
    _metric(
        "long_term_debt",
        "balance",
        "LongTermDebtNoncurrent LongTermDebtAndCapitalLeaseObligations LongTermNotesPayable "
        "LongTermNotesAndLoans SeniorLongTermNotes "
        "ifrs-full:NoncurrentPortionOfNoncurrentBorrowings ifrs-full:LongtermBorrowings",
        _STOCK,
        formulas=(
            "LongTermDebt -LongTermDebtCurrent",
            "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities "
            "-LongTermDebtAndCapitalLeaseObligationsCurrent",
            "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities -LongTermDebtCurrent",
            "LongTermDebt",
            "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
        ),
        key=True,
    ),
    _metric(
        "total_liabilities",
        "balance",
        "Liabilities ifrs-full:Liabilities",
        _STOCK,
        formulas=(
            "LiabilitiesAndStockholdersEquity "
            "-StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest "
            "-TemporaryEquityCarryingAmountAttributableToParent?",
            "LiabilitiesAndStockholdersEquity -StockholdersEquity "
            "-TemporaryEquityCarryingAmountAttributableToParent? -MinorityInterest?",
        ),
        key=True,
    ),
    _metric(
        "retained_earnings",
        "balance",
        "RetainedEarningsAccumulatedDeficit ifrs-full:RetainedEarnings",
        _STOCK,
    ),
    _metric(
        "shareholders_equity",
        "balance",
        "StockholdersEquity "
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest PartnersCapital "
        "MembersEquity ifrs-full:EquityAttributableToOwnersOfParent ifrs-full:Equity",
        _STOCK,
        key=True,
    ),
    _metric(
        "shares_outstanding",
        "balance",
        "CommonStockSharesOutstanding ifrs-full:NumberOfSharesOutstanding",
        _STOCK,
        "shares",
    ),
    _metric(
        "operating_cash_flow",
        "cash_flow",
        "NetCashProvidedByUsedInOperatingActivities "
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations "
        "ifrs-full:CashFlowsFromUsedInOperatingActivities",
        key=True,
    ),
    _metric(
        "depreciation_amortization",
        "cash_flow",
        "DepreciationDepletionAndAmortization DepreciationAmortizationAndAccretionNet "
        "DepreciationAndAmortization ifrs-full:AdjustmentsForDepreciationAndAmortisationExpense "
        "ifrs-full:DepreciationAndAmortisationExpense",
    ),
    _metric(
        "stock_compensation",
        "cash_flow",
        "ShareBasedCompensation AllocatedShareBasedCompensationExpense "
        "ifrs-full:AdjustmentsForSharebasedPayments",
    ),
    _metric(
        "capital_expenditure",
        "cash_flow",
        "PaymentsToAcquirePropertyPlantAndEquipment PaymentsToAcquireProductiveAssets "
        "PaymentsToAcquireOtherPropertyPlantAndEquipment PaymentsForCapitalImprovements "
        "PaymentsToAcquireOtherProductiveAssets "
        "ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities "
        "ifrs-full:PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwill"
        "InvestmentPropertyAndOtherNoncurrentAssets",
        key=True,
    ),
    _metric(
        "free_cash_flow",
        "cash_flow",
        "",
        formulas=("operating_cash_flow -capital_expenditure",),
        key=True,
    ),
    _metric(
        "acquisitions",
        "cash_flow",
        "PaymentsToAcquireBusinessesNetOfCashAcquired "
        "PaymentsToAcquireBusinessesAndInterestInAffiliates",
    ),
    _metric(
        "investing_cash_flow",
        "cash_flow",
        "NetCashProvidedByUsedInInvestingActivities "
        "NetCashProvidedByUsedInInvestingActivitiesContinuingOperations "
        "ifrs-full:CashFlowsFromUsedInInvestingActivities",
    ),
    _metric(
        "financing_cash_flow",
        "cash_flow",
        "NetCashProvidedByUsedInFinancingActivities "
        "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations "
        "ifrs-full:CashFlowsFromUsedInFinancingActivities",
    ),
    _metric(
        "share_buybacks",
        "cash_flow",
        "PaymentsForRepurchaseOfCommonStock PaymentsForRepurchaseOfEquity "
        "ifrs-full:PaymentsToAcquireOrRedeemEntitysShares",
        key=True,
    ),
    _metric(
        "dividends_paid",
        "cash_flow",
        "PaymentsOfDividends PaymentsOfDividendsCommonStock PaymentsOfOrdinaryDividends "
        "ifrs-full:DividendsPaidClassifiedAsFinancingActivities "
        "ifrs-full:DividendsPaidToEquityHoldersOfParentClassifiedAsFinancingActivities",
        key=True,
    ),
    _metric(
        "debt_issued",
        "cash_flow",
        "ProceedsFromIssuanceOfLongTermDebt ProceedsFromIssuanceOfDebt "
        "ProceedsFromDebtMaturingInMoreThanThreeMonths "
        "ifrs-full:ProceedsFromBorrowingsClassifiedAsFinancingActivities",
    ),
    _metric(
        "debt_repaid",
        "cash_flow",
        "RepaymentsOfLongTermDebt RepaymentsOfDebt "
        "RepaymentsOfDebtMaturingInMoreThanThreeMonths "
        "ifrs-full:RepaymentsOfBorrowingsClassifiedAsFinancingActivities",
    ),
    _metric("net_interest_income", "industry", "InterestIncomeExpenseNet"),
    _metric("noninterest_income", "industry", "NoninterestIncome"),
    _metric("noninterest_expense", "industry", "NoninterestExpense"),
    _metric(
        "credit_loss_provision",
        "industry",
        "ProvisionForLoanLeaseAndOtherLosses ProvisionForCreditLosses "
        "ProvisionForLoanAndLeaseLosses ProvisionForLoanLossesExpensed "
        "FinancingReceivableExcludingAccruedInterestCreditLossExpenseReversal "
        "FinancingReceivableCreditLossExpenseReversal",
    ),
    _metric(
        "loans",
        "industry",
        "FinancingReceivableExcludingAccruedInterestAfterAllowanceForCreditLoss "
        "LoansAndLeasesReceivableNetReportedAmount NotesReceivableNet "
        "LoansAndLeasesReceivableNetOfDeferredIncome",
        _STOCK,
    ),
    _metric("deposits", "industry", "Deposits", _STOCK),
    _metric("premiums_earned", "industry", "PremiumsEarnedNet"),
    _metric("claims_incurred", "industry", "PolicyholderBenefitsAndClaimsIncurredNet"),
)

BY_NAME: Mapping[str, Metric] = {metric.name: metric for metric in METRICS}

RATIOS: Mapping[str, tuple[str, Callable[[Mapping[str, float]], float]]] = {
    "gross_margin": ("gross_profit / revenue", lambda v: v["gross_profit"] / v["revenue"]),
    "operating_margin": (
        "operating_income / revenue",
        lambda v: v["operating_income"] / v["revenue"],
    ),
    "net_margin": ("net_income / revenue", lambda v: v["net_income"] / v["revenue"]),
    "free_cash_flow_margin": (
        "free_cash_flow / revenue",
        lambda v: v["free_cash_flow"] / v["revenue"],
    ),
    "return_on_equity": (
        "net_income / shareholders_equity at period end",
        lambda v: v["net_income"] / v["shareholders_equity"],
    ),
    "return_on_assets": (
        "net_income / total_assets at period end",
        lambda v: v["net_income"] / v["total_assets"],
    ),
    "debt_to_equity": (
        "(current_debt + long_term_debt) / shareholders_equity",
        lambda v: (v["current_debt"] + v["long_term_debt"]) / v["shareholders_equity"],
    ),
    "current_ratio": (
        "current_assets / current_liabilities",
        lambda v: v["current_assets"] / v["current_liabilities"],
    ),
}


@dataclass(frozen=True, slots=True)
class Term:
    """One reported value that went into a figure, with its sign."""

    concept: str
    fact: Fact
    sign: int = 1


@dataclass(frozen=True, slots=True)
class Figure:
    """A metric's value for one period and the reported values it rests on."""

    value: float
    terms: tuple[Term, ...]
    """The first one is from the report on the period itself."""
    first: Fact | None = None
    """What was first reported, when a later filing changed it."""
    mixes_restated: bool = False
    """True when a total and the part subtracted from it may rest on different bases."""

    @property
    def is_reported(self) -> bool:
        """True when the value stands in a filing as it is here."""
        return len(self.terms) == 1 and self.terms[0].sign == 1

    @property
    def basis(self) -> str:
        """The concept, or the sum of concepts, behind the value."""
        signs: dict[str, int] = {}
        for term in self.terms:
            signs.setdefault(term.concept.removeprefix("us-gaap:"), term.sign)
        parts = (f"{'-' if sign < 0 else '+'} {concept}" for concept, sign in signs.items())
        return " ".join(parts).removeprefix("+ ")


@dataclass(frozen=True, slots=True)
class Column:
    """A period of the result."""

    label: str
    end: date
    start: date | None
    span: Span
    fiscal: FiscalLabel | None = None

    @property
    def is_trailing(self) -> bool:
        """True for the twelve months up to a quarter end."""
        return self.label.startswith("TTM")


@dataclass
class MetricSeries:
    """A metric over the columns asked for; None where nothing was reported."""

    metric: Metric
    unit: str
    figures: list[Figure | None] = field(default_factory=list)


Frequency = Literal["annual", "quarterly", "ttm"]


class Financials:
    """Computes metrics for a company from its facts, as they stood on a date."""

    def __init__(
        self, facts: CompanyFacts, as_of: date | None = None, *, original: bool = False
    ) -> None:
        self._facts = facts
        self._original = original
        self._as_of = as_of
        self._versions: dict[tuple[str, str], dict[Period, list[Fact]]] = {}
        self._by_end: dict[tuple[str, str], dict[date, list[Period]]] = {}
        self.currency = facts.currency

    def columns(self, frequency: Frequency, count: int) -> list[Column]:
        """Return the newest periods the company reported on, newest first."""
        wanted = {Span.YEAR} if frequency == "annual" else {Span.QUARTER, Span.YEAR}
        reports: dict[date, int] = {}
        starts: dict[date, date] = {}
        for name in (
            "net_income",
            "revenue",
            "operating_cash_flow",
            "eps_diluted",
            "pretax_income",
        ):
            metric = BY_NAME[name]
            for concept in self._concepts(metric.concepts):
                unit = self._unit(metric, concept)
                for period in self._history(concept, unit) if unit else ():
                    if period.span in wanted and period.start:
                        reports[period.end] = reports.get(period.end, 0) + 1
                        starts[period.end] = min(starts.get(period.end, period.start), period.start)
        columns: list[Column] = []
        for end in sorted(reports, reverse=True):
            label = self._facts.label(end)
            if label is None or (frequency == "annual" and label.quarter is not None):
                continue
            if columns and (columns[-1].end - end).days < 60:
                continue  # The same period under a slightly different date.
            columns.append(self._column(end, starts[end], label, frequency))
            if len(columns) == count:
                break
        return columns

    def _column(self, end: date, start: date, label: FiscalLabel, frequency: Frequency) -> Column:
        if frequency == "annual":
            return Column(str(label), end, start, Span.YEAR, label)
        if frequency == "quarterly":
            quarter = label if label.quarter else FiscalLabel(label.year, 4)
            return Column(str(quarter), end, None, Span.QUARTER, quarter)
        ttm = label if label.quarter else FiscalLabel(label.year, 4)
        return Column(f"TTM {ttm}", end, end - timedelta(days=364), Span.YEAR, ttm)

    def series(self, metric: Metric, columns: Sequence[Column]) -> MetricSeries:
        """Compute a metric for each column."""
        unit = {
            "currency": self.currency,
            "currency/shares": f"{self.currency}/shares",
            "shares": "shares",
        }[metric.unit]
        return MetricSeries(metric, unit, [self.figure(metric, column) for column in columns])

    def figure(self, metric: Metric, column: Column) -> Figure | None:
        """Return a metric for one period: as reported if possible, else by formula."""
        rivals = [
            found
            for concept in self._concepts(metric.concepts[: metric.rivals])
            if (found := self._from_concept(metric, concept, column))
        ]
        if rivals:
            return max(rivals, key=lambda figure: figure.value)
        for concept in self._concepts(metric.concepts[metric.rivals :]):
            if found := self._from_concept(metric, concept, column):
                return found
        for formula in metric.formulas:
            if found := self._from_formula(metric, formula, column):
                return found
        if column.is_trailing and metric.kind is Kind.FLOW:
            return self._sum_of_quarters(metric, column)
        return None

    def _sum_of_quarters(self, metric: Metric, column: Column) -> Figure | None:
        """Add up four quarters when no single concept spans the trailing year."""
        quarters = [c for c in self._quarters if c.end <= column.end][:_QUARTERS_IN_YEAR]
        if len(quarters) < _QUARTERS_IN_YEAR or not (
            _SHORTEST_THREE_QUARTERS <= (quarters[0].end - quarters[-1].end).days <= _LONGEST
        ):
            return None
        figures = [self.figure(metric, quarter) for quarter in quarters]
        found = [figure for figure in figures if figure]
        if len(found) < _QUARTERS_IN_YEAR:
            return None
        return Figure(sum(f.value for f in found), tuple(t for f in found for t in f.terms))

    @cached_property
    def _quarters(self) -> list[Column]:
        return self.columns("quarterly", 40)

    def _from_formula(
        self, metric: Metric, formula: tuple[str, ...], column: Column
    ) -> Figure | None:
        value, terms, mixes = 0.0, [], False
        for part in formula:
            sign = -1 if part.startswith("-") else 1
            optional = part.endswith("?")
            name = part.strip("-?")
            if name in BY_NAME:
                figure = self.figure(BY_NAME[name], column)
            else:
                concepts = self._concepts((name,))
                figure = self._from_concept(metric, concepts[0], column) if concepts else None
            if figure is None:
                if optional:
                    continue
                return None
            value += sign * figure.value
            mixes = mixes or figure.mixes_restated
            terms += [Term(t.concept, t.fact, sign * t.sign) for t in figure.terms]
        return Figure(value, tuple(terms), mixes_restated=mixes)

    def _from_concept(self, metric: Metric, concept: Concept, column: Column) -> Figure | None:
        unit = self._unit(metric, concept)
        if unit is None:
            return None
        history = self._history(concept, unit)
        ends = self._ends(concept, unit)
        if metric.kind is Kind.STOCK:
            return self._single(concept, history, ends.get(column.end, ()), Span.INSTANT)
        direct = self._single(concept, history, _near(ends, column.end), column.span)
        if direct or metric.kind is Kind.AVERAGE:
            return direct
        if column.span is Span.QUARTER:
            return self._quarter_from_totals(concept, history, ends, column)
        if column.is_trailing:
            return self._trailing_year(concept, history, ends, column)
        return None

    @staticmethod
    def _single(
        concept: Concept,
        history: Mapping[Period, list[Fact]],
        periods: Iterable[Period],
        span: Span,
    ) -> Figure | None:
        found = [history[period] for period in periods if period.span is span]
        if not found:
            return None
        versions = max(found, key=lambda facts: facts[-1].source.filed)
        now, first = versions[-1], versions[0]
        return Figure(
            now.value, (Term(concept.qualified, now),), first if first is not now else None
        )

    def _quarter_from_totals(
        self,
        concept: Concept,
        history: Mapping[Period, list[Fact]],
        ends: Mapping[date, list[Period]],
        column: Column,
    ) -> Figure | None:
        """Subtract consecutive year-to-date totals: cash flows are only reported that way."""
        shorter_span = {
            Span.HALF: Span.QUARTER,
            Span.NINE_MONTHS: Span.HALF,
            Span.YEAR: Span.NINE_MONTHS,
        }
        for whole in _near(ends, column.end):
            if whole.span not in shorter_span or whole.start is None:
                continue
            total = history[whole][-1]
            for part, versions in history.items():
                if (
                    part.start == whole.start
                    and part.span is shorter_span[whole.span]
                    and 75 <= (whole.end - part.end).days <= 125
                ):
                    # Compare like with like: the part as it stood when the total was filed.
                    known = [f for f in versions if f.source.filed <= total.source.filed]
                    before = known[-1] if known else versions[0]
                    name = concept.qualified
                    return Figure(
                        total.value - before.value,
                        (Term(name, total), Term(name, before, -1)),
                        mixes_restated=versions[-1] is not before,
                    )
        return None

    def _trailing_year(
        self,
        concept: Concept,
        history: Mapping[Period, list[Fact]],
        ends: Mapping[date, list[Period]],
        column: Column,
    ) -> Figure | None:
        """Last fiscal year, plus this year to date, minus the same stretch of last year."""
        for current in _near(ends, column.end):
            if current.start is None or current.span in {Span.YEAR, Span.OTHER, Span.INSTANT}:
                continue
            if ((column.fiscal and column.fiscal.quarter) or 0) != _QUARTERS_IN[current.span]:
                continue
            year = next(
                (
                    period
                    for period in history
                    if period.span is Span.YEAR and abs((current.start - period.end).days) <= 7
                ),
                None,
            )
            if year is None or year.start is None:
                continue
            prior = next(
                (
                    period
                    for period in history
                    if period.span is current.span
                    and period.start
                    and abs((period.start - year.start).days) <= 7
                ),
                None,
            )
            if prior is None:
                continue
            name = concept.qualified
            terms = (
                Term(name, history[current][-1]),
                Term(name, history[year][-1]),
                Term(name, history[prior][-1], -1),
            )
            return Figure(sum(term.sign * term.fact.value for term in terms), terms)
        return None

    def _concepts(self, names: Iterable[str]) -> list[Concept]:
        found = (self._facts.concepts.get(n if ":" in n else f"us-gaap:{n}") for n in names)
        return [concept for concept in found if concept is not None]

    def _unit(self, metric: Metric, concept: Concept) -> str | None:
        wanted = {
            "currency": self.currency,
            "currency/shares": f"{self.currency}/shares",
            "shares": "shares",
        }[metric.unit]
        return wanted if wanted in concept.units else None

    def _history(self, concept: Concept, unit: str) -> dict[Period, list[Fact]]:
        key = (concept.qualified, unit)
        if key not in self._versions:
            versions = concept.versions(unit, self._as_of)
            if self._original:
                versions = {period: facts[:1] for period, facts in versions.items()}
            self._versions[key] = versions
        return self._versions[key]

    def _ends(self, concept: Concept, unit: str) -> dict[date, list[Period]]:
        key = (concept.qualified, unit)
        if key not in self._by_end:
            by_end: dict[date, list[Period]] = {}
            for period in self._history(concept, unit):
                by_end.setdefault(period.end, []).append(period)
            self._by_end[key] = by_end
        return self._by_end[key]


_QUARTERS_IN_YEAR = 4
_SHORTEST_THREE_QUARTERS, _LONGEST = 250, 300
_QUARTERS_IN = {Span.QUARTER: 1, Span.HALF: 2, Span.NINE_MONTHS: 3}


def _near(ends: Mapping[date, list[Period]], end: date) -> list[Period]:
    """Return the periods that end on a date, or within three days of it."""
    if end in ends:
        return ends[end]
    for days in (1, -1, 2, -2, 3, -3):
        if periods := ends.get(end + timedelta(days=days)):
            return periods
    return []


def sources_of(figures: Iterable[Figure | None]) -> list[Source]:
    """List the filings behind some figures, newest first."""
    found = {term.fact.source for figure in figures if figure for term in figure.terms}
    return sorted(found, key=lambda source: (source.filed, source.accession), reverse=True)


def ratios(figures: Mapping[str, Figure | None]) -> dict[str, float]:
    """Compute the ratios whose inputs are all there."""
    values = {name: figure.value for name, figure in figures.items() if figure}
    computed = {}
    for name, (_, formula) in RATIOS.items():
        try:
            computed[name] = round(formula(values), 4)
        except (KeyError, ZeroDivisionError):
            continue
    return computed

"""Financial metrics that compare across companies, each traced to the concepts behind it.

Companies tag the same line of a statement with different concepts, change them over the years,
and at times report only the parts of a total. So each metric lists its sources in order of trust,
one to a line; every period uses the first one the company reported, and the result says which.

A source is a sum of XBRL concepts, or of other metrics, in this notation:

    Assets              the concept; without a prefix it is of the us-gaap taxonomy
    Cost -Rebate?       a sum: `-` subtracts, `?` marks a part that may be missing
    A|B                 the first of these that is reported
    A,B                 the largest of these
    A~Other             not where it repeats the amount of the other one, tagged by mistake,
                        whatever its sign
    Total >Part         only if the total is not clearly smaller than this part of it
    Total >Other/5      only if the total is not clearly smaller than a fifth of the other one
    Fees !Other         only if the other one is not reported
    =Costs Income       only as a check: if one of the metric's own concepts reports the same
                        amount, it is that one

An indented line continues the one above it.
"""

import re
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from functools import cached_property
from textwrap import dedent
from typing import Literal, Protocol, Self, TypeVar

Group = Literal["income", "balance", "cash_flow", "industry"]
Unit = Literal["currency", "currency/shares", "shares"]


class Kind(StrEnum):
    """Whether a metric can be added up over time."""

    FLOW = "flow"
    STOCK = "stock"
    AVERAGE = "average"


class Amount(Protocol):
    """Anything reported for a period that has a value."""

    @property
    def value(self) -> float:
        """The amount itself."""


A = TypeVar("A", bound=Amount)


class UnknownAmountError(Exception):
    """An amount that the company reported but that cannot be told for the period."""


@dataclass(frozen=True, slots=True)
class Part:
    """One term of a source: a concept or metric, or a choice between several."""

    names: tuple[str, ...]
    sign: int = 1
    is_optional: bool = False
    is_largest: bool = False
    """True to take the largest of the names, not the first."""
    divisor: int = 1
    """How far below this amount a total may be, where it is only compared with it."""
    mistaken_for: str | None = None
    """A concept whose amount some companies also tag with these names."""

    @classmethod
    def parse(cls, text: str) -> Self:
        """Read one word of a source."""
        names, _, divisor = text.lstrip("-").rstrip("?").partition("/")
        names, _, other = names.partition("~")
        return cls(
            tuple(re.split("[|,]", names)),
            -1 if text.startswith("-") else 1,
            text.endswith("?"),
            "," in names,
            int(divisor or 1),
            other or None,
        )

    def find(self, amount: Callable[[str], A | None]) -> A | None:
        """Return what is reported for this part."""
        other = amount(self.mistaken_for) if self.mistaken_for else None
        found = (
            one
            for name in self.names
            if (one := amount(name)) and not (other and abs(other.value) == abs(one.value))
        )
        if self.is_largest:
            return max(found, key=lambda one: one.value, default=None)
        return next(found, None)

    def look(self, amount: Callable[[str], A | None]) -> A | None:
        """Return what is reported, to compare with: an amount that cannot be told is no help."""
        with suppress(UnknownAmountError):
            return self.find(amount)
        return None


@dataclass(frozen=True, slots=True)
class Source:
    """One way to find a metric."""

    parts: tuple[Part, ...]
    at_least: tuple[Part, ...] = ()
    without: tuple[Part, ...] = ()
    is_check: bool = False

    @classmethod
    def parse(cls, line: str) -> Self:
        """Read a line of a metric's definition."""
        words = line.lstrip("=").split()
        return cls(
            tuple(Part.parse(word) for word in words if word[0] not in ">!"),
            tuple(Part.parse(word[1:]) for word in words if word[0] == ">"),
            tuple(Part.parse(word[1:]) for word in words if word[0] == "!"),
            line.startswith("="),
        )

    def terms(self, amount: Callable[[str], A | None]) -> list[tuple[int, A]]:
        """Return the amounts to add up, with their signs; none if the source does not apply."""
        found: list[tuple[int, A]] = []
        for part in self.parts:
            one = part.find(amount)
            if one is None:
                if part.is_optional:
                    continue
                return []
            # Companies may tag one amount with two concepts, such as a loan that is all current.
            if part.is_optional and any(one.value == other.value for _, other in found):
                continue
            found.append((part.sign, one))
        others = (part.look(amount) for part in self.without)
        if any(other and other.value for other in others):
            return []
        total = add_up(found)
        for part in self.at_least:
            other = part.look(amount)
            if other and total < (other.value - _TOLERANCE * abs(other.value)) / part.divisor:
                return []
        return found


@dataclass(frozen=True)
class Metric:
    """A line of the financial statements and where to find it."""

    name: str
    groups: tuple[Group, ...]
    sources: tuple[Source, ...]
    kind: Kind = Kind.FLOW
    unit: Unit = "currency"
    key: bool = False

    @classmethod
    def of(cls, concept: str, kind: Kind, unit: Unit = "currency") -> Self:
        """Treat a bare XBRL concept as a metric."""
        return cls(concept, (), (Source((Part((concept,)),)),), kind, unit)

    @cached_property
    def mentions(self) -> tuple[str, ...]:
        """Every concept and metric that the sources name."""
        parts = (part for s in self.sources for part in (*s.parts, *s.at_least, *s.without))
        names = (name for part in parts for name in (*part.names, part.mistaken_for) if name)
        return tuple(dict.fromkeys(names))

    @cached_property
    def parts(self) -> tuple[str, ...]:
        """Every concept and metric that can be a term of the amount."""
        names = (name for s in self.sources for part in s.parts for name in part.names)
        return tuple(dict.fromkeys(names))

    @cached_property
    def concepts(self) -> tuple[str, ...]:
        """The concepts that report the metric by themselves, best first."""
        single = [source.parts[0].names for source in self.sources if len(source.parts) == 1]
        return tuple(dict.fromkeys(name for names in single for name in names))

    def find(self, amount: Callable[[str], A | None]) -> list[tuple[int, A]]:
        """Return the amounts that make the metric up, with their signs, from the first source.

        `amount` returns what is reported under the name of a concept or of another metric.
        """
        for source in self.sources:
            if not source.is_check:
                terms = source.terms(amount)
                if len(terms) > 1 and (same := self._reported_as(add_up(terms), amount)):
                    return [(1, same)]
                if terms:
                    return terms
                continue
            with suppress(UnknownAmountError):
                terms = source.terms(amount)
                if terms and (same := self._reported_as(add_up(terms), amount)):
                    return [(1, same)]
        return []

    def _reported_as(self, total: float, amount: Callable[[str], A | None]) -> A | None:
        if not total:
            return None
        for name in self.concepts:
            one = Part((name,)).look(amount)
            if one and abs(one.value - total) <= _ROUNDING * abs(total):
                return one
        return None


def add_up(terms: list[tuple[int, A]]) -> float:
    """Return the sum of signed amounts."""
    return sum(sign * one.value for sign, one in terms)


def describe(terms: Iterable[tuple[int, str]]) -> str:
    """Write a sum of concepts out: `Assets - Liabilities`."""
    signs: dict[str, int] = {}
    for sign, concept in terms:
        signs.setdefault(concept.removeprefix("us-gaap:"), sign)
    parts = (f"{'-' if sign < 0 else '+'} {concept}" for concept, sign in signs.items())
    return " ".join(parts).removeprefix("+ ")


def costs_left_out(gross: float, value: Callable[[str], float | None]) -> float | None:
    """Tell whether a computed gross profit leaves out costs of doing business.

    Some companies tag as cost of revenue one of several lines that make it up: a restaurant chain
    its food, but not its staff. Returns the share of revenue that went to such other costs if it
    is large, else None. `value` returns another metric of the same period.
    """
    revenue, profit = value("revenue"), value("operating_income")
    if profit is None:
        profit = value("pretax_income")
    if not revenue or profit is None:
        return None
    below = ("selling_general_admin", "research_and_development", "depreciation_amortization")
    elsewhere = gross - profit - sum(value(name) or 0 for name in below)
    return elsewhere / revenue if elsewhere > _MOST_LEFT_OUT * revenue else None


_TOLERANCE = 0.05
_ROUNDING = 0.0005
_MOST_LEFT_OUT = 1 / 3


def _metric(
    name: str, group: Group | tuple[Group, ...], sources: str, kind: Kind = Kind.FLOW,
    unit: Unit = "currency", *, key: bool = False,
) -> Metric:  # fmt: skip
    lines = dedent(sources).replace("\n ", " ").strip().splitlines()
    groups = (group,) if isinstance(group, str) else group
    return Metric(name, groups, tuple(map(Source.parse, lines)), kind, unit, key)


_STOCK, _AVERAGE = Kind.STOCK, Kind.AVERAGE
_PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxes"
_CURRENT_PART = (
    "LongTermDebtCurrent|LongTermDebtAndCapitalLeaseObligationsCurrent|SeniorNotesCurrent"
)
_CURRENT_CONVERTIBLE = "ConvertibleDebtCurrent|ConvertibleNotesPayableCurrent"
_REDEEMABLE = (
    "-TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests"
    "|TemporaryEquityCarryingAmountAttributableToParent? "
    "-RedeemableNoncontrollingInterestEquityCarryingAmount"
    "|RedeemableNoncontrollingInterestEquityPreferredCarryingAmount"
    "|RedeemableNoncontrollingInterestEquityCommonCarryingAmount"
    "|RedeemableNoncontrollingInterestEquityOtherCarryingAmount?"
)
_AOCI = "AccumulatedOtherComprehensiveIncomeLossNetOfTax"
_DEPRECIATION = (
    "DepreciationDepletionAndAmortization,DepreciationAmortizationAndAccretionNet,"
    "DepreciationAndAmortization,OtherDepreciationAndAmortization"
)
_AMORTIZATION = "AdjustmentForAmortization|AmortizationOfIntangibleAssets"
_WELLS = (
    "PaymentsToAcquireOilAndGasPropertyAndEquipment,PaymentsToExploreAndDevelopOilAndGasProperties"
)
_IFRS_WITH_IMPAIRMENT = (
    "ifrs-full:AdjustmentsForDepreciationAndAmortisationExpenseAndImpairmentLoss"
    "ReversalOfImpairmentLossRecognisedInProfitOrLoss"
)
_IFRS_ALL_FIXED_ASSETS = (
    "ifrs-full:PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwill"
    "InvestmentPropertyAndOtherNoncurrentAssets"
)
_IFRS_ACQUISITIONS = (
    "ifrs-full:CashFlowsUsedInObtainingControlOfSubsidiariesOrOtherBusinesses"
    "ClassifiedAsInvestingActivities"
)
_IFRS_CREDIT_LOSS = (
    "ifrs-full:ImpairmentLossImpairmentGainAndReversalOfImpairmentLossDetermined"
    "InAccordanceWithIFRS9"
)

METRICS: tuple[Metric, ...] = (
    _metric(
        "revenue",
        "income",
        """
        =CostsAndExpenses OperatingIncomeLoss
        =GrossProfit CostOfRevenue|CostOfGoodsAndServicesSold|CostOfGoodsSold
        InterestIncomeExpenseNet NoninterestIncome >SalesRevenueGoodsNet
        RevenuesNetOfInterestExpense
        =OperatingExpenses OperatingIncomeLoss
        Revenues >RevenueFromContractWithCustomerExcludingAssessedTax >SalesRevenueNet
            >SalesRevenueGoodsNet
        RegulatedAndUnregulatedOperatingRevenue
        RegulatedOperatingRevenue|RegulatedOperatingRevenueWater
            >RevenueFromContractWithCustomerExcludingAssessedTax
        RevenueFromContractWithCustomerExcludingAssessedTax >InterestIncomeExpenseNet
            >OperatingLeaseLeaseIncome
        SalesRevenueNet
        RevenueFromContractWithCustomerIncludingAssessedTax >InterestIncomeExpenseNet
            >OperatingLeaseLeaseIncome
        ElectricUtilityRevenue >SalesRevenueGoodsNet
        RegulatedOperatingRevenueElectricNonNuclear !RegulatedOperatingRevenueGas
        RealEstateRevenueNet
        HealthCareOrganizationRevenue
        OilAndGasRevenue >SalesRevenueGoodsNet
        SalesRevenueGoodsNet? SalesRevenueServicesNet?
        GrossProfit CostOfRevenue|CostOfGoodsAndServicesSold|CostOfGoodsSold
        ifrs-full:Revenue >ifrs-full:InsuranceRevenue
        ifrs-full:RevenueFromContractsWithCustomers >ifrs-full:InterestRevenueExpense
            >ifrs-full:InsuranceRevenue >ifrs-full:RevenueFromSaleOfGoods
        ifrs-full:RevenueFromSaleOfGoods
        ifrs-full:RevenueAndOperatingIncome >ifrs-full:GrossProfit
        GrossInvestmentIncomeOperating
        OperatingLeaseLeaseIncome !ResearchAndDevelopmentExpense
        """,
        key=True,
    ),
    _metric(
        "cost_of_revenue",
        "income",
        """
        =revenue -GrossProfit
        CostOfRevenue
        CostOfGoodsAndServicesSold >CostOfGoodsSold/5 >CostOfServices/5
            >DirectCostsOfLeasedAndRentedPropertyOrEquipment
        CostOfGoodsAndServicesSold DirectCostsOfLeasedAndRentedPropertyOrEquipment
        CostOfGoodsSold CostOfServices?
        CostOfGoodsSold
        CostOfServices
        CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization
        ifrs-full:CostOfSales
        """,
    ),
    _metric(
        "gross_profit",
        "income",
        """
        GrossProfit
        ifrs-full:GrossProfit
        revenue -cost_of_revenue !PolicyholderBenefitsAndClaimsIncurredNet !ExplorationExpense
        """,
        key=True,
    ),
    _metric(
        "research_and_development",
        "income",
        """
        ResearchAndDevelopmentExpense >ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost
            >ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost
        ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost
            >ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost
        ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost
        ifrs-full:ResearchAndDevelopmentExpense
        """,
    ),
    _metric(
        "selling_general_admin",
        "income",
        """
        SellingGeneralAndAdministrativeExpense
        ifrs-full:SellingGeneralAndAdministrativeExpense
        SellingAndMarketingExpense|MarketingExpense|MarketingAndAdvertisingExpense|SellingExpense?
            GeneralAndAdministrativeExpense
        ifrs-full:SalesAndMarketingExpense|ifrs-full:SellingExpense?
            ifrs-full:GeneralAndAdministrativeExpense
        ifrs-full:DistributionCosts|ifrs-full:SalesAndMarketingExpense|ifrs-full:SellingExpense?
            ifrs-full:AdministrativeExpense
        """,
    ),
    _metric("operating_expenses", "income", "OperatingExpenses"),
    _metric(
        "operating_income",
        "income",
        """
        OperatingIncomeLoss
        ifrs-full:ProfitLossFromOperatingActivities
        """,
        key=True,
    ),
    _metric(
        "interest_expense",
        "income",
        """
        InterestExpense
        InterestExpenseNonoperating
        InterestAndDebtExpense
        InterestExpenseDebt
        InterestExpenseOperating
        InterestExpenseBorrowings !InterestExpenseDeposits
        ifrs-full:FinanceCosts
        ifrs-full:InterestExpense
        """,
    ),
    _metric(
        "pretax_income",
        "income",
        f"""
        {_PRETAX}ExtraordinaryItemsNoncontrollingInterest
        {_PRETAX}MinorityInterestAndIncomeLossFromEquityMethodInvestments
        IncomeLossIncludingPortionAttributableToNoncontrollingInterest
        IncomeLossAttributableToParent
        ifrs-full:ProfitLossBeforeTax
        """,
    ),
    _metric(
        "income_tax",
        "income",
        """
        IncomeTaxExpenseBenefit
        ifrs-full:IncomeTaxExpenseContinuingOperations
        """,
    ),
    _metric(
        "discontinued_operations",
        "income",
        """
        IncomeLossFromDiscontinuedOperationsNetOfTax
        IncomeLossFromDiscontinuedOperationsNetOfTaxAttributableToReportingEntity
        ifrs-full:ProfitLossFromDiscontinuedOperations
        """,
    ),
    _metric(
        "noncontrolling_interest",
        "income",
        """
        NetIncomeLossAttributableToNoncontrollingInterest
        NetIncomeLossAttributableToNonredeemableNoncontrollingInterest
            NetIncomeLossAttributableToRedeemableNoncontrollingInterest?
        IncomeLossFromContinuingOperationsAttributableToNoncontrollingEntity
        ifrs-full:ProfitLossAttributableToNoncontrollingInterests
        """,
    ),
    _metric(
        "net_income",
        "income",
        """
        NetIncomeLoss
        ProfitLoss -NetIncomeLossAttributableToNoncontrollingInterest
        NetIncomeLossAvailableToCommonStockholdersBasic
        ProfitLoss
        ifrs-full:ProfitLossAttributableToOwnersOfParent
        ifrs-full:ProfitLoss
        """,
        key=True,
    ),
    _metric(
        "net_income_to_common",
        "income",
        """
        NetIncomeLossAvailableToCommonStockholdersBasic
        ifrs-full:ProfitLossAttributableToOrdinaryEquityHoldersOfParentEntity
        """,
    ),
    _metric(
        "eps_basic",
        "income",
        """
        EarningsPerShareBasic
        EarningsPerShareBasicAndDiluted
        IncomeLossFromContinuingOperationsPerBasicShare
        ifrs-full:BasicEarningsLossPerShare
        """,
        _AVERAGE,
        "currency/shares",
    ),
    _metric(
        "eps_diluted",
        "income",
        """
        EarningsPerShareDiluted
        EarningsPerShareBasicAndDiluted
        IncomeLossFromContinuingOperationsPerDilutedShare
        ifrs-full:DilutedEarningsLossPerShare
        """,
        _AVERAGE,
        "currency/shares",
        key=True,
    ),
    _metric(
        "shares_basic",
        "income",
        """
        WeightedAverageNumberOfSharesOutstandingBasic
        WeightedAverageNumberOfShareOutstandingBasicAndDiluted
        ifrs-full:WeightedAverageShares
        """,
        _AVERAGE,
        "shares",
    ),
    _metric(
        "shares_diluted",
        "income",
        """
        WeightedAverageNumberOfDilutedSharesOutstanding
        WeightedAverageNumberOfShareOutstandingBasicAndDiluted
        ifrs-full:AdjustedWeightedAverageShares
        """,
        _AVERAGE,
        "shares",
        key=True,
    ),
    _metric(
        "dividends_per_share",
        "income",
        """
        CommonStockDividendsPerShareDeclared
        CommonStockDividendsPerShareCashPaid
        ifrs-full:DividendsPaidOrdinarySharesPerShare
        """,
        unit="currency/shares",
    ),
    _metric(
        "cash",
        "balance",
        """
        CashAndCashEquivalentsAtCarryingValue
        CashAndDueFromBanks >CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents
        Cash >CashCashEquivalentsAndShortTermInvestments/2
            >CashAndCashEquivalentsFairValueDisclosure/2 >CashEquivalentsAtCarryingValue
        CashAndCashEquivalentsAtCarryingValueIncludingDiscontinuedOperations
        CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents
        Cash
        ifrs-full:CashAndCashEquivalents
        ifrs-full:CashAndBankBalancesAtCentralBanks
        """,
        _STOCK,
        key=True,
    ),
    _metric(
        "short_term_investments",
        "balance",
        """
        ShortTermInvestments
        MarketableSecuritiesCurrent
        AvailableForSaleSecuritiesDebtSecuritiesCurrent
        AvailableForSaleSecuritiesCurrent
        DebtSecuritiesAvailableForSaleExcludingAccruedInterestCurrent
        DebtSecuritiesCurrent
        """,
        _STOCK,
    ),
    _metric(
        "receivables",
        "balance",
        """
        AccountsReceivableNetCurrent >ReceivablesNetCurrent/3
            >AccountsAndOtherReceivablesNetCurrent/3 >AccountsNotesAndLoansReceivableNetCurrent/3
        ReceivablesNetCurrent
        AccountsNotesAndLoansReceivableNetCurrent
        AccountsAndOtherReceivablesNetCurrent
        AccountsReceivableNet
        AccountsAndNotesReceivableNet
        ifrs-full:TradeAndOtherCurrentReceivables
        ifrs-full:CurrentTradeReceivables
        ifrs-full:TradeAndOtherReceivables
        """,
        _STOCK,
    ),
    _metric(
        "inventory",
        "balance",
        """
        InventoryNet
        InventoryNetOfAllowancesCustomerAdvancesAndProgressBillings
        InventoryFinishedGoodsNetOfReserves
        ifrs-full:Inventories
        ifrs-full:InventoriesTotal
        """,
        _STOCK,
    ),
    _metric(
        "current_assets",
        "balance",
        """
        AssetsCurrent
        ifrs-full:CurrentAssets
        """,
        _STOCK,
    ),
    _metric(
        "property_plant_equipment",
        "balance",
        """
        PropertyPlantAndEquipmentNet >PublicUtilitiesPropertyPlantAndEquipmentNet
            >RealEstateInvestmentPropertyNet
        PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization
        PublicUtilitiesPropertyPlantAndEquipmentNet
        RealEstateInvestmentPropertyNet !premiums_earned
        PropertyPlantAndEquipmentNet
        ifrs-full:PropertyPlantAndEquipment
        ifrs-full:PropertyPlantAndEquipmentIncludingRightofuseAssets
        """,
        _STOCK,
    ),
    _metric(
        "goodwill",
        "balance",
        """
        Goodwill
        ifrs-full:Goodwill
        """,
        _STOCK,
    ),
    _metric(
        "intangible_assets",
        "balance",
        """
        IntangibleAssetsNetExcludingGoodwill
        FiniteLivedIntangibleAssetsNet
        ifrs-full:IntangibleAssetsOtherThanGoodwill
        """,
        _STOCK,
    ),
    _metric(
        "total_assets",
        "balance",
        """
        Assets
        ifrs-full:Assets
        """,
        _STOCK,
        key=True,
    ),
    _metric(
        "accounts_payable",
        "balance",
        """
        AccountsPayableCurrent
        AccountsPayableTradeCurrent
        AccountsPayableAndAccruedLiabilitiesCurrent
        AccountsPayableCurrentAndNoncurrent
        AccountsPayableAndAccruedLiabilitiesCurrentAndNoncurrent
        ifrs-full:TradeAndOtherCurrentPayables
        ifrs-full:TradeAndOtherCurrentPayablesToTradeSuppliers
        """,
        _STOCK,
    ),
    _metric(
        "current_liabilities",
        "balance",
        """
        LiabilitiesCurrent
        ifrs-full:CurrentLiabilities
        """,
        _STOCK,
    ),
    _metric(
        "current_debt",
        "balance",
        f"""
        DebtCurrent
        OtherShortTermBorrowings {_CURRENT_PART}? !ShortTermBorrowings >CommercialPaper
        NotesPayableCurrent {_CURRENT_CONVERTIBLE}? !ShortTermBorrowings !CommercialPaper
            >{_CURRENT_PART}
        ShortTermBorrowings|CommercialPaper|LinesOfCreditCurrent? {_CURRENT_PART}?
            {_CURRENT_CONVERTIBLE}? LoansPayableCurrent?
        ifrs-full:CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings
        ifrs-full:ShorttermBorrowings? ifrs-full:CurrentPortionOfLongtermBorrowings?
        """,
        _STOCK,
        key=True,
    ),
    _metric(
        "long_term_debt",
        "balance",
        """
        LongTermDebtNoncurrent >LongTermDebtAndCapitalLeaseObligations/5
        LongTermDebtAndCapitalLeaseObligations
        LongTermNotesPayable|SeniorLongTermNotes|UnsecuredLongTermDebt?
            ConvertibleDebtNoncurrent|ConvertibleLongTermNotesPayable?
            LongTermLoansPayable|LongTermLoansFromBank? LongTermLineOfCredit? SecuredLongTermDebt?
            OtherLongTermDebtNoncurrent? >LongTermDebt
        LongTermDebt -LongTermDebtCurrent
        LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities
            -LongTermDebtAndCapitalLeaseObligationsCurrent|LongTermDebtCurrent
        LongTermDebt
        LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities
        LongTermNotesAndLoans
        DebtLongtermAndShorttermCombinedAmount
        DebtAndCapitalLeaseObligations
        SeniorNotes !SecuredDebt !UnsecuredDebt !LoansPayable !NotesPayable !ConvertibleNotesPayable
            !LineOfCredit
        NotesAndLoansPayable
        NotesPayable !SecuredDebt !UnsecuredDebt !LoansPayable !SeniorNotes !LineOfCredit
            !LiabilitiesCurrent !Deposits
        ifrs-full:NoncurrentPortionOfNoncurrentBorrowings
        ifrs-full:LongtermBorrowings >ifrs-full:NoncurrentPortionOfNoncurrentBondsIssued
        ifrs-full:NoncurrentPortionOfNoncurrentBondsIssued?
            ifrs-full:NoncurrentPortionOfNoncurrentLoansReceived|ifrs-full:LongtermBorrowings?
        ifrs-full:Borrowings -ifrs-full:ShorttermBorrowings?
        """,
        _STOCK,
        key=True,
    ),
    _metric(
        "total_liabilities",
        "balance",
        f"""
        Liabilities~LiabilitiesAndStockholdersEquity >LiabilitiesCurrent >ifrs-full:Liabilities/2
        ifrs-full:Liabilities~ifrs-full:EquityAndLiabilities >ifrs-full:CurrentLiabilities
        LiabilitiesAndStockholdersEquity
            -StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest~{_AOCI}
            {_REDEEMABLE}
        LiabilitiesAndStockholdersEquity
            -PartnersCapitalIncludingPortionAttributableToNoncontrollingInterest {_REDEEMABLE}
        LiabilitiesAndStockholdersEquity -StockholdersEquity~{_AOCI} -MinorityInterest?
            {_REDEEMABLE}
        LiabilitiesAndStockholdersEquity -PartnersCapital -MinorityInterest? {_REDEEMABLE}
        LiabilitiesAndStockholdersEquity -MembersEquity -MinorityInterest? {_REDEEMABLE}
        ifrs-full:EquityAndLiabilities -ifrs-full:Equity
        """,
        _STOCK,
        key=True,
    ),
    _metric(
        "retained_earnings",
        "balance",
        """
        RetainedEarningsAccumulatedDeficit
        RetainedEarningsUnappropriated
        ifrs-full:RetainedEarnings
        """,
        _STOCK,
    ),
    _metric(
        "shareholders_equity",
        "balance",
        f"""
        StockholdersEquity~{_AOCI}
        StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest~{_AOCI}
        PartnersCapital
        MembersEquity
        ifrs-full:EquityAttributableToOwnersOfParent
        ifrs-full:Equity
        """,
        _STOCK,
        key=True,
    ),
    _metric(
        "shares_outstanding",
        "balance",
        """
        CommonStockSharesOutstanding
        ifrs-full:NumberOfSharesOutstanding
        """,
        _STOCK,
        "shares",
    ),
    _metric(
        "operating_cash_flow",
        "cash_flow",
        """
        NetCashProvidedByUsedInOperatingActivities
        NetCashProvidedByUsedInOperatingActivitiesContinuingOperations
        ifrs-full:CashFlowsFromUsedInOperatingActivities
        ifrs-full:CashFlowsFromUsedInOperatingActivitiesContinuingOperations
        """,
        key=True,
    ),
    _metric(
        "depreciation_amortization",
        "cash_flow",
        f"""
        {_DEPRECIATION} >Depreciation >{_AMORTIZATION}
        Depreciation {_AMORTIZATION}
        Depreciation
        {_DEPRECIATION}
        ifrs-full:AdjustmentsForDepreciationAndAmortisationExpense
        ifrs-full:DepreciationAndAmortisationExpense
        {_IFRS_WITH_IMPAIRMENT}
        ifrs-full:AdjustmentsForDepreciationExpense ifrs-full:AdjustmentsForAmortisationExpense?
        """,
    ),
    _metric(
        "stock_compensation",
        "cash_flow",
        """
        ShareBasedCompensation
        AllocatedShareBasedCompensationExpense
        ifrs-full:AdjustmentsForSharebasedPayments
        """,
    ),
    _metric(
        "capital_expenditure",
        "cash_flow",
        f"""
        PaymentsToAcquirePropertyPlantAndEquipment >{_WELLS}
            >PaymentsToAcquireProductiveAssets/10 >PaymentsForCapitalImprovements/10
        PaymentsToAcquireProductiveAssets >{_WELLS}
            >PaymentsForCapitalImprovements >PaymentsToAcquireOtherPropertyPlantAndEquipment
            >PaymentsForConstructionInProcess
        {_WELLS} PaymentsToAcquireOtherPropertyPlantAndEquipment?
        PaymentsToAcquireOtherPropertyPlantAndEquipment >PaymentsForCapitalImprovements
            >PaymentsForConstructionInProcess
        PaymentsForCapitalImprovements
        PaymentsToAcquireMachineryAndEquipment,PaymentsToAcquireOtherProductiveAssets
            >PaymentsForConstructionInProcess
        PaymentsForConstructionInProcess
        PaymentsForProceedsFromProductiveAssets
        ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities
        {_IFRS_ALL_FIXED_ASSETS}
        """,
        key=True,
    ),
    _metric("free_cash_flow", "cash_flow", "operating_cash_flow -capital_expenditure", key=True),
    _metric(
        "acquisitions",
        "cash_flow",
        f"""
        PaymentsToAcquireBusinessesNetOfCashAcquired
        PaymentsToAcquireBusinessesAndInterestInAffiliates
        PaymentsToAcquireBusinessesGross
        {_IFRS_ACQUISITIONS}
        """,
    ),
    _metric(
        "investing_cash_flow",
        "cash_flow",
        """
        NetCashProvidedByUsedInInvestingActivities
        NetCashProvidedByUsedInInvestingActivitiesContinuingOperations
        ifrs-full:CashFlowsFromUsedInInvestingActivities
        ifrs-full:CashFlowsFromUsedInInvestingActivitiesContinuingOperations
        """,
    ),
    _metric(
        "financing_cash_flow",
        "cash_flow",
        """
        NetCashProvidedByUsedInFinancingActivities
        NetCashProvidedByUsedInFinancingActivitiesContinuingOperations
        ifrs-full:CashFlowsFromUsedInFinancingActivities
        ifrs-full:CashFlowsFromUsedInFinancingActivitiesContinuingOperations
        """,
    ),
    _metric(
        "share_buybacks",
        "cash_flow",
        """
        PaymentsForRepurchaseOfEquity >PaymentsForRepurchaseOfCommonStock
        PaymentsForRepurchaseOfCommonStock
        ifrs-full:PaymentsToAcquireOrRedeemEntitysShares
        """,
        key=True,
    ),
    _metric(
        "dividends_paid",
        "cash_flow",
        """
        PaymentsOfDividends
        PaymentsOfDividendsCommonStock
        PaymentsOfOrdinaryDividends
        DistributionMadeToLimitedPartnerCashDistributionsPaid
        PaymentsOfCapitalDistribution
        ifrs-full:DividendsPaidClassifiedAsFinancingActivities
        ifrs-full:DividendsPaidToEquityHoldersOfParentClassifiedAsFinancingActivities
        """,
        key=True,
    ),
    _metric(
        "debt_issued",
        "cash_flow",
        """
        ProceedsFromIssuanceOfLongTermDebt
        ProceedsFromIssuanceOfDebt
        ProceedsFromDebtMaturingInMoreThanThreeMonths
        ProceedsFromDebtNetOfIssuanceCosts
        ProceedsFromIssuanceOfSeniorLongTermDebt|ProceedsFromIssuanceOfUnsecuredDebt?
            ProceedsFromIssuanceOfSecuredDebt? ProceedsFromConvertibleDebt?
            ProceedsFromNotesPayable? ProceedsFromIssuanceOfOtherLongTermDebt?
        ifrs-full:ProceedsFromBorrowingsClassifiedAsFinancingActivities
        ifrs-full:ProceedsFromNoncurrentBorrowings
        """,
    ),
    _metric(
        "debt_repaid",
        "cash_flow",
        """
        RepaymentsOfLongTermDebt
        RepaymentsOfDebt
        RepaymentsOfDebtMaturingInMoreThanThreeMonths
        RepaymentsOfLongTermDebtAndCapitalSecurities
        RepaymentsOfDebtAndCapitalLeaseObligations
        RepaymentsOfSeniorDebt|RepaymentsOfUnsecuredDebt? RepaymentsOfSecuredDebt?
            RepaymentsOfConvertibleDebt? RepaymentsOfNotesPayable? RepaymentsOfOtherLongTermDebt?
            RepaymentsOfOtherDebt?
        ifrs-full:RepaymentsOfBorrowingsClassifiedAsFinancingActivities
        ifrs-full:RepaymentsOfNoncurrentBorrowings
        """,
    ),
    _metric(
        "net_interest_income",
        ("income", "industry"),
        """
        InterestIncomeExpenseNet~InterestExpense
        InterestIncomeExpenseNonoperatingNet~InterestExpense
        InterestRevenueExpenseNet~InterestExpense
        """,
    ),
    _metric("noninterest_income", "industry", "NoninterestIncome"),
    _metric("noninterest_expense", "industry", "NoninterestExpense"),
    _metric(
        "credit_loss_provision",
        "industry",
        f"""
        ProvisionForLoanLeaseAndOtherLosses
        ProvisionForLoanAndLeaseLosses
        ProvisionForLoanLossesExpensed
        FinancingReceivableExcludingAccruedInterestCreditLossExpenseReversal
        {_IFRS_CREDIT_LOSS}
        """,
    ),
    _metric(
        "loans",
        "industry",
        """
        FinancingReceivableExcludingAccruedInterestAfterAllowanceForCreditLoss
        LoansAndLeasesReceivableNetReportedAmount
        LoansAndLeasesReceivableNetOfDeferredIncome
        NotesReceivableNet >FinancingReceivableBeforeAllowanceForCreditLossAndFee
        FinancingReceivableExcludingAccruedInterestBeforeAllowanceForCreditLoss
            -FinancingReceivableAllowanceForCreditLossExcludingAccruedInterest
        FinancingReceivableBeforeAllowanceForCreditLossAndFee
            -FinancingReceivableAllowanceForCreditLosses
        NotesReceivableNet
        ifrs-full:LoansAndAdvancesToCustomers
        ifrs-full:LoansAndAdvancesToCustomersAtAmortisedCost
        """,
        _STOCK,
    ),
    _metric(
        "deposits",
        "industry",
        """
        Deposits
        ifrs-full:DepositsFromCustomers
        ifrs-full:DepositsFromCustomersAtAmortisedCost
        """,
        _STOCK,
    ),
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

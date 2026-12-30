"""Financial metrics that compare across companies, each traced to the concepts behind it.

Companies tag the same line of a statement with different concepts, and change them over the
years. Each metric lists the concepts that carry it, most specific first; every period uses the
first one the company reported, and the result says which.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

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

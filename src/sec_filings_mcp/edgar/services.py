"""Everything a tool may need, built once per server."""

from sec_filings_mcp.edgar.bulk import BulkData
from sec_filings_mcp.edgar.companies import Companies
from sec_filings_mcp.edgar.filings import Filings
from sec_filings_mcp.edgar.financials import FinancialData
from sec_filings_mcp.edgar.funds import Funds
from sec_filings_mcp.edgar.insider_market import InsiderMarket
from sec_filings_mcp.edgar.institutions import Institutions
from sec_filings_mcp.edgar.ownership import Ownership
from sec_filings_mcp.edgar.pay import ExecutivePay
from sec_filings_mcp.edgar.screening import Screener
from sec_filings_mcp.sec.client import SecClient


class Services:
    """The use cases of this server around one shared SEC client."""

    def __init__(self, client: SecClient) -> None:
        self.client = client
        self.companies = Companies(client)
        self.filings = Filings(client, self.companies)
        self.financials = FinancialData(client, self.companies, self.filings)
        self.ownership = Ownership(client, self.companies, self.filings)
        self.pay = ExecutivePay(self.companies, self.filings, self.financials)
        self.bulk = BulkData(client)
        self.institutions = Institutions(client, self.companies, self.filings, self.bulk)
        self.insider_market = InsiderMarket(self.companies, self.bulk)
        self.funds = Funds(client, self.companies)
        self.screener = Screener(client, self.financials)

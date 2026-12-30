"""Everything a tool may need, built once per server."""

from sec_filings_mcp.edgar.companies import Companies
from sec_filings_mcp.edgar.filings import Filings
from sec_filings_mcp.edgar.financials import FinancialData
from sec_filings_mcp.edgar.screening import Screener
from sec_filings_mcp.sec.client import SecClient


class Services:
    """The use cases of this server around one shared SEC client."""

    def __init__(self, client: SecClient) -> None:
        self.client = client
        self.companies = Companies(client)
        self.filings = Filings(client, self.companies)
        self.financials = FinancialData(client, self.companies, self.filings)
        self.screener = Screener(client, self.financials)

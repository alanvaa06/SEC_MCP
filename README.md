# SEC filings MCP

[![CI](https://github.com/alanvaa06/SEC_MCP/actions/workflows/ci.yml/badge.svg)](https://github.com/alanvaa06/SEC_MCP/actions/workflows/ci.yml)

An [MCP](https://modelcontextprotocol.io) server that lets a language model work with SEC EDGAR:
the text of filings, the financial data inside them, and who owns what. It reads the SEC's own
services, live, and needs no API key.

- **Every figure can be traced.** It comes with its accession number, period, unit, filing date and
  the XBRL concept behind it. What the SEC does not have is returned as missing, never estimated.
- **Point in time.** `as_of` answers with what was public on a day, before later restatements.
- **One history per company.** After a reorganization under a new CIK, the older figures, pay and
  reports still come along, with a note on whose they are.
- **Small answers.** Most take 200 to 2,000 tokens. Long documents are read by section and page.
- **A good citizen.** One limiter keeps every server on the machine under the SEC's limit, and
  filed documents are fetched once.

## Quick start

You need [uv](https://docs.astral.sh/uv/). The SEC asks every client to say who is calling, so
`SEC_USER_AGENT` must hold a name and an email. It is sent to the SEC and nowhere else.

**Claude Code**

```bash
claude mcp add sec-filings -e SEC_USER_AGENT="Jane Doe jane@example.com" -- uvx --from git+https://github.com/alanvaa06/SEC_MCP sec-filings-mcp
```

**Claude Desktop, Cursor and other clients** take this in their MCP configuration:

```json
{
  "mcpServers": {
    "sec-filings": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/alanvaa06/SEC_MCP", "sec-filings-mcp"],
      "env": { "SEC_USER_AGENT": "Jane Doe jane@example.com" }
    }
  }
}
```

Then ask, for example:

- What did Apple's management say drove gross margin in the last 10-K, and do the figures agree?
- Which risk factors did NVIDIA add this year?
- Compare free cash flow margins of the five largest US software companies over 2024.
- Which insiders bought shares of their own company last quarter, outside of a 10b5-1 plan?
- What did Berkshire buy and sell last quarter, and who else holds its largest new position?

## Tools

| Tool | Returns | Source |
| --- | --- | --- |
| `find_company` | CIK, tickers present and past, industry, fiscal year end, latest reports | submissions |
| **filings** | | |
| `list_filings` | One filer's filings since the 1990s, by form, date or 8-K Item | submissions |
| `search_filings` | Filings of any company that contain some words, since 2001 | full-text search |
| `get_filing` | A filing's parties, documents, sections and notes to the financial statements, with their size | filing index |
| `read_filing` | The text of a document, a section or a numbered note, by pages | filing |
| `search_in_filing` | Passages about something, with their section and offset | filing |
| `compare_filings` | Paragraphs added, removed and reworded between two filings | filings |
| **financials** | | |
| `get_financials` | 64 comparable metrics and ratios by year, quarter or trailing year | XBRL company facts |
| `get_concept_history` | Every value reported for one XBRL concept, restatements included | XBRL company facts |
| `get_statement` | A statement or a table of the notes, as the company presents it | XBRL reports |
| `get_breakdown` | Figures by segment, product, region or any other dimension | XBRL instance |
| **ownership** | | |
| `get_insider_activity` | What officers, directors and 10% owners traded or plan to sell | Forms 3, 4, 5, 144 |
| `get_large_owners` | Owners of over 5%, with percentages and whether they seek influence | Schedules 13D, 13G |
| `get_13f_portfolio` | What a manager held at a quarter's end, and what it changed | Form 13F |
| `get_13f_holders` | The institutions that hold a security, and who bought or sold | 13F data sets |
| `get_fund_holdings` | A fund's or ETF's portfolio, exposures, returns and flows | Form N-PORT |
| **governance** | | |
| `get_executive_pay` | Pay of the top executives, CEO pay ratio, pay versus performance | proxy statement |
| **market** | | |
| `screen_companies` | All companies ranked on some metrics, or a list of peers side by side | XBRL frames |
| `rank_insider_trades` | Companies whose insiders bought or sold most in a quarter | insider data sets |
| `get_fails_to_deliver` | Shares of a security sold and not delivered, by day | fails-to-deliver files |

Four prompts put them to work: `company_brief`, `quarter_review`, `insider_check` and
`manager_moves`.

All the tool definitions take about 7,000 tokens of context. `--toolsets filings,financials` loads
only those groups; `find_company` is always there.

### What an answer looks like

`get_financials(company="MSFT", metrics=["revenue"], frequency="quarterly", periods=2,
as_of="2025-08-15")`

```json
{
  "company": {"cik": "0000789019", "name": "MICROSOFT CORP", "tickers": ["MSFT"]},
  "currency": "USD",
  "periods": {
    "columns": ["period", "end", "accession", "form", "filed"],
    "rows": [
      ["Q4 FY2025", "2025-06-30", "0000950170-25-100235", "10-K", "2025-07-30"],
      ["Q3 FY2025", "2025-03-31", "0000950170-25-061046", "10-Q", "2025-04-30"]
    ]
  },
  "values": {
    "columns": ["metric", "unit", "Q4 FY2025", "Q3 FY2025"],
    "rows": [["revenue", "USD", 76441000000, 70066000000]]
  },
  "concepts": {"revenue": "RevenueFromContractWithCustomerExcludingAssessedTax"},
  "differences": {
    "columns": ["metric", "period", "why"],
    "rows": [["revenue", "Q4 FY2025", "computed: year to date minus the year to date a quarter earlier"]]
  }
}
```

Companies do not report a fourth quarter by itself, so it is computed, and the answer says so.

## Run it as a web server

For several people or for remote clients, the same tools are served over Streamable HTTP at `/mcp`.
Beyond localhost the server refuses to start without authentication.

```bash
docker build -t sec-filings-mcp https://github.com/alanvaa06/SEC_MCP.git
```

```bash
export SEC_MCP_AUTH_TOKEN="$(openssl rand -hex 32)" && echo "$SEC_MCP_AUTH_TOKEN"
```

```bash
docker run -p 8000:8000 -v sec-cache:/cache -e SEC_USER_AGENT="Jane Doe jane@example.com" -e SEC_MCP_AUTH_TOKEN sec-filings-mcp
```

Clients send the token as `Authorization: Bearer ...`. Instead of a shared token, the server can
check signed tokens (JWT) from your identity provider with the three `SEC_MCP_JWT_` variables.

Put a proxy that terminates TLS in front of it and add `--public-url https://sec.example.com` at the
end of the command. That also turns on the check of the `Host` and `Origin` headers, and with signed
tokens tells clients where to sign in. `/health` answers without a token. The server keeps no
sessions, so several instances can share the load, but the SEC's limit covers all of them together:
divide `SEC_MCP_REQUESTS_PER_SECOND` among machines.

## Settings

| Variable | Meaning |
| --- | --- |
| `SEC_USER_AGENT` | **Required.** Your name and email, sent to the SEC with each request |
| `SEC_MCP_CACHE_DIR` | Where responses are kept. Default: `~/.cache/sec-filings-mcp` |
| `SEC_MCP_CACHE_MAX_MB` | Most disk space for responses, and as much again for bulk files. Default: 2000 |
| `SEC_MCP_REQUESTS_PER_SECOND` | Default: 8. The SEC allows 10 |
| `SEC_MCP_AUTH_TOKEN` | HTTP: the shared secret, at least 32 characters |
| `SEC_MCP_JWT_JWKS_URL`, `_ISSUER`, `_AUDIENCE` | HTTP: how to check signed tokens |

`sec-filings-mcp --help` lists the options of the command: transport, address, toolsets, log level.

## What to know about the data

- **XBRL** starts in 2009 for large companies and 2011 for the rest. Before that there is text only.
  Figures are as each company tagged them, mistakes included.
- **Metrics** map several XBRL concepts to one name. `concepts` says which was used, and
  `get_statement` shows the company's own presentation.
- **`screen_companies`** covers companies that report under US GAAP. For those under IFRS the SEC
  has had no market-wide tables since 2021: name them in `companies` to include them.
- **13F** covers US-listed long positions of managers with over $100 million, up to 45 days late.
  It has no short positions and no cash. Portfolios go back to 2013.
- **N-PORT** is public for the last month of each fiscal quarter, about 60 days later.
- **Insider prices and Form 144 values** are typed by hand. The server flags those far from other
  trades of the same weeks, and purchases that were not made on the market.
- **Notes to the financial statements** can be read by number in most reports. A few foreign ones
  number them in ways that are not recognized: search those by words.
- **`rank_insider_trades` and `get_13f_holders`** use files the SEC publishes after the quarter. The
  first question about a quarter downloads one (10 to 110 MB); later ones are answered from disk.
- Prices, estimates and news are not in EDGAR, and not here.
- The text of filings was written by their filers. The server returns it as data and tells the model
  so; treat it as you would any web page.

This project is not affiliated with the SEC, and nothing it returns is investment advice.

## Development

```bash
git clone https://github.com/alanvaa06/SEC_MCP.git && cd SEC_MCP && uv sync
```

```bash
uv run pytest -n auto
```

The tests replay real SEC responses and need no network. [CONTRIBUTING.md](CONTRIBUTING.md) explains
the code and how to add to it, and [docs/references/edgar.md](docs/references/edgar.md) collects
what we learned about the SEC's data.

[MIT](LICENSE)

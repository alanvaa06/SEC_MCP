# What we learned about the SEC's data

Behavior seen in live responses in December 2026, most of it documented nowhere. Official pages:
[EDGAR APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces),
[access rules](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data).

## Access

- `www`, `data` and `efts` accept a declared `User-Agent`; `www` answers 403 without one. The limit
  of 10 requests a second is per user, not per host or process.
- 403 is not always about the rate: a malformed Archives path gives it too. A wrong CIK in a path
  gives 404, so a filing's URL needs its CIK and its accession number.
- `company_tickers_exchange.json` has CIK, name, ticker and exchange; `company_tickers_mf.json` has
  the CIK, series, class and ticker of funds. The first ones listed are the largest companies.

## Filings

- `submissions/CIK….json`: `recent` holds up to 1,000 filings and `filings.files` names the rest.
  `acceptanceDateTime` is UTC, while the header of the filing is US Eastern.
- `-index.htm` pages exist since 1995 (`-index.html` for some old ones). `-index-headers.html` does
  not exist for older filings. The CDN sometimes serves an Atom feed under `-index.htm`.
- Documents of the 1990s exist only inside the `.txt` submission. Some filings of about 2001 list
  files that exist only there as well.
- Most HTML documents start with an SGML header (`<DOCUMENT><TYPE>…<TEXT>`) that is not theirs.
- A company that reorganizes gets a new CIK, and an 8-K12B marks the change. The history stays under
  the old one.
- The "period" of a proxy statement is the date of the meeting.
- `browse-edgar?action=getcompany&SIC=…&type=10-K&output=atom` lists an industry, 100 at a time. It
  also takes a fund's series ID as `CIK`.

## Full-text search (efts)

- Covers filings since 2001, exhibits included. Results stop at 10,000; past that the answer is
  HTTP 200 with an error in the body.
- About 4 in 10 new queries fail with a 500 and work when repeated.
- Its cache ignores some parameters (`items`, `sics`), and can answer one query with the results of
  another. The answer echoes the query, so compare it. Changing `locationType` avoids the cache.
- Words are joined by AND. `OR`, `-word`, `NOT word`, `word*` and "phrases" work; a literal `AND` is
  searched as a word. An accession number as the query finds its filing.
- `keysTyped` suggests filers of every kind: companies, managers and people. Punctuation breaks it.

## XBRL

- `companyfacts`: `fy` and `fp` describe the filing, not the value. Apple's 10-K for 2025 tags three
  different years as `fy: 2025`. Key on `start` and `end`.
- Rows of the third quarter mix three and nine months. No row holds a fourth quarter alone, and cash
  flows are reported from the start of the fiscal year in every quarter.
- It leaves out custom concepts and everything with a dimension, which the instance document has. It
  gives 404 for people. It can miss a company's latest reports for months.
- It also holds facts from proxies (`ecd`, and `NetIncomeLoss` without its scale) and from fee
  exhibits (`ffd`).
- `frames` holds one value per company for a calendar period: quarters and years only, no six or nine
  months. It has the last filing that reported the period, which is often the next year's. It gives
  404 when nobody reported the concept.
- Foreign companies use `ifrs-full`, sometimes in two currencies. Those that file 20-F tag annual
  reports only.
- `FilingSummary.xml` numbers the reports, and the numbers change from filing to filing. Its
  `MenuCategory` is absent before about 2014. The `R` files are `.xml` before 2011.

## Owners

- **Form 13F**: values are in thousands of dollars if filed before 2023-01-03 and in dollars since,
  whatever quarter they are about. A few managers still file thousands. An amendment either replaces
  the report (`RESTATEMENT`) or adds to it (`NEW HOLDINGS`). A 13F-NT holds no positions and names
  who reports them. Tables are structured since mid-2013. A table can be empty because the positions
  are confidential.
- **13F data sets**: one ZIP per three months of *filing* dates, such as
  `01sep2026-30nov2026_form13f.zip`; `2023q4_form13f.zip` and the like before 2024.
- **Schedules 13D and 13G**: XML as `SCHEDULE 13D/13G` since December 2024; text or HTML as
  `SC 13D/13G` before. A company sometimes files them for its own executives.
- **Forms 3, 4, 5 and 144**: the XML is `primaryDocument` without its `xsl…/` folder. Prices are
  typed by hand: totals entered as a price are common. Insiders of foreign issuers report since 2026.
- **Insider data sets**: quarterly since 2006. A 4/A repeats the trades of the form it amends.
- **N-PORT**: public since 2019. The third of the three monthly returns is the latest.

## Pay

- The summary compensation table includes stock and options since fiscal 2006 only. Its layout is
  free: see `tests/scenarios.py` for seven kinds. Some small companies print thousands without saying
  so.
- Pay versus performance is tagged (`ecd`) since 2023.

## Fails to deliver

- Two files a month since July 2009, quarterly ones back to 2004. Before September 2008 only balances
  over 10,000 shares are listed, and 2004 has no prices.
- The quantity is the balance still open, not new fails. The price is the close of the day before. A
  day without fails has no row. Names are cut at 30 characters.
- They are the only public SEC files that pair tickers with CUSIPs, and give a price for nearly every
  security: enough to see a stock split, which no SEC file lists.
- Files that are uploaded again get a `_0` at the end of their name.

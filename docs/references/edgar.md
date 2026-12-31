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
- Those lists hold today's tickers only. The one of a company that was acquired, delisted or renamed
  can be found with full-text search: see below. Press releases quote it as `(NYSE: X)`, which tells
  whose it was when several companies turn up.

## Filings

- `submissions/CIK….json`: `recent` holds up to 1,000 filings and `filings.files` names the rest.
  `acceptanceDateTime` is UTC, while the header of the filing is US Eastern.
- `-index.htm` pages exist since 1995 (`-index.html` for some old ones). `-index-headers.html` does
  not exist for older filings. The CDN sometimes serves an Atom feed under `-index.htm`.
- Documents of the 1990s exist only inside the `.txt` submission. Some filings of about 2001 list
  files that exist only there as well.
- Most HTML documents start with an SGML header (`<DOCUMENT><TYPE>…<TEXT>`) that is not theirs.
- A company that reorganizes gets a new CIK, and an 8-K12B marks the change. The history stays under
  the old one, which the notice does not name in a field. The new filer's first report compares with
  a balance sheet that the old one published: the same total assets, in `frames`, tell which it was.
  The name may mislead: the new Six Flags goes on with the accounts of Cedar Fair.
- The new filer may have reported before, as a shell with zeros or already with the real accounts.
- In a folder's address any CIK works, only the accession number counts.
- The "period" of a proxy statement is the date of the meeting.
- `browse-edgar?action=getcompany&SIC=…&type=10-K&output=atom` lists an industry, 100 at a time. It
  also takes a fund's series ID as `CIK`.
- 8-K Items were numbered `1` to `12` until August 2004.
- SEC comment letters are PDFs with a `TEXT-EXTRACT` file next to them.
- A fiscal year change leaves a transition period in a 10-KT or a 10-QT, at times only in a longer
  10-Q.
- One 10-K or 10-Q may serve a parent and its subsidiaries (utilities, airlines, a REIT and its
  partnership). The filing index lists them all as "Filer", under their own CIKs.
- The index page of an EFFECT form has an "Effectiveness Date" and no "Filing Date". Some form names
  have no description at all.
- A utility's history also lists the 10-K of the bond issuers it set up, filed weeks after its own
  for the same period, with a cover page as its only XBRL.

### Sections

- The table of contents gives the sections, when it has links. Some companies have a cross-reference
  index instead ("Item 7 … Pages 40-65"), or contents in two columns.
- Statements may come after the last Item, in an exhibit (EX-13) or in both; MD&A too. In a 20-F the
  annual report is EX-15, and EX-13 is a certificate of a page. A 40-F is a cover: its statements
  and MD&A are EX-1, EX-2 or EX-99 exhibits.
- Items 10 to 14 of a 10-K are mostly left to the DEF 14A, filed up to 120 days after the year ends.
- Filings by the agent 0001047469 end with a "QuickLinks" list that repeats every heading.
- A prospectus may hold two sets of notes, those of the year and those of the quarters after it.
- 10-Q headings may leave out "Part I", and its Items may come out of order.
- Notes to the financial statements are numbered in many ways: "Note 1 –", "1.", "(1)", "NOTE A.".
  Letters mostly divide note 1, and number the notes only where nothing else does. Page heads repeat
  "Notes to … Statements". The number of a subject changes from year to year.
- Executive pay: Item 6 of a 20-F, often as a reference to an exhibit. Companies that file 40-F put
  it in the meeting circular, an EX-99 of a 6-K.

## Full-text search (efts)

- Covers filings since 2001, exhibits included. Results stop at 10,000; past that the answer is
  HTTP 200 with an error in the body.
- About 4 in 10 new queries fail with a 500 and work when repeated.
- Its cache ignores some parameters (`items`, `sics`), and can answer one query with the results of
  another. The answer echoes the query, so compare it. Changing `locationType` avoids the cache.
- Words are joined by AND. `OR`, `-word`, `NOT word`, `word*` and "phrases" work; a literal `AND` is
  searched as a word. An accession number as the query finds its filing.
- `forms=10-K/A` only works alone: mixed with plain forms it asks for both at once.
- Straight and curly apostrophes are different characters to it.
- `aggregations.entity_filter` counts the matches by filer, for the whole result and not the page.
  Its labels have the last ticker of many filers, `Walgreens Boots Alliance, Inc.  (WBA)  (CIK …)`,
  and searching `"TWTR" "trading symbol"` puts the company that had the ticker first. A buyer's
  filings can outnumber those of the company it bought.
- `keysTyped` suggests filers of every kind: companies, managers and people. Punctuation breaks it.

## XBRL

- A split is seen in share counts that a later report restates. Some companies restate none: Carvana
  gives its counts by class, which `companyfacts` leaves out. The tagged ratio then tells, though it
  is written either way up (`5` or `0.2` for 5-for-1), and at times with the counts unchanged.
- `companyfacts`: `fy` and `fp` describe the filing, not the value. Apple's 10-K for 2025 tags three
  different years as `fy: 2025`. Key on `start` and `end`.
- Rows of the third quarter mix three and nine months. No row holds a fourth quarter alone, and cash
  flows are reported from the start of the fiscal year in every quarter.
- It leaves out custom concepts and everything with a dimension, which the instance document has. It
  gives 404 for people. It can miss a company's latest reports for months.
- It also holds facts from proxies (`ecd`, and `NetIncomeLoss` without its scale) and from fee
  exhibits (`ffd`).
- `frames` holds one value per company for a calendar period: quarters and years only, no six or
  nine months. It has the last filing that reported the period, which is often the next year's. It
  gives 404 when nobody reported the concept.
- Foreign companies use `ifrs-full`, sometimes in two currencies. Those that file 20-F tag annual
  reports only.
- `FilingSummary.xml` numbers the reports, and the numbers change from filing to filing. Its
  `MenuCategory` is absent before about 2014. The `R` files are `.xml` before 2011.
- About 2% of listed companies have a recent annual or quarterly report without any XBRL. The
  submissions say which: `isXBRL`.

### Joint reports

- Facts without a dimension belong to the main company. Those of the others carry a member, most
  often on `dei:LegalEntityAxis`; the cover's `dei:EntityCentralIndexKey` tells whose it is, though
  some covers leave a company out.
- `companyfacts` and `frames` file the report under *one* of its CIKs, any of them, and always with
  the main company's figures. So a subsidiary's page can show its parent's assets as its own.
- Some main companies mark even their own facts, and then `companyfacts` lacks their balance sheet.

### Which concept is the total

Companies tag the same line with different concepts, and at times a part with the concept of the
total. Seen in many large companies, and handled in `parse/metrics.py`:

- **Costs in two lines**, `CostOfGoodsSold` and `CostOfServices`, with no total. Common until 2017.
- **Cash of banks** is `CashCashEquivalentsRestrictedCash…` since 2018. `CashAndDueFromBanks` is
  only the first line of the balance sheet.
- **Capital expenditure**: `PaymentsToAcquirePropertyPlantAndEquipment` can be a side line next to
  `PaymentsToAcquireProductiveAssets`; oil companies tag drilling apart.
- **Revenue**: the 2018 standard replaced `SalesRevenueNet` with `RevenueFromContract…`, which
  leaves out leases, interest and insurance. `Revenues` is the total for most, and a side line for
  some.
- **Equity statement columns** without their member: `StockholdersEquity` with the amount of
  accumulated other comprehensive income.
- **`LongTermDebtNoncurrent` and `Liabilities`** can be a detail of a note.

### Amounts to be careful with

- After a sale or spin-off a later 10-K restates whole years, never the quarters. A fourth quarter
  must be computed from the total that was reported when its quarters were.
- A restated year may come under another concept (NN Inc., Xerox, the New York Times). The value
  under the old one then stays as it was, and looks like the latest.
- An 8-K can hold the tagged accounts of a company that was bought: Valaris filed Rowan's, Pinnacle
  those of Synovus. Total assets that a later report contradicts give it away. An 8-K may also
  restate the company's own accounts, and there later reports agree.
- Later reports often give an amount in thousands or millions that was exact before.
- A 10-Q has no column for a whole year: what it tags for one is a mention in a note, often rounded,
  or a quarter with wrong dates.
- The same amount comes back with the opposite sign in about 4,300 cases over 2,000 companies. For
  something paid or owed the positive one is right.
- After a split, all that was filed before the first restated report is on the old basis, the last
  10-K included.
- An instance has the same fact several times, exact in a table and rounded in a sentence. The one
  with the most `decimals` is right.
- Utilities and real estate companies tag a small `PropertyPlantAndEquipmentNet` next to the real
  one.
- In 1 to 2% of company-years the share count is in the wrong scale, by 1,000 or a million.
- `NetIncomeLoss` and `ProfitLoss` in `frames` often come from the pay table of a proxy, rounded or
  in the wrong scale.
- `DocumentFiscalYearFocus` can be wrong. Name a fiscal year after its end date and the company's
  own habit.

### Frames

- `CY2025` holds fiscal years that end from 30 June 2025 to 29 June 2026, and `CY2025Q4I` balances
  from about 22 November to 3 February.
- There are none for `ifrs-full` after 2020. Those of `us-gaap` exist in other currencies too.
- A balance at a year end usually cites the last 10-Q that repeats it, not the 10-K.

### Rendered reports (`R2.htm`)

- Figures have the sign that the statement prints, not the one of the fact.
- The heading gives a scale only for the currencies that have one. With "₫ in Millions" the dollar
  columns are whole. It scales other units too: "ft² in Thousands, $ in Millions".
- The unit of a row follows a bar in its label, or ends the name of the column, or is in the heading.
- With several currencies that share the `$` sign, the order of the scales is not that of the
  columns. Only the facts of the filing settle it.
- About 1 in 2,500 headings gives a scale to amounts that are whole. The other statements tell.
- In early 2022 many balance sheets were listed as `Uncategorized`; the long name still says
  `Statement`. Banks call theirs a "Statement of Condition".

## Owners

- **Form 13F**: values are in thousands of dollars if filed before 2023-01-03 and in dollars since,
  whatever quarter they are about. A few managers still file thousands. An amendment either replaces
  the report (`RESTATEMENT`) or adds to it (`NEW HOLDINGS`). A 13F-NT holds no positions and names
  who reports them. Tables are structured since mid-2013. A table can be empty because the positions
  are confidential.
- **13F data sets**: one ZIP per three months of *filing* dates, such as
  `01sep2026-30nov2026_form13f.zip`; `2023q4_form13f.zip` and the like before 2024.
- **Schedules 13D and 13G**: XML as `SCHEDULE 13D/13G` since December 2024; text or HTML as
  `SC 13D/13G` before. A company sometimes files them for its own executives. The covers of the old
  ones are free text, one per person, and the filer that EDGAR names is often not the largest owner
  (Polestar: Volvo filed with 18%, for a group whose head had 82%). "Percent of class represented
  by line 9" is a label, not 9%. Some XML ones have their figures in Item 4 only.
- **CUSIPs change** with reverse splits, some forward ones, mergers, a new state or name, and when an
  ETF moves to another trust: 200 to 450 a quarter. Exxon Mobil and Lam Research changed theirs. The
  fails-to-deliver files show the switch: the same ticker with another CUSIP, days apart. A ticker
  that comes back months later is another company.
- **Forms 3, 4, 5 and 144**: the XML is `primaryDocument` without its `xsl…/` folder. Prices are
  typed by hand: totals entered as a price are common. Insiders of foreign issuers report since
  2026, and filed some 144s before. Codes P and S are not always open-market trades: they cover
  private deals, purchases in an offering, tender offers and savings plans too, and at most a
  footnote says so. Reports may list the trades of a day newest first. An insider may report
  ordinary shares and ADSs side by side.
- Form 144 is on EDGAR in bulk since April 2023.
- **Insider data sets**: quarterly since 2006. A 4/A repeats the trades of the form it amends, and
  the members of a group each report the same ones.
- **N-PORT**: public since 2019. The third of the three monthly returns is the latest. A security
  may take several lines, derivatives are valued at their gain or loss, and amendments of old
  periods arrive after newer reports. A swap has two legs, and which one the fund receives tells
  whether it is long or short. `floatingRtSpread` is at times the whole rate and not the spread.
- The SEC answers 403, not 404, for a bulk file it has not published yet.

## Pay

- The summary compensation table includes stock and options since fiscal 2006 only. Its layout is
  free: see `tests/scenarios.py` for seven kinds. Some small companies print thousands without
  saying so.
- Pay versus performance is tagged (`ecd`) since 2023. When the chief executive changed, the person
  is often missing from the tags or on the wrong amount.
  Co-chief executives share one amount in some filings, and the scale can be wrong.
- Small companies may have the table in the 10-K only, and new ones in the prospectus. In a contested
  election it is in the DEFC14A.
- Raised footnote marks stick to the number before them when the markup is dropped: `858,559³`.
- A dash across a whole year means that the person was not a named officer that year.
- A few proxies place the table word by word as text, with no table in the page.
- Canadian companies that report in Canadian dollars pay in them too, and say so in a note.

## Fails to deliver

- A price can be wrong on the day of a merger (Exxon Mobil at 0.01 on 2026-07-02).
- Two files a month since July 2009, quarterly ones back to 2004. Before September 2008 only
  balances over 10,000 shares are listed, and 2004 has no prices.
- The quantity is the balance still open, not new fails. The price is the close of the day before. A
  day without fails has no row. Names are cut at 30 characters.
- They are the only public SEC files that pair tickers with CUSIPs, and give a price for nearly
  every security: enough to see a stock split, which no SEC file lists. In a forward split the price
  falls and the CUSIP stays. A fall that is not near a whole ratio is a real move (GameStop in 2021).
- Files that are uploaded again get a `_0` at the end of their name.
- Symbols have no dots or dashes. Preferred shares put `PR` before their letter, warrants end in
  `WS`, units in `U` and rights in `RT`, but not all follow that. Classes that trade little seldom
  appear. The CUSIPs of one issuer share their first six characters.

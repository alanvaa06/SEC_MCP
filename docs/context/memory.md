# Project Memory

Architecture decisions and high-relevance facts. One line each, readable.
Format: `# decision: one-sentence rationale`. Dedupe before appending -
never restate a fact that is already here.

<!-- Soft cap ~11k tokens (bytes / 4). Past it: snapshot to
docs/context/archive/memory/<YYYY-MM-DD>.md, then compact in place. -->

## SEC data facts (checked against live responses 2026-12-30)
# Hosts: www, data and efts all return 200 with SEC_USER_AGENT; www returns 403 without one.
# 403 is not always throttling: a malformed Archives path also returns 403; a wrong CIK in the path returns 404. Filing URLs need CIK + accession.
# Full-text search (efts): cold queries fail with intermittent 500s that pass on retry; results are capped at 10,000 (from + 100); past that it returns HTTP 200 with an error body. A 2000 query returned 0 hits, a 2001 query returned hits.
# submissions JSON: `recent` holds up to 1,000 filings, older ones are in `filings.files`. acceptanceDateTime is UTC; the filing header is US Eastern.
# companyfacts `fy`/`fp` describe the filing, not the value: Apple's FY2025 10-K tags three different years as fy=2025. Key on start/end dates.
# companyfacts Q3 rows mix 3-month and 9-month durations; separate them by start/end.
# companyfacts restatements: Apple us-gaap has 431 of 12,581 periods with more than one value (seen: 10-K/A and a stock split). `filed` is a date, so as_of has day precision.
# companyfacts omitted Apple's custom `aapl` concepts, which the R files do include. TSMC reports under ifrs-full, in TWD and USD.
# R file numbers shift between filings: find statements by MenuCategory in FilingSummary.xml.
# 13F scale switches by filing date, not period: Berkshire's 2022-12-31 report, filed 2023-02-14, is already in whole dollars.
# 13F-HR/A is either RESTATEMENT (replaces) or NEW HOLDINGS (adds): Berkshire's 2023-09-30 quarter has one of each.
# 13D/G: 2026 filings are `SCHEDULE 13D/13G` with XML; Apple's Feb 2024 one is `SC 13G/A`, HTML only. Query both names.
# Size: Apple's FY2026 10-K is ~62k tokens of text and Item 1A alone ~22k, so sections need paging. The table of contents repeats every Item heading.

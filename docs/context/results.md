# Results / Build Log

Review notes for completed work. 1-4 lines per entry, list format, readable.

<!-- Soft cap ~6k tokens (bytes / 4). -->
- 2026-12-30: SEC connectivity checked (www, data, efts: 200 with SEC_USER_AGENT); v1 architecture and tools planned.
- 2026-12-31: v1 built: 20 tools and 4 prompts over stdio and Streamable HTTP, own SEC client and parsers. Every tool called through a client on both transports; most answers take 200 to 2,000 tokens, the largest about 5,500.
- 2026-12-31: figures checked over more than 2,000 companies: against rendered statements, with accounting identities, and before and after each change of a metric. Known gaps are filer mistakes that no other figure of the filing reveals.
- 2026-12-31: independent reviews of the code, of the answers as an analyst sees them, and of the protocol. The last two reviews found 28 defects, all fixed. 97 recorded calls give the same answer over stdio and HTTP.
- 2026-12-31: figures of companies that changed their CIK are continuous (Exxon Mobil, Alphabet, Six Flags, Pinnacle). Compared over 295 of them and 120 others before and after: 17 more answer, none fewer.
- 2026-12-31: every document parser runs in linear time. Over 500 real filings the answers stayed the same and took a fifth of the CPU time.
- 2026-12-31: known limits. Notes of a few 20-F (SAP, Santander, Novo Nordisk) are not split; 13D/A without a cover page give no percentages; a handful of proxies have a pay table that stays unread, and the answer says so; some totals of small filers are missing rather than guessed.
- 2026-12-31: README redone with a light and a dark banner (`docs/assets/`), questions matched to tools, a diagram and a coverage table. Banner figures are those of `test_annual_figures_of_apple`; rendered with GitHub's Markdown API.
- 2026-12-31: `check_figures` built. An analyst review over 42 companies and a code review found its main defects, all fixed or listed below. Over 113 companies, 87,000 figures as they stood on the day of their report come out as match or restated today, but for 12 mismatches and 35 that are no longer computed.
- 2026-12-31: trailing years and fourth quarters no longer mix figures from before and after a restatement. Compared over 1,017 companies: annual figures are the same, trailing years that contradict their quarters fell from 7,208 to 4,498 of 240,000, and 0.7% of trailing figures are now missing with a reason (580 of them agreed with their quarters).
- 2026-12-31: known limits of `check_figures`. A line that a company tags with its own concept, or defines otherwise than the metric (depreciation of Microsoft, provision of Bank of America), is a mismatch without a cause; a version between the first and the last is a mismatch that names its filing.

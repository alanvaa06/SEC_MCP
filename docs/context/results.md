# Results / Build Log

Review notes for completed work. 1-4 lines per entry, list format, readable.

<!-- Soft cap ~6k tokens (bytes / 4). -->
- 2026-12-30: SEC connectivity checked (www, data, efts: 200 with SEC_USER_AGENT); v1 architecture and tools planned.
- 2026-12-31: v1 built: 20 tools and 4 prompts over stdio and Streamable HTTP, own SEC client and parsers. Every tool called through a client on both transports; most answers take 200 to 2,000 tokens, the largest about 4,000.
- 2026-12-31: figures checked over more than 2,000 companies: against rendered statements, with accounting identities, and before and after each change of a metric. Known gaps are filer mistakes that no other figure of the filing reveals.
- 2026-12-31: three independent reviews (code, analyst, protocol) found 28 defects of weight, all fixed with a test each. 93 recorded calls give the same answer over stdio and HTTP.
- 2026-12-31: known limits. Notes of a few 20-F (SAP, Santander, Novo Nordisk) are not split; 13D/A without a cover page give no percentages; a handful of proxies have a pay table that stays unread, and the answer says so; some totals of small filers are missing rather than guessed.

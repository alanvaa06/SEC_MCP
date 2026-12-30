# TODO

Open work ONLY - holds `pending` and `in_progress` items. Done items move
to results.md. Format: `- [ ] (pending|in_progress) task - short note`.

<!-- Soft cap ~2.5k tokens (bytes / 4). -->

## Plan v1 - PROPOSED 2026-12-30, awaiting user approval

Layers (`src/sec_mcp/`), each importing only downward:
- `cli.py` - the only place that knows the transport (stdio | http).
- `server.py` - FastMCP instance, lifespan (opens client + cache), `mask_error_details=True`.
- `tools/` - thin: typed inputs, output budget, cursor, `ToolError` with next step.
- `edgar/` - pure parsers and point-in-time logic. No MCP, no network.
- `http/` - the single SEC client: User-Agent, limiter, retries, cache.

Cross-cutting rules:
- Provenance on every figure: accession, form, period start/end, unit, filed date, concept.
- `as_of` keeps versions with filed date <= as_of. Default returns the latest version and flags `restated` when older values differ.
- Missing value = null + reason. Never derive Q4 silently.
- Output budget ~4k tokens per call, opaque cursor for the rest.
- Limiter and cache share one SQLite file, so several stdio processes on one machine share one budget (8 req/s). HTTP v1 = one worker.
- HTTP refuses to bind beyond loopback without auth; host/origin protection on.

Work, in order (each phase ends with tests, lint, types, and a client call on both transports):
- [ ] (pending) P0 skeleton - uv project, `fastmcp==4.2.12` pinned, ruff/mypy/pytest, CLI for both transports, startup failure without SEC_USER_AGENT.
- [ ] (pending) P0 SEC client - limiter, retries, cache by accession, fixture recorder that strips the User-Agent.
- [ ] (pending) P1 `find_company` - name/ticker/CIK -> CIK, tickers, SIC, fiscal year end.
- [ ] (pending) P1 `list_filings` - by CIK, forms, dates, as_of; follows the older submissions files.
- [ ] (pending) P1 `get_concept_history` - XBRL series for 1-5 concepts, annual/quarter/ytd/instant, as_of, restatement flag; near-match concepts on a miss.
- [ ] (pending) P1 `read_filing` - no section: outline with sizes; with section: paged text. 10-K, 10-Q, 8-K.
- [ ] (pending) P1 gate - section extraction on ~30 filings (varied filers, 2005-2026). Under 90% correct -> reconsider edgartools for this parser only.
- [ ] (pending) P2 `search_filing_text` - full-text search, 2001 onward.
- [ ] (pending) P2 `get_statement` - statement as filed, incl. custom concepts, located through FilingSummary.xml.
- [ ] (pending) P3 `get_insider_trades` - Forms 3/4/5 by issuer or owner; transaction code, 10b5-1 flag, footnotes.
- [ ] (pending) P3 `get_13f_holdings` - by manager and quarter; merges amendments by type, normalizes scale by filing date.
- [ ] (pending) P3 `get_major_holders` - 13D/G by issuer; structured XML only, older ones returned as a link.

Not in v1: "who holds stock X" across all 13F filers (needs the bulk quarterly datasets), cross-company screening, 10-K diffing.

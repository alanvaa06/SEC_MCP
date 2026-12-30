# Project Memory

Architecture decisions and high-relevance facts. One line each, readable.
Format: `# decision: one-sentence rationale`. Dedupe before appending -
never restate a fact that is already here.

<!-- Soft cap ~11k tokens (bytes / 4). Past it: snapshot to
docs/context/archive/memory/<YYYY-MM-DD>.md, then compact in place. -->

## SEC data
# facts about endpoints and forms: they live in `docs/references/edgar.md`; add new ones there, not here.

## Architecture (2026-12-30)
# own client and parsers: no third-party EDGAR library, so that every figure's origin, version and unit is under our control.
# layers import downward only: `cli` (transport) -> `server` -> `tools/` -> `edgar/` (use cases) -> `parse/` (pure) and `sec/` (network).
# one rate limiter per machine, in SQLite: the SEC's limit covers all processes, and each stdio client starts its own server.
# responses cached in SQLite by URL, filed documents for good; bulk ZIPs on disk, evicted by size and last use.
# bulk 13F files are scanned inside the ZIP, with no index: about 2 s a question, against minutes and gigabytes to build one.
# HTTP is stateless and needs auth beyond localhost: a shared token, or JWT with a mandatory audience.
# wide lists are `{columns, rows}`: about half the tokens of a list of objects.
# text offsets count from the start of the document, also when reading a section, so tools can pass them to each other.
# no tool for structured forms (D, 144, N-CEN...): `read_filing` renders any XML form as an outline.
# toolsets let a client load part of the tools: all 20 definitions take about 7k tokens.

## Judgment calls on data (2026-12-30)
# get_financials picks the first concept of a list that has the period, or the largest among `rivals` that may hold part of a total.
# fourth quarters are the year less nine months, and say so; per-share figures of a fourth quarter are not derived.
# screen_companies refuses to rank cash flows by quarter market-wide: only first fiscal quarters are reported alone. For named peers it computes them.
# trades of one insider, day and security are merged into one row with the average price; filer mistakes are copied and flagged, never corrected.
# net income is left out of pay versus performance: filers tag it with the wrong scale too often.

# TODO

Open work ONLY - holds `pending` and `in_progress` items. Done items move
to results.md. Format: `- [ ] (pending|in_progress) task - short note`.

<!-- Soft cap ~2.5k tokens (bytes / 4). -->

## v1 - approved 2026-12-30: own SEC client and own parsers

Layers (`src/sec_filings_mcp/`), each importing only downward: `cli` (transport) -> `server` ->
`tools/` (typed inputs, output budget) -> `edgar/` (use cases) -> `parse/` (pure) and `sec/` (network).

- [ ] (in_progress) Filing text - outline, sections, paging, passages, comparison.
- [ ] (pending) XBRL - concept history, normalized metrics, as-filed statements, segments, screening.
- [ ] (pending) Ownership - Forms 3/4/5/144, 13F portfolios and holders, 13D/G.
- [ ] (pending) Funds (N-PORT), executive pay, structured XML forms, fails-to-deliver.
- [ ] (pending) Server - stdio, HTTP with auth, prompts, toolsets, health route.
- [ ] (pending) Tests on recorded responses, live tests, CI, Docker, user docs.
- [ ] (pending) End-to-end check of every tool on both transports; independent review; fixes.

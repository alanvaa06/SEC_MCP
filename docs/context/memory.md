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
# bulk 13F files are scanned inside the ZIP, with no index: 2 to 4 s a question, against minutes and gigabytes to build one.
# HTTP is stateless and needs auth beyond localhost: a shared token, or JWT with a mandatory audience.
# wide lists are `{columns, rows}`: about half the tokens of a list of objects.
# text offsets count from the start of the document, also when reading a section, so tools can pass them to each other.
# no tool for structured forms (D, 144, N-CEN...): `read_filing` renders any XML form as an outline.
# scenarios in `tests/scenarios.py` are the one list of calls: they are recorded, replayed, checked for size and run live every week.
# a ticker that no company has today is looked up through the filer counts of full-text search; the answer says "seems" unless EDGAR shows the ticker beside the name.
# notes to the statements are found by the numbering that makes the longest chain in one style, not by a list of heading formats.
# what a short section leaves elsewhere (EX-13, EX-15, 40-F exhibits, the later DEF 14A) is named by `tools/pointers.py`, never fetched unasked: the model decides whether to spend the tokens.
# comparing two texts pairs whole paragraphs first and then their parts, so that a paragraph split in two is no change.
# text parsers must take linear time on any input: filings repeat headings thousands of times, so chains look up what can come before instead of trying everything.
# toolsets let a client load part of the tools: all 21 definitions take about 7.5k tokens.
# what users send is never logged: at debug level FastMCP writes down the arguments of every call, and the MCP libraries write down whole answers for clients of older protocols, so the CLI keeps those loggers at info.

## Financial figures (2026-12-31)
# four modules, one question each: `facts` (what was reported, by version), `fiscal` (which year and quarter is it), `metrics` (which concepts make a metric), `figures` (the value of a period).
# a metric is a list of sources in order of trust, in a small notation explained at the top of `metrics.py`: each line exists because real companies needed it, so change one only with a comparison over many companies.
# the first source that a period has wins, not the first that the company ever had: companies change concepts over the years.
# fourth quarters are the year less nine months, from totals reported at the same time, and say so; per-share figures of a fourth quarter are not derived.
# of the same amount with both signs, the positive one counts for what is paid or owed; for the rest, only a sign three times as frequent.
# a 10-Q never changes a whole year: what it tags for one is a mention in a note.
# company facts lack some reports: up to a few of the newest are read from the filings themselves, and the answer says which.
# joint reports: each company gets the facts of its own member, the main one those without; where they cannot be told apart, an error says so.
# screens rank with frames and confirm the first ones with the companies' own facts, because frames mix proxies, scales and joint reports.
# screen_companies refuses to rank cash flows by quarter market-wide: only first fiscal quarters are reported alone. For named peers it computes them.
# splits come from restated share counts first, and from the tagged ratio only when the counts agree with it: companies tag it either way up and repeat it for years.
# a concept or metric can be asked for in everyday words ("capex", "net sales"): `parse/concept_names.py` matches them to the taxonomies' names, and an error offers the closest ones.
# ties are ordered by CIK, so that the same question has the same answer in every process.
# `as_of` cuts the facts when they are loaded, so that no later step can see what came after.
# scales of a rendered statement are settled with the facts of the same filing when the heading is ambiguous.
# doubts about a figure (`tools/caveats.py`) are warnings next to the value, never a correction of it.
# what is added or subtracted to compute a quarter or a trailing year must be on one basis: each term as it was known when the others were last given. If a restatement came between and left part of them behind, the figure is missing with its reason.
# a split declared without restated share counts is dated by restated earnings per share: Alphabet gave no count of all its classes for years.
# trailing twelve months exist only for sums: an average, or a figure per share, of four quarters is not derived.
# a value that looks a thousand times too small or large is returned as filed, with a warning.

# a company that took another filer's place also gets that one's older figures, pay and reports, with a warning. It must share its total assets for the same day (`edgar/accounts.py`): a similar name is not enough for figures.
# facts from an 8-K whose total assets later reports contradict are left out: they are of a company that was bought.
# revenue, main costs, pretax income, capex and debt flows follow the last report on a period even if it uses another concept. For other metrics the later concept is too often a narrower one (measured over 900 companies).
# an amount that a later report only rounds is not a restatement, and the exact one is kept.

## Checking figures (2026-12-31)
# a figure to check comes as text, because its written digits say how far it was rounded: 416.2 agrees with 416.161, 416.20 does not. Notations that can be read two ways ("1,5") are refused.
# verdicts compare exact decimals with the value in force; a hint only explains a mismatch and never changes it.
# `restated` compares with what was known on the day of a period's first report, not with the first value of today's concept: companies change the concept when they restate. It needs a later filing that changed a term; two readings of the same reports are not a restatement.
# a hint that another period or concept agrees needs four digits, or three among the nearest periods: with fewer some amount agrees by chance.
# adjusted names, other currencies and dates that end no period are `no_data`, never matched to the nearest thing.
# `tools/provenance.py` says where a figure comes from (concepts, splits, computed quarters) for `get_financials` and `check_figures` alike.

## Ownership and pay (2026-12-30)
# trades of one insider, day and security are merged into one row with the average price; filer mistakes are copied and flagged, never corrected.
# amounts of 13F filers that still use thousands are converted when share prices prove it, with a warning.
# a holding whose CUSIP changed is carried over with the switches seen in the fails-to-deliver files; with an unknown ratio it stays closed plus new, with a warning.
# trades with code P or S that a footnote or a common price shows to be off the market are marked `off_market`.
# the pay table is read from table markup, and from the placed text only when there is none; a newer proxy whose table could not be read is named in a warning, never skipped in silence.
# a swap tells its side from its legs (receives, pays); spreads are left out because filers misuse the field.
# bulk files are cached by their whole address: the SEC uploads corrected ones under another name.
# net income is left out of pay versus performance: filers tag it with the wrong scale too often.

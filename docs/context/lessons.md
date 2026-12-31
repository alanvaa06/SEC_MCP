# Lessons

Mistakes turned into rules. Append after every correction. One line each,
list format. Before a fix, grep this file for the area - you may have hit
it before.

<!-- Soft cap ~7k tokens (bytes / 4). -->
- Test loops over text with tiny inputs and widths: passage search never ended when the width was below its margins, and only a unit test showed it.
- When an endpoint covers part of the market, check how many companies it has before ranking: quarterly cash flows ranked 461 of 5,000 without a word.
- Do not call an outlier a filer's mistake before ruling out a split or a real move: compare with trades of the same weeks only.
- An empty result needs a reason (what exists instead, or which dates are covered); a bare empty list makes the model guess.
- Recorder filters by file name also match pages with the same prefix: check the extension too.
- Metrics: a rule that fixes one company breaks others. Compare every period of over a thousand companies before and after, and read the differences against the filings.
- Metrics: check whole histories, not recent years; costs in two lines were everywhere until 2017 and nowhere after.
- Metrics: accounting identities (assets = liabilities + equity, revenue - cost = gross profit) find wrong concepts that look plausible alone.
- Metrics: preferring an exact amount to a rounded one looked safe and was not: it swapped net income for the one that includes minority interests.
- Lists of reports: count how many real filings lack each statement. Two cases (banks, early 2022) were 1.5% of filings and no single test showed them.
- Joint reports: never trust the CIK under which the SEC files a fact; check whose it is on the cover.
- `SCENARIOS` holds successful calls only: a call that ends in an error belongs in `test_errors_say_what_to_do`.
- When two taxonomies name the same thing, take the one the filing uses more, not the first of a list: one stray tag hid Diageo's sales by country.
- Heuristics on filing text: measure them against a truth from elsewhere (FilingSummary titles, tagged facts) over hundreds of filings, and again after every change.
- Feed every text parser half a megabyte of one repeated heading, paragraph and table row: several took quadratic time. One cost 12 s on a real proxy: a pattern that starts with `[^.]*` tries every position. `tests/test_long_text.py` holds the phrases; add one for each new parser.
- Independent reviewers with their own questions found what thousands of automatic checks had not: ask for them before calling a tool finished.
- A warning that fires on a true fact is worse than none: test it on cases that look alike and are not (a crash against a split).
- Read the whole log of a soak test before saying that nothing failed: the last lines do not show a crash in the middle.
- Sorting a dataclass with an optional field fails as soon as one has it and another has not: give `sorted` a key.
- Facts under a company's CIK are not always about that company (joint reports, 8-Ks with a target's accounts, shells): check with total assets.
- Commit only after the full suite is green: a fixture recorded on another day changed the dates that other tests replay.
- A log test must run at the level a user can choose, with the loggers as the CLI sets them: FastMCP's debug line with every argument stayed unseen while its logger was at info.
- Before saying that a library does not log something, start the real server with `--log-level debug` and search its stderr.
- Test logs over HTTP with a client of an older protocol too: it gets events, which another library logs, so silencing the first logger found was not enough.
- To say what was first reported, read the facts as of that day. The first value under today's concept is not it when the concept changed.

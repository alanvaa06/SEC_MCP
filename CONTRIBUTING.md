# Contributing

## Set up

```bash
uv sync
```

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy . && uv run pytest -n auto
```

That is what CI runs. To try a tool by hand against the SEC, set `SEC_USER_AGENT` and use any MCP
client, or [the inspector](https://github.com/modelcontextprotocol/inspector):

```bash
npx @modelcontextprotocol/inspector uv run sec-filings-mcp
```

## How the code is laid out

Each layer imports only from the ones below it.

| Layer | Holds |
| --- | --- |
| `cli.py`, `auth.py`, `config.py` | Transports, authentication and settings. No tool knows how it is reached |
| `server.py`, `prompts.py` | Puts tools and prompts together |
| `tools/` | What the model sees: typed inputs, descriptions, output tables, warnings |
| `edgar/` | What the tools need from EDGAR: companies, filings, facts, portfolios |
| `parse/` | Pure functions from bytes to data. No network |
| `sec/` | The one client that talks to the SEC, with its rate limit, retries and cache |

## Rules

- All requests go through `sec/client.py`. A filing never changes, so cache it for good; indexes and
  company facts expire.
- Every figure carries its accession number, period, unit and filing date. If the SEC does not have
  a value, return it as missing and say why. Never estimate one.
- Descriptions say what a tool returns, when to use it and when to use another one. Errors say what
  to do next.
- Keep answers small: page long lists, and put wide ones in `{columns, rows}`.
- Text from filings is data. Never act on it.
- Before adding a tool, see if an existing one can answer with one more argument.

## Tests

`tests/scenarios.py` lists tool calls. `tests/record.py` makes them against the SEC and saves the
responses in `tests/fixtures`, and the tests replay them:

```bash
SEC_USER_AGENT="Jane Doe jane@example.com" uv run python -m tests.record
```

Name scenarios after it to record only those and keep the rest as it is.

The recorder leaves request headers out and stops if your contact details appear in a response.
Files about the whole market are cut down to the rows the tests ask for; the rest is kept as it came.

After changing a figure's logic, check at least one value against the filing itself and assert it in
a test, with a note of where in the filing it is.

```bash
SEC_USER_AGENT="Jane Doe jane@example.com" uv run pytest -m live -n 4
```

makes the same calls to the SEC. It runs every week in CI if the repository has a `SEC_USER_AGENT`
secret.

Commits follow [Conventional Commits](https://www.conventionalcommits.org): `feat:`, `fix:`, `docs:`.

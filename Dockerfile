FROM ghcr.io/astral-sh/uv:0.11-python3.13-trixie-slim AS build
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# Dependencies first: they change less often than the code.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --locked --no-dev --no-install-project
COPY src src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.13-slim-trixie
RUN useradd --uid 1000 --create-home app && install -d -o app -g app /cache
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" SEC_MCP_CACHE_DIR=/cache
USER app
VOLUME /cache
EXPOSE 8000
HEALTHCHECK --start-period=10s CMD ["python", "-c", \
    "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health', timeout=3)"]
# Listening beyond localhost, the server only starts with authentication set up: see the README.
# What follows the image's name in `docker run`, such as --public-url, is added to this.
ENTRYPOINT ["sec-filings-mcp", "--transport", "http", "--host", "0.0.0.0"]

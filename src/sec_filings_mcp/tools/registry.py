"""Registering tools the same way everywhere."""

from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any, TypeVar, get_type_hints

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import BaseModel

from sec_filings_mcp.edgar.services import Services
from sec_filings_mcp.errors import SecMcpError

F = TypeVar("F", bound=Callable[..., Awaitable[BaseModel]])

READS_THE_SEC = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=True)


def services(context: Context) -> Services:
    """Return what the server opened when it started."""
    found = context.lifespan_context["services"]
    assert isinstance(found, Services)  # noqa: S101
    return found


class Toolset:
    """A group of tools that can be switched on or off together."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._tools: list[tuple[str, Callable[..., Awaitable[BaseModel]]]] = []

    def tool(self, title: str) -> Callable[[F], F]:
        """Add a function to the set. Its docstring is what the model reads."""

        def add(function: F) -> F:
            self._tools.append((title, function))
            return function

        return add

    def register(self, server: FastMCP[Any]) -> None:
        """Put every tool of the set on a server."""
        for title, function in self._tools:
            result: type[BaseModel] = get_type_hints(function)["return"]
            server.tool(
                _explaining_errors(function),
                title=title,
                annotations=READS_THE_SEC,
                tags={self.name},
                output_schema=_compact(result.model_json_schema(mode="validation")),
            )


def _explaining_errors(
    function: Callable[..., Awaitable[BaseModel]],
) -> Callable[..., Awaitable[BaseModel]]:
    """Pass on the errors written for the model; the server masks any other."""

    @wraps(function)
    async def call(*args: Any, **kwargs: Any) -> BaseModel:
        try:
            return await function(*args, **kwargs)
        except SecMcpError as error:
            raise ToolError(str(error)) from error

    return call


def _compact(schema: Any) -> Any:
    """Drop the parts of a schema that only repeat field names or defaults."""
    if isinstance(schema, dict):
        return {
            key: _compact(value)
            for key, value in schema.items()
            if not (
                key in {"title", "default", "additionalProperties"} and not isinstance(value, dict)
            )
        }
    if isinstance(schema, list):
        return [_compact(item) for item in schema]
    return schema

"""Registering tools the same way everywhere."""

from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any, TypeVar, get_type_hints

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError, ValidationError
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import ToolResult
from mcp_types import CallToolRequestParams, ToolAnnotations
from pydantic import BaseModel
from pydantic import ValidationError as InvalidArguments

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
    """A group of tools defined in one module."""

    def __init__(self) -> None:
        self._tools: list[tuple[str, Callable[..., Awaitable[BaseModel]]]] = []

    def tool(self, title: str) -> Callable[[F], F]:
        """Add a function to the set. Its docstring is what the model reads."""

        def add(function: F) -> F:
            self._tools.append((title, function))
            return function

        return add

    def register(self, server: FastMCP[Any], tag: str) -> None:
        """Put every tool of the set on a server."""
        for title, function in self._tools:
            result: type[BaseModel] = get_type_hints(function)["return"]
            server.tool(
                _explaining_errors(function),
                title=title,
                annotations=READS_THE_SEC,
                tags={tag},
                output_schema=_compact(result.model_json_schema(mode="validation")),
            )


class ArgumentErrors(Middleware):
    """Tells the model which argument to change, and which ones there are."""

    async def on_call_tool(
        self,
        context: MiddlewareContext[CallToolRequestParams],
        call_next: CallNext[CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        """Rewrite the errors of a call that does not fit the tool's arguments."""
        try:
            return await call_next(context)
        except ValidationError as error:
            if not isinstance(error.__cause__, InvalidArguments) or not context.fastmcp_context:
                raise
            name = context.message.name
            tool = await context.fastmcp_context.fastmcp.get_tool(name)
            schema = tool.parameters if tool else {}
            raise ToolError(_what_is_wrong(name, error.__cause__, schema)) from error


def _what_is_wrong(tool: str, error: InvalidArguments, schema: dict[str, Any]) -> str:
    problems, is_misnamed = [], False
    for problem in error.errors(include_url=False):
        argument = ".".join(str(part) for part in problem["loc"])
        if problem["type"] == "unexpected_keyword_argument":
            is_misnamed = True
            problems.append(f"there is no argument `{argument}`")
        elif problem["type"] == "missing_argument":
            is_misnamed = True
            problems.append(f"`{argument}` is required")
        else:
            given = problem["input"]
            # A list or a row may hold figures of the user's own: errors are logged and passed on.
            what = "" if isinstance(given, list | dict) else f", not {str(given)[:60]!r}"
            problems.append(f"`{argument}`: {problem['msg']}{what}")
    message = f"{tool}: {'; '.join(dict.fromkeys(problems))}."
    if not is_misnamed:
        return message
    required = schema.get("required", [])
    names = [
        f"{name} (required)" if name in required else name for name in schema.get("properties", {})
    ]
    return f"{message} Arguments: {', '.join(names)}."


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

"""Errors whose message is written for the model that called the tool.

Every message says what went wrong and what to do next. Anything that is not one of these is a
bug, and the server masks it instead of leaking internals.
"""


class SecMcpError(Exception):
    """Base class: the message is safe to show and tells the caller what to do next."""


class InvalidInputError(SecMcpError):
    """The arguments cannot be used as given."""


class NotFoundError(SecMcpError):
    """The thing asked for does not exist at the SEC, or not in a form this server can read."""


class UpstreamError(SecMcpError):
    """The SEC did not answer, refused, or answered something other than what was asked."""

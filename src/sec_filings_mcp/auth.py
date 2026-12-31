"""Who may call the HTTP server."""

import os
import secrets
from collections.abc import Mapping
from urllib.parse import urlsplit

from fastmcp.server.auth import AccessToken, AuthProvider, JWTVerifier, RemoteAuthProvider
from fastmcp.server.auth import TokenVerifier as BaseVerifier
from pydantic import AnyHttpUrl

from sec_filings_mcp.config import ConfigError

_MIN_TOKEN_LENGTH = 32


class SharedToken(BaseVerifier):
    """Accepts one secret, for a server with one user or one team."""

    def __init__(self, token: str) -> None:
        super().__init__()
        self._token = token.encode()

    async def verify_token(self, token: str) -> AccessToken | None:
        """Compare in constant time, so that response times say nothing about the secret."""
        if not secrets.compare_digest(token.encode(), self._token):
            return None
        return AccessToken(token=token, client_id="shared-token", scopes=[])


def auth_from_env(
    public_url: str | None = None, env: Mapping[str, str] = os.environ
) -> AuthProvider | None:
    """Read the way callers prove who they are, or None if nothing is set up."""
    token = env.get("SEC_MCP_AUTH_TOKEN", "").strip()
    jwks_url, issuer, audience = (
        env.get(f"SEC_MCP_JWT_{name}", "").strip() for name in ("JWKS_URL", "ISSUER", "AUDIENCE")
    )
    if token and (jwks_url or issuer or audience):
        raise ConfigError("Set either SEC_MCP_AUTH_TOKEN or the SEC_MCP_JWT_ variables, not both.")
    if token:
        if len(token) < _MIN_TOKEN_LENGTH or not token.isascii():
            raise ConfigError(
                f"SEC_MCP_AUTH_TOKEN must have at least {_MIN_TOKEN_LENGTH} ASCII characters. "
                "Make one with: openssl rand -hex 32"
            )
        return SharedToken(token)
    if not (jwks_url or issuer or audience):
        return None
    if not (jwks_url and issuer and audience):
        # Without an audience, a token issued for any other service would open this one.
        raise ConfigError(
            "Signed tokens need SEC_MCP_JWT_JWKS_URL, SEC_MCP_JWT_ISSUER and SEC_MCP_JWT_AUDIENCE, "
            "all three."
        )
    for name, url in (("JWKS_URL", jwks_url), ("ISSUER", issuer)):
        if urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
            raise ConfigError(f"SEC_MCP_JWT_{name} must be an https:// address, not {url!r}.")
    verifier = JWTVerifier(
        jwks_uri=jwks_url, issuer=issuer, audience=audience, algorithms=["RS256", "ES256"]
    )
    if public_url is None:
        return verifier
    # Tells clients where to sign in (RFC 9728), which needs the address they see.
    return RemoteAuthProvider(verifier, [AnyHttpUrl(issuer)], base_url=public_url)

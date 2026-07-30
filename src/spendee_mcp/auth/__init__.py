"""Self-hosted OAuth 2.1 authorization server for the HTTP transport.

Nothing here talks to Spendee. This gates *access to this MCP server itself*,
for clients (Claude.ai custom connectors, in particular) that require a
compliant OAuth flow before they will register a remote MCP server at all.
"""

from .oauth import SharedSecretOAuthProvider

__all__ = ["SharedSecretOAuthProvider"]

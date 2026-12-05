"""The MCP server: osaid-review's API as Model Context Protocol tools, at /mcp, for MCP clients
that a person connects with GitHub sign-in.

- mcp.endpoint: the Streamable HTTP endpoint. JSON responses, no sessions and no SSE: every
  request stands alone. Both eras of the protocol: the per-request `_meta` of 2026-07-28, and the
  `initialize` handshake of 2025-03-26 to 2025-11-25 (answered without a session).
- mcp.tools: one tool for each thing the API does, reads and writes, calling the same code
  (api.queries, api.writes). Starting a test takes the confirm step, as on the pages.
- mcp.auth: the OAuth 2.1 authorization server the MCP authorization spec asks for, on the same
  site: metadata (RFC 8414 and RFC 9728), Client ID Metadata Documents and Dynamic Client
  Registration, the authorize endpoint (PKCE S256 only, a consent page, after the usual GitHub
  sign-in and gate), and the token and revocation endpoints. It issues its own tokens
  (tokens.oauth), bound to the MCP endpoint, and never hands out or accepts GitHub's.
"""

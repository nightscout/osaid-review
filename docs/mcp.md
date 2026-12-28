# The MCP server

osaid-review is also a [Model Context Protocol](https://modelcontextprotocol.io) server, so an
MCP client (an AI assistant, an editor) can read pull requests and runs and start tests as the
person who connects it, with exactly their access. The address to give the client is:

```
https://review.osaidprojects.org/mcp
```

The client finds everything else itself. The first time, it opens a browser: the person signs in
with GitHub as on any page, sees what the client asks for on a consent page, and connects it. They
can disconnect it at any time under **Connected apps** on the API tokens page (`/tokens/`).

## Tools

Each tool is something the [API](api.md) does, through the same code, so a tool can do nothing
the API, or the pages, would refuse that person. A refusal is a tool error with the page's own
sentence and the API's `code`.

| Tool | Reads or writes | What |
| --- | --- | --- |
| `list_pull_requests` | reads | Open pull requests, as `GET /api/v1/pulls/`, with who each is assigned to, its filters (`assignee` among them) and pages |
| `get_pull_request` | reads | One, with its description |
| `list_runs`, `get_run` | reads | Test runs, as the Runs page |
| `list_autofills`, `get_autofill` | reads | Your own autofills |
| `list_projects`, `get_project` | reads | Projects, strategies and their form fields, and your access |
| `whoami` | reads | Your login and access per project |
| `preview_test_run` | reads (needs the write scope) | The confirm step: what would run, and a `confirm_token` |
| `start_test_run` | writes | Starts the test the preview described; needs its `confirm_token` |
| `cancel_test_run` | writes (destructive) | Stops one of your own active runs |
| `start_autofill` | writes | Has an agent fill in a strategy's form |
| `refresh_pull_requests` | writes | A list's Refresh |
| `change_assignees` | writes (destructive) | Assigns a pull request on GitHub to more people, or takes people off it, as [`POST /api/v1/pulls/<id>/assignees/`](api.md#changing-assignees) |

Tools are annotated (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) so a
client can ask before calling one that writes, but annotations are hints: the server's checks do
not rely on them.

### Starting a test

A client may call tools without asking anyone, so starting a test keeps the pages' confirm step,
and makes it a step the client cannot skip:

1. `preview_test_run` checks everything the confirm page checks and says what would run,
   including the warning for a pull request from a fork or a first-time contributor. It starts
   nothing, and returns a `confirm_token`.
2. `start_test_run` needs that token, with exactly the same arguments, within 15 minutes. Without
   it, or for other arguments, or from another connection, nothing starts. The token is signed
   and holds no secret; it is bound to the person, the connection and the test.

The start then checks everything again, with the pull request and the person's access read from
GitHub there and then, as the confirm page's Start does. The tool descriptions and the server's
instructions ask the client to show the preview to the person and start only if they agree.

## Connecting: OAuth

The server follows the MCP authorization specification (2026-07-28, and the earlier revisions
clients still use). osaid-review is its own OAuth 2.1 authorization server, on the same site, and
GitHub is how the person signs in.

1. A request to `/mcp` without a token is a 401 whose `WWW-Authenticate` names the resource
   metadata: `/.well-known/oauth-protected-resource/mcp` (RFC 9728). It names the authorization
   server, whose metadata is at `/.well-known/oauth-authorization-server` (RFC 8414).
2. The client identifies itself in one of two ways:
   - **Client ID Metadata Document** (preferred by the spec): its `client_id` is the https address
     of a JSON document describing it, which osaid-review fetches.
   - **Dynamic Client Registration** (RFC 7591), `POST /oauth/register`.
3. The client sends the person to `/oauth/authorize` with PKCE (S256 only) and
   `resource=https://…/mcp` (RFC 8707). They sign in with GitHub if they have not, pass the same
   gate as every page, and see the consent page.
4. The client exchanges the code at `/oauth/token` for an access token and a refresh token.

### Security choices

- **Our own tokens, never GitHub's.** Access tokens (`osm_`) and refresh tokens (`osmr_`) are
  osaid-review's, 32 random bytes each, stored only as SHA-256. No GitHub token is ever given to a
  client or accepted from one (no token passthrough).
- **Audience-bound.** An access token is good only at the `/mcp` it was issued for. A personal API
  token (`osr_`) is not taken at `/mcp`, and an MCP token is not taken under `/api/`. A browser
  session never counts at `/mcp`.
- **Short-lived and rotated.** Access tokens last 1 hour. Refresh tokens last 30 days and rotate on
  every use. A refresh token used again after rotation, or a code used twice, revokes the whole
  connection.
- **Codes.** Used once, within 5 minutes, bound to the client, the redirect URI, the PKCE challenge,
  the resource and the scope.
- **Scopes.** `osaid:read` and `osaid:write` (write includes read). The consent page lets the
  person refuse write; a write tool on a read-only connection is a 403 with
  `error="insufficient_scope"`.
- **Redirect URIs.** https, or http to this computer (`localhost`, 127.0.0.1, [::1]), with no
  fragment, matched exactly (on this computer the port may differ, as native apps pick one). An
  unknown client or an unregistered redirect URI is refused on osaid-review's own page and never
  redirected to. Responses carry `iss` (RFC 9207).
- **Registration is open but bounded:** 60 an hour in all, and 10 an hour from one address (that
  count is kept in the cache, so it is per process unless `CACHE_URL` names a shared one). Only
  public clients (no client secret) may register.
- **Metadata documents** are fetched only when a signed-in person opens the consent page: https
  only, from a public address only (no loopback, private, link-local or reserved address, checked
  before connecting), no redirects, 5 seconds, 32 kB, kept a day.
- **Access, as for a token.** Each request is checked as an [API token](api.md#your-github-access-for-a-token)
  is: the same gate, the same saved access decisions (read again on every housekeeping run),
  and access read through the GitHub App's installation alone.
- **The endpoint.** POST only, JSON responses, no sessions and no server-sent events; an `Origin`
  header that is not this site's is refused.
- **Audit.** Connecting and disconnecting a client are on record, and so is every start, cancel,
  change of assignees, refusal and autofill a connection asks for, with the token (never its secret).

### What GitHub sign-in asks for

Nothing more than before. osaid-review signs people in with its GitHub App (App A), which asks for
no OAuth scopes: the user token carries the App's own permissions, and it is used only for the
access check, kept encrypted for as long as the browser's session (7 days at most), and never kept
for an MCP connection.

## Protocol

Streamable HTTP at `/mcp`, answered in JSON:

- **2026-07-28 (modern).** Every request carries its version in `_meta` and the
  `MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name` headers, which must match the body.
  `server/discover` lists what is supported.
- **2025-03-26 to 2025-11-25 (legacy).** `initialize` is answered with the version asked for, or
  2025-11-25. No session is kept, and each request stands alone.

Methods: `initialize`, `server/discover`, `ping`, `tools/list`, `tools/call`. GET and DELETE are
405; batches are refused.

## Not here

- No resources, prompts, sampling or elicitation: tools only.
- No notifications or streams: nothing changes the tool list at run time.
- Clients with a client secret (confidential clients) cannot register.

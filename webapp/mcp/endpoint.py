"""The MCP endpoint, /mcp: Streamable HTTP, answered in JSON (never SSE), without sessions.

Every request is a POST with one JSON-RPC message, and an MCP access token the gate has already
checked (accounts.middleware, tokens.oauth.find_access): a request gets here only as the token's
person, past the same access check as every page. Both eras of the protocol:

- Modern (2026-07-28): each request carries its version in `_meta`, mirrored in the
  MCP-Protocol-Version header; Mcp-Method (and for tools/call, Mcp-Name) must match the body
  (-32020 HeaderMismatch otherwise), and a version we do not speak is -32022 with the ones we do.
  `server/discover` says what we support.
- Legacy (2025-03-26 to 2025-11-25): `initialize` is answered with the version asked for when we
  know it, else the newest legacy one, and no session id; every later request stands alone too.

GET and DELETE are 405: there is no stream to open and no session to end. An Origin header that
is not this site's is refused (DNS rebinding). Batches are refused, as since 2025-06-18.
"""

import base64
import binascii
import json
from typing import Any

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from osaid_review import timing
from tokens.models import MCP_ACCESS, WRITE
from tokens.oauth import SCOPES_SUPPORTED

from . import tools, where

MODERN = ("2026-07-28",)
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26")
SUPPORTED = MODERN + LEGACY
VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
SERVER_INFO = {"name": "osaid-review", "title": "osaid-review", "version": "0.1.0"}
INSTRUCTIONS = (
    "osaid-review starts and reads agentic tests of open-source automated insulin delivery pull "
    "requests (Trio, Loop, Nocturne). Everything here is done as the signed-in person, with "
    "exactly their access. To start a test: preview_test_run, show the person what it says "
    "(including any warning), and only if they agree, start_test_run with its confirm_token. "
    "Starting a test runs the pull request's code on real machines. change_assignees changes the "
    "pull request on GitHub, which notifies the people added: only when the person asked for it."
)
CAPABILITIES = {"tools": {"listChanged": False}}

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
HEADER_MISMATCH = -32020
UNSUPPORTED_VERSION = -32022
INSUFFICIENT_SCOPE = -32001


def _error(rid, code: int, message: str, status: int = 200, data=None) -> JsonResponse:
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    body = {"jsonrpc": "2.0", "error": error}
    if rid is not None:
        body["id"] = rid
    return JsonResponse(body, status=status)


def _result(rid, result: dict, modern: bool) -> JsonResponse:
    if modern:
        result = {"resultType": "complete", **result}
    return JsonResponse({"jsonrpc": "2.0", "id": rid, "result": result})


def _header(value: str | None) -> str | None:
    """A mirrored header's value, decoded from the =?base64?...?= form when it is in it."""
    if value and value.startswith("=?base64?") and value.endswith("?="):
        try:
            return base64.b64decode(value[9:-2], validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            return None
    return value


def _origin_ok(request: HttpRequest) -> bool:
    given = request.headers.get("Origin")
    return not given or given.rstrip("/") == where.origin(request)


@csrf_exempt
def endpoint(request: HttpRequest) -> HttpResponse:
    if request.method != "POST":
        response = HttpResponse(status=405)
        response["Allow"] = "POST"
        return response
    if not _origin_ok(request):
        return _error(None, INVALID_REQUEST, "This origin may not use this server.", 403)
    token = getattr(request, "api_token", None)
    if token is None or token.kind != MCP_ACCESS:  # the gate lets nothing else in; to be sure
        return _error(None, INVALID_REQUEST, "An MCP access token is needed.", 401)
    try:
        message = json.loads(request.body or b"")
    except (ValueError, UnicodeDecodeError):
        return _error(None, PARSE_ERROR, "The body is not JSON.", 400)
    if isinstance(message, list):
        return _error(None, INVALID_REQUEST, "Batches are not supported.", 400)
    if (
        not isinstance(message, dict)
        or message.get("jsonrpc") != "2.0"
        or not isinstance(message.get("method"), str)
    ):
        return _error(message.get("id") if isinstance(message, dict) else None,
                      INVALID_REQUEST, "Not a JSON-RPC 2.0 request.", 400)  # fmt: skip
    if "id" not in message:  # a notification: nothing to answer
        return HttpResponse(status=202)
    rid, method = message["id"], message["method"]
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _error(rid, INVALID_PARAMS, "params must be an object.", 400)
    timing.note(mcp=_timing_name(method, params))
    meta = params.get("_meta")
    modern = isinstance(meta, dict) and VERSION_KEY in meta
    refused = _check_headers(request, rid, method, params, meta if modern else None)
    if refused is not None:
        return refused
    return _dispatch(request, rid, method, params, modern)


def _check_headers(request, rid, method: str, params: dict, meta: dict | None):
    header = request.headers.get("MCP-Protocol-Version")
    if meta is None:  # legacy: the header, when sent, must be a version we know
        if header in MODERN:
            return _error(
                rid, HEADER_MISMATCH, "A modern request carries its version in _meta.", 400
            )
        if header and header not in SUPPORTED:
            return _unsupported(rid, header)
        return None
    version = meta.get(VERSION_KEY)
    if header != version:
        return _error(rid, HEADER_MISMATCH, "MCP-Protocol-Version does not match _meta.", 400)
    if version not in MODERN:
        return _unsupported(rid, version)
    if _header(request.headers.get("Mcp-Method")) != method:
        return _error(rid, HEADER_MISMATCH, "Mcp-Method does not match the body.", 400)
    if method == "tools/call" and _header(request.headers.get("Mcp-Name")) != params.get("name"):
        return _error(rid, HEADER_MISMATCH, "Mcp-Name does not match the body.", 400)
    return None


def _unsupported(rid, requested) -> JsonResponse:
    return _error(
        rid,
        UNSUPPORTED_VERSION,
        "Unsupported protocol version",
        400,
        {"supported": list(SUPPORTED), "requested": requested},
    )


KNOWN_METHODS = frozenset({"initialize", "server/discover", "ping", "tools/list", "tools/call"})


def _timing_name(method: str, params: dict) -> str:
    """What the request's timing line says it did: names this server knows, never the client's
    own text, so nothing a client sends reaches the log."""
    if method not in KNOWN_METHODS:
        return "other"
    if method != "tools/call":
        return method
    name = params.get("name")
    return f"tools/call {name if name in tools.BY_NAME else 'unknown'}"


def _dispatch(request, rid, method: str, params: dict, modern: bool) -> JsonResponse:
    if method == "initialize" and not modern:
        asked = params.get("protocolVersion")
        return _result(
            rid,
            {
                "protocolVersion": asked if asked in LEGACY else LEGACY[0],
                "capabilities": CAPABILITIES,
                "serverInfo": SERVER_INFO,
                "instructions": INSTRUCTIONS,
            },
            modern=False,
        )
    if method == "server/discover":
        return _result(
            rid,
            {
                "supportedVersions": list(SUPPORTED),
                "capabilities": CAPABILITIES,
                "_meta": {"io.modelcontextprotocol/serverInfo": SERVER_INFO},
                "instructions": INSTRUCTIONS,
            },
            modern,
        )
    if method == "ping":
        return _result(rid, {}, modern)
    if method == "tools/list":
        return _result(rid, {"tools": [tool.definition() for tool in tools.TOOLS]}, modern)
    if method == "tools/call":
        return _call(request, rid, params, modern)
    return _error(rid, METHOD_NOT_FOUND, f"Method not found: {method}", 404 if modern else 200)


def _call(request, rid, params: dict, modern: bool) -> JsonResponse:
    tool = tools.BY_NAME.get(params.get("name"))
    if tool is None:
        return _error(rid, INVALID_PARAMS, f"Unknown tool: {params.get('name')}")
    args = params.get("arguments") or {}
    if not isinstance(args, dict):
        return _error(rid, INVALID_PARAMS, "arguments must be an object.")
    if tool.writes and request.api_token.scope != WRITE:
        return _insufficient_scope(request, rid, tool)
    status, data = tools.run(tool, request, args)
    return _result(rid, _content(status, data), modern)


def _content(status: int, data: Any) -> dict:
    structured = data if isinstance(data, dict) else {"result": data}
    text = structured.get("detail") if status >= 400 else None
    return {
        "content": [{"type": "text", "text": text or json.dumps(data, default=str, indent=1)}],
        "structuredContent": structured,
        "isError": status >= 400,
    }


def _insufficient_scope(request, rid, tool) -> JsonResponse:
    """RFC 6750 3.1 and the MCP spec's step-up: 403, and the scope that would do."""
    response = _error(
        rid,
        INSUFFICIENT_SCOPE,
        f"{tool.name} needs the osaid:write scope: this connection may only read.",
        403,
    )
    response["WWW-Authenticate"] = (
        f'Bearer error="insufficient_scope", scope="{" ".join(SCOPES_SUPPORTED)}", '
        f'resource_metadata="{where.resource_metadata(request)}", '
        'error_description="This connection may only read."'
    )
    return response

"""POST /mcp: MCP over Streamable HTTP, stateless, JSON responses only (spec: tools0/spec/mcp.md)."""

from __future__ import annotations

import hmac
import json
import logging
from typing import Any

from flask import Blueprint, Response, jsonify, request

from auth import zer0
from core import config
from mcp_server import tools

logger = logging.getLogger(__name__)

mcp_bp = Blueprint("mcp", __name__)

KNOWN_VERSIONS = ("2025-06-18", "2025-03-26")
SERVER_INFO = {"name": "chatbot0", "version": "1.0.0"}


def _error(rpc_id: Any, code: int, message: str, status: int = 200):
    body = {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}
    return jsonify(body), status


def _tokens() -> list[bytes]:
    return [t.strip().encode() for t in config.CHATBOT0_MCP_TOKEN.split(",") if t.strip()]


def _authorized() -> bool:
    header = request.headers.get("Authorization", "")
    scheme, _, presented = header.partition(" ")
    if scheme.lower() != "bearer" or not presented.strip():
        return False
    presented_bytes = presented.strip().encode()
    ok = False
    for token in _tokens():  # compare against all, no early exit
        ok |= hmac.compare_digest(presented_bytes, token)
    return ok


def _tool_result(payload: dict[str, Any], is_error: bool = False) -> dict[str, Any]:
    text = json.dumps(payload, default=str)
    result: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": is_error}
    if not is_error:
        result["structuredContent"] = json.loads(text)
    return result


def _identity_refusal(tool: str) -> str | None:
    """Why the caller may not use `tool` (contract A), or None when allowed. Logs sub, tenant, tool and decision,
    never the token."""
    token = request.headers.get("X-Zer0-Identity", "").strip()
    if not token:
        if config.CHATBOT0_REQUIRE_IDENTITY:
            logger.info("[MCP] tool=%s identity=missing decision=refused", tool)
            return "chatbot0 needs to know who is asking: the call has no Zer0 identity (X-Zer0-Identity)."
        logger.info("[MCP] tool=%s identity=none decision=allowed (no identity, legacy)", tool)
        return None
    try:
        claims = zer0.verify_identity(token)
    except zer0.IdentityError as e:
        logger.info("[MCP] tool=%s identity=invalid reason=%r decision=refused", tool, str(e))
        return f"Your Zer0 identity was not accepted: {e}"
    needed = tools.min_role(tool)
    who = f"sub={claims['sub']} tenant={claims['tenant']}"
    role = zer0.best_role(claims["roles"])
    if role is None:
        logger.info("[MCP] tool=%s %s roles=none decision=refused", tool, who)
        return "You don't have access to chatbot0. Ask a Zer0 admin."
    if not zer0.has_role(claims["roles"], needed):
        logger.info("[MCP] tool=%s %s role=%s needed=%s decision=refused", tool, who, role, needed)
        return (
            f"{tool} returns personal data (website leads' contact details and conversations), which needs the "
            f"{needed} role for chatbot0; you have {role}. Ask a Zer0 admin, or use count_leads or "
            "get_chat_activity for numbers."
        )
    logger.info("[MCP] tool=%s %s role=%s decision=allowed", tool, who, role)
    return None


def _call_tool(params: dict[str, Any]) -> dict[str, Any]:
    name = str(params.get("name", ""))
    handler = tools.find_tool(name)
    if handler is None:
        return _tool_result({"error": f"Unknown tool '{params.get('name')}'."}, True)
    refusal = _identity_refusal(name)
    if refusal is not None:
        return _tool_result({"error": refusal}, True)
    arguments = params.get("arguments") or {}
    if not isinstance(arguments, dict):
        return _tool_result({"error": "'arguments' must be an object."}, True)
    try:
        return _tool_result(handler(arguments))
    except tools.ToolError as e:
        return _tool_result({"error": str(e)}, True)
    except Exception:
        logger.exception("[MCP] tool %s failed", params.get("name"))
        return _tool_result({"error": "The tool failed. Try again later."}, True)


@mcp_bp.route("/mcp", methods=["POST"])
def mcp_post():
    if not _authorized():
        resp, _ = _error(None, -32001, "Missing or invalid bearer token.")
        resp.status_code = 401
        resp.headers["WWW-Authenticate"] = "Bearer"
        return resp
    message = request.get_json(silent=True)
    if not isinstance(message, dict):
        return _error(None, -32600, "Send one JSON-RPC 2.0 request object (batches are not supported).", 400)
    rpc_id = message.get("id")
    method = message.get("method")
    params = message.get("params") or {}
    if not isinstance(method, str) or not isinstance(params, dict):
        return _error(rpc_id, -32600, "Invalid request.", 400)
    if "id" not in message:  # a notification
        return Response(status=202)

    if method == "initialize":
        asked = params.get("protocolVersion")
        result: dict[str, Any] = {
            "protocolVersion": asked if asked in KNOWN_VERSIONS else KNOWN_VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": tools.tool_list()}
    elif method == "tools/call":
        result = _call_tool(params)
    else:
        return _error(rpc_id, -32601, f"Method not found: {method}")
    return jsonify({"jsonrpc": "2.0", "id": rpc_id, "result": result})


@mcp_bp.route("/mcp", methods=["GET"])
def mcp_get():
    return Response(status=405, headers={"Allow": "POST"})

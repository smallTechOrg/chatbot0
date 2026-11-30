"""POST /mcp: bearer auth, the JSON-RPC methods, and the four read-only tools (real local database)."""

import json

import pytest

from chat.prompt_store import upsert_prompt
from core import config, db_pool

TOKEN = "test-mcp-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def _token(monkeypatch):
    monkeypatch.setattr(config, "CHATBOT0_MCP_TOKEN", TOKEN)


def rpc(client, method, params=None, headers=AUTH, id=1):
    body = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", json=body, headers=headers)


def call(client, name, arguments=None):
    res = rpc(client, "tools/call", {"name": name, "arguments": arguments or {}})
    assert res.status_code == 200
    return res.get_json()["result"]


# ---------------------------------------------------------------- auth


def test_missing_wrong_and_malformed_tokens_are_401_with_a_jsonrpc_error(client):
    for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": TOKEN}, {"Authorization": "Bearer "}):
        res = rpc(client, "ping", headers=headers)
        assert res.status_code == 401
        assert res.get_json()["error"]["code"] == -32001


def test_disabled_when_no_token_is_configured(client, monkeypatch):
    monkeypatch.setattr(config, "CHATBOT0_MCP_TOKEN", "")
    assert rpc(client, "ping", headers={"Authorization": "Bearer "}).status_code == 401
    assert rpc(client, "ping", headers={"Authorization": "Bearer anything"}).status_code == 401


def test_several_tokens_are_allowed(client, monkeypatch):
    monkeypatch.setattr(config, "CHATBOT0_MCP_TOKEN", "old-one, new-one")
    for token in ("old-one", "new-one"):
        assert rpc(client, "ping", headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_get_is_405(client):
    assert client.get("/mcp").status_code == 405


def test_auth_is_not_bypassed_by_the_legacy_lock_or_cors(client, monkeypatch):
    monkeypatch.setattr(config, "LOCK_LEGACY_API", True)
    assert rpc(client, "ping", headers={"Origin": "https://evil.example"}).status_code == 401


# ---------------------------------------------------------------- protocol


def test_initialize_echoes_known_versions_and_falls_back(client):
    for asked, want in (("2025-03-26", "2025-03-26"), ("2025-06-18", "2025-06-18"), ("1999-01-01", "2025-06-18")):
        result = rpc(client, "initialize", {"protocolVersion": asked}).get_json()["result"]
        assert result["protocolVersion"] == want
        assert result["capabilities"] == {"tools": {}}
        assert result["serverInfo"]["name"] == "chatbot0"


def test_notification_is_202_without_body(client):
    res = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=AUTH)
    assert res.status_code == 202
    assert res.data == b""


def test_ping_unknown_method_and_batches(client):
    assert rpc(client, "ping").get_json()["result"] == {}
    assert rpc(client, "nope").get_json()["error"]["code"] == -32601
    assert client.post("/mcp", json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}], headers=AUTH).status_code == 400


def test_tools_list_declares_read_only_tools_with_schemas(client):
    tools = rpc(client, "tools/list").get_json()["result"]["tools"]
    assert {t["name"] for t in tools} == {
        "list_recent_leads",
        "count_leads",
        "list_prompt_domains",
        "get_domain_prompts",
    }
    for tool in tools:
        assert tool["annotations"] == {"readOnlyHint": True}
        assert tool["inputSchema"]["type"] == "object"
        assert tool["description"]


# ---------------------------------------------------------------- tools


def test_list_recent_leads_is_newest_first_bounded_and_filtered(client, world):
    tenant = world.tenant("Mcp")
    world.lead(tenant["key"], "Older", created_at="2026-01-01T10:00:00+00:00")
    world.lead(tenant["key"], "Newer", created_at="2026-02-01T10:00:00+00:00")
    result = call(client, "list_recent_leads", {"domain": tenant["key"]})
    assert result["isError"] is False
    assert [lead["name"] for lead in result["structuredContent"]["leads"]] == ["Newer", "Older"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    one = call(client, "list_recent_leads", {"domain": tenant["key"], "limit": 1})
    assert [lead["name"] for lead in one["structuredContent"]["leads"]] == ["Newer"]
    ranged = call(client, "list_recent_leads", {"domain": tenant["key"], "since": "2026-01-15"})
    assert [lead["name"] for lead in ranged["structuredContent"]["leads"]] == ["Newer"]
    jan = call(client, "list_recent_leads", {"domain": tenant["key"], "until": "2026-01-01"})
    assert [lead["name"] for lead in jan["structuredContent"]["leads"]] == ["Older"]


def test_count_leads(client, world):
    tenant = world.tenant("McpCount")
    world.lead(tenant["key"], "A", created_at="2026-03-01T10:00:00+00:00")
    world.lead(tenant["key"], "B", created_at="2026-03-02T10:00:00+00:00")
    data = call(client, "count_leads", {"domain": tenant["key"]})["structuredContent"]
    assert data["total"] == 2
    assert data["by_domain"] == {tenant["key"]: 2}
    assert data["by_status"] == {"OPEN": 2}
    assert data["by_day"] == {"2026-03-02": 1, "2026-03-01": 1}


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("list_recent_leads", {"limit": 0}),
        ("list_recent_leads", {"limit": 51}),
        ("list_recent_leads", {"since": "yesterday"}),
        ("count_leads", {"until": "2026-13-01"}),
        ("get_domain_prompts", {}),
        ("get_domain_prompts", {"domain": "NO_SUCH_DOMAIN_KEY"}),
        ("no_such_tool", {}),
    ],
)
def test_bad_arguments_are_tool_errors_not_rpc_errors(client, name, arguments):
    result = call(client, name, arguments)
    assert result["isError"] is True
    assert "error" in json.loads(result["content"][0]["text"])


def test_prompt_tools(client):
    domain = "MCP_TEST_DOMAIN"
    try:
        upsert_prompt(domain, "sales", "company", "We sell widgets.")
        domains = call(client, "list_prompt_domains")["structuredContent"]["domains"]
        assert {"domain": domain, "prompt_count": 1} == {
            k: v for k, v in next(d for d in domains if d["domain"] == domain).items() if k != "last_updated"
        }
        data = call(client, "get_domain_prompts", {"domain": domain})["structuredContent"]
        assert data["truncated"] is False
        assert data["prompts"][0]["text"] == "We sell widgets."
        short = call(client, "get_domain_prompts", {"domain": domain, "max_chars": 100})["structuredContent"]
        assert short["truncated"] is False
        upsert_prompt(domain, "sales", "company", "x" * 500)
        cut = call(client, "get_domain_prompts", {"domain": domain, "max_chars": 100})["structuredContent"]
        assert cut["truncated"] is True
        assert len(cut["prompts"][0]["text"]) == 100
    finally:
        with db_pool.get_connection() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM prompts WHERE domain = %s", (domain,))

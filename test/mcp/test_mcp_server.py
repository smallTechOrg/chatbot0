"""POST /mcp: bearer auth, the JSON-RPC methods, and the read-only tools (real local database)."""

import json
import uuid

import pytest

from chat.history import get_session_history
from chat.prompt_store import upsert_prompt
from core import config, db_pool

TOKEN = "test-mcp-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BASE = "https://chat.example"


_zer0 = {}


@pytest.fixture(autouse=True)
def _settings(monkeypatch, fake_zer0):
    _zer0["issuer"] = fake_zer0  # every tool call needs an X-Zer0-Identity (test_mcp_identity.py tests that)
    monkeypatch.setattr(config, "CHATBOT0_MCP_TOKEN", TOKEN)
    monkeypatch.setattr(config, "CHATBOT0_PUBLIC_URL", "")
    # An old-style value: its path and its secret query string must never show in a link.
    monkeypatch.setattr(config, "CHATBOT0_DASHBOARD_URL", f"{BASE}/dashboard?h=dashboard-secret")


def no_base_url(monkeypatch):
    monkeypatch.setattr(config, "CHATBOT0_PUBLIC_URL", "")
    monkeypatch.setattr(config, "CHATBOT0_DASHBOARD_URL", "not-a-url")


def sql(query, params=()):
    with db_pool.get_connection() as conn, conn.cursor() as cur:
        cur.execute(query, params)


def rpc(client, method, params=None, headers=AUTH, id=1):
    body = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", json=body, headers=headers)


def call(client, name, arguments=None):
    identity = {**AUTH, "X-Zer0-Identity": _zer0["issuer"].mint(roles=["admin"])}
    res = rpc(client, "tools/call", {"name": name, "arguments": arguments or {}}, headers=identity)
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


def test_tools_list_declares_tools_with_schemas(client):
    tools = rpc(client, "tools/list").get_json()["result"]["tools"]
    assert {t["name"] for t in tools} == {
        "list_recent_leads",
        "count_leads",
        "get_lead_conversation",
        "get_chat_activity",
        "list_prompt_domains",
        "get_domain_prompts",
        "prepare_sales0_handover",
        "preview_prompt_change",
        "set_lead_status",
        "add_lead_note",
        "update_prompt",
    }
    writes = {"set_lead_status", "add_lead_note", "update_prompt"}  # test_mcp_writes.py covers them
    for tool in tools:
        if tool["name"] not in writes:
            assert tool["annotations"] == {"readOnlyHint": True}
        assert tool["inputSchema"]["type"] == "object"
        assert tool["description"]
        assert "admin link" in tool["description"]
        assert tool["inputSchema"]["additionalProperties"] is False
    described = {t["name"]: t["description"] for t in tools}
    for name in ("list_recent_leads", "get_lead_conversation"):
        assert "personal data" in described[name]
        assert "bounded" in described[name]


# ---------------------------------------------------------------- tools


def test_list_recent_leads_is_newest_first_bounded_and_filtered(client, world):
    tenant = world.tenant("Mcp")
    world.lead(tenant["key"], "Older", created_at="2026-01-01T10:00:00+00:00")
    world.lead(tenant["key"], "Newer", created_at="2026-02-01T10:00:00+00:00")
    result = call(client, "list_recent_leads", {"domain": tenant["key"]})
    assert result["isError"] is False
    assert [lead["name"] for lead in result["structuredContent"]["leads"]] == ["Newer", "Older"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    assert (result["structuredContent"]["total"], result["structuredContent"]["truncated"]) == (2, False)
    assert result["structuredContent"]["limit"] == 20
    one = call(client, "list_recent_leads", {"domain": tenant["key"], "limit": 1})["structuredContent"]
    assert [lead["name"] for lead in one["leads"]] == ["Newer"]
    assert (one["total"], one["truncated"]) == (2, True)
    ranged = call(client, "list_recent_leads", {"domain": tenant["key"], "from": "2026-01-15"})
    assert [lead["name"] for lead in ranged["structuredContent"]["leads"]] == ["Newer"]
    # `to` is exclusive: a date is midnight UTC, so Older (10:00 on 1 January) is not before 2026-01-01.
    assert call(client, "list_recent_leads", {"domain": tenant["key"], "to": "2026-01-01"})["structuredContent"] == {
        "total": 0,
        "truncated": False,
        "limit": 20,
        "newest_first": True,
        "leads": [],
    }
    jan = call(client, "list_recent_leads", {"domain": tenant["key"], "to": "2026-01-02"})
    assert [lead["name"] for lead in jan["structuredContent"]["leads"]] == ["Older"]
    # date-times, with an offset or without one (UTC)
    hour = call(
        client,
        "list_recent_leads",
        {"domain": tenant["key"], "from": "2026-01-01T09:30:00Z", "to": "2026-01-01T10:30:00"},
    )["structuredContent"]
    assert [lead["name"] for lead in hour["leads"]] == ["Older"]
    ist = call(client, "list_recent_leads", {"domain": tenant["key"], "to": "2026-02-01T16:00:00+05:30"})
    assert [lead["name"] for lead in ist["structuredContent"]["leads"]] == ["Newer", "Older"]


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
        ("list_recent_leads", {"from": "yesterday"}),
        ("list_recent_leads", {"since": "2026-01-01"}),  # the old names are gone
        ("count_leads", {"to": "2026-13-01"}),
        ("count_leads", {"from": "2026-02-01", "to": "2026-02-01"}),
        ("list_prompt_domains", {"limit": 51}),
        ("get_domain_prompts", {}),
        ("get_domain_prompts", {"domain": "NO_SUCH_DOMAIN_KEY"}),
        ("list_recent_leads", {"status": "MAYBE"}),
        ("count_leads", {"status": 5}),
        ("get_lead_conversation", {}),
        ("get_lead_conversation", {"session_id": "not-a-uuid"}),
        ("get_lead_conversation", {"session_id": "00000000-0000-4000-8000-000000000000"}),
        ("get_lead_conversation", {"session_id": "00000000-0000-4000-8000-000000000000", "max_chars": 199}),
        ("get_lead_conversation", {"session_id": "00000000-0000-4000-8000-000000000000", "max_chars": 30001}),
        ("get_chat_activity", {"from": "last week"}),
        ("get_chat_activity", {"limit": 0}),
        ("get_chat_activity", {"domain": 7}),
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
        listed = call(client, "list_prompt_domains", {"limit": 50})["structuredContent"]
        assert listed["total"] >= 1 and listed["truncated"] is (listed["total"] > 50)
        domains = listed["domains"]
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


# ---------------------------------------------------------------- status filter


def test_status_filters_leads_and_counts(client, world):
    tenant = world.tenant("McpStatus")
    world.lead(tenant["key"], "Open one")
    closed = world.lead(tenant["key"], "Closed one")
    sql("UPDATE chat_info SET status = 'CLOSED' WHERE session_id = %s", (closed,))
    listed = call(client, "list_recent_leads", {"domain": tenant["key"], "status": "closed"})["structuredContent"]
    assert [lead["name"] for lead in listed["leads"]] == ["Closed one"]
    counted = call(client, "count_leads", {"domain": tenant["key"], "status": "OPEN"})["structuredContent"]
    assert counted["total"] == 1
    assert counted["by_status"] == {"OPEN": 1}
    none = call(client, "count_leads", {"domain": tenant["key"], "status": "QUALIFYING"})["structuredContent"]
    assert none["total"] == 0


# ---------------------------------------------------------------- admin links


def test_leads_and_domains_carry_absolute_admin_links_without_the_dashboard_secret(client, world):
    tenant = world.tenant("McpLinks")
    session_id = world.lead(tenant["key"], "Linked")
    admin = f"{BASE}/admin/#tenant-{tenant['id']}"
    result = call(client, "list_recent_leads", {"domain": tenant["key"]})
    lead = result["structuredContent"]["leads"][0]
    assert lead["url"] == f"{BASE}/dashboard/?lead={session_id}"
    assert lead["domain_url"] == admin
    assert "dashboard-secret" not in result["content"][0]["text"]
    counts = call(client, "count_leads", {"domain": tenant["key"]})["structuredContent"]
    assert counts["domain_urls"] == {tenant["key"]: admin}
    activity = call(client, "get_chat_activity", {"domain": tenant["key"]})["structuredContent"]
    assert activity["domains"][0]["url"] == admin
    conversation = call(client, "get_lead_conversation", {"session_id": session_id})["structuredContent"]
    assert conversation["lead"]["url"] == f"{BASE}/dashboard/?lead={session_id}"
    assert conversation["lead"]["domain_url"] == admin


def test_public_base_url_wins_over_the_dashboard_url(client, world, monkeypatch):
    monkeypatch.setattr(config, "CHATBOT0_PUBLIC_URL", "https://own.example:8443")
    tenant = world.tenant("McpBase")
    session_id = world.lead(tenant["key"], "Based")
    lead = call(client, "list_recent_leads", {"domain": tenant["key"]})["structuredContent"]["leads"][0]
    assert lead["url"] == f"https://own.example:8443/dashboard/?lead={session_id}"


def test_links_are_left_out_without_a_base_url(client, world, monkeypatch):
    no_base_url(monkeypatch)
    tenant = world.tenant("McpNoBase")
    session_id = world.lead(tenant["key"], "Unlinked")
    lead = call(client, "list_recent_leads", {"domain": tenant["key"]})["structuredContent"]["leads"][0]
    assert "url" not in lead
    assert "domain_url" not in lead
    assert call(client, "count_leads", {"domain": tenant["key"]})["structuredContent"]["domain_urls"] == {}
    assert "url" not in call(client, "get_chat_activity", {"domain": tenant["key"]})["structuredContent"]["domains"][0]
    assert "url" not in call(client, "get_lead_conversation", {"session_id": session_id})["structuredContent"]["lead"]


def test_prompt_domain_links(client, world):
    tenant = world.tenant("McpPromptLink")
    orphan = f"MCP_ORPHAN_{uuid.uuid4().hex[:6]}".upper()
    try:
        upsert_prompt(tenant["key"], "sales", "company", "Owned.")
        upsert_prompt(orphan, "sales", "company", "No account owns this key.")
        listed = call(client, "list_prompt_domains", {"limit": 50})["structuredContent"]["domains"]
        domains = {d["domain"]: d for d in listed}
        admin = f"{BASE}/admin/#tenant-{tenant['id']}"
        assert domains[tenant["key"]]["url"] == admin
        assert "url" not in domains[orphan]
        assert call(client, "get_domain_prompts", {"domain": tenant["key"]})["structuredContent"]["url"] == admin
        assert "url" not in call(client, "get_domain_prompts", {"domain": orphan})["structuredContent"]
    finally:
        sql("DELETE FROM prompts WHERE domain = ANY(%s)", ([tenant["key"], orphan],))


# ---------------------------------------------------------------- get_lead_conversation


def test_lead_conversation_is_oldest_first_with_the_stored_summary(client, world):
    tenant = world.tenant("McpTalk")
    session_id = world.lead(tenant["key"], "Talker")
    history = get_session_history(session_id)
    history.add_ai_message("Hi Talker, how can I help?")
    history.add_user_message("What does it cost?")
    sql(
        "UPDATE chat_info SET summary = 'Asked about price.', summary_generated_at = NOW(), email = 't@example.com', "
        "remarks = 'internal note', metadata = '{\"info_detected_from_message\": \"raw\"}' WHERE session_id = %s",
        (session_id,),
    )
    result = call(client, "get_lead_conversation", {"session_id": session_id.upper()})
    assert result["isError"] is False
    data = result["structuredContent"]
    assert data["message_count"] == data["messages_returned"] == 3
    assert data["oldest_first"] is True
    assert data["truncated"] is False
    assert [(m["role"], m["content"]) for m in data["messages"]] == [
        ("visitor", "hello from Talker"),
        ("assistant", "Hi Talker, how can I help?"),
        ("visitor", "What does it cost?"),
    ]
    assert all(m["time"] for m in data["messages"])
    assert data["lead"]["session_id"] == session_id
    assert data["lead"]["summary"] == "Asked about price."
    assert data["lead"]["summary_generated_at"]
    assert data["lead"]["email"] == "t@example.com"
    # Staff remarks and the capture metadata are not part of the result.
    assert "internal note" not in result["content"][0]["text"]
    assert "info_detected_from_message" not in result["content"][0]["text"]


def test_lead_conversation_is_cut_at_max_chars(client, world):
    tenant = world.tenant("McpLong")
    session_id = world.lead(tenant["key"], "Long")
    history = get_session_history(session_id)
    history.add_ai_message("a" * 300)
    history.add_user_message("never reached")
    data = call(client, "get_lead_conversation", {"session_id": session_id, "max_chars": 200})["structuredContent"]
    assert data["truncated"] is True
    assert data["message_count"] == 3
    assert data["messages_returned"] == 2
    assert sum(len(m["content"]) for m in data["messages"]) == 200
    assert data["lead"]["summary"] == ""
    assert data["lead"]["summary_generated_at"] is None


def test_lead_conversation_of_a_hidden_lead_or_a_greeting_only_session_is_an_error(client, world):
    tenant = world.tenant("McpHidden")
    hidden = world.lead(tenant["key"], "Hidden")
    sql("UPDATE chat_info SET is_active = FALSE WHERE session_id = %s", (hidden,))
    greeting_only = str(uuid.uuid4())
    world.sessions.append(greeting_only)
    get_session_history(greeting_only).add_ai_message("Hello! Secret greeting.")
    for session_id in (hidden, greeting_only):
        result = call(client, "get_lead_conversation", {"session_id": session_id})
        assert result["isError"] is True
        assert "hello" not in result["content"][0]["text"].lower()


# ---------------------------------------------------------------- get_chat_activity


def test_chat_activity_counts_conversations_messages_and_contacts(client, world):
    tenant = world.tenant("McpActivity")
    first = world.lead(tenant["key"], "With email", created_at="2026-04-01T10:00:00+00:00")
    second = world.lead(tenant["key"], "With phone", created_at="2026-04-02T10:00:00+00:00")
    world.lead(tenant["key"], "Anonymous", created_at="2026-04-03T10:00:00+00:00")
    world.lead(tenant["key"], "Later", created_at="2026-05-01T10:00:00+00:00")
    sql("UPDATE chat_info SET email = 'a@example.com' WHERE session_id = %s", (first,))
    sql("UPDATE chat_info SET mobile = '+15550100' WHERE session_id = %s", (second,))
    get_session_history(first).add_ai_message("Thanks!")
    args = {"domain": tenant["key"], "from": "2026-04-01", "to": "2026-05-01"}
    result = call(client, "get_chat_activity", args)
    data = result["structuredContent"]
    numbers = {
        "conversations": 3,
        "leads_with_contact": 2,
        "messages": 4,
        "visitor_messages": 3,
        "conversion_rate": 0.6667,
    }
    assert data["totals"] == numbers
    assert (data["total"], data["truncated"], data["limit"]) == (1, False, 20)
    assert {k: v for k, v in data["domains"][0].items() if k != "url"} == {"domain": tenant["key"], **numbers}
    assert (data["from"], data["to"]) == ("2026-04-01", "2026-05-01")
    # Counts only: no name, email or phone number.
    for personal in ("With email", "a@example.com", "+15550100"):
        assert personal not in result["content"][0]["text"]


def test_chat_activity_without_conversations(client, world):
    tenant = world.tenant("McpQuiet")
    data = call(client, "get_chat_activity", {"domain": tenant["key"]})["structuredContent"]
    assert data["totals"] == {
        "conversations": 0,
        "leads_with_contact": 0,
        "messages": 0,
        "visitor_messages": 0,
        "conversion_rate": None,
    }
    assert data["domains"] == []
    assert (data["from"], data["to"]) == (None, None)
    assert (data["total"], data["truncated"]) == (0, False)

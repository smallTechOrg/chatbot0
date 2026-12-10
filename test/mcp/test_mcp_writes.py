"""The MCP write tools and the steps before them (SMA-111): lead status and notes, the sales0 handover payload,
and prompt changes (preview, then update). Real local database, fake Zer0 issuer."""

import json
import logging

import pytest

from chat.prompt_store import upsert_prompt
from core import config, db_pool
from tenancy.sites import MAX_PROMPT

TOKEN = "test-mcp-token"
BASE = "https://chat.example"
UNKNOWN_SESSION = "00000000-0000-0000-0000-000000000000"
WRITE_TOOLS = ("set_lead_status", "add_lead_note", "update_prompt")
LEAD_TOOLS = ("set_lead_status", "add_lead_note", "prepare_sales0_handover")

_zer0 = {}


@pytest.fixture(autouse=True)
def _settings(monkeypatch, fake_zer0):
    _zer0["issuer"] = fake_zer0
    monkeypatch.setattr(config, "CHATBOT0_MCP_TOKEN", TOKEN)
    monkeypatch.setattr(config, "CHATBOT0_PUBLIC_URL", BASE)


@pytest.fixture
def site(world):
    """A tenant's website key with its own company prompt; its prompts are removed afterwards."""
    tenant = world.tenant("McpWrite")
    upsert_prompt(tenant["key"], "sales", "company", "Acme makes rockets.\nFounded 1990.")
    yield tenant
    sql("DELETE FROM prompts WHERE domain = %s", (tenant["key"],))


def sql(query, params=()):
    with db_pool.get_connection() as conn, conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchone() if cur.description else None


def call(client, tool, arguments=None, role="admin", identity=True, **claims):
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if identity:
        headers["X-Zer0-Identity"] = _zer0["issuer"].mint(roles=[role], **claims)
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments or {}}}
    res = client.post("/mcp", json=body, headers=headers)
    assert res.status_code == 200
    return res.get_json()["result"]


def ok(result) -> dict:
    assert result["isError"] is False, result
    return result["structuredContent"]


def refused(result) -> str:
    assert result["isError"] is True, result
    return json.loads(result["content"][0]["text"])["error"]


def lead_row(session_id):
    return sql("SELECT status, remarks FROM chat_info WHERE session_id = %s", (session_id,))


def own_prompt(key, kind="company"):
    row = sql("SELECT text FROM prompts WHERE domain = %s AND agent_type = 'sales' AND type = %s", (key, kind))
    return row[0] if row else None


# ---------------------------------------------------------------- tools/list


def test_write_tools_have_no_read_only_hint_and_declare_the_asker(client):
    res = client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"Authorization": f"Bearer {TOKEN}"}
    )
    tools = {t["name"]: t for t in res.get_json()["result"]["tools"]}
    for name in WRITE_TOOLS:
        assert "annotations" not in tools[name]
        assert "asker_slack_id" in tools[name]["inputSchema"]["properties"]
    for name in ("prepare_sales0_handover", "preview_prompt_change", "list_recent_leads", "get_domain_prompts"):
        assert tools[name]["annotations"] == {"readOnlyHint": True}
    assert tools["update_prompt"]["inputSchema"]["properties"]["text"]["maxLength"] == MAX_PROMPT


# ---------------------------------------------------------------- identity and roles


@pytest.mark.parametrize("name", [*LEAD_TOOLS, "preview_prompt_change", "update_prompt"])
def test_every_new_tool_needs_an_identity(client, name):
    assert "no Zer0 identity" in refused(call(client, name, {"session_id": UNKNOWN_SESSION}, identity=False))


@pytest.mark.parametrize("name", LEAD_TOOLS)
def test_a_viewer_cannot_change_or_hand_over_leads(client, world, name):
    session_id = world.lead(world.tenant("McpViewer")["key"], "Vic")
    text = refused(call(client, name, {"session_id": session_id, "status": "CLOSED", "note": "x"}, role="viewer"))
    assert "needs the editor role" in text and "you have viewer" in text
    assert lead_row(session_id) == ("OPEN", None)


def test_an_editor_cannot_update_prompts_but_can_preview(client, site):
    args = {"domain": site["key"], "prompt": "company", "text": "New"}
    preview = ok(call(client, "preview_prompt_change", args, role="editor"))
    assert preview["you_can_apply"] is False and "Only a chatbot0 admin" in preview["message"]
    text = refused(call(client, "update_prompt", {**args, "base_hash": preview["base_hash"]}, role="editor"))
    assert (
        text == "update_prompt changes what a website's chatbot says, which needs the admin role for chatbot0; "
        "you have editor. Ask a Zer0 admin."
    )
    assert own_prompt(site["key"]) == "Acme makes rockets.\nFounded 1990."


# ---------------------------------------------------------------- lead status


@pytest.mark.parametrize("role", ["editor", "admin"])
def test_set_lead_status(client, world, role):
    session_id = world.lead(world.tenant("McpStatusW")["key"], "Sam")
    out = ok(call(client, "set_lead_status", {"session_id": session_id, "status": "qualifying"}, role=role))
    assert out["changed"] is True and out["status_before"] == "OPEN" and out["status"] == "QUALIFYING"
    assert out["url"] == f"{BASE}/dashboard/?lead={session_id}"
    assert lead_row(session_id)[0] == "QUALIFYING"
    again = ok(call(client, "set_lead_status", {"session_id": session_id, "status": "QUALIFYING"}, role=role))
    assert again["changed"] is False


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"session_id": "nope", "status": "CLOSED"}, "must be the session_id of a lead"),
        ({"session_id": UNKNOWN_SESSION, "status": "CLOSED"}, "No lead with session_id"),
        ({"status": "CLOSED"}, "'session_id' is required"),
        ({"session_id": UNKNOWN_SESSION}, "'status' is required"),
        ({"session_id": UNKNOWN_SESSION, "status": "WON"}, "'status' must be one of"),
    ],
)
def test_set_lead_status_bad_arguments(client, arguments, message):
    assert message in refused(call(client, "set_lead_status", arguments, role="editor"))


# ---------------------------------------------------------------- lead notes


def test_add_lead_note_appends_and_keeps_earlier_remarks(client, world):
    session_id = world.lead(world.tenant("McpNote")["key"], "Nia")
    first = ok(call(client, "add_lead_note", {"session_id": session_id, "note": " Called back. "}, role="editor"))
    assert first["note_added"].endswith(", via Zer0, Ann] Called back.")
    assert first["url"] == f"{BASE}/dashboard/?lead={session_id}"
    ok(call(client, "add_lead_note", {"session_id": session_id, "note": "Sent quote."}, role="admin", name="Bo"))
    remarks = lead_row(session_id)[1]
    assert remarks.startswith("[") and "via Zer0, Ann] Called back.\n\n[" in remarks
    assert remarks.endswith("via Zer0, Bo] Sent quote.")


def test_add_lead_note_limits(client, world):
    session_id = world.lead(world.tenant("McpNoteLimit")["key"], "Lim")
    assert "'note' is required" in refused(call(client, "add_lead_note", {"session_id": session_id, "note": "  "}))
    assert "at most 2000" in refused(call(client, "add_lead_note", {"session_id": session_id, "note": "x" * 2001}))
    sql("UPDATE chat_info SET remarks = %s WHERE session_id = %s", ("r" * 4950, session_id))
    text = refused(call(client, "add_lead_note", {"session_id": session_id, "note": "y" * 100}))
    assert "longer than 5000 characters" in text
    assert lead_row(session_id)[1] == "r" * 4950
    assert "No lead with session_id" in refused(
        call(client, "add_lead_note", {"session_id": UNKNOWN_SESSION, "note": "hi"})
    )


# ---------------------------------------------------------------- sales0 handover


def test_prepare_sales0_handover_returns_a_payload_and_changes_nothing(client, world):
    key = world.tenant("McpHand")["key"]
    session_id = world.lead(key, "Hana")
    sql(
        "UPDATE chat_info SET email = 'hana@example.invalid', summary = 'Wants a demo.' WHERE session_id = %s",
        (session_id,),
    )
    out = ok(call(client, "prepare_sales0_handover", {"session_id": session_id}, role="editor"))
    assert out["delivered"] is False and out["has_contact"] is True
    assert "no connection to sales0" in out["message"]
    handover = out["handover"]
    assert handover["name"] == "Hana" and handover["email"] == "hana@example.invalid"
    assert handover["phone"] is None and handover["company"] is None and handover["notes"] == "Wants a demo."
    assert handover["source"]["session_id"] == session_id and handover["source"]["domain"] == key
    assert handover["source"]["url"] == f"{BASE}/dashboard/?lead={session_id}"
    assert lead_row(session_id) == ("OPEN", None)
    assert "No lead" in refused(call(client, "prepare_sales0_handover", {"session_id": UNKNOWN_SESSION}))


# ---------------------------------------------------------------- prompts


def test_preview_shows_the_diff_and_changes_nothing(client, site):
    args = {"domain": site["key"], "prompt": "company", "text": "Acme makes rockets.\nFounded 1991.\n"}
    out = ok(call(client, "preview_prompt_change", args, role="viewer"))
    assert out["changed"] is True and out["inherited_before"] is False and out["you_can_apply"] is False
    assert "-Founded 1990." in out["diff"] and "+Founded 1991." in out["diff"]
    assert out["chars_after"] == len("Acme makes rockets.\nFounded 1991.")  # stripped, as the dashboard saves it
    assert out["url"].startswith(f"{BASE}/admin/#tenant-")
    assert own_prompt(site["key"]) == "Acme makes rockets.\nFounded 1990."
    assert ok(call(client, "preview_prompt_change", args))["you_can_apply"] is True


def test_preview_of_an_inherited_prompt_says_so(client, site):
    out = ok(call(client, "preview_prompt_change", {"domain": site["key"], "prompt": "intro-message", "text": "Hi!"}))
    assert out["inherited_before"] is True and "own text" in out["message"]


def test_update_prompt_saves_after_preview(client, site):
    args = {"domain": site["key"], "prompt": "intro-message", "text": "Hello from Acme!"}
    preview = ok(call(client, "preview_prompt_change", args))
    out = ok(call(client, "update_prompt", {**args, "base_hash": preview["base_hash"], "asker_slack_id": "U123"}))
    assert out["changed"] is True and "+Hello from Acme!" in out["diff"]
    assert own_prompt(site["key"], "intro-message") == "Hello from Acme!"
    assert own_prompt(site["key"]) == "Acme makes rockets.\nFounded 1990."  # only the named prompt
    same = ok(
        call(
            client, "update_prompt", {**args, "base_hash": ok(call(client, "preview_prompt_change", args))["base_hash"]}
        )
    )
    assert same["changed"] is False


def test_update_prompt_refuses_a_stale_preview(client, site):
    args = {"domain": site["key"], "prompt": "company", "text": "Mine"}
    preview = ok(call(client, "preview_prompt_change", args))
    upsert_prompt(site["key"], "sales", "company", "Someone else's edit")
    assert "changed since the preview" in refused(
        call(client, "update_prompt", {**args, "base_hash": preview["base_hash"]})
    )
    assert own_prompt(site["key"]) == "Someone else's edit"


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"domain": "NO_SUCH_SITE_X", "prompt": "company", "text": "x"}, "No such website"),
        ({"prompt": "company", "text": "x"}, "'domain' is required"),
        ({"domain": "COMMON", "prompt": "base-prompt", "text": "x"}, "'prompt' must be one of company, intro-message"),
        ({"domain": "COMMON", "prompt": "company", "text": "   "}, f"1 to {MAX_PROMPT} characters"),
        ({"domain": "COMMON", "prompt": "company", "text": "x" * (MAX_PROMPT + 1)}, f"1 to {MAX_PROMPT} characters"),
    ],
)
def test_prompt_tools_bad_arguments(client, arguments, message):
    assert message in refused(call(client, "preview_prompt_change", arguments))
    assert message in refused(call(client, "update_prompt", {**arguments, "base_hash": "0" * 16}))


def test_update_prompt_needs_the_base_hash(client, site):
    args = {"domain": site["key"], "prompt": "company", "text": "x"}
    assert "'base_hash' is required" in refused(call(client, "update_prompt", args))


# ---------------------------------------------------------------- audit log


def test_each_write_is_audited_with_ids_only(client, world, site, caplog):
    session_id = world.lead(site["key"], "Audie")
    sql("UPDATE chat_info SET email = 'audie@example.invalid' WHERE session_id = %s", (session_id,))
    args = {"domain": site["key"], "prompt": "company", "text": "Secret new company text"}
    base_hash = ok(call(client, "preview_prompt_change", args))["base_hash"]
    with caplog.at_level(logging.INFO, logger="mcp_server.routes"):
        ok(
            call(
                client,
                "set_lead_status",
                {"session_id": session_id, "status": "CLOSED", "asker_slack_id": "U1"},
                role="editor",
                sub="u_audit",
            )
        )
        ok(call(client, "add_lead_note", {"session_id": session_id, "note": "private note"}, sub="u_audit"))
        ok(call(client, "update_prompt", {**args, "base_hash": base_hash}, sub="u_audit"))
        refused(call(client, "set_lead_status", {"session_id": UNKNOWN_SESSION, "status": "CLOSED"}, sub="u_audit"))
        ok(call(client, "prepare_sales0_handover", {"session_id": session_id}, sub="u_audit"))
    audit = [r.getMessage() for r in caplog.records if "[MCP-AUDIT]" in r.getMessage()]
    assert audit == [
        f"[MCP-AUDIT] tool=set_lead_status sub=u_audit tenant=smalltech asker_slack_id=U1 session_id={session_id} "
        "status=CLOSED outcome=changed",
        f"[MCP-AUDIT] tool=add_lead_note sub=u_audit tenant=smalltech asker_slack_id=- session_id={session_id} "
        "outcome=changed",
        f"[MCP-AUDIT] tool=update_prompt sub=u_audit tenant=smalltech asker_slack_id=- domain={site['key']} "
        "prompt=company outcome=changed",
        f"[MCP-AUDIT] tool=set_lead_status sub=u_audit tenant=smalltech asker_slack_id=- session_id={UNKNOWN_SESSION} "
        "status=CLOSED outcome=refused",
    ]
    for secret in ("private note", "Secret new company text", "audie@example.invalid", "Audie"):
        assert secret not in caplog.text

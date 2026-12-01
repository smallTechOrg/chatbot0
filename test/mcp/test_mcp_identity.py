"""X-Zer0-Identity on POST /mcp (identity contract v1, section A), against a local fake Zer0 issuer."""

import logging
import time

import pytest

from core import config

TOKEN = "test-mcp-token"
VIEWER_TOOLS = ("count_leads", "get_chat_activity", "list_prompt_domains")
EDITOR_TOOLS = ("list_recent_leads", "get_lead_conversation")


@pytest.fixture(autouse=True)
def _settings(monkeypatch, fake_zer0):
    monkeypatch.setattr(config, "CHATBOT0_MCP_TOKEN", TOKEN)
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "")


def call(client, name, identity=None, arguments=None):
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if identity is not None:
        headers["X-Zer0-Identity"] = identity
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}}
    res = client.post("/mcp", json=body, headers=headers)
    assert res.status_code == 200  # a refusal is a tool result, never an HTTP or JSON-RPC error
    assert "error" not in res.get_json()
    return res.get_json()["result"]


def refused(result) -> str:
    assert result["isError"] is True, result
    return result["content"][0]["text"]


def allowed(result):
    assert result["isError"] is False, result
    return result


# ---------------------------------------------------------------- valid tokens and roles


def test_a_valid_viewer_token_reads_counts_activity_and_prompts(client, fake_zer0):
    token = fake_zer0.mint(roles=["viewer"])
    for tool in VIEWER_TOOLS:
        allowed(call(client, tool, token))
    # get_domain_prompts is a viewer tool too: an unknown domain is a normal tool error, not a refusal
    text = refused(call(client, "get_domain_prompts", token, {"domain": "NO_SUCH_DOMAIN_X"}))
    assert "No prompts" in text


def test_a_viewer_is_refused_lead_lists_and_transcripts(client, fake_zer0):
    token = fake_zer0.mint(roles=["viewer"])
    for tool in EDITOR_TOOLS:
        args = {"session_id": "00000000-0000-0000-0000-000000000000"} if tool == "get_lead_conversation" else {}
        text = refused(call(client, tool, token, args))
        assert "needs the editor role" in text and "you have viewer" in text and "Ask a Zer0 admin" in text


@pytest.mark.parametrize("role", ["editor", "admin"])
def test_editors_and_admins_read_lead_lists_and_transcripts(client, fake_zer0, role):
    token = fake_zer0.mint(roles=[role])
    allowed(call(client, "list_recent_leads", token, {"limit": 1}))
    # past the role check: the unknown session id is the tool's own error
    text = refused(call(client, "get_lead_conversation", token, {"session_id": "00000000-0000-0000-0000-000000000000"}))
    assert "No lead with session_id" in text
    for tool in VIEWER_TOOLS:
        allowed(call(client, tool, token))


def test_the_highest_role_counts_and_unknown_roles_are_ignored(client, fake_zer0):
    allowed(call(client, "list_recent_leads", fake_zer0.mint(roles=["viewer", "owner", "editor"]), {"limit": 1}))


@pytest.mark.parametrize("roles", [[], ["owner"], "editor"])
def test_no_role_for_chatbot0_is_refused(client, fake_zer0, roles):
    text = refused(call(client, "count_leads", fake_zer0.mint(roles=roles)))
    assert text == '{"error": "You don\'t have access to chatbot0. Ask a Zer0 admin."}'


def test_clock_skew_of_60_seconds_is_allowed(client, fake_zer0):
    now = int(time.time())
    allowed(call(client, "count_leads", fake_zer0.mint(iat=now - 150, lifetime=120)))  # expired 30 s ago


# ---------------------------------------------------------------- invalid tokens


def test_wrong_audience_is_refused(client, fake_zer0):
    assert "not meant for chatbot0" in refused(call(client, "count_leads", fake_zer0.mint(aud="sales0")))


def test_wrong_issuer_is_refused(client, fake_zer0):
    token = fake_zer0.mint(iss="https://evil.example")
    assert "another issuer" in refused(call(client, "count_leads", token))


def test_expired_is_refused(client, fake_zer0):
    token = fake_zer0.mint(iat=int(time.time()) - 400, lifetime=300)  # expired 100 s ago, beyond the skew
    assert "expired" in refused(call(client, "count_leads", token))


def test_bad_signature_is_refused(client, fake_zer0):
    token = fake_zer0.mint(rogue=True)
    assert "signature is not valid" in refused(call(client, "count_leads", token))


def test_a_tampered_token_is_refused(client, fake_zer0):
    header, _, signature = fake_zer0.mint(roles=["viewer"]).split(".")
    other_body = fake_zer0.mint(roles=["admin"]).split(".")[1]
    assert "signature is not valid" in refused(call(client, "list_recent_leads", f"{header}.{other_body}.{signature}"))


def test_unknown_kid_refetches_the_keys_once(client, fake_zer0):
    allowed(call(client, "count_leads", fake_zer0.mint(kid="k1")))
    assert fake_zer0.jwks_fetches == 1
    allowed(call(client, "count_leads", fake_zer0.mint(kid="k1")))
    assert fake_zer0.jwks_fetches == 1  # cached
    fake_zer0.publish("k2")  # Zer0 rotated its key
    allowed(call(client, "count_leads", fake_zer0.mint(kid="k2")))
    assert fake_zer0.jwks_fetches == 2


def test_a_kid_zer0_never_publishes_is_refused(client, fake_zer0):
    allowed(call(client, "count_leads", fake_zer0.mint(kid="k1")))  # keys cached
    text = refused(call(client, "count_leads", fake_zer0.mint(kid="k2")))  # k2 is not published here
    assert "key Zer0 does not publish" in text
    assert fake_zer0.jwks_fetches == 2  # the first load and one refetch, no more
    refused(call(client, "count_leads", fake_zer0.mint(kid="k2")))
    assert fake_zer0.jwks_fetches == 2  # forced refetches are rate limited


def test_wrong_tenant_is_refused(client, fake_zer0):
    text = refused(call(client, "count_leads", fake_zer0.mint(tenant="acme")))
    assert "serves the Zer0 tenant 'smalltech', not 'acme'" in text


def test_an_id_token_is_not_an_mcp_identity(client, fake_zer0):
    """The web sign-in's ID token has aud = chatbot0 too; without typ it must not pass as an MCP identity."""
    text = refused(call(client, "count_leads", fake_zer0.id_token("n", roles=["admin"])))
    assert "wrong kind of token" in text


def test_a_token_living_longer_than_300_seconds_is_refused(client, fake_zer0):
    assert "longer than allowed" in refused(call(client, "count_leads", fake_zer0.mint(lifetime=3600)))


@pytest.mark.parametrize("value", ["garbage", "a.b.c", "Bearer x.y.z"])
def test_malformed_tokens_are_refused(client, fake_zer0, value):
    assert "Zer0 identity was not accepted" in refused(call(client, "count_leads", value))


# ---------------------------------------------------------------- the rollout switch


def test_without_the_header_and_require_identity_false_calls_work_as_before(client, monkeypatch, caplog):
    monkeypatch.setattr(config, "CHATBOT0_REQUIRE_IDENTITY", False)
    with caplog.at_level(logging.INFO, logger="mcp_server.routes"):
        for tool in (*VIEWER_TOOLS, "list_recent_leads"):
            allowed(call(client, tool))
    assert "no identity" in caplog.text


def test_without_the_header_and_require_identity_true_calls_are_refused(client, monkeypatch):
    monkeypatch.setattr(config, "CHATBOT0_REQUIRE_IDENTITY", True)
    assert "no Zer0 identity" in refused(call(client, "count_leads"))
    # the protocol itself still works; Zer0 filters what it offers
    res = client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert len(res.get_json()["result"]["tools"]) == 6


def test_a_header_is_always_checked_even_when_not_required(client, monkeypatch, fake_zer0):
    monkeypatch.setattr(config, "CHATBOT0_REQUIRE_IDENTITY", False)
    refused(call(client, "count_leads", fake_zer0.mint(aud="sales0")))
    refused(call(client, "list_recent_leads", fake_zer0.mint(roles=["viewer"])))


def test_a_header_without_a_configured_issuer_is_refused(client, monkeypatch, fake_zer0):
    monkeypatch.setattr(config, "CHATBOT0_ZER0_ISSUER", "")
    assert "not configured" in refused(call(client, "count_leads", fake_zer0.mint()))


def test_the_bearer_token_is_still_required(client, fake_zer0):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "count_leads"}}
    res = client.post("/mcp", json=body, headers={"X-Zer0-Identity": fake_zer0.mint(roles=["admin"])})
    assert res.status_code == 401


def test_tokens_are_never_logged_but_sub_tenant_tool_and_decision_are(client, fake_zer0, caplog):
    good = fake_zer0.mint(roles=["viewer"], sub="u_logged")
    bad = fake_zer0.mint(aud="sales0")
    with caplog.at_level(logging.DEBUG):
        call(client, "count_leads", good)
        call(client, "list_recent_leads", good)
        call(client, "count_leads", bad)
    for token in (good, bad):
        assert token not in caplog.text
        assert token.split(".")[2] not in caplog.text
    assert "tool=count_leads sub=u_logged tenant=smalltech role=viewer decision=allowed" in caplog.text
    assert "tool=list_recent_leads sub=u_logged tenant=smalltech role=viewer needed=editor decision=refused" in (
        caplog.text
    )

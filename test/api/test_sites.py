"""/api/domains and /api/domains/<key>/prompts for a tenant's own websites."""

import uuid

import pytest
from conftest import make_user, sign_in

from chat.prompt_store import upsert_prompt
from core import db_pool
from tenancy import sites

SUFFIX = ".sites-test.invalid"


@pytest.fixture(autouse=True)
def cleanup(app, monkeypatch):
    monkeypatch.setattr(app, "secret_key", "test-secret")
    yield
    with db_pool.get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM prompts WHERE domain IN (SELECT key FROM domains WHERE address LIKE %s)", (f"%{SUFFIX}",)
        )
        cur.execute("DELETE FROM domains WHERE address LIKE %s", (f"%{SUFFIX}",))
        cur.execute("DELETE FROM users WHERE email LIKE %s", ("%@sites-test.invalid",))
        cur.execute("DELETE FROM tenants WHERE name LIKE %s", (f"%{SUFFIX}",))


def sql(query, args=()):
    with db_pool.get_connection() as conn, conn.cursor() as cur:
        cur.execute(query, args)
        return cur.fetchall() if cur.description else None


def sign_up(client, description=None):
    """A disabled tenant with one website under COMMON and its user, signed in on `client`."""
    n = uuid.uuid4().hex[:8]
    address = f"shop-{n}{SUFFIX}"
    tenant_id = sql("INSERT INTO tenants (name) VALUES (%s) RETURNING id", (address,))[0][0]
    domain = sites._domain_service().add_domain(
        website_url=address, parent_id=sites.ROOT_DOMAIN_ID, contact={}, tenant_id=tenant_id
    )
    if description:
        upsert_prompt(domain["key"], sites.AGENT, "company", description)
    email = f"jane-{n}@sites-test.invalid"
    make_user(tenant_id, email)
    sign_in(client, email)


# ---------------------------------------------------------------- /api/domains


def test_domains_need_a_session(client):
    assert client.get("/api/domains").status_code == 401
    assert client.post("/api/domains", json={"website": "a.example.com"}).status_code == 401


def test_a_tenant_lists_only_its_own_websites(app, client, world):
    sign_up(client)
    other = world.tenant("Other")
    mine = client.get("/api/domains").get_json()["domains"]
    assert len(mine) == 1 and mine[0]["address"].endswith(SUFFIX)
    assert all(d["key"] != other["key"] for d in mine)


def test_a_disabled_tenant_cannot_add_a_website(client):
    sign_up(client)
    csrf = client.get("/api/auth/me").get_json()["csrf"]
    res = client.post(
        "/api/domains", json={"website": f"another-{uuid.uuid4().hex[:6]}{SUFFIX}"}, headers={"X-CSRF-Token": csrf}
    )
    assert res.status_code == 403


def enable(client):
    me = client.get("/api/auth/me").get_json()
    sql("UPDATE tenants SET enabled = TRUE WHERE id = %s", (me["tenant"]["id"],))
    return me["csrf"]


def test_an_enabled_tenant_adds_a_website_with_its_own_key(client):
    sign_up(client)
    csrf = enable(client)
    site = f"another-{uuid.uuid4().hex[:6]}{SUFFIX}"
    res = client.post("/api/domains", json={"website": f"https://www.{site}"}, headers={"X-CSRF-Token": csrf})
    assert res.status_code == 201 and res.get_json()["domain"]["address"] == site
    assert len(client.get("/api/domains").get_json()["domains"]) == 2
    assert client.post("/api/domains", json={"website": site}, headers={"X-CSRF-Token": csrf}).status_code == 409


def test_adding_a_website_needs_csrf_and_a_valid_address(client):
    sign_up(client)
    csrf = enable(client)
    assert client.post("/api/domains", json={"website": "x.example.com"}).status_code == 403
    assert client.post("/api/domains", json={"website": "nonsense"}, headers={"X-CSRF-Token": csrf}).status_code == 422


def test_at_most_ten_websites(client):
    sign_up(client)
    csrf = enable(client)
    for i in range(9):
        res = client.post(
            "/api/domains", json={"website": f"s{i}-{uuid.uuid4().hex[:5]}{SUFFIX}"}, headers={"X-CSRF-Token": csrf}
        )
        assert res.status_code == 201
    res = client.post(
        "/api/domains", json={"website": f"s10-{uuid.uuid4().hex[:5]}{SUFFIX}"}, headers={"X-CSRF-Token": csrf}
    )
    assert res.status_code == 409


# ---------------------------------------------------------------- prompts


def own_key(client):
    return client.get("/api/domains").get_json()["domains"][0]["key"]


def test_prompts_show_own_and_inherited_text(client):
    sign_up(client, description="Our own pitch.")
    key = own_key(client)
    prompts = client.get(f"/api/domains/{key}/prompts").get_json()["prompts"]
    assert prompts["company"] == {"text": "Our own pitch.", "own": True}
    assert prompts["base-prompt"]["own"] is False  # inherited from COMMON through the parent domain
    assert set(prompts) == {"company", "base-prompt", "intro-message"}


def test_a_disabled_tenant_can_read_but_not_edit_prompts(client):
    sign_up(client)
    key = own_key(client)
    csrf = client.get("/api/auth/me").get_json()["csrf"]
    assert client.get(f"/api/domains/{key}/prompts").status_code == 200
    res = client.put(f"/api/domains/{key}/prompts", json={"company": "new"}, headers={"X-CSRF-Token": csrf})
    assert res.status_code == 403


def test_an_enabled_tenant_edits_its_prompts_without_touching_the_parent(client):
    sign_up(client)
    key = own_key(client)
    csrf = enable(client)
    parent_before = sql("SELECT text FROM prompts WHERE domain = 'COMMON' ORDER BY type")
    res = client.put(
        f"/api/domains/{key}/prompts",
        json={"company": " We sell tea. ", "intro-message": "Hi!"},
        headers={"X-CSRF-Token": csrf},
    )
    assert res.status_code == 200
    got = client.get(f"/api/domains/{key}/prompts").get_json()["prompts"]
    assert got["company"] == {"text": "We sell tea.", "own": True}
    assert got["intro-message"] == {"text": "Hi!", "own": True}
    assert got["base-prompt"]["own"] is False
    assert sql("SELECT text FROM prompts WHERE domain = 'COMMON' ORDER BY type") == parent_before


def test_inheritance_through_the_parent_domain_still_reaches_the_chat_prompt(client):
    from chat.prompts import load_prompt_from_db

    sign_up(client)
    key = own_key(client)
    assert load_prompt_from_db(key, "sales", "base-prompt") == load_prompt_from_db("COMMON", "sales", "base-prompt")


@pytest.mark.parametrize("payload", [{}, {"company": ""}, {"company": 5}, {"company": "x" * 20001}, {"other": "x"}])
def test_prompt_edits_are_validated(client, payload):
    sign_up(client)
    key = own_key(client)
    csrf = enable(client)
    assert client.put(f"/api/domains/{key}/prompts", json=payload, headers={"X-CSRF-Token": csrf}).status_code == 400


def test_prompt_edits_need_csrf(client):
    sign_up(client)
    key = own_key(client)
    enable(client)
    assert client.put(f"/api/domains/{key}/prompts", json={"company": "x"}).status_code == 403


def test_a_tenant_cannot_read_or_edit_another_tenants_prompts(app, client, world):
    sign_up(client)
    csrf = enable(client)
    other = world.tenant("Other")
    assert client.get(f"/api/domains/{other['key']}/prompts").status_code == 403
    res = client.put(f"/api/domains/{other['key']}/prompts", json={"company": "hijack"}, headers={"X-CSRF-Token": csrf})
    assert res.status_code == 403
    assert sql("SELECT 1 FROM prompts WHERE domain = %s", (other["key"],)) == []


def test_unknown_website_is_a_404(client):
    sign_up(client)
    assert client.get("/api/domains/NO_SUCH_KEY/prompts").status_code == 404


def test_an_admin_can_edit_any_websites_prompts(app, client, world):
    other = world.tenant("Other")
    world.user(other["id"], "root@sites-test.invalid", is_admin=True)
    admin = app.test_client()
    csrf = sign_in(admin, "root@sites-test.invalid")
    res = admin.put(
        f"/api/domains/{other['key']}/prompts", json={"company": "set by admin"}, headers={"X-CSRF-Token": csrf}
    )
    assert res.status_code == 200

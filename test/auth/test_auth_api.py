"""/api/auth/*: status, sessions, CSRF; the password endpoints are gone. Real database (local chatdb).

Signing in happens only through Zer0 (test_zer0_login.py tests it end to end); these tests give the client the
session a Zer0 sign-in starts (conftest.sign_in).
"""

import pytest
from conftest import make_user
from conftest import sign_in as start_session

from auth import repository, service
from core import db_pool
from core.schema import SMALLTECH_TENANT
from tenancy import repository as tenants


@pytest.fixture(autouse=True)
def clean_auth(app, monkeypatch):
    """Sessions on, and no users before or after (local test DB only)."""
    monkeypatch.setattr(app, "secret_key", "test-secret")

    def wipe():
        with db_pool.get_connection() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM user_tokens")
            cur.execute("DELETE FROM users")
            cur.execute("DELETE FROM tenants WHERE name <> %s", (SMALLTECH_TENANT,))

    wipe()
    yield
    wipe()


@pytest.fixture
def tenant():
    return tenants.find_tenant_by_name(SMALLTECH_TENANT)


@pytest.fixture
def user(tenant):
    return make_user(tenant["id"], "ann@example.com")


def post(client, path, body=None, csrf=None):
    return client.post(path, json=body or {}, headers={"X-CSRF-Token": csrf} if csrf else {})


def sign_in(client, email="ann@example.com"):
    return start_session(client, email)


# ---------------------------------------------------------------- schema and migration


def test_smalltech_tenant_exists_enabled_and_owns_every_domain(tenant):
    assert tenant["enabled"] is True
    with db_pool.get_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM domains WHERE tenant_id IS NULL")
        assert cur.fetchone()[0] == 0


def test_migration_is_idempotent(tenant):
    from core.schema import ensure_tenancy_tables_exist

    with db_pool.get_connection() as conn:
        ensure_tenancy_tables_exist(conn)
        ensure_tenancy_tables_exist(conn)
    with db_pool.get_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM tenants WHERE name = %s", (SMALLTECH_TENANT,))
        assert cur.fetchone()[0] == 1


# ---------------------------------------------------------------- email and the removed password sign-in


@pytest.mark.parametrize("bad", ["", "nope", "a@b", "a b@c.com", None, "x" * 300 + "@a.com"])
def test_bad_emails_are_refused(bad):
    with pytest.raises(service.AuthError):
        service.normalize_email(bad)


@pytest.mark.parametrize(
    "path",
    [
        "/api/auth/login",
        "/api/auth/bootstrap",
        "/api/auth/accept",
        "/api/signup",
        "/api/admin/tenants/1/users",
        "/api/admin/users/1/reset-link",
    ],
)
def test_the_password_endpoints_are_gone(client, user, path):
    assert post(client, path, {"email": "ann@example.com", "password": "x" * 12}).status_code in (404, 405)
    assert client.get("/api/auth/me").status_code == 401


def test_a_session_of_a_user_not_linked_to_zer0_is_not_a_session(client, tenant):
    """A session cookie left over from the old password sign-in names a user without a Zer0 link: it ends."""
    old = repository.create_user(tenant["id"], "old@example.com")
    with client.session_transaction() as session:
        session.update({"uid": old["id"], "sv": old["session_version"], "csrf": "c"})
    assert client.get("/api/auth/me").status_code == 401


def test_status_offers_only_zer0(client):
    assert set(client.get("/api/auth/status").get_json()) == {"zer0_login", "zer0_login_url"}


def test_accounts_are_off_without_a_secret_key(client, app, monkeypatch):
    monkeypatch.setattr(app, "secret_key", None)
    assert client.get("/api/auth/status").status_code == 503


# ---------------------------------------------------------------- me, logout, CSRF


def test_me_needs_a_session(client):
    assert client.get("/api/auth/me").status_code == 401


def test_me_returns_user_tenant_domains_and_csrf(client, user, tenant):
    csrf = sign_in(client)
    body = client.get("/api/auth/me").get_json()
    assert body["csrf"] == csrf
    assert body["user"]["tenant_id"] == tenant["id"]
    assert body["tenant"]["name"] == SMALLTECH_TENANT and body["tenant"]["enabled"] is True
    assert body["tenant"]["trial_conversation_limit"] == 20
    assert isinstance(body["tenant"]["trial_conversations_used"], int)
    assert any(d["key"] == "COMMON" for d in body["domains"])


def test_state_changing_requests_need_the_csrf_token(client, user):
    csrf = sign_in(client)
    assert post(client, "/api/auth/logout").status_code == 403
    assert post(client, "/api/auth/logout", csrf="wrong").status_code == 403
    assert client.get("/api/auth/me").status_code == 200  # still signed in
    assert post(client, "/api/auth/logout", csrf=csrf).status_code == 200
    assert client.get("/api/auth/me").status_code == 401


def test_logout_everywhere_signs_out_other_sessions(app, user):
    a, b = app.test_client(), app.test_client()
    csrf_a = sign_in(a)
    sign_in(b)
    assert b.get("/api/auth/me").status_code == 200
    assert post(a, "/api/auth/logout", {"everywhere": True}, csrf=csrf_a).status_code == 200
    assert b.get("/api/auth/me").status_code == 401


def test_a_session_dies_when_the_session_version_moves(client, user):
    sign_in(client)
    repository.bump_session_version(user["id"])
    assert client.get("/api/auth/me").status_code == 401


def test_a_tampered_cookie_is_not_a_session(client, user):
    sign_in(client)
    cookie = client.get_cookie("session")
    client.set_cookie("session", cookie.value[:-3] + "xyz")
    assert client.get("/api/auth/me").status_code == 401


def test_duplicate_email_cannot_be_created(tenant, user):
    assert repository.create_user(tenant["id"], "ANN@example.com") is None

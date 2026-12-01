"""Staff sign-in through Zer0 (identity contract v1, section B) against a local fake Zer0; real local database.

smallTech staff sign in with Zer0 and get chatbot0's own session; customers keep email + password.
"""

import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest
from werkzeug.security import generate_password_hash

from auth import repository
from core import config, db_pool
from core.schema import SMALLTECH_TENANT
from tenancy import repository as tenants

PASSWORD = "correct horse battery"
DOMAIN = "zer0-test.invalid"


@pytest.fixture(autouse=True)
def _setup(app, monkeypatch, fake_zer0):
    monkeypatch.setattr(app, "secret_key", "test-secret")
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "https://chatbot0.example")

    def wipe():
        with db_pool.get_connection() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM users WHERE email LIKE %s", (f"%@{DOMAIN}",))
            cur.execute("DELETE FROM login_attempts")
            cur.execute("DELETE FROM tenants WHERE name LIKE 'zer0-customer-%%'")

    wipe()
    yield
    wipe()


@pytest.fixture
def smalltech():
    return tenants.find_tenant_by_name(SMALLTECH_TENANT)


@pytest.fixture
def customer_tenant():
    with db_pool.get_connection() as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO tenants (name, enabled) VALUES ('zer0-customer-1', TRUE) RETURNING id")
        return cur.fetchone()[0]


def start(client):
    """GET /auth/zer0/login: the parameters chatbot0 sends to Zer0's authorization endpoint."""
    res = client.get("/auth/zer0/login")
    assert res.status_code == 302
    url = urlsplit(res.headers["Location"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == f"{config.CHATBOT0_ZER0_ISSUER}/authorize"
    return {k: v[0] for k, v in parse_qs(url.query).items()}


def finish(client, params, **query):
    res = client.get("/auth/zer0/callback", query_string=query)
    assert res.status_code == 302
    return res.headers["Location"]


def sign_in(client, fake_zer0, **claims):
    params = start(client)
    code = fake_zer0.add_code(params, **claims)
    return finish(client, params, code=code, state=params["state"])


def me(client):
    res = client.get("/api/auth/me")
    return res.get_json() if res.status_code == 200 else None


# ---------------------------------------------------------------- the authorization request


def test_the_redirect_to_zer0_carries_pkce_state_nonce_and_the_tenant(client, fake_zer0):
    params = start(client)
    assert params["response_type"] == "code"
    assert params["client_id"] == "chatbot0"
    assert params["redirect_uri"] == "https://chatbot0.example/auth/zer0/callback"
    assert params["scope"] == "openid email profile"
    assert params["code_challenge_method"] == "S256"
    assert params["tenant"] == "smalltech"
    assert len(params["state"]) >= 32 and len(params["nonce"]) >= 32
    assert len(params["code_challenge"]) == 43  # base64url of a SHA-256, no padding
    assert start(client)["state"] != params["state"]  # fresh every time


def test_the_code_exchange_uses_client_secret_basic_and_the_pkce_verifier(client, fake_zer0):
    params = start(client)
    code = fake_zer0.add_code(params, roles=["admin"], email=f"root@{DOMAIN}", sub="u_root")
    assert finish(client, params, code=code, state=params["state"]) == "/admin/"
    sent = fake_zer0.token_requests[-1]
    assert sent["authorization"] == "Basic " + base64.b64encode(b"chatbot0:test-client-secret").decode()
    form = sent["form"]
    assert form["grant_type"] == "authorization_code" and form["code"] == code
    assert form["redirect_uri"] == params["redirect_uri"]
    digest = hashlib.sha256(form["code_verifier"].encode()).digest()
    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == params["code_challenge"]


# ---------------------------------------------------------------- roles -> chatbot0 accounts


def test_a_zer0_admin_becomes_a_chatbot0_admin_with_its_own_session(client, fake_zer0, smalltech):
    assert sign_in(client, fake_zer0, roles=["admin"], email=f"root@{DOMAIN}", sub="u_root") == "/admin/"
    body = me(client)
    assert body["user"]["is_admin"] is True and body["user"]["email"] == f"root@{DOMAIN}"
    assert body["user"]["tenant_id"] == smalltech["id"]
    user = repository.find_user_by_zer0_sub("u_root")
    assert user["password_hash"] is None  # no password: Zer0 is the only way in
    assert client.get("/api/admin/tenants").status_code == 200
    # CSRF is intact: a state-changing call needs the session's token
    assert client.post("/api/auth/logout", json={}).status_code == 403
    assert client.post("/api/auth/logout", json={}, headers={"X-CSRF-Token": body["csrf"]}).status_code == 200
    assert me(client) is None


def test_a_zer0_editor_becomes_smalltech_staff_with_lead_access(client, fake_zer0):
    assert sign_in(client, fake_zer0, roles=["editor"], email=f"ed@{DOMAIN}", sub="u_ed") == "/dashboard/"
    assert me(client)["user"]["is_admin"] is False
    assert client.get("/api/leads").status_code == 200
    assert client.get("/api/admin/tenants").status_code == 403


def test_a_zer0_viewer_gets_no_web_session(client, fake_zer0):
    location = sign_in(client, fake_zer0, roles=["viewer"], email=f"view@{DOMAIN}", sub="u_view")
    assert location == "/login/?zer0_error=viewer"
    assert me(client) is None
    assert repository.find_user_by_email(f"view@{DOMAIN}") is None


def test_no_role_for_chatbot0_gets_no_session(client, fake_zer0):
    assert sign_in(client, fake_zer0, roles=[], email=f"none@{DOMAIN}") == "/login/?zer0_error=no_access"
    assert me(client) is None


def test_the_role_follows_zer0_on_every_sign_in_and_a_change_ends_other_sessions(client, app, fake_zer0):
    sign_in(client, fake_zer0, roles=["admin"], email=f"flip@{DOMAIN}", sub="u_flip")
    assert me(client)["user"]["is_admin"] is True
    other = app.test_client()
    sign_in(other, fake_zer0, roles=["editor"], email=f"flip@{DOMAIN}", sub="u_flip")
    assert me(other)["user"]["is_admin"] is False
    assert me(client) is None  # the admin session ended with the demotion
    sign_in(client, fake_zer0, roles=["editor"], email=f"flip@{DOMAIN}", sub="u_flip")
    assert me(other) is not None  # no change, no sign-out


def test_an_existing_smalltech_password_user_is_linked_by_email(client, fake_zer0, smalltech):
    old = repository.create_user(smalltech["id"], f"old@{DOMAIN}", generate_password_hash(PASSWORD), True)
    sign_in(client, fake_zer0, roles=["admin"], email=f"OLD@{DOMAIN}", sub="u_old")
    assert me(client)["user"]["id"] == old["id"]
    assert repository.find_user(old["id"])["zer0_sub"] == "u_old"


def test_a_customer_account_with_the_same_email_is_never_taken_over(client, fake_zer0, customer_tenant):
    customer = repository.create_user(customer_tenant, f"cust@{DOMAIN}", generate_password_hash(PASSWORD))
    location = sign_in(client, fake_zer0, roles=["admin"], email=f"cust@{DOMAIN}", sub="u_cust")
    assert location == "/login/?zer0_error=customer_account"
    assert me(client) is None
    after = repository.find_user(customer["id"])
    assert after["is_admin"] is False and after["zer0_sub"] is None


def test_an_email_linked_to_another_zer0_user_is_refused(client, fake_zer0):
    sign_in(client, fake_zer0, roles=["admin"], email=f"twin@{DOMAIN}", sub="u_one")
    client.post("/api/auth/logout", json={}, headers={"X-CSRF-Token": me(client)["csrf"]})
    assert sign_in(client, fake_zer0, roles=["admin"], email=f"twin@{DOMAIN}", sub="u_two").endswith("conflict")
    assert me(client) is None


# ---------------------------------------------------------------- refused callbacks


def test_state_mismatch_is_refused_and_the_attempt_is_used_up(client, fake_zer0):
    params = start(client)
    code = fake_zer0.add_code(params, email=f"st@{DOMAIN}")
    assert finish(client, params, code=code, state="forged") == "/login/?zer0_error=state"
    assert me(client) is None
    assert finish(client, params, code=code, state=params["state"]) == "/login/?zer0_error=expired"
    assert me(client) is None


def test_a_callback_without_a_started_sign_in_is_refused(client, fake_zer0):
    assert finish(client, {}, code="x", state="y") == "/login/?zer0_error=expired"


def test_a_callback_from_another_browser_is_refused(client, app, fake_zer0):
    """Login CSRF: the state lives in the browser's own session, so a code and state made elsewhere do nothing."""
    params = start(app.test_client())
    code = fake_zer0.add_code(params, email=f"csrf@{DOMAIN}")
    start(client)
    assert finish(client, params, code=code, state=params["state"]) == "/login/?zer0_error=state"


def test_nonce_mismatch_is_refused(client, fake_zer0):
    params = start(client)
    code = fake_zer0.add_code({**params, "nonce": "another-nonce"}, email=f"nonce@{DOMAIN}")
    assert finish(client, params, code=code, state=params["state"]) == "/login/?zer0_error=token"
    assert me(client) is None


def test_a_wrong_pkce_verifier_fails_the_exchange(client, fake_zer0):
    params = start(client)
    code = fake_zer0.add_code({**params, "code_challenge": "A" * 43}, email=f"pkce@{DOMAIN}")
    assert finish(client, params, code=code, state=params["state"]) == "/login/?zer0_error=exchange"
    assert me(client) is None


@pytest.mark.parametrize("problem", ["unknown_code", "server_error", "wrong_secret", "unreachable"])
def test_code_exchange_failure_is_refused(client, fake_zer0, monkeypatch, problem):
    params = start(client)
    code = fake_zer0.add_code(params, email=f"ex@{DOMAIN}")
    if problem == "unknown_code":
        code = "not-a-code"
    elif problem == "server_error":
        fake_zer0.token_status = 500
    elif problem == "wrong_secret":
        monkeypatch.setattr(config, "CHATBOT0_ZER0_CLIENT_SECRET", "wrong")
    else:
        from auth import zer0

        zer0.issuer().endpoint("token_endpoint")  # discovery cached; then the token endpoint is gone
        zer0.issuer()._discovery["token_endpoint"] = "http://127.0.0.1:9/token"
    assert finish(client, params, code=code, state=params["state"]) == "/login/?zer0_error=exchange"
    assert me(client) is None


def test_zer0_refusing_the_sign_in_is_reported(client, fake_zer0):
    params = start(client)
    assert finish(client, params, error="access_denied", state=params["state"]) == "/login/?zer0_error=denied"


@pytest.mark.parametrize(
    "claims",
    [
        {"tenant": "acme"},
        {"aud": "sales0"},
        {"iss": "https://evil.example"},
        {"email_verified": False},
        {"typ": "zer0-identity"},
        {"iat": 1_000_000_000},  # long expired
    ],
)
def test_an_id_token_that_does_not_verify_is_refused(client, fake_zer0, claims):
    assert sign_in(client, fake_zer0, email=f"bad@{DOMAIN}", **claims) == "/login/?zer0_error=token"
    assert me(client) is None


def test_an_id_token_with_a_bad_signature_is_refused(client, fake_zer0):
    params = start(client)
    code = fake_zer0.add_code(params, email=f"sig@{DOMAIN}")
    fake_zer0.codes[code]["id_token"] = fake_zer0.mint(
        rogue=True, drop=("typ",), nonce=params["nonce"], email_verified=True, roles=["admin"]
    )
    assert finish(client, params, code=code, state=params["state"]) == "/login/?zer0_error=token"


# ---------------------------------------------------------------- staff vs customers on the password login


def test_status_offers_zer0_and_no_shared_password_setup(client, fake_zer0):
    body = client.get("/api/auth/status").get_json()
    assert body == {"needs_bootstrap": False, "zer0_login": True, "zer0_login_url": "/auth/zer0/login"}


def test_without_zer0_settings_the_login_is_unchanged(client, monkeypatch):
    monkeypatch.setattr(config, "CHATBOT0_ZER0_CLIENT_SECRET", "")
    assert client.get("/auth/zer0/login").status_code == 404
    assert client.get("/auth/zer0/callback?code=x&state=y").status_code == 404
    assert client.get("/api/auth/status").get_json()["zer0_login"] is False


def test_staff_password_login_is_off_while_zer0_is_on_but_customers_keep_it(
    client, monkeypatch, fake_zer0, smalltech, customer_tenant
):
    repository.create_user(smalltech["id"], f"staff@{DOMAIN}", generate_password_hash(PASSWORD), True)
    repository.create_user(customer_tenant, f"owner@{DOMAIN}", generate_password_hash(PASSWORD))
    staff = client.post("/api/auth/login", json={"email": f"staff@{DOMAIN}", "password": PASSWORD})
    assert staff.status_code == 403 and "Zer0" in staff.get_json()["error"]
    assert me(client) is None
    customer = client.post("/api/auth/login", json={"email": f"owner@{DOMAIN}", "password": PASSWORD})
    assert customer.status_code == 200
    # break-glass
    monkeypatch.setattr(config, "CHATBOT0_LEGACY_LOGIN", True)
    assert client.post("/api/auth/login", json={"email": f"staff@{DOMAIN}", "password": PASSWORD}).status_code == 200


def test_shared_password_setup_is_off_while_zer0_is_on(client, monkeypatch, fake_zer0):
    monkeypatch.setattr(config, "CHATBOT0_ADMIN_PASSWORD", "setup-secret")
    body = {"password": "setup-secret", "email": f"boot@{DOMAIN}", "new_password": PASSWORD}
    res = client.post("/api/auth/bootstrap", json=body)
    assert res.status_code == 403 and "Zer0" in res.get_json()["error"]
    assert repository.find_user_by_email(f"boot@{DOMAIN}") is None

"""Staff display names: the Zer0 `name` claim is stored on every sign-in and shown by /api/auth/me.

Real local database. Needs `users.display_name` (added by inbox/schema.py at startup).
"""

import pytest
from conftest import sign_in as start_session

from auth import repository, staff
from core import db_pool

EMAIL = "namer@display-name-test.invalid"


@pytest.fixture(autouse=True)
def _clean(app, monkeypatch):
    monkeypatch.setattr(app, "secret_key", "test-secret")

    def wipe():
        with db_pool.get_connection() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM users WHERE email LIKE %s", ("%@display-name-test.invalid",))

    wipe()
    yield
    wipe()


def claims(**extra):
    return {"sub": "u_display", "email": EMAIL, "roles": ["editor"], **extra}


def test_sign_in_stores_the_name():
    user = staff.sign_in(claims(name="Asha Rao"))
    assert user["display_name"] == "Asha Rao"
    assert repository.find_user(user["id"])["display_name"] == "Asha Rao"


def test_a_changed_name_updates_it():
    staff.sign_in(claims(name="Asha Rao"))
    user = staff.sign_in(claims(name="Asha R. Rao"))
    assert repository.find_user(user["id"])["display_name"] == "Asha R. Rao"


@pytest.mark.parametrize("missing", [{}, {"name": ""}, {"name": "   "}, {"name": None}, {"name": 42}])
def test_a_missing_or_blank_name_keeps_the_previous_one(missing):
    staff.sign_in(claims(name="Asha Rao"))
    user = staff.sign_in(claims(**missing))
    assert user["display_name"] == "Asha Rao"
    assert repository.find_user(user["id"])["display_name"] == "Asha Rao"


def test_no_name_at_all_stays_null():
    user = staff.sign_in(claims())
    assert user["display_name"] is None


def test_the_name_is_trimmed_and_capped():
    assert staff.sign_in(claims(name="  Asha Rao \n"))["display_name"] == "Asha Rao"
    user = staff.sign_in(claims(name="x" * 250))
    assert user["display_name"] == "x" * 100


def test_set_display_name_and_unknown_user():
    user = staff.sign_in(claims())
    assert repository.set_display_name(user["id"], "Ravi")["display_name"] == "Ravi"
    assert repository.set_display_name(user["id"], None)["display_name"] is None
    assert repository.set_display_name(-1, "Nobody") is None


def test_auth_me_shows_display_name_string_or_null(client):
    user = staff.sign_in(claims(name="Asha Rao"))
    start_session(client, EMAIL)
    assert client.get("/api/auth/me").get_json()["user"]["display_name"] == "Asha Rao"
    repository.set_display_name(user["id"], None)
    body = client.get("/api/auth/me").get_json()
    assert "display_name" in body["user"] and body["user"]["display_name"] is None

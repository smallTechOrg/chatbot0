"""Rotating CHATBOT0_SECRET_KEY: the previous key still decrypts, and stored values move to the current key."""

import logging
import uuid

import pytest

from core import config, crypto, db_pool, key_rotation

OLD, NEW = "rotation-test-old-key", "rotation-test-new-key"
PLAIN = "plain-SECRET-value-42"


def _keys(monkeypatch, current, previous=""):
    monkeypatch.setattr(config, "CHATBOT0_SECRET_KEY", current)
    monkeypatch.setattr(config, "CHATBOT0_SECRET_KEY_PREVIOUS", previous)


def _encrypted_with(monkeypatch, key, value=PLAIN):
    _keys(monkeypatch, key)
    return crypto.encrypt(value)


# ---------------------------------------------------------------- decrypt falls back to the previous key


def test_decrypt_falls_back_to_the_previous_key(monkeypatch):
    old_token = _encrypted_with(monkeypatch, OLD)
    _keys(monkeypatch, NEW, OLD)
    assert crypto.decrypt(old_token) == PLAIN
    assert crypto.rotation_in_progress()


def test_encrypt_uses_the_current_key(monkeypatch):
    _keys(monkeypatch, NEW, OLD)
    token = crypto.encrypt(PLAIN)
    _keys(monkeypatch, NEW)
    assert crypto.decrypt(token) == PLAIN
    _keys(monkeypatch, OLD)
    with pytest.raises(crypto.InvalidToken):
        crypto.decrypt(token)


def test_without_the_previous_key_old_values_are_unreadable(monkeypatch):
    old_token = _encrypted_with(monkeypatch, OLD)
    _keys(monkeypatch, NEW)
    assert not crypto.rotation_in_progress()
    with pytest.raises(crypto.InvalidToken):
        crypto.decrypt(old_token)


def test_a_value_on_neither_key_is_unreadable(monkeypatch):
    other = _encrypted_with(monkeypatch, "some-third-key")
    _keys(monkeypatch, NEW, OLD)
    with pytest.raises(crypto.InvalidToken):
        crypto.decrypt(other)
    with pytest.raises(crypto.InvalidToken):
        crypto.reencrypt(other)


def test_previous_equal_to_current_is_no_rotation(monkeypatch):
    _keys(monkeypatch, NEW, NEW)
    assert not crypto.rotation_in_progress()


def test_reencrypt_leaves_current_values_alone(monkeypatch):
    current = _encrypted_with(monkeypatch, NEW)
    old = _encrypted_with(monkeypatch, OLD)
    _keys(monkeypatch, NEW, OLD)
    assert crypto.reencrypt(current) is None
    rewritten = crypto.reencrypt(old)
    _keys(monkeypatch, NEW)
    assert crypto.decrypt(rewritten) == PLAIN


def test_session_signing_uses_the_current_key_only(monkeypatch):
    _keys(monkeypatch, NEW, OLD)
    with_previous = crypto.session_signing_key()
    _keys(monkeypatch, NEW)
    assert crypto.session_signing_key() == with_previous


# ---------------------------------------------------------------- the re-encryption pass


@pytest.fixture
def conn():
    """A connection in a transaction that is rolled back; every encrypted column starts empty."""
    with db_pool.get_connection() as c:
        with c.cursor() as cur:
            cur.execute("DELETE FROM whatsapp_connections")
            cur.execute("DELETE FROM ai_provider_settings")
            cur.execute("UPDATE tenants SET slack_webhook_enc = NULL")
        yield c
        c.rollback()


def _insert_connection(cur, access_enc, secret_enc):
    cid = uuid.uuid4().hex
    cur.execute(
        "INSERT INTO whatsapp_connections (id, phone_number_id, domain_key, access_token_enc, app_secret_enc, "
        "verify_token) VALUES (%s, %s, 'ROTATION_TEST', %s, %s, 'v')",
        (cid, uuid.uuid4().hex, access_enc, secret_enc),
    )
    return cid


def _insert_tenant(cur, slack_enc):
    cur.execute(
        "INSERT INTO tenants (name, slack_webhook_enc) VALUES (%s, %s) RETURNING id",
        (f"rotation-{uuid.uuid4().hex[:6]}", slack_enc),
    )
    return cur.fetchone()[0]


def _all_values(cur):
    values = []
    for table, _key, columns in key_rotation.ENCRYPTED_COLUMNS:
        for column in columns:
            cur.execute(f"SELECT {column} FROM {table} WHERE {column} IS NOT NULL")
            values += [r[0] for r in cur.fetchall()]
    return values


def _as_dict(results):
    return {name: (c.reencrypted, c.current, c.undecryptable) for name, c in results.items()}


def test_the_pass_rewrites_every_column_with_the_current_key(monkeypatch, conn):
    old = _encrypted_with(monkeypatch, OLD)
    new = _encrypted_with(monkeypatch, NEW)
    stranger = _encrypted_with(monkeypatch, "some-third-key")
    with conn.cursor() as cur:
        _insert_connection(cur, old, old)
        _insert_connection(cur, new, old)
        _insert_tenant(cur, old)
        bad_tenant = _insert_tenant(cur, stranger)
        cur.execute(
            "INSERT INTO ai_provider_settings (id, base_url, api_key_enc, model) VALUES (1, 'https://x.test', %s, 'm')",
            (old,),
        )

    _keys(monkeypatch, NEW, OLD)
    assert _as_dict(key_rotation.reencrypt_all(conn)) == {
        "whatsapp_connections.access_token_enc": (1, 1, 0),
        "whatsapp_connections.app_secret_enc": (2, 0, 0),
        "tenants.slack_webhook_enc": (1, 0, 1),
        "ai_provider_settings.api_key_enc": (1, 0, 0),
    }

    # Idempotent: a second run finds everything on the current key.
    assert _as_dict(key_rotation.reencrypt_all(conn)) == {
        "whatsapp_connections.access_token_enc": (0, 2, 0),
        "whatsapp_connections.app_secret_enc": (0, 2, 0),
        "tenants.slack_webhook_enc": (0, 1, 1),
        "ai_provider_settings.api_key_enc": (0, 1, 0),
    }

    # Every value but the undecryptable one now opens with the new key alone; that one is untouched.
    _keys(monkeypatch, NEW)
    with conn.cursor() as cur:
        values = _all_values(cur)
        assert values.count(stranger) == 1
        assert [crypto.decrypt(v) for v in values if v != stranger] == [PLAIN] * 6
        cur.execute("SELECT slack_webhook_enc FROM tenants WHERE id = %s", (bad_tenant,))
        assert cur.fetchone()[0] == stranger


def test_startup_pass_runs_only_while_rotating_and_logs_counts_only(monkeypatch, world, caplog):
    tenant = world.tenant("Rotation")
    old = _encrypted_with(monkeypatch, OLD)
    with db_pool.get_connection() as c, c.cursor() as cur:
        cur.execute("UPDATE tenants SET slack_webhook_enc = %s WHERE id = %s", (old, tenant["id"]))

    def stored():
        with db_pool.get_connection() as c, c.cursor() as cur:
            cur.execute("SELECT slack_webhook_enc FROM tenants WHERE id = %s", (tenant["id"],))
            return cur.fetchone()[0]

    caplog.set_level(logging.INFO, logger="core.key_rotation")

    # Not rotating: nothing is touched.
    _keys(monkeypatch, NEW)
    with db_pool.get_connection() as c:
        key_rotation.reencrypt_on_startup(c)
    assert stored() == old

    _keys(monkeypatch, NEW, OLD)
    with db_pool.get_connection() as c:
        key_rotation.reencrypt_on_startup(c)
    rewritten = stored()
    assert rewritten != old
    _keys(monkeypatch, NEW)
    assert crypto.decrypt(rewritten) == PLAIN

    assert "tenants.slack_webhook_enc: re-encrypted=" in caplog.text
    for secret in (PLAIN, OLD, NEW, old, rewritten):
        assert secret not in caplog.text

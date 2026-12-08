"""
Builders for the inbox tests (used by test/inbox/* of every slice): a tenant with a domain, a WhatsApp connection,
conversations (through the real record_inbound, or in bulk), users, and removal of everything afterwards.

Loaded as a plugin by test/conftest.py: a second conftest.py in test/inbox would shadow the root one.

Use the `inbox_world` fixture:

    def test_x(inbox_world):
        tenant = inbox_world.tenant("acme")                      # {"id", "key"} (a domain key the tenant owns)
        conn = inbox_world.connection(tenant["key"])             # whatsapp_connections row (dict with id, ...)
        conv = inbox_world.conversation(conn, "919876543210", name="Asha K", text="hello")   # conversation dict
        user = inbox_world.user(tenant["id"], display_name="Asha K")                        # users row + display_name
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from core import db_pool


@pytest.fixture(scope="session", autouse=True)
def _inbox_schema():
    """The inbox tables exist (the app's bootstrap makes them; this waits for it and makes sure)."""
    from core import schema

    schema.init_db()
    with db_pool.get_connection() as conn:
        present = conn.execute("SELECT to_regclass('wa_conversations')").fetchone()[0]
        if present is None:
            schema.ensure_tenancy_tables_exist(conn)
            schema.ensure_inbox_tables(conn)


class InboxWorld:
    """Builds inbox fixtures on top of the TenantWorld (`world`) and removes them afterwards."""

    def __init__(self, world):
        self.world = world
        self.connection_ids: list[str] = []
        self.conversation_ids: list[int] = []

    def tenant(self, name: str = "inbox", enabled: bool = True) -> dict:
        """A tenant that owns one new domain key. Returns {"id", "key"}."""
        return self.world.tenant(name, enabled=enabled)

    def user(self, tenant_id: int, email: str | None = None, display_name: str | None = None, admin: bool = False):
        """A Zer0-linked users row (keys include id, email, display_name), as the service layer receives it."""
        email = email or f"u{uuid.uuid4().hex[:8]}@inbox-test.invalid"
        user = self.world.user(tenant_id, email, admin)
        with db_pool.get_connection() as conn:
            conn.execute("UPDATE users SET display_name = %s WHERE id = %s", (display_name, user["id"]))
        return {**user, "display_name": display_name}

    def connection(self, domain_key: str, display_number: str | None = "+91 99999 00000") -> dict:
        """A whatsapp_connections row (fake credentials). Keys: id, phone_number_id, domain_key, display_number."""
        row = {
            "id": str(uuid.uuid4()),
            "phone_number_id": str(int(uuid.uuid4().int % 10**15)),
            "domain_key": domain_key,
            "display_number": display_number,
        }
        with db_pool.get_connection() as conn:
            conn.execute(
                "INSERT INTO whatsapp_connections (id, phone_number_id, domain_key, display_number, verified_name, "
                "access_token_enc, app_secret_enc, verify_token) VALUES (%s, %s, %s, %s, 'Test Co', 'x', 'x', 'v')",
                (row["id"], row["phone_number_id"], domain_key, display_number),
            )
        self.connection_ids.append(row["id"])
        return row

    def conversation(
        self, connection: dict, wa_id: str | None = None, name: str | None = None, text: str | None = "hello"
    ) -> dict:
        """A conversation created by one real inbound text message; returns repository.get_conversation()."""
        from inbox import repository

        wa_id = wa_id or f"91{uuid.uuid4().int % 10**10:010d}"
        inbound = repository.record_inbound(connection, wa_id, name, f"wamid.{uuid.uuid4().hex}", "text", text)
        self.conversation_ids.append(inbound.conversation_id)
        return repository.get_conversation(inbound.conversation_id)

    def inbound(self, conversation: dict, text: str = "again", kind: str = "text"):
        """Another customer message in an existing conversation (real record_inbound). Returns Inbound."""
        from inbox import repository

        connection = {
            "id": conversation["connection_id"],
            "phone_number_id": conversation["phone_number_id"],
            "domain_key": conversation["domain_key"],
        }
        return repository.record_inbound(
            connection, conversation["wa_id"], None, f"wamid.{uuid.uuid4().hex}", kind, text
        )

    def bulk_conversations(self, connection: dict, count: int, tie_every: int = 7) -> list[int]:
        """`count` conversations with distinct senders; every `tie_every`-th shares its last_message_at with the
        previous one (exercises the id tiebreak). Newest message = highest index. Returns their ids."""
        from whatsapp.service import session_id_for

        base = datetime.now(UTC) - timedelta(days=1)
        tenant_id = self._tenant_of(connection["domain_key"])
        ids = []
        with db_pool.get_connection() as conn, conn.cursor() as cur:
            for i in range(count):
                wa_id = f"9170{uuid.uuid4().int % 10**8:08d}{i:02d}"
                at = base + timedelta(seconds=i - (i % tie_every == 0 and i > 0))
                cur.execute(
                    "INSERT INTO wa_conversations (session_id, connection_id, phone_number_id, wa_id, tenant_id, "
                    "domain_key, last_message_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                    (
                        session_id_for(connection["phone_number_id"], wa_id),
                        connection["id"],
                        connection["phone_number_id"],
                        wa_id,
                        tenant_id,
                        connection["domain_key"],
                        at,
                        at,
                    ),
                )
                ids.append(cur.fetchone()[0])
        self.conversation_ids.extend(ids)
        return ids

    def _tenant_of(self, domain_key: str) -> int | None:
        with db_pool.get_connection() as conn:
            row = conn.execute("SELECT tenant_id FROM domains WHERE key = %s ORDER BY id LIMIT 1", (domain_key,))
            found = row.fetchone()
            return found[0] if found else None

    def send_bot(self, conversation: dict, body: str = "bot says hi", wamid: str | None = None) -> int:
        """A bot message claimed under the conversation's current mode_version and marked accepted. Returns its id."""
        from inbox import repository

        current = repository.get_conversation(conversation["id"])
        message_id = repository.claim_bot_message(current["id"], current["mode_version"], body)
        assert message_id is not None, "the bot gate refused (the chat is not in bot mode)"
        repository.mark_sent(message_id, True, wamid or f"wamid.{uuid.uuid4().hex}", None, None)
        return message_id

    def backdate_inbound(self, conversation_id: int, hours: float) -> None:
        """Pretend the customer's latest message is `hours` old (the 24-hour window)."""
        with db_pool.get_connection() as conn:
            conn.execute(
                "UPDATE wa_conversations SET last_inbound_at = clock_timestamp() - %s * interval '1 hour' "
                "WHERE id = %s",
                (hours, conversation_id),
            )

    def cleanup(self) -> None:
        with db_pool.get_connection() as conn:
            conn.execute("DELETE FROM wa_conversations WHERE id = ANY(%s)", (self.conversation_ids,))
            conn.execute("DELETE FROM wa_conversations WHERE connection_id = ANY(%s)", (self.connection_ids,))
            conn.execute("DELETE FROM whatsapp_connections WHERE id = ANY(%s)", (self.connection_ids,))


@pytest.fixture
def inbox_world(world):
    """An InboxWorld (see the module docstring); everything it built is removed afterwards."""
    built = InboxWorld(world)
    yield built
    built.cleanup()

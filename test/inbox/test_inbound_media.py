"""A customer's image, voice note, video or document through the webhook: recorded, saved privately, shown (fake
Graph, local storage folder or a stubbed Cloud Storage client, real Postgres)."""

import uuid

import pytest
from fake_storage import FakeStorage

from core import config, db_pool
from inbox import media_store
from inbox import repository as inbox_repo
from whatsapp import client, service
from whatsapp.client import GraphResult

WA_ID = "917000000888"
JPEG = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 190  # 48 KiB-ish
PDF = b"%PDF-1.4\n" + b"p" * 20000


class World:
    def __init__(self, conn, inbox_world):
        self.conn, self.inbox_world = conn, inbox_world
        self.files = {}  # media id -> (mime, bytes, filename)
        self.fail_info = set()
        self.fail_download = set()
        self.drop_after = {}  # media id -> bytes delivered before the connection drops
        self.sent = []
        self.calls = []

    def webhook(self, kind, media_id, mime=None, filename=None, caption=None, wamid=None):
        wamid = wamid or f"wamid.{uuid.uuid4().hex}"
        body = {"id": media_id}
        for key, value in (("mime_type", mime), ("filename", filename), ("caption", caption)):
            if value:
                body[key] = value
        message = {"from": WA_ID, "id": wamid, "type": kind, kind: body}
        service.handle_payload(
            self.conn,
            {
                "object": "whatsapp_business_account",
                "entry": [
                    {
                        "changes": [
                            {
                                "field": "messages",
                                "value": {
                                    "metadata": {"phone_number_id": self.conn["phone_number_id"]},
                                    "messages": [message],
                                },
                            }
                        ]
                    }
                ],
            },
        )
        return wamid

    def conversation(self):
        with db_pool.get_connection() as c:
            row = c.execute(
                "SELECT id FROM wa_conversations WHERE phone_number_id = %s AND wa_id = %s",
                (self.conn["phone_number_id"], WA_ID),
            ).fetchone()
        return inbox_repo.get_conversation(row[0])

    def messages(self):
        return [r for r in reversed(inbox_repo.thread(self.conversation()["id"], None, 100)) if r["direction"] == "in"]


@pytest.fixture
def world_(monkeypatch, inbox_world, tmp_path):
    tenant = inbox_world.tenant("media")
    row = inbox_world.connection(tenant["key"])
    w = World({**row, "access_token": "tok", "app_secret": "sec"}, inbox_world)
    w.tenant = tenant
    monkeypatch.setattr(config, "MEDIA_BUCKET", "")
    monkeypatch.setattr(config, "MEDIA_LOCAL_DIR", str(tmp_path / "media"))

    def info(media_id, token):
        w.calls.append(("info", media_id))
        if media_id in w.fail_info or media_id not in w.files:
            return GraphResult(False, error="HTTP 400: Unsupported get request (code 100)", code=100)
        mime, data, _ = w.files[media_id]
        return GraphResult(
            True, {"id": media_id, "url": f"http://graph.test/dl/{media_id}", "mime_type": mime, "file_size": len(data)}
        )

    def download(url, token):
        media_id = url.rsplit("/", 1)[-1]
        w.calls.append(("download", media_id))
        if media_id in w.fail_download:
            return GraphResult(False, error="HTTP 404: media download refused"), None
        data = w.files[media_id][1]

        def chunks():
            drop = w.drop_after.get(media_id)
            for i in range(0, len(data), 10000):
                if drop is not None and i >= drop:
                    raise ConnectionError("dropped")
                yield data[i : i + 10000]

        return GraphResult(True, {}), chunks()

    def send_text(pnid, token, to, body):
        w.sent.append(body)
        return GraphResult(True, {"messages": [{"id": f"wamid.out.{uuid.uuid4().hex}"}]})

    monkeypatch.setattr(client, "media_info", info)
    monkeypatch.setattr(client, "download_media", download)
    monkeypatch.setattr(service, "send_text", send_text)
    monkeypatch.setattr(service, "notify_whatsapp_problem", lambda c, err: None)
    yield w


def test_inbound_image_is_recorded_and_stored(world_, tmp_path):
    world_.files["m-img"] = ("image/jpeg", JPEG, None)
    world_.webhook("image", "m-img", mime="image/jpeg", caption="My receipt")
    (msg,) = world_.messages()
    conv = world_.conversation()
    assert msg["kind"] == "image" and msg["body"] == "My receipt" and msg["status"] == "received"
    assert msg["media_status"] == "stored" and msg["media_size"] == len(JPEG) and msg["media_mime"] == "image/jpeg"
    assert msg["media_id"] == "m-img" and msg["media_filename"] == "image.jpg"
    tenant_id = world_.tenant["id"]
    assert msg["media_object"] == f"media/{tenant_id}/{conv['id']}/{msg['id']}/image.jpg"
    assert b"".join(media_store.open_stream(msg["media_object"])) == JPEG
    assert inbox_repo._preview("image", "My receipt") == "[Photo] My receipt"
    assert world_.sent == [service.TEXT_ONLY_REPLY]  # bot mode: the text-only notice, as before


def test_document_keeps_its_file_name_and_preview(world_):
    world_.files["first"] = ("image/jpeg", JPEG, None)
    world_.webhook("image", "first", mime="image/jpeg")
    inbox_repo.set_mode(world_.conversation()["id"], "human", world_.inbox_world.user(world_.tenant["id"]), "button")
    world_.files["m-pdf"] = ("application/pdf", PDF, "Order 12 (final).pdf")
    world_.webhook("document", "m-pdf", mime="application/pdf", filename="Order 12 (final).pdf")
    msg = world_.messages()[-1]
    assert msg["media_filename"] == "Order 12 (final).pdf"
    assert msg["media_object"].endswith("/Order_12__final_.pdf")
    assert world_.conversation()["last_message_preview"] == "[Document] Order 12 (final).pdf"


def test_voice_note_is_an_audio_message(world_):
    world_.files["m-aud"] = ("audio/ogg; codecs=opus", b"OggS" + b"a" * 5000, None)
    world_.webhook("audio", "m-aud", mime="audio/ogg; codecs=opus")
    (msg,) = world_.messages()
    assert msg["kind"] == "audio" and msg["media_status"] == "stored" and msg["media_filename"] == "audio.ogg"
    assert msg["media_mime"] == "audio/ogg; codecs=opus"


def test_human_mode_saves_the_file_and_sends_nothing(world_):
    world_.files["m1"] = ("image/jpeg", JPEG, None)
    world_.webhook("image", "m1", mime="image/jpeg")
    user = world_.inbox_world.user(world_.tenant["id"], display_name="Asha")
    inbox_repo.set_mode(world_.conversation()["id"], "human", user, "button")
    world_.sent.clear()
    world_.files["m2"] = ("image/png", b"\x89PNG\r\n\x1a\n" + b"x" * 100, None)
    world_.webhook("image", "m2", mime="image/png")
    assert world_.sent == []
    assert [m["media_status"] for m in world_.messages()] == ["stored", "stored"]
    assert world_.conversation()["needs_reply"] is True


def test_failed_lookup_leaves_failed_and_the_chat_keeps_working(world_):
    world_.fail_info.add("m-bad")
    world_.files["m-bad"] = ("image/jpeg", JPEG, None)
    world_.webhook("image", "m-bad", mime="image/jpeg")
    (msg,) = world_.messages()
    assert msg["media_status"] == "failed" and msg["media_object"] is None
    assert world_.sent == [service.TEXT_ONLY_REPLY]  # the answer still went out


def test_dropped_download_leaves_failed_and_no_object(world_, tmp_path):
    world_.files["m-drop"] = ("application/pdf", PDF, "a.pdf")
    world_.drop_after["m-drop"] = 10000
    world_.webhook("document", "m-drop", mime="application/pdf", filename="a.pdf")
    (msg,) = world_.messages()
    assert msg["media_status"] == "failed"
    assert not list((tmp_path / "media").rglob("*.pdf"))


def test_too_large_declared_by_meta_is_not_downloaded(world_, monkeypatch):
    monkeypatch.setattr(config, "MEDIA_MAX_BYTES", 1000)
    world_.files["big"] = ("video/mp4", b"x" * 5000, None)
    world_.webhook("video", "big", mime="video/mp4")
    (msg,) = world_.messages()
    assert msg["media_status"] == "too_large" and msg["media_object"] is None
    assert ("download", "big") not in world_.calls


def test_too_large_found_while_streaming_keeps_nothing(world_, monkeypatch):
    monkeypatch.setattr(config, "MEDIA_MAX_BYTES", 15000)
    world_.files["big2"] = ("application/pdf", PDF, "a.pdf")
    original = client.media_info
    monkeypatch.setattr(
        client,
        "media_info",
        lambda m, t: GraphResult(True, {**original(m, t).data, "file_size": None}),  # Meta did not say the size
    )
    world_.webhook("document", "big2", mime="application/pdf", filename="a.pdf")
    (msg,) = world_.messages()
    assert msg["media_status"] == "too_large" and msg["media_object"] is None


def test_storage_failure_is_failed_not_an_error(world_, monkeypatch):
    fake = FakeStorage()
    fake.broken = True
    monkeypatch.setattr(config, "MEDIA_BUCKET", "missing-bucket")
    monkeypatch.setattr(media_store, "_client", lambda: fake)
    world_.files["m1"] = ("image/jpeg", JPEG, None)
    world_.webhook("image", "m1", mime="image/jpeg")
    (msg,) = world_.messages()
    assert msg["media_status"] == "failed"
    assert world_.sent == [service.TEXT_ONLY_REPLY]


def test_cloud_storage_object_names(world_, monkeypatch):
    fake = FakeStorage()
    monkeypatch.setattr(config, "MEDIA_BUCKET", "chatbot0-test")
    monkeypatch.setattr(media_store, "_client", lambda: fake)
    world_.files["m1"] = ("image/jpeg", JPEG, None)
    world_.webhook("image", "m1", mime="image/jpeg")
    (msg,) = world_.messages()
    conv = world_.conversation()
    assert list(fake.objects) == [f"media/{world_.tenant['id']}/{conv['id']}/{msg['id']}/image.jpg"]
    assert fake.objects[msg["media_object"]] == (JPEG, "image/jpeg")


def test_location_and_unsupported_have_no_file(world_):
    service.handle_payload(
        world_.conn,
        {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "metadata": {"phone_number_id": world_.conn["phone_number_id"]},
                                "messages": [
                                    {
                                        "from": WA_ID,
                                        "id": "wamid.loc1" + uuid.uuid4().hex,
                                        "type": "location",
                                        "location": {},
                                    }
                                ],
                            },
                        }
                    ]
                }
            ],
        },
    )
    (msg,) = world_.messages()
    assert msg["kind"] == "location" and msg["media_status"] is None
    assert world_.calls == []


def test_a_redelivered_media_message_is_downloaded_once(world_):
    world_.files["m1"] = ("image/jpeg", JPEG, None)
    wamid = world_.webhook("image", "m1", mime="image/jpeg")
    world_.webhook("image", "m1", mime="image/jpeg", wamid=wamid)
    assert world_.calls.count(("download", "m1")) == 1
    assert len(world_.messages()) == 1


def test_a_mime_with_a_line_break_is_not_kept():
    from inbox import media

    assert media.clean_mime("image/png\r\n;a=b") is None
    assert media.clean_mime("audio/ogg; codecs=opus") == "audio/ogg; codecs=opus"

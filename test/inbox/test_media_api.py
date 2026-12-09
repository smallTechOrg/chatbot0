"""GET /api/inbox/media/<id> and POST /api/inbox/conversations/<id>/media: authorization and tenant rule, headers,
lazy re-fetch, ranges, upload validation and limits, the send order, storage and Meta failures (fake Graph, stubbed
Cloud Storage or a temp folder, real Postgres)."""

import io
import uuid
import zipfile

import pytest
from conftest import sign_in
from fake_storage import FakeStorage

from core import config, crypto, db_pool
from inbox import media_store
from inbox import repository as repo
from whatsapp import client
from whatsapp.client import GraphResult

BASE = "/api/inbox"
JPEG = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 190
PNG = b"\x89PNG\r\n\x1a\n" + b"n" * 3000
PDF = b"%PDF-1.4\n" + b"p" * 20000


def docx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", "<w/>")
    return buf.getvalue()


@pytest.fixture
def graph(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CHATBOT0_SECRET_KEY", "unit-test-secret-key")
    monkeypatch.setattr(config, "MEDIA_BUCKET", "")
    monkeypatch.setattr(config, "MEDIA_LOCAL_DIR", str(tmp_path / "media"))
    state = {"calls": [], "files": {}, "upload": None, "send": None, "uploaded": [], "sent": [], "info_fail": False}

    def info(media_id, token):
        state["calls"].append(("info", media_id))
        if state["info_fail"] or media_id not in state["files"]:
            return GraphResult(False, error="HTTP 404: gone", code=100)
        mime, data = state["files"][media_id]
        return GraphResult(True, {"url": f"http://graph.test/dl/{media_id}", "mime_type": mime, "file_size": len(data)})

    def download(url, token):
        media_id = url.rsplit("/", 1)[-1]
        state["calls"].append(("download", media_id))
        data = state["files"][media_id][1]
        return GraphResult(True, {}), iter([data[i : i + 5000] for i in range(0, len(data), 5000)])

    def upload(pnid, token, filename, content_type, data):
        body = data.read() if hasattr(data, "read") else data
        state["calls"].append(("upload", filename))
        state["uploaded"].append({"pnid": pnid, "filename": filename, "type": content_type, "bytes": body})
        return state["upload"] or GraphResult(True, {"id": f"media.{uuid.uuid4().hex[:8]}"})

    def send(pnid, token, to, kind, media_id, caption=None, filename=None):
        state["calls"].append(("send", kind))
        state["sent"].append({"to": to, "kind": kind, "id": media_id, "caption": caption, "filename": filename})
        return state["send"] or GraphResult(True, {"messages": [{"id": f"wamid.{uuid.uuid4().hex}"}]})

    monkeypatch.setattr(client, "media_info", info)
    monkeypatch.setattr(client, "download_media", download)
    monkeypatch.setattr(client, "upload_media", upload)
    monkeypatch.setattr(client, "send_media", send)
    return state


def credentials(connection: dict) -> dict:
    with db_pool.get_connection() as conn:
        conn.execute(
            "UPDATE whatsapp_connections SET access_token_enc = %s, app_secret_enc = %s WHERE id = %s",
            (crypto.encrypt("EAAtoken"), crypto.encrypt("secret"), connection["id"]),
        )
    return connection


@pytest.fixture
def setup(inbox_world, world, graph):
    a, b = inbox_world.tenant("A"), inbox_world.tenant("B")
    return {
        "a": a,
        "b": b,
        "conn_a": credentials(inbox_world.connection(a["key"])),
        "conn_b": credentials(inbox_world.connection(b["key"])),
        "asha": inbox_world.user(a["id"], "asha@media-test.invalid", display_name="Asha K"),
        "bela": inbox_world.user(b["id"], "bela@media-test.invalid", display_name="Bela"),
        "root": inbox_world.user(a["id"], "root@media-test.invalid", display_name="Root", admin=True),
    }


def as_user(app, user):
    http = app.test_client()
    return http, {"X-CSRF-Token": sign_in(http, user["email"])}


def chat(inbox_world, world, connection, **kwargs):
    conversation = inbox_world.conversation(connection, **kwargs)
    world.sessions.append(conversation["session_id"])
    return conversation


def put_file(conv, kind, mime, data, filename, direction="in", media_id=None, status="stored"):
    """A message with a stored file, as the webhook or a send leaves it."""
    with db_pool.get_connection() as c:
        message_id = c.execute(
            "INSERT INTO wa_messages (conversation_id, direction, sender, kind, status, media_id, media_mime, "
            "media_filename, media_status) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                conv["id"],
                direction,
                "customer" if direction == "in" else "human",
                kind,
                "received",
                media_id,
                mime,
                filename,
                status,
            ),
        ).fetchone()[0]
    key = media_store.make_key(conv["tenant_id"], conv["id"], message_id, filename)
    if data is not None:
        size = media_store.put_stream(key, iter([data]), mime, 10**8)
        repo.set_media(message_id, None, None, None, size, key, status)
    return message_id


# -- reading ---------------------------------------------------------------------------------------------------


def test_serves_the_identical_bytes_with_safe_headers(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    mid = put_file(conv, "image", "image/jpeg", JPEG, "photo.jpg")
    http, _ = as_user(app, setup["asha"])
    resp = http.get(f"{BASE}/media/{mid}")
    assert resp.status_code == 200 and resp.data == JPEG
    h = resp.headers
    assert h["Content-Type"] == "image/jpeg" and h["Content-Length"] == str(len(JPEG))
    assert h["Content-Disposition"] == 'inline; filename="photo.jpg"'
    assert h["Cache-Control"] == "private, max-age=3600" and h["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in h["Content-Security-Policy"]


def test_documents_download_and_active_types_never_render_inline(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, _ = as_user(app, setup["asha"])
    pdf = put_file(conv, "document", "application/pdf", PDF, "Order 1.pdf")
    resp = http.get(f"{BASE}/media/{pdf}")
    assert resp.headers["Content-Disposition"] == 'attachment; filename="Order_1.pdf"'
    for mime, name in (("image/svg+xml", "x.svg"), ("text/html", "x.html"), ("application/javascript", "x.js")):
        mid = put_file(conv, "document", mime, b"<script>alert(1)</script>", name)
        got = http.get(f"{BASE}/media/{mid}")
        assert got.headers["Content-Disposition"].startswith("attachment;"), mime
        assert got.headers["X-Content-Type-Options"] == "nosniff"
    audio = put_file(conv, "audio", "audio/ogg; codecs=opus", b"OggS" + b"a" * 100, "audio.ogg")
    assert http.get(f"{BASE}/media/{audio}").headers["Content-Disposition"].startswith("inline;")


def test_requires_sign_in(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    mid = put_file(conv, "image", "image/jpeg", JPEG, "photo.jpg")
    assert app.test_client().get(f"{BASE}/media/{mid}").status_code == 401


def test_another_tenant_gets_404_an_admin_sees_all(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    mid = put_file(conv, "image", "image/jpeg", JPEG, "photo.jpg")
    http, _ = as_user(app, setup["bela"])
    assert http.get(f"{BASE}/media/{mid}").status_code == 404
    assert http.get(f"{BASE}/media/{mid}").data != JPEG
    http, _ = as_user(app, setup["root"])
    assert http.get(f"{BASE}/media/{mid}").data == JPEG


@pytest.mark.parametrize("mid", [0, -1, 999999999999, 2**70])
def test_unknown_ids_are_404(app, setup, graph, mid):
    http, _ = as_user(app, setup["asha"])
    assert http.get(f"{BASE}/media/{mid}").status_code == 404


def test_a_message_without_a_file_is_404(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, _ = as_user(app, setup["asha"])
    text_id = repo.thread(conv["id"], None, 5)[0]["id"]
    assert http.get(f"{BASE}/media/{text_id}").status_code == 404


def test_range_requests_for_players(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    data = bytes(range(256)) * 40
    mid = put_file(conv, "audio", "audio/mpeg", data, "a.mp3")
    http, _ = as_user(app, setup["asha"])
    part = http.get(f"{BASE}/media/{mid}", headers={"Range": "bytes=100-199"})
    assert part.status_code == 206 and part.data == data[100:200]
    assert part.headers["Content-Range"] == f"bytes 100-199/{len(data)}"
    tail = http.get(f"{BASE}/media/{mid}", headers={"Range": "bytes=-50"})
    assert tail.status_code == 206 and tail.data == data[-50:]
    open_end = http.get(f"{BASE}/media/{mid}", headers={"Range": f"bytes={len(data) - 10}-"})
    assert open_end.data == data[-10:]
    assert http.get(f"{BASE}/media/{mid}", headers={"Range": "bytes=99999-"}).status_code == 416
    assert http.get(f"{BASE}/media/{mid}", headers={"Range": "bytes=0-1,5-6"}).data == data
    assert http.get(f"{BASE}/media/{mid}", headers={"Range": "garbage"}).data == data


def test_a_missing_file_is_fetched_from_meta_once_more(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    mid = put_file(conv, "image", "image/jpeg", None, "image.jpg", media_id="m77", status="failed")
    graph["files"]["m77"] = ("image/jpeg", JPEG)
    http, _ = as_user(app, setup["asha"])
    resp = http.get(f"{BASE}/media/{mid}")
    assert resp.status_code == 200 and resp.data == JPEG
    row = repo.get_message(mid)
    assert row["media_status"] == "stored" and row["media_size"] == len(JPEG) and row["media_object"]
    assert http.get(f"{BASE}/media/{mid}").data == JPEG
    assert graph["calls"].count(("download", "m77")) == 1  # the second view reads our copy


def test_refetch_failing_is_502_media_unavailable_and_stays_retryable(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    mid = put_file(conv, "image", "image/jpeg", None, "image.jpg", media_id="m78", status="failed")
    graph["files"]["m78"] = ("image/jpeg", JPEG)
    graph["info_fail"] = True
    http, _ = as_user(app, setup["asha"])
    resp = http.get(f"{BASE}/media/{mid}")
    assert resp.status_code == 502 and resp.get_json()["code"] == "media_unavailable"
    assert repo.get_message(mid)["media_status"] == "failed"
    graph["info_fail"] = False
    assert http.get(f"{BASE}/media/{mid}").data == JPEG


def test_an_object_lost_from_storage_is_fetched_again(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    mid = put_file(conv, "image", "image/jpeg", JPEG, "image.jpg", media_id="m79")
    media_store.delete(repo.get_message(mid)["media_object"])
    graph["files"]["m79"] = ("image/jpeg", JPEG)
    http, _ = as_user(app, setup["asha"])
    assert http.get(f"{BASE}/media/{mid}").data == JPEG


def test_too_large_is_404_with_a_reason(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    mid = put_file(conv, "video", "video/mp4", None, "video.mp4", media_id="big", status="too_large")
    http, _ = as_user(app, setup["asha"])
    resp = http.get(f"{BASE}/media/{mid}")
    assert resp.status_code == 404 and resp.get_json()["code"] == "too_large"
    assert graph["calls"] == []


def test_storage_down_is_502_and_text_endpoints_still_work(app, setup, graph, inbox_world, world, monkeypatch):
    conv = chat(inbox_world, world, setup["conn_a"])
    mid = put_file(conv, "image", "image/jpeg", JPEG, "photo.jpg")
    fake = FakeStorage()
    fake.broken = True
    monkeypatch.setattr(config, "MEDIA_BUCKET", "gone-bucket")
    monkeypatch.setattr(media_store, "_client", lambda: fake)
    monkeypatch.setattr(
        client, "send_text", lambda *a, **k: GraphResult(True, {"messages": [{"id": "wamid.t1" + uuid.uuid4().hex}]})
    )
    http, csrf = as_user(app, setup["asha"])
    resp = http.get(f"{BASE}/media/{mid}")
    assert resp.status_code == 502 and resp.get_json()["code"] == "media_unavailable"
    thread = http.get(f"{BASE}/conversations/{conv['id']}")
    assert thread.status_code == 200
    sent = http.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "Still works"}, headers=csrf)
    assert sent.status_code == 201 and sent.get_json()["message"]["status"] == "accepted"


def test_messages_carry_media_json_and_no_storage_details(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    mid = put_file(conv, "document", "application/pdf", PDF, "Order 1.pdf")
    http, _ = as_user(app, setup["asha"])
    messages = http.get(f"{BASE}/conversations/{conv['id']}").get_json()["messages"]
    media = next(m for m in messages if m["id"] == mid)["media"]
    assert media == {
        "url": f"/api/inbox/media/{mid}",
        "mime": "application/pdf",
        "filename": "Order 1.pdf",
        "size": len(PDF),
        "status": "stored",
    }
    assert next(m for m in messages if m["kind"] == "text")["media"] is None
    assert "media_object" not in str(messages) and "gs://" not in str(messages)


# -- sending ---------------------------------------------------------------------------------------------------


def post_file(http, csrf, conv_id, name, data, caption=None, ctype="application/octet-stream"):
    form = {"file": (io.BytesIO(data), name, ctype)}
    if caption is not None:
        form["caption"] = caption
    return http.post(
        f"{BASE}/conversations/{conv_id}/media", data=form, headers=csrf, content_type="multipart/form-data"
    )


def test_send_image_with_caption_takes_over_stores_uploads_sends(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"], wa_id="919876543210")
    http, csrf = as_user(app, setup["asha"])
    resp = post_file(http, csrf, conv["id"], "photo.jpg", JPEG, "Your parcel", "image/jpeg")
    assert resp.status_code == 201
    data = resp.get_json()
    message = data["message"]
    assert (
        data["conversation"]["mode"] == "human"
        and data["conversation"]["last_message_preview"] == "[Photo] Your parcel"
    )
    assert message["kind"] == "image" and message["body"] == "Your parcel" and message["status"] == "accepted"
    assert message["sender"] == "human" and message["sender_name"] == "Asha K"
    assert message["media"]["status"] == "stored" and message["media"]["size"] == len(JPEG)
    assert graph["calls"] == [("upload", "photo.jpg"), ("send", "image")]
    assert graph["uploaded"][0]["bytes"] == JPEG and graph["uploaded"][0]["type"] == "image/jpeg"
    sent = graph["sent"][0]
    assert (
        sent["to"] == "919876543210"
        and sent["kind"] == "image"
        and sent["caption"] == "Your parcel"
        and sent["filename"] is None
    )
    assert sent["id"] == repo.get_message(message["id"])["media_id"]
    row = repo.get_message(message["id"])
    assert row["media_object"] == f"media/{setup['a']['id']}/{conv['id']}/{message['id']}/photo.jpg"
    assert b"".join(media_store.open_stream(row["media_object"])) == JPEG
    assert http.get(message["media"]["url"]).data == JPEG  # staff can view what they sent


def test_send_pdf_carries_the_file_name(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    resp = post_file(http, csrf, conv["id"], "Invoice 7.pdf", PDF)
    assert resp.status_code == 201
    message = resp.get_json()["message"]
    assert message["kind"] == "document" and message["body"] is None
    assert graph["sent"][0]["kind"] == "document" and graph["sent"][0]["filename"] == "Invoice 7.pdf"
    assert graph["uploaded"][0]["type"] == "application/pdf"
    assert resp.get_json()["conversation"]["last_message_preview"] == "[Document] Invoice 7.pdf"


def test_send_docx_and_text(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    assert post_file(http, csrf, conv["id"], "memo.docx", docx_bytes()).status_code == 201
    assert post_file(http, csrf, conv["id"], "notes.txt", "héllo\nworld".encode()).status_code == 201
    assert post_file(http, csrf, conv["id"], "pic.png", PNG).status_code == 201


@pytest.mark.parametrize(
    "name,data,error",
    [
        ("virus.exe", b"MZ" + b"\x00" * 100, "can't be sent on WhatsApp"),
        ("archive.zip", b"PK\x03\x04" + b"0" * 100, "can't be sent on WhatsApp"),
        ("page.html", b"<html></html>", "can't be sent on WhatsApp"),
        ("noext", b"hello", "can't be sent on WhatsApp"),
        ("logo.svg", b"<svg/>", "can't be sent on WhatsApp"),
        ("anim.gif", b"GIF89a" + b"0" * 50, "can't be sent on WhatsApp"),
        ("fake.pdf", b"MZ\x90\x00" + b"x" * 100, "doesn't look like a real PDF"),
        ("fake.jpg", PNG, "doesn't look like a real JPG"),
        ("fake.png", JPEG, "doesn't look like a real PNG"),
        ("fake.docx", b"PK\x03\x04" + b"junk" * 50, "doesn't look like a real DOCX"),
        ("fake.txt", b"MZ" + b"\x00\x01" * 50, "doesn't look like a real TXT"),
        ("fake.xls", PDF, "doesn't look like a real XLS"),
        ("empty.pdf", b"", "empty"),
    ],
)
def test_refused_files_send_and_record_nothing(app, setup, graph, inbox_world, world, name, data, error):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    resp = post_file(http, csrf, conv["id"], name, data, ctype="application/pdf")
    assert resp.status_code == 400 and error in resp.get_json()["error"]
    assert graph["calls"] == []
    assert repo.get_conversation(conv["id"])["mode"] == "bot"
    assert len(repo.thread(conv["id"], None, 10)) == 1


def test_a_zip_renamed_to_docx_without_office_parts_is_refused(app, setup, graph, inbox_world, world):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("evil.exe", b"MZ")
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    assert post_file(http, csrf, conv["id"], "x.docx", buf.getvalue()).status_code == 400


def test_over_the_limit_is_413_before_any_graph_call(app, setup, graph, inbox_world, world, monkeypatch):
    monkeypatch.setattr(config, "MEDIA_UPLOAD_MAX_BYTES", 100_000)
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    resp = post_file(http, csrf, conv["id"], "big.pdf", b"%PDF-1.4\n" + b"x" * 200_000)
    assert resp.status_code == 413 and "too large" in resp.get_json()["error"]
    assert graph["calls"] == [] and repo.get_conversation(conv["id"])["mode"] == "bot"


def test_a_20_mib_upload_is_refused_with_the_real_limit(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    resp = post_file(http, csrf, conv["id"], "big.pdf", b"%PDF-1.4\n" + b"x" * (20 * 1024 * 1024))
    assert resp.status_code == 413 and "16 MB" in resp.get_json()["error"]
    assert graph["calls"] == []


def test_an_image_over_5_mb_is_refused(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    resp = post_file(http, csrf, conv["id"], "big.jpg", JPEG + b"x" * (6 * 1024 * 1024))
    assert resp.status_code == 413 and "5 MB" in resp.get_json()["error"] and graph["calls"] == []


def test_caption_too_long_and_missing_file(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    assert post_file(http, csrf, conv["id"], "a.pdf", PDF, "c" * 1025).status_code == 400
    resp = http.post(
        f"{BASE}/conversations/{conv['id']}/media",
        data={"caption": "x"},
        headers=csrf,
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400 and graph["calls"] == []


def test_window_closed_is_409_and_nothing_is_stored(app, setup, graph, inbox_world, world, tmp_path):
    conv = chat(inbox_world, world, setup["conn_a"])
    inbox_world.backdate_inbound(conv["id"], 30)
    http, csrf = as_user(app, setup["asha"])
    resp = post_file(http, csrf, conv["id"], "a.pdf", PDF)
    assert resp.status_code == 409 and resp.get_json()["code"] == "window_closed"
    assert graph["calls"] == [] and not (tmp_path / "media").exists()


def test_another_tenant_cannot_send_into_the_chat(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["bela"])
    resp = post_file(http, csrf, conv["id"], "a.pdf", PDF)
    assert resp.status_code == 404 and graph["calls"] == []


def test_csrf_and_sign_in_are_required(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    http, _ = as_user(app, setup["asha"])
    assert post_file(http, {}, conv["id"], "a.pdf", PDF).status_code in (401, 403)
    assert post_file(app.test_client(), {}, conv["id"], "a.pdf", PDF).status_code == 401
    assert graph["calls"] == []


def test_storage_failure_is_502_nothing_is_sent_and_text_still_works(
    app, setup, graph, inbox_world, world, monkeypatch
):
    conv = chat(inbox_world, world, setup["conn_a"])
    fake = FakeStorage()
    fake.broken = True
    monkeypatch.setattr(config, "MEDIA_BUCKET", "gone-bucket")
    monkeypatch.setattr(media_store, "_client", lambda: fake)
    monkeypatch.setattr(
        client, "send_text", lambda *a, **k: GraphResult(True, {"messages": [{"id": "wamid.t2" + uuid.uuid4().hex}]})
    )
    http, csrf = as_user(app, setup["asha"])
    resp = post_file(http, csrf, conv["id"], "a.pdf", PDF)
    assert resp.status_code == 502 and resp.get_json()["code"] == "storage_unavailable"
    assert graph["calls"] == []
    failed = [m for m in repo.thread(conv["id"], None, 10) if m["kind"] == "document"]
    assert len(failed) == 1 and failed[0]["status"] == "failed" and failed[0]["media_status"] == "failed"
    ok = http.post(f"{BASE}/conversations/{conv['id']}/messages", json={"text": "Hello"}, headers=csrf)
    assert ok.status_code == 201 and ok.get_json()["message"]["status"] == "accepted"


def test_meta_upload_refusal_marks_the_message_failed(app, setup, graph, inbox_world, world):
    graph["upload"] = GraphResult(False, error="HTTP 400: (#100) file type not supported EAAtoken", code=100)
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    resp = post_file(http, csrf, conv["id"], "a.pdf", PDF)
    assert resp.status_code == 201
    message = resp.get_json()["message"]
    assert message["status"] == "failed" and message["error_code"] == 100 and "EAAtoken" not in message["error"]
    assert graph["calls"] == [("upload", "a.pdf")]  # not sent
    assert repo.get_message(message["id"])["media_status"] == "stored"  # our copy is kept


def test_meta_send_refusal_outside_window_hint(app, setup, graph, inbox_world, world):
    graph["send"] = GraphResult(False, error="HTTP 400: (#131047) Re-engagement message (code 131047)", code=131047)
    conv = chat(inbox_world, world, setup["conn_a"])
    http, csrf = as_user(app, setup["asha"])
    message = post_file(http, csrf, conv["id"], "a.pdf", PDF).get_json()["message"]
    assert message["status"] == "failed" and message["error_code"] == 131047 and message["hint"]


def test_removed_connection_is_409(app, setup, graph, inbox_world, world):
    conv = chat(inbox_world, world, setup["conn_a"])
    with db_pool.get_connection() as c:
        c.execute(
            "UPDATE whatsapp_connections SET access_token_enc = 'not-encrypted' WHERE id = %s", (setup["conn_a"]["id"],)
        )
    http, csrf = as_user(app, setup["asha"])
    resp = post_file(http, csrf, conv["id"], "a.pdf", PDF)
    assert resp.status_code == 409 and resp.get_json()["code"] == "no_connection" and graph["calls"] == []

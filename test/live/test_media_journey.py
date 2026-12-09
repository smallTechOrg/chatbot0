"""
Images and files in the inbox end to end over HTTP (phase 3): a customer's photo, voice note and PDF through the
signed webhook, the private download endpoint, tenant isolation, a failed download that heals on the next view, and
staff sending an image and a PDF through a fake Graph (upload, then send). No WhatsApp message is sent for real.
"""

import logging

import pytest

from live.harness import FAKE_JPEG, FAKE_OGG, FAKE_PDF, wait_for
from whatsapp import service


@pytest.fixture(autouse=True)
def only_media(monkeypatch):
    """The bot's reply (and the LLM) is not what this journey is about: the text-only notice needs no model."""
    monkeypatch.setattr(service, "draft_reply", lambda *a, **k: "unused")


def test_media_journey(live_world, inbox_world, tmp_path, monkeypatch, caplog):
    from core import config

    caplog.set_level(logging.INFO)
    monkeypatch.setattr(config, "MEDIA_BUCKET", "")
    monkeypatch.setattr(config, "MEDIA_LOCAL_DIR", str(tmp_path / "media"))
    live = live_world
    graph = live.graph
    api = live.api()
    wa_id = live.new_customer()

    # (1) the customer sends a photo, a voice note and a PDF: kept privately, shown in the thread
    live.customer_sends_media(wa_id, "image", "cust-img", "image/jpeg", FAKE_JPEG, caption="My receipt")
    live.customer_sends_media(wa_id, "audio", "cust-aud", "audio/ogg; codecs=opus", FAKE_OGG)
    live.customer_sends_media(wa_id, "document", "cust-pdf", "application/pdf", FAKE_PDF, filename="Order 12.pdf")
    cid = live.conversation_id(wa_id)
    thread = {m["kind"]: m for m in api.thread(cid)["messages"] if m["direction"] == "in"}
    assert set(thread) == {"image", "audio", "document"}
    assert thread["image"]["body"] == "My receipt"
    for kind, message in thread.items():
        assert message["media"]["status"] == "stored", kind
        assert message["media"]["url"] == f"/api/inbox/media/{message['id']}"
    assert thread["document"]["media"]["filename"] == "Order 12.pdf"
    assert "[INBOX] action=media_download" in caplog.text

    photo = api.get(f"/media/{thread['image']['id']}")
    assert photo.status_code == 200 and photo.content == FAKE_JPEG
    assert photo.headers["Content-Type"] == "image/jpeg" and photo.headers["Content-Disposition"].startswith("inline")
    assert photo.headers["X-Content-Type-Options"] == "nosniff" and "private" in photo.headers["Cache-Control"]
    voice = api.get(f"/media/{thread['audio']['id']}", headers={"Range": "bytes=0-9"})
    assert voice.status_code == 206 and voice.content == FAKE_OGG[:10]
    pdf = api.get(f"/media/{thread['document']['id']}")
    assert pdf.content == FAKE_PDF and pdf.headers["Content-Disposition"] == 'attachment; filename="Order_12.pdf"'

    # (2) another tenant cannot see it; neither can anyone who is not signed in
    other = inbox_world.tenant("other-live")
    outsider = inbox_world.user(other["id"], display_name="Outsider")
    assert live.api(outsider).get(f"/media/{thread['image']['id']}").status_code == 404
    import requests

    assert requests.get(f"{live.server.url}/api/inbox/media/{thread['image']['id']}", timeout=30).status_code == 401

    # (3) a download that fails is shown as failed, and the next view fetches it again
    live.graph.fail_media_download = True
    live.customer_sends_media(wa_id, "image", "cust-flaky", "image/jpeg", FAKE_JPEG[:5000])
    flaky = next(m for m in api.thread(cid)["messages"] if m["media"] and m["media"]["status"] == "failed")
    live.graph.fail_media_download = False
    again = api.get(f"/media/{flaky['id']}")
    assert again.status_code == 200 and again.content == FAKE_JPEG[:5000]
    assert next(m for m in api.thread(cid)["messages"] if m["id"] == flaky["id"])["media"]["status"] == "stored"

    # (4) staff take over and send an image with a caption, then a PDF
    resp = api.post_file(cid, "photo.jpg", FAKE_JPEG, caption="Your parcel")
    assert resp.status_code == 201, resp.text
    sent_image = resp.json()["message"]
    assert resp.json()["conversation"]["mode"] == "human"
    assert sent_image["kind"] == "image" and sent_image["body"] == "Your parcel" and sent_image["status"] == "accepted"
    upload = graph.uploads[-1]
    assert upload["bytes"] == FAKE_JPEG and upload["filename"] == "photo.jpg" and upload["type"] == "image/jpeg"
    assert upload["token"] == "EAAlive-test-token"
    sent = graph.media_sent[-1]
    assert sent["to"] == wa_id and sent["type"] == "image" and sent["media_id"] == upload["id"]
    assert sent["caption"] == "Your parcel"

    resp = api.post_file(cid, "Invoice 7.pdf", FAKE_PDF)
    assert resp.status_code == 201, resp.text
    sent_pdf = resp.json()["message"]
    assert graph.media_sent[-1]["type"] == "document" and graph.media_sent[-1]["filename"] == "Invoice 7.pdf"
    assert graph.media_sent[-1]["media_id"] == graph.uploads[-1]["id"]
    live.status(graph.media_sent[-1]["wamid"], "delivered")
    shown = wait_for(
        lambda: next(
            (m for m in api.thread(cid)["messages"] if m["id"] == sent_pdf["id"] and m["status"] == "delivered"), None
        )
    )
    assert shown["media"]["filename"] == "Invoice 7.pdf"
    assert api.get(f"/media/{sent_pdf['id']}").content == FAKE_PDF

    # (5) refusals send nothing: over 16 MB, a .zip, an .exe, a PDF that is not one
    before = (len(graph.uploads), len(graph.media_sent))
    big = api.post_file(cid, "big.pdf", b"%PDF-1.4\n" + b"x" * (20 * 1024 * 1024))
    assert big.status_code == 413 and "16 MB" in big.json()["error"]
    assert api.post_file(cid, "x.zip", b"PK\x03\x04" + b"0" * 100).status_code == 400
    assert api.post_file(cid, "x.exe", b"MZ" + b"\x00" * 100).status_code == 400
    assert api.post_file(cid, "x.pdf", b"MZ" + b"\x00" * 100).status_code == 400
    assert (len(graph.uploads), len(graph.media_sent)) == before

    # (6) with the window closed a file is refused like text
    inbox_world.backdate_inbound(cid, 30)
    closed = api.post_file(cid, "late.pdf", FAKE_PDF)
    assert closed.status_code == 409 and closed.json()["code"] == "window_closed"
    assert (len(graph.uploads), len(graph.media_sent)) == before

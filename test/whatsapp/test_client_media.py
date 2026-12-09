"""whatsapp/client.py media calls against a tiny fake Graph server (real HTTP, nothing leaves the machine)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from core import config
from whatsapp import client

JPEG = b"\xff\xd8\xff\xe0" + b"j" * 3_000_000  # more than one 1 MiB chunk


class Handler(BaseHTTPRequestHandler):
    log: list = []

    def log_message(self, *args):
        pass

    def _json(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        Handler.log.append(("GET", self.path, self.headers.get("Authorization")))
        if self.path.startswith("/v25.0/") and self.path.endswith("/m1"):
            self._json(
                200,
                {"id": "m1", "url": f"http://127.0.0.1:{self.server.server_port}/file/m1", "mime_type": "image/jpeg"},
            )
        elif self.path == "/file/m1":
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(JPEG)))
            self.end_headers()
            self.wfile.write(JPEG)
        elif self.path == "/file/gone":
            self._json(404, {})
        else:
            self._json(400, {"error": {"message": "Unsupported get request", "code": 100}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        Handler.log.append(
            ("POST", self.path, self.headers.get("Authorization"), self.headers.get("Content-Type"), raw)
        )
        if self.path.endswith("/media"):
            self._json(200, {"id": "up1"})
        else:
            self._json(200, {"messages": [{"id": "wamid.1"}]})


@pytest.fixture
def graph(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Handler.log = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "WHATSAPP_GRAPH_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(client.requests, "request", requests.api.request)  # undo the conftest guard: local server
    yield server
    server.shutdown()


def test_media_info_and_streamed_download(graph):
    info = client.media_info("m1", "TOK")
    assert info.ok and info.data["mime_type"] == "image/jpeg"
    result, chunks = client.download_media(info.data["url"], "TOK")
    assert result.ok
    parts = list(chunks)
    assert len(parts) >= 3 and max(len(p) for p in parts) <= client.MEDIA_CHUNK
    assert b"".join(parts) == JPEG
    assert ("GET", "/file/m1", "Bearer TOK") in Handler.log


def test_download_failures_return_a_result_not_an_exception(graph):
    result, chunks = client.download_media(f"http://127.0.0.1:{graph.server_port}/file/gone", "TOK")
    assert not result.ok and chunks is None and "404" in result.error
    assert "TOK" not in result.error
    missing = client.media_info("nope", "TOK")
    assert not missing.ok and missing.code == 100


def test_download_refuses_an_address_that_is_not_meta(graph):
    for url in ("http://evil.example/x", "https://evil.example/x", "file:///etc/passwd", "ftp://lookaside.fbsbx.com/x"):
        result, chunks = client.download_media(url, "TOK")
        assert not result.ok and chunks is None
    assert not any(entry[0] == "GET" and "evil" in entry[1] for entry in Handler.log)


def test_download_allows_meta_hosts():
    assert client._media_url_allowed("https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=1")
    assert client._media_url_allowed("https://scontent.xx.fbcdn.net/v/x")
    assert not client._media_url_allowed("http://lookaside.fbsbx.com/x")  # not TLS
    assert not client._media_url_allowed("https://fbsbx.com.evil.example/x")
    assert not client._media_url_allowed("https://evilfbsbx.com/x")


def test_download_network_error(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_GRAPH_BASE_URL", "http://127.0.0.1:9")  # nothing listens
    result, chunks = client.download_media("http://127.0.0.1:9/file", "TOK")
    assert not result.ok and chunks is None and result.error.startswith("network error")


def test_upload_media_sends_the_file_as_multipart(graph):
    result = client.upload_media("555", "TOK", "scan.pdf", "application/pdf", b"%PDF-1.4 body")
    assert result.ok and result.data["id"] == "up1"
    _, path, auth, ctype, raw = Handler.log[-1]
    assert path.endswith("/555/media") and auth == "Bearer TOK" and ctype.startswith("multipart/form-data")
    assert b'name="messaging_product"' in raw and b"whatsapp" in raw
    assert b'filename="scan.pdf"' in raw and b"%PDF-1.4 body" in raw and b"application/pdf" in raw


def test_send_media_payloads(graph):
    client.send_media("555", "TOK", "919876543210", "image", "up1", caption="Look")
    sent = json.loads(Handler.log[-1][4])
    assert (
        sent["type"] == "image" and sent["image"] == {"id": "up1", "caption": "Look"} and sent["to"] == "919876543210"
    )
    client.send_media("555", "TOK", "919876543210", "document", "up2", caption="Invoice", filename="inv.pdf")
    sent = json.loads(Handler.log[-1][4])
    assert sent["document"] == {"id": "up2", "caption": "Invoice", "filename": "inv.pdf"}
    client.send_media("555", "TOK", "919876543210", "image", "up3")
    assert json.loads(Handler.log[-1][4])["image"] == {"id": "up3"}


def test_redirects_are_not_followed_and_ids_are_checked(graph, monkeypatch):
    class Redirecting(Handler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9/internal")
            self.end_headers()

    graph.RequestHandlerClass = Redirecting
    result, chunks = client.download_media(f"http://127.0.0.1:{graph.server_port}/file/x", "TOK")
    assert not result.ok and chunks is None and "302" in result.error
    assert not client.media_info("../x?y=1", "TOK").ok

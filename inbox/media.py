"""
Keeping a private copy of a customer's file (capabilities/media.md): ask Meta where the media is, stream it into
`media_store`, and record the outcome on the message. Used right after a media message is recorded (the webhook
request) and again when someone opens a file that was not saved. Never raises: a failure is a status (`failed`,
`too_large`) and a log line, so a text chat is never affected by storage or Meta media trouble.
"""

from __future__ import annotations

import logging
import mimetypes
import re
import time
from collections.abc import Iterator

from core import config
from inbox import media_store
from inbox import repository as repo
from whatsapp import client

logger = logging.getLogger(__name__)

#: Longest a single download may take in total (each Graph call also has WHATSAPP_TIMEOUT).
DOWNLOAD_SECONDS = 60.0

_MIME = re.compile(r"^[a-z0-9][a-z0-9.+-]*/[a-z0-9][a-z0-9.+-]*([ \t]*;[ \t]*[a-z0-9._=\"+ -]{1,60})?$", re.IGNORECASE)
_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "audio/ogg": ".ogg",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/amr": ".amr",
    "video/mp4": ".mp4",
    "video/3gpp": ".3gp",
    "application/pdf": ".pdf",
}


def clean_mime(value: str | None) -> str | None:
    """A well-formed media type from Meta (parameters such as `codecs=opus` kept), else None."""
    text = (value or "").strip()
    return text if _MIME.match(text) else None


def default_filename(kind: str, mime: str | None) -> str:
    base = (mime or "").split(";")[0].strip().lower()
    ext = _EXTENSIONS.get(base) or mimetypes.guess_extension(base) or ""
    return f"{kind}{ext}"


def _bounded(chunks: Iterator[bytes], seconds: float) -> Iterator[bytes]:
    deadline = time.monotonic() + seconds
    try:
        for chunk in chunks:
            if time.monotonic() > deadline:
                raise TimeoutError("media download took too long")
            yield chunk
    finally:
        close = getattr(chunks, "close", None)
        if close:
            close()


def fetch_and_store(connection: dict, message: dict, tenant_id: int | None) -> str:
    """
    Download `message`'s media from Meta into storage and record the result. `connection` carries phone number and
    decrypted `access_token`; `message` is the wa_messages row (id, conversation_id, kind, media_id, media_mime,
    media_filename). Returns the new status: `stored`, `too_large` or `failed`.
    """
    started = time.monotonic()
    status, size = "failed", None
    mime, filename, key = clean_mime(message.get("media_mime")), message.get("media_filename"), None
    try:
        info = client.media_info(message["media_id"], connection["access_token"])
        if not info.ok:
            raise RuntimeError("media lookup refused")
        data = info.data or {}
        mime = clean_mime(data.get("mime_type")) or mime or "application/octet-stream"
        declared = data.get("file_size")
        if isinstance(declared, int) and declared > config.MEDIA_MAX_BYTES:
            status = "too_large"
        else:
            filename = media_store.display_name(filename) or default_filename(message["kind"], mime)
            key = media_store.make_key(tenant_id, message["conversation_id"], message["id"], filename)
            result, chunks = client.download_media(data.get("url") or "", connection["access_token"])
            if not result.ok or chunks is None:
                raise RuntimeError("media download refused")
            try:
                size = media_store.put_stream(key, _bounded(chunks, DOWNLOAD_SECONDS), mime, config.MEDIA_MAX_BYTES)
                status = "stored"
            except media_store.TooLarge:
                status, key = "too_large", None
    except Exception as exc:  # StorageUnavailable, a refused or dropped download, a bad answer: all "failed"
        logger.warning(f"[MEDIA] message={message.get('id')} not saved: {type(exc).__name__}: {exc}"[:300])
        status, size, key = "failed", None, None
    try:
        repo.set_media(message["id"], None, mime, filename, size, key, status)
    except Exception:
        logger.exception("[MEDIA] could not record the outcome")
    logger.info(
        f"[INBOX] action=media_download conversation={message.get('conversation_id')} "
        f"tenant={tenant_id if tenant_id is not None else '-'} user=- outcome={status} "
        f"latency_ms={int((time.monotonic() - started) * 1000)}"
    )
    return status

"""
Private object storage for the inbox's images and files (capabilities/media.md).

One interface, two backends chosen per call from the config:
- `MEDIA_BUCKET` set: Cloud Storage (the Cloud Run service account has object access to that one bucket);
- unset: a folder, `MEDIA_LOCAL_DIR` (development and tests).

Nothing here makes an object public or builds a URL: files leave only through the authenticated Flask endpoint.
Every transfer is streamed in chunks, so a file never has to fit in memory.

Keys look like `media/<tenant_id or 0>/<conversation_id>/<message_id>/<safe file name>` (`make_key`).
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import uuid
from collections.abc import Iterable, Iterator
from pathlib import Path

from core import config

logger = logging.getLogger(__name__)

CHUNK = 1024 * 1024  # 1 MiB

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")


class TooLarge(Exception):
    """The stream is longer than `max_bytes`; nothing is kept."""


class StorageUnavailable(Exception):
    """The backend cannot be used (bucket missing, no permission, network, disk). The message is safe to log."""


class NotStored(StorageUnavailable):
    """The backend works but has no object under this key."""


def safe_filename(name: str | None, fallback: str = "file") -> str:
    """A file name safe for a key and a header: `[^A-Za-z0-9._-]` -> `_`, max 100 chars, never empty or dotted-only."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = _UNSAFE.sub("_", base).strip(".")[-100:] if base else ""
    cleaned = cleaned.lstrip(".")
    return cleaned or fallback


def display_name(name: str | None) -> str | None:
    """The file name to show people: as sent, without path parts and control characters, at most 255 characters."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(ch for ch in base if ch.isprintable()).strip()
    return cleaned[-255:] or None


def make_key(tenant_id: int | None, conversation_id: int, message_id: int, filename: str | None) -> str:
    return f"media/{tenant_id or 0}/{conversation_id}/{message_id}/{safe_filename(filename)}"


def _check_key(key: str) -> None:
    parts = key.split("/")
    if not key or key.startswith("/") or any(p in ("", ".", "..") for p in parts) or "\\" in key or "\x00" in key:
        raise StorageUnavailable("invalid object key")


# -- local folder ----------------------------------------------------------------------------------------------


def _local_path(key: str) -> Path:
    _check_key(key)
    base = Path(config.MEDIA_LOCAL_DIR).resolve()
    path = (base / key).resolve()
    if base not in path.parents:
        raise StorageUnavailable("invalid object key")
    return path


def _local_put(key: str, chunks: Iterable[bytes], max_bytes: int) -> int:
    path = _local_path(key)
    tmp = path.with_name(f".{uuid.uuid4().hex}.part")
    size = 0
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "wb") as out:
            for chunk in chunks:
                size += len(chunk)
                if size > max_bytes:
                    raise TooLarge()
                out.write(chunk)
        os.replace(tmp, path)
    except OSError as exc:
        raise StorageUnavailable(f"local storage failed: {type(exc).__name__}") from exc
    finally:
        tmp.unlink(missing_ok=True)
    return size


def _local_open(key: str, offset: int, length: int | None) -> Iterator[bytes]:
    path = _local_path(key)
    try:
        handle = open(path, "rb")  # noqa: SIM115 (closed by the generator below)
    except FileNotFoundError as exc:
        raise NotStored(key) from exc
    except OSError as exc:
        raise StorageUnavailable(f"local storage failed: {type(exc).__name__}") from exc

    def read() -> Iterator[bytes]:
        remaining = length
        try:
            handle.seek(offset)
            while remaining is None or remaining > 0:
                chunk = handle.read(CHUNK if remaining is None else min(CHUNK, remaining))
                if not chunk:
                    return
                if remaining is not None:
                    remaining -= len(chunk)
                yield chunk
        finally:
            handle.close()

    return read()


# -- Cloud Storage ---------------------------------------------------------------------------------------------

_client_cache = None


def _client():
    """The Cloud Storage client (credentials from the runtime service account). Tests replace this function."""
    global _client_cache
    if _client_cache is None:
        from google.cloud import storage  # lazy: only deployed environments need it

        _client_cache = storage.Client()
    return _client_cache


def _blob(key: str):
    _check_key(key)
    return _client().bucket(config.MEDIA_BUCKET).blob(key)


def _gcs_error(exc: Exception) -> StorageUnavailable:
    return StorageUnavailable(f"cloud storage failed: {type(exc).__name__}")


def _gcs_put(key: str, chunks: Iterable[bytes], content_type: str, max_bytes: int) -> int:
    size = 0
    try:
        blob = _blob(key)
        too_large = False
        with blob.open("wb", content_type=content_type, chunk_size=CHUNK) as out:
            for chunk in chunks:
                size += len(chunk)
                if size > max_bytes:
                    too_large = True
                    break
                out.write(chunk)
        if too_large:
            try:
                blob.delete()
            except Exception:
                logger.warning("[MEDIA] could not remove an oversized upload")
            raise TooLarge()
    except (TooLarge, StorageUnavailable):
        raise
    except Exception as exc:
        # Includes errors raised by the chunk source: the caller sees them as a failed transfer. Closing the writer
        # finalizes what was sent so far, so remove that partial object.
        delete(key)
        raise _gcs_error(exc) from exc
    return size


def _gcs_open(key: str, offset: int, length: int | None) -> Iterator[bytes]:
    try:
        reader = _blob(key).open("rb", chunk_size=CHUNK)
        if offset:
            reader.seek(offset)
        first = reader.read(CHUNK if length is None else min(CHUNK, length))  # fails now, not mid-response
    except Exception as exc:
        if type(exc).__name__ == "NotFound":
            raise NotStored(key) from exc
        raise _gcs_error(exc) from exc

    def read() -> Iterator[bytes]:
        remaining = length
        chunk = first
        try:
            while chunk:
                if remaining is not None:
                    remaining -= len(chunk)
                yield chunk
                if remaining is not None and remaining <= 0:
                    return
                chunk = reader.read(CHUNK if remaining is None else min(CHUNK, remaining))
        finally:
            with contextlib.suppress(Exception):
                reader.close()

    return read()


def _gcs_exists(key: str) -> bool:
    try:
        return bool(_blob(key).exists())
    except Exception as exc:
        raise _gcs_error(exc) from exc


# -- public interface ------------------------------------------------------------------------------------------


def backend() -> str:
    return "gcs" if config.MEDIA_BUCKET else "local"


def put_stream(key: str, chunks: Iterable[bytes], content_type: str, max_bytes: int) -> int:
    """
    Store the chunks under *key*; returns the number of bytes. Raises TooLarge when they exceed *max_bytes* (nothing
    is kept) and StorageUnavailable when the backend fails (also when *chunks* itself raises: nothing is kept).
    """
    _check_key(key)
    if config.MEDIA_BUCKET:
        return _gcs_put(key, chunks, content_type, max_bytes)
    try:
        return _local_put(key, chunks, max_bytes)
    except (TooLarge, StorageUnavailable):
        raise
    except Exception as exc:  # the chunk source failed (a dropped download)
        raise StorageUnavailable(f"source failed: {type(exc).__name__}") from exc


def open_stream(key: str, offset: int = 0, length: int | None = None) -> Iterator[bytes]:
    """
    The object's bytes in chunks (from *offset*, at most *length* bytes). The object is opened before this returns:
    NotStored / StorageUnavailable surface here, not half way through a response. Close the iterator when done.
    """
    if config.MEDIA_BUCKET:
        return _gcs_open(key, offset, length)
    return _local_open(key, offset, length)


def exists(key: str) -> bool:
    if config.MEDIA_BUCKET:
        return _gcs_exists(key)
    try:
        return _local_path(key).is_file()
    except OSError as exc:
        raise StorageUnavailable(f"local storage failed: {type(exc).__name__}") from exc


def delete(key: str) -> None:
    """Best effort removal (a half-finished send)."""
    try:
        if config.MEDIA_BUCKET:
            _blob(key).delete()
        else:
            _local_path(key).unlink(missing_ok=True)
    except Exception:
        logger.warning("[MEDIA] could not remove an object")

"""
What staff may send as an image or document (api.md, "Phase 3"), checked from the file name AND the file's own first
bytes: the type is never taken from what the browser claims. Nothing here talks to Meta or storage.
"""

from __future__ import annotations

import os
import zipfile
from dataclasses import dataclass
from typing import IO

from core import config

IMAGE_MAX_BYTES = 5 * 1024 * 1024  # Meta's limit for an image
MAX_CAPTION = 1024
UNSUPPORTED = "This file type can't be sent on WhatsApp."

_OFFICE = "application/vnd.openxmlformats-officedocument."
# extension -> (media type, WhatsApp kind)
TYPES: dict[str, tuple[str, str]] = {
    ".jpg": ("image/jpeg", "image"),
    ".jpeg": ("image/jpeg", "image"),
    ".png": ("image/png", "image"),
    ".pdf": ("application/pdf", "document"),
    ".txt": ("text/plain", "document"),
    ".doc": ("application/msword", "document"),
    ".docx": (_OFFICE + "wordprocessingml.document", "document"),
    ".xls": ("application/vnd.ms-excel", "document"),
    ".xlsx": (_OFFICE + "spreadsheetml.sheet", "document"),
    ".ppt": ("application/vnd.ms-powerpoint", "document"),
    ".pptx": (_OFFICE + "presentationml.presentation", "document"),
}
_ZIP_FOLDER = {".docx": "word/", ".xlsx": "xl/", ".pptx": "ppt/"}
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
SNIFF_BYTES = 8192


class Rejected(Exception):
    """The upload cannot be sent. `status` is the HTTP status, `message` is safe to show."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


@dataclass(frozen=True)
class Upload:
    filename: str  # the name as uploaded (sanitize before storing)
    mime: str
    kind: str  # "image" | "document"
    size: int


def stream_size(stream: IO[bytes]) -> int:
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    return size


def _looks_like_text(head: bytes) -> bool:
    if head.startswith((b"MZ", b"\x7fELF", b"#!", b"PK\x03\x04", b"%PDF")):
        return False
    return not any(b < 9 or (13 < b < 32 and b != 27) for b in head) and b"\x00" not in head


def _matches(ext: str, head: bytes, stream: IO[bytes]) -> bool:
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == ".pdf":
        return b"%PDF-" in head[:1024]
    if ext in (".doc", ".xls", ".ppt"):
        return head.startswith(_OLE)
    if ext in _ZIP_FOLDER:
        if not head.startswith(b"PK\x03\x04"):
            return False
        try:
            stream.seek(0)
            names = zipfile.ZipFile(stream).namelist()
        except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError):
            return False
        finally:
            stream.seek(0)
        return "[Content_Types].xml" in names and any(n.startswith(_ZIP_FOLDER[ext]) for n in names)
    if ext == ".txt":
        return _looks_like_text(head)
    return False


def check_upload(filename: str | None, stream: IO[bytes]) -> Upload:
    """
    Validate an uploaded file; the stream is left at its start. Raises Rejected: 400 for an empty, unsupported or
    mislabelled file, 413 for a file over the size limit (before anything else happens).
    """
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name:
        raise Rejected("Choose a file to send.")
    size = stream_size(stream)
    if size == 0:
        raise Rejected("That file is empty.")
    limit = config.MEDIA_UPLOAD_MAX_BYTES
    if size > limit:
        raise Rejected(f"That file is too large. The limit is {limit // (1024 * 1024)} MB.", 413)
    ext = os.path.splitext(name)[1].lower()
    if ext not in TYPES:
        raise Rejected(UNSUPPORTED)
    mime, kind = TYPES[ext]
    if kind == "image" and size > IMAGE_MAX_BYTES:
        raise Rejected(
            f"Images can be at most {IMAGE_MAX_BYTES // (1024 * 1024)} MB. Send it as a smaller picture.", 413
        )
    head = stream.read(SNIFF_BYTES)
    stream.seek(0)
    if not _matches(ext, head, stream):
        raise Rejected(f"This doesn't look like a real {ext[1:].upper()} file, so it was not sent.")
    return Upload(name, mime, kind, size)


def clean_caption(value: object) -> str | None:
    text = value.strip() if isinstance(value, str) else ""
    if len(text) > MAX_CAPTION:
        raise Rejected(f"A caption can be at most {MAX_CAPTION} characters.")
    return text or None

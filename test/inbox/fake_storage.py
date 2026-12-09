"""A fake Cloud Storage client for the media tests: buckets are dicts, nothing leaves the process."""

import io


class NotFound(Exception):
    """Same class name as google.api_core.exceptions.NotFound (the store matches on the name)."""


class _Writer:
    def __init__(self, store, key, content_type, fail_after):
        self.store, self.key, self.content_type = store, key, content_type
        self.buf = io.BytesIO()
        self.fail_after = fail_after

    def write(self, data):
        self.buf.write(data)
        if self.fail_after is not None and self.buf.tell() > self.fail_after:
            raise ConnectionError("storage went away")

    def __enter__(self):
        return self

    def __exit__(self, *exc):  # like BlobWriter: closing finalizes what was written
        self.store.objects[self.key] = (self.buf.getvalue(), self.content_type)
        return False


class _Reader(io.BytesIO):
    pass


class _Blob:
    def __init__(self, store, key):
        self.store, self.key = store, key

    def open(self, mode="rb", **kwargs):
        if self.store.broken:
            raise PermissionError("403 forbidden")
        if mode == "wb":
            return _Writer(self.store, self.key, kwargs.get("content_type"), self.store.fail_after)
        if self.key not in self.store.objects:
            raise NotFound(self.key)
        return _Reader(self.store.objects[self.key][0])

    def exists(self):
        if self.store.broken:
            raise PermissionError("403 forbidden")
        return self.key in self.store.objects

    def delete(self):
        self.store.objects.pop(self.key, None)


class _Bucket:
    def __init__(self, store, name):
        self.store, self.name = store, name

    def blob(self, key):
        self.store.touched.append((self.name, key))
        return _Blob(self.store, key)


class FakeStorage:
    """`objects`: key -> (bytes, type). `broken`: every call fails. `fail_after`: a write fails after N bytes."""

    def __init__(self):
        self.objects: dict[str, tuple[bytes, str | None]] = {}
        self.touched: list[tuple[str, str]] = []
        self.broken = False
        self.fail_after: int | None = None

    def bucket(self, name):
        return _Bucket(self, name)

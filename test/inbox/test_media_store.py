"""inbox/media_store.py: the local folder backend and the Cloud Storage backend (stubbed client)."""

import pytest
from fake_storage import FakeStorage

from core import config
from inbox import media_store


def chunks(data: bytes, size: int = 1000):
    for i in range(0, len(data), size):
        yield data[i : i + size]


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "MEDIA_BUCKET", "")
    monkeypatch.setattr(config, "MEDIA_LOCAL_DIR", str(tmp_path / "media"))
    return tmp_path / "media"


@pytest.fixture
def gcs(monkeypatch):
    fake = FakeStorage()
    monkeypatch.setattr(config, "MEDIA_BUCKET", "test-bucket")
    monkeypatch.setattr(media_store, "_client", lambda: fake)
    return fake


def test_key_layout_and_sanitized_name():
    assert media_store.make_key(7, 12, 9001, "photo.jpg") == "media/7/12/9001/photo.jpg"
    assert media_store.make_key(None, 12, 9001, None) == "media/0/12/9001/file"
    key = media_store.make_key(1, 2, 3, "../../etc/pass wd?.pdf")
    assert key == "media/1/2/3/pass_wd_.pdf"
    assert media_store.safe_filename("a" * 300 + ".pdf").endswith(".pdf")
    assert len(media_store.safe_filename("a" * 300 + ".pdf")) == 100
    assert media_store.safe_filename("...") == "file"
    assert media_store.safe_filename("..\\x.txt") == "x.txt"


def test_local_round_trip(local):
    data = bytes(range(256)) * 40
    key = media_store.make_key(1, 2, 3, "a.bin")
    assert not media_store.exists(key)
    assert media_store.put_stream(key, chunks(data), "application/octet-stream", 10**6) == len(data)
    assert media_store.exists(key)
    assert b"".join(media_store.open_stream(key)) == data
    assert b"".join(media_store.open_stream(key, 10, 20)) == data[10:30]
    assert b"".join(media_store.open_stream(key, 10240 - 5)) == data[-5:]
    assert not list((local / "media/1/2/3").glob(".*part"))


def test_local_too_large_keeps_nothing(local):
    key = media_store.make_key(1, 2, 3, "big.bin")
    with pytest.raises(media_store.TooLarge):
        media_store.put_stream(key, chunks(b"x" * 5000), "x/y", 4000)
    assert not media_store.exists(key)
    assert not list(local.rglob("*.part"))


def test_local_failing_source_keeps_nothing(local):
    def broken():
        yield b"abc"
        raise ConnectionError("dropped")

    key = media_store.make_key(1, 2, 3, "x.bin")
    with pytest.raises(media_store.StorageUnavailable):
        media_store.put_stream(key, broken(), "x/y", 100)
    assert not media_store.exists(key)


def test_missing_object_is_not_stored(local):
    with pytest.raises(media_store.NotStored):
        media_store.open_stream("media/1/2/3/none.bin")


@pytest.mark.parametrize("key", ["../x", "media/../../x", "/abs/x", "media//x", "", "media/1/./x", "a\\b"])
def test_traversal_keys_are_refused(local, key):
    with pytest.raises(media_store.StorageUnavailable):
        media_store.put_stream(key, chunks(b"x"), "x/y", 10)
    with pytest.raises(media_store.StorageUnavailable):
        media_store.open_stream(key)


def test_unwritable_local_folder_is_unavailable(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setattr(config, "MEDIA_BUCKET", "")
    monkeypatch.setattr(config, "MEDIA_LOCAL_DIR", str(blocker / "sub"))
    with pytest.raises(media_store.StorageUnavailable):
        media_store.put_stream("media/1/2/3/a.txt", chunks(b"x"), "text/plain", 10)


def test_gcs_writes_under_the_documented_prefix(gcs):
    key = media_store.make_key(5, 6, 7, "scan.pdf")
    data = b"%PDF-1.4 " + b"z" * 5000
    assert media_store.put_stream(key, chunks(data), "application/pdf", 10**6) == len(data)
    assert list(gcs.objects) == ["media/5/6/7/scan.pdf"]
    assert gcs.objects[key] == (data, "application/pdf")
    assert {b for b, _ in gcs.touched} == {"test-bucket"}
    assert media_store.exists(key)
    assert b"".join(media_store.open_stream(key)) == data
    assert b"".join(media_store.open_stream(key, 100, 50)) == data[100:150]
    assert media_store.backend() == "gcs"


def test_gcs_too_large_removes_the_object(gcs):
    with pytest.raises(media_store.TooLarge):
        media_store.put_stream("media/0/1/2/a.bin", chunks(b"x" * 9000), "x/y", 4000)
    assert gcs.objects == {}


def test_gcs_failure_mid_upload_removes_the_partial_object(gcs):
    gcs.fail_after = 3000
    with pytest.raises(media_store.StorageUnavailable):
        media_store.put_stream("media/0/1/2/a.bin", chunks(b"x" * 9000), "x/y", 10**6)
    assert gcs.objects == {}


def test_gcs_missing_object_and_broken_bucket(gcs):
    with pytest.raises(media_store.NotStored):
        media_store.open_stream("media/0/1/2/none.bin")
    assert media_store.exists("media/0/1/2/none.bin") is False
    gcs.broken = True
    with pytest.raises(media_store.StorageUnavailable):
        media_store.open_stream("media/0/1/2/a.bin")
    with pytest.raises(media_store.StorageUnavailable):
        media_store.put_stream("media/0/1/2/a.bin", chunks(b"x"), "x/y", 10)
    with pytest.raises(media_store.StorageUnavailable):
        media_store.exists("media/0/1/2/a.bin")

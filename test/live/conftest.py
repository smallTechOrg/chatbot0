"""Live tests use the real router0 key: skipped without ROUTER0_API_KEY, failed instead when REQUIRE_LIVE=1."""

import os

import pytest

from core import config


@pytest.fixture(autouse=True)
def require_router0_key():
    if config.ROUTER0_API_KEY:
        return
    if os.getenv("REQUIRE_LIVE") == "1":
        pytest.fail("REQUIRE_LIVE=1 but ROUTER0_API_KEY is not set")
    pytest.skip("ROUTER0_API_KEY is not set: live tests need the real router0 key")


@pytest.fixture
def live_world(app, world, inbox_world, monkeypatch):
    """The fakes (Graph, Slack), the real app on a socket, a connection and an admin; all removed afterwards."""
    from live.harness import LiveWorld

    built = LiveWorld(app, world, inbox_world, monkeypatch).start()
    try:
        yield built
    finally:
        built.close()

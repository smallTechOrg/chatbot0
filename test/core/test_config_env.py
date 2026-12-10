"""
Tests for config: settings with no default stop startup when missing, the
environment label, and the password redaction used in logs.
"""

import os
import subprocess
import sys

import pytest

CODE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, CODE_DIR)

from core import config  # noqa: E402


def _load_config(code, **settings):
    """Run *code* after importing config in a fresh process with *settings*."""
    return subprocess.run(
        [sys.executable, "-c", f"from core import config; {code}"],
        cwd=CODE_DIR,
        env={**os.environ, **settings},
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("name", ["APP_ENV", "DB_NAME", "DATABASE_URL"])
def test_startup_stops_when_a_setting_is_missing(name):
    result = _load_config("", **{name: " "})
    assert result.returncode != 0
    assert f"{name} is not set" in result.stderr


NO_URLS = {"CHATBOT0_DASHBOARD_URL": " ", "DASHBOARD_URL": " ", "CHATBOT0_PUBLIC_URL": " ", "PUBLIC_BASE_URL": " "}


def test_startup_stops_without_a_dashboard_url():
    result = _load_config("", **NO_URLS)
    assert result.returncode != 0
    assert "CHATBOT0_DASHBOARD_URL is not set" in result.stderr


@pytest.mark.parametrize(
    "settings, expected",
    [
        # the agent standard's names
        (
            {"CHATBOT0_PUBLIC_URL": "https://bot.example/", "CHATBOT0_DASHBOARD_URL": "https://d.example/x"},
            "https://bot.example https://d.example/x",
        ),
        # the old names, read for one release
        (
            {"PUBLIC_BASE_URL": "https://old.example", "DASHBOARD_URL": "https://old.example/dash"},
            "https://old.example https://old.example/dash",
        ),
        # the new name wins over the old one
        (
            {
                "CHATBOT0_PUBLIC_URL": "https://new.example",
                "PUBLIC_BASE_URL": "https://old.example",
                "DASHBOARD_URL": "https://old.example/dash",
            },
            "https://new.example https://old.example/dash",
        ),
        # no dashboard URL: the public URL's /dashboard/
        ({"CHATBOT0_PUBLIC_URL": "https://bot.example"}, "https://bot.example https://bot.example/dashboard/"),
    ],
)
def test_public_and_dashboard_urls(settings, expected):
    result = _load_config("print(config.CHATBOT0_PUBLIC_URL, config.CHATBOT0_DASHBOARD_URL)", **{**NO_URLS, **settings})
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == expected


@pytest.mark.parametrize("value, expected", [(" ", "dev"), ("3f2c1a9", "3f2c1a9")])
def test_version(value, expected):
    result = _load_config("print(config.CHATBOT0_VERSION)", CHATBOT0_VERSION=value)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == expected


def test_startup_stops_on_an_unknown_app_env():
    result = _load_config("", APP_ENV="prod")
    assert result.returncode != 0
    assert "APP_ENV='prod' is not one of" in result.stderr


ZER0 = {"CHATBOT0_ZER0_ISSUER": "https://zer0.example", "CHATBOT0_ZER0_CLIENT_SECRET": "s"}


@pytest.mark.parametrize("app_env", ["production", "staging"])
@pytest.mark.parametrize("missing", ["CHATBOT0_ZER0_ISSUER", "CHATBOT0_ZER0_CLIENT_SECRET", "CHATBOT0_ZER0_TENANT"])
def test_a_deployed_chatbot0_does_not_start_without_zer0(app_env, missing):
    result = _load_config("", APP_ENV=app_env, **{**ZER0, missing: " "})
    assert result.returncode != 0
    assert missing in result.stderr and "Zer0 is the only sign-in" in result.stderr


def test_a_deployed_chatbot0_starts_with_zer0():
    assert _load_config("", APP_ENV="production", **ZER0).returncode == 0


def test_a_local_chatbot0_starts_without_zer0():
    assert _load_config("", APP_ENV="local", CHATBOT0_ZER0_ISSUER="", CHATBOT0_ZER0_CLIENT_SECRET="").returncode == 0


def test_settings_reach_config():
    result = _load_config(
        "print(config.APP_ENV, config.DATABASE_URL.rsplit('/', 1)[1], config.CHATBOT0_DASHBOARD_URL)",
        APP_ENV="Staging",
        DB_NAME="staging_chat_db",
        CHATBOT0_DASHBOARD_URL="https://example.com/dashboard?h=x",
        **ZER0,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "staging staging_chat_db https://example.com/dashboard?h=x"


@pytest.mark.parametrize(
    "app_env, expected",
    [("production", None), ("staging", "Staging"), ("local", "Local")],
)
def test_environment_label(monkeypatch, app_env, expected):
    monkeypatch.setattr(config, "APP_ENV", app_env)
    assert config.environment_label() == expected


@pytest.mark.parametrize(
    "url, expected",
    [
        ("postgresql://user:s3cret@10.0.0.5:5432/db", "postgresql://user:***@10.0.0.5:5432/db"),
        ("postgresql://user:p@ss@10.0.0.5:5432/db", "postgresql://user:***@10.0.0.5:5432/db"),
        ("postgresql://postgres@localhost:5432/db", "postgresql://postgres@localhost:5432/db"),
    ],
)
def test_password_is_redacted_from_logs(url, expected):
    assert config._redact_password(url) == expected

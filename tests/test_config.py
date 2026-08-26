import os
import config
import pytest
from cryptography.fernet import Fernet

def test_env_text(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc")
    assert config._env_text("TELEGRAM_BOT_TOKEN", "") == "abc"
    assert config._env_text("TIDAK_ADA", "fallback") == "fallback"

def test_env_flag(monkeypatch):
    monkeypatch.setenv("HEADLESS", "0")
    assert config._env_flag("HEADLESS", True) is False
    monkeypatch.setenv("HEADLESS", "1")
    assert config._env_flag("HEADLESS", True) is True

def test_env_int(monkeypatch):
    monkeypatch.setenv("MAX_RETRIES", "5")
    assert config._env_int("MAX_RETRIES", 3) == 5
    assert config._env_int("TIDAK_ADA", 3) == 3

def test_constants_exist():
    assert config.OFFERS_URL.startswith("https://one.google.com")
    assert "gemini pro" in config.OFFER_KEYWORDS
    assert "payments.google.com" in config.CHECKOUT_URL_PATTERNS
    assert "input" in config.SIGNUP_SELECTORS["phone_input"]

def test_load_local_env_empty_value_ignored(tmp_path, monkeypatch):
    envfile = tmp_path / ".env"
    envfile.write_text("HEADLESS=\n", encoding="utf-8")
    monkeypatch.delenv("HEADLESS", raising=False)
    config._load_local_env(envfile)
    assert os.environ.get("HEADLESS") != ""
    assert config._env_flag("HEADLESS", True) is True

def test_load_local_env_inline_comment(tmp_path, monkeypatch):
    envfile = tmp_path / ".env"
    envfile.write_text("MAX_RETRIES=5 # jumlah retry\n", encoding="utf-8")
    monkeypatch.delenv("MAX_RETRIES", raising=False)
    config._load_local_env(envfile)
    assert os.environ["MAX_RETRIES"] == "5"
    assert config._env_int("MAX_RETRIES", 3) == 5


def test_runtime_config_requires_token_admin_and_persistent_key(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(config, "ADMIN_USER_IDS", set())
    monkeypatch.setattr(config, "ENCRYPTION_KEY", "")
    errors = config.validate_runtime_config()
    assert any("TELEGRAM_BOT_TOKEN" in item for item in errors)
    assert any("ADMIN_USER_IDS" in item for item in errors)
    assert any("ENCRYPTION_KEY" in item for item in errors)


def test_runtime_config_accepts_valid_required_values(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {123})
    monkeypatch.setattr(config, "ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(config, "MAX_BROWSER_WORKERS", 1)
    monkeypatch.setattr(config, "DEBUG_ARTIFACT_RETENTION_DAYS", 7)
    assert config.validate_runtime_config() == []


def test_runtime_config_rejects_worker_limit_outside_one_to_four(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {123})
    monkeypatch.setattr(config, "ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(config, "MAX_BROWSER_WORKERS", 5)
    monkeypatch.setattr(config, "DEBUG_ARTIFACT_RETENTION_DAYS", 7)
    assert any("MAX_BROWSER_WORKERS" in item for item in config.validate_runtime_config())


@pytest.mark.parametrize(
    ("key", "attribute", "parsed_default"),
    [
        ("MAX_RETRIES", "MAX_RETRIES", 3),
        ("MANUAL_TIMEOUT_SECONDS", "MANUAL_TIMEOUT_SECONDS", 300),
        ("SESSION_TTL_SECONDS", "SESSION_TTL_SECONDS", 1800),
        ("MAX_BROWSER_WORKERS", "MAX_BROWSER_WORKERS", 1),
        (
            "DEBUG_ARTIFACT_RETENTION_DAYS",
            "DEBUG_ARTIFACT_RETENTION_DAYS",
            7,
        ),
        ("PROXY_COOLDOWN_SECONDS", "PROXY_COOLDOWN_SECONDS", 90),
        ("PROXY_QUARANTINE_SECONDS", "PROXY_QUARANTINE_SECONDS", 300),
    ],
)
def test_runtime_config_reports_invalid_numeric_env_instead_of_parsed_default(
    monkeypatch,
    key,
    attribute,
    parsed_default,
):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {123})
    monkeypatch.setattr(config, "ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(config, "MAX_BROWSER_WORKERS", 1)
    monkeypatch.setattr(config, "DEBUG_ARTIFACT_RETENTION_DAYS", 7)
    monkeypatch.setattr(config, attribute, parsed_default)
    monkeypatch.setenv(key, "not-an-integer")

    assert any(key in item for item in config.validate_runtime_config())


def test_runtime_config_rejects_non_positive_admin_ids(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {0, -20})
    monkeypatch.setattr(config, "ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(config, "MAX_BROWSER_WORKERS", 1)
    monkeypatch.setattr(config, "DEBUG_ARTIFACT_RETENTION_DAYS", 7)

    errors = config.validate_runtime_config()

    assert any("ADMIN_USER_IDS" in item and "positif" in item for item in errors)


@pytest.mark.parametrize(
    "raw_admin_ids",
    [
        "123,not-an-id",
        "123,,456",
    ],
)
def test_runtime_config_rejects_malformed_supplied_admin_tokens(
    monkeypatch,
    raw_admin_ids,
):
    monkeypatch.setenv("ADMIN_USER_IDS", raw_admin_ids)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setattr(config, "ADMIN_USER_IDS", config._env_admin_ids())
    monkeypatch.setattr(config, "ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(config, "MAX_BROWSER_WORKERS", 1)
    monkeypatch.setattr(config, "DEBUG_ARTIFACT_RETENTION_DAYS", 7)

    errors = config.validate_runtime_config()

    assert any(
        "ADMIN_USER_IDS" in item and "tidak valid" in item
        for item in errors
    )


def test_runtime_config_preserves_unset_admin_env_semantics(monkeypatch):
    monkeypatch.delenv("ADMIN_USER_IDS", raising=False)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {123})
    monkeypatch.setattr(config, "ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(config, "MAX_BROWSER_WORKERS", 1)
    monkeypatch.setattr(config, "DEBUG_ARTIFACT_RETENTION_DAYS", 7)

    assert not any(
        "ADMIN_USER_IDS" in item
        for item in config.validate_runtime_config()
    )

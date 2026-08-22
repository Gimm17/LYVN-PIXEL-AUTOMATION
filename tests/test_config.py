import os
import config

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

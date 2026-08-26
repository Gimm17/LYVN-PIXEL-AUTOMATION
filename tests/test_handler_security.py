import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import config
from core.errors import AutomationError
from handlers.claim_handlers import on_cancel, on_text
from handlers.common import is_authorized, require_admin
from handlers.ui import challenge_keyboard
from tests.fakes import fake_callback_update, fake_context, fake_text_update


def test_text_from_non_admin_cannot_resolve_challenge(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_text_update(user_id=99, chat_id=10, text="123456")
    registry = MagicMock()
    registry.pending_for_owner.return_value = SimpleNamespace(job_id="job-1")
    context = fake_context(bridge_registry=registry)

    asyncio.run(on_text(update, context))

    registry.resolve.assert_not_called()
    update.effective_message.reply_text.assert_awaited_once_with("⛔ Bukan admin.")


def test_text_answer_is_routed_with_chat_and_user_ownership(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_text_update(user_id=20, chat_id=10, text=" 123456 ")
    registry = MagicMock()
    registry.pending_for_owner.return_value = SimpleNamespace(job_id="job-1")
    registry.resolve.return_value = True
    context = fake_context(bridge_registry=registry)

    asyncio.run(on_text(update, context))

    registry.pending_for_owner.assert_called_once_with(10, 20)
    registry.resolve.assert_called_once_with("job-1", 10, 20, "123456")
    update.effective_message.reply_text.assert_awaited_once_with("✅ Diterima.")


def test_callback_owner_is_checked_before_cancel(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_callback_update(
        user_id=20, chat_id=999, data="bridge_cancel:job-1"
    )
    registry = MagicMock()
    registry.cancel.return_value = False
    context = fake_context(bridge_registry=registry)

    asyncio.run(on_cancel(update, context))

    registry.cancel.assert_called_once_with("job-1", 999, 20)
    update.callback_query.edit_message_text.assert_awaited_once_with(
        text="Tidak ada challenge aktif untuk job ini."
    )


def test_callback_from_non_admin_cannot_cancel_challenge(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_callback_update(
        user_id=99, chat_id=10, data="bridge_cancel:job-1"
    )
    registry = MagicMock()
    context = fake_context(bridge_registry=registry)

    asyncio.run(on_cancel(update, context))

    registry.cancel.assert_not_called()
    update.callback_query.answer.assert_awaited_once_with(
        text="⛔ Bukan admin.", show_alert=True
    )
    update.callback_query.edit_message_text.assert_not_awaited()


def test_require_admin_rejects_callback_query_safely(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_callback_update(user_id=99, chat_id=10, data="action")
    wrapped = require_admin(AsyncMock())

    asyncio.run(wrapped(update, fake_context()))

    update.callback_query.answer.assert_awaited_once_with(
        text="⛔ Bukan admin.", show_alert=True
    )


def test_is_authorized_handles_missing_user(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = SimpleNamespace(effective_user=None)

    assert is_authorized(update) is False


def test_empty_admin_configuration_fails_closed(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", set())
    update = fake_text_update(user_id=20, chat_id=10, text="/status")
    handler = AsyncMock()
    wrapped = require_admin(handler)

    assert is_authorized(update) is False
    asyncio.run(wrapped(update, fake_context()))

    handler.assert_not_awaited()
    update.effective_message.reply_text.assert_awaited_once_with("⛔ Bukan admin.")


def test_challenge_keyboard_targets_specific_job():
    markup = challenge_keyboard("job-1")

    assert markup.inline_keyboard[0][0].callback_data == "bridge_cancel:job-1"


def test_legacy_bridge_validation_error_is_reported_to_admin(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_text_update(user_id=20, chat_id=10, text="bad otp")
    bridge = MagicMock(pending_kind="otp")
    bridge.resolve.side_effect = AutomationError(
        "INVALID_CHALLENGE_INPUT", "OTP must contain 4 to 10 digits."
    )
    context = fake_context(bridge=bridge)

    asyncio.run(on_text(update, context))

    update.effective_message.reply_text.assert_awaited_once_with(
        "OTP must contain 4 to 10 digits."
    )

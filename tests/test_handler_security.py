import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import Fernet

import config
import handlers.auth_handlers as auth_handlers
import handlers.claim_handlers as claim_handlers
import main as main_module
from core.account_repository import AccountRepository
from core.errors import AutomationError
from handlers.claim_handlers import on_cancel, on_text
from handlers.common import is_authorized, require_admin
from handlers.ui import challenge_keyboard
from tests.fakes import fake_callback_update, fake_context, fake_text_update
def test_build_services_creates_shared_singletons(tmp_path):
    services = main_module.build_services(
        data_dir=tmp_path,
        encryption_key=Fernet.generate_key().decode(),
        max_workers=1,
    )
    try:
        assert services.repository is services.repository
        assert services.job_manager.max_workers == 1
        assert services.bridge_registry.job_manager is services.job_manager
    finally:
        services.job_manager.shutdown()


def test_main_rejects_invalid_config_before_building_application(monkeypatch):
    monkeypatch.setattr(
        config,
        "validate_runtime_config",
        lambda: ["ADMIN_USER_IDS wajib diisi"],
    )

    with pytest.raises(SystemExit) as exc_info:
        main_module.main()

    assert "ADMIN_USER_IDS" in str(exc_info.value)


def test_cancel_only_cancels_owned_job(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    services = SimpleNamespace(
        job_manager=MagicMock(),
        repository=MagicMock(),
        bridge_registry=MagicMock(),
        proxy_manager=MagicMock(),
    )
    context = fake_context(services=services)
    context.args = ["job-1"]
    update = fake_text_update(20, 10, "/cancel job-1")
    services.job_manager.request_cancel.return_value = False

    asyncio.run(claim_handlers.cmd_cancel(update, context))

    services.job_manager.request_cancel.assert_called_once_with(
        "job-1", chat_id=10, user_id=20
    )


def test_login_message_is_deleted_best_effort(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_text_update(20, 10, "/login a@example.com|secret")
    repository = AccountRepository(
        tmp_path / "accounts.db", Fernet.generate_key().decode()
    )
    services = SimpleNamespace(repository=repository)
    context = fake_context(services=services)
    context.args = ["a@example.com|secret"]

    asyncio.run(auth_handlers.cmd_login(update, context))

    update.effective_message.delete.assert_awaited_once()
    update.effective_message.reply_text.assert_not_awaited()
    context.bot.send_message.assert_awaited_once_with(
        10,
        "✅ a@example.com tersimpan.",
    )
    assert repository.get("a@example.com")["password"] == "secret"


def test_login_format_error_uses_fresh_unquoted_bot_message(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_text_update(20, 10, "/login leaked-secret")
    context = fake_context(services=SimpleNamespace(repository=MagicMock()))
    context.args = ["leaked-secret"]

    asyncio.run(auth_handlers.cmd_login(update, context))

    update.effective_message.reply_text.assert_not_awaited()
    context.bot.send_message.assert_awaited_once_with(
        10,
        "Format: /login email|password|totp_secret",
    )


def test_jobs_lists_only_sanitized_current_chat_records(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    services = SimpleNamespace(job_manager=MagicMock())
    services.job_manager.list_for_chat.return_value = [
        SimpleNamespace(
            job_id="job-1",
            kind="claim",
            status=SimpleNamespace(value="failed"),
            error_code="INVALID_CREDENTIALS",
            message="password=must-not-be-rendered",
        )
    ]
    update = fake_text_update(20, 10, "/jobs")

    asyncio.run(claim_handlers.cmd_jobs(update, fake_context(services=services)))

    services.job_manager.list_for_chat.assert_called_once_with(10)
    rendered = update.effective_message.reply_text.await_args.args[0]
    assert "job-1" in rendered
    assert "INVALID_CREDENTIALS" in rendered
    assert "must-not-be-rendered" not in rendered


def test_answer_routes_to_explicit_job_with_owner(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    services = SimpleNamespace(bridge_registry=MagicMock())
    services.bridge_registry.resolve.return_value = True
    context = fake_context(services=services)
    context.args = ["job-1", "123456"]
    update = fake_text_update(20, 10, "/answer job-1 123456")

    asyncio.run(claim_handlers.cmd_answer(update, context))

    services.bridge_registry.resolve.assert_called_once_with(
        "job-1", 10, 20, "123456"
    )


def test_account_output_never_contains_secrets(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    repository = MagicMock()
    repository.get.return_value = {
        "status": "incomplete",
        "signup_state": "phone_verify",
        "last_error_code": "OTP_REQUIRED",
        "checkout_url": "https://payments.example/secret",
        "password": "SuperSecret1!",
        "totp_secret": "TOPSECRET",
    }
    context = fake_context(services=SimpleNamespace(repository=repository))
    context.args = ["a@example.com"]
    update = fake_text_update(20, 10, "/account a@example.com")

    asyncio.run(auth_handlers.cmd_account(update, context))

    rendered = update.effective_message.reply_text.await_args.args[0]
    assert "incomplete" in rendered
    assert "phone_verify" in rendered
    assert "OTP_REQUIRED" in rendered
    assert "Checkout: ya" in rendered
    assert "SuperSecret1!" not in rendered
    assert "TOPSECRET" not in rendered
    assert "payments.example" not in rendered


def test_claim_canonicalizes_account_before_lookup_and_submission(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    services = SimpleNamespace(
        repository=MagicMock(),
        job_manager=MagicMock(),
        proxy_manager=MagicMock(),
        bridge_registry=MagicMock(),
    )
    services.repository.get.return_value = {"password": "secret"}
    services.job_manager.submit.return_value = SimpleNamespace(job_id="job-1")
    context = fake_context(services=services)
    context.args = [" User@Example.COM "]
    update = fake_text_update(20, 10, "/claim User@Example.COM")

    asyncio.run(claim_handlers.cmd_claim(update, context))

    services.repository.get.assert_called_once_with("user@example.com")
    assert services.job_manager.submit.call_args.kwargs["account"] == "user@example.com"


def test_netcheck_uses_selected_proxy_without_exposing_proxy_secrets(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    proxy = SimpleNamespace(url="http://user:proxy-secret@proxy.test:8080")
    services = SimpleNamespace(proxy_manager=MagicMock())
    services.proxy_manager.acquire.return_value = proxy
    probe = MagicMock(return_value={
        "ip": "203.0.113.8",
        "country": "Indonesia",
        "connection": {"isp": "Residential ISP"},
        "success": True,
    })
    monkeypatch.setattr(claim_handlers, "probe_ip", probe)
    context = fake_context(services=services)
    update = fake_text_update(20, 10, "/netcheck")

    asyncio.run(claim_handlers.cmd_netcheck(update, context))

    probe.assert_called_once_with(proxy.url)
    rendered = update.effective_message.reply_text.await_args.args[0]
    assert "Indonesia" in rendered
    assert "Residential ISP" in rendered
    assert "proxy-secret" not in rendered


def test_global_error_handler_never_replies_with_exception_text():
    update = fake_text_update(20, 10, "/claim saved@gmail.com")
    context = SimpleNamespace(
        error=RuntimeError("password=LeakedSecret"),
        bot=AsyncMock(),
    )

    asyncio.run(main_module.error_handler(update, context))

    update.effective_message.reply_text.assert_not_awaited()
    rendered = context.bot.send_message.await_args.args[1]
    assert "LeakedSecret" not in rendered
    assert "kesalahan internal" in rendered


def test_post_shutdown_cancels_pending_bridges_and_stops_jobs(monkeypatch):
    from services.bridge_registry import BridgeRegistry

    registry = BridgeRegistry(timeout_seconds=30)
    registry.register("job-1", chat_id=10, user_id=20)
    request = registry.begin("job-1", "otp", "Enter OTP")
    job_manager = MagicMock()
    application = SimpleNamespace(
        bot_data={
            "services": SimpleNamespace(
                bridge_registry=registry,
                job_manager=job_manager,
            )
        }
    )
    cleanup = MagicMock()
    monkeypatch.setattr(main_module, "cleanup_debug_artifacts", cleanup)

    asyncio.run(main_module.post_shutdown(application))

    assert request.cancelled is True
    job_manager.shutdown.assert_called_once_with()
    cleanup.assert_called_once_with(
        config.LOGS_DIR,
        config.DEBUG_ARTIFACT_RETENTION_DAYS,
    )


def test_post_shutdown_still_stops_jobs_when_bridge_cancel_fails(monkeypatch):
    request = SimpleNamespace(job_id="job-1", chat_id=10, user_id=20)
    lock = MagicMock()
    lock.__enter__.return_value = None
    registry = SimpleNamespace(
        _lock=lock,
        _pending={"job-1": request},
        cancel=MagicMock(side_effect=RuntimeError("bridge state changed")),
    )
    job_manager = MagicMock()
    application = SimpleNamespace(
        bot_data={
            "services": SimpleNamespace(
                bridge_registry=registry,
                job_manager=job_manager,
            )
        }
    )
    monkeypatch.setattr(main_module, "cleanup_debug_artifacts", MagicMock())

    asyncio.run(main_module.post_shutdown(application))

    job_manager.shutdown.assert_called_once_with()


def test_challenge_notifier_falls_back_from_photo_to_text(tmp_path, monkeypatch):
    from services.bridge_registry import ChallengeNotice

    screenshot = tmp_path / "challenge.png"
    screenshot.write_bytes(b"png")
    registry = MagicMock()
    application = SimpleNamespace(
        bot_data={"services": SimpleNamespace(bridge_registry=registry)},
        bot=SimpleNamespace(
            send_photo=AsyncMock(side_effect=RuntimeError("photo rejected")),
            send_message=AsyncMock(),
        ),
    )
    monkeypatch.setattr(main_module, "cleanup_debug_artifacts", MagicMock())
    notice = ChallengeNotice(
        job_id="job-1",
        chat_id=10,
        user_id=20,
        prompt="Enter OTP",
        kind="otp",
        screenshot_path=screenshot,
        callback_data="bridge_cancel:job-1",
    )

    async def scenario():
        await main_module.post_init(application)
        registry.notifier(notice)
        await asyncio.sleep(0.01)

    asyncio.run(scenario())

    application.bot.send_photo.assert_awaited_once()
    application.bot.send_message.assert_awaited_once()
    registry.cancel.assert_not_called()


def test_challenge_notifier_failure_cancels_bridge_and_logs_safe_id(
    tmp_path, monkeypatch, caplog
):
    from services.bridge_registry import ChallengeNotice

    screenshot = tmp_path / "challenge.png"
    screenshot.write_bytes(b"png")
    registry = MagicMock()
    application = SimpleNamespace(
        bot_data={"services": SimpleNamespace(bridge_registry=registry)},
        bot=SimpleNamespace(
            send_photo=AsyncMock(side_effect=RuntimeError("secret photo failure")),
            send_message=AsyncMock(side_effect=RuntimeError("secret text failure")),
        ),
    )
    monkeypatch.setattr(main_module, "cleanup_debug_artifacts", MagicMock())
    notice = ChallengeNotice(
        job_id="job-safe-id",
        chat_id=10,
        user_id=20,
        prompt="password=DoNotLog",
        kind="otp",
        screenshot_path=screenshot,
        callback_data="bridge_cancel:job-safe-id",
    )

    async def scenario():
        await main_module.post_init(application)
        registry.notifier(notice)
        await asyncio.sleep(0.01)

    with caplog.at_level("WARNING"):
        asyncio.run(scenario())

    registry.cancel.assert_called_once_with("job-safe-id", 10, 20)
    assert "job-safe-id" in caplog.text
    assert "DoNotLog" not in caplog.text
    assert "secret photo failure" not in caplog.text
    assert "secret text failure" not in caplog.text


def test_challenge_notifier_scheduling_failure_cancels_bridge(monkeypatch):
    from services.bridge_registry import ChallengeNotice

    registry = MagicMock()
    application = SimpleNamespace(
        bot_data={"services": SimpleNamespace(bridge_registry=registry)},
        bot=SimpleNamespace(send_message=AsyncMock()),
    )
    monkeypatch.setattr(main_module, "cleanup_debug_artifacts", MagicMock())
    notice = ChallengeNotice(
        job_id="job-closed-loop",
        chat_id=10,
        user_id=20,
        prompt="Enter OTP",
        kind="otp",
        screenshot_path=None,
        callback_data="bridge_cancel:job-closed-loop",
    )

    asyncio.run(main_module.post_init(application))
    registry.notifier(notice)

    registry.cancel.assert_called_once_with("job-closed-loop", 10, 20)


def test_text_from_non_admin_cannot_resolve_challenge(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_text_update(user_id=99, chat_id=10, text="123456")
    registry = MagicMock()
    registry.pending_for_owner.return_value = SimpleNamespace(job_id="job-1")
    context = fake_context(services=SimpleNamespace(bridge_registry=registry))

    asyncio.run(on_text(update, context))

    registry.resolve.assert_not_called()
    update.effective_message.reply_text.assert_awaited_once_with(
        "⛔ Bukan admin.", do_quote=False
    )


def test_text_answer_is_routed_with_chat_and_user_ownership(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_text_update(user_id=20, chat_id=10, text=" 123456 ")
    registry = MagicMock()
    registry.pending_for_owner.return_value = SimpleNamespace(job_id="job-1")
    registry.resolve.return_value = True
    context = fake_context(services=SimpleNamespace(bridge_registry=registry))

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
    manager = MagicMock()
    manager.request_cancel.return_value = False
    context = fake_context(services=SimpleNamespace(
        bridge_registry=registry,
        job_manager=manager,
    ))

    asyncio.run(on_cancel(update, context))

    manager.request_cancel.assert_called_once_with(
        "job-1", chat_id=999, user_id=20
    )
    registry.cancel.assert_not_called()
    update.callback_query.edit_message_text.assert_awaited_once_with(
        text="Job tidak ditemukan / bukan milik Anda."
    )


def test_callback_from_non_admin_cannot_cancel_challenge(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_callback_update(
        user_id=99, chat_id=10, data="bridge_cancel:job-1"
    )
    registry = MagicMock()
    manager = MagicMock()
    context = fake_context(services=SimpleNamespace(
        bridge_registry=registry,
        job_manager=manager,
    ))

    asyncio.run(on_cancel(update, context))

    registry.cancel.assert_not_called()
    manager.request_cancel.assert_not_called()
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
    update.effective_message.reply_text.assert_awaited_once_with(
        "⛔ Bukan admin.", do_quote=False
    )


def test_challenge_keyboard_targets_specific_job():
    markup = challenge_keyboard("job-1")

    assert markup.inline_keyboard[0][0].callback_data == "bridge_cancel:job-1"


def test_bridge_validation_error_is_reported_to_admin(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_text_update(user_id=20, chat_id=10, text="bad otp")
    registry = MagicMock()
    registry.pending_for_owner.return_value = SimpleNamespace(job_id="job-1")
    registry.resolve.side_effect = AutomationError(
        "INVALID_CHALLENGE_INPUT", "OTP must contain 4 to 10 digits."
    )
    context = fake_context(services=SimpleNamespace(bridge_registry=registry))

    asyncio.run(on_text(update, context))

    update.effective_message.reply_text.assert_awaited_once_with(
        "OTP must contain 4 to 10 digits."
    )


def test_callback_cancel_cancels_owned_job_and_pending_bridge(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_callback_update(
        user_id=20,
        chat_id=10,
        data="bridge_cancel:aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
    )
    manager = MagicMock()
    manager.request_cancel.return_value = True
    registry = MagicMock()
    registry.cancel.return_value = True
    context = fake_context(services=SimpleNamespace(
        bridge_registry=registry,
        job_manager=manager,
    ))

    asyncio.run(on_cancel(update, context))

    job_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    manager.request_cancel.assert_called_once_with(
        job_id, chat_id=10, user_id=20
    )
    registry.cancel.assert_called_once_with(job_id, 10, 20)
    update.callback_query.edit_message_text.assert_awaited_once_with(
        text="❌ Dibatalkan."
    )

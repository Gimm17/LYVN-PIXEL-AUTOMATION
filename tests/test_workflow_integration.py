"""Integration coverage for persisted account-creation workflows."""

import asyncio
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import config
from core.errors import AutomationError
from core.job_manager import JobManager, JobStatus
from handlers.claim_handlers import _run_claim_flow, cmd_claim, on_cancel
from handlers.create_handlers import cmd_create, cmd_resume
from services.account_creator import AccountCreator
from services.bridge_registry import BridgeRegistry
from tests.fakes import (
    FakeBridge,
    ScriptedSignupDriver,
    fake_callback_update,
    fake_context,
    fake_text_update,
)


def _handler_services():
    return SimpleNamespace(
        repository=MagicMock(),
        proxy_manager=MagicMock(),
        job_manager=MagicMock(),
        bridge_registry=MagicMock(),
    )


def test_create_submits_managed_job_and_reports_job_id(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    services = _handler_services()
    services.job_manager.submit.return_value = SimpleNamespace(job_id="job-create")
    update = fake_text_update(20, 10, "/create")

    asyncio.run(cmd_create(update, fake_context(services=services)))

    call = services.job_manager.submit.call_args
    assert call.kwargs["kind"] == "create"
    assert call.kwargs["chat_id"] == 10
    assert call.kwargs["user_id"] == 20
    assert callable(call.kwargs["worker"])
    assert "job-create" in update.effective_message.reply_text.await_args.args[0]


def test_resume_requires_email_when_multiple_accounts_are_incomplete(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    services = _handler_services()
    services.repository.find_by_status.return_value = [
        "first@gmail.com",
        "second@gmail.com",
    ]
    update = fake_text_update(20, 10, "/resume")

    asyncio.run(cmd_resume(update, fake_context(services=services)))

    services.job_manager.submit.assert_not_called()
    rendered = update.effective_message.reply_text.await_args.args[0]
    assert "/resume email" in rendered


def test_claim_submits_managed_job_for_requested_account(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    services = _handler_services()
    services.repository.get.return_value = {"password": "secret"}
    services.job_manager.submit.return_value = SimpleNamespace(job_id="job-claim")
    context = fake_context(services=services)
    context.args = ["saved@gmail.com"]
    update = fake_text_update(20, 10, "/claim saved@gmail.com")

    asyncio.run(cmd_claim(update, context))

    call = services.job_manager.submit.call_args
    assert call.kwargs["kind"] == "claim"
    assert call.kwargs["account"] == "saved@gmail.com"
    assert "job-claim" in update.effective_message.reply_text.await_args.args[0]


def test_callback_cancellation_wakes_challenge_and_finishes_job_cancelled(
    monkeypatch,
):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    pending = Event()
    manager = JobManager(max_workers=1)
    registry = BridgeRegistry(timeout_seconds=30, job_manager=manager)

    def worker(job_context):
        registry.register(
            job_context.job_id,
            10,
            20,
            job_context=job_context,
        )
        request = registry.begin(job_context.job_id, "otp", "OTP")
        pending.set()
        result = request.wait()
        if result.cancelled:
            raise AutomationError("CHALLENGE_TIMEOUT", "Challenge timed out.")

    try:
        job = manager.submit("claim", 10, 20, "saved@gmail.com", worker)
        assert pending.wait(1)
        update = fake_callback_update(
            20,
            10,
            f"bridge_cancel:{job.job_id}",
        )
        context = fake_context(services=SimpleNamespace(
            bridge_registry=registry,
            job_manager=manager,
        ))

        asyncio.run(on_cancel(update, context))

        result = manager.wait(job.job_id, 2)
        assert result.status == JobStatus.CANCELLED
        assert result.error_code == "JOB_CANCELLED"
    finally:
        registry.cleanup_job(job.job_id)
        manager.shutdown()


def test_managed_create_worker_releases_every_job_resource_on_failure(monkeypatch):
    from handlers.create_handlers import _run_managed_create

    services = _handler_services()
    job_context = SimpleNamespace(
        job_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        register_driver=MagicMock(),
        unregister_driver=MagicMock(),
        raise_if_cancelled=MagicMock(),
    )
    proxy = SimpleNamespace(url="http://proxy.test:8080")
    services.proxy_manager.acquire.return_value = proxy
    runtime = SimpleNamespace(server_arg=None, extension_dir=None, cleanup=MagicMock())
    lease = MagicMock()
    driver = MagicMock()

    monkeypatch.setattr("handlers.create_handlers.prepare_proxy_runtime", lambda *args: runtime)
    monkeypatch.setattr("handlers.create_handlers.ProfileLease", lambda *args: lease)
    monkeypatch.setattr("handlers.create_handlers.build_driver", lambda *args, **kwargs: driver)
    monkeypatch.setattr(
        "handlers.create_handlers.probe_ip",
        lambda *args, **kwargs: {"success": True},
    )
    monkeypatch.setattr(
        "handlers.create_handlers.AccountCreator.run",
        MagicMock(side_effect=AutomationError("SIGNUP_FAILED", "Signup failed.")),
    )

    with pytest.raises(AutomationError):
        _run_managed_create(
            job_context,
            services,
            chat_id=10,
            user_id=20,
            account_key="saved@gmail.com",
            report=MagicMock(),
        )

    services.bridge_registry.register.assert_called_once_with(
        job_context.job_id,
        10,
        20,
        job_context=job_context,
    )
    services.bridge_registry.cleanup_job.assert_called_once_with(job_context.job_id)
    services.proxy_manager.report_success.assert_called_once_with(proxy)
    job_context.register_driver.assert_called_once_with(driver)
    job_context.unregister_driver.assert_called_once_with(driver)
    driver.quit.assert_called_once_with()
    runtime.cleanup.assert_called_once_with()
    lease.acquire.assert_called_once_with()
    lease.release.assert_called_once_with()


def test_create_proxy_preflight_failure_penalizes_proxy_before_browser(monkeypatch):
    from handlers.create_handlers import _run_managed_create

    services = _handler_services()
    proxy = SimpleNamespace(url="http://proxy.test:8080")
    services.proxy_manager.acquire.return_value = proxy
    job_context = SimpleNamespace(
        job_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        raise_if_cancelled=MagicMock(),
    )
    monkeypatch.setattr(
        "handlers.create_handlers.probe_ip",
        MagicMock(side_effect=AutomationError(
            "PROXY_NETWORK_FAILURE",
            "Proxy network check failed.",
            retryable=True,
            penalize_proxy=True,
        )),
    )
    build_driver = MagicMock()
    monkeypatch.setattr("handlers.create_handlers.build_driver", build_driver)

    with pytest.raises(AutomationError) as exc_info:
        _run_managed_create(
            job_context,
            services,
            chat_id=10,
            user_id=20,
            account_key="saved@gmail.com",
            report=MagicMock(),
        )

    assert exc_info.value.code == "PROXY_NETWORK_FAILURE"
    services.proxy_manager.report_failure.assert_called_once_with(proxy)
    services.proxy_manager.report_success.assert_not_called()
    build_driver.assert_not_called()


def test_create_cancellation_after_signup_skips_success_and_post_claim(monkeypatch):
    from handlers.create_handlers import _run_managed_create

    services = _handler_services()
    services.proxy_manager.acquire.return_value = None
    cancel_event = Event()

    def raise_if_cancelled():
        if cancel_event.is_set():
            raise AutomationError("JOB_CANCELLED", "Job cancelled.")

    job_context = SimpleNamespace(
        job_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        cancel_event=cancel_event,
        register_driver=MagicMock(),
        unregister_driver=MagicMock(),
        raise_if_cancelled=raise_if_cancelled,
    )
    runtime = SimpleNamespace(server_arg=None, extension_dir=None, cleanup=MagicMock())
    lease = MagicMock()
    driver = MagicMock()
    report = MagicMock()

    monkeypatch.setattr("handlers.create_handlers.prepare_proxy_runtime", lambda *args: runtime)
    monkeypatch.setattr("handlers.create_handlers.ProfileLease", lambda *args: lease)
    monkeypatch.setattr("handlers.create_handlers.build_driver", lambda *args, **kwargs: driver)

    def finish_signup(*args, **kwargs):
        cancel_event.set()
        return {"status": "created", "email": "saved@gmail.com"}

    monkeypatch.setattr("handlers.create_handlers.AccountCreator.run", finish_signup)
    post_claim = MagicMock()
    monkeypatch.setattr("handlers.create_handlers._claim_for_account", post_claim)

    with pytest.raises(AutomationError) as exc_info:
        _run_managed_create(
            job_context,
            services,
            chat_id=10,
            user_id=20,
            account_key="saved@gmail.com",
            report=report,
        )

    assert exc_info.value.code == "JOB_CANCELLED"
    assert not any("Akun dibuat" in call.args[0] for call in report.call_args_list)
    post_claim.assert_not_called()


def test_managed_create_cleanup_continues_when_driver_quit_fails(monkeypatch):
    from handlers.create_handlers import _run_managed_create

    services = _handler_services()
    job_context = SimpleNamespace(
        job_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        register_driver=MagicMock(),
        unregister_driver=MagicMock(),
        raise_if_cancelled=MagicMock(),
    )
    services.proxy_manager.acquire.return_value = None
    runtime = SimpleNamespace(server_arg=None, extension_dir=None, cleanup=MagicMock())
    lease = MagicMock()
    driver = MagicMock()
    driver.quit.side_effect = RuntimeError("driver quit failed")

    monkeypatch.setattr("handlers.create_handlers.prepare_proxy_runtime", lambda *args: runtime)
    monkeypatch.setattr("handlers.create_handlers.ProfileLease", lambda *args: lease)
    monkeypatch.setattr("handlers.create_handlers.build_driver", lambda *args, **kwargs: driver)
    monkeypatch.setattr(
        "handlers.create_handlers.AccountCreator.run",
        MagicMock(side_effect=AutomationError("SIGNUP_FAILED", "Signup failed.")),
    )

    with pytest.raises(AutomationError) as exc_info:
        _run_managed_create(
            job_context,
            services,
            chat_id=10,
            user_id=20,
            account_key="saved@gmail.com",
            report=MagicMock(),
        )

    assert exc_info.value.code == "SIGNUP_FAILED"
    job_context.unregister_driver.assert_called_once_with(driver)
    runtime.cleanup.assert_called_once_with()
    services.bridge_registry.cleanup_job.assert_called_once_with(job_context.job_id)
    lease.release.assert_called_once_with()


def test_managed_claim_cleanup_preserves_failure_when_driver_quit_fails(
    tmp_path, monkeypatch
):
    driver = MagicMock()
    driver.quit.side_effect = RuntimeError("driver quit failed")
    runtime = SimpleNamespace(server_arg=None, extension_dir=None, cleanup=MagicMock())
    manager = MagicMock()
    manager.acquire.return_value = None
    job_context = SimpleNamespace(
        job_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        cancel_event=Event(),
        register_driver=MagicMock(),
        unregister_driver=MagicMock(),
    )
    original = AutomationError("INVALID_CREDENTIALS", "Credentials rejected.")

    monkeypatch.setattr("handlers.claim_handlers.prepare_proxy_runtime", lambda *args: runtime)
    monkeypatch.setattr("handlers.claim_handlers.build_driver", lambda *args, **kwargs: driver)
    monkeypatch.setattr("services.google_login.login", MagicMock(side_effect=original))
    monkeypatch.setattr("handlers.claim_handlers.dump_browser_debug", MagicMock())

    with pytest.raises(AutomationError) as exc_info:
        _run_claim_flow(
            MagicMock(),
            MagicMock(),
            manager,
            bridge=None,
            email="saved@gmail.com",
            acc={"password": "secret"},
            job_context=job_context,
            profile_dir=tmp_path / "profile",
        )

    assert exc_info.value is original
    job_context.unregister_driver.assert_called_once_with(driver)
    runtime.cleanup.assert_called_once_with()


def test_claim_flow_passes_runtime_headless_setting_to_google_login(monkeypatch):
    driver = MagicMock()
    manager = MagicMock()
    manager.acquire.return_value = None
    login = MagicMock()
    monkeypatch.setattr(config, "HEADLESS", False)
    monkeypatch.setattr(
        "handlers.claim_handlers.build_driver",
        MagicMock(return_value=driver),
    )
    monkeypatch.setattr("services.google_login.login", login)
    monkeypatch.setattr(
        "services.offer_claim.claim_trial",
        MagicMock(return_value="https://payments.google.com/checkout/success"),
    )

    _run_claim_flow(
        MagicMock(),
        MagicMock(),
        manager,
        bridge=None,
        email="saved@gmail.com",
        acc={"password": "secret"},
        job_context=SimpleNamespace(job_id="job-headless", cancel_event=Event()),
    )

    assert login.call_args.kwargs["headless"] is False


def test_post_create_claim_passes_runtime_headless_setting_to_google_login(
    monkeypatch,
):
    from handlers.create_handlers import _claim_for_account

    repository = MagicMock()
    repository.get.return_value = {"password": "secret"}
    login = MagicMock()
    monkeypatch.setattr(config, "HEADLESS", False)
    monkeypatch.setattr("services.google_login.login", login)
    monkeypatch.setattr(
        "services.offer_claim.claim_trial",
        MagicMock(return_value="https://payments.google.com/checkout/success"),
    )

    _claim_for_account(
        MagicMock(),
        MagicMock(),
        repository,
        MagicMock(),
        bridge=None,
        email="saved@gmail.com",
        proxy=None,
    )

    assert login.call_args.kwargs["headless"] is False


def test_managed_claim_releases_profile_when_bridge_cleanup_fails(monkeypatch):
    from handlers.claim_handlers import _run_managed_claim

    services = _handler_services()
    services.bridge_registry.cleanup_job.side_effect = RuntimeError(
        "bridge cleanup failed"
    )
    lease = MagicMock()
    job_context = SimpleNamespace(job_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    original = AutomationError("CLAIM_FAILED", "Claim failed.")
    monkeypatch.setattr("handlers.claim_handlers.ProfileLease", lambda *args: lease)
    monkeypatch.setattr(
        "handlers.claim_handlers._run_claim_flow",
        MagicMock(side_effect=original),
    )

    with pytest.raises(AutomationError) as exc_info:
        _run_managed_claim(
            job_context,
            services,
            chat_id=10,
            user_id=20,
            email="saved@gmail.com",
            account={"password": "secret"},
            report=MagicMock(),
        )

    assert exc_info.value is original
    lease.release.assert_called_once_with()


def _seed_incomplete(repository, *, expected_state="names"):
    repository.upsert("saved@gmail.com", {
        "status": "incomplete",
        "signup_context": {
            "first_name": "Budi",
            "last_name": "Santoso",
            "birth_year": 1995,
            "birth_month": 4,
            "birth_day": 12,
            "username": "saved",
            "email": "saved@gmail.com",
            "password": "ExistingPass1!",
            "expected_state": expected_state,
            "last_url": "https://accounts.google.com/signup/previous",
            "completed_states": [],
            "attempt_count": 1,
        },
    })


def test_start_persists_identity_before_google_navigation(repository, bridge):
    observed = {}

    class InspectingDriver(ScriptedSignupDriver):
        def get(self, url):
            emails = repository.list_emails()
            assert len(emails) == 1
            record = repository.get(emails[0])
            observed["email"] = emails[0]
            observed["context"] = record["signup_context"].copy()
            observed["status"] = record["status"]
            self.current_url = url

    driver = InspectingDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        ),
        (
            "https://accounts.google.com/signup/password",
            "input[name=Passwd]",
        ),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    result = AccountCreator(driver, repository, bridge).start()

    assert observed["status"] == "incomplete"
    assert observed["context"]["attempt_count"] == 1
    assert observed["context"]["email"] == observed["email"]
    assert observed["context"]["username"] + "@gmail.com" == observed["email"]
    assert result["email"] == observed["email"]


def test_marker_change_on_same_url_counts_as_transition(repository, bridge):
    _seed_incomplete(repository, expected_state="username_pick")
    signup_url = "https://accounts.google.com/signup/form"
    driver = ScriptedSignupDriver([
        (signup_url, "input[name=Username]"),
        (signup_url, "input[name=Passwd]"),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    result = AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert result["status"] == "created"
    assert driver.typed_into("username") == "saved"
    assert driver.typed_into("password") == "ExistingPass1!"


def test_resume_executes_handlers_for_actual_scripted_pages(repository, bridge):
    _seed_incomplete(repository)
    driver = ScriptedSignupDriver([
        ("https://accounts.google.com/signup/names", "input[name=firstName]"),
        ("https://accounts.google.com/signup/birth", "input[name=day]"),
        ("https://accounts.google.com/signup/phone", "input[type=tel]"),
        ("https://accounts.google.com/signup/otp", "input[name=code]"),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    result = AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert result["status"] == "created"
    assert driver.typed_into("first_name") == "Budi"
    assert driver.typed_into("last_name") == "Santoso"
    assert driver.typed_into("birth_day") == "12"
    assert driver.typed_into("birth_month") == "4"
    assert driver.typed_into("birth_year") == "1995"
    assert driver.typed_into("phone") == "123456"
    assert driver.typed_into("otp") == "123456"
    assert [request[1] for request in bridge.requests] == ["phone", "otp"]


def test_resume_checks_job_cancellation_before_handling_page(repository):
    _seed_incomplete(repository, expected_state="username_pick")

    class CancelledBridge(FakeBridge):
        def raise_if_cancelled(self):
            raise AutomationError("JOB_CANCELLED", "Job cancelled.")

    driver = ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        ),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, CancelledBridge()).resume(
            "saved@gmail.com"
        )

    assert exc_info.value.code == "JOB_CANCELLED"
    assert driver.typed_into("username") is None


def test_exhausted_handlers_without_authenticated_signal_is_not_success(
    repository, bridge
):
    _seed_incomplete(repository, expected_state="recovery_optional")
    driver = ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/recovery",
            "recovery-optional",
        ),
        (
            "https://accounts.google.com/signup/complete",
            "div.unknown",
        ),
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert exc_info.value.code == "SIGNUP_SUCCESS_UNVERIFIED"
    assert repository.get("saved@gmail.com")["status"] == "incomplete"


def test_account_marker_inside_signup_is_not_authenticated(repository, bridge):
    _seed_incomplete(repository)
    driver = ScriptedSignupDriver([
        ("https://accounts.google.com/signup/complete", "account-marker")
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert exc_info.value.code == "SIGNUP_SUCCESS_UNVERIFIED"
    assert repository.get("saved@gmail.com")["status"] == "incomplete"


def test_account_marker_on_myaccount_signup_path_is_not_authenticated(
    repository, bridge
):
    _seed_incomplete(repository)
    driver = ScriptedSignupDriver([
        ("https://myaccount.google.com/signup/complete", "account-marker")
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert exc_info.value.code == "SIGNUP_SUCCESS_UNVERIFIED"
    assert repository.get("saved@gmail.com")["status"] == "incomplete"


def test_account_marker_on_external_hostname_is_not_authenticated(
    repository, bridge
):
    _seed_incomplete(repository)
    driver = ScriptedSignupDriver([
        ("https://attacker.example/finished", "account-marker")
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert exc_info.value.code == "SIGNUP_SUCCESS_UNVERIFIED"
    assert repository.get("saved@gmail.com")["status"] == "incomplete"


def test_automation_failure_is_persisted_with_sanitized_message(repository):
    _seed_incomplete(repository, expected_state="username_pick")

    class FailingBridge(FakeBridge):
        def raise_if_cancelled(self):
            raise AutomationError(
                "UPSTREAM_FAILURE",
                "password=ExistingPass1! was rejected",
            )

    driver = ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        )
    ])

    with pytest.raises(AutomationError):
        AccountCreator(driver, repository, FailingBridge()).resume(
            "saved@gmail.com"
        )

    saved = repository.get("saved@gmail.com")
    assert saved["status"] == "incomplete"
    assert saved["last_error_code"] == "UPSTREAM_FAILURE"
    assert saved["last_error_message"] == "password=[REDACTED] was rejected"
    assert saved["last_error_at"].endswith("+00:00")
    assert saved["signup_context"]["last_url"] == driver.current_url


def test_failure_redacts_unlabelled_persisted_password(repository):
    _seed_incomplete(repository, expected_state="username_pick")

    class SecretLeakingBridge(FakeBridge):
        def raise_if_cancelled(self):
            raise AutomationError(
                "UPSTREAM_FAILURE",
                "credential ExistingPass1! was rejected",
            )

    driver = ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        )
    ])

    with pytest.raises(AutomationError):
        AccountCreator(driver, repository, SecretLeakingBridge()).resume(
            "saved@gmail.com"
        )

    saved = repository.get("saved@gmail.com")
    assert saved["last_error_message"] == "credential [REDACTED] was rejected"
    assert "ExistingPass1!" not in saved["last_error_message"]


def test_start_persists_structured_navigation_failure(repository, bridge):
    class NavigationFailureDriver(ScriptedSignupDriver):
        def get(self, url):
            raise AutomationError(
                "SIGNUP_NAVIGATION_FAILED",
                "Signup navigation failed.",
            )

    driver = NavigationFailureDriver([
        ("about:blank", "div.unknown")
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).start()

    assert exc_info.value.code == "SIGNUP_NAVIGATION_FAILED"
    emails = repository.list_emails()
    assert len(emails) == 1
    saved = repository.get(emails[0])
    assert saved["status"] == "incomplete"
    assert saved["last_error_code"] == "SIGNUP_NAVIGATION_FAILED"


def test_real_authenticated_marker_outside_signup_completes(repository, bridge):
    _seed_incomplete(repository)
    driver = ScriptedSignupDriver([
        (
            "https://myaccount.google.com/",
            'a[href*="SignOutOptions"]',
        )
    ])

    result = AccountCreator(driver, repository, bridge).resume(
        "saved@gmail.com"
    )

    assert result["status"] == "created"
    assert repository.get("saved@gmail.com")["status"] == "created"


def test_legacy_run_entrypoint_routes_incomplete_email_to_real_resume(
    repository, bridge
):
    _seed_incomplete(repository, expected_state="username_pick")

    class ResumeDriver(ScriptedSignupDriver):
        def get(self, url):
            raise AssertionError("resume must reconcile the current page")

    driver = ResumeDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        ),
        (
            "https://accounts.google.com/signup/password",
            "input[name=Passwd]",
        ),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    result = AccountCreator(driver, repository, bridge).run(
        email_hint="saved@gmail.com"
    )

    assert result["status"] == "created"
    assert driver.typed_into("username") == "saved"
    assert driver.typed_into("password") == "ExistingPass1!"


def test_legacy_run_entrypoint_persists_local_part_for_new_hint(
    repository, bridge
):
    driver = ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        ),
        (
            "https://accounts.google.com/signup/password",
            "input[name=Passwd]",
        ),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    result = AccountCreator(driver, repository, bridge).run(
        email_hint="saved@gmail.com"
    )

    assert result["email"] == "saved@gmail.com"
    assert driver.typed_into("username") == "saved"
    saved_context = repository.get("saved@gmail.com")["signup_context"]
    assert saved_context["username"] == "saved"


def test_run_rejects_created_account_hint_without_overwriting(repository, bridge):
    original = {
        "status": "created",
        "password": "OriginalPass1!",
        "signup_context": {
            "first_name": "Original",
            "last_name": "Owner",
            "birth_year": 1990,
            "birth_month": 2,
            "birth_day": 3,
            "username": "saved",
            "email": "saved@gmail.com",
            "password": "OriginalPass1!",
            "expected_state": "done",
            "last_url": "https://myaccount.google.com/",
            "completed_states": ["password"],
            "attempt_count": 1,
        },
    }
    repository.upsert("saved@gmail.com", original)
    driver = ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        ),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).run(
            email_hint="saved@gmail.com"
        )

    assert exc_info.value.code == "ACCOUNT_ALREADY_EXISTS"
    assert repository.get("saved@gmail.com") == original
    assert driver.typed == {}


def test_birth_handler_uses_selenium_select_controls(
    repository, bridge, monkeypatch
):
    _seed_incomplete(repository, expected_state="birth_gender")

    class SelectElement:
        tag_name = "select"

        def __init__(self):
            self.selected_value = None
            self.selected_index = None

        def clear(self):
            raise AssertionError("select controls must not be cleared")

        def send_keys(self, value):
            raise AssertionError("select controls must not use send_keys")

    class RecordingSelect:
        def __init__(self, element):
            self.element = element

        def select_by_value(self, value):
            self.element.selected_value = str(value)

        def select_by_index(self, index):
            self.element.selected_index = index

    month = SelectElement()
    gender = SelectElement()

    class SelectDriver(ScriptedSignupDriver):
        def find_elements(self, by, selector):
            if self.marker == "input[name=day]":
                if selector == "select[name=month]":
                    return [month]
                if selector == "select[name=gender]":
                    return [gender]
            return super().find_elements(by, selector)

    monkeypatch.setattr(
        "services.account_creator.Select", RecordingSelect, raising=False
    )
    driver = SelectDriver([
        ("https://accounts.google.com/signup/birth", "input[name=day]"),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    result = AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert result["status"] == "created"
    assert month.selected_value == "4"
    assert gender.selected_index == 1


def test_delayed_recovery_transition_does_not_trigger_second_action(
    repository, bridge
):
    _seed_incomplete(repository, expected_state="recovery_optional")

    class SkipElement:
        def __init__(self, driver):
            self.driver = driver

        def click(self):
            self.driver.skip_clicks += 1
            self.driver.submitted = True

    class DelayedRecoveryDriver(ScriptedSignupDriver):
        def __init__(self, pages):
            super().__init__(pages)
            self.transition_timeout = 0.2
            self.skip_clicks = 0
            self.broad_actions = 0
            self.submitted = False
            self.transition_checks = 0
            self.skip_element = SkipElement(self)

        def find_elements(self, by, selector):
            if self.index == 0 and selector == "span.skip":
                return [self.skip_element]
            if (
                self.index == 0
                and selector == "recovery-optional"
                and self.submitted
            ):
                self.transition_checks += 1
                if self.transition_checks >= 4:
                    self.index = 1
                    self.current_url = self.pages[1][0]
                    return []
            return super().find_elements(by, selector)

        def advance(self):
            self.broad_actions += 1
            super().advance()

    driver = DelayedRecoveryDriver([
        (
            "https://accounts.google.com/signup/recovery",
            "recovery-optional",
        ),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    result = AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert result["status"] == "created"
    assert driver.skip_clicks == 1
    assert driver.broad_actions == 0


def test_twentieth_state_action_may_transition_to_done(repository, bridge):
    _seed_incomplete(repository, expected_state="username_pick")
    pages = [
        (
            f"https://accounts.google.com/signup/step-{index}",
            (
                "input[name=Username]"
                if index % 2 == 0
                else "input[name=Passwd]"
            ),
        )
        for index in range(20)
    ]
    pages.append(("https://myaccount.google.com/", "account-marker"))
    driver = ScriptedSignupDriver(pages)

    result = AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert result["status"] == "created"
    assert driver.index == 20


def test_claim_boundary_persists_sanitized_error_without_proxy_penalty(
    monkeypatch,
):
    driver = MagicMock()
    store = MagicMock()
    proxy = SimpleNamespace(server_arg="http://proxy.test:8080")
    manager = MagicMock()
    manager.acquire.return_value = proxy
    context = SimpleNamespace(job_id="job-1", cancel_event=Event())
    debug = MagicMock()
    sleep = MagicMock()
    error = AutomationError(
        "INVALID_CREDENTIALS",
        "password=SuperSecret1! was rejected",
    )

    monkeypatch.setattr("handlers.claim_handlers.build_driver", lambda *args: driver)
    monkeypatch.setattr(
        "services.google_login.login",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "services.offer_claim.claim_trial",
        MagicMock(side_effect=error),
    )
    monkeypatch.setattr("handlers.claim_handlers.dump_browser_debug", debug)
    monkeypatch.setattr("handlers.claim_handlers.time.sleep", sleep)

    with pytest.raises(AutomationError) as exc_info:
        _run_claim_flow(
            MagicMock(),
            store,
            manager,
            bridge=None,
            email="saved@gmail.com",
            acc={"password": "SuperSecret1!"},
            job_context=context,
        )

    assert exc_info.value is error
    saved = store.upsert.call_args.args[1]
    assert saved["last_error_code"] == "INVALID_CREDENTIALS"
    assert saved["last_error_message"] == "password=[REDACTED] was rejected"
    assert saved["last_error_at"].endswith("+00:00")
    manager.report_failure.assert_not_called()
    sleep.assert_not_called()
    debug.assert_called_once_with(
        driver,
        "job-1",
        "INVALID_CREDENTIALS",
        config.LOGS_DIR,
    )


def test_claim_cancellation_after_checkout_discovery_skips_persistence(monkeypatch):
    driver = MagicMock()
    store = MagicMock()
    manager = MagicMock()
    manager.acquire.return_value = None
    cancel_event = Event()
    context = SimpleNamespace(job_id="job-cancel", cancel_event=cancel_event)
    report = MagicMock()

    def discover_checkout(*args):
        cancel_event.set()
        return "https://payments.google.com/checkout/success"

    monkeypatch.setattr("handlers.claim_handlers.build_driver", lambda *args: driver)
    monkeypatch.setattr(
        "services.google_login.login",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr("services.offer_claim.claim_trial", discover_checkout)

    with pytest.raises(AutomationError) as exc_info:
        _run_claim_flow(
            report,
            store,
            manager,
            bridge=None,
            email="saved@gmail.com",
            acc={"password": "secret"},
            job_context=context,
        )

    assert exc_info.value.code == "JOB_CANCELLED"
    assert not any(
        call.args[1].get("checkout_url")
        for call in store.upsert.call_args_list
    )
    assert not any("URL checkout" in call.args[0] for call in report.call_args_list)


def test_claim_uses_job_context_cancellation_api_before_browser(monkeypatch):
    context = SimpleNamespace(
        job_id="job-cancel",
        raise_if_cancelled=MagicMock(
            side_effect=AutomationError("JOB_CANCELLED", "Job cancelled.")
        ),
    )
    manager = MagicMock()
    manager.acquire.return_value = None
    build_driver = MagicMock()
    monkeypatch.setattr("handlers.claim_handlers.build_driver", build_driver)

    with pytest.raises(AutomationError) as exc_info:
        _run_claim_flow(
            MagicMock(),
            MagicMock(),
            manager,
            bridge=None,
            email="saved@gmail.com",
            acc={"password": "secret"},
            job_context=context,
        )

    assert exc_info.value.code == "JOB_CANCELLED"
    context.raise_if_cancelled.assert_called_once_with()
    build_driver.assert_not_called()


def test_signup_cancellation_supersedes_browser_failure_persistence():
    class CancelOnNavigationBridge(FakeBridge):
        def __init__(self):
            super().__init__()
            self.cancelled = False

        def raise_if_cancelled(self):
            if self.cancelled:
                raise AutomationError("JOB_CANCELLED", "Job cancelled.")

    bridge = CancelOnNavigationBridge()
    repository = MagicMock()
    repository.get.return_value = None
    driver = MagicMock(current_url="about:blank")

    def cancelled_navigation(*args):
        bridge.cancelled = True
        raise AutomationError("BROWSER_OPERATION_FAILED", "Browser failed.")

    driver.get.side_effect = cancelled_navigation

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).run("saved@gmail.com")

    assert exc_info.value.code == "JOB_CANCELLED"
    assert not any(
        call.args[1].get("last_error_code")
        for call in repository.upsert.call_args_list
    )


def test_signup_checks_cancellation_again_before_created_persistence(repository):
    _seed_incomplete(repository)

    class CancelAtCompletionBridge(FakeBridge):
        def __init__(self):
            super().__init__()
            self.checks = 0

        def raise_if_cancelled(self):
            self.checks += 1
            if self.checks >= 3:
                raise AutomationError("JOB_CANCELLED", "Job cancelled.")

    driver = ScriptedSignupDriver([
        ("https://myaccount.google.com/", "account-marker"),
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, CancelAtCompletionBridge()).resume(
            "saved@gmail.com"
        )

    assert exc_info.value.code == "JOB_CANCELLED"
    assert repository.get("saved@gmail.com")["status"] == "incomplete"


def test_claim_retry_honors_cancellation_before_next_attempt(monkeypatch):
    driver = MagicMock()
    store = MagicMock()
    proxy = SimpleNamespace(server_arg="http://proxy.test:8080")
    context = SimpleNamespace(job_id="job-2", cancel_event=Event())
    manager = MagicMock()
    manager.acquire.return_value = proxy
    manager.report_failure.side_effect = lambda value: context.cancel_event.set()
    operation = MagicMock(
        side_effect=AutomationError(
            "NETWORK_FAILURE",
            "Jaringan gagal.",
            retryable=True,
            penalize_proxy=True,
        )
    )
    sleep = MagicMock()
    delay = MagicMock(return_value=0)

    monkeypatch.setattr("handlers.claim_handlers.build_driver", lambda *args: driver)
    monkeypatch.setattr(
        "services.google_login.login",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr("services.offer_claim.claim_trial", operation)
    monkeypatch.setattr("handlers.claim_handlers.dump_browser_debug", MagicMock())
    monkeypatch.setattr("handlers.claim_handlers.time.sleep", sleep)
    monkeypatch.setattr("handlers.claim_handlers.random.uniform", delay)

    with pytest.raises(AutomationError) as exc_info:
        _run_claim_flow(
            MagicMock(),
            store,
            manager,
            bridge=None,
            email="saved@gmail.com",
            acc={"password": "secret"},
            job_context=context,
        )

    assert exc_info.value.code == "JOB_CANCELLED"
    operation.assert_called_once_with(driver, None)
    manager.report_failure.assert_called_once_with(proxy)
    delay.assert_not_called()
    sleep.assert_not_called()


def test_claim_retry_checks_cancellation_immediately_before_sleep(monkeypatch):
    driver = MagicMock()
    store = MagicMock()
    context = SimpleNamespace(job_id="job-3", cancel_event=Event())
    manager = MagicMock()
    manager.acquire.return_value = None
    operation = MagicMock(
        side_effect=AutomationError(
            "OFFER_NAVIGATION_FAILED",
            "Halaman gagal dimuat.",
            retryable=True,
        )
    )
    sleep = MagicMock()

    def cancel_while_computing_delay(*args):
        context.cancel_event.set()
        return 0

    monkeypatch.setattr("handlers.claim_handlers.build_driver", lambda *args: driver)
    monkeypatch.setattr(
        "services.google_login.login",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr("services.offer_claim.claim_trial", operation)
    monkeypatch.setattr("handlers.claim_handlers.dump_browser_debug", MagicMock())
    monkeypatch.setattr("handlers.claim_handlers.time.sleep", sleep)
    monkeypatch.setattr(
        "handlers.claim_handlers.random.uniform",
        cancel_while_computing_delay,
    )

    with pytest.raises(AutomationError) as exc_info:
        _run_claim_flow(
            MagicMock(),
            store,
            manager,
            bridge=None,
            email="saved@gmail.com",
            acc={"password": "secret"},
            job_context=context,
        )

    assert exc_info.value.code == "JOB_CANCELLED"
    operation.assert_called_once_with(driver, None)
    manager.report_failure.assert_not_called()
    sleep.assert_not_called()


def test_claim_normalizes_unexpected_browser_failure_without_leaking_details(
    monkeypatch,
):
    driver = MagicMock()
    store = MagicMock()
    proxy = SimpleNamespace(server_arg="http://proxy.test:8080")
    manager = MagicMock()
    manager.acquire.return_value = proxy
    report = MagicMock()
    login = MagicMock(
        side_effect=RuntimeError("password=RawSeleniumSecret driver exploded")
    )
    debug = MagicMock()
    sleep = MagicMock()

    monkeypatch.setattr(config, "MAX_RETRIES", 2)
    monkeypatch.setattr("handlers.claim_handlers.build_driver", lambda *args: driver)
    monkeypatch.setattr("services.google_login.login", login)
    monkeypatch.setattr("services.offer_claim.claim_trial", MagicMock())
    monkeypatch.setattr("handlers.claim_handlers.dump_browser_debug", debug)
    monkeypatch.setattr("handlers.claim_handlers.time.sleep", sleep)
    monkeypatch.setattr("handlers.claim_handlers.random.uniform", lambda *args: 0)

    with pytest.raises(AutomationError) as exc_info:
        _run_claim_flow(
            report,
            store,
            manager,
            bridge=None,
            email="saved@gmail.com",
            acc={"password": "SavedPassword1!"},
            job_context=SimpleNamespace(job_id="job-4", cancel_event=Event()),
        )

    error = exc_info.value
    assert error.code == "BROWSER_OPERATION_FAILED"
    assert error.public_message == "Operasi browser gagal. Coba lagi."
    assert error.retryable is True
    assert error.penalize_proxy is True
    assert error.__cause__ is None
    assert error.__suppress_context__ is True
    assert login.call_count == 2
    assert manager.report_failure.call_count == 2
    assert sleep.call_count == 1
    assert debug.call_count == 2
    saved = store.upsert.call_args.args[1]
    assert saved["last_error_code"] == "BROWSER_OPERATION_FAILED"
    assert saved["last_error_message"] == "Operasi browser gagal. Coba lagi."
    assert "RawSeleniumSecret" not in str(report.call_args_list)
    assert "RawSeleniumSecret" not in str(store.upsert.call_args_list)


def test_penalized_proxy_is_cleared_when_no_healthy_replacement_exists(
    monkeypatch,
):
    first_driver = MagicMock()
    second_driver = MagicMock()
    store = MagicMock()
    proxy = SimpleNamespace(server_arg="http://proxy.test:8080")
    manager = MagicMock()
    manager.acquire.side_effect = [proxy, None]
    report = MagicMock()
    proxy_args = []
    claim = MagicMock(
        side_effect=[
            AutomationError(
                "NETWORK_FAILURE",
                "Jaringan gagal.",
                retryable=True,
                penalize_proxy=True,
            ),
            "https://payments.google.com/checkout/success",
        ]
    )

    def record_proxy_arg(profile_dir, proxy_arg, headless):
        proxy_args.append(proxy_arg)
        return []

    monkeypatch.setattr(config, "MAX_RETRIES", 2)
    monkeypatch.setattr("handlers.claim_handlers.build_chrome_args", record_proxy_arg)
    monkeypatch.setattr(
        "handlers.claim_handlers.build_driver",
        MagicMock(side_effect=[first_driver, second_driver]),
    )
    monkeypatch.setattr("handlers.claim_handlers.make_options", lambda args: args)
    monkeypatch.setattr(
        "handlers.claim_handlers.create_device_profile",
        lambda: object(),
    )
    monkeypatch.setattr(
        "services.google_login.login",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr("services.offer_claim.claim_trial", claim)
    monkeypatch.setattr("handlers.claim_handlers.dump_browser_debug", MagicMock())
    monkeypatch.setattr("handlers.claim_handlers.time.sleep", lambda delay: None)
    monkeypatch.setattr("handlers.claim_handlers.random.uniform", lambda *args: 0)

    result = _run_claim_flow(
        report,
        store,
        manager,
        bridge=None,
        email="saved@gmail.com",
        acc={"password": "secret"},
        job_context=SimpleNamespace(job_id="job-5", cancel_event=Event()),
    )

    assert result == "https://payments.google.com/checkout/success"
    assert proxy_args == [proxy.server_arg, None]
    manager.report_failure.assert_called_once_with(proxy)
    manager.report_success.assert_not_called()
    assert any(
        "koneksi langsung" in call.args[0]
        for call in report.call_args_list
    )

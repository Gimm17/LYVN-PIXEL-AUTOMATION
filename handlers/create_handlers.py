"""Managed ``/create`` and ``/resume`` account workflows."""
import asyncio
import logging
import random
import sys

from telegram.ext import ContextTypes

import config
from core.errors import AutomationError
from core.profile_paths import ProfileLease, canonical_account_key, profile_path_for
from handlers.common import get_services, require_admin
from services.account_creator import AccountCreator, generate_username
from services.browser_factory import (
    add_proxy_extension,
    build_chrome_args,
    build_driver,
    make_options,
)
from services.captcha_bridge import CaptchaBridge
from services.diagnostics import cleanup_debug_artifacts
from services.network_diagnostics import probe_ip
from services.proxy_transport import prepare_proxy_runtime

log = logging.getLogger(__name__)


def _threadsafe_reporter(context, chat_id: int, loop):
    def report(text: str) -> None:
        asyncio.run_coroutine_threadsafe(
            context.bot.send_message(chat_id, text),
            loop,
        )

    return report


@require_admin
async def cmd_create(update, context: ContextTypes.DEFAULT_TYPE):
    services = get_services(context)
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    hint = generate_username("user", random.choice(["lyvn", "pixel", "auto"]))
    account_key = canonical_account_key(f"{hint}@gmail.com")
    report = _threadsafe_reporter(context, chat_id, asyncio.get_running_loop())

    def worker(job_context):
        _run_managed_create(
            job_context,
            services,
            chat_id=chat_id,
            user_id=user_id,
            account_key=account_key,
            report=report,
        )

    try:
        record = services.job_manager.submit(
            kind="create",
            chat_id=chat_id,
            user_id=user_id,
            account=account_key,
            worker=worker,
        )
    except AutomationError as error:
        await update.effective_message.reply_text(error.public_message)
        return
    await update.effective_message.reply_text(f"Job dibuat: {record.job_id}")


@require_admin
async def cmd_resume(update, context: ContextTypes.DEFAULT_TYPE):
    services = get_services(context)
    incomplete = services.repository.find_by_status("incomplete")
    requested = canonical_account_key(context.args[0]) if context.args else ""

    if requested:
        if requested not in incomplete:
            await update.effective_message.reply_text(
                "Akun incomplete tersebut tidak ditemukan."
            )
            return
        account_key = requested
    elif not incomplete:
        await update.effective_message.reply_text("Tidak ada akun incomplete.")
        return
    elif len(incomplete) > 1:
        await update.effective_message.reply_text(
            "Ada beberapa akun incomplete. Gunakan /resume email."
        )
        return
    else:
        account_key = incomplete[0]

    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    report = _threadsafe_reporter(context, chat_id, asyncio.get_running_loop())

    def worker(job_context):
        _run_managed_create(
            job_context,
            services,
            chat_id=chat_id,
            user_id=user_id,
            account_key=account_key,
            report=report,
        )

    try:
        record = services.job_manager.submit(
            kind="resume",
            chat_id=chat_id,
            user_id=user_id,
            account=account_key,
            worker=worker,
        )
    except AutomationError as error:
        await update.effective_message.reply_text(error.public_message)
        return
    await update.effective_message.reply_text(f"Job dibuat: {record.job_id}")


def _run_managed_create(
    job_context,
    services,
    *,
    chat_id: int,
    user_id: int,
    account_key: str,
    report,
) -> None:
    """Run one account workflow with job-scoped browser resources."""
    account_key = canonical_account_key(account_key)
    proxy = services.proxy_manager.acquire(account_key)
    runtime = None
    driver = None
    lease = ProfileLease(profile_path_for(account_key))
    bridge_registered = False
    lease_acquired = False
    try:
        services.bridge_registry.register(
            job_context.job_id,
            chat_id,
            user_id,
            job_context=job_context,
        )
        bridge_registered = True
        bridge = CaptchaBridge(
            config.MANUAL_TIMEOUT_SECONDS,
            registry=services.bridge_registry,
            job_id=job_context.job_id,
            job_context=job_context,
        )
        job_context.raise_if_cancelled()
        if proxy is not None:
            try:
                probe_ip(proxy.url)
            except AutomationError as error:
                if error.penalize_proxy:
                    services.proxy_manager.report_failure(proxy)
                raise
            services.proxy_manager.report_success(proxy)
        job_context.raise_if_cancelled()
        runtime = prepare_proxy_runtime(
            proxy,
            config.DATA_DIR / "proxy_runtime",
            job_context.job_id,
        )
        lease.acquire()
        lease_acquired = True
        args = build_chrome_args(
            str(lease.profile_dir),
            runtime.server_arg,
            headless=config.HEADLESS,
        )
        options = make_options(args)
        add_proxy_extension(options, runtime)
        driver = build_driver(options)
        job_context.register_driver(driver)
        job_context.raise_if_cancelled()

        report("🆕 Memulai pendaftaran akun…")
        result = AccountCreator(driver, services.repository, bridge).run(
            email_hint=account_key
        )
        job_context.raise_if_cancelled()
        if result["status"] != "created":
            state = result.get("state", "-")
            report(f"Pendaftaran terhenti di state {state}. Gunakan /resume.")
            return
        email = result["email"]
        job_context.raise_if_cancelled()
        report(f"✅ Akun dibuat: {email}")
        job_context.raise_if_cancelled()
        _claim_for_account(
            report,
            driver,
            services.repository,
            services.proxy_manager,
            bridge,
            email,
            proxy,
            job_context=job_context,
        )
    finally:
        cleanup_failed = False
        active_error = sys.exc_info()[0] is not None
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                cleanup_failed = True
            finally:
                try:
                    job_context.unregister_driver(driver)
                except Exception:
                    cleanup_failed = True
        if runtime is not None:
            try:
                runtime.cleanup()
            except Exception:
                cleanup_failed = True
        if bridge_registered:
            try:
                services.bridge_registry.cleanup_job(job_context.job_id)
            except Exception:
                cleanup_failed = True
        if lease_acquired:
            try:
                lease.release()
            except Exception:
                cleanup_failed = True
        try:
            cleanup_debug_artifacts(
                config.LOGS_DIR,
                config.DEBUG_ARTIFACT_RETENTION_DAYS,
            )
        except Exception:
            cleanup_failed = True
        if cleanup_failed and not active_error:
            raise AutomationError(
                "RESOURCE_CLEANUP_FAILED",
                "Job resources could not be fully released.",
            )


def _claim_for_account(
    report,
    driver,
    repository,
    manager,
    bridge,
    email,
    proxy,
    *,
    job_context=None,
):
    """Claim after account creation using the already authenticated browser."""
    from services.google_login import login as google_login
    from services.offer_claim import claim_trial

    email = canonical_account_key(email)
    if job_context is not None:
        job_context.raise_if_cancelled()
    account = repository.get(email) or {}
    password = bytearray(account.get("password", "").encode())
    try:
        google_login(
            driver,
            email,
            password.decode(),
            account.get("totp_secret", ""),
            bridge,
            headless=config.HEADLESS,
        )
        if job_context is not None:
            job_context.raise_if_cancelled()
        report("🔎 Mencari offer Gemini Pro…")
        url = claim_trial(driver, bridge)
        if job_context is not None:
            job_context.raise_if_cancelled()
        repository.upsert(email, {"checkout_url": url})
        if job_context is not None:
            job_context.raise_if_cancelled()
        report(f"🎉 URL checkout:\n{url}")
    except AutomationError as error:
        if job_context is not None:
            job_context.raise_if_cancelled()
        if error.code == "JOB_CANCELLED":
            raise
        log.warning("post-create claim failed code=%s", error.code)
        report(f"❌ Claim gagal: {error.public_message}")
        if proxy is not None and error.penalize_proxy:
            manager.report_failure(proxy)
        raise
    except Exception:
        if job_context is not None:
            job_context.raise_if_cancelled()
        log.error("unexpected post-create claim failure")
        report("❌ Claim gagal secara tidak terduga.")
        raise AutomationError(
            "UNEXPECTED_ERROR",
            "Claim gagal secara tidak terduga.",
        ) from None
    finally:
        for index in range(len(password)):
            password[index] = 0

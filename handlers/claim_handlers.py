"""Managed claims, job controls, and challenge routing."""
import asyncio
import logging
import random
import re
import sys
import time
from datetime import datetime, timezone

from telegram.ext import ContextTypes

import config
from core.errors import AutomationError
from core.profile_paths import ProfileLease, canonical_account_key, profile_path_for
from core.proxy_manager import ProxyManager
from handlers.common import get_services, require_admin
from services.browser_factory import (
    add_proxy_extension,
    build_chrome_args,
    build_driver,
    make_options,
)
from services.captcha_bridge import CaptchaBridge
from services.device_simulator import create_device_profile
from services.diagnostics import cleanup_debug_artifacts, dump_browser_debug
from services.network_diagnostics import probe_ip
from services.offer_claim import retry_claim, should_retry
from services.proxy_transport import prepare_proxy_runtime

log = logging.getLogger(__name__)

_SECRET_ASSIGNMENT_RE = re.compile(
    r"\b(password|passwd|token|secret|api[_-]?key)\s*([=:]\s*)"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
    re.IGNORECASE,
)


@require_admin
async def cmd_jobs(update, context: ContextTypes.DEFAULT_TYPE):
    records = get_services(context).job_manager.list_for_chat(
        update.effective_chat.id
    )
    if not records:
        await update.effective_message.reply_text("(belum ada job)")
        return
    lines = []
    for record in records:
        status = getattr(record.status, "value", str(record.status))
        suffix = f" [{record.error_code}]" if record.error_code else ""
        lines.append(f"{record.job_id} — {record.kind} — {status}{suffix}")
    await update.effective_message.reply_text("\n".join(lines))


@require_admin
async def cmd_cancel(update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) != 1:
        await update.effective_message.reply_text("Format: /cancel job_id")
        return
    services = get_services(context)
    ok = services.job_manager.request_cancel(
        context.args[0],
        chat_id=update.effective_chat.id,
        user_id=update.effective_user.id,
    )
    services.bridge_registry.cancel(
        context.args[0],
        update.effective_chat.id,
        update.effective_user.id,
    )
    await update.effective_message.reply_text(
        "Permintaan pembatalan diterima." if ok else "Job tidak ditemukan / bukan milik Anda."
    )


@require_admin
async def cmd_answer(update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 2:
        await update.effective_message.reply_text("Format: /answer job_id value")
        return
    job_id, answer = context.args[0], " ".join(context.args[1:]).strip()
    try:
        ok = get_services(context).bridge_registry.resolve(
            job_id,
            update.effective_chat.id,
            update.effective_user.id,
            answer,
        )
    except AutomationError as error:
        await update.effective_message.reply_text(error.public_message)
        return
    await update.effective_message.reply_text(
        "✅ Diterima." if ok else "Tidak ada challenge aktif untuk job ini."
    )


@require_admin
async def cmd_netcheck(update, context: ContextTypes.DEFAULT_TYPE):
    """Probe the selected HTTP route without launching Chrome or visiting Google."""
    services = get_services(context)
    proxy = services.proxy_manager.acquire(
        f"netcheck:{update.effective_chat.id}:{update.effective_user.id}"
    )
    try:
        info = await asyncio.to_thread(probe_ip, proxy.url if proxy else None)
    except AutomationError as error:
        if proxy is not None and error.penalize_proxy:
            services.proxy_manager.report_failure(proxy)
        await update.effective_message.reply_text(error.public_message)
        return

    if proxy is not None:
        services.proxy_manager.report_success(proxy)
    connection = info.get("connection") or {}
    await update.effective_message.reply_text(
        "\n".join(
            [
                f"Mode: {'proxy' if proxy else 'direct'}",
                f"IP: {info.get('ip') or '-'}",
                f"Country: {info.get('country') or '-'}",
                f"ISP: {connection.get('isp') or '-'}",
            ]
        )
    )


@require_admin
async def cmd_claim(update, context: ContextTypes.DEFAULT_TYPE):
    """/claim email"""
    if not context.args:
        await update.message.reply_text("Format: /claim email@gmail.com")
        return
    email = canonical_account_key(context.args[0])
    services = get_services(context)
    store = services.repository
    acc = store.get(email)
    if not acc or not acc.get("password"):
        await update.message.reply_text("Akun tidak ada / tanpa password. /login dulu.")
        return
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    loop = asyncio.get_running_loop()

    def report(text):
        asyncio.run_coroutine_threadsafe(
            context.bot.send_message(chat_id, text),
            loop,
        )

    def worker(job_context):
        _run_managed_claim(
            job_context,
            services,
            chat_id=chat_id,
            user_id=user_id,
            email=email,
            account=acc,
            report=report,
        )

    try:
        record = services.job_manager.submit(
            kind="claim",
            chat_id=chat_id,
            user_id=user_id,
            account=email,
            worker=worker,
        )
    except AutomationError as error:
        await update.effective_message.reply_text(error.public_message)
        return
    await update.effective_message.reply_text(f"Job dibuat: {record.job_id}")


def _run_managed_claim(
    job_context,
    services,
    *,
    chat_id: int,
    user_id: int,
    email: str,
    account: dict,
    report,
):
    email = canonical_account_key(email)
    profile_dir = profile_path_for(email)
    lease = ProfileLease(profile_dir)
    registered = False
    acquired = False
    try:
        services.bridge_registry.register(
            job_context.job_id,
            chat_id,
            user_id,
            job_context=job_context,
        )
        registered = True
        bridge = CaptchaBridge(
            config.MANUAL_TIMEOUT_SECONDS,
            registry=services.bridge_registry,
            job_id=job_context.job_id,
            job_context=job_context,
        )
        lease.acquire()
        acquired = True
        _run_claim_flow(
            report,
            services.repository,
            services.proxy_manager,
            bridge,
            email,
            account,
            job_context=job_context,
            profile_dir=profile_dir,
        )
    finally:
        cleanup_failed = False
        active_error = sys.exc_info()[0] is not None
        if registered:
            try:
                services.bridge_registry.cleanup_job(job_context.job_id)
            except Exception:
                cleanup_failed = True
        if acquired:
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


def _run_claim_flow(
    report,
    store,
    mgr,
    bridge,
    email,
    acc,
    job_context=None,
    profile_dir=None,
):
    email = canonical_account_key(email)
    proxy = mgr.acquire(email)
    managed_resources = profile_dir is not None
    profile_dir = profile_dir or profile_path_for(email)
    driver = None
    proxy_runtime = None

    def check_cancelled() -> None:
        if job_context is None:
            return
        check = getattr(job_context, "raise_if_cancelled", None)
        if check is not None:
            check()
            return
        cancel_event = getattr(job_context, "cancel_event", None)
        if cancel_event is not None and cancel_event.is_set():
            raise AutomationError("JOB_CANCELLED", "Job cancelled.")

    def operation() -> str:
        nonlocal driver, proxy_runtime
        check_cancelled()
        try:
            if driver is not None:
                try:
                    driver.quit()
                finally:
                    unregister = getattr(job_context, "unregister_driver", None)
                    if unregister is not None:
                        unregister(driver)
                driver = None
            if proxy_runtime is not None:
                proxy_runtime.cleanup()
            if managed_resources:
                job_id = job_context.job_id if job_context is not None else email
                if proxy is not None:
                    probe_ip(proxy.url)
                    check_cancelled()
                proxy_runtime = prepare_proxy_runtime(
                    proxy,
                    config.DATA_DIR / "proxy_runtime",
                    job_id,
                )
                server_arg = proxy_runtime.server_arg
            else:
                server_arg = proxy.server_arg if proxy else None
            args_list = build_chrome_args(
                str(profile_dir),
                server_arg,
                headless=config.HEADLESS,
            )
            options = make_options(args_list)
            if proxy_runtime is not None:
                add_proxy_extension(options, proxy_runtime)
            driver = build_driver(options, create_device_profile())
            register = getattr(job_context, "register_driver", None)
            if register is not None:
                register(driver)
            check_cancelled()
            from services.google_login import login as glogin
            from services.offer_claim import claim_trial

            password = acc.get("password", "")
            glogin(
                driver,
                email,
                password,
                acc.get("totp_secret", ""),
                bridge,
                headless=config.HEADLESS,
            )
            check_cancelled()
            report("🔎 Mencari offer…")
            url = claim_trial(driver, bridge)
            check_cancelled()
        except AutomationError:
            raise
        except Exception:
            check_cancelled()
            raise AutomationError(
                "BROWSER_OPERATION_FAILED",
                "Operasi browser gagal. Coba lagi.",
                retryable=True,
                penalize_proxy=True,
            ) from None
        store.upsert(email, {"checkout_url": url})
        check_cancelled()
        report(f"🎉 URL checkout:\n{url}")
        return url

    def on_error(error: AutomationError, attempt: int) -> None:
        nonlocal proxy
        if error.code == "JOB_CANCELLED":
            return
        try:
            check_cancelled()
        except AutomationError as cancellation:
            if cancellation.code == "JOB_CANCELLED":
                return
            raise
        sanitized = _sanitize_claim_error(error.public_message, acc)
        correlation = job_context.job_id if job_context is not None else "unmanaged"
        log.warning(
            "claim attempt failed attempt=%d job_id=%s code=%s",
            attempt + 1,
            correlation,
            error.code,
        )
        store.upsert(
            email,
            {
                "last_error_code": error.code,
                "last_error_message": sanitized,
                "last_error_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        if driver is not None:
            job_id = job_context.job_id if job_context is not None else email
            dump_browser_debug(driver, job_id, error.code, config.LOGS_DIR)
        report(f"⚠️ Attempt {attempt + 1} gagal: {sanitized}")
        penalized_proxy = proxy is not None and error.penalize_proxy
        if penalized_proxy:
            mgr.report_failure(proxy)
        if should_retry(error, attempt, config.MAX_RETRIES):
            check_cancelled()
            new_proxy = mgr.acquire(email)
            if new_proxy is None and penalized_proxy:
                proxy = None
                report("🌐 Tidak ada proxy sehat; coba koneksi langsung…")
            elif new_proxy is not None and (
                proxy is None or new_proxy.server_arg != proxy.server_arg
            ):
                proxy = new_proxy
                report("🔄 Ganti proxy, coba lagi…")

    def sleep_between_attempts(delay: float) -> None:
        check_cancelled()
        time.sleep(delay)

    try:
        url = retry_claim(
            operation,
            max_attempts=config.MAX_RETRIES,
            on_error=on_error,
            sleep_fn=sleep_between_attempts,
            delay_fn=lambda: random.uniform(*config.RETRY_DELAY_RANGE),
        )
        check_cancelled()
        if proxy is not None:
            mgr.report_success(proxy)
        return url
    except AutomationError as error:
        if error.code != "JOB_CANCELLED":
            check_cancelled()
            report(f"❌ Claim gagal: {_sanitize_claim_error(error.public_message, acc)}")
        raise
    finally:
        cleanup_failed = False
        active_error = sys.exc_info()[0] is not None
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                cleanup_failed = True
            finally:
                unregister = getattr(job_context, "unregister_driver", None)
                if unregister is not None:
                    try:
                        unregister(driver)
                    except Exception:
                        cleanup_failed = True
        if proxy_runtime is not None:
            try:
                proxy_runtime.cleanup()
            except Exception:
                cleanup_failed = True
        if cleanup_failed and not active_error:
            raise AutomationError(
                "RESOURCE_CLEANUP_FAILED",
                "Job resources could not be fully released.",
            )


def _sanitize_claim_error(message: str, account: dict) -> str:
    cleaned = " ".join(str(message).split())
    secrets = {
        str(account.get(field, ""))
        for field in ("password", "totp_secret")
        if account.get(field)
    }
    for secret in sorted(secrets, key=len, reverse=True):
        cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = _SECRET_ASSIGNMENT_RE.sub(r"\1\2[REDACTED]", cleaned)
    return cleaned[:500] or "Claim failed."


@require_admin
async def cmd_links(update, context: ContextTypes.DEFAULT_TYPE):
    store = get_services(context).repository
    rows = []
    for e in store.list_emails():
        url = (store.get(e) or {}).get("checkout_url")
        if url:
            rows.append(f"{e}:\n{url}")
    await update.message.reply_text("\n\n".join(rows) if rows else "(belum ada URL)")


@require_admin
async def cmd_status(update, context: ContextTypes.DEFAULT_TYPE):
    mgr: ProxyManager = get_services(context).proxy_manager
    await update.message.reply_text(f"📡 {mgr.stats}")


@require_admin
async def on_text(update, context: ContextTypes.DEFAULT_TYPE):
    """Jawaban user untuk challenge aktif (nomor/OTP/kode captcha)."""
    registry = get_services(context).bridge_registry
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    pending = registry.pending_for_owner(chat_id, user_id)
    if pending is None:
        return
    answer = (update.effective_message.text or "").strip()
    try:
        ok = registry.resolve(pending.job_id, chat_id, user_id, answer)
    except AutomationError as error:
        await update.effective_message.reply_text(error.public_message)
        return
    await update.effective_message.reply_text(
        "✅ Diterima." if ok else "Tidak ada challenge aktif."
    )


@require_admin
async def on_cancel(update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    services = get_services(context)
    job_id = query.data.partition(":")[2]
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    accepted = services.job_manager.request_cancel(
        job_id,
        chat_id=chat_id,
        user_id=user_id,
    )
    if accepted:
        services.bridge_registry.cancel(job_id, chat_id, user_id)
    await query.edit_message_text(
        text=(
            "❌ Dibatalkan."
            if accepted
            else "Job tidak ditemukan / bukan milik Anda."
        )
    )

"""/claim, /links, /status + handler jawaban challenge & tombol batal."""
import logging
import random
import re
import time
from datetime import datetime, timezone

from telegram.ext import ContextTypes

import config
from core.errors import AutomationError
from core.proxy_manager import ProxyManager
from handlers.auth_handlers import make_store
from handlers.common import require_admin, run_selenium_task
from services.browser_factory import build_chrome_args, build_driver, make_options
from services.captcha_bridge import CaptchaBridge
from services.device_simulator import create_device_profile
from services.diagnostics import dump_browser_debug
from services.offer_claim import retry_claim, should_retry

log = logging.getLogger(__name__)

_SECRET_ASSIGNMENT_RE = re.compile(
    r"\b(password|passwd|token|secret|api[_-]?key)\s*([=:]\s*)"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
    re.IGNORECASE,
)


@require_admin
async def cmd_claim(update, context: ContextTypes.DEFAULT_TYPE):
    """/claim email"""
    if not context.args:
        await update.message.reply_text("Format: /claim email@gmail.com")
        return
    email = context.args[0].strip()
    store = make_store()
    acc = store.get(email)
    if not acc or not acc.get("password"):
        await update.message.reply_text("Akun tidak ada / tanpa password. /login dulu.")
        return
    chat_id = update.effective_chat.id
    mgr: ProxyManager = context.bot_data["proxy_mgr"]
    bridge = CaptchaBridge(config.MANUAL_TIMEOUT_SECONDS)
    context.bot_data["bridge"] = bridge

    async def send(text):
        # plain text: URL checkout mengandung '_' yang merusak parser Markdown
        await context.bot.send_message(chat_id, text)

    def worker(report):
        bridge._notify = lambda prompt, kind: report(
            f"🔔 *Challenge* ({kind}):\n{prompt}\n\nBalas dengan mengetik jawabannya "
            "di chat ini.")
        _run_claim_flow(report, store, mgr, bridge, email, acc)

    run_selenium_task(send, worker)
    await update.message.reply_text(f"⏳ Claim {email} dimulai.")


def _run_claim_flow(
    report,
    store,
    mgr,
    bridge,
    email,
    acc,
    job_context=None,
):
    proxy = mgr.acquire(email)
    profile_dir = config.PROFILES_DIR / f"profile_{email.replace('@', '_')}"
    driver = None

    def check_cancelled() -> None:
        if job_context is not None and job_context.cancel_event.is_set():
            raise AutomationError("JOB_CANCELLED", "Job cancelled.")

    def operation() -> str:
        nonlocal driver
        check_cancelled()
        try:
            args_list = build_chrome_args(
                str(profile_dir),
                proxy.server_arg if proxy else None,
                headless=config.HEADLESS,
            )
            if driver is not None:
                try:
                    driver.quit()
                except Exception:
                    pass
            driver = build_driver(make_options(args_list), create_device_profile())
            from services.google_login import login as glogin
            from services.offer_claim import claim_trial

            password = acc.get("password", "")
            glogin(driver, email, password, acc.get("totp_secret", ""), bridge)
            report("🔎 Mencari offer…")
            url = claim_trial(driver, bridge)
        except AutomationError:
            raise
        except Exception:
            raise AutomationError(
                "BROWSER_OPERATION_FAILED",
                "Operasi browser gagal. Coba lagi.",
                retryable=True,
                penalize_proxy=True,
            ) from None
        store.upsert(email, {"checkout_url": url})
        report(f"🎉 URL checkout:\n{url}")
        return url

    def on_error(error: AutomationError, attempt: int) -> None:
        nonlocal proxy
        sanitized = _sanitize_claim_error(error.public_message, acc)
        log.warning("attempt %d gagal utk %s: %s", attempt + 1, email, error.code)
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
        if proxy is not None:
            mgr.report_success(proxy)
        return url
    except AutomationError as error:
        report(f"❌ Claim gagal: {_sanitize_claim_error(error.public_message, acc)}")
        raise
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass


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
    store = make_store()
    rows = []
    for e in store.list_emails():
        url = (store.get(e) or {}).get("checkout_url")
        if url:
            rows.append(f"{e}:\n{url}")
    await update.message.reply_text("\n\n".join(rows) if rows else "(belum ada URL)")


@require_admin
async def cmd_status(update, context: ContextTypes.DEFAULT_TYPE):
    mgr: ProxyManager = context.bot_data["proxy_mgr"]
    await update.message.reply_text(f"📡 {mgr.stats}")


@require_admin
async def on_text(update, context: ContextTypes.DEFAULT_TYPE):
    """Jawaban user untuk challenge aktif (nomor/OTP/kode captcha)."""
    registry = context.bot_data.get("bridge_registry")
    if registry is not None:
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
        return

    # Temporary fallback until Task 10 migrates all job creation to the registry.
    bridge: CaptchaBridge | None = context.bot_data.get("bridge")
    if bridge and bridge.pending_kind:
        try:
            ok = bridge.resolve((update.effective_message.text or "").strip())
        except AutomationError as error:
            await update.effective_message.reply_text(error.public_message)
            return
        await update.effective_message.reply_text(
            "✅ Diterima." if ok else "Tidak ada challenge aktif.")


@require_admin
async def on_cancel(update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    registry = context.bot_data.get("bridge_registry")
    if registry is not None and query.data.startswith("bridge_cancel:"):
        job_id = query.data.partition(":")[2]
        ok = registry.cancel(
            job_id,
            update.effective_chat.id,
            update.effective_user.id,
        )
        await query.edit_message_text(
            text=(
                "❌ Dibatalkan."
                if ok
                else "Tidak ada challenge aktif untuk job ini."
            )
        )
        return

    # Temporary fallback until Task 10 removes context.bot_data["bridge"].
    bridge = context.bot_data.get("bridge")
    if bridge:
        bridge.cancel()
    await query.edit_message_text(text="❌ Dibatalkan.")

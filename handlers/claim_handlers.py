"""/claim, /links, /status + handler jawaban challenge & tombol batal."""
import logging
import random
import time

from telegram.ext import ContextTypes

import config
from core.errors import AutomationError
from core.proxy_manager import ProxyManager
from handlers.auth_handlers import make_store
from handlers.common import require_admin, run_selenium_task
from services.browser_factory import build_chrome_args, build_driver, make_options
from services.captcha_bridge import CaptchaBridge
from services.device_simulator import create_device_profile

log = logging.getLogger(__name__)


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


def _run_claim_flow(report, store, mgr, bridge, email, acc):
    proxy = mgr.acquire(email)
    profile_dir = config.PROFILES_DIR / f"profile_{email.replace('@', '_')}"
    driver = None
    try:
        for attempt in range(config.MAX_RETRIES):
            args_list = build_chrome_args(
                str(profile_dir),
                proxy.server_arg if proxy else None,
                headless=config.HEADLESS)
            if driver is not None:
                try:
                    driver.quit()
                except Exception:
                    pass
            driver = build_driver(make_options(args_list), create_device_profile())
            try:
                from services.google_login import login as glogin
                from services.offer_claim import claim_trial
                password = acc.get("password", "")
                glogin(driver, email, password, acc.get("totp_secret", ""), bridge)
                report(f"🔎 Attempt {attempt + 1}/{config.MAX_RETRIES}: mencari offer…")
                url = claim_trial(driver, bridge)
                store.upsert(email, {"checkout_url": url})
                if proxy:
                    mgr.report_success(proxy)
                report(f"🎉 URL checkout:\n{url}")
                return
            except Exception as e:
                log.warning("attempt %d gagal utk %s: %s", attempt + 1, email, e)
                report(f"⚠️ Attempt {attempt + 1} gagal: {e}")
                if proxy:
                    mgr.report_failure(proxy)
                new_proxy = mgr.acquire(email)
                if new_proxy is not None and (proxy is None or
                                              new_proxy.server_arg != proxy.server_arg):
                    proxy = new_proxy
                    report("🔄 Ganti proxy, coba lagi…")
                time.sleep(random.uniform(*config.RETRY_DELAY_RANGE))
        report("❌ Semua attempt gagal. Cek folder logs/.")
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass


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

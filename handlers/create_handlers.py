"""/create dan /resume — buat akun baru + langsung claim, Selenium di background thread."""
import logging
import random

from telegram.ext import ContextTypes

import config
from core.proxy_manager import ProxyManager
from handlers.auth_handlers import make_store
from handlers.common import require_admin, run_selenium_task
from services.account_creator import AccountCreator, generate_username
from services.browser_factory import build_chrome_args, build_driver, make_options
from services.captcha_bridge import CaptchaBridge
from services.device_simulator import create_device_profile

log = logging.getLogger(__name__)


@require_admin
async def cmd_create(update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    store = make_store()
    mgr: ProxyManager = context.bot_data["proxy_mgr"]
    bridge = CaptchaBridge(config.MANUAL_TIMEOUT_SECONDS)
    context.bot_data["bridge"] = bridge
    hint = generate_username("user", random.choice(["lyvn", "pixel", "auto"]))
    sticky_key = f"{hint}@gmail.com"   # sama dengan key /claim agar IP konsisten

    async def send(text):
        # plain text: email/URL bisa mengandung karakter Markdown
        await context.bot.send_message(chat_id, text)

    def worker(report, bridge_ref=bridge, hint_ref=sticky_key):
        # notify: kirim prompt challenge ke Telegram sebelum thread memblokir
        bridge_ref._notify = lambda prompt, kind: report(
            f"🔔 *Challenge* ({kind}):\n{prompt}\n\nBalas dengan mengetik jawabannya "
            "di chat ini.")
        _run_create_flow(report, store, mgr, bridge_ref, hint_ref)

    run_selenium_task(send, worker)
    await update.message.reply_text("⏳ Job /create dimulai di background.")


@require_admin
async def cmd_resume(update, context: ContextTypes.DEFAULT_TYPE):
    """/resume — lanjutkan pendaftaran akun incomplete dari state terakhir."""
    store = make_store()
    mgr: ProxyManager = context.bot_data["proxy_mgr"]
    incomplete = [e for e in store.list_emails()
                  if (store.get(e) or {}).get("status") == "incomplete"]
    if not incomplete:
        await update.message.reply_text("Tidak ada akun incomplete.")
        return
    email_hint = incomplete[0].split("@")[0]
    chat_id = update.effective_chat.id
    bridge = CaptchaBridge(config.MANUAL_TIMEOUT_SECONDS)
    context.bot_data["bridge"] = bridge

    async def send(text):
        # plain text: email/URL bisa mengandung karakter Markdown
        await context.bot.send_message(chat_id, text)

    def worker(report, bridge_ref=bridge, hint_ref=incomplete[0]):
        bridge_ref._notify = lambda prompt, kind: report(
            f"🔔 *Challenge* ({kind}):\n{prompt}\n\nBalas dengan mengetik jawabannya "
            "di chat ini.")
        _run_create_flow(report, store, mgr, bridge_ref, hint_ref)

    run_selenium_task(send, worker)
    await update.message.reply_text(f"⏳ Resume {incomplete[0]} dimulai.")


def _run_create_flow(report, store, mgr, bridge, username_hint):
    """Flow bersama untuk /create dan /resume (dipanggil dari thread Selenium)."""
    proxy = mgr.acquire(username_hint)
    profile_dir = config.PROFILES_DIR / f"profile_{username_hint}"
    args_list = build_chrome_args(str(profile_dir),
                                  proxy.server_arg if proxy else None,
                                  headless=config.HEADLESS)
    driver = build_driver(make_options(args_list), create_device_profile())
    try:
        report("🆕 Memulai pendaftaran akun…")
        creator = AccountCreator(driver, store, bridge)
        result = creator.run(email_hint=username_hint)
        if result["status"] != "created":
            report(f"⚠️ Terhenti di state `{result['state']}`. /resume untuk lanjut.")
            return
        email = result["email"]
        report(f"✅ Akun dibuat: {email}")
        _claim_for_account(report, driver, store, mgr, bridge, email, proxy)
    finally:
        try:
            driver.quit()
        except Exception:
            pass


def _claim_for_account(report, driver, store, mgr, bridge, email, proxy):
    """Setelah akun jadi: login (sesi sudah ada) lalu claim offer."""
    from services.google_login import login as glogin
    from services.offer_claim import claim_trial

    acc = store.get(email) or {}
    pw = bytearray(acc.get("password", "").encode())
    try:
        glogin(driver, email, pw.decode(), acc.get("totp_secret", ""), bridge)
        report("🔎 Mencari offer Gemini Pro…")
        url = claim_trial(driver, bridge)
        store.upsert(email, {"checkout_url": url})
        report(f"🎉 URL checkout:\n{url}")
    except Exception as e:
        log.warning("claim gagal utk %s: %s", email, e)
        report(f"❌ Claim gagal: {e}")
        if proxy:
            mgr.report_failure(proxy)
    finally:
        for i in range(len(pw)):
            pw[i] = 0

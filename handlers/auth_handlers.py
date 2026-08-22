"""Perintah /login, /accounts."""
from telegram.ext import ContextTypes

from cryptography.fernet import Fernet

import config
from core.store import AccountStore
from handlers.common import require_admin
import handlers.ui as ui

_STORE_KEY_CACHE: str | None = None


def _resolve_key() -> str:
    """Key Fernet stabil untuk sesi ini: dari .env, atau generate sekali lalu
    disimpan (key baru per-panggilan bikin data tak terbaca antar perintah)."""
    global _STORE_KEY_CACHE
    if config.ENCRYPTION_KEY:
        return config.ENCRYPTION_KEY
    if _STORE_KEY_CACHE is None:
        _STORE_KEY_CACHE = Fernet.generate_key().decode()
        print("⚠️ ENCRYPTION_KEY kosong di .env — memakai key sementara sesi ini. "
              "Data akun TIDAK akan terbaca setelah bot direstart!")
    return _STORE_KEY_CACHE


def make_store() -> AccountStore:
    return AccountStore(config.DATA_DIR / "accounts.json", _resolve_key())


@require_admin
async def cmd_accounts(update, context: ContextTypes.DEFAULT_TYPE):
    store = make_store()
    emails = store.list_emails()
    lines = [ui.fmt_account(e, store.get(e)) for e in emails] or ["(kosong)"]
    await update.message.reply_text("\n".join(lines))


@require_admin
async def cmd_login(update, context: ContextTypes.DEFAULT_TYPE):
    """/login email|password|totp_secret  (totp opsional)"""
    raw = context.args[0] if context.args else ""
    parts = raw.split("|")
    if len(parts) < 2 or not parts[0] or not parts[1]:
        await update.message.reply_text("Format: /login email|password|totp_secret")
        return
    email, password = parts[0].strip(), parts[1]
    totp = parts[2].strip() if len(parts) > 2 else ""
    make_store().upsert(email, {"password": password, "totp_secret": totp,
                                "status": "existing"})
    await update.message.reply_text(f"✅ {email} tersimpan.")

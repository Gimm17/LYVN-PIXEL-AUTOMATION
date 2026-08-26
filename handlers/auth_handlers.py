"""Secure account-management Telegram commands."""
from telegram.ext import ContextTypes

from handlers.common import get_services, require_admin
import handlers.ui as ui


@require_admin
async def cmd_accounts(update, context: ContextTypes.DEFAULT_TYPE):
    repository = get_services(context).repository
    emails = repository.list_emails()
    lines = [ui.fmt_account(email, repository.get(email)) for email in emails]
    await update.effective_message.reply_text("\n".join(lines) if lines else "(kosong)")


@require_admin
async def cmd_login(update, context: ContextTypes.DEFAULT_TYPE):
    """Store ``/login email|password|totp_secret`` without echoing secrets."""
    message = update.effective_message
    try:
        await message.delete()
    except Exception:
        pass

    raw = context.args[0] if context.args else ""
    parts = raw.split("|")
    if len(parts) < 2 or not parts[0].strip() or not parts[1]:
        await message.reply_text("Format: /login email|password|totp_secret")
        return
    email, password = parts[0].strip().lower(), parts[1]
    totp = parts[2].strip() if len(parts) > 2 else ""
    get_services(context).repository.upsert(
        email,
        {"password": password, "totp_secret": totp, "status": "existing"},
    )
    await message.reply_text(f"✅ {email} tersimpan.")


@require_admin
async def cmd_account(update, context: ContextTypes.DEFAULT_TYPE):
    """Show only non-sensitive persisted state for one account."""
    if not context.args:
        await update.effective_message.reply_text("Format: /account email@gmail.com")
        return

    email = context.args[0].strip().lower()
    account = get_services(context).repository.get(email)
    if account is None:
        await update.effective_message.reply_text("Akun tidak ditemukan.")
        return

    signup_context = account.get("signup_context") or {}
    signup_state = (
        account.get("signup_state")
        or signup_context.get("expected_state")
        or "-"
    )
    await update.effective_message.reply_text(
        "\n".join(
            [
                f"Akun: {email}",
                f"Status: {account.get('status', '-')}",
                f"Signup state: {signup_state}",
                f"Last error: {account.get('last_error_code') or '-'}",
                f"Checkout: {'ya' if account.get('checkout_url') else 'tidak'}",
            ]
        )
    )

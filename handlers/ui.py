"""Keyboard builder + teks UI (ID)."""
from telegram import InlineKeyboardButton, InlineKeyboardMarkup


def challenge_keyboard(job_id: str):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("Batalkan", callback_data=f"bridge_cancel:{job_id}"),
    ]])


WELCOME = (
    "🤖 *LYVN Pixel Automation*\n\n"
    "/create — daftar akun Google baru + langsung claim\n"
    "/resume — lanjutkan pendaftaran yang incomplete\n"
    "/login email\\|password\\|totp\\_secret — tambah akun existing\n"
    "/accounts — lihat akun tersimpan\n"
    "/claim email — claim trial untuk akun\n"
    "/links — semua URL checkout tersimpan\n"
    "/status — status proxy & job"
)


def fmt_account(email: str, acc: dict | None) -> str:
    acc = acc or {}
    return f"`{email}` — {acc.get('status', '?')} ({acc.get('signup_state', '-')})"

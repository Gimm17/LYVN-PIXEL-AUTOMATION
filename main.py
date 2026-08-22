"""Entry point bot Telegram."""
import logging

from telegram import Update
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          MessageHandler, filters)

import config
import handlers.auth_handlers as auth
import handlers.claim_handlers as claim
import handlers.create_handlers as create
import handlers.ui as ui
from core.proxy_manager import ProxyManager

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("selenium").setLevel(logging.WARNING)


async def cmd_start(update, context):
    await update.message.reply_text(ui.WELCOME, parse_mode="Markdown")


def main():
    if not config.TELEGRAM_BOT_TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN kosong — isi .env dulu.")
    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).build()
    app.bot_data["proxy_mgr"] = ProxyManager(config.PROXIES_FILE)
    n = app.bot_data["proxy_mgr"].reload()
    logging.info("Proxy pool: %d entri", n)

    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler("login", auth.cmd_login))
    app.add_handler(CommandHandler("accounts", auth.cmd_accounts))
    app.add_handler(CommandHandler("create", create.cmd_create))
    app.add_handler(CommandHandler("resume", create.cmd_resume))
    app.add_handler(CommandHandler("claim", claim.cmd_claim))
    app.add_handler(CommandHandler("links", claim.cmd_links))
    app.add_handler(CommandHandler("status", claim.cmd_status))
    app.add_handler(CallbackQueryHandler(claim.on_cancel, pattern="^bridge_cancel$"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, claim.on_text))

    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()

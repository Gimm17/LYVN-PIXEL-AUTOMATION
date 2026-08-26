"""Entry point bot Telegram."""
import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

from telegram import Update
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          MessageHandler, filters)

import config
import handlers.auth_handlers as auth
import handlers.claim_handlers as claim
import handlers.create_handlers as create
import handlers.ui as ui
from core.account_repository import AccountRepository
from core.job_manager import JobManager
from core.proxy_manager import ProxyManager
from handlers.common import require_admin
from services.bridge_registry import BridgeRegistry, ChallengeNotice
from services.diagnostics import cleanup_debug_artifacts


@dataclass(frozen=True)
class AppServices:
    repository: AccountRepository
    proxy_manager: ProxyManager
    job_manager: JobManager
    bridge_registry: BridgeRegistry


def build_services(
    data_dir: Path,
    encryption_key: str,
    max_workers: int,
) -> AppServices:
    """Build the shared application services and migrate legacy storage."""
    data_dir = Path(data_dir)
    repository = AccountRepository(data_dir / "accounts.db", encryption_key)
    repository.migrate_legacy_json(data_dir / "accounts.json")
    proxy_manager = ProxyManager(config.PROXIES_FILE)
    proxy_manager.reload()
    job_manager = JobManager(max_workers=max_workers)
    job_manager.max_workers = max_workers
    bridge_registry = BridgeRegistry(
        timeout_seconds=config.MANUAL_TIMEOUT_SECONDS,
        job_manager=job_manager,
    )
    return AppServices(
        repository=repository,
        proxy_manager=proxy_manager,
        job_manager=job_manager,
        bridge_registry=bridge_registry,
    )

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("selenium").setLevel(logging.WARNING)


@require_admin
async def cmd_start(update, context):
    await update.effective_message.reply_text(ui.WELCOME, parse_mode="Markdown")


async def post_init(application):
    """Attach loop-aware challenge delivery and prune expired diagnostics."""
    services = application.bot_data["services"]
    loop = asyncio.get_running_loop()

    async def deliver(notice: ChallengeNotice) -> None:
        text = (
            f"Challenge untuk job {notice.job_id} ({notice.kind}):\n"
            f"{notice.prompt}\n\n"
            f"Gunakan /answer {notice.job_id} value atau tombol batal."
        )
        if notice.screenshot_path is not None:
            try:
                with notice.screenshot_path.open("rb") as screenshot:
                    await application.bot.send_photo(
                        notice.chat_id,
                        photo=screenshot,
                        caption=text,
                        reply_markup=ui.challenge_keyboard(notice.job_id),
                    )
                return
            except Exception:
                pass
        await application.bot.send_message(
            notice.chat_id,
            text,
            reply_markup=ui.challenge_keyboard(notice.job_id),
        )

    def cancel_failed_notice(notice: ChallengeNotice) -> None:
        logging.getLogger(__name__).warning(
            "challenge notification failed job_id=%s",
            notice.job_id,
        )
        try:
            services.bridge_registry.cancel(
                notice.job_id,
                notice.chat_id,
                notice.user_id,
            )
        except Exception:
            logging.getLogger(__name__).warning(
                "challenge cleanup failed job_id=%s",
                notice.job_id,
            )

    def notify(notice: ChallengeNotice) -> None:
        delivery = deliver(notice)
        try:
            future = asyncio.run_coroutine_threadsafe(delivery, loop)
        except Exception:
            delivery.close()
            cancel_failed_notice(notice)
            return

        def delivery_finished(completed) -> None:
            try:
                completed.result()
            except Exception:
                cancel_failed_notice(notice)

        future.add_done_callback(delivery_finished)

    services.bridge_registry.notifier = notify
    cleanup_debug_artifacts(
        config.LOGS_DIR,
        config.DEBUG_ARTIFACT_RETENTION_DAYS,
    )


async def post_shutdown(application):
    """Cancel pending input, stop workers, and prune expired diagnostics."""
    services = application.bot_data.get("services")
    if services is None:
        return

    registry = services.bridge_registry
    with registry._lock:
        pending = [
            (request.job_id, request.chat_id, request.user_id)
            for request in registry._pending.values()
        ]
    for job_id, chat_id, user_id in pending:
        try:
            registry.cancel(job_id, chat_id, user_id)
        except Exception:
            logging.getLogger(__name__).warning(
                "bridge cancellation failed during shutdown job_id=%s",
                job_id,
            )

    try:
        await asyncio.to_thread(services.job_manager.shutdown)
    finally:
        cleanup_debug_artifacts(
            config.LOGS_DIR,
            config.DEBUG_ARTIFACT_RETENTION_DAYS,
        )


async def error_handler(update, context):
    """Log internal detail with correlation fields and return a generic reply."""
    user = getattr(update, "effective_user", None)
    chat = getattr(update, "effective_chat", None)
    message = getattr(update, "effective_message", None)
    text = getattr(message, "text", "") or ""
    command = text.split(maxsplit=1)[0] if text.startswith("/") else "update"
    error = getattr(context, "error", None)
    logging.getLogger(__name__).error(
        "unexpected update error command=%s chat_id=%s user_id=%s "
        "error_type=%s",
        command,
        getattr(chat, "id", None),
        getattr(user, "id", None),
        type(error).__name__ if error is not None else "Unknown",
    )
    bot = getattr(context, "bot", None)
    chat_id = getattr(chat, "id", None)
    if bot is not None and chat_id is not None:
        try:
            await bot.send_message(
                chat_id,
                "Terjadi kesalahan internal. Silakan coba lagi.",
            )
        except Exception:
            pass
    elif message is not None:
        try:
            await message.reply_text(
                "Terjadi kesalahan internal. Silakan coba lagi.",
                do_quote=False,
            )
        except Exception:
            pass


def main():
    errors = config.validate_runtime_config()
    if errors:
        raise SystemExit("Konfigurasi runtime tidak valid: " + "; ".join(errors))

    services = build_services(
        config.DATA_DIR,
        config.ENCRYPTION_KEY,
        config.MAX_BROWSER_WORKERS,
    )
    app = (
        Application.builder()
        .token(config.TELEGRAM_BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.bot_data["services"] = services

    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler("login", auth.cmd_login))
    app.add_handler(CommandHandler("accounts", auth.cmd_accounts))
    app.add_handler(CommandHandler("account", auth.cmd_account))
    app.add_handler(CommandHandler("create", create.cmd_create))
    app.add_handler(CommandHandler("resume", create.cmd_resume))
    app.add_handler(CommandHandler("claim", claim.cmd_claim))
    app.add_handler(CommandHandler("links", claim.cmd_links))
    app.add_handler(CommandHandler("status", claim.cmd_status))
    app.add_handler(CommandHandler("jobs", claim.cmd_jobs))
    app.add_handler(CommandHandler("cancel", claim.cmd_cancel))
    app.add_handler(CommandHandler("answer", claim.cmd_answer))
    app.add_handler(CommandHandler("netcheck", claim.cmd_netcheck))
    app.add_handler(CallbackQueryHandler(
        claim.on_cancel,
        pattern=r"^bridge_cancel:[0-9a-f-]+$",
    ))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, claim.on_text))
    app.add_error_handler(error_handler)

    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()

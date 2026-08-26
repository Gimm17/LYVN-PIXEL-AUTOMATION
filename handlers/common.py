"""Util bersama: auth admin, thread runner Selenium."""
import asyncio
import functools
import threading

import config


def is_authorized(update) -> bool:
    """Return whether the update belongs to a configured admin user."""
    user = getattr(update, "effective_user", None)
    user_id = getattr(user, "id", None)
    if user_id is None:
        return False
    return bool(config.ADMIN_USER_IDS and user_id in config.ADMIN_USER_IDS)


def require_admin(fn):
    @functools.wraps(fn)
    async def wrapper(update, context, *args, **kwargs):
        if not is_authorized(update):
            message = getattr(update, "effective_message", None)
            if message is not None and hasattr(message, "reply_text"):
                await message.reply_text("⛔ Bukan admin.")
            else:
                query = getattr(update, "callback_query", None)
                if query is not None and hasattr(query, "answer"):
                    await query.answer(text="⛔ Bukan admin.", show_alert=True)
            return
        return await fn(update, context, *args, **kwargs)
    return wrapper


def run_selenium_task(coro_send, fn, *args):
    """Jalankan fungsi blocking Selenium di thread daemon.
    fn(report, *args): report(text) thread-safe → mengirim coro_send(text) ke loop utama."""
    loop = asyncio.get_event_loop()

    def report(text):
        asyncio.run_coroutine_threadsafe(coro_send(text), loop)

    t = threading.Thread(target=fn, args=(report, *args), daemon=True)
    t.start()
    return t

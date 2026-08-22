"""Util bersama: auth admin, thread runner Selenium."""
import asyncio
import functools
import threading

import config


def require_admin(fn):
    @functools.wraps(fn)
    async def wrapper(update, context, *args, **kwargs):
        uid = update.effective_user.id if update.effective_user else 0
        if config.ADMIN_USER_IDS and uid not in config.ADMIN_USER_IDS:
            if update.message:
                await update.message.reply_text("⛔ Bukan admin.")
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

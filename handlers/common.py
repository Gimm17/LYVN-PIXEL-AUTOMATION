"""Shared application services and Telegram authorization helpers."""
import functools

import config


def get_services(context):
    """Return the application-scoped service container."""
    services = context.bot_data.get("services")
    if services is None:
        raise RuntimeError("Application services are not initialized")
    return services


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
                await message.reply_text("⛔ Bukan admin.", do_quote=False)
            else:
                query = getattr(update, "callback_query", None)
                if query is not None and hasattr(query, "answer"):
                    await query.answer(text="⛔ Bukan admin.", show_alert=True)
            return
        return await fn(update, context, *args, **kwargs)
    return wrapper

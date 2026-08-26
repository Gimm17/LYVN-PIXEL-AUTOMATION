from types import SimpleNamespace
from unittest.mock import AsyncMock


class FakeDriver:
    def __init__(self, elements=None, url="about:blank", body=""):
        self.elements = elements or {}
        self.current_url = url
        self.body = body
        self.page_source = ""

    def find_elements(self, by, selector):
        return self.elements.get(selector, [])

    def find_element(self, by, selector):
        if selector == "body":
            return SimpleNamespace(text=self.body)
        return self.find_elements(by, selector)[0]


def fake_text_update(user_id, chat_id, text):
    message = AsyncMock(text=text, reply_text=AsyncMock(), delete=AsyncMock())
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id),
        effective_message=message,
        message=message,
        callback_query=None,
    )


def fake_callback_update(user_id, chat_id, data):
    query = AsyncMock(data=data, answer=AsyncMock(), edit_message_text=AsyncMock())
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id),
        effective_message=None,
        message=None,
        callback_query=query,
    )


def fake_context(**bot_data):
    context = SimpleNamespace(
        bot_data=bot_data,
        args=[],
        bot=AsyncMock(),
    )
    context.services = bot_data.get("services")
    return context

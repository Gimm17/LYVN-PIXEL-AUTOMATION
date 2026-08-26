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


class RecordingElement:
    def __init__(self, driver, logical_name):
        self.driver = driver
        self.logical_name = logical_name

    def clear(self):
        self.driver.typed[self.logical_name] = ""

    def send_keys(self, value):
        self.driver.typed[self.logical_name] = str(value)

    def click(self):
        self.driver.advance()


class ScriptedSignupDriver(FakeDriver):
    def __init__(self, pages):
        self.pages = pages
        self.index = 0
        self.typed = {}
        self.transition_timeout = 0
        super().__init__(url=pages[0][0])

    @property
    def marker(self):
        return self.pages[self.index][1]

    def find_elements(self, by, selector):
        companion_fields = {
            "input[name=firstName]": {
                "input[name=firstName]": "first_name",
                "input[name=lastName]": "last_name",
            },
            "input[name=day]": {
                "input[name=day]": "birth_day",
                "select[name=month]": "birth_month",
                "input[name=year]": "birth_year",
                "select[name=gender]": "gender",
            },
        }
        logical_name = companion_fields.get(self.marker, {}).get(selector)
        if logical_name is not None:
            return [RecordingElement(self, logical_name)]
        if selector == self.marker:
            logical = {
                "input[name=Username]": "username",
                "input[name=Passwd]": "password",
                "input[name=code]": "otp",
                "input[type=tel]": "phone",
            }.get(selector, selector)
            return [RecordingElement(self, logical)]
        if selector == "account-marker" and self.marker == "account-marker":
            return [RecordingElement(self, "account-marker")]
        return []

    def advance(self):
        if self.index < len(self.pages) - 1:
            self.index += 1
            self.current_url = self.pages[self.index][0]

    def typed_into(self, logical_name):
        return self.typed.get(logical_name)

    def get(self, url):
        self.current_url = url


class FakeBridge:
    def __init__(self, answer="123456"):
        self.answer = answer
        self.requests = []

    def request(self, prompt, kind="captcha", screenshot_path=None):
        self.requests.append((prompt, kind, screenshot_path))
        return SimpleNamespace(
            answer=self.answer, cancelled=False, timed_out=False
        )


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

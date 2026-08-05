"""اختبار مسار /link_calendar بدون توكن بنفس الرسالة (bot/handlers.py).

العطل الحقيقي: المستخدم أرسل /link_calendar لوحدها، ثم التوكن كرسالة منفصلة —
والتوكن مرّ على معالج الكلام الحر (core/agent.py) وردّ "لم أفهم طلبك" بدل ما
يُستخدم لربط التقويم فعلياً.
"""

import pytest
from aiogram.filters import CommandObject

from bot import handlers, texts
from core import calendar as gcal


class FakeMessage:
    def __init__(self, chat_id: int, text: str | None):
        self.chat = type("Chat", (), {"id": chat_id})()
        self.text = text
        self.bot = None
        self.answered: list[str] = []

    async def answer(self, text, reply_markup=None):
        self.answered.append(text)


@pytest.fixture(autouse=True)
def _clear_state():
    handlers._awaiting_calendar_token.clear()
    yield
    handlers._awaiting_calendar_token.clear()


async def test_command_without_token_marks_chat_as_awaiting():
    message = FakeMessage(chat_id=1, text="/link_calendar")
    command = CommandObject(prefix="/", command="link_calendar", args=None)

    await handlers.cmd_link_calendar(message, command)

    assert 1 in handlers._awaiting_calendar_token
    assert message.answered == [texts.LINK_CALENDAR_USAGE]


async def test_token_sent_as_next_free_text_is_consumed(monkeypatch):
    handlers._awaiting_calendar_token.add(1)
    linked: list[str] = []

    async def fake_link_account(token):
        linked.append(token)

    monkeypatch.setattr(gcal, "link_account", fake_link_account)

    message = FakeMessage(chat_id=1, text="1//03dOWFIxmGkCbCgYIARAAGAM...")
    await handlers.on_free_text(message)

    assert linked == ["1//03dOWFIxmGkCbCgYIARAAGAM..."]
    assert message.answered == [texts.LINK_CALENDAR_OK]
    assert 1 not in handlers._awaiting_calendar_token


async def test_token_flag_is_consumed_even_on_failure(monkeypatch):
    """فشل ربط التوكن (توكن غير صالح) ما يخلّي الحالة عالقة لرسائل لاحقة."""
    handlers._awaiting_calendar_token.add(1)

    async def failing_link(token):
        raise gcal.CalendarAuthError("invalid")

    monkeypatch.setattr(gcal, "link_account", failing_link)

    message = FakeMessage(chat_id=1, text="bad-token")
    await handlers.on_free_text(message)

    assert message.answered == [texts.LINK_CALENDAR_ERROR]
    assert 1 not in handlers._awaiting_calendar_token


async def test_command_with_token_in_same_message_still_works(monkeypatch):
    """المسار الأصلي (/link_calendar <توكن> برسالة وحدة) يبقى يشتغل عادي."""
    linked: list[str] = []

    async def fake_link_account(token):
        linked.append(token)

    monkeypatch.setattr(gcal, "link_account", fake_link_account)

    message = FakeMessage(chat_id=2, text="/link_calendar abc123")
    command = CommandObject(prefix="/", command="link_calendar", args="abc123")

    await handlers.cmd_link_calendar(message, command)

    assert linked == ["abc123"]
    assert message.answered == [texts.LINK_CALENDAR_OK]
    assert 2 not in handlers._awaiting_calendar_token


async def test_unrelated_free_text_not_awaiting_token_goes_to_agent(monkeypatch):
    """التأكد إن الحالة ما تتفعّل بدون طلبها — الرسائل العادية تروح للوكيل كالمعتاد."""
    called = []

    async def fake_handle_message(bot, chat_id, text):
        called.append((chat_id, text))

    monkeypatch.setattr(handlers.agent, "handle_message", fake_handle_message)
    monkeypatch.setattr(handlers.progress, "get_pending_survival", lambda chat_id: None)

    async def fake_get_settings_row():
        return {"active_course_id": None}

    monkeypatch.setattr(handlers.db, "get_settings_row", fake_get_settings_row)

    async def fake_is_awaiting_edit(chat_id):
        return False

    monkeypatch.setattr(handlers.ingest, "is_awaiting_edit", fake_is_awaiting_edit)

    message = FakeMessage(chat_id=3, text="أجّل التذكير الساعة 8")
    await handlers.on_free_text(message)

    assert called == [(3, "أجّل التذكير الساعة 8")]

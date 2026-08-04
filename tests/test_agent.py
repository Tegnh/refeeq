"""اختبارات تصنيف رسائل "لا" أثناء انتظار تأكيد (core/agent.py:_handle_pending_reply).

التصنيف نفسه يصير داخل core.llm.chat (LLM، مو دالة بايثون خالصة قابلة للاختبار
المباشر) — فالاختبارات هنا تزيّف رد LLM بالتصنيفات الثلاثة (cancel/correction/
ambiguous) وتتحقق من تصرّف الكود الفعلي حسب كل تصنيف: مسح المعلّق عند الإلغاء،
تحديث المعلّق بالتفاصيل المصحَّحة عند التصحيح، وبقاء المعلّق كما هو (بدون تخمين)
عند الغموض.
"""

import pytest

from bot import texts
from core import agent


class FakeBot:
    def __init__(self):
        self.sent: list[dict] = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})


@pytest.fixture(autouse=True)
def _clear_agent_state():
    agent._pending.clear()
    agent._pending_resolution.clear()
    agent._last_reply.clear()
    yield
    agent._pending.clear()
    agent._pending_resolution.clear()
    agent._last_reply.clear()


@pytest.mark.asyncio
async def test_explicit_cancel_clears_pending_action(monkeypatch):
    """نمط 1: إلغاء صريح ("لا تنشئه") — يمسح الإجراء المعلّق ويرسل رسالة إلغاء."""
    chat_id = 1
    agent._pending[chat_id] = {
        "action": "create_event",
        "params": {
            "title": "اجتماع الفريق",
            "schedule": [{"date": "2026-08-06", "time": "17:00"}],
            "duration_minutes": 60, "repeat": "none",
        },
    }
    agent._last_reply[chat_id] = "بضيف اجتماع الفريق بكرة الساعة 5، صحيح؟"

    async def fake_chat(system, user):
        assert "الإجراء المعلّق" in user
        assert "لا تنشئه" in user
        return {"classification": "cancel", "action": None, "params": None, "reply": "تمام، ما سويت شيء."}

    monkeypatch.setattr(agent.llm, "chat", fake_chat)

    bot = FakeBot()
    await agent._handle_pending_reply(bot, chat_id, "لا تنشئه")

    assert chat_id not in agent._pending
    assert bot.sent[-1]["text"] == texts.AGENT_CANCELLED


@pytest.mark.asyncio
async def test_correction_updates_pending_params_and_reasks_confirm(monkeypatch):
    """نمط 2: تصحيح تفاصيل ("لا، الساعة 4") — يحدّث params المعلّقة ويعيد سؤال نعم/لا."""
    chat_id = 2
    agent._pending[chat_id] = {
        "action": "create_event",
        "params": {
            "title": "اجتماع الفريق",
            "schedule": [{"date": "2026-08-06", "time": "17:00"}],
            "duration_minutes": 60, "repeat": "none",
        },
    }
    agent._last_reply[chat_id] = "بضيف اجتماع الفريق بكرة الساعة 5، صحيح؟"

    corrected_params = {
        "title": "اجتماع الفريق",
        "schedule": [{"date": "2026-08-06", "time": "16:00"}],
        "duration_minutes": 60, "repeat": "none",
    }

    async def fake_chat(system, user):
        return {
            "classification": "correction", "action": "create_event",
            "params": corrected_params, "reply": "تمام، بضيف اجتماع الفريق بكرة الساعة 4.",
        }

    monkeypatch.setattr(agent.llm, "chat", fake_chat)

    bot = FakeBot()
    await agent._handle_pending_reply(bot, chat_id, "لا، الساعة 4")

    assert chat_id in agent._pending
    assert agent._pending[chat_id]["action"] == "create_event"
    assert agent._pending[chat_id]["params"]["schedule"][0]["time"] == "16:00"
    assert bot.sent[-1]["reply_markup"] is not None  # زرّي نعم/لا مرة ثانية، ما نفّذ مباشرة


@pytest.mark.asyncio
async def test_ambiguous_no_comma_positive_verb_keeps_original_pending(monkeypatch):
    """نمط 3: غامض ("لا سويها" بدون فاصلة بعد رد سابق كان سؤال توضيحي) —
    ما نخمّن: الإجراء المعلّق الأصلي يبقى بدون تغيير، ونسأل سؤال نعم/لا من سطر واحد."""
    chat_id = 3
    original_params = {"days": 3}
    agent._pending[chat_id] = {"action": "pause", "params": original_params}
    agent._last_reply[chat_id] = "تقصد توقف التذكير كم يوم؟"

    async def fake_chat(system, user):
        return {
            "classification": "ambiguous", "action": None, "params": None,
            "reply": "تقصد تكمل وتوقف التذكير ولا تلغي الطلب؟",
        }

    monkeypatch.setattr(agent.llm, "chat", fake_chat)

    bot = FakeBot()
    await agent._handle_pending_reply(bot, chat_id, "لا سويها")

    assert agent._pending[chat_id]["action"] == "pause"
    assert agent._pending[chat_id]["params"] == original_params
    assert bot.sent[-1]["text"] == "تقصد تكمل وتوقف التذكير ولا تلغي الطلب؟"
    assert bot.sent[-1]["reply_markup"] is not None


@pytest.mark.asyncio
async def test_llm_failure_during_pending_reply_reports_generic_error(monkeypatch):
    """فشل LLM أثناء التصنيف نفسه (مش جزء من الأنماط الثلاثة، لكن مسار فشل مهم) —
    الإجراء المعلّق يبقى كما هو (نعطي المستخدم فرصة يعيد المحاولة) بدل ما يُفقد بصمت."""
    chat_id = 4
    agent._pending[chat_id] = {"action": "pause", "params": {"days": 3}}
    agent._last_reply[chat_id] = "تقصد توقف التذكير كم يوم؟"

    async def fake_chat(system, user):
        raise agent.llm.LlmError("both providers failed")

    monkeypatch.setattr(agent.llm, "chat", fake_chat)

    bot = FakeBot()
    await agent._handle_pending_reply(bot, chat_id, "لا شي ثاني")

    assert bot.sent[-1]["text"] == texts.GENERIC_ERROR
    assert chat_id in agent._pending

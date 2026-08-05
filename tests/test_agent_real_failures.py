"""اختبارات تعيد إنتاج أعطال حقيقية صارت بمحادثات فعلية مع البوت.

كل اختبار هنا ياخذ نص رسالة المستخدم كما هو من المحادثة اللي فشل فيها البوت،
ويتحقق من السلوك الصحيح المتوقع. التصنيف نفسه يصير داخل core.llm.chat (LLM)، فنزيّف
رده بالتصنيف اللي أعطاه فعلاً وقت العطل — عشان الاختبار يقيس تصرّف الكود أمام تصنيف
واقعي، مو يقيس الـLLM.
"""

import pytest

from bot import texts
from core import agent, db


class FakeBot:
    def __init__(self):
        self.sent: list[dict] = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})

    @property
    def last_text(self) -> str:
        return self.sent[-1]["text"]


@pytest.fixture(autouse=True)
def _clear_agent_state():
    agent._pending.clear()
    agent._pending_resolution.clear()
    agent._last_reply.clear()
    yield
    agent._pending.clear()
    agent._pending_resolution.clear()
    agent._last_reply.clear()


@pytest.fixture
def stub_context(monkeypatch):
    """يعزل الاختبارات عن قاعدة البيانات: سياق الحالة نص ثابت."""
    async def fake_context():
        return "تاريخ اليوم: 2026-08-06 (الخميس)"

    monkeypatch.setattr(agent, "_build_context", fake_context)


@pytest.fixture
def no_apply(monkeypatch):
    """يمنع أي تنفيذ فعلي ويسجّل محاولات التنفيذ."""
    calls: list[tuple[str, dict]] = []

    async def fake_apply(bot, action, params):
        calls.append((action, params))
        return "نُفِّذ"

    monkeypatch.setattr(agent, "apply_action", fake_apply)
    return calls


def fake_llm(monkeypatch, result: dict, seen: list[str] | None = None):
    async def fake_chat(system, user):
        if seen is not None:
            seen.append(user)
        return result

    monkeypatch.setattr(agent.llm, "chat", fake_chat)


# ---------- 1) غياب سياق المحادثة ----------

@pytest.mark.asyncio
async def test_intent_classification_receives_recent_conversation_turns(
    monkeypatch, conversation, stub_context, no_apply,
):
    """العطل: المستخدم غيّر الكورس النشط لـ Git، وبالرسالة اللي بعدها مباشرة سأله
    البوت "ما الكورس اللي تبي تبدأ به؟" كأن القرار ما صار — لأن كل رسالة كانت
    تُصنَّف بمعزل عن التاريخ. الحين آخر الأدوار تُمرَّر مع كل تصنيف."""
    chat_id = 11
    conversation.seed(chat_id, [
        ("user", "غيّر الكورس النشط لـ Git"),
        ("assistant", "تم، الكورس النشط الحين: GitHub و Git."),
    ])

    prompts: list[str] = []
    fake_llm(monkeypatch, {"action": "show_progress", "params": {}, "confidence": 0.95, "reply": "تمام"}, prompts)

    await agent.handle_message(FakeBot(), chat_id, "طيب ابدأ")

    assert len(prompts) == 1
    prompt = prompts[0]
    assert "غيّر الكورس النشط لـ Git" in prompt
    assert "تم، الكورس النشط الحين: GitHub و Git." in prompt
    assert "رسالة المستخدم: طيب ابدأ" in prompt

    # ورد البوت الجديد يُحفظ كمان، فالدور الجاي يشوفه.
    assert conversation.turns[chat_id][-2]["content"] == "طيب ابدأ"
    assert conversation.turns[chat_id][-1]["role"] == "assistant"


# ---------- 2) مطابقة اسم الكورس حرفية بالكامل ----------

@pytest.mark.asyncio
@pytest.mark.parametrize("spoken_name", ["Git and GitHub", "git and GitHub"])
async def test_course_name_matches_despite_word_order_and_connector(monkeypatch, spoken_name):
    """العطل: "Git and GitHub" و"git and GitHub" ما طابقا الكورس المخزّن "GitHub و Git"
    (نفس الكلمات، ترتيب وكلمة وصل مختلفة) فرد البوت "ما لقيت كورس بهذا الاسم"."""
    stored = {"id": 7, "name": "GitHub و Git"}

    async def fake_list_courses():
        return [stored, {"id": 8, "name": "أساسيات Excel"}]

    monkeypatch.setattr(db, "list_courses", fake_list_courses)

    params = {"name": spoken_name}
    error = await agent._resolve_course_or_none(params)

    assert error is None
    assert params["_course"] == stored


# ---------- 3) قوالب أسئلة توضيحية ثابتة غير مرتبطة بالسياق ----------

@pytest.mark.asyncio
async def test_low_confidence_clarification_is_built_from_the_user_message(
    monkeypatch, conversation, stub_context, no_apply,
):
    """العطل: على "اريد ان اعرف مصادر الكورسات" رد البوت "هل تريد تغيير وقت التذكير
    أو مدة الدراسة أو شيء آخر؟" — قائمة قدرات ثابتة ما لها علاقة بالسؤال."""
    chat_id = 13
    message = "اريد ان اعرف مصادر الكورسات"
    fake_llm(monkeypatch, {
        "action": "unknown", "params": {}, "confidence": 0.3,
        "reply": "هل تريد تغيير وقت التذكير أو مدة الدراسة أو شيء آخر؟",
    })

    bot = FakeBot()
    await agent.handle_message(bot, chat_id, message)

    assert "مدة الدراسة" not in bot.last_text
    assert "وقت التذكير" not in bot.last_text
    assert message in bot.last_text  # السؤال مبني على كلامه هو
    assert not no_apply  # وما نفّذ شيئاً


# ---------- 4) تنفيذ إجراء خاطئ عند غموض بسيط ----------

@pytest.mark.asyncio
async def test_write_action_not_executed_when_value_absent_from_message(
    monkeypatch, conversation, stub_context, no_apply,
):
    """العطل الأخطر: رسالة "كيف تعلمني اشرحلي" نفّذت فعلياً update_settings
    (study_minutes=20) بثقة عالية كفاية للتنفيذ المباشر. الرقم 20 ما مذكور بالرسالة
    أصلاً — فالإجراء ما ينفَّذ ولا يُعرض للتأكيد، نسأل بدله."""
    chat_id = 14
    message = "كيف تعلمني اشرحلي"
    fake_llm(monkeypatch, {
        "action": "set_study_minutes", "params": {"minutes": 20}, "confidence": 0.9,
        "reply": "تمام، حدّثت مدة الدراسة إلى 20 دقيقة.",
    })

    bot = FakeBot()
    await agent.handle_message(bot, chat_id, message)

    assert no_apply == []                 # ما كتب أي بيانات
    assert chat_id not in agent._pending  # ولا حتى عرضه للتأكيد
    assert message in bot.last_text       # سؤال مبني على رسالته
    assert bot.sent[-1]["reply_markup"] is None


@pytest.mark.asyncio
async def test_write_action_executes_when_value_is_stated(
    monkeypatch, conversation, stub_context, no_apply,
):
    """الوجه الثاني للحارس: لما الرقم مذكور فعلاً بالرسالة، الإجراء ينفَّذ عادي —
    الحماية ما تعطّل الاستخدام الطبيعي."""
    chat_id = 15
    fake_llm(monkeypatch, {
        "action": "set_study_minutes", "params": {"minutes": 30}, "confidence": 0.95,
        "reply": "تمام.",
    })

    await agent.handle_message(FakeBot(), chat_id, "خل مدة الدراسة 30 دقيقة")

    assert no_apply == [("set_study_minutes", {"minutes": 30})]


# ---------- 5) استخراج أحداث بتواريخ متعددة ----------

@pytest.mark.asyncio
async def test_multi_date_event_keeps_every_date_and_the_real_title(
    monkeypatch, conversation, stub_context, no_apply,
):
    """العطل: طلب المستخدم حدثاً بثلاثة تواريخ (17، 18، 19 أغسطس) وعنوان محدد طويل،
    فأنشأ البوت حدثاً واحداً بعنوان عام "جلسة مذاكرة" متكرراً أسبوعياً. الحين:
    التواريخ الثلاثة تبقى كما هي، العنوان يبقى عنوانه، والتكرار ما ينفرض بلا طلب."""
    chat_id = 16
    title = "مراجعة نهائية لمادة شبكات الحاسب"
    message = f"سجل لي {title} يوم 17 و18 و19 اغسطس الساعة 8 مساء"
    fake_llm(monkeypatch, {
        "action": "create_event",
        "params": {
            "title": title,
            "schedule": [
                {"date": "2026-08-17", "time": "20:00"},
                {"date": "2026-08-18", "time": "20:00"},
                {"date": "2026-08-19", "time": "20:00"},
            ],
            "duration_minutes": 60,
            "repeat": "weekly",  # الوكيل يفرض التكرار رغم أن المستخدم ما طلبه
        },
        "confidence": 0.9,
        "reply": "بضيف لك ثلاث جلسات، صحيح؟",
    })

    bot = FakeBot()
    await agent.handle_message(bot, chat_id, message)

    pending = agent._pending[chat_id]
    assert pending["action"] == "create_event"
    assert [entry["date"] for entry in pending["params"]["schedule"]] == [
        "2026-08-17", "2026-08-18", "2026-08-19",
    ]
    assert pending["params"]["title"] == title
    assert pending["params"]["repeat"] == "none"
    assert no_apply == []  # إنشاء التقويم يمر بتأكيد إجباري
    assert bot.sent[-1]["reply_markup"] is not None


@pytest.mark.asyncio
async def test_missing_event_title_is_asked_for_not_defaulted(
    monkeypatch, conversation, stub_context, no_apply,
):
    """نفس العطل من زاوية العنوان: جلسة المذاكرة كان لها عنوان افتراضي صامت
    ("جلسة مذاكرة") يبتلع أي عنوان فشل استخراجه. الحين نسأل عن العنوان بالذات."""
    chat_id = 17
    fake_llm(monkeypatch, {
        "action": "schedule_study_block",
        "params": {"title": None, "schedule": [{"date": "2026-08-12"}], "time": "20:00", "minutes": 60},
        "confidence": 0.9,
        "reply": "بجدول لك جلسة مذاكرة كل أربعاء.",
    })

    bot = FakeBot()
    await agent.handle_message(bot, chat_id, "جدول لي جلسة مذاكرة كل أربعاء الساعة 8")

    assert bot.last_text == texts.AGENT_ASK_TITLE
    assert no_apply == []
    assert chat_id not in agent._pending

"""ترجمة الكلام الحر إلى أوامر: يفهم رسالة عربية طبيعية ويطبّقها على settings.

تدفق العمل:
1) handle_message() يرسل الرسالة + سياق الحالة الحالية لـ core.llm.chat() ويطلب JSON.
2) ثقة عالية + أمر غير حسّاس → ينفّذ فوراً عبر apply_action().
3) ثقة منخفضة، أو أمر حسّاس (switch_course) → يسأل تأكيد بزرّي [نعم]/[لا] وينتظر.
"""

import logging
from datetime import datetime, timedelta

from aiogram import Bot

from bot import keyboards, texts
from core import db, llm
from core.scheduler import schedule_next_send
from core.settings import settings

logger = logging.getLogger(__name__)

CONFIDENCE_THRESHOLD = 0.6
MANDATORY_CONFIRM_ACTIONS = {"switch_course"}
KNOWN_ACTIONS = {
    "set_reminder_time", "set_study_minutes", "pause",
    "switch_course", "show_progress", "reschedule_today",
}

# chat_id -> {"action": str, "params": dict}
_pending: dict[int, dict] = {}

SYSTEM_PROMPT = (
    "أنت جزء من بوت تليجرام اسمه رفيق يتابع درساً يومياً للمستخدم. "
    "المستخدم يرسل رسالة حرة بالعربي (ممكن تكون عامية سعودية/خليجية). "
    "افهم نيته وترجمها لأحد الأوامر التالية إن كانت واضحة، وإلا أرجع action=\"unknown\".\n"
    "\n"
    "الأوامر المتاحة:\n"
    "1. set_reminder_time {\"time\": \"HH:MM\", \"scope\": \"today\"|\"tomorrow\"|\"always\"} "
    "— تغيير وقت التذكير اليومي. always=دائم، today/tomorrow=لمرة واحدة بس.\n"
    "2. set_study_minutes {\"minutes\": int} — تغيير مدة الدراسة المتوقعة للدرس.\n"
    "3. pause {\"days\": int} — إيقاف التذكير اليومي عدد أيام.\n"
    "4. switch_course {\"name\": str} — تغيير الكورس النشط لكورس بهذا الاسم.\n"
    "5. show_progress {} — عرض ملخص التقدم والستريك.\n"
    "6. reschedule_today {\"time\": \"HH:MM\"} — تغيير وقت إرسال الدرس القادم فقط (مرة واحدة).\n"
    "\n"
    "أرجع JSON فقط بهذا الشكل بالضبط، بدون أي نص خارجه:\n"
    '{"action": "...", "params": {...}, "confidence": 0.0-1.0, "reply": "..."}\n'
    "\n"
    "قواعد:\n"
    "- \"reply\" جملة أو جملتين بالعربي بنبرة صديق مباشر لا متحمّس، رد طبيعي على كلامه.\n"
    "- لو الرسالة ما تطابق أي أمر أعلاه، استخدم action=\"unknown\" مع confidence أقل من 0.6 "
    "و reply سؤال توضيح لطيف.\n"
    "- لو مو متأكد تماماً وش يقصد، خلي confidence أقل من 0.6 واجعل reply سؤال تأكيد بدل الافتراض."
)


def _parse_time_str(value: str) -> str:
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(value, fmt).time().isoformat()
        except ValueError:
            continue
    raise ValueError(f"صيغة وقت غير مفهومة: {value!r}")


async def build_stats_text() -> str:
    """نفس ملخص /stats — يشترك فيه show_progress وأمر /stats."""
    settings_row = await db.get_settings_row()
    course_id = settings_row.get("active_course_id")
    if not course_id:
        return texts.NO_ACTIVE_COURSE

    course = await db.get_course(course_id)
    lessons = await db.get_lessons_with_progress(course_id)
    statuses = [db.lesson_status(lesson) for lesson in lessons]
    streak_row = await db.get_streak_row()

    return texts.STATS.format(
        course_name=course["name"],
        total=len(lessons),
        done=statuses.count("done"),
        started=statuses.count("started"),
        skipped=statuses.count("skipped"),
        pending=statuses.count("pending"),
        current_streak=db.effective_streak(streak_row, datetime.now(settings.tz).date()),
        longest_streak=streak_row["longest_streak"],
    )


async def _build_context() -> str:
    settings_row = await db.get_settings_row()
    courses = await db.list_courses()
    course_names = "، ".join(c["name"] for c in courses) or "لا يوجد"
    return (
        f"وقت التذكير الحالي: {(settings_row.get('reminder_time') or '07:00')[:5]}\n"
        f"مدة الدراسة الحالية: {settings_row.get('study_minutes')} دقيقة\n"
        f"الكورسات المتاحة: {course_names}"
    )


async def handle_message(bot: Bot, chat_id: int, text: str) -> None:
    try:
        context = await _build_context()
        result = await llm.chat(SYSTEM_PROMPT, f"{context}\n\nرسالة المستخدم: {text}")
    except llm.LlmError:
        logger.exception("فشل فهم الرسالة الحرة عبر LLM")
        await bot.send_message(chat_id, texts.GENERIC_ERROR)
        return

    action = result.get("action")
    params = result.get("params") or {}
    confidence = float(result.get("confidence") or 0)
    reply = result.get("reply") or texts.AGENT_UNDERSTOOD_FALLBACK

    if action not in KNOWN_ACTIONS:
        await bot.send_message(chat_id, reply)
        return

    if action == "switch_course":
        matches = await db.find_courses_by_name(params.get("name", ""))
        if len(matches) != 1:
            courses = await db.list_courses()
            names = "، ".join(c["name"] for c in courses) or "لا يوجد أي كورس مستورد"
            await bot.send_message(chat_id, texts.AGENT_COURSE_NOT_FOUND.format(courses=names))
            return
        params["_course"] = matches[0]

    needs_confirm = confidence < CONFIDENCE_THRESHOLD or action in MANDATORY_CONFIRM_ACTIONS
    if needs_confirm:
        _pending[chat_id] = {"action": action, "params": params}
        await bot.send_message(chat_id, reply, reply_markup=keyboards.agent_confirm_kb())
        return

    try:
        confirmation_text = await apply_action(bot, action, params)
    except Exception:
        logger.exception("فشل تنفيذ أمر الوكيل action=%s params=%s", action, params)
        await bot.send_message(chat_id, texts.GENERIC_ERROR)
        return

    await bot.send_message(chat_id, confirmation_text)


async def handle_confirm(bot: Bot, chat_id: int, confirmed: bool) -> None:
    pending = _pending.pop(chat_id, None)
    if pending is None:
        return

    if not confirmed:
        await bot.send_message(chat_id, texts.AGENT_CANCELLED)
        return

    try:
        confirmation_text = await apply_action(bot, pending["action"], pending["params"])
    except Exception:
        logger.exception("فشل تنفيذ أمر الوكيل بعد التأكيد: %s", pending)
        await bot.send_message(chat_id, texts.GENERIC_ERROR)
        return

    await bot.send_message(chat_id, confirmation_text)


async def apply_action(bot: Bot, action: str, params: dict) -> str:
    """الدالة الوحيدة التي تكتب تغييرات الوكيل على settings. ترجع نص التأكيد للمستخدم."""
    if action == "set_reminder_time":
        value = _parse_time_str(params["time"])
        scope = params.get("scope", "always")
        if scope == "always":
            await db.update_settings({"reminder_time": value})
            msg = texts.AGENT_REMINDER_ALWAYS.format(time=value[:5])
        else:
            await db.update_settings({"tomorrow_override_time": value})
            msg = texts.AGENT_REMINDER_ONCE.format(time=value[:5])
        await schedule_next_send(bot)
        return msg

    if action == "set_study_minutes":
        minutes = int(params["minutes"])
        await db.update_settings({"study_minutes": minutes})
        return texts.AGENT_STUDY_MINUTES.format(minutes=minutes)

    if action == "pause":
        days = int(params["days"])
        until = datetime.now(settings.tz).date() + timedelta(days=days)
        await db.update_settings({"paused_until": until.isoformat()})
        return texts.PAUSE_OK.format(date=until.isoformat())

    if action == "switch_course":
        course = params["_course"]
        await db.update_settings({"active_course_id": course["id"]})
        return texts.AGENT_SWITCH_COURSE.format(name=course["name"])

    if action == "show_progress":
        return await build_stats_text()

    if action == "reschedule_today":
        value = _parse_time_str(params["time"])
        await db.update_settings({"tomorrow_override_time": value})
        await schedule_next_send(bot)
        return texts.AGENT_RESCHEDULE_TODAY.format(time=value[:5])

    raise ValueError(f"unknown action: {action}")

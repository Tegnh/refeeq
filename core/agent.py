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
from core import calendar as gcal
from core import db, goals, llm
from core.analytics import AR_WEEKDAYS
from core.scheduler import schedule_next_send
from core.settings import settings

logger = logging.getLogger(__name__)

CONFIDENCE_THRESHOLD = 0.6
MANDATORY_CONFIRM_ACTIONS = {"switch_course", "create_event", "schedule_study_block"}
KNOWN_ACTIONS = {
    "set_reminder_time", "set_study_minutes", "pause",
    "switch_course", "show_progress", "reschedule_today",
    "create_event", "schedule_study_block", "list_upcoming", "create_goal",
}
CALENDAR_RANGE_DAYS = {"today": 1, "week": 7, "month": 30}

# chat_id -> {"action": str, "params": dict}
_pending: dict[int, dict] = {}

SYSTEM_PROMPT = (
    "أنت جزء من بوت تليجرام اسمه رفيق يتابع درساً يومياً للمستخدم، ويدير له تقويم "
    "Google وأهدافه الدراسية. المستخدم يرسل رسالة حرة بالعربي (ممكن تكون عامية "
    "سعودية/خليجية). افهم نيته وترجمها لأحد الأوامر التالية إن كانت واضحة، وإلا أرجع "
    "action=\"unknown\".\n"
    "\n"
    "الأوامر المتاحة:\n"
    "1. set_reminder_time {\"time\": \"HH:MM\", \"scope\": \"today\"|\"tomorrow\"|\"always\"} "
    "— تغيير وقت التذكير اليومي. always=دائم، today/tomorrow=لمرة واحدة بس.\n"
    "2. set_study_minutes {\"minutes\": int} — تغيير مدة الدراسة المتوقعة للدرس.\n"
    "3. pause {\"days\": int} — إيقاف التذكير اليومي عدد أيام.\n"
    "4. switch_course {\"name\": str} — تغيير الكورس النشط لكورس بهذا الاسم.\n"
    "5. show_progress {} — عرض ملخص التقدم والستريك.\n"
    "6. reschedule_today {\"time\": \"HH:MM\"} — تغيير وقت إرسال الدرس القادم فقط (مرة واحدة).\n"
    "7. create_event {\"title\": str, \"schedule\": [{\"date\": \"YYYY-MM-DD\", \"time\": \"HH:MM\"}], "
    "\"duration_minutes\": int, \"repeat\": \"none\"|\"weekly\"} — إنشاء حدث بتقويم Google. "
    "احسب التواريخ الفعلية بنفسك من \"تاريخ اليوم\" المعطى بالسياق (مثلاً \"الأربعاء الجاي\"). "
    "لو المستخدم ذكر أكثر من يوم بنفس الرسالة (مثل \"الأربعاء والخميس\")، حط إدخالاً منفصلاً "
    "بـ schedule لكل يوم بتاريخه الفعلي. لو الحدث يتكرر كل أسبوع خلي repeat=\"weekly\"، ولو مرة "
    "وحدة خلي repeat=\"none\".\n"
    "8. schedule_study_block {\"title\": str|null, \"schedule\": [{\"date\": \"YYYY-MM-DD\"}], "
    "\"time\": \"HH:MM\", \"minutes\": int} — جدولة جلسة مذاكرة متكررة أسبوعياً في يوم أو أكثر "
    "(نفس فكرة create_event لكن دايماً متكررة، ومخصصة لجلسات المذاكرة).\n"
    "9. list_upcoming {\"range\": \"today\"|\"week\"|\"month\"} — عرض الأحداث القادمة بالتقويم.\n"
    "10. create_goal {\"title\": str, \"type\": \"annual\"|\"quarterly\"|\"monthly\", "
    "\"course_name\": str|null, \"target_metric\": number|null} — إنشاء هدف جديد. لو الهدف "
    "مرتبط بكورس معيّن اذكر اسمه بـ course_name (يتابع تقدمه تلقائياً من الدروس). لو الهدف "
    "قياسه رقمي بدون كورس (مثل عدد صفحات أو سور) حط الرقم المستهدف بـ target_metric.\n"
    "\n"
    "أرجع JSON فقط بهذا الشكل بالضبط، بدون أي نص خارجه:\n"
    '{"action": "...", "params": {...}, "confidence": 0.0-1.0, "reply": "..."}\n'
    "\n"
    "قواعد:\n"
    "- \"reply\" جملة أو جملتين بالعربي بنبرة صديق مباشر لا متحمّس، رد طبيعي على كلامه.\n"
    "- لأوامر create_event و schedule_study_block تحديداً: reply لازم يلخّص كل التفاصيل "
    "المستخرجة بوضوح (العنوان، اليوم/التاريخ الفعلي، الوقت، المدة، هل متكرر) قبل ما يسأل "
    "تأكيد — لأنه بيُعرض للمستخدم كسؤال تأكيد قبل الإنشاء الفعلي.\n"
    "- لو الرسالة ما تطابق أي أمر أعلاه، استخدم action=\"unknown\" مع confidence أقل من 0.6 "
    "و reply سؤال توضيح لطيف.\n"
    "- لو مو متأكد تماماً وش يقصد، خلي confidence أقل من 0.6 واجعل reply سؤال تأكيد بدل الافتراض."
)


def _error_text_for(exc: Exception) -> str:
    if isinstance(exc, gcal.CalendarNotConfigured):
        return texts.CALENDAR_NOT_CONFIGURED
    if isinstance(exc, gcal.CalendarError):
        return texts.CALENDAR_ERROR
    return texts.GENERIC_ERROR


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
    now = datetime.now(settings.tz)
    return (
        f"وقت التذكير الحالي: {(settings_row.get('reminder_time') or '07:00')[:5]}\n"
        f"مدة الدراسة الحالية: {settings_row.get('study_minutes')} دقيقة\n"
        f"الكورسات المتاحة: {course_names}\n"
        f"تاريخ اليوم: {now.date().isoformat()} ({AR_WEEKDAYS[now.weekday()]})\n"
        f"الوقت الحالي: {now.strftime('%H:%M')}"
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
    except Exception as exc:
        logger.exception("فشل تنفيذ أمر الوكيل action=%s params=%s", action, params)
        await bot.send_message(chat_id, _error_text_for(exc))
        return

    await bot.send_message(chat_id, confirmation_text)


def stage_confirm(chat_id: int, action: str, params: dict) -> None:
    """يسجّل أمراً بانتظار تأكيد المستخدم بزرّي [نعم]/[لا]، بنفس آلية handle_message.
    تستخدمها core/mentor.py لما تقترح جدولة حدث تقويم — أي إنشاء بالتقويم يمرّ من
    نفس مسار التأكيد الإجباري بغض النظر عن مصدر الاقتراح."""
    _pending[chat_id] = {"action": action, "params": params}


async def handle_confirm(bot: Bot, chat_id: int, confirmed: bool) -> None:
    pending = _pending.pop(chat_id, None)
    if pending is None:
        return

    if not confirmed:
        await bot.send_message(chat_id, texts.AGENT_CANCELLED)
        return

    try:
        confirmation_text = await apply_action(bot, pending["action"], pending["params"])
    except Exception as exc:
        logger.exception("فشل تنفيذ أمر الوكيل بعد التأكيد: %s", pending)
        await bot.send_message(chat_id, _error_text_for(exc))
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

    if action == "create_event":
        events = await gcal.create_events(
            title=params["title"],
            schedule=params["schedule"],
            duration_minutes=int(params.get("duration_minutes") or 60),
            repeat=params.get("repeat", "none"),
            linked_type=params.get("linked_type", "manual"),
            linked_id=params.get("linked_id"),
        )
        return _format_events_created(events)

    if action == "schedule_study_block":
        events = await gcal.create_events(
            title=params.get("title") or "جلسة مذاكرة",
            schedule=params["schedule"],
            duration_minutes=int(params.get("minutes") or 60),
            repeat="weekly",
            linked_type="session",
        )
        return _format_events_created(events)

    if action == "list_upcoming":
        return await _build_upcoming_text(params.get("range") or "week")

    if action == "create_goal":
        result = await goals.create_goal(
            title=params["title"],
            goal_type=params["type"],
            course_name=params.get("course_name"),
            target_metric=params.get("target_metric"),
        )
        return _format_goal_created(result)

    raise ValueError(f"unknown action: {action}")


def _format_events_created(events: list[dict]) -> str:
    lines = "\n".join(
        f"- {event['title']} — {event['start_at'].strftime('%Y-%m-%d %H:%M')}: {event['html_link']}"
        for event in events
    )
    return texts.AGENT_EVENT_CREATED.format(lines=lines)


async def _build_upcoming_text(range_key: str) -> str:
    days = CALENDAR_RANGE_DAYS.get(range_key, 7)
    now = datetime.now(settings.tz)
    events = await gcal.list_events(now, now + timedelta(days=days))
    if not events:
        return texts.AGENT_NO_UPCOMING

    lines = "\n".join(
        f"- {event['title']} — {event['start_at'].strftime('%Y-%m-%d %H:%M')}"
        for event in events
    )
    return texts.AGENT_UPCOMING_LIST.format(lines=lines)


def _format_goal_created(result: dict) -> str:
    goal = result["goal"]
    text = texts.AGENT_GOAL_CREATED.format(
        type=texts.GOAL_TYPE_LABELS[goal["type"]], title=goal["title"],
    )
    if result["linked_course"]:
        text += texts.AGENT_GOAL_LINKED_COURSE.format(course=result["linked_course"]["name"])
    elif result["course_match_ambiguous"]:
        text += texts.AGENT_GOAL_AMBIGUOUS_COURSE
    elif goal.get("target_metric"):
        text += texts.AGENT_GOAL_MANUAL_TRACKING

    if result["parent"]:
        parent = result["parent"]
        text += texts.AGENT_GOAL_PARENT_LINKED.format(
            parent_type=texts.GOAL_TYPE_LABELS[parent["type"]], parent_title=parent["title"],
        )
    return text

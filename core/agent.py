"""ترجمة الكلام الحر إلى أوامر: يفهم رسالة عربية طبيعية ويطبّقها على settings.

تدفق العمل:
1) handle_message() يرسل الرسالة + سياق الحالة + آخر أدوار المحادثة لـ core.llm.chat()
   ويطلب JSON. تاريخ المحادثة يُحفظ بجدول conversation_turns لكل دور (مستخدم وبوت):
   بدونه كان كل تصنيف يصير بمعزل عن السياق، فيسأل البوت عن قرار اتخذه المستخدم
   بالرسالة اللي قبلها مباشرة.
2) ثقة عالية + أمر غير حسّاس → ينفّذ فوراً عبر apply_action().
3) ثقة منخفضة، أو أمر حسّاس (switch_course/create_event/...) → يسأل تأكيد بزرّي
   [نعم]/[لا] وينتظر. الأوامر اللي تكتب بيانات لها عتبة ثقة أعلى صراحة، وفوق ذلك
   لازم قيمها تكون مذكورة فعلاً بكلام المستخدم (_grounded_action) — بعد عطل حقيقي
   نفّذت فيه رسالة "كيف تعلمني اشرحلي" تغييرَ مدة الدراسة إلى 20 دقيقة.
4) لو فيه تأكيد معلّق ووصلت رسالة نصية حرة بدل ضغط الزر (خصوصاً رسائل تبدأ بـ"لا")،
   تمر عبر مسار تصنيف منفصل (_handle_pending_reply) يميّز إلغاء صريح عن تصحيح
   تفاصيل عن حالة غامضة — بدل ما تُعامَل كرسالة جديدة منفصلة عن السياق.

تعديل/حذف أحداث التقويم (update_event/delete_event) يمران أولاً بمسار "تحديد
الحدث المقصود" (_start_event_resolution) قبل أي تأكيد: بحث بالعنوان التقريبي +
تاريخ اختياري، ثم تطابق واحد/عدة/لا شيء/محذوف مسبقاً — وبعدها فقط يدخلان نفس
مسار التأكيد الإجباري بزرّي [نعم]/[لا].
"""

import json
import logging
import re
from datetime import date, datetime, timedelta

from aiogram import Bot

from bot import keyboards, texts
from core import calendar as gcal
from core import db, goals, llm, matching
from core.analytics import AR_WEEKDAYS
from core.scheduler import schedule_next_send
from core.settings import settings

logger = logging.getLogger(__name__)

CONFIDENCE_THRESHOLD = 0.6
# عتبة أعلى لأي إجراء "يكتب بيانات" (WRITE_ACTIONS): تصنيف خاطئ بثقة 0.7 على سؤال
# عادي كان يكفي لتغيير إعدادات المستخدم فعلياً بلا سؤال. تحت العتبة نسأل بدل ما ننفّذ.
WRITE_CONFIDENCE_THRESHOLD = 0.85
# عدد أدوار المحادثة (مستخدم + بوت) الممرَّرة كسياق لكل تصنيف نية.
HISTORY_TURNS = 10

WRITE_ACTIONS = {
    "set_reminder_time", "set_study_minutes", "pause", "switch_course",
    "reschedule_today", "create_event", "schedule_study_block", "create_goal",
    "update_event", "delete_event",
}
READ_ONLY_ACTIONS = {"show_progress", "list_upcoming"}
KNOWN_ACTIONS = WRITE_ACTIONS | READ_ONLY_ACTIONS
MANDATORY_CONFIRM_ACTIONS = {"switch_course", "create_event", "schedule_study_block"}
CALENDAR_RANGE_DAYS = {"today": 1, "week": 7, "month": 30}

# chat_id -> {"action": str, "params": dict} — إجراء بانتظار تأكيد نعم/لا صريح.
_pending: dict[int, dict] = {}
# chat_id -> {"action": str, "params": dict} — بانتظار اختيار المستخدم حدثاً من
# قائمة (تطابقات متعددة، أو اقتراح أقرب الأحداث لما ما نلقى تطابقاً).
_pending_resolution: dict[int, dict] = {}
# chat_id -> آخر رد نصي أرسله الوكيل — يُمرَّر كسياق لتفسير رسائل التصحيح/الإلغاء.
_last_reply: dict[int, str] = {}

SYSTEM_PROMPT = (
    "أنت جزء من بوت تليجرام اسمه رفيق يتابع درساً يومياً للمستخدم، ويدير له تقويم "
    "Google وأهدافه الدراسية. المستخدم يرسل رسالة حرة بالعربي (ممكن تكون عامية "
    "سعودية/خليجية). افهم نيته وترجمها لأحد الأوامر التالية إن كانت واضحة، وإلا أرجع "
    "action=\"unknown\".\n"
    "\n"
    "بيجيك قبل رسالة المستخدم قسم \"آخر المحادثة\" فيه آخر أدوار الحوار بالترتيب "
    "الزمني. اقرأه دايماً قبل ما تصنّف: الرسالة الجديدة غالباً استكمال لما قبلها، "
    "ولا تسأل عن معلومة أو قرار صار فعلاً بالمحادثة (مثلاً لا تسأل عن الكورس لو "
    "المستخدم بدّله للتو).\n"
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
    "\"duration_minutes\": int, \"repeat\": \"none\"|\"weekly\", \"description\": str|null, "
    "\"location\": str|null, \"reminder_minutes\": [int]|null} — إنشاء حدث بتقويم Google. "
    "احسب التواريخ الفعلية بنفسك من \"تاريخ اليوم\" المعطى بالسياق (مثلاً \"الأربعاء الجاي\"). "
    "schedule مصفوفة: حط إدخالاً منفصلاً لكل تاريخ ذكره المستخدم بنفس الرسالة، بنفس "
    "العنوان — سواء كانت أيام أسبوع (\"الأربعاء والخميس\") أو تواريخ صريحة (\"17 و18 و19 "
    "أغسطس\" → ثلاثة إدخالات: 2026-08-17 و 2026-08-18 و 2026-08-19). عدد الإدخالات لازم "
    "يساوي عدد التواريخ اللي ذكرها بالضبط، لا تختصرها بتكرار. "
    "repeat=\"weekly\" فقط لو قال صراحة إنه متكرر (\"كل أسبوع\"، \"كل أربعاء\")؛ تواريخ "
    "محددة معدودة معناها repeat=\"none\". reminder_minutes قائمة عدد الدقائق قبل الحدث لو "
    "طلب تذكيراً (مثلاً \"ذكّرني قبله بربع ساعة\" → [15]).\n"
    "8. schedule_study_block {\"title\": str|null, \"schedule\": [{\"date\": \"YYYY-MM-DD\"}], "
    "\"time\": \"HH:MM\", \"minutes\": int} — جلسة مذاكرة متكررة أسبوعياً في يوم أو أكثر. "
    "استخدمه فقط لما يطلب جلسة مذاكرة متكررة صراحة وبلا عنوان محدد؛ لو ذكر عنواناً "
    "معيّناً أو تواريخ محددة غير متكررة استخدم create_event.\n"
    "9. list_upcoming {\"range\": \"today\"|\"week\"|\"month\"} — عرض الأحداث القادمة بالتقويم.\n"
    "10. create_goal {\"title\": str, \"type\": \"annual\"|\"quarterly\"|\"monthly\", "
    "\"course_name\": str|null, \"target_metric\": number|null} — إنشاء هدف جديد. لو الهدف "
    "مرتبط بكورس معيّن اذكر اسمه بـ course_name (يتابع تقدمه تلقائياً من الدروس). لو الهدف "
    "قياسه رقمي بدون كورس (مثل عدد صفحات أو سور) حط الرقم المستهدف بـ target_metric.\n"
    "11. update_event {\"title_query\": str, \"date_hint\": \"YYYY-MM-DD\"|null, \"changes\": "
    "{\"title\": str|null, \"date\": \"YYYY-MM-DD\"|null, \"time\": \"HH:MM\"|null, "
    "\"duration_minutes\": int|null, \"location\": str|null, \"description\": str|null, "
    "\"reminder_minutes\": [int]|null, \"repeat\": \"none\"|\"weekly\"|null}} — تعديل حدث موجود. "
    "title_query أقرب عنوان يذكره المستخدم للحدث (يُستخدم للبحث عنه)، date_hint تاريخ تقريبي "
    "لو ذكره (يضيّق البحث). changes فيها فقط الحقول اللي يبي يغيّرها، اترك الباقي null.\n"
    "12. delete_event {\"title_query\": str, \"date_hint\": \"YYYY-MM-DD\"|null} — حذف حدث موجود.\n"
    "\n"
    "أرجع JSON فقط بهذا الشكل بالضبط، بدون أي نص خارجه:\n"
    '{"action": "...", "params": {...}, "confidence": 0.0-1.0, "reply": "..."}\n'
    "\n"
    "قواعد:\n"
    "- \"reply\" جملة أو جملتين بالعربي بنبرة صديق مباشر لا متحمّس، رد طبيعي على كلامه.\n"
    "- لأوامر create_event و schedule_study_block تحديداً: reply لازم يلخّص كل التفاصيل "
    "المستخرجة بوضوح (العنوان، اليوم/التاريخ الفعلي، الوقت، المدة، هل متكرر) قبل ما يسأل "
    "تأكيد — لأنه بيُعرض للمستخدم كسؤال تأكيد قبل الإنشاء الفعلي.\n"
    "- لا تخترع أي قيمة ناقصة: أي حقل ما ذكره المستخدم صراحة (عنوان، تاريخ، وقت، مدة، "
    "رقم) خلّه null بدل ما تحط قيمة افتراضية أو عنواناً عاماً — الكود بيسأل عنه بنفسه.\n"
    "- لا تستخرج أمراً من رسالة ما ذكرت قيمه: لو المستخدم يسأل سؤالاً أو يطلب شرحاً "
    "(\"كيف تعلمني؟\"، \"اشرح لي\"، \"وش مصادر الكورسات؟\") فهذا action=\"unknown\" — "
    "مو أمر تغيير إعدادات.\n"
    "- لو الرسالة ما تطابق أي أمر أعلاه، استخدم action=\"unknown\" مع confidence أقل من 0.6 "
    "و reply سؤال توضيح مبني على كلام المستخدم نفسه.\n"
    "- سؤال التوضيح لازم يكون عن الشيء الناقص بالذات بصيغة تعيد كلام المستخدم "
    "(مثلاً: \"تقصد مصادر كورس معيّن ولا كل الكورسات؟\"). ممنوع منعاً باتاً ترد بقائمة "
    "قدرات ثابتة أو خيارات ما لها علاقة برسالته (زي \"تبي تغيّر وقت التذكير أو مدة "
    "الدراسة أو شي ثاني؟\").\n"
    "- لو مو متأكد تماماً وش يقصد، خلي confidence أقل من 0.6 واجعل reply سؤال تأكيد بدل الافتراض."
)

CORRECTION_SYSTEM_PROMPT = (
    "أنت جزء من بوت تليجرام اسمه رفيق. المستخدم عنده إجراء معلّق بانتظار تأكيده "
    "(نعم/لا)، وأرسل رسالة نصية بدل ما يضغط الزر. مهمتك تصنّف قصده لواحدة من ثلاث "
    "حالات بالضبط:\n"
    "\n"
    "1) cancel — إلغاء صريح (\"لا تنشئ\"، \"ألغِ\"، \"ما أبي\"، \"خلاص لا تسوي شي\").\n"
    "2) correction — تصحيح لتفاصيل الإجراء المعلّق (\"لا، أنشئه\"، \"لا، الساعة 4\"، "
    "\"خله الخميس مو الأربعاء\"). في هذي الحالة أرجع نفس نوع الإجراء المعلّق ونفس بنية "
    "params تماماً، بعد تطبيق التصحيح على القيم المتأثرة فقط (انسخ بقية القيم كما "
    "هي من الإجراء المعلّق بدون أي تغيير، حتى لو ما فهمت معناها).\n"
    "3) ambiguous — الرسالة تبدأ بـ\"لا\" متبوعة مباشرة (بدون فاصلة) بفعل مثبت (زي "
    "\"لا سويه\" أو \"لا انشئه\") بحيث ما تقدر تجزم هل يقصد نفي الفعل (إلغاء) أو \"لا\" "
    "استفتاحية متبوعة بتصحيح ناقصة الفاصلة (\"لا، سويه\"). لا تخمّن أبداً بهذي الحالة.\n"
    "\n"
    "أرجع JSON فقط بهذا الشكل:\n"
    '{"classification": "cancel"|"correction"|"ambiguous", "action": "..."|null, '
    '"params": {...}|null, "reply": "..."}\n'
    "\n"
    "قواعد:\n"
    "- classification=\"cancel\": action و params يصيرون null، و reply جملة قصيرة تؤكد الإلغاء.\n"
    "- classification=\"correction\": action/params كما بالحالة 2 فوق، و reply يلخّص "
    "التفاصيل المحدَّثة كاملة (نفس أسلوب رسائل التأكيد العادية) لأنه بيُعرض للمستخدم "
    "مع زرّي نعم/لا مرة ثانية.\n"
    "- classification=\"ambiguous\": action و params يصيرون null، و reply سؤال توضيحي "
    "من سطر واحد بالضبط يسأل هل يقصد المتابعة بالإجراء الأصلي أو إلغاءه.\n"
    "\n"
    "أمثلة:\n"
    "مثال 1 — الإجراء المعلّق: create_event عنوانه \"اجتماع الفريق\" يوم 2026-08-06 "
    "الساعة 17:00. رد البوت السابق: \"بضيف اجتماع الفريق بكرة الساعة 5، صحيح؟\". "
    "رسالة المستخدم: \"لا تنشئه\" →\n"
    '{"classification": "cancel", "action": null, "params": null, "reply": "تمام، ما سويت شيء."}\n'
    "\n"
    "مثال 2 — نفس الإجراء المعلّق فوق. رسالة المستخدم: \"لا، أنشئه\" →\n"
    '{"classification": "correction", "action": "create_event", '
    '"params": {"title": "اجتماع الفريق", "schedule": [{"date": "2026-08-06", "time": "17:00"}], '
    '"duration_minutes": 60, "repeat": "none"}, "reply": "تمام، بضيف اجتماع الفريق بكرة الساعة 5."}\n'
    "\n"
    "مثال 3 — نفس الإجراء المعلّق فوق. رسالة المستخدم: \"لا، الساعة 4\" →\n"
    '{"classification": "correction", "action": "create_event", '
    '"params": {"title": "اجتماع الفريق", "schedule": [{"date": "2026-08-06", "time": "16:00"}], '
    '"duration_minutes": 60, "repeat": "none"}, "reply": "تمام، بضيف اجتماع الفريق بكرة الساعة 4."}\n'
    "\n"
    "مثال 4 — الإجراء المعلّق: pause بـ 3 أيام. رد البوت السابق كان سؤال توضيحي: "
    "\"تقصد توقف التذكير كم يوم؟\". رسالة المستخدم: \"لا سويها\" (بدون فاصلة، فعل مثبت، "
    "والرد السابق سؤال توضيحي) →\n"
    '{"classification": "ambiguous", "action": null, "params": null, '
    '"reply": "تقصد تكمل وتوقف التذكير ولا تلغي الطلب؟"}\n'
    "\n"
    "مثال 5 — الإجراء المعلّق: switch_course لكورس \"رياضيات\". رد البوت السابق: "
    "\"أبدّل الكورس النشط لرياضيات، صحيح؟\". رسالة المستخدم: \"لا خلها فيزياء\" →\n"
    '{"classification": "correction", "action": "switch_course", '
    '"params": {"name": "فيزياء"}, "reply": "تمام، أبدّل الكورس النشط لفيزياء."}'
)


def _error_text_for(exc: Exception) -> str:
    if isinstance(exc, gcal.CalendarNotConfigured):
        return texts.CALENDAR_NOT_CONFIGURED
    if isinstance(exc, gcal.CalendarAuthError):
        return texts.CALENDAR_AUTH_ERROR
    if isinstance(exc, gcal.CalendarTransientError):
        return texts.CALENDAR_TRANSIENT_ERROR
    if isinstance(exc, gcal.CalendarValidationError):
        field_label = texts.CALENDAR_VALIDATION_FIELD_LABELS.get(exc.field or "", None)
        if field_label:
            return texts.CALENDAR_VALIDATION_ERROR_FIELD.format(field=field_label)
        return texts.CALENDAR_VALIDATION_ERROR_GENERIC
    if isinstance(exc, gcal.CalendarError):
        return texts.CALENDAR_UNEXPECTED_ERROR
    return texts.GENERIC_ERROR


def _parse_time_str(value: str) -> str:
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(value, fmt).time().isoformat()
        except ValueError:
            continue
    raise ValueError(f"صيغة وقت غير مفهومة: {value!r}")


def _event_summary(row: dict) -> str:
    start = datetime.fromisoformat(row["start_at"])
    return f"{row['title']} — {start.strftime('%Y-%m-%d %H:%M')}"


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


ROLE_LABELS = {"user": "المستخدم", "assistant": "رفيق"}


async def _recent_turns(chat_id: int) -> list[dict]:
    """آخر أدوار المحادثة. فشل قاعدة البيانات هنا يخسّرنا السياق فقط — ما يستاهل
    يوقف الرد على المستخدم، فنكمل بسياق فاضي ونسجّل الخطأ."""
    try:
        return await db.get_recent_turns(chat_id, HISTORY_TURNS)
    except Exception:
        logger.exception("تعذّر جلب تاريخ المحادثة chat_id=%s — نكمل بلا سياق", chat_id)
        return []


def _format_history(turns: list[dict]) -> str:
    if not turns:
        return "آخر المحادثة: (ما فيه، هذي أول رسالة)"
    lines = "\n".join(
        f"{ROLE_LABELS.get(turn.get('role') or '', 'رفيق')}: {turn.get('content') or ''}"
        for turn in turns
    )
    return f"آخر المحادثة (الأقدم أولاً):\n{lines}"


async def _remember_turn(chat_id: int, role: str, content: str) -> None:
    try:
        await db.save_conversation_turn(chat_id, role, content)
    except Exception:
        logger.exception("تعذّر حفظ دور المحادثة chat_id=%s role=%s", chat_id, role)


async def _send(bot: Bot, chat_id: int, text: str, reply_markup=None) -> None:
    """المخرج الوحيد لكل ردود الوكيل: يرسل، يحفظ الرد كآخر رد (لتفسير رسالة
    التصحيح/الإلغاء التالية)، ويسجّله بتاريخ المحادثة."""
    _last_reply[chat_id] = text
    await bot.send_message(chat_id, text, reply_markup=reply_markup)
    await _remember_turn(chat_id, "assistant", text)


def _missing_field_question(action: str, params: dict) -> str | None:
    """يرجع سؤالاً عن الحقل الناقص بالذات لو create_event/schedule_study_block ما
    اكتملت عناصرهما الأساسية (عنوان + تاريخ + وقت)، وإلا None.

    العنوان مطلوب للاثنين: كان لجلسة المذاكرة افتراضٌ صامت ("جلسة مذاكرة") يبتلع
    العنوان الحقيقي اللي كتبه المستخدم لو فشل استخراجه.
    """
    title = (params.get("title") or "").strip()
    schedule = params.get("schedule") or []

    if not schedule or any(not entry.get("date") for entry in schedule):
        return texts.AGENT_ASK_DATE_FOR.format(title=title) if title else texts.AGENT_ASK_DATE
    if not title:
        return texts.AGENT_ASK_TITLE

    # الوقت لـ create_event داخل كل إدخال، ولـ schedule_study_block حقل واحد أعلى.
    has_time = (
        all(entry.get("time") for entry in schedule) if action == "create_event"
        else bool((params.get("time") or "").strip())
    )
    if not has_time:
        return texts.AGENT_ASK_TIME_FOR.format(title=title)
    return None


def _last_user_text(turns: list[dict]) -> str:
    """آخر رسالة أرسلها المستخدم قبل الحالية — المصدر الثاني الوحيد المسموح
    للتحقق أن قيم الإجراء مذكورة فعلاً (ردود البوت نفسها مستثناة عمداً: رقم ذكره
    البوت بردّه السابق ما يصير مبرراً لتنفيذ إجراء بنفس الرقم)."""
    for turn in reversed(turns):
        if turn.get("role") == "user":
            return turn.get("content") or ""
    return ""


async def handle_message(bot: Bot, chat_id: int, text: str) -> None:
    # نجلب التاريخ قبل حفظ الرسالة الحالية عشان "الرسالة السابقة" تبقى سابقة فعلاً.
    turns = await _recent_turns(chat_id)
    await _remember_turn(chat_id, "user", text)

    if chat_id in _pending:
        await _handle_pending_reply(bot, chat_id, text)
        return

    try:
        context = await _build_context()
        history = _format_history(turns)
        result = await llm.chat(SYSTEM_PROMPT, f"{context}\n\n{history}\n\nرسالة المستخدم: {text}")
    except llm.LlmQuotaError:
        logger.warning("حصة كل مزودي LLM منتهية أثناء فهم رسالة حرة")
        await bot.send_message(chat_id, texts.LLM_QUOTA_ERROR)
        return
    except llm.LlmError:
        logger.exception("فشل فهم الرسالة الحرة عبر LLM")
        await bot.send_message(chat_id, texts.GENERIC_ERROR)
        return

    await _route_result(bot, chat_id, result, text, _last_user_text(turns))


async def _route_result(
    bot: Bot, chat_id: int, result: dict, user_text: str, previous_user_text: str = "",
) -> None:
    action = str(result.get("action") or "")
    params = result.get("params") or {}
    confidence = float(result.get("confidence") or 0)
    reply = (result.get("reply") or "").strip()

    if action not in KNOWN_ACTIONS:
        await _send(bot, chat_id, _clarify_text(reply, user_text))
        return

    action, params = _downgrade_unrequested_repeat(action, params, user_text)

    # الحارس الأهم: قيم الإجراء لازم تكون مذكورة فعلاً بالرسالة (أو الرسالة اللي
    # قبلها مباشرة). بدونه كانت "كيف تعلمني اشرحلي" تنفّذ set_study_minutes(20).
    if action in WRITE_ACTIONS and not _grounded_action(action, params, [user_text, previous_user_text]):
        logger.warning(
            "رفضنا إجراء غير مذكور بكلام المستخدم: action=%s params=%s text=%r",
            action, params, user_text,
        )
        await _send(bot, chat_id, _ungrounded_text(action, user_text))
        return

    if action == "switch_course":
        course_error = await _resolve_course_or_none(params)
        if course_error:
            await _send(bot, chat_id, course_error)
            return

    if action in {"create_event", "schedule_study_block"}:
        missing = _missing_field_question(action, params)
        if missing:
            await _send(bot, chat_id, missing)
            return

    if action in {"update_event", "delete_event"}:
        await _start_event_resolution(bot, chat_id, action, params)
        return

    threshold = WRITE_CONFIDENCE_THRESHOLD if action in WRITE_ACTIONS else CONFIDENCE_THRESHOLD
    if confidence < threshold or action in MANDATORY_CONFIRM_ACTIONS:
        _pending[chat_id] = {"action": action, "params": params}
        await _send(
            bot, chat_id, reply or _confirm_text(action, params),
            reply_markup=keyboards.agent_confirm_kb(),
        )
        return

    try:
        confirmation_text = await apply_action(bot, action, params)
    except Exception as exc:
        logger.exception("فشل تنفيذ أمر الوكيل action=%s params=%s", action, params)
        confirmation_text = _error_text_for(exc)

    await _send(bot, chat_id, confirmation_text)


# ---------- بناء الأسئلة من رسالة المستخدم نفسها (لا من قائمة ثابتة) ----------

# ردود "اختر من القائمة" اللي كان الوكيل يطلعها عند انخفاض الثقة: خيارات ثابتة ما
# لها علاقة بسؤال المستخدم ("اريد ان اعرف مصادر الكورسات" → "تبي تغيّر وقت التذكير
# أو مدة الدراسة؟"). لو رد الـLLM طلع بهذا الشكل نستبدله بسؤال مبني على رسالته.
_MENU_PHRASES = (
    "وقت التذكير", "مدة الدراسة", "تبديل الكورس", "إيقاف مؤقت", "ايقاف مؤقت",
    "عرض تقدمك", "شيء آخر", "شي ثاني", "شيء اخر",
)


def _is_capability_menu(reply: str) -> bool:
    return sum(phrase in reply for phrase in _MENU_PHRASES) >= 2


def _clarify_text(reply: str, user_text: str) -> str:
    """سؤال التوضيح: رد الوكيل لو كان سؤالاً حقيقياً عن كلام المستخدم، وإلا سؤال
    مبني على نص رسالته — أبداً مو قائمة قدرات ثابتة."""
    if reply and not _is_capability_menu(reply):
        return reply
    return texts.AGENT_CLARIFY_UNKNOWN.format(text=user_text.strip())


def _ungrounded_text(action: str, user_text: str) -> str:
    intent = texts.AGENT_INTENT_LABELS.get(action)
    if intent is None:
        return texts.AGENT_CLARIFY_UNKNOWN.format(text=user_text.strip())
    return texts.AGENT_CLARIFY_UNGROUNDED.format(text=user_text.strip(), intent=intent)


def _confirm_text(action: str, params: dict) -> str:
    """نص سؤال التأكيد لما ما يجي reply من الوكيل — من الإجراء وقيمه، لا قالب عام."""
    intent = texts.AGENT_INTENT_LABELS.get(action)
    clean = {k: v for k, v in params.items() if not k.startswith("_")}
    detail = json.dumps(clean, ensure_ascii=False)
    return f"تبيني {intent}؟ ({detail})" if intent else f"أنفّذ {action} بهذي التفاصيل؟ ({detail})"


# ---------- التحقق أن قيم الإجراء مذكورة فعلاً بكلام المستخدم ----------

_ARABIC_INDIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
# أرقام مكتوبة بالحروف يشيع استخدامها بالوقت/المدة، عشان الحارس ما يرفض طلباً
# صحيحاً مثل "خلها نص ساعة" لمجرد أنه بلا أرقام.
_WORD_NUMBERS = {
    "نص": 30, "نصف": 30, "ربع": 15, "ثلث": 20, "ساعه": 60, "ساعتين": 120,
    "يوم": 1, "يومين": 2, "اسبوع": 7, "اسبوعين": 14, "شهر": 30,
    "خمس": 5, "خمسه": 5, "عشر": 10, "عشره": 10, "عشرين": 20, "ثلاثين": 30,
    "اربعين": 40, "خمسين": 50, "ستين": 60, "تسعين": 90,
}
# كلمات التكرار: بدونها ما نخلي حدثاً متكرراً أسبوعياً لمجرد أن الوكيل قال كذا.
_RECURRENCE_TOKENS = frozenset({
    "كل", "اسبوعي", "اسبوعيا", "اسبوعيه", "دوري", "دوريا", "متكرر", "متكرره",
    "دايم", "دايما", "weekly", "every", "recurring",
})


def _numbers_in(texts_seen: list[str]) -> set[int]:
    found: set[int] = set()
    for text in texts_seen:
        found.update(int(n) for n in re.findall(r"\d+", (text or "").translate(_ARABIC_INDIC_DIGITS)))
        found.update(_WORD_NUMBERS[token] for token in matching.tokens(text or "") if token in _WORD_NUMBERS)
    return found


def _as_int(value) -> int | None:
    """قيم الوكيل تجي من JSON — ممكن تكون رقماً أو نصاً أو كلاماً. أي شيء ما نقدر
    نقرأه رقماً يُعتبر غير مذكور (نسأل بدل ما ننفّذ)."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _mentions_time(value, numbers: set[int]) -> bool:
    """هل الساعة المستخرجة مذكورة بالرسالة؟ نقبل صيغة 12 ساعة كمان ("الساعة 8" → 20:00)."""
    hour = _as_int(str(value).split(":")[0]) if value else None
    if hour is None:
        return False
    return hour in numbers or hour % 12 in numbers


def _grounded_action(action: str, params: dict, texts_seen: list[str]) -> bool:
    """هل القيم اللي استخرجها الوكيل مذكورة فعلاً بكلام المستخدم؟

    القاعدة تنطبق على الإجراءات اللي قيمتها رقم أو اسم صريح — لو الرقم/الاسم مو
    موجود بالرسالة الحالية ولا الفورية قبلها فهو تخمين، ما ننفّذه ولا نعرضه للتأكيد.
    الإجراءات اللي ما لها قاعدة (أحداث التقويم، الأهداف) تمر: عندها مسار تأكيد
    إجباري يعرض التفاصيل كاملة قبل أي كتابة.
    """
    numbers = _numbers_in(texts_seen)

    if action == "set_study_minutes":
        return _as_int(params.get("minutes")) in numbers
    if action == "pause":
        return _as_int(params.get("days")) in numbers
    if action in {"set_reminder_time", "reschedule_today"}:
        return _mentions_time(params.get("time"), numbers)
    if action == "switch_course":
        said = set().union(*(matching.tokens(text) for text in texts_seen)) if texts_seen else set()
        return bool(matching.tokens(params.get("name") or "") & said)
    return True


def _downgrade_unrequested_repeat(action: str, params: dict, user_text: str) -> tuple[str, dict]:
    """يمنع تحويل تواريخ محددة إلى حدث متكرر أسبوعياً بلا طلب.

    عطل حقيقي: المستخدم طلب حدثاً بثلاثة تواريخ وعنوان محدد، فصار حدثاً واحداً
    متكرراً أسبوعياً بعنوان عام. schedule_study_block متكرر دائماً بحكم تعريفه،
    فلو ما فيه أي كلمة تكرار بالرسالة نحوّله لـ create_event بنفس التواريخ.
    """
    if _RECURRENCE_TOKENS & matching.tokens(user_text):
        return action, params

    if action == "create_event" and params.get("repeat") == "weekly":
        return action, {**params, "repeat": "none"}

    if action == "schedule_study_block":
        time_value = params.get("time")
        converted = {
            "title": params.get("title"),
            "schedule": [{**entry, "time": entry.get("time") or time_value} for entry in params.get("schedule") or []],
            "duration_minutes": params.get("minutes") or params.get("duration_minutes"),
            "repeat": "none",
            "linked_type": "session",
        }
        return "create_event", converted

    return action, params


async def _resolve_course_or_none(params: dict) -> str | None:
    """يبحث عن الكورس بالاسم ويضيف الصف لـ params["_course"]. يرجع نص خطأ لو ما
    لقى تطابقاً واحداً بالضبط، أو None لو نجح."""
    matches = await db.find_courses_by_name(params.get("name", ""))
    if len(matches) != 1:
        courses = await db.list_courses()
        names = "، ".join(c["name"] for c in courses) or "لا يوجد أي كورس مستورد"
        return texts.AGENT_COURSE_NOT_FOUND.format(courses=names)
    params["_course"] = matches[0]
    return None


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
        await _send(bot, chat_id, texts.AGENT_CANCELLED)
        return

    try:
        confirmation_text = await apply_action(bot, pending["action"], pending["params"])
    except Exception as exc:
        logger.exception("فشل تنفيذ أمر الوكيل بعد التأكيد: %s", pending)
        confirmation_text = _error_text_for(exc)

    await _send(bot, chat_id, confirmation_text)


async def _handle_pending_reply(bot: Bot, chat_id: int, text: str) -> None:
    """يُستدعى لما توصل رسالة نصية حرة وفيه إجراء معلّق بانتظار نعم/لا — بدل ما
    نعامل الرسالة كطلب جديد منفصل عن السياق، نصنّفها: إلغاء صريح / تصحيح تفاصيل /
    غامض (نسأل بدل ما نخمّن)."""
    pending = _pending[chat_id]
    clean_params = {k: v for k, v in pending["params"].items() if not k.startswith("_")}
    history = _format_history(await _recent_turns(chat_id))
    context = (
        f"{history}\n\n"
        f"الإجراء المعلّق: {pending['action']} بالمعطيات: {json.dumps(clean_params, ensure_ascii=False)}\n"
        f"رد البوت السابق: {_last_reply.get(chat_id, '')}\n"
        f"رسالة المستخدم: {text}"
    )

    try:
        result = await llm.chat(CORRECTION_SYSTEM_PROMPT, context)
    except llm.LlmQuotaError:
        logger.warning("حصة كل مزودي LLM منتهية أثناء تصنيف رسالة تصحيح/إلغاء")
        await bot.send_message(chat_id, texts.LLM_QUOTA_ERROR)
        return
    except llm.LlmError:
        logger.exception("فشل تصنيف رسالة تصحيح/إلغاء أثناء انتظار تأكيد")
        await bot.send_message(chat_id, texts.GENERIC_ERROR)
        return

    classification = result.get("classification")
    reply = (result.get("reply") or "").strip() or texts.AGENT_ASK_PENDING_AGAIN

    if classification == "cancel":
        _pending.pop(chat_id, None)
        await _send(bot, chat_id, texts.AGENT_CANCELLED)
        return

    if classification == "ambiguous":
        await _send(bot, chat_id, reply, reply_markup=keyboards.agent_confirm_kb())
        return

    # correction
    action = result.get("action") or pending["action"]
    params = result.get("params") or pending["params"]

    if action == "switch_course" and "_course" not in params:
        course_error = await _resolve_course_or_none(params)
        if course_error:
            _pending.pop(chat_id, None)
            await _send(bot, chat_id, course_error)
            return

    _pending[chat_id] = {"action": action, "params": params}
    await _send(bot, chat_id, reply, reply_markup=keyboards.agent_confirm_kb())


# ---------- تعديل/حذف أحداث التقويم: تحديد الحدث المقصود قبل أي تأكيد ----------

def _build_update_changes(row: dict, raw: dict) -> dict:
    """يحوّل حقول changes الخام من الوكيل (date/time منفصلين، قد يكون أحدهما فاضياً)
    إلى kwargs جاهزة لـ core.calendar.update_event — بدمج القيم الناقصة من الحدث
    الأصلي عشان تحديث الوقت فقط ما يفقد التاريخ (والعكس)."""
    changes: dict = {}
    if raw.get("title"):
        changes["title"] = raw["title"]
    if raw.get("description") is not None:
        changes["description"] = raw["description"]
    if raw.get("location") is not None:
        changes["location"] = raw["location"]
    if raw.get("repeat"):
        changes["repeat"] = raw["repeat"]
    if raw.get("reminder_minutes") is not None:
        changes["reminder_minutes"] = [int(m) for m in raw["reminder_minutes"]]

    date_str = raw.get("date")
    time_str = raw.get("time")
    if date_str or time_str:
        existing_start = datetime.fromisoformat(row["start_at"])
        final_date = date_str or existing_start.date().isoformat()
        final_time = _parse_time_str(time_str)[:5] if time_str else existing_start.strftime("%H:%M")
        changes["start_at"] = datetime.fromisoformat(f"{final_date}T{final_time}").replace(tzinfo=settings.tz)

    if raw.get("duration_minutes"):
        base_start = changes.get("start_at") or datetime.fromisoformat(row["start_at"])
        changes["end_at"] = base_start + timedelta(minutes=int(raw["duration_minutes"]))

    return changes


async def _start_event_resolution(bot: Bot, chat_id: int, action: str, params: dict) -> None:
    title_query = (params.get("title_query") or "").strip()
    date_hint = params.get("date_hint")
    day = date.fromisoformat(date_hint) if date_hint else None

    matches = await db.find_calendar_events(title_query, day, include_deleted=False)
    if len(matches) == 1:
        await _resolve_single_match(bot, chat_id, action, params, matches[0])
        return
    if len(matches) > 1:
        _pending_resolution[chat_id] = {"action": action, "params": params}
        await _send(
            bot, chat_id, texts.AGENT_EVENT_MULTIPLE_MATCHES,
            reply_markup=keyboards.event_choice_kb(matches),
        )
        return

    deleted_matches = await db.find_calendar_events(title_query, day, include_deleted=True)
    if len(deleted_matches) == 1:
        row = deleted_matches[0]
        text_out = texts.AGENT_EVENT_ALREADY_DELETED.format(summary=_event_summary(row))
        await _send(bot, chat_id, text_out, reply_markup=keyboards.event_restore_kb(row["id"]))
        return

    now = datetime.now(settings.tz)
    nearest = await db.list_nearest_calendar_events(now, limit=3)
    if not nearest:
        await _send(bot, chat_id, texts.AGENT_EVENT_NO_EVENTS_AT_ALL)
        return

    lines = "\n".join(f"{i + 1}. {_event_summary(e)}" for i, e in enumerate(nearest))
    offer_create = action == "update_event"
    _pending_resolution[chat_id] = {"action": action, "params": params}
    text_template = texts.AGENT_EVENT_NOT_FOUND_OFFER_CREATE if offer_create else texts.AGENT_EVENT_NOT_FOUND
    await _send(
        bot, chat_id, text_template.format(lines=lines),
        reply_markup=keyboards.event_choice_kb(nearest, offer_create=offer_create),
    )


async def _resolve_single_match(bot: Bot, chat_id: int, action: str, params: dict, row: dict) -> None:
    summary = _event_summary(row)

    if row.get("deleted_at"):
        text_out = texts.AGENT_EVENT_ALREADY_DELETED.format(summary=summary)
        await _send(bot, chat_id, text_out, reply_markup=keyboards.event_restore_kb(row["id"]))
        return

    if action == "delete_event":
        _pending[chat_id] = {"action": "delete_event", "params": {"event_id": row["id"]}}
        await _send(
            bot, chat_id, texts.AGENT_CONFIRM_DELETE_EVENT.format(summary=summary),
            reply_markup=keyboards.agent_confirm_kb(),
        )
        return

    changes = _build_update_changes(row, params.get("changes") or {})
    if not changes:
        # ما عرفنا وش يبي يغيّر — نسأل عن هذا الحدث بالذات، لا بقائمة قدرات عامة.
        await _send(bot, chat_id, texts.AGENT_ASK_UPDATE_CHANGES.format(summary=summary))
        return

    preview_row = dict(row)
    if "title" in changes:
        preview_row["title"] = changes["title"]
    if "start_at" in changes:
        preview_row["start_at"] = changes["start_at"].isoformat()

    reply = texts.AGENT_CONFIRM_UPDATE_EVENT.format(before=summary, after=_event_summary(preview_row))
    _pending[chat_id] = {"action": "update_event", "params": {"event_id": row["id"], "changes": changes}}
    await _send(bot, chat_id, reply, reply_markup=keyboards.agent_confirm_kb())


async def handle_pick(bot: Bot, chat_id: int, event_id: int) -> None:
    """يُستدعى من زر اختيار حدث من قائمة (تطابقات متعددة أو أقرب الأحداث المقترحة)."""
    resolution = _pending_resolution.pop(chat_id, None)
    if resolution is None:
        await bot.send_message(chat_id, texts.CALLBACK_UNKNOWN)
        return
    row = await db.get_calendar_event(event_id)
    if row is None:
        await bot.send_message(chat_id, texts.CALLBACK_UNKNOWN)
        return
    await _resolve_single_match(bot, chat_id, resolution["action"], resolution["params"], row)


async def handle_restore(bot: Bot, chat_id: int, event_id: int) -> None:
    """يُستدعى من زر [استرجعه] على حدث محذوف ناعماً."""
    row = await db.get_calendar_event(event_id)
    if row is None:
        await bot.send_message(chat_id, texts.CALLBACK_UNKNOWN)
        return
    try:
        updated = await gcal.restore_event(row)
    except Exception as exc:
        logger.exception("فشل استرجاع حدث تقويم id=%s", event_id)
        await bot.send_message(chat_id, _error_text_for(exc))
        return
    await _send(bot, chat_id, texts.AGENT_EVENT_RESTORED.format(summary=_event_summary(updated)))


async def handle_create_instead(bot: Bot, chat_id: int) -> None:
    """يُستدعى من زر [أنشئه جديد] لما update_event ما لقى تطابقاً — يحوّل نفس
    التفاصيل المتوفرة لطلب create_event، ويسأل عن أي حقل أساسي ناقص بدل التخمين."""
    resolution = _pending_resolution.pop(chat_id, None)
    if resolution is None:
        await bot.send_message(chat_id, texts.CALLBACK_UNKNOWN)
        return

    params = resolution["params"]
    changes = params.get("changes") or {}
    title = (changes.get("title") or params.get("title_query") or "").strip()
    date_str = changes.get("date") or params.get("date_hint")
    time_str = changes.get("time")

    if not title:
        await _send(bot, chat_id, texts.AGENT_ASK_TITLE)
        return
    if not date_str:
        await _send(bot, chat_id, texts.AGENT_ASK_DATE_FOR.format(title=title))
        return
    if not time_str:
        await _send(bot, chat_id, texts.AGENT_ASK_TIME_FOR.format(title=title))
        return

    create_params = {
        "title": title,
        "schedule": [{"date": date_str, "time": time_str}],
        "duration_minutes": changes.get("duration_minutes") or 60,
        "repeat": changes.get("repeat") or "none",
        "description": changes.get("description"),
        "location": changes.get("location"),
        "reminder_minutes": changes.get("reminder_minutes"),
    }
    reply = texts.AGENT_EVENT_CHANGE_SUMMARY.format(title=title, start=f"{date_str} {time_str[:5]}")
    _pending[chat_id] = {"action": "create_event", "params": create_params}
    await _send(bot, chat_id, reply, reply_markup=keyboards.agent_confirm_kb())


async def apply_action(bot: Bot, action: str, params: dict) -> str:
    """الدالة الوحيدة التي تكتب تغييرات الوكيل على settings/التقويم. ترجع نص التأكيد للمستخدم."""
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
            description=params.get("description"),
            location=params.get("location"),
            reminder_minutes=[int(m) for m in params["reminder_minutes"]] if params.get("reminder_minutes") else None,
        )
        return _format_events_created(events)

    if action == "schedule_study_block":
        # العنوان مطلوب: _missing_field_question يسأل عنه قبل الوصول هنا، بدل ما
        # نبتلع عنوان المستخدم الحقيقي بافتراض عام مثل "جلسة مذاكرة".
        events = await gcal.create_events(
            title=params["title"],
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

    if action == "update_event":
        row = await db.get_calendar_event(params["event_id"])
        if row is None or row.get("deleted_at"):
            raise gcal.CalendarValidationError("الحدث تغيّر أو انحذف قبل ما تأكّد — جرّب تعدّله من جديد.")
        updated = await gcal.update_event(row, **params["changes"])
        return texts.AGENT_EVENT_UPDATED.format(summary=_event_summary(updated))

    if action == "delete_event":
        row = await db.get_calendar_event(params["event_id"])
        if row is None or row.get("deleted_at"):
            raise gcal.CalendarValidationError("الحدث محذوف أصلاً.")
        summary = _event_summary(row)
        await gcal.delete_event(row)
        return texts.AGENT_EVENT_DELETED.format(summary=summary)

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

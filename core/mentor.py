"""طبقة المرشد: فحص أسبوعي استباقي يكتشف مشاكل حقيقية من البيانات ويبادر
بالتدخل بدل انتظار سؤال المستخدم.

قاعدة صارمة: كل تدخّل هنا نص قالب ثابت (بدون LLM) تُملأ فيه أرقام محسوبة من
قاعدة البيانات مباشرة — صفر مخاطرة اختلاق أرقام، عكس core/reports.py اللي
يستخدم LLM لصياغة نثر حر (وهناك الخطر مضبوط عبر تعليمات صارمة + تمرير الأرقام
جاهزة). هنا التدخل حسّاس وحدث نادر، فالقالب الثابت أضمن.

أي جدولة حدث بالتقويم من هذا الملف تمرّ من agent.stage_confirm() — نفس مسار
التأكيد الإجباري بزرّي [نعم]/[لا] المستخدم لكل أوامر التقويم الأخرى، ما فيه
استثناء لكونه اقتراح المرشد.
"""

import logging
from collections import Counter
from datetime import date, datetime, timedelta

from aiogram import Bot

from bot import keyboards, texts
from core import agent, db, goals
from core.analytics import AR_WEEKDAYS
from core.settings import settings

logger = logging.getLogger(__name__)

WEAK_CONCEPT_THRESHOLD = 3
SKIP_PATTERN_MIN_COUNT = 3
STALLED_COURSE_DAYS = 7
REVIEW_EVENT_LOOKBACK_DAYS = 30


async def run_weekly_check(bot: Bot) -> None:
    chat_id = settings.my_chat_id
    try:
        await _check_lagging_goals(bot, chat_id)
    except Exception:
        logger.exception("فشل فحص الأهداف المتأخرة")
    try:
        await _check_weak_concepts(bot, chat_id)
    except Exception:
        logger.exception("فشل فحص المفاهيم الضعيفة")
    try:
        await _check_skip_pattern(bot, chat_id)
    except Exception:
        logger.exception("فشل فحص نمط التخطي")
    try:
        await _check_stalled_course(bot, chat_id)
    except Exception:
        logger.exception("فشل فحص الكورس المتوقف")


async def _check_lagging_goals(bot: Bot, chat_id: int) -> None:
    """هدف ربعي متأخر عن جدوله الزمني → تنبيه مبكر مع خطة تعويض ملموسة."""
    quarterly_goals = [g for g in await db.list_goals(status="active") if g["type"] == "quarterly"]
    for goal in quarterly_goals:
        actual = await goals.goal_progress_pct(goal)
        if actual is None:
            continue
        expected = goals.expected_progress_pct(goal)
        if expected - actual < goals.LAGGING_THRESHOLD_PCT:
            continue

        plan = await goals.goal_catchup_plan(goal)
        if plan is None:
            continue

        text = texts.MENTOR_GOAL_LAGGING.format(
            title=goal["title"], actual=actual, expected=expected,
            remaining=plan["remaining"], unit=plan["unit"],
            days_left=plan["days_left"], pace=plan["pace_per_week"],
        )
        await bot.send_message(chat_id, text)
        logger.info("مرشد: تنبيه تأخّر هدف id=%s (%s%% مقابل %s%%)", goal["id"], actual, expected)


async def _check_weak_concepts(bot: Bot, chat_id: int) -> None:
    """مفهوم أخطأ فيه المستخدم بـ 3 دروس فأكثر → اقتراح جدولة مراجعة (بتأكيد)."""
    settings_row = await db.get_settings_row()
    course_id = settings_row.get("active_course_id")
    if not course_id:
        return

    lessons = await db.get_lessons_with_progress(course_id)
    by_concept: dict[str, list[dict]] = {}
    for lesson in lessons:
        prog = (lesson.get("progress") or [None])[0]
        if not prog or prog.get("is_correct") is not False:
            continue
        concept = lesson.get("concept") or lesson["title"]
        by_concept.setdefault(concept, []).append(lesson)

    for concept, wrong_lessons in by_concept.items():
        if len(wrong_lessons) < WEAK_CONCEPT_THRESHOLD:
            continue

        already_scheduled = any(
            [await db.find_calendar_event_by_lesson(lesson["id"]) for lesson in wrong_lessons]
        )
        if already_scheduled:
            continue

        tomorrow = datetime.now(settings.tz) + timedelta(days=1)
        agent.stage_confirm(chat_id, "create_event", {
            "title": f"مراجعة: {concept}",
            "schedule": [{"date": tomorrow.date().isoformat(), "time": "19:00"}],
            "duration_minutes": 20,
            "repeat": "none",
            "linked_type": "lesson",
            "linked_id": wrong_lessons[0]["id"],
        })
        text = texts.MENTOR_WEAK_CONCEPT.format(concept=concept, count=len(wrong_lessons))
        await bot.send_message(chat_id, text, reply_markup=keyboards.agent_confirm_kb())
        logger.info("مرشد: اقتراح مراجعة مفهوم '%s' (%d أخطاء)", concept, len(wrong_lessons))
        return  # اقتراح واحد بالمرة يكفي — نتجنب إغراق المستخدم بعدة تأكيدات دفعة وحدة


async def _check_skip_pattern(bot: Bot, chat_id: int) -> None:
    """نمط تعثّر متكرر بيوم معيّن → رسالة توعية (بدون إجراء آلي، الجدول اليومي موحّد)."""
    rows = await db.get_analytics_log()
    skip_rows = [r for r in rows if r.get("skip_reason")]
    if len(skip_rows) < SKIP_PATTERN_MIN_COUNT:
        return

    counts = Counter(date.fromisoformat(r["date"]).weekday() for r in skip_rows)
    weekday, count = counts.most_common(1)[0]
    if count < SKIP_PATTERN_MIN_COUNT:
        return

    text = texts.MENTOR_SKIP_PATTERN.format(
        weekday=AR_WEEKDAYS[weekday], count=count, total=len(skip_rows),
    )
    await bot.send_message(chat_id, text)
    logger.info("مرشد: نمط تخطي يوم %s (%d من %d)", AR_WEEKDAYS[weekday], count, len(skip_rows))


async def _check_stalled_course(bot: Bot, chat_id: int) -> None:
    """كورس بدون أي تفاعل (بدأ/خلص/تخطّى) أكثر من 7 أيام → سؤال مباشر بثلاث خيارات."""
    settings_row = await db.get_settings_row()
    course_id = settings_row.get("active_course_id")
    if not course_id:
        return

    lessons = await db.get_lessons_with_progress(course_id)
    last_activity: datetime | None = None
    for lesson in lessons:
        prog = (lesson.get("progress") or [None])[0]
        if not prog:
            continue
        for field in ("completed_at", "started_at", "skipped_at"):
            ts = prog.get(field)
            if not ts:
                continue
            dt = datetime.fromisoformat(ts)
            if last_activity is None or dt > last_activity:
                last_activity = dt

    if last_activity is None:
        return

    days_stalled = (datetime.now(settings.tz) - last_activity).days
    if days_stalled < STALLED_COURSE_DAYS:
        return

    course = await db.get_course(course_id)
    text = texts.MENTOR_STALLED_COURSE.format(course=course["name"], days=days_stalled)
    await bot.send_message(chat_id, text, reply_markup=keyboards.mentor_course_kb(course_id))
    logger.info("مرشد: كورس id=%s متوقف منذ %d يوم", course_id, days_stalled)

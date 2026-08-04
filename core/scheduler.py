"""الجدولة اليومية: إرسال الدرس في reminder_time (أو tomorrow_override_time إن وُجد).

الأسلوب: بدل cron ثابت، نجدول موعد الإرسال القادم كمهمة واحدة، وبعد كل إرسال
نعيد الجدولة — كذا أي تغيير في الإعدادات ينعكس تلقائياً في اليوم التالي.
"""

import logging
from datetime import date, datetime, time, timedelta

from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from core import db
from core.settings import settings

logger = logging.getLogger(__name__)

JOB_ID = "daily_lesson"
POLLER_JOB_ID = "scheduled_jobs_poller"
WEEKLY_REPORT_JOB_ID = "weekly_report"
GOAL_CHECKIN_JOB_ID = "goal_checkin"
MONTHLY_REPORT_JOB_ID = "monthly_report"
QUARTERLY_REPORT_JOB_ID = "quarterly_report"
ANNUAL_REPORT_JOB_ID = "annual_report"
MENTOR_CHECK_JOB_ID = "mentor_check"
RETRY_MINUTES = 10
POLL_SECONDS = 60

scheduler = AsyncIOScheduler(timezone=settings.timezone_name)


def _parse_time(value: str | None) -> time:
    raw = value or "07:00"
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(raw, fmt).time()
        except ValueError:
            continue
    logger.warning("صيغة وقت غير مفهومة: %r — استخدام 07:00", raw)
    return time(7, 0)


async def schedule_next_send(bot: Bot) -> None:
    """حساب موعد الإرسال القادم وجدولته. عند فشل قراءة الإعدادات نعيد المحاولة بعد قليل."""
    now = datetime.now(settings.tz)
    try:
        settings_row = await db.get_settings_row()
    except db.DbError:
        retry_at = now + timedelta(minutes=RETRY_MINUTES)
        logger.error("تعذر جلب الإعدادات، إعادة محاولة الجدولة في %s", retry_at)
        scheduler.add_job(
            schedule_next_send, "date", run_date=retry_at, args=[bot],
            id=JOB_ID, replace_existing=True,
        )
        return

    override = settings_row.get("tomorrow_override_time")
    send_time = _parse_time(override or settings_row.get("reminder_time"))
    target = now.replace(hour=send_time.hour, minute=send_time.minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)

    scheduler.add_job(
        _send_daily, "date", run_date=target, args=[bot, bool(override)],
        id=JOB_ID, replace_existing=True,
    )
    logger.info("موعد الإرسال القادم: %s", target.isoformat())


async def _send_daily(bot: Bot, used_override: bool) -> None:
    try:
        settings_row = await db.get_settings_row()
        if used_override:
            await db.update_settings({"tomorrow_override_time": None})
            logger.info("تم استهلاك tomorrow_override_time ومسحه")

        today = datetime.now(settings.tz).date()
        paused_until = settings_row.get("paused_until")
        if paused_until and today <= date.fromisoformat(paused_until):
            logger.info("التذكير موقّف حتى %s — تخطي إرسال اليوم", paused_until)
        else:
            from bot.handlers import send_today_lesson

            await send_today_lesson(bot, settings.my_chat_id)
            logger.info("تم إرسال درس اليوم")
    except Exception:
        logger.exception("فشل إرسال درس اليوم")
    finally:
        await schedule_next_send(bot)


def start_job_poller(bot: Bot) -> None:
    """يفحص scheduled_jobs (كويز/تصعيد) كل دقيقة وينفّذ المستحق منها."""
    scheduler.add_job(
        process_due_jobs, "interval", seconds=POLL_SECONDS, args=[bot],
        id=POLLER_JOB_ID, replace_existing=True, max_instances=1,
    )


def start_weekly_report(bot: Bot) -> None:
    """يجدول التقرير الأسبوعي كل أحد الساعة 20:00 بتوقيت TIMEZONE."""
    async def _run() -> None:
        try:
            from core import mapgen

            await mapgen.send_weekly_report(bot)
        except Exception:
            logger.exception("فشل إرسال التقرير الأسبوعي")

    scheduler.add_job(
        _run, "cron", day_of_week="sun", hour=20, minute=0,
        id=WEEKLY_REPORT_JOB_ID, replace_existing=True,
    )


def start_goal_checkin(bot: Bot) -> None:
    """يجدول تنبيه check-in الأهداف كل جمعة الساعة 18:00 بتوقيت TIMEZONE.

    يرسل فقط للأهداف اللي تحتاج تحديث يدوي (بدون كورس مرتبط) — الأهداف
    المرتبطة بكورس تقدمها تلقائي، ما تحتاج سؤال المستخدم.
    """
    async def _run() -> None:
        try:
            from bot import keyboards, texts
            from core import goals

            candidates = await goals.list_checkin_candidates()
            if not candidates:
                return

            await bot.send_message(settings.my_chat_id, texts.GOALS_CHECKIN_INTRO)
            for goal in candidates:
                text = texts.GOALS_CHECKIN_PROMPT.format(
                    title=goal["title"],
                    current=goal.get("current_value") or 0,
                    target=goal.get("target_metric"),
                )
                await bot.send_message(
                    settings.my_chat_id, text, reply_markup=keyboards.goal_checkin_kb(goal["id"]),
                )
        except Exception:
            logger.exception("فشل إرسال تنبيه الأهداف الأسبوعي")

    scheduler.add_job(
        _run, "cron", day_of_week="fri", hour=18, minute=0,
        id=GOAL_CHECKIN_JOB_ID, replace_existing=True,
    )


def start_monthly_report(bot: Bot) -> None:
    """يجدول التقرير الشهري آخر يوم بكل شهر الساعة 20:30 بتوقيت TIMEZONE."""
    async def _run() -> None:
        try:
            from core import reports

            await reports.build_monthly_report(bot)
        except Exception:
            logger.exception("فشل إرسال التقرير الشهري")

    scheduler.add_job(
        _run, "cron", day="last", hour=20, minute=30,
        id=MONTHLY_REPORT_JOB_ID, replace_existing=True,
    )


def start_quarterly_report(bot: Bot) -> None:
    """يجدول التقرير الربعي آخر يوم بمارس/يونيو/سبتمبر/ديسمبر الساعة 20:45."""
    async def _run() -> None:
        try:
            from core import reports

            await reports.build_quarterly_report(bot)
        except Exception:
            logger.exception("فشل إرسال التقرير الربعي")

    scheduler.add_job(
        _run, "cron", month="3,6,9,12", day="last", hour=20, minute=45,
        id=QUARTERLY_REPORT_JOB_ID, replace_existing=True,
    )


def start_annual_report(bot: Bot) -> None:
    """يجدول التقرير السنوي 31 ديسمبر الساعة 21:00."""
    async def _run() -> None:
        try:
            from core import reports

            await reports.build_annual_report(bot)
        except Exception:
            logger.exception("فشل إرسال التقرير السنوي")

    scheduler.add_job(
        _run, "cron", month=12, day=31, hour=21, minute=0,
        id=ANNUAL_REPORT_JOB_ID, replace_existing=True,
    )


def start_mentor_check(bot: Bot) -> None:
    """يجدول فحص المرشد الأسبوعي كل سبت الساعة 10:00 بتوقيت TIMEZONE."""
    async def _run() -> None:
        try:
            from core import mentor

            await mentor.run_weekly_check(bot)
        except Exception:
            logger.exception("فشل فحص المرشد الأسبوعي")

    scheduler.add_job(
        _run, "cron", day_of_week="sat", hour=10, minute=0,
        id=MENTOR_CHECK_JOB_ID, replace_existing=True,
    )


async def process_due_jobs(bot: Bot) -> None:
    try:
        jobs = await db.get_due_jobs(datetime.now(settings.tz))
    except db.DbError:
        logger.error("تعذر جلب scheduled_jobs المستحقة")
        return

    for job in jobs:
        try:
            if job["type"] == "quiz":
                from bot.handlers import send_quiz_question

                await send_quiz_question(bot, job["payload"]["lesson_id"])
            elif job["type"] == "nudge":
                from core import nudge

                await nudge.send_nudge(bot, job)
            elif job["type"] == "reminder":
                from core import calendar as gcal

                await gcal.send_event_reminder(bot, job)
            await db.mark_job_done(job["id"])
        except Exception as exc:
            logger.exception("فشل تنفيذ scheduled_job id=%s type=%s", job["id"], job.get("type"))
            attempts = (job.get("attempts") or 0) + 1
            try:
                await db.mark_job_failed(job["id"], attempts, str(exc))
            except db.DbError:
                logger.error("تعذر تسجيل فشل scheduled_job id=%s", job["id"])
